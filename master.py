"""Master-data refresh (CONTRACTS.md §73).

The outside world refreshes the base ("Enterprise Data") through MariaDB, not
through the import folders:

  stage_<Table>     one staging table per input table, same column names as
                    the schema (all TEXT), filled by whatever job exports the
                    data; ``_batch`` is a free label, ``_row`` the insert order
  master_version    one row per refresh of the current generation: ver 0 is
                    the load itself, every /api/admin/refresh/apply adds one
  master_change     what a version changed, cell by cell (old / new) and row
                    by row (added / deleted, the whole row as JSON) -- the
                    git log of the base, and what a stale scenario is pinned to
  hist_<Table>      the base table's content BEFORE a refresh touched it,
                    tagged with the version that content belonged to
  master_retention  per table: replace | upsert, how many versions / days of
                    history to keep (the purge runs after every refresh)

A scenario branched from the base remembers the version it started on
(``Scenario.base_ver``). A refresh does not move it: the old values of every
changed cell are pinned into its overlay (marked as pins, not edits), rows the
refresh added are hidden from it and rows the refresh deleted are kept for it,
so the scenario reads exactly what it read before. ``pins_between`` folds the
change log into that pin set; the scenario drops it when its owner updates
(``/api/scenario/{sid}/update``), choosing mine / theirs on the cells both
sides changed.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone

import dbconn
from dbconn import db
import dbstore

STAGE_PREFIX = "stage_"
HIST_PREFIX = "hist_"
MODES = ("replace", "upsert")
DEFAULT_KEEP_VERSIONS = 5
DEFAULT_KEEP_DAYS = 90
DEFAULT_SCENARIO_LIMIT = 20
CHUNK = 2000
_DDL = [
    """CREATE TABLE IF NOT EXISTS master_version (
  load_id INT NOT NULL,
  ver     INT NOT NULL,
  ts      VARCHAR(40) NOT NULL,
  `by`    VARCHAR(191) NOT NULL DEFAULT '',
  note    TEXT NOT NULL,
  cells   INT NOT NULL DEFAULT 0,
  added   INT NOT NULL DEFAULT 0,
  deleted INT NOT NULL DEFAULT 0,
  tables  LONGTEXT NOT NULL,
  ms      DOUBLE NOT NULL DEFAULT 0,
  PRIMARY KEY (load_id, ver)
) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS master_change (
  id      INT AUTO_INCREMENT PRIMARY KEY,
  load_id INT NOT NULL,
  ver     INT NOT NULL,
  tbl     VARCHAR(191) NOT NULL,
  idx     INT NOT NULL,
  rid     VARCHAR(255) NOT NULL DEFAULT '',
  col     VARCHAR(191) NOT NULL DEFAULT '',
  kind    VARCHAR(8) NOT NULL,
  old     LONGTEXT NULL,
  new     LONGTEXT NULL,
  KEY ix_mc_ver (load_id, ver, id),
  KEY ix_mc_row (load_id, tbl, idx)
) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS master_retention (
  tbl           VARCHAR(191) PRIMARY KEY,
  mode          VARCHAR(8) NOT NULL DEFAULT 'replace',
  keep_versions INT NOT NULL DEFAULT 5,
  keep_days     INT NOT NULL DEFAULT 90,
  updated_at    VARCHAR(40) NOT NULL DEFAULT ''
) ENGINE=InnoDB""",
]
_ready = set()


def _ensure(c):
    if dbconn.DATABASE not in _ready:
        for stmt in _DDL:
            dbconn.execute(c, stmt)
        _ready.add(dbconn.DATABASE)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _q(name):
    return "`" + name.replace("`", "``") + "`"


def _js(v):
    return json.dumps(v, ensure_ascii=False, default=str)


def _unjs(s):
    if s is None:
        return None
    try:
        return json.loads(s)
    except (TypeError, ValueError):
        return s


def stage_name(tbl):
    return STAGE_PREFIX + tbl


def stage_cols(cols):
    """The staging table's column names for the schema's: MariaDB folds case,
    so a column that only differs by case from an earlier one (the spec's
    ``Id`` next to the key ``id``) gets a trailing underscore (``Id_``)."""
    out, seen = [], {"_row", "_batch"}
    for c in cols:
        name = c
        while name.lower() in seen:
            name += "_"
        seen.add(name.lower())
        out.append(name)
    return out


def hist_name(tbl):
    return HIST_PREFIX + tbl


# ------------------------------------------------------------------ staging

def ensure_stage(tables):
    """Create (or widen) the staging table of every ``{table: [cols]}``."""
    made = []
    with db() as c:
        _ensure(c)
        for tbl, cols in tables.items():
            st = stage_name(tbl)
            exists = dbconn.one(c, "SELECT 1 AS x FROM information_schema.tables "
                                   "WHERE table_schema = DATABASE() AND LOWER(table_name) = LOWER(%s)", (st,))
            dbcols = stage_cols(cols)
            if exists is None:
                body = ",\n  ".join(f"{_q(col)} TEXT NULL" for col in dbcols)
                dbconn.execute(c, f"CREATE TABLE {_q(st)} (\n  `_row` INT AUTO_INCREMENT PRIMARY KEY,\n"
                                  f"  `_batch` VARCHAR(64) NULL" + (",\n  " + body if body else "") + "\n) ENGINE=InnoDB")
                made.append(tbl)
            else:
                have = {r["column_name"].lower() for r in dbconn.query(
                    c, "SELECT column_name FROM information_schema.columns "
                       "WHERE table_schema = DATABASE() AND LOWER(table_name) = LOWER(%s)", (st,))}
                for col in dbcols:
                    if col.lower() not in have:
                        dbconn.execute(c, f"ALTER TABLE {_q(st)} ADD COLUMN {_q(col)} TEXT NULL")
    return made


def stage_status(tables):
    """[{table, exists, rows, batches, last_batch}] for ``{table: [cols]}``."""
    out = []
    with db() as c:
        _ensure(c)
        have = {r["table_name"].lower() for r in dbconn.query(
            c, "SELECT table_name FROM information_schema.tables WHERE table_schema = DATABASE()")}
        for tbl in tables:
            st = stage_name(tbl)
            item = {"table": tbl, "stage": st, "exists": st.lower() in have, "rows": 0,
                    "batches": 0, "last_batch": None,
                    "columns": dict(zip(tables[tbl], stage_cols(tables[tbl])))}
            if item["exists"]:
                r = dbconn.one(c, f"SELECT COUNT(*) AS n, COUNT(DISTINCT `_batch`) AS b, MAX(`_batch`) AS lb "
                                  f"FROM {_q(st)}")
                item.update({"rows": int(r["n"]), "batches": int(r["b"] or 0), "last_batch": r["lb"]})
            out.append(item)
    return out


def clear_stage(tables=None):
    """Empty the staging tables (all of them, or the named ones)."""
    n = 0
    with db() as c:
        _ensure(c)
        have = [r["table_name"] for r in dbconn.query(
            c, "SELECT table_name FROM information_schema.tables WHERE table_schema = DATABASE()")]
        want = {t.lower() for t in tables} if tables is not None else None
        for name in have:
            if not name.lower().startswith(STAGE_PREFIX):
                continue
            tbl = name[len(STAGE_PREFIX):]
            if want is not None and tbl.lower() not in want:
                continue
            dbconn.execute(c, f"TRUNCATE TABLE {_q(name)}")
            n += 1
    return n


def read_stage(tbl, cols):
    """The staged rows of one table as {col: str|None} dicts, in insert order
    (missing columns read as None)."""
    with db() as c:
        _ensure(c)
        have = {r["column_name"]: r["column_name"] for r in dbconn.query(
            c, "SELECT column_name FROM information_schema.columns "
               "WHERE table_schema = DATABASE() AND LOWER(table_name) = LOWER(%s)", (stage_name(tbl),))}
        lower = {k.lower(): k for k in have}
        sel = [lower.get(col.lower()) for col in stage_cols(cols)]
        parts = [(_q(dc) if dc else "NULL") + " AS " + _q(f"c{i}") for i, dc in enumerate(sel)]
        rows = dbconn.query(c, f"SELECT {', '.join(parts)} FROM {_q(stage_name(tbl))} ORDER BY `_row`")
    return [{col: r[f"c{i}"] for i, col in enumerate(cols)} for r in rows]


def write_stage(tbl, cols, rows, batch=None):
    """Append dict rows to a staging table (creating it if needed)."""
    ensure_stage({tbl: cols})
    st = stage_name(tbl)
    sql = (f"INSERT INTO {_q(st)} (`_batch`" + "".join(", " + _q(col) for col in stage_cols(cols)) + ") VALUES ("
           + ", ".join(["%s"] * (1 + len(cols))) + ")")
    n = 0
    with db() as c:
        buf = []
        for r in rows:
            buf.append((batch,) + tuple(None if r.get(col) is None else str(r.get(col)) for col in cols))
            if len(buf) >= CHUNK:
                dbconn.executemany(c, sql, buf)
                n += len(buf)
                buf = []
        if buf:
            dbconn.executemany(c, sql, buf)
            n += len(buf)
    return n


def stage_from_store(store, tables=None, batch=None):
    """Copy the tables of an in-memory Store into the staging area (the CLI
    tools/stage_from_folder.py and /api/admin/refresh/stage/load)."""
    out = {}
    for name, t in store.tables.items():
        if tables is not None and name not in tables:
            continue
        rows = ({c: t.cols[c][i] for c in t.colnames} for i in range(t.n))
        out[name] = write_stage(name, list(t.colnames), rows, batch)
    return out


# ------------------------------------------------------------------- typing

def column_kind(values):
    """'i' / 'f' / 's' from the first non-None values of a base column."""
    for v in values:
        if v is None or isinstance(v, bool):
            continue
        if isinstance(v, int):
            return "i"
        if isinstance(v, float):
            return "f"
        return "s"
    return "s"


def coerce(kind, raw, col=""):
    """One staged (text) cell into the base column's Python type; "" -> None.
    Raises ValueError when a numeric column gets something that is not a number."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        if kind == "i" and float(raw) == int(raw):
            return int(raw)
        return float(raw) if kind in ("i", "f") else str(raw)
    s = str(raw).strip()
    if s == "":
        return None
    if kind in ("i", "f"):
        f = float(s)
        if f != f or f in (float("inf"), float("-inf")):
            raise ValueError(f"{col}: {s!r} is not a finite number")
        if kind == "i" and f == int(f):
            return int(f)
        return f
    if col.endswith("Date") and len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    return s


def same(a, b):
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool):
        return math.isclose(float(a), float(b), rel_tol=1e-12, abs_tol=1e-12)
    return a == b


# -------------------------------------------------------------- retention

def retention(tables):
    """One row per table, defaults filled in."""
    with db() as c:
        _ensure(c)
        saved = {r["tbl"]: r for r in dbconn.query(c, "SELECT * FROM master_retention")}
    out = []
    for tbl in tables:
        r = saved.get(tbl) or {}
        out.append({"table": tbl, "mode": r.get("mode") or "replace",
                    "keep_versions": int(r["keep_versions"]) if r else DEFAULT_KEEP_VERSIONS,
                    "keep_days": int(r["keep_days"]) if r else DEFAULT_KEEP_DAYS,
                    "updated_at": r.get("updated_at") or None})
    return out


def set_retention(rows):
    ts = _now()
    with db() as c:
        _ensure(c)
        for r in rows:
            mode = (r.get("mode") or "replace").lower()
            if mode not in MODES:
                raise ValueError(f"mode must be one of {MODES}")
            kv = max(0, int(r.get("keep_versions", DEFAULT_KEEP_VERSIONS)))
            kd = max(0, int(r.get("keep_days", DEFAULT_KEEP_DAYS)))
            dbconn.execute(c, "INSERT INTO master_retention (tbl, mode, keep_versions, keep_days, updated_at) "
                              "VALUES (%s, %s, %s, %s, %s) ON DUPLICATE KEY UPDATE mode = VALUES(mode), "
                              "keep_versions = VALUES(keep_versions), keep_days = VALUES(keep_days), "
                              "updated_at = VALUES(updated_at)", (r["table"], mode, kv, kd, ts))
    return len(rows)


def scenario_limit():
    import persist
    v = persist.get_setting("scenario_limit")
    try:
        return max(1, int(v)) if v is not None else DEFAULT_SCENARIO_LIMIT
    except (TypeError, ValueError):
        return DEFAULT_SCENARIO_LIMIT


def set_scenario_limit(n):
    import persist
    persist.set_setting("scenario_limit", max(1, int(n)))
    return scenario_limit()


# ---------------------------------------------------------------- versions

def current_ver(load_id):
    if load_id is None:
        return 0
    with db() as c:
        _ensure(c)
        r = dbconn.one(c, "SELECT MAX(ver) AS v FROM master_version WHERE load_id = %s", (int(load_id),))
    return int(r["v"]) if r and r["v"] is not None else 0


def record_version(load_id, ver, by, note, cells=0, added=0, deleted=0, tables=None, ms=0.0):
    with db() as c:
        _ensure(c)
        dbconn.execute(c, "INSERT INTO master_version (load_id, ver, ts, `by`, note, cells, added, deleted, tables, ms) "
                          "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON DUPLICATE KEY UPDATE ts = VALUES(ts)",
                       (int(load_id), int(ver), _now(), by or "", note or "", int(cells), int(added), int(deleted),
                        _js(tables or {}), float(ms)))


def record_changes(load_id, ver, items):
    """items: (tbl, idx, rid, col, kind, old, new); old/new JSON-encoded here."""
    sql = ("INSERT INTO master_change (load_id, ver, tbl, idx, rid, col, kind, old, new) "
           "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)")
    n = 0
    with db() as c:
        _ensure(c)
        buf = []
        for tbl, idx, rid, col, kind, old, new in items:
            buf.append((int(load_id), int(ver), tbl, int(idx), str(rid)[:255], col or "", kind, _js(old), _js(new)))
            if len(buf) >= CHUNK:
                dbconn.executemany(c, sql, buf)
                n += len(buf)
                buf = []
        if buf:
            dbconn.executemany(c, sql, buf)
            n += len(buf)
    return n


def versions(load_id, limit=50):
    if load_id is None:
        return []
    with db() as c:
        _ensure(c)
        rows = dbconn.query(c, "SELECT * FROM master_version WHERE load_id = %s ORDER BY ver DESC LIMIT %s",
                            (int(load_id), int(limit)))
    out = []
    for r in rows:
        d = dict(r)
        d["tables"] = _unjs(d.get("tables")) or {}
        out.append(d)
    return out


def version_row(load_id, ver):
    with db() as c:
        _ensure(c)
        r = dbconn.one(c, "SELECT * FROM master_version WHERE load_id = %s AND ver = %s", (int(load_id), int(ver)))
    if r is None:
        return None
    d = dict(r)
    d["tables"] = _unjs(d.get("tables")) or {}
    return d


def changes(load_id, ver, table="", kind="", limit=200, offset=0):
    """(rows, total) of one version's change log, oldest first."""
    clauses, params = ["load_id = %s", "ver = %s"], [int(load_id), int(ver)]
    if table:
        clauses.append("tbl = %s")
        params.append(table)
    if kind:
        clauses.append("kind = %s")
        params.append(kind)
    where = " WHERE " + " AND ".join(clauses)
    with db() as c:
        _ensure(c)
        total = int(dbconn.one(c, f"SELECT COUNT(*) AS n FROM master_change{where}", params)["n"])
        rows = dbconn.query(c, f"SELECT id, ver, tbl AS `table`, idx, rid AS `key`, col, kind, old, new "
                               f"FROM master_change{where} ORDER BY id LIMIT %s OFFSET %s",
                            params + [max(1, min(int(limit), 2000)), max(0, int(offset))])
    out = []
    for r in rows:
        d = dict(r)
        d["old"], d["new"] = _unjs(d["old"]), _unjs(d["new"])
        out.append(d)
    return out, total


def pins_between(load_id, v_from, v_to):
    """Fold versions (v_from, v_to] into what a scenario pinned at v_from must
    hold to keep reading version v_from:
      cells   {(tbl, idx, col): (value_at_v_from, value_now)}
      hidden  {tbl: {idx}}   rows added after v_from (invisible to it)
      kept    {tbl: {idx}}   rows that existed at v_from and were deleted since
      rows    {(tbl, idx): row dict}  the content of hidden / kept rows
    """
    cells, hidden, kept, rows = {}, {}, {}, {}
    if load_id is None or v_to <= v_from:
        return {"cells": cells, "hidden": hidden, "kept": kept, "rows": rows}
    with db() as c:
        _ensure(c)
        with c.cursor(dbconn.pymysql.cursors.SSCursor) as cur:
            cur.execute("SELECT tbl, idx, col, kind, old, new FROM master_change "
                        "WHERE load_id = %s AND ver > %s AND ver <= %s ORDER BY ver, id",
                        (int(load_id), int(v_from), int(v_to)))
            for tbl, idx, col, kind, old, new in cur:
                if kind == "cell":
                    k = (tbl, idx, col)
                    if k in cells:
                        cells[k] = (cells[k][0], _unjs(new))
                    else:
                        cells[k] = (_unjs(old), _unjs(new))
                elif kind == "added":
                    hidden.setdefault(tbl, set()).add(idx)
                    rows[(tbl, idx)] = _unjs(new)
                elif kind == "deleted":
                    if idx in hidden.get(tbl, ()):
                        continue                      # born and gone after v_from: nothing to keep
                    kept.setdefault(tbl, set()).add(idx)
                    rows[(tbl, idx)] = _unjs(old)
    for (tbl, idx, col) in list(cells):
        if idx in hidden.get(tbl, ()):
            del cells[(tbl, idx, col)]                # cells of a row it cannot see
    return {"cells": cells, "hidden": hidden, "kept": kept, "rows": rows}


# ------------------------------------------------------------------ history

def _hist_ddl(c, load_id, tbl):
    """CREATE / widen hist_<tbl> after the snapshot table's columns."""
    meta = dbstore._tables_of(c, load_id).get(tbl)
    if not meta:
        return None
    hn = hist_name(tbl)
    exists = dbconn.one(c, "SELECT 1 AS x FROM information_schema.tables "
                           "WHERE table_schema = DATABASE() AND LOWER(table_name) = LOWER(%s)", (hn,))
    if exists is None:
        body = ",\n  ".join(f"{_q(r['db_col'])} {r['dbtype']} NULL" for r in meta)
        dbconn.execute(c, f"CREATE TABLE {_q(hn)} (\n  load_id INT NOT NULL,\n  ver INT NOT NULL,\n"
                          f"  idx INT NOT NULL,\n  `_types` VARCHAR(2048) NOT NULL" + (",\n  " + body if body else "")
                          + ",\n  PRIMARY KEY (load_id, ver, idx)\n) ENGINE=InnoDB")
    else:
        have = {r["column_name"].lower() for r in dbconn.query(
            c, "SELECT column_name FROM information_schema.columns "
               "WHERE table_schema = DATABASE() AND LOWER(table_name) = LOWER(%s)", (hn,))}
        for r in meta:
            if r["db_col"].lower() not in have:
                dbconn.execute(c, f"ALTER TABLE {_q(hn)} ADD COLUMN {_q(r['db_col'])} {r['dbtype']} NULL")
    return [r["db_col"] for r in meta]


def dump_history(load_id, tbl, ver):
    """Copy the snapshot table of ``tbl`` into hist_<tbl> as version ``ver``
    (the content that version had). Returns the rows copied."""
    with db() as c:
        _ensure(c)
        cols = _hist_ddl(c, load_id, tbl)
        if cols is None:
            return 0
        collist = "".join(", " + _q(dc) for dc in cols)
        dbconn.execute(c, f"DELETE FROM {_q(hist_name(tbl))} WHERE load_id = %s AND ver = %s", (int(load_id), int(ver)))
        cur = dbconn.execute(c, f"INSERT INTO {_q(hist_name(tbl))} (load_id, ver, idx, `_types`{collist}) "
                                f"SELECT %s, %s, idx, `_types`{collist} FROM {_q(tbl)}", (int(load_id), int(ver)))
        return int(cur.rowcount)


def history_report(load_id, tables=()):
    """Per hist table: versions present, rows and bytes (``tables`` gives the
    schema's spelling back to names information_schema folded to lower case)."""
    known = {t.lower(): t for t in tables}
    out = []
    with db() as c:
        _ensure(c)
        names = [r["table_name"] for r in dbconn.query(
            c, "SELECT table_name FROM information_schema.tables WHERE table_schema = DATABASE()")]
        sizes = {r["table_name"].lower(): int(r["b"] or 0) for r in dbconn.query(
            c, "SELECT table_name, data_length + index_length AS b FROM information_schema.tables "
               "WHERE table_schema = DATABASE()")}
        for name in sorted(names):
            if not name.lower().startswith(HIST_PREFIX):
                continue
            tbl = name[len(HIST_PREFIX):]
            tbl = known.get(tbl.lower(), tbl)
            vers = dbconn.query(c, f"SELECT ver, COUNT(*) AS n FROM {_q(name)} WHERE load_id = %s GROUP BY ver ORDER BY ver",
                                (int(load_id),) if load_id is not None else (0,))
            out.append({"table": tbl, "hist": hist_name(tbl), "bytes": sizes.get(name.lower(), 0),
                        "versions": [{"ver": int(v["ver"]), "rows": int(v["n"])} for v in vers],
                        "rows": sum(int(v["n"]) for v in vers)})
    return out


def purge(load_id, tables):
    """Apply the retention rules to every hist table of this generation:
    keep the newest ``keep_versions`` versions, drop versions older than
    ``keep_days`` (by the version's timestamp). Returns {table: rows dropped}."""
    rules = {r["table"].lower(): r for r in retention(tables)}
    known = {t.lower(): t for t in tables}
    out = {}
    if load_id is None:
        return out
    with db() as c:
        _ensure(c)
        vers = {int(r["ver"]): r["ts"] for r in dbconn.query(
            c, "SELECT ver, ts FROM master_version WHERE load_id = %s", (int(load_id),))}
        names = [r["table_name"] for r in dbconn.query(
            c, "SELECT table_name FROM information_schema.tables WHERE table_schema = DATABASE()")]
        for name in names:
            if not name.lower().startswith(HIST_PREFIX):
                continue
            tbl = name[len(HIST_PREFIX):]
            tbl = known.get(tbl.lower(), tbl)
            rule = rules.get(tbl.lower()) or {"keep_versions": DEFAULT_KEEP_VERSIONS, "keep_days": DEFAULT_KEEP_DAYS}
            present = sorted(int(r["ver"]) for r in dbconn.query(
                c, f"SELECT DISTINCT ver FROM {_q(name)} WHERE load_id = %s", (int(load_id),)))
            keep = set(present[-int(rule["keep_versions"]):]) if int(rule["keep_versions"]) > 0 else set()
            cutoff = (datetime.now(timezone.utc) - timedelta(days=int(rule["keep_days"]))).isoformat(timespec="seconds")
            drop = [v for v in present if v not in keep or (vers.get(v) or "") < cutoff]
            n = 0
            for v in drop:
                cur = dbconn.execute(c, f"DELETE FROM {_q(name)} WHERE load_id = %s AND ver = %s", (int(load_id), v))
                n += int(cur.rowcount)
            if n:
                out[tbl] = n
    return out


def hist_rows(load_id, tbl, ver, limit=200, offset=0):
    """Rows of one historical version of a table (typed like the snapshot)."""
    with db() as c:
        _ensure(c)
        meta = dbstore._tables_of(c, load_id).get(tbl)
        if not meta:
            return [], [], 0
        cols = [r["col"] for r in meta]
        dbcols = [r["db_col"] for r in meta]
        hn = hist_name(tbl)
        total = int(dbconn.one(c, f"SELECT COUNT(*) AS n FROM {_q(hn)} WHERE load_id = %s AND ver = %s",
                               (int(load_id), int(ver)))["n"])
        rows = dbconn.query(c, f"SELECT idx, `_types`" + "".join(", " + _q(dc) for dc in dbcols)
                               + f" FROM {_q(hn)} WHERE load_id = %s AND ver = %s ORDER BY idx LIMIT %s OFFSET %s",
                            (int(load_id), int(ver), max(1, min(int(limit), 2000)), max(0, int(offset))))
    out = []
    for r in rows:
        tags = r["_types"]
        out.append([dbstore._py_value(tg, r[dc]) for tg, dc in zip(tags, dbcols)])
    return cols, out, total
