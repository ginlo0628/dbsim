"""The base data in MariaDB, and each scenario's delta next to it.

Store snapshot
  When a generation opens (/api/load), the in-memory Store the importer /
  generator built -- every table, control tables and seeded rows included --
  is written to MariaDB, one real table per Store table, one row per Store
  row (``idx`` is the Store row index, so order and identity survive). The
  next start of the server rebuilds the Store from these tables instead of
  re-reading the export folder or re-generating the preset, which is what
  makes the database, not the files, the system of record.

  Cells keep their exact Python type on the way back. A column whose values
  are all ints becomes BIGINT, all numbers DOUBLE, anything else TEXT, and the
  ``_types`` column of every row records one letter per cell (n None, s str,
  i int, f float, b bool, j json-encoded other), so ``load_store`` returns
  byte-for-byte the values ``save_store`` was given. Column names that only
  differ by case (MariaDB folds them) get a trailing underscore; the real
  names live in ``store_tables``.

Delta mirror
  ``scenario_delta`` holds every scenario's overlay (cell, added row, deleted
  row) of the current generation, re-synced from the Scenario object after
  each event. The replayable truth stays the events table (CONTRACTS §46);
  the mirror exists so the delta can be read with plain SQL.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone

import dbconn
from dbconn import db

CHUNK = 2000
RESERVED = {"loads", "scenarios", "events", "audit", "settings", "files",
            "store_tables", "store_meta", "scenario_delta"}
MIRROR_MAX_CELLS = 50_000        # a scenario bigger than this is not mirrored (events still are)

_DDL = [
    """CREATE TABLE IF NOT EXISTS store_tables (
  load_id INT NOT NULL,
  tpos    INT NOT NULL,
  tbl     VARCHAR(191) NOT NULL,
  cpos    INT NOT NULL,
  col     VARCHAR(191) NOT NULL,
  db_col  VARCHAR(191) NOT NULL,
  dbtype  VARCHAR(32) NOT NULL,
  PRIMARY KEY (load_id, tbl, cpos)
) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS store_meta (
  load_id INT NOT NULL,
  `key`   VARCHAR(64) NOT NULL,
  value   LONGTEXT NULL,
  PRIMARY KEY (load_id, `key`)
) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS scenario_delta (
  load_id INT NOT NULL,
  sid     VARCHAR(32) NOT NULL,
  tbl     VARCHAR(191) NOT NULL,
  idx     INT NOT NULL,
  col     VARCHAR(191) NOT NULL,
  kind    VARCHAR(8) NOT NULL,
  value   LONGTEXT NULL,
  PRIMARY KEY (load_id, sid, tbl, idx, col, kind),
  KEY ix_delta_sid (load_id, sid)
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


# ------------------------------------------------------------------- typing

def _tag(v):
    if v is None:
        return "n"
    if isinstance(v, bool):
        return "b"
    if isinstance(v, int):
        return "i"
    if isinstance(v, float):
        return "f"
    if isinstance(v, str):
        return "s"
    return "j"


def _db_value(tag, v, dbtype):
    if tag == "n":
        return None
    if tag == "b":
        return 1 if v else 0
    if tag == "j":
        return json.dumps(v, ensure_ascii=False, default=str)
    if tag == "f" and dbtype == "TEXT":
        return repr(v)
    if tag == "f" and (math.isnan(v) or math.isinf(v)):
        return None                                  # restored from the tag below
    if tag == "i" and dbtype == "TEXT":
        return str(v)
    return v


def _py_value(tag, v):
    if tag == "n":
        return None
    if tag == "s":
        return "" if v is None else str(v)
    if tag == "i":
        return int(v) if v is not None else 0
    if tag == "f":
        if v is None:
            return float("nan")
        return float(v)
    if tag == "b":
        return bool(int(v))
    if tag == "j":
        return json.loads(v) if v is not None else None
    return v


def _column_type(values):
    kinds = set()
    for v in values:
        if v is None or isinstance(v, bool):
            continue
        if isinstance(v, int):
            kinds.add("i")
        elif isinstance(v, float):
            if math.isnan(v) or math.isinf(v):
                return "TEXT"
            kinds.add("f")
        else:
            return "TEXT"
    if not kinds:
        return "TEXT"
    if kinds == {"i"}:
        return "BIGINT"
    return "DOUBLE"


def _db_colnames(cols):
    out, seen = [], {"idx", "_types"}
    for c in cols:
        name = c
        while name.lower() in seen:
            name += "_"
        seen.add(name.lower())
        out.append(name)
    return out


# ------------------------------------------------------------------- store

def has_store(load_id):
    if load_id is None:
        return False
    with db() as c:
        _ensure(c)
        r = dbconn.one(c, "SELECT value FROM store_meta WHERE load_id = %s AND `key` = 'saved_at'",
                       (int(load_id),))
    return r is not None


def get_meta(load_id, key, default=None):
    with db() as c:
        _ensure(c)
        r = dbconn.one(c, "SELECT value FROM store_meta WHERE load_id = %s AND `key` = %s",
                       (int(load_id), key))
    return r["value"] if r is not None else default


def get_gen(load_id):
    raw = get_meta(load_id, "gen")
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def _tables_of(c, load_id):
    rows = dbconn.query(c, "SELECT tpos, tbl, cpos, col, db_col, dbtype FROM store_tables "
                           "WHERE load_id = %s ORDER BY tpos, cpos", (int(load_id),))
    out = {}
    for r in rows:
        out.setdefault(r["tbl"], []).append(r)
    return out


def drop_store(load_id, drop_tables=True):
    """Forget one generation's snapshot (its events stay). The snapshot tables
    carry the Store's own names, so they belong to whichever generation wrote
    them last: ``drop_tables=False`` only forgets the bookkeeping rows."""
    if load_id is None:
        return 0
    with db() as c:
        _ensure(c)
        tables = _tables_of(c, load_id)
        if drop_tables:
            for tbl in tables:
                dbconn.execute(c, f"DROP TABLE IF EXISTS {_q(tbl)}")
        dbconn.execute(c, "DELETE FROM store_tables WHERE load_id = %s", (int(load_id),))
        dbconn.execute(c, "DELETE FROM store_meta WHERE load_id = %s", (int(load_id),))
        dbconn.execute(c, "DELETE FROM scenario_delta WHERE load_id = %s", (int(load_id),))
    return len(tables)


def drop_others(keep_load_id):
    """Only the current generation owns the snapshot tables: older generations'
    bookkeeping rows go, the tables (already rewritten by save_store) stay."""
    with db() as c:
        _ensure(c)
        others = [r["load_id"] for r in dbconn.query(
            c, "SELECT DISTINCT load_id FROM store_meta WHERE load_id <> %s", (int(keep_load_id),))]
    for lid in others:
        drop_store(lid, drop_tables=False)
    return others


def _save_table(c, load_id, tpos, name, t):
    """(Re)write one Store table as the generation's snapshot table."""
    if name.lower() in RESERVED:
        raise ValueError(f"store table {name!r} collides with a system table")
    cols = list(t.colnames)
    dbcols = _db_colnames(cols)
    dbtypes = [_column_type(t.cols[cn]) for cn in cols]
    dbconn.execute(c, f"DROP TABLE IF EXISTS {_q(name)}")
    body = ",\n  ".join(f"{_q(dc)} {ty} NULL" for dc, ty in zip(dbcols, dbtypes))
    dbconn.execute(c, f"CREATE TABLE {_q(name)} (\n  idx INT NOT NULL PRIMARY KEY,\n"
                      f"  `_types` VARCHAR(2048) NOT NULL" + (",\n  " + body if body else "")
                      + "\n) ENGINE=InnoDB")
    dbconn.execute(c, "DELETE FROM store_tables WHERE load_id = %s AND tbl = %s", (int(load_id), name))
    dbconn.executemany(c, "INSERT INTO store_tables (load_id, tpos, tbl, cpos, col, db_col, dbtype) "
                          "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                       [(int(load_id), tpos, name, i, cn, dc, ty)
                        for i, (cn, dc, ty) in enumerate(zip(cols, dbcols, dbtypes))])
    if t.n:
        sql = (f"INSERT INTO {_q(name)} (idx, `_types`" + "".join(", " + _q(dc) for dc in dbcols)
               + ") VALUES (" + ", ".join(["%s"] * (2 + len(cols))) + ")")
        buf = []
        colvals = [t.cols[cn] for cn in cols]
        for idx in range(t.n):
            row = [cv[idx] for cv in colvals]
            tags = "".join(_tag(v) for v in row)
            buf.append((idx, tags) + tuple(_db_value(tg, v, ty) for tg, v, ty in zip(tags, row, dbtypes)))
            if len(buf) >= CHUNK:
                dbconn.executemany(c, sql, buf)
                buf = []
        if buf:
            dbconn.executemany(c, sql, buf)
    return t.n


def save_table(load_id, store, name):
    """§73: rewrite the snapshot of one table after a master refresh
    (its position in store_tables is kept)."""
    t0 = datetime.now()
    t = store.tables[name]
    with db() as c:
        _ensure(c)
        r = dbconn.one(c, "SELECT tpos FROM store_tables WHERE load_id = %s AND tbl = %s LIMIT 1",
                       (int(load_id), name))
        tpos = int(r["tpos"]) if r else list(store.tables).index(name)
        n = _save_table(c, load_id, tpos, name, t)
    try:
        raw = get_meta(load_id, "counts")
        counts = json.loads(raw) if raw else {}
        counts[name] = n
        with db() as c:
            dbconn.execute(c, "INSERT INTO store_meta (load_id, `key`, value) VALUES (%s, 'counts', %s) "
                              "ON DUPLICATE KEY UPDATE value = VALUES(value)", (int(load_id), json.dumps(counts)))
    except (ValueError, TypeError):
        pass
    return {"table": name, "rows": n, "ms": round((datetime.now() - t0).total_seconds() * 1000, 1)}


# section 75: format 2 = GlobalSetting.multi_level_search_rule is a live switch
# (app.CONTROL_FORMAT); snapshots written before it carry no marker
CONTROL_FORMAT = 2


def migrate_controls(store, fmt):
    """Section 75: a snapshot of control format < 2 holds the reference-only
    seed Ignore in GlobalSetting.multi_level_search_rule; reset it to PerPart
    so restoring it does not switch every part's search off. Returns the
    number of cells changed."""
    t = store.tables.get("GlobalSetting")
    if fmt >= CONTROL_FORMAT or t is None or "multi_level_search_rule" not in t.cols:
        return 0
    n = 0
    for i in range(t.n):
        if t.get(i, "multi_level_search_rule") == "Ignore":
            t.set(i, "multi_level_search_rule", "PerPart")
            n += 1
    return n


def save_store(load_id, store, gen=None, preset=None):
    """Write every table of ``store`` as the generation's snapshot."""
    t0 = datetime.now()
    drop_store(load_id, drop_tables=False)       # the tables are rewritten below
    counts = {}
    with db() as c:
        _ensure(c)
        for tpos, (name, t) in enumerate(store.tables.items()):
            counts[name] = _save_table(c, load_id, tpos, name, t)
        meta = {"saved_at": _now(), "preset": preset or "", "counts": json.dumps(counts),
                "control_format": str(CONTROL_FORMAT),
                "gen": json.dumps(gen or {}, ensure_ascii=False, default=str),
                "ms": str(round((datetime.now() - t0).total_seconds() * 1000, 1))}
        dbconn.executemany(c, "INSERT INTO store_meta (load_id, `key`, value) VALUES (%s, %s, %s) "
                              "ON DUPLICATE KEY UPDATE value = VALUES(value)",
                           [(int(load_id), k, v) for k, v in meta.items()])
    return {"tables": len(counts), "rows": sum(counts.values()),
            "ms": round((datetime.now() - t0).total_seconds() * 1000, 1)}


def load_store(load_id):
    """A Store equal to the one ``save_store`` was given."""
    from core.store import Store

    store = Store()
    with db() as c:
        _ensure(c)
        tables = _tables_of(c, load_id)
        if not tables:
            raise LookupError(f"no snapshot for load {load_id}")
        for name, cmeta in tables.items():
            cols = [r["col"] for r in cmeta]
            dbcols = [r["db_col"] for r in cmeta]
            t = store.add_table(name, cols)
            sel = "SELECT idx, `_types`" + "".join(", " + _q(dc) for dc in dbcols) + f" FROM {_q(name)} ORDER BY idx"
            with c.cursor(dbconn.pymysql.cursors.SSCursor) as cur:
                cur.execute(sel)
                expect = 0
                for rec in cur:
                    idx, tags = rec[0], rec[1]
                    if idx != expect:
                        raise LookupError(f"{name}: row {expect} missing in the snapshot")
                    expect += 1
                    row = {cn: _py_value(tg, v) for cn, tg, v in zip(cols, tags, rec[2:])}
                    t.append(row)
    return store


def reconcile_columns(store):
    """Add every column the current schema (input tables in data/schema.py,
    control tables from the knob registry) has and the snapshot lacks, as
    None cells, so a snapshot written before a new knob or column existed
    still loads into a Store the code expects. Returns {table: [added]}."""
    from data.registry import CONTROL_SCHEMA
    from data.schema import SCHEMA

    added = {}
    for name, cols in list(SCHEMA.items()) + list(CONTROL_SCHEMA.items()):
        t = store.tables.get(name)
        if t is None:
            # a table the snapshot predates (section 74 AttributeMap /
            # AttributeMapType): created empty, so the UI and the engine see it
            store.add_table(name, list(cols))
            added[name] = list(cols)
            continue
        for c in cols:
            if c not in t.cols:
                t.colnames.append(c)
                t.cols[c] = [None] * t.n
                added.setdefault(name, []).append(c)
    return added


# ----------------------------------------------------------------- deltas

def sync_delta(load_id, sc):
    """Rewrite one scenario's mirror rows from its overlay."""
    if load_id is None or sc is None:
        return 0
    cells = sum(len(d) for d in sc.overlay.values())
    rows = []
    if cells <= MIRROR_MAX_CELLS:
        for (tbl, col), d in sc.overlay.items():
            for idx, v in d.items():
                rows.append((int(load_id), sc.sid, tbl, int(idx), col, "cell",
                             json.dumps(v, ensure_ascii=False, default=str)))
        for tbl, idxs in sc.added.items():
            for idx in idxs:
                rows.append((int(load_id), sc.sid, tbl, int(idx), "", "added", None))
        for tbl, idxs in sc.deleted.items():
            for idx in idxs:
                rows.append((int(load_id), sc.sid, tbl, int(idx), "", "deleted", None))
    with db() as c:
        _ensure(c)
        dbconn.execute(c, "DELETE FROM scenario_delta WHERE load_id = %s AND sid = %s",
                       (int(load_id), sc.sid))
        for i in range(0, len(rows), CHUNK):
            dbconn.executemany(c, "INSERT INTO scenario_delta (load_id, sid, tbl, idx, col, kind, value) "
                                  "VALUES (%s, %s, %s, %s, %s, %s, %s)", rows[i:i + CHUNK])
    return len(rows)


def sync_all(load_id, scenarios):
    n = 0
    with db() as c:
        _ensure(c)
        dbconn.execute(c, "DELETE FROM scenario_delta WHERE load_id = %s", (int(load_id),))
    for sc in scenarios.values():
        n += sync_delta(load_id, sc)
    return n


def delta_counts(load_id):
    with db() as c:
        _ensure(c)
        return {r["sid"]: {"cells": int(r["cells"]), "added": int(r["added"]), "deleted": int(r["deleted"])}
                for r in dbconn.query(c, "SELECT sid, SUM(kind='cell') AS cells, SUM(kind='added') AS added, "
                                         "SUM(kind='deleted') AS deleted FROM scenario_delta "
                                         "WHERE load_id = %s GROUP BY sid", (int(load_id),))}


def storage_report(load_id):
    """Bytes of the snapshot tables and the mirror (information_schema)."""
    with db() as c:
        _ensure(c)
        names = list(_tables_of(c, load_id)) if load_id is not None else []
        rows = dbconn.query(c, "SELECT table_name AS name, data_length + index_length AS bytes "
                               "FROM information_schema.tables WHERE table_schema = DATABASE()")
    lower = {n.lower(): n for n in names}
    base = {lower[r["name"].lower()]: int(r["bytes"]) for r in rows if r["name"].lower() in lower}
    other = {r["name"]: int(r["bytes"]) for r in rows if r["name"].lower() not in lower}
    return {"base": base, "base_bytes": sum(base.values()), "other": other}
