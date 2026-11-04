# -*- coding: utf-8 -*-
"""User tables, read-only SQL and reference copies (CONTRACTS.md §77).

A user table is a plain MariaDB table in its own database
(``dbconn.app_database()``, i.e. ``dbsim_app``), outside the planning engine:
no Store, no scenario overlay, no event replay. Every table gets a surrogate
primary key ``_id`` plus ``_updated_at`` / ``_updated_by``; the business key the
author declares is a UNIQUE index, so uploads, pastes and pivots match rows on
it while a row can still change its key columns.

Every write is a *batch*: the whole request is validated first and nothing is
written when any cell fails. A batch keeps each touched row before and after,
so it can be undone as long as nobody changed those rows since.

SQL worksheets run exactly one SELECT on a separate account (``dbsim_ro``) that
may only SELECT from the app database, in a read-only transaction with a time
and row cap. DbSim's own tables reach that database as reference copies
``ref_<Table>``: the s0 rows of the engine table, copied when the SQL mentions
them and the data stamp changed since the last copy (a ``REF_PROVIDER`` set by
the API layer supplies names, stamps and rows; this module never imports app).
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import threading
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal
from time import perf_counter

import pymysql

import dbconn
from i18n import msg


class UTError(ValueError):
    """A contract error: ``key`` is the i18n key, ``kw`` its format arguments."""

    def __init__(self, key, status=400, **kw):
        super().__init__(key)
        self.key, self.status, self.kw = key, status, kw


TYPES = {"text": "VARCHAR(255)", "long_text": "TEXT", "int": "BIGINT", "number": "DOUBLE",
         "date": "DATE", "month": "CHAR(7)", "bool": "TINYINT(1)", "datetime": "DATETIME"}
_KEY_BYTES = {"text": 1020, "int": 8, "number": 8, "date": 3, "month": 28, "bool": 1, "datetime": 8}
SYSTEM_COLS = ("_id", "_updated_at", "_updated_by")
DEFAULT_EDIT_ROLES = ["admin", "planner"]
MAX_COLUMNS = 120
MAX_KEY = 4
MAX_BATCH = 50000
SQL_ROW_CAP = 50000
SQL_TIMEOUT_S = 20
PREVIEW_N = 100

_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,47}$")
_COL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
_TRUE = {"1", "true", "t", "yes", "y", "on", "x", "v", "是", "對", "真"}
_FALSE = {"0", "false", "f", "no", "n", "off", "否", "錯", "假"}


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ------------------------------------------------------------------ connection

_ready = set()
_META_DDL = (
    """CREATE TABLE IF NOT EXISTS `_tables` (
         name VARCHAR(64) PRIMARY KEY, body LONGTEXT NOT NULL, updated_at VARCHAR(32)
       ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS `_batches` (
         id BIGINT AUTO_INCREMENT PRIMARY KEY, table_name VARCHAR(64) NOT NULL,
         kind VARCHAR(16) NOT NULL, user VARCHAR(64), ts VARCHAR(32), note TEXT,
         n_insert INT DEFAULT 0, n_update INT DEFAULT 0, n_delete INT DEFAULT 0,
         undo_of BIGINT NULL, undone_by BIGINT NULL, INDEX (table_name)
       ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS `_changes` (
         id BIGINT AUTO_INCREMENT PRIMARY KEY, batch_id BIGINT NOT NULL, row_id BIGINT NOT NULL,
         op VARCHAR(8) NOT NULL, before_row LONGTEXT NULL, after_row LONGTEXT NULL,
         INDEX (batch_id), INDEX (row_id)
       ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS `_refs` (
         name VARCHAR(80) PRIMARY KEY, source VARCHAR(64), stamp CHAR(40), rows_n INT,
         cols LONGTEXT, refreshed_at VARCHAR(32), ms DOUBLE
       ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci""",
)


class _Conn:
    """``with _Conn() as c:`` on the app database as the application user;
    the meta tables are created on first use. A missing database (init_db.py
    not run) is a 503 with a hint, not a stack trace."""

    def __enter__(self):
        self.tx = dbconn.db(dbconn.app_database())
        try:
            c = self.tx.__enter__()
        except pymysql.err.OperationalError as e:
            raise UTError("ut.no_database", 503, db=dbconn.app_database(), error=str(e)) from e
        name = dbconn.app_database()
        if name not in _ready:
            for ddl in _META_DDL:
                dbconn.execute(c, ddl)
            _ready.add(name)
        return c

    def __exit__(self, et, ev, tb):
        return self.tx.__exit__(et, ev, tb)


def _q(name):
    return "`" + str(name).replace("`", "``") + "`"


def _exists_physical(c, name):
    r = dbconn.one(c, "SELECT COUNT(*) AS n FROM information_schema.TABLES "
                      "WHERE TABLE_SCHEMA=%s AND LOWER(TABLE_NAME)=LOWER(%s)", (dbconn.app_database(), name))
    return bool(r and r["n"])


# ------------------------------------------------------------ values in and out

class _Bad(Exception):
    def __init__(self, key, **kw):
        super().__init__(key)
        self.key, self.kw = key, kw


def _num_text(v):
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def coerce(col, v):
    """A client / file value -> what goes into MariaDB for this column, or
    _Bad. Empty strings are None; numbers accept thousands separators; dates
    accept date objects, YYYY-MM-DD, YYYY/MM/DD and YYYYMMDD; months YYYY-MM,
    YYYY/MM, YYYYMM or any date."""
    if v is None:
        return None
    if isinstance(v, str):
        v = v.strip()
        if v == "":
            return None
    t = col["type"]
    if t in ("text", "long_text"):
        s = _num_text(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else str(v)
        if t == "text" and len(s) > 255:
            raise _Bad("ut.v_too_long", max=255)
        out = s
    elif t in ("int", "number"):
        if isinstance(v, bool):
            raise _Bad("ut.v_number")
        if isinstance(v, (int, float, Decimal)):
            f = float(v)
        else:
            try:
                f = float(str(v).replace(",", ""))
            except ValueError:
                raise _Bad("ut.v_number") from None
        if math.isnan(f) or math.isinf(f):
            raise _Bad("ut.v_number")
        if t == "int":
            if not f.is_integer():
                raise _Bad("ut.v_int")
            out = int(f)
        else:
            out = f
        if col.get("min") is not None and out < col["min"]:
            raise _Bad("ut.v_min", min=_num_text(col["min"]))
        if col.get("max") is not None and out > col["max"]:
            raise _Bad("ut.v_max", max=_num_text(col["max"]))
    elif t == "date":
        out = _as_date(v).isoformat()
    elif t == "month":
        out = _as_month(v)
    elif t == "datetime":
        out = _as_datetime(v).isoformat(sep=" ", timespec="seconds")
    elif t == "bool":
        if isinstance(v, bool):
            out = v
        elif isinstance(v, (int, float)) and v in (0, 1):
            out = bool(v)
        elif str(v).strip().lower() in _TRUE:
            out = True
        elif str(v).strip().lower() in _FALSE:
            out = False
        else:
            raise _Bad("ut.v_bool")
    else:                                       # pragma: no cover - TYPES is closed
        raise _Bad("ut.v_type")
    if col.get("choices") and out not in col["choices"]:
        raise _Bad("ut.v_choice", choices=" / ".join(str(x) for x in col["choices"][:20]))
    return out


def _as_date(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    for fmt, n in (("%Y-%m-%d", 10), ("%Y/%m/%d", 10), ("%Y%m%d", 8)):
        try:
            return datetime.strptime(s[:n], fmt).date()
        except ValueError:
            continue
    for fmt in ("%Y/%m/%d", "%Y-%m-%d"):         # 2026/1/5
        try:
            return datetime.strptime(s.split(" ")[0], fmt).date()
        except ValueError:
            continue
    raise _Bad("ut.v_date")


def _as_month(v):
    if isinstance(v, (date, datetime)):
        return v.strftime("%Y-%m")
    s = str(v).strip().replace("/", "-")
    m = re.match(r"^(\d{4})-?(\d{1,2})(?:-\d{1,2}.*)?$", s)
    if not m or not 1 <= int(m.group(2)) <= 12:
        raise _Bad("ut.v_month")
    return f"{m.group(1)}-{int(m.group(2)):02d}"


def _as_datetime(v):
    if isinstance(v, datetime):
        return v.replace(microsecond=0, tzinfo=None)
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day)
    s = str(v).strip().replace("/", "-").replace("T", " ")
    try:
        return datetime.fromisoformat(s).replace(microsecond=0, tzinfo=None)
    except ValueError:
        raise _Bad("ut.v_datetime") from None


def out_value(v):
    """A MariaDB value -> JSON."""
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, datetime):
        return v.isoformat(sep=" ", timespec="seconds")
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray)):
        return v.decode("utf-8", "replace")
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    return v


def _norm_db(col, v):
    v = out_value(v)
    if col["type"] == "bool" and v is not None:
        return bool(v)
    return v


def _row_out(meta, r):
    out = {"_id": r["_id"]}
    for c in meta["columns"]:
        out[c["name"]] = _norm_db(c, r.get(c["name"]))
    out["_updated_at"] = r.get("_updated_at")
    out["_updated_by"] = r.get("_updated_by")
    return out


def _same(col, a, b):
    if a is None or b is None:
        return a is None and b is None
    if col["type"] in ("int", "number"):
        try:
            x, y = float(a), float(b)
        except (TypeError, ValueError):
            return False
        return abs(x - y) <= 1e-9 * max(1.0, abs(x), abs(y))
    if col["type"] == "bool":
        return bool(a) == bool(b)
    return str(a) == str(b)


def _db_value(col, v):
    if v is None:
        return None
    if col["type"] == "bool":
        return 1 if v else 0
    return v


def _fmt(v):
    return "–" if v is None else str(v)


# ---------------------------------------------------------------- table specs

def _norm_column(raw, i):
    if not isinstance(raw, dict):
        raise UTError("ut.bad_column", index=i)
    name = str(raw.get("name") or "")
    if not _COL_RE.match(name):
        raise UTError("ut.bad_column_name", name=name)
    typ = raw.get("type") or "text"
    if typ not in TYPES:
        raise UTError("ut.bad_type", name=name, type=typ, types=", ".join(TYPES))
    out = {"name": name, "label": str(raw.get("label") or name), "type": typ,
           "required": bool(raw.get("required", False)),
           "description": str(raw.get("description") or "")}
    for k in ("min", "max"):
        if raw.get(k) is not None:
            if typ not in ("int", "number"):
                raise UTError("ut.bad_column_opt", name=name, opt=k)
            try:
                out[k] = float(raw[k])
            except (TypeError, ValueError):
                raise UTError("ut.bad_column_opt", name=name, opt=k) from None
    if raw.get("choices"):
        if not isinstance(raw["choices"], list):
            raise UTError("ut.bad_column_opt", name=name, opt="choices")
        tmp = {**out}
        try:
            out["choices"] = [coerce(tmp, c) for c in raw["choices"] if c not in (None, "")]
        except _Bad:
            raise UTError("ut.bad_column_opt", name=name, opt="choices") from None
    lk = raw.get("lookup")
    if lk:
        if not isinstance(lk, dict) or not lk.get("table") or not lk.get("column"):
            raise UTError("ut.bad_column_opt", name=name, opt="lookup")
        out["lookup"] = {"table": str(lk["table"]), "column": str(lk["column"])}
    if raw.get("default") not in (None, ""):
        try:
            out["default"] = coerce(out, raw["default"])
        except _Bad:
            raise UTError("ut.bad_column_opt", name=name, opt="default") from None
    return out


def _norm_roles(raw):
    from auth import ROLES
    if raw is None:
        return list(DEFAULT_EDIT_ROLES)
    roles = [r for r in raw if r in ROLES]
    if "admin" not in roles:
        roles.insert(0, "admin")
    return roles


def _check_key(columns, key):
    names = {c["name"].lower(): c for c in columns}
    if not isinstance(key, list):
        raise UTError("ut.bad_key", key=str(key))
    out, total = [], 0
    for k in key:
        c = names.get(str(k).lower())
        if c is None:
            raise UTError("ut.key_not_column", col=str(k))
        if c["type"] == "long_text":
            raise UTError("ut.key_long_text", col=c["name"])
        c["required"] = True
        out.append(c["name"])
        total += _KEY_BYTES[c["type"]]
    if len(out) > MAX_KEY or len(set(out)) != len(out):
        raise UTError("ut.bad_key", key=", ".join(map(str, key)))
    if total > 3072:
        raise UTError("ut.key_too_wide")
    return out


def _check_columns(columns):
    if not columns:
        raise UTError("ut.no_columns")
    if len(columns) > MAX_COLUMNS:
        raise UTError("ut.too_many_columns", max=MAX_COLUMNS)
    seen = set()
    for c in columns:
        if c["name"].lower() in seen:
            raise UTError("ut.dup_column", name=c["name"])
        seen.add(c["name"].lower())


def _col_ddl(c):
    return f"{_q(c['name'])} {TYPES[c['type']]} NULL"


def _meta(c, name, lock=False):
    r = dbconn.one(c, "SELECT body FROM `_tables` WHERE name=%s" + (" FOR UPDATE" if lock else ""), (name,))
    return json.loads(r["body"]) if r else None


def _save_meta(c, meta):
    meta["updated_at"] = _now()
    dbconn.execute(c, "REPLACE INTO `_tables` (name, body, updated_at) VALUES (%s, %s, %s)",
                   (meta["name"], json.dumps(meta, ensure_ascii=False), meta["updated_at"]))


def get_meta(name):
    with _Conn() as c:
        m = _meta(c, name)
    if m is None:
        raise UTError("ut.not_found", 404, name=name)
    return m


def _count(c, name):
    return int(dbconn.one(c, f"SELECT COUNT(*) AS n FROM {_q(name)}")["n"])


def table_info(name):
    with _Conn() as c:
        m = _meta(c, name)
        if m is None:
            raise UTError("ut.not_found", 404, name=name)
        m["rows"] = _count(c, m["name"])
    return m


def list_tables():
    out = []
    with _Conn() as c:
        for r in dbconn.query(c, "SELECT body FROM `_tables` ORDER BY name"):
            m = json.loads(r["body"])
            try:
                m["rows"] = _count(c, m["name"])
            except pymysql.err.MySQLError:
                m["rows"] = None
            out.append(m)
    return out


def can_edit(meta, user):
    role = (user or {}).get("role")
    return role == "admin" or role in (meta.get("edit_roles") or DEFAULT_EDIT_ROLES)


def create_table(body, user):
    """§77.2: the table, its UNIQUE business key and its meta row."""
    name = str(body.get("name") or "")
    if not _NAME_RE.match(name) or name.lower().startswith("ref_"):
        raise UTError("ut.bad_table_name", name=name)
    columns = [_norm_column(x, i) for i, x in enumerate(body.get("columns") or [])]
    _check_columns(columns)
    key = _check_key(columns, body.get("key") or [])
    now = _now()
    meta = {"name": name, "label": str(body.get("label") or name),
            "description": str(body.get("description") or ""),
            "columns": columns, "key": key, "edit_roles": _norm_roles(body.get("edit_roles")),
            "owner": (user or {}).get("username", ""), "created_at": now, "updated_at": now}
    with _Conn() as c:
        if _meta(c, name) is not None or _exists_physical(c, name):
            raise UTError("ut.table_exists", 409, name=name)
        parts = ["`_id` BIGINT AUTO_INCREMENT PRIMARY KEY"] + [_col_ddl(x) for x in columns] + \
                ["`_updated_at` VARCHAR(32) NULL", "`_updated_by` VARCHAR(64) NULL"]
        if key:
            parts.append("UNIQUE KEY `uk_key` (" + ", ".join(_q(k) for k in key) + ")")
        dbconn.execute(c, f"CREATE TABLE {_q(name)} ({', '.join(parts)}) ENGINE=InnoDB "
                          "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
        _save_meta(c, meta)
    return table_info(name)


def alter_table(name, body, user):
    """§77.2: add / drop / update columns, change the key, label, description
    or edit roles. A type change is checked against every stored value first."""
    with _Conn() as c:
        meta = _meta(c, name, lock=True)
        if meta is None:
            raise UTError("ut.not_found", 404, name=name)
        cols = meta["columns"]
        by = {x["name"].lower(): x for x in cols}
        stmts = []
        for i, raw in enumerate(body.get("add_columns") or []):
            col = _norm_column(raw, i)
            if col["name"].lower() in by:
                raise UTError("ut.dup_column", name=col["name"])
            cols.append(col)
            by[col["name"].lower()] = col
            stmts.append(f"ALTER TABLE {_q(meta['name'])} ADD COLUMN {_col_ddl(col)}")
        drops = [str(d) for d in body.get("drop_columns") or []]
        new_key = body.get("key")
        keep_key = meta["key"] if new_key is None else [str(k) for k in new_key]
        for d in drops:
            col = by.get(d.lower())
            if col is None:
                raise UTError("ut.unknown_column", col=d)
            if col["name"].lower() in {k.lower() for k in keep_key}:
                raise UTError("ut.drop_key_column", col=col["name"])
        for i, raw in enumerate(body.get("update_columns") or []):
            if not isinstance(raw, dict) or str(raw.get("name") or "").lower() not in by:
                raise UTError("ut.unknown_column", col=str((raw or {}).get("name")))
            old = by[str(raw["name"]).lower()]
            merged = _norm_column({**old, **raw, "name": old["name"]}, i)
            if merged["type"] != old["type"]:
                if old["name"] in meta["key"] and merged["type"] == "long_text":
                    raise UTError("ut.key_long_text", col=old["name"])
                bad = _type_change_errors(c, meta["name"], old, merged)
                if bad:
                    raise UTError("ut.type_change_bad", col=old["name"], n=len(bad), sample=", ".join(bad[:5]))
                stmts.append(f"ALTER TABLE {_q(meta['name'])} MODIFY COLUMN {_col_ddl(merged)}")
            cols[cols.index(old)] = merged
            by[old["name"].lower()] = merged
        if drops:
            gone = {d.lower() for d in drops}
            for d in drops:
                stmts.append(f"ALTER TABLE {_q(meta['name'])} DROP COLUMN {_q(by[d.lower()]['name'])}")
            cols[:] = [x for x in cols if x["name"].lower() not in gone]
        _check_columns(cols)
        if new_key is not None:
            key = _check_key(cols, list(new_key))
            if key != meta["key"]:
                if key:
                    dup = _key_dupes(c, meta["name"], key)
                    if dup:
                        raise UTError("ut.key_not_unique", n=dup)
                if meta["key"]:
                    stmts.append(f"ALTER TABLE {_q(meta['name'])} DROP INDEX `uk_key`")
                if key:
                    stmts.append(f"ALTER TABLE {_q(meta['name'])} ADD UNIQUE KEY `uk_key` ("
                                 + ", ".join(_q(k) for k in key) + ")")
                meta["key"] = key
        else:
            _check_key(cols, meta["key"])
        for k in ("label", "description"):
            if body.get(k) is not None:
                meta[k] = str(body[k])
        if body.get("edit_roles") is not None:
            meta["edit_roles"] = _norm_roles(body["edit_roles"])
        for s in stmts:                     # every ALTER commits implicitly; meta follows
            dbconn.execute(c, s)
        _save_meta(c, meta)
    return table_info(name)


def _type_change_errors(c, table, old, new):
    bad = []
    for r in dbconn.query(c, f"SELECT `_id`, {_q(old['name'])} AS v FROM {_q(table)}"):
        try:
            coerce(new, out_value(r["v"]))
        except _Bad:
            bad.append(f"_id {r['_id']}")
    return bad


def _key_dupes(c, table, key):
    cols = ", ".join(_q(k) for k in key)
    r = dbconn.one(c, f"SELECT COUNT(*) AS n FROM (SELECT {cols} FROM {_q(table)} "
                      f"GROUP BY {cols} HAVING COUNT(*) > 1) d")
    return int(r["n"]) if r else 0


def drop_table(name, confirm):
    if confirm != name:
        raise UTError("ut.confirm_drop", name=name)
    with _Conn() as c:
        meta = _meta(c, name)
        if meta is None:
            raise UTError("ut.not_found", 404, name=name)
        ids = [r["id"] for r in dbconn.query(c, "SELECT id FROM `_batches` WHERE table_name=%s", (meta["name"],))]
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            dbconn.execute(c, "DELETE FROM `_changes` WHERE batch_id IN (" + ",".join(["%s"] * len(chunk)) + ")",
                           chunk)
        dbconn.execute(c, "DELETE FROM `_batches` WHERE table_name=%s", (meta["name"],))
        dbconn.execute(c, "DELETE FROM `_tables` WHERE name=%s", (meta["name"],))
        c.commit()
        dbconn.execute(c, f"DROP TABLE IF EXISTS {_q(meta['name'])}")
    return {"ok": True, "name": meta["name"]}


# ----------------------------------------------------------------- reading rows

_OPS = ("=", "!=", ">", ">=", "<", "<=", "contains", "starts", "in", "empty", "not_empty")
_TEXTY = ("text", "long_text", "month")


def _like(s):
    return str(s).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _where_sql(meta, q="", where=(), ids=None):
    cols = {x["name"].lower(): x for x in meta["columns"]}
    sys_cols = {s.lower(): {"name": s, "type": "int" if s == "_id" else "text"} for s in SYSTEM_COLS}
    parts, params = [], []
    if ids is not None:
        ids = [int(i) for i in ids]
        if not ids:
            return "WHERE 1=0", []
        parts.append("`_id` IN (" + ",".join(["%s"] * len(ids)) + ")")
        params += ids
    if q:
        names = ", ".join(_q(x["name"]) for x in meta["columns"])
        parts.append(f"CONCAT_WS(' ', {names}) LIKE %s")
        params.append("%" + _like(q) + "%")
    for cond in where or ():
        if not isinstance(cond, dict):
            continue
        cname = str(cond.get("col") or "").lower()
        col = cols.get(cname) or sys_cols.get(cname)
        if col is None:
            raise UTError("ut.unknown_column", col=str(cond.get("col")))
        op = cond.get("op") or "="
        if op not in _OPS:
            raise UTError("ut.bad_op", op=str(op))
        qc = _q(col["name"])
        val = cond.get("value")
        if op in ("empty", "not_empty"):
            if col["type"] in _TEXTY:
                parts.append(f"({qc} IS NULL OR {qc} = '')" if op == "empty"
                             else f"({qc} IS NOT NULL AND {qc} <> '')")
            else:
                parts.append(f"{qc} IS {'' if op == 'empty' else 'NOT '}NULL")
            continue
        if op in ("contains", "starts"):
            parts.append(f"CAST({qc} AS CHAR) LIKE %s")
            params.append(("%" if op == "contains" else "") + _like(val or "") + "%")
            continue
        vals = val if (op == "in" and isinstance(val, list)) else [val]
        conv = []
        for v in vals:
            try:
                conv.append(v if col["name"] in SYSTEM_COLS else _db_value(col, coerce(col, v)))
            except _Bad:
                conv.append(v)
        if op == "in":
            if not conv:
                parts.append("1=0")
                continue
            parts.append(f"{qc} IN (" + ",".join(["%s"] * len(conv)) + ")")
            params += conv
        else:
            parts.append(f"{qc} {'<>' if op == '!=' else op} %s")
            params.append(conv[0])
    return ("WHERE " + " AND ".join(parts)) if parts else "", params


def query_rows(name, q="", where=(), sort=None, desc=False, offset=0, limit=500, ids=None):
    meta = get_meta(name)
    w, params = _where_sql(meta, q, where, ids)
    names = {x["name"].lower(): x["name"] for x in meta["columns"]}
    names.update({s.lower(): s for s in SYSTEM_COLS})
    order = names.get(str(sort or "").lower())
    if order is not None:
        order_sql = f"ORDER BY {_q(order)} {'DESC' if desc else 'ASC'}, `_id`"
    elif meta["key"]:
        order_sql = "ORDER BY " + ", ".join(_q(k) for k in meta["key"])
    else:
        order_sql = "ORDER BY `_id`"
    limit = max(1, min(int(limit or 500), MAX_BATCH))
    offset = max(0, int(offset or 0))
    with _Conn() as c:
        total = int(dbconn.one(c, f"SELECT COUNT(*) AS n FROM {_q(meta['name'])} {w}", params)["n"])
        rows = dbconn.query(c, f"SELECT * FROM {_q(meta['name'])} {w} {order_sql} LIMIT %s OFFSET %s",
                            params + [limit, offset])
    return {"table": meta["name"], "key": meta["key"],
            "columns": ["_id"] + [x["name"] for x in meta["columns"]] + ["_updated_at", "_updated_by"],
            "meta": meta, "rows": [_row_out(meta, r) for r in rows], "total": total,
            "offset": offset, "limit": limit}


def options(name, col, q="", limit=200):
    """Choices for one column: its fixed choices, else the distinct values of
    its lookup column (a user table or a ref_ copy)."""
    meta = get_meta(name)
    c0 = next((x for x in meta["columns"] if x["name"].lower() == str(col).lower()), None)
    if c0 is None:
        raise UTError("ut.unknown_column", col=col)
    if c0.get("choices"):
        vals = [v for v in c0["choices"] if not q or str(q).lower() in str(v).lower()]
        return {"column": c0["name"], "values": vals[:limit], "source": "choices"}
    lk = c0.get("lookup")
    if not lk:
        return {"column": c0["name"], "values": [], "source": None}
    return {"column": c0["name"], "values": _lookup_values(lk, q=q, limit=limit),
            "source": f"{lk['table']}.{lk['column']}"}


def _lookup_values(lk, q="", limit=200, among=None):
    t, col = lk["table"], lk["column"]
    if t.lower().startswith("ref_"):
        ensure_refs([t[4:]], REF_PROVIDER)
    with _Conn() as c:
        if not _exists_physical(c, t):
            raise UTError("ut.lookup_missing", table=t)
        if among is not None:
            out, vals = set(), list(among)
            for i in range(0, len(vals), 1000):
                chunk = vals[i:i + 1000]
                for r in dbconn.query(c, f"SELECT DISTINCT {_q(col)} AS v FROM {_q(t)} WHERE {_q(col)} IN ("
                                         + ",".join(["%s"] * len(chunk)) + ")", chunk):
                    out.add(str(out_value(r["v"])))
            return out
        params, w = [], ""
        if q:
            w = f"WHERE CAST({_q(col)} AS CHAR) LIKE %s"
            params.append("%" + _like(q) + "%")
        rows = dbconn.query(c, f"SELECT DISTINCT {_q(col)} AS v FROM {_q(t)} {w} ORDER BY 1 LIMIT %s",
                            params + [int(limit)])
    return [out_value(r["v"]) for r in rows if r["v"] is not None]


# ---------------------------------------------------------------------- batches

def _key_of(meta, row):
    if not meta["key"]:
        return None
    vals = tuple(row.get(k) for k in meta["key"])
    return None if any(v is None for v in vals) else tuple(str(v) for v in vals)


class _Batch:
    """The validation half of apply_batch: replays the ops over an in-memory
    copy of the table, collecting per-op errors instead of stopping."""

    def __init__(self, meta, rows):
        self.meta = meta
        self.cols = {x["name"].lower(): x for x in meta["columns"]}
        self.cur = {r["_id"]: {x["name"]: _norm_db(x, r.get(x["name"])) for x in meta["columns"]}
                    for r in rows}
        self.before = {i: dict(v) for i, v in self.cur.items()}
        self.by_key = {}
        for rid, r in self.cur.items():
            k = _key_of(meta, r)
            if k is not None:
                self.by_key[k] = rid
        self.inserts = {}            # temp id (negative) -> row
        self.deleted = set()
        self.touched = set()
        self.errors = []
        self.last_op = {}
        self._tmp = -1

    def err(self, i, mkey, col=None, **kw):
        self.errors.append({"i": i, "col": col, "message": msg(mkey, col=col, **kw)})

    def coerce_row(self, i, raw):
        if not isinstance(raw, dict):
            self.err(i, "ut.bad_op_row")
            return None
        out, ok = {}, True
        for k, v in raw.items():
            if k in SYSTEM_COLS or k == "_delete":
                continue
            col = self.cols.get(str(k).lower())
            if col is None:
                self.err(i, "ut.unknown_column", col=str(k))
                ok = False
                continue
            try:
                out[col["name"]] = coerce(col, v)
            except _Bad as e:
                self.err(i, e.key, col=col["name"], **e.kw)
                ok = False
        return out if ok else None

    def find(self, i, op):
        if op.get("_id") not in (None, ""):
            try:
                rid = int(op["_id"])
            except (TypeError, ValueError):
                self.err(i, "ut.row_missing", id=op.get("_id"))
                return None
            if rid not in self.cur or rid in self.deleted:
                self.err(i, "ut.row_missing", id=rid)
                return None
            return rid
        if isinstance(op.get("key"), dict) and self.meta["key"]:
            kr = self.coerce_row(i, op["key"])
            if kr is None:
                return None
            k = _key_of(self.meta, kr)
            rid = self.by_key.get(k) if k is not None else None
            if rid is None or rid in self.deleted:
                self.err(i, "ut.key_missing", key=" / ".join(k or ()))
                return None
            return rid
        self.err(i, "ut.need_id_or_key")
        return None

    def check_old(self, i, rid, old):
        if not isinstance(old, dict):
            return True
        row = None if rid is None else (self.inserts[rid] if rid < 0 else self.cur[rid])
        for k, v in old.items():
            col = self.cols.get(str(k).lower())
            if col is None:
                continue
            try:
                want = coerce(col, v)
            except _Bad:
                want = v
            have = row.get(col["name"]) if row is not None else None
            if not _same(col, have, want):
                self.err(i, "ut.conflict", col=col["name"], seen=_fmt(want), now=_fmt(have))
                return False
        return True

    def set_values(self, i, rid, vals):
        row = self.inserts[rid] if rid < 0 else self.cur[rid]
        new = {**row, **vals}
        missing = [c["name"] for c in self.meta["columns"] if c["required"] and new.get(c["name"]) is None]
        for m in missing:
            self.err(i, "ut.v_required", col=m)
        if missing:
            return False
        # keys are checked on the final state (unique_errors): rows of one batch
        # may pass through each other's keys; by_key follows the latest holder
        k_old, k_new = _key_of(self.meta, row), _key_of(self.meta, new)
        if k_new != k_old:
            if k_old is not None and self.by_key.get(k_old) == rid:
                del self.by_key[k_old]
            if k_new is not None:
                self.by_key[k_new] = rid
        row.clear()
        row.update(new)
        self.last_op[rid] = i
        if rid > 0:
            self.touched.add(rid)
        return True

    def unique_errors(self):
        if not self.meta["key"]:
            return
        seen = {}
        live = [(rid, r) for rid, r in self.cur.items() if rid not in self.deleted] + list(self.inserts.items())
        for rid, r in live:
            k = _key_of(self.meta, r)
            if k is None:
                continue
            if k in seen:
                a, b = seen[k], rid
                i = max(self.last_op.get(a, -1), self.last_op.get(b, -1))
                self.err(None if i < 0 else i, "ut.key_taken", key=" / ".join(k))
            else:
                seen[k] = rid

    def insert(self, i, vals):
        tmp = self._tmp
        self._tmp -= 1
        self.inserts[tmp] = {x["name"]: x.get("default") for x in self.meta["columns"]}
        if not self.set_values(i, tmp, vals):
            self.inserts.pop(tmp, None)

    def run(self, ops):
        for i, op in enumerate(ops):
            if not isinstance(op, dict):
                self.err(i, "ut.bad_op_row")
                continue
            kind = op.get("op") or "upsert"
            if kind == "insert":
                vals = self.coerce_row(i, op.get("row"))
                if vals is not None:
                    self.insert(i, vals)
            elif kind == "update":
                rid = self.find(i, op)
                vals = self.coerce_row(i, op.get("set"))
                if rid is not None and vals is not None and self.check_old(i, rid, op.get("old")):
                    self.set_values(i, rid, vals)
            elif kind == "upsert":
                raw = op.get("row")
                vals = self.coerce_row(i, raw)
                if vals is None:
                    continue
                rid = None
                if raw.get("_id") not in (None, ""):
                    rid = self.find(i, {"_id": raw["_id"]})
                    if rid is None:
                        continue
                elif self.meta["key"]:
                    k = _key_of(self.meta, vals)
                    rid = self.by_key.get(k) if k is not None else None
                    if rid is not None and rid in self.deleted:
                        rid = None
                if rid is None:
                    if self.check_old(i, None, op.get("old")):
                        self.insert(i, vals)
                elif self.check_old(i, rid, op.get("old")):
                    self.set_values(i, rid, vals)
            elif kind == "delete":
                rid = self.find(i, op)
                if rid is not None:
                    self.deleted.add(rid)
                    k = _key_of(self.meta, self.cur[rid])
                    if k is not None and self.by_key.get(k) == rid:
                        del self.by_key[k]
            else:
                self.err(i, "ut.bad_op", op=str(kind))

    def outcome(self):
        updates, unchanged = [], 0
        for rid in sorted(self.touched - self.deleted):
            diff = [x for x in self.meta["columns"]
                    if not _same(x, self.before[rid].get(x["name"]), self.cur[rid].get(x["name"]))]
            if diff:
                updates.append((rid, diff))
            else:
                unchanged += 1
        return updates, unchanged, list(self.inserts.values()), sorted(self.deleted)


def apply_batch(name, ops, user, dry_run=True, note="", kind="edit"):
    """§77.3: validate every op, then (unless dry_run or any error) write all of
    them in one transaction and record the batch. Ops:

        {"op": "insert", "row": {...}}
        {"op": "update", "_id": n | "key": {...}, "set": {...}, "old": {...}?}
        {"op": "upsert", "row": {...}, "old": {...}?}  # _id in row, else key, else insert
        {"op": "delete", "_id": n | "key": {...}}

    ``old`` is the optimistic check: the values the client last saw."""
    meta = get_meta(name)
    if not can_edit(meta, user):
        raise UTError("ut.no_edit_permission", 403, name=meta["name"])
    if not isinstance(ops, list):
        raise UTError("ut.bad_ops")
    if len(ops) > MAX_BATCH:
        raise UTError("ut.batch_too_big", max=MAX_BATCH)
    t0 = perf_counter()
    with _Conn() as c:
        rows = dbconn.query(c, f"SELECT * FROM {_q(meta['name'])}" + ("" if dry_run else " FOR UPDATE"))
        b = _Batch(meta, rows)
        b.run(ops)
        b.unique_errors()
        updates, unchanged, new_rows, dels = b.outcome()
        for col, vals in _check_lookups(meta, new_rows + [b.cur[rid] for rid, _ in updates]).items():
            for v in sorted(vals)[:20]:
                b.errors.append({"i": None, "col": col, "message": msg("ut.v_lookup", value=v, col=col)})
        order = updates
        if not b.errors:
            order = _update_order(meta, b.before, b.cur, updates, dels)
            if order is None:
                b.errors.append({"i": None, "col": None, "message": msg("ut.key_swap")})
        res = {"table": meta["name"], "dry_run": bool(dry_run), "ok": not b.errors, "batch_id": None,
               "inserted": len(new_rows), "updated": len(updates), "deleted": len(dels),
               "unchanged": unchanged, "errors": b.errors[:500], "error_count": len(b.errors),
               "preview": _preview(meta, b.before, b.cur, updates, new_rows, dels)}
        if not b.errors and not dry_run and (new_rows or updates or dels):
            res["batch_id"] = _write(c, meta, b.before, b.cur, order, new_rows, dels,
                                     (user or {}).get("username", ""), _now(), kind, note)
    res["ms"] = round((perf_counter() - t0) * 1000, 2)
    return res


def _check_lookups(meta, rows):
    bad = {}
    for col in meta["columns"]:
        lk = col.get("lookup")
        if not lk:
            continue
        vals = {str(r.get(col["name"])) for r in rows if r.get(col["name"]) is not None}
        if vals:
            miss = vals - _lookup_values(lk, among=vals)
            if miss:
                bad[col["name"]] = miss
    return bad


def _update_order(meta, before, cur, updates, dels):
    """Updates in an order the UNIQUE key accepts: a row moving to key K goes
    after the row that holds K now has moved away. None on a cycle (a swap)."""
    if not meta["key"]:
        return updates
    holder = {}
    for rid, row in before.items():
        k = _key_of(meta, row)
        if k is not None and rid not in dels:
            holder[k] = rid
    pending, done, out = list(updates), set(), []
    while pending:
        rest = []
        for rid, diff in pending:
            h = holder.get(_key_of(meta, cur[rid]))
            if h is None or h == rid or h in done:
                out.append((rid, diff))
                done.add(rid)
            else:
                rest.append((rid, diff))
        if len(rest) == len(pending):
            return None
        pending = rest
    return out


def _preview(meta, before, cur, updates, new_rows, dels):
    out = []
    for rid, diff in updates[:PREVIEW_N]:
        out.append({"op": "update", "_id": rid, "key": _key_of(meta, cur[rid]),
                    "before": {x["name"]: before[rid].get(x["name"]) for x in diff},
                    "after": {x["name"]: cur[rid].get(x["name"]) for x in diff}})
    for row in new_rows[:max(0, PREVIEW_N - len(out))]:
        out.append({"op": "insert", "_id": None, "key": _key_of(meta, row), "before": None,
                    "after": {k: v for k, v in row.items() if v is not None}})
    for rid in dels[:max(0, PREVIEW_N - len(out))]:
        out.append({"op": "delete", "_id": rid, "key": _key_of(meta, before[rid]),
                    "before": {k: v for k, v in before[rid].items() if v is not None}, "after": None})
    return out


def _consecutive_ids(c):
    r = dbconn.one(c, "SELECT @@innodb_autoinc_lock_mode AS m")
    return r is not None and int(r["m"]) in (0, 1)


def _record(c, meta, kind, who, now, note, counts, changes, undo_of=None):
    cursor = dbconn.execute(
        c, "INSERT INTO `_batches` (table_name, kind, user, ts, note, n_insert, n_update, n_delete, undo_of) "
           "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (meta["name"], kind, who, now, note or "", counts[0], counts[1], counts[2], undo_of))
    bid = int(cursor.lastrowid)
    dbconn.executemany(c, "INSERT INTO `_changes` (batch_id, row_id, op, before_row, after_row) "
                          "VALUES (%s, %s, %s, %s, %s)",
                       [(bid, rid, op, json.dumps(x, ensure_ascii=False) if x is not None else None,
                         json.dumps(y, ensure_ascii=False) if y is not None else None)
                        for rid, op, x, y in changes])
    return bid


def _write(c, meta, before, cur, updates, new_rows, dels, who, now, kind, note):
    t = _q(meta["name"])
    by_col = {x["name"]: x for x in meta["columns"]}
    names = [x["name"] for x in meta["columns"]]
    changes = []
    for i in range(0, len(dels), 500):
        chunk = dels[i:i + 500]
        dbconn.execute(c, f"DELETE FROM {t} WHERE `_id` IN (" + ",".join(["%s"] * len(chunk)) + ")", chunk)
    changes += [(rid, "delete", before[rid], None) for rid in dels]
    for rid, diff in updates:
        sets = ", ".join(f"{_q(x['name'])}=%s" for x in diff) + ", `_updated_at`=%s, `_updated_by`=%s"
        dbconn.execute(c, f"UPDATE {t} SET {sets} WHERE `_id`=%s",
                       [_db_value(x, cur[rid].get(x["name"])) for x in diff] + [now, who, rid])
        changes.append((rid, "update", before[rid], cur[rid]))
    if new_rows:
        sql_cols = ", ".join(_q(n) for n in names) + ", `_updated_at`, `_updated_by`"
        one_row = "(" + ", ".join(["%s"] * (len(names) + 2)) + ")"
        step = 500 if _consecutive_ids(c) else 1     # one multi-row INSERT gets consecutive ids
        for i in range(0, len(new_rows), step):
            chunk = new_rows[i:i + step]
            params = []
            for r in chunk:
                params += [_db_value(by_col[n], r.get(n)) for n in names] + [now, who]
            cursor = dbconn.execute(c, f"INSERT INTO {t} ({sql_cols}) VALUES " + ", ".join([one_row] * len(chunk)),
                                    params)
            first = int(cursor.lastrowid)
            changes += [(first + j, "insert", None, r) for j, r in enumerate(chunk)]
    return _record(c, meta, kind, who, now, note, (len(new_rows), len(updates), len(dels)), changes)


def list_batches(table=None, limit=50):
    with _Conn() as c:
        if table:
            rows = dbconn.query(c, "SELECT * FROM `_batches` WHERE table_name=%s ORDER BY id DESC LIMIT %s",
                                (table, int(limit)))
        else:
            rows = dbconn.query(c, "SELECT * FROM `_batches` ORDER BY id DESC LIMIT %s", (int(limit),))
    return [{k: out_value(v) for k, v in r.items()} for r in rows]


def batch_detail(bid, limit=500):
    with _Conn() as c:
        b = dbconn.one(c, "SELECT * FROM `_batches` WHERE id=%s", (int(bid),))
        if b is None:
            raise UTError("ut.batch_missing", 404, id=bid)
        ch = dbconn.query(c, "SELECT row_id, op, before_row, after_row FROM `_changes` WHERE batch_id=%s "
                             "ORDER BY id LIMIT %s", (int(bid), int(limit)))
    return {"batch": {k: out_value(v) for k, v in b.items()},
            "changes": [{"_id": r["row_id"], "op": r["op"],
                         "before": json.loads(r["before_row"]) if r["before_row"] else None,
                         "after": json.loads(r["after_row"]) if r["after_row"] else None} for r in ch]}


def undo_batch(bid, user, dry_run=False):
    """§77.3: write the inverse of a batch as a new batch (kind "undo"), when
    every row it touched still looks the way the batch left it."""
    with _Conn() as c:
        b = dbconn.one(c, "SELECT * FROM `_batches` WHERE id=%s FOR UPDATE", (int(bid),))
        if b is None:
            raise UTError("ut.batch_missing", 404, id=bid)
        if b["undone_by"]:
            raise UTError("ut.batch_undone", 409, id=bid, by=b["undone_by"])
        meta = _meta(c, b["table_name"])
        if meta is None:
            raise UTError("ut.not_found", 404, name=b["table_name"])
        if not can_edit(meta, user):
            raise UTError("ut.no_edit_permission", 403, name=meta["name"])
        ch = dbconn.query(c, "SELECT row_id, op, before_row, after_row FROM `_changes` WHERE batch_id=%s "
                             "ORDER BY id", (int(bid),))
        ids = [r["row_id"] for r in ch]
        now_rows = {}
        for i in range(0, len(ids), 1000):
            chunk = ids[i:i + 1000]
            for r in dbconn.query(c, f"SELECT * FROM {_q(meta['name'])} WHERE `_id` IN ("
                                     + ",".join(["%s"] * len(chunk)) + ") FOR UPDATE", chunk):
                now_rows[r["_id"]] = {x["name"]: _norm_db(x, r.get(x["name"])) for x in meta["columns"]}
        conflicts = []
        for r in ch:
            after = json.loads(r["after_row"]) if r["after_row"] else {}
            have = now_rows.get(r["row_id"])
            if r["op"] == "delete":
                if have is not None:
                    conflicts.append(r["row_id"])
            elif have is None or any(not _same(x, have.get(x["name"]), after.get(x["name"]))
                                     for x in meta["columns"] if x["name"] in after):
                conflicts.append(r["row_id"])
        base = {"dry_run": bool(dry_run), "batch_id": None, "undo_of": int(bid), "table": meta["name"]}
        if conflicts:
            return {**base, "ok": False, "conflicts": conflicts[:200],
                    "errors": [{"i": None, "col": None,
                                "message": msg("ut.undo_conflict", n=len(conflicts),
                                               ids=", ".join(map(str, conflicts[:10])))}]}
        if dry_run:
            return {**base, "ok": True, "rows": len(ch)}
        who, now = (user or {}).get("username", ""), _now()
        t = _q(meta["name"])
        names = [x["name"] for x in meta["columns"]]
        by_col = {x["name"]: x for x in meta["columns"]}
        changes, n = [], [0, 0, 0]
        for r in reversed(ch):
            bef = json.loads(r["before_row"]) if r["before_row"] else None
            aft = json.loads(r["after_row"]) if r["after_row"] else None
            if r["op"] == "insert":
                dbconn.execute(c, f"DELETE FROM {t} WHERE `_id`=%s", (r["row_id"],))
                changes.append((r["row_id"], "delete", aft, None))
                n[2] += 1
            elif r["op"] == "update":
                sets = ", ".join(f"{_q(x)}=%s" for x in names) + ", `_updated_at`=%s, `_updated_by`=%s"
                dbconn.execute(c, f"UPDATE {t} SET {sets} WHERE `_id`=%s",
                               [_db_value(by_col[x], (bef or {}).get(x)) for x in names] + [now, who, r["row_id"]])
                changes.append((r["row_id"], "update", aft, bef))
                n[1] += 1
            else:
                cols_sql = "`_id`, " + ", ".join(_q(x) for x in names) + ", `_updated_at`, `_updated_by`"
                try:
                    dbconn.execute(c, f"INSERT INTO {t} ({cols_sql}) VALUES ("
                                      + ", ".join(["%s"] * (len(names) + 3)) + ")",
                                   [r["row_id"]] + [_db_value(by_col[x], (bef or {}).get(x)) for x in names]
                                   + [now, who])
                except pymysql.err.IntegrityError:
                    c.rollback()
                    return {**base, "ok": False, "conflicts": [r["row_id"]],
                            "errors": [{"i": None, "col": None,
                                        "message": msg("ut.undo_conflict", n=1, ids=str(r["row_id"]))}]}
                changes.append((r["row_id"], "insert", None, bef))
                n[0] += 1
        nb = _record(c, meta, "undo", who, now, msg("ut.undo_note", id=bid), n, changes, undo_of=int(bid))
        dbconn.execute(c, "UPDATE `_batches` SET undone_by=%s WHERE id=%s", (nb, int(bid)))
    return {**base, "ok": True, "batch_id": nb, "inserted": n[0], "updated": n[1], "deleted": n[2]}


def bulk_update(name, user, set_spec, q="", where=(), ids=None, dry_run=True, note=""):
    """§77.3: one change over every matching row. set_spec: {col: {"op":
    "set"|"add"|"mul"|"clear", "value": x, "round": n?}} (a bare value = set)."""
    meta = get_meta(name)
    if not isinstance(set_spec, dict) or not set_spec:
        raise UTError("ut.bulk_nothing")
    cols = {x["name"].lower(): x for x in meta["columns"]}
    spec = []
    for k, s in set_spec.items():
        col = cols.get(str(k).lower())
        if col is None:
            raise UTError("ut.unknown_column", col=str(k))
        s = s if isinstance(s, dict) else {"op": "set", "value": s}
        op = s.get("op") or "set"
        if op not in ("set", "add", "mul", "clear"):
            raise UTError("ut.bad_op", op=str(op))
        if op in ("add", "mul"):
            if col["type"] not in ("int", "number"):
                raise UTError("ut.bulk_numeric", col=col["name"])
            try:
                float(s.get("value"))
            except (TypeError, ValueError):
                raise UTError("ut.bulk_numeric", col=col["name"]) from None
        spec.append((col, op, s.get("value"), s.get("round")))
    found = query_rows(name, q=q, where=where, ids=ids, limit=MAX_BATCH)
    if found["total"] > MAX_BATCH:
        raise UTError("ut.batch_too_big", max=MAX_BATCH)
    ops = []
    for r in found["rows"]:
        new = {}
        for col, op, v, rnd in spec:
            curv = r.get(col["name"])
            if op == "set":
                nv = v
            elif op == "clear":
                nv = None
            elif op == "add":
                nv = (float(curv) if curv is not None else 0.0) + float(v)
            else:
                nv = None if curv is None else float(curv) * float(v)
            if isinstance(nv, float) and rnd is not None:
                nv = round(nv, int(rnd))
            if isinstance(nv, float) and col["type"] == "int":
                nv = round(nv)
            new[col["name"]] = nv
        ops.append({"op": "update", "_id": r["_id"], "set": new})
    res = apply_batch(name, ops, user, dry_run=dry_run, note=note, kind="bulk")
    res["matched"] = found["total"]
    return res


# --------------------------------------------------------------- import / export

def parse_upload(filename, data):
    """(headers, rows) of the first sheet of an .xlsx, or of a .csv / .tsv
    (UTF-8, else cp950, which is what Excel saves on Traditional Chinese
    Windows)."""
    fn = (filename or "").lower()
    if fn.endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook
        try:
            wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception as e:  # noqa: BLE001 - openpyxl raises many kinds
            raise UTError("ut.bad_file", error=str(e)) from e
        ws = wb.worksheets[0]
        it = ws.iter_rows(values_only=True)
        headers = [("" if h is None else str(h).strip()) for h in next(it, ())]
        rows = [list(r) for r in it]
        wb.close()
        return headers, rows
    if fn.endswith((".csv", ".tsv", ".txt")):
        for enc in ("utf-8-sig", "cp950"):
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise UTError("ut.bad_file", error="encoding")
        delim = "\t" if fn.endswith(".tsv") or text.count("\t") > text.count(",") else ","
        rows = list(csv.reader(io.StringIO(text), delimiter=delim))
        if not rows:
            return [], []
        return [h.strip() for h in rows[0]], rows[1:]
    raise UTError("ut.bad_file_type", name=filename or "")


def import_rows(name, filename, data, user, dry_run=True, note=""):
    """§77.3: every non-empty row is an upsert (on _id, else the key); a
    truthy _delete column deletes. Columns match by name, then by label."""
    meta = get_meta(name)
    headers, rows = parse_upload(filename, data)
    by_name = {x["name"].lower(): x["name"] for x in meta["columns"]}
    by_label = {x["label"]: x["name"] for x in meta["columns"]}
    mapping, ignored = [], []
    for h in headers:
        if h.lower() in ("_id", "_delete"):
            mapping.append(h.lower())
        elif h.lower() in by_name:
            mapping.append(by_name[h.lower()])
        elif h in by_label:
            mapping.append(by_label[h])
        else:
            mapping.append(None)
            if h and h.lower() not in ("_updated_at", "_updated_by"):
                ignored.append(h)
    if not any(m not in (None, "_id", "_delete") for m in mapping):
        raise UTError("ut.no_matching_columns")
    ops, read = [], 0
    for r in rows:
        if all(v is None or (isinstance(v, str) and not v.strip()) for v in r):
            continue
        read += 1
        row = {m: v for m, v in zip(mapping, r) if m is not None}
        flag = row.pop("_delete", None)
        if flag is not None and str(flag).strip().lower() in _TRUE:
            if row.get("_id") not in (None, ""):
                ops.append({"op": "delete", "_id": row["_id"]})
            else:
                ops.append({"op": "delete", "key": {k: row.get(k) for k in meta["key"]}})
            continue
        if row.get("_id") in (None, ""):
            row.pop("_id", None)
        ops.append({"op": "upsert", "row": row})
    res = apply_batch(name, ops, user, dry_run=dry_run, note=note or (filename or ""), kind="import")
    res["rows_read"] = read
    res["ignored_columns"] = ignored
    return res


def export_xlsx(name, q="", where=(), sort=None, desc=False):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    found = query_rows(name, q=q, where=where, sort=sort, desc=desc, limit=MAX_BATCH)
    meta = found["meta"]
    wb = Workbook()
    ws = wb.active
    ws.title = "data"
    head = ["_id"] + [x["name"] for x in meta["columns"]]
    ws.append(head)
    for cell in ws[1]:
        cell.font = Font(bold=True)
    ws["A1"].fill = PatternFill("solid", fgColor="DDDDDD")
    for r in found["rows"]:
        line = [r["_id"]]
        for x in meta["columns"]:
            v = r.get(x["name"])
            if x["type"] == "date" and v:
                v = date.fromisoformat(v)
            line.append(v)
        ws.append(line)
    ws.freeze_panes = "B2"
    for i, h in enumerate(head, start=1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = max(10, min(40, len(h) + 4))
    info = wb.create_sheet("columns")
    info.append(["name", "label", "type", "required", "key", "choices", "lookup", "description"])
    for x in meta["columns"]:
        info.append([x["name"], x["label"], x["type"], "Y" if x["required"] else "",
                     "Y" if x["name"] in meta["key"] else "",
                     " / ".join(map(str, x.get("choices") or [])),
                     f"{x['lookup']['table']}.{x['lookup']['column']}" if x.get("lookup") else "",
                     x.get("description") or ""])
    info.append([])
    info.append([msg("ut.export_hint")])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ------------------------------------------------------------------------- SQL

def scan_sql(sql):
    """(statement without a trailing ';', identifiers) of one SELECT / WITH,
    or UTError. Quotes and comments are honoured, so a ';' or a keyword inside
    a string literal is fine; MariaDB executable comments (/*! ... */) are
    refused because they run as code."""
    s = str(sql or "")
    if not s.strip():
        raise UTError("ut.sql_empty")
    if len(s) > 20000:
        raise UTError("ut.sql_too_long")
    words, idents = [], []
    i, n, end = 0, len(s), None
    while i < n:
        ch = s[i]
        if ch in "'\"":
            j = i + 1
            while j < n:
                if s[j] == "\\":
                    j += 2
                    continue
                if s[j] == ch:
                    if j + 1 < n and s[j + 1] == ch:
                        j += 2
                        continue
                    break
                j += 1
            i = j + 1
            continue
        if ch == "`":
            j = s.find("`", i + 1)
            j = n if j < 0 else j
            idents.append(s[i + 1:j])
            i = j + 1
            continue
        if s.startswith("--", i) or ch == "#":
            j = s.find("\n", i)
            i = n if j < 0 else j
            continue
        if s.startswith("/*", i):
            if s.startswith("/*!", i) or s.startswith("/*M!", i):
                raise UTError("ut.sql_exec_comment")
            j = s.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if ch == ";":
            if re.sub(r"(--[^\n]*|#[^\n]*|/\*.*?\*/|\s)", "", s[i + 1:], flags=re.S):
                raise UTError("ut.sql_one_statement")
            end = i
            break
        if ch.isalnum() or ch == "_":
            j = i
            while j < n and (s[j].isalnum() or s[j] == "_"):
                j += 1
            words.append(s[i:j])
            i = j
            continue
        i += 1
    if not words or words[0].lower() not in ("select", "with"):
        raise UTError("ut.sql_select_only")
    low = [w.lower() for w in words]
    for k, w in enumerate(low[:-1]):
        if w == "into" and low[k + 1] in ("outfile", "dumpfile"):
            raise UTError("ut.sql_select_only")
    return (s[:end] if end is not None else s).strip(), words + idents


def sql_refs(idents):
    """The DbSim table names a statement reads through ref_ copies."""
    out = []
    for w in idents:
        if w.lower().startswith("ref_") and len(w) > 4 and w[4:].lower() not in {x.lower() for x in out}:
            out.append(w[4:])
    return out


def _ro_connect():
    try:
        return dbconn.raw_connect(dbconn.app_database(), user=dbconn.RO_USER, password=dbconn.RO_PASSWORD)
    except pymysql.err.OperationalError as e:
        raise UTError("ut.no_database", 503, db=dbconn.app_database(), error=str(e)) from e


def run_sql(sql, limit=SQL_ROW_CAP, provider=None):
    """§77.4: {columns, rows (lists), truncated, ms, refs}."""
    t0 = perf_counter()
    stmt, idents = scan_sql(sql)
    with _Conn():
        pass                                    # meta tables exist before the first ref copy
    refs = ensure_refs(sql_refs(idents), provider or REF_PROVIDER)
    limit = max(1, min(int(limit or SQL_ROW_CAP), SQL_ROW_CAP))
    conn = _ro_connect()
    try:
        with conn.cursor(pymysql.cursors.Cursor) as cur:
            cur.execute("SET SESSION TRANSACTION READ ONLY")
            cur.execute("SET SESSION max_statement_time=%s", (SQL_TIMEOUT_S,))
            cur.execute("SET SESSION sql_select_limit=%s", (limit + 1,))
            cur.execute(stmt)
            desc = cur.description or ()
            rows = cur.fetchall() if desc else ()
    except pymysql.err.MySQLError as e:
        text = e.args[1] if len(e.args) > 1 else str(e)
        raise UTError("ut.sql_error", error=str(text)) from e
    finally:
        conn.close()
    cols, seen = [], {}
    for d in desc:
        name, k = str(d[0]), str(d[0]).lower()
        seen[k] = seen.get(k, 0) + 1
        cols.append(name if seen[k] == 1 else f"{name}_{seen[k]}")
    return {"columns": cols, "rows": [[out_value(v) for v in r] for r in rows[:limit]],
            "truncated": len(rows) > limit, "ms": round((perf_counter() - t0) * 1000, 2), "refs": refs}


# ---------------------------------------------------------------- ref_ copies

REF_PROVIDER = None            # set by app.py: resolve(name) / stamp(name) / rows(name)
_ref_locks = defaultdict(threading.Lock)
_REF_INDEX_COLS = ("Name", "PartName", "Site", "PartSite", "Part", "Product", "CustomerId",
                   "AssemblyName", "ComponentName", "Month")


def _infer_sql_type(vals):
    nn = [v for v in vals if v is not None]
    if not nn:
        return "VARCHAR(255)"
    if all(isinstance(v, int) for v in nn):
        return "BIGINT"
    if all(isinstance(v, (int, float)) for v in nn):
        return "DOUBLE"
    return "VARCHAR(255)" if max(len(str(v)) for v in nn) <= 255 else "MEDIUMTEXT"


def _scalar(v):
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    if v is None or isinstance(v, (str, int, float)):
        return v
    if isinstance(v, (list, dict, tuple)):
        return json.dumps(v, ensure_ascii=False, default=str)
    return str(v)


def ref_status():
    with _Conn() as c:
        rows = dbconn.query(c, "SELECT name, source, rows_n, cols, refreshed_at, ms FROM `_refs` ORDER BY name")
    return [{"name": r["name"], "source": r["source"], "rows": r["rows_n"],
             "columns": json.loads(r["cols"] or "[]"), "refreshed_at": r["refreshed_at"], "ms": r["ms"]}
            for r in rows]


def ensure_refs(names, provider, force=False):
    """Copy each DbSim table into ref_<Table> unless the copy's stamp is still
    the engine's (§77.5). Returns [{name, source, rows, refreshed_at, copied}]."""
    out = []
    if not names:
        return out
    if provider is None:
        raise UTError("ut.refs_unavailable", 503)
    for n in names:
        canon = provider.resolve(n)
        if canon is None:
            raise UTError("ut.unknown_ref", name="ref_" + n)
        tname = "ref_" + canon
        with _ref_locks[canon.lower()]:
            stamp = hashlib.sha1(provider.stamp(canon).encode("utf-8")).hexdigest()
            with _Conn() as c:
                r = dbconn.one(c, "SELECT stamp, rows_n, refreshed_at FROM `_refs` WHERE name=%s", (tname,))
                present = _exists_physical(c, tname)
            if not force and r and r["stamp"] == stamp and present:
                out.append({"name": tname, "source": canon, "rows": r["rows_n"],
                            "refreshed_at": r["refreshed_at"], "copied": False})
                continue
            cols, rows, key_col = provider.rows(canon)
            out.append({**_materialize(canon, cols, rows, key_col, stamp), "copied": True})
    return out


def _materialize(canon, cols, rows, key_col=None, stamp=""):
    t0 = perf_counter()
    tname, tmp, old = "ref_" + canon, "ref_" + canon + "__new", "ref_" + canon + "__old"
    names, seen = [], set()
    for col in cols:
        nm = str(col)
        while nm.lower() in seen:           # MariaDB column names ignore case: id / Id
            nm += "_"
        seen.add(nm.lower())
        names.append(nm)
    rows = [[_scalar(v) for v in r] for r in rows]
    types = [_infer_sql_type([r[i] for r in rows]) for i in range(len(names))]
    with _Conn() as c:
        dbconn.execute(c, f"DROP TABLE IF EXISTS {_q(tmp)}")
        ddl = ", ".join(f"{_q(nm)} {ty} NULL" for nm, ty in zip(names, types))
        dbconn.execute(c, f"CREATE TABLE {_q(tmp)} ({ddl}) ENGINE=InnoDB CHARACTER SET utf8mb4 "
                          "COLLATE utf8mb4_unicode_ci")
        if rows:
            sql = f"INSERT INTO {_q(tmp)} VALUES (" + ", ".join(["%s"] * len(names)) + ")"
            for i in range(0, len(rows), 2000):
                dbconn.executemany(c, sql, rows[i:i + 2000])
        idx = [k for k in dict.fromkeys(([key_col] if key_col else []) + list(_REF_INDEX_COLS)) if k in names]
        for k in idx[:6]:
            if types[names.index(k)] != "MEDIUMTEXT":
                dbconn.execute(c, f"ALTER TABLE {_q(tmp)} ADD INDEX {_q('ix_' + k)} ({_q(k)})")
        c.commit()
        if _exists_physical(c, tname):
            dbconn.execute(c, f"DROP TABLE IF EXISTS {_q(old)}")
            dbconn.execute(c, f"RENAME TABLE {_q(tname)} TO {_q(old)}, {_q(tmp)} TO {_q(tname)}")
            dbconn.execute(c, f"DROP TABLE IF EXISTS {_q(old)}")
        else:
            dbconn.execute(c, f"RENAME TABLE {_q(tmp)} TO {_q(tname)}")
        now = _now()
        ms = round((perf_counter() - t0) * 1000, 2)
        dbconn.execute(c, "REPLACE INTO `_refs` (name, source, stamp, rows_n, cols, refreshed_at, ms) "
                          "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                       (tname, canon, stamp, len(rows), json.dumps(names), now, ms))
    return {"name": tname, "source": canon, "rows": len(rows), "refreshed_at": now, "ms": ms}
