"""MariaDB persistence: load generations, scenario metadata, the replayable
event log and the audit trail (CONTRACTS.md §46–§47).

Same functions, same return shapes as the SQLite edition; only the engine
changed. Every function opens its own short-lived connection (dbconn.db()), so
the module is safe under FastAPI's thread pool. The database is
``dbconn.DATABASE`` and is looked up at call time on purpose: tests point it at
their own database, exactly like the file edition pointed DB_PATH at a temp
directory (``DB_PATH`` is kept as an informational attribute so that code and
tests which read or assign it keep working).

Tables
  loads      one row per /api/load generation: id, preset, loaded_at, by
  scenarios  per (load_id, sid): name, owner, parent, description, status
             active|committed|discarded|archived, created/updated/committed/
             discarded_at, changes, created_by
  events     the replayable log: load_id, ts, user, sid, kind, payload(JSON)
  audit      §39 audit, persisted: load_id (NULL before any load), ts, user,
             kind, detail, sid
  settings   key/value (last_load_id)
"""
import csv
import io
import json
from datetime import datetime, timezone

import dbconn
from dbconn import db

DB_PATH = dbconn.url()        # informational; the real target is dbconn.DATABASE

STATUSES = ("active", "committed", "discarded", "archived")
EVENT_KINDS = ("branch", "change", "demand", "patch", "commit", "discard",
               "demand_convert", "demand_publish", "casd_publish",
               "refresh", "update",           # §73: master refresh (s0) / scenario update
               "rows")                        # §76: whole-row inserts
# the kinds that show up as rows of a scenario's change log / the admin change query
CHANGE_KINDS = ("change", "demand", "demand_convert", "demand_publish", "casd_publish", "rows")
_CHANGE_KINDS_SQL = "(" + ", ".join(f"'{k}'" for k in CHANGE_KINDS) + ")"
AUDIT_COLUMNS = ("id", "ts", "user", "kind", "detail", "sid", "load_id")
CHANGE_COLUMNS = ("id", "ts", "user", "sid", "scenario", "scenario_status", "kind",
                  "table", "key", "col", "before", "after", "recomputed", "load_id")
SCENARIO_COLUMNS = ("id", "load_id", "preset", "sid", "name", "owner", "parent", "description",
                    "status", "created_at", "updated_at", "committed_at", "discarded_at",
                    "changes", "created_by", "base_ver")
MAX_LIMIT = 1000
CSV_MAX_ROWS = 50_000

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS loads (
  id        INT AUTO_INCREMENT PRIMARY KEY,
  preset    VARCHAR(191) NOT NULL,
  loaded_at VARCHAR(40) NOT NULL,
  `by`      VARCHAR(191) NOT NULL DEFAULT ''
) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS scenarios (
  id           INT AUTO_INCREMENT PRIMARY KEY,
  load_id      INT NOT NULL,
  sid          VARCHAR(32) NOT NULL,
  name         VARCHAR(255) NOT NULL DEFAULT '',
  owner        VARCHAR(191) NOT NULL DEFAULT '',
  parent       VARCHAR(32) NULL,
  description  TEXT NOT NULL,
  status       VARCHAR(16) NOT NULL DEFAULT 'active',
  created_at   VARCHAR(40) NOT NULL,
  updated_at   VARCHAR(40) NOT NULL,
  committed_at VARCHAR(40) NULL,
  discarded_at VARCHAR(40) NULL,
  changes      INT NOT NULL DEFAULT 0,
  created_by   VARCHAR(191) NOT NULL DEFAULT '',
  UNIQUE KEY ux_load_sid (load_id, sid),
  KEY ix_scenarios_load (load_id, status),
  CONSTRAINT fk_scenarios_load FOREIGN KEY (load_id) REFERENCES loads(id)
) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS events (
  id      INT AUTO_INCREMENT PRIMARY KEY,
  load_id INT NOT NULL,
  ts      VARCHAR(40) NOT NULL,
  `user`  VARCHAR(191) NOT NULL DEFAULT '',
  sid     VARCHAR(32) NOT NULL,
  kind    VARCHAR(32) NOT NULL,
  payload LONGTEXT NOT NULL,
  KEY ix_events_load_ts (load_id, ts, id),
  KEY ix_events_load_sid (load_id, sid),
  CONSTRAINT fk_events_load FOREIGN KEY (load_id) REFERENCES loads(id)
) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS audit (
  id      INT AUTO_INCREMENT PRIMARY KEY,
  load_id INT NULL,
  ts      VARCHAR(40) NOT NULL,
  `user`  VARCHAR(191) NOT NULL DEFAULT '',
  kind    VARCHAR(64) NOT NULL,
  detail  TEXT NOT NULL,
  sid     VARCHAR(32) NULL,
  KEY ix_audit_ts (ts, id),
  CONSTRAINT fk_audit_load FOREIGN KEY (load_id) REFERENCES loads(id)
) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS settings (
  `key` VARCHAR(191) PRIMARY KEY,
  value TEXT NULL
) ENGINE=InnoDB""",
    # §73: the master-data version a scenario reads (0 = the load itself)
    "ALTER TABLE scenarios ADD COLUMN IF NOT EXISTS base_ver INT NOT NULL DEFAULT 0",
]
TABLES = ("audit", "events", "scenarios", "loads", "settings")

_ready = set()        # database names whose schema has been ensured


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- connection

def ensure_schema(c=None):
    key = dbconn.DATABASE
    if key in _ready:
        return
    if c is None:
        with db() as c2:
            for stmt in SCHEMA:
                dbconn.execute(c2, stmt)
    else:
        for stmt in SCHEMA:
            dbconn.execute(c, stmt)
    _ready.add(key)


def init():
    """Create the schema (idempotent)."""
    ensure_schema()


def reset():
    """Tests: empty every persist table of the current database."""
    ensure_schema()
    with db() as c:
        dbconn.execute(c, "SET FOREIGN_KEY_CHECKS=0")
        for t in TABLES:
            dbconn.execute(c, f"TRUNCATE TABLE `{t}`")
        dbconn.execute(c, "SET FOREIGN_KEY_CHECKS=1")


def _q(c, sql, params=()):
    ensure_schema(c)
    return dbconn.query(c, sql, params)


def _one(c, sql, params=()):
    rows = _q(c, sql, params)
    return rows[0] if rows else None


def _x(c, sql, params=()):
    ensure_schema(c)
    return dbconn.execute(c, sql, params)


def _row(r):
    return dict(r) if r is not None else None


# -------------------------------------------------------------------- loads

def new_load(preset, by=""):
    """Open a new load generation and make it the last one."""
    ts = now_iso()
    with db() as c:
        cur = _x(c, "INSERT INTO loads (preset, loaded_at, `by`) VALUES (%s, %s, %s)",
                 (preset, ts, by or ""))
        lid = int(cur.lastrowid)
        _x(c, "INSERT INTO settings (`key`, value) VALUES ('last_load_id', %s) "
              "ON DUPLICATE KEY UPDATE value = VALUES(value)", (str(lid),))
    return lid


def get_load(load_id):
    if load_id is None:
        return None
    with db() as c:
        return _row(_one(c, "SELECT id, preset, loaded_at, `by` FROM loads WHERE id = %s",
                         (int(load_id),)))


def last_load():
    """The generation `settings.last_load_id` points at (falls back to the
    newest row when the setting is missing)."""
    with db() as c:
        r = _one(c, "SELECT value FROM settings WHERE `key` = 'last_load_id'")
        if r is not None and str(r["value"]).isdigit():
            row = _one(c, "SELECT id, preset, loaded_at, `by` FROM loads WHERE id = %s",
                       (int(r["value"]),))
            if row is not None:
                return _row(row)
        return _row(_one(c, "SELECT id, preset, loaded_at, `by` FROM loads ORDER BY id DESC LIMIT 1"))


def _load_exists(c, load_id):
    return load_id is not None and \
        _one(c, "SELECT 1 AS x FROM loads WHERE id = %s", (int(load_id),)) is not None


# ---------------------------------------------------------------- scenarios

_SC_FIELDS = ("name", "owner", "parent", "description", "status", "created_at", "updated_at",
              "committed_at", "discarded_at", "changes", "created_by", "base_ver")


def upsert_scenario(load_id, sid, **fields):
    """Insert the (load_id, sid) row or update the given fields of it."""
    bad = set(fields) - set(_SC_FIELDS)
    if bad:
        raise ValueError(f"unknown scenario fields {sorted(bad)}")
    ts = now_iso()
    with db() as c:
        row = _one(c, "SELECT id FROM scenarios WHERE load_id = %s AND sid = %s",
                   (int(load_id), sid))
        if row is None:
            vals = {"name": "", "owner": "", "parent": None, "description": "",
                    "status": "active", "created_at": ts, "updated_at": ts,
                    "committed_at": None, "discarded_at": None, "changes": 0,
                    "created_by": "", "base_ver": 0}
            vals.update({k: v for k, v in fields.items() if v is not None or k in
                         ("parent", "committed_at", "discarded_at")})
            cols = ["load_id", "sid"] + list(vals)
            cur = _x(c, f"INSERT INTO scenarios ({', '.join('`' + k + '`' for k in cols)}) VALUES "
                        f"({', '.join('%s' for _ in cols)})",
                     [int(load_id), sid] + list(vals.values()))
            return int(cur.lastrowid)
        if fields:
            sets = ", ".join(f"`{k}` = %s" for k in fields)
            _x(c, f"UPDATE scenarios SET {sets} WHERE id = %s",
               list(fields.values()) + [row["id"]])
        return int(row["id"])


def get_scenario(load_id, sid):
    if load_id is None:
        return None
    with db() as c:
        return _row(_one(c, "SELECT * FROM scenarios WHERE load_id = %s AND sid = %s",
                         (int(load_id), sid)))


def scenario_meta(load_id):
    """{sid: row} for one generation."""
    if load_id is None:
        return {}
    with db() as c:
        return {r["sid"]: dict(r) for r in
                _q(c, "SELECT * FROM scenarios WHERE load_id = %s ORDER BY id", (int(load_id),))}


def set_scenario_status(load_id, sid, status, ts=None):
    if status not in STATUSES:
        raise ValueError(f"bad status {status!r}")
    ts = ts or now_iso()
    extra = ""
    if status == "committed":
        extra = ", committed_at = %s"
    elif status == "discarded":
        extra = ", discarded_at = %s"
    params = [status, ts] + ([ts] if extra else []) + [int(load_id), sid]
    with db() as c:
        _x(c, f"UPDATE scenarios SET status = %s, updated_at = %s{extra} "
              "WHERE load_id = %s AND sid = %s", params)


def bump_changes(load_id, sid, n=1, ts=None):
    ts = ts or now_iso()
    with db() as c:
        _x(c, "UPDATE scenarios SET changes = changes + %s, updated_at = %s "
              "WHERE load_id = %s AND sid = %s", (int(n), ts, int(load_id), sid))


def touch_scenario(load_id, sid, ts=None):
    with db() as c:
        _x(c, "UPDATE scenarios SET updated_at = %s WHERE load_id = %s AND sid = %s",
           (ts or now_iso(), int(load_id), sid))


def archive_load(load_id, ts=None):
    """Mark a generation's live scenarios archived; returns how many."""
    if load_id is None:
        return 0
    with db() as c:
        cur = _x(c, "UPDATE scenarios SET status = 'archived', updated_at = %s "
                    "WHERE load_id = %s AND status IN ('active', 'committed')",
                 (ts or now_iso(), int(load_id)))
        return cur.rowcount


# ------------------------------------------------------------------- events

def add_event(load_id, user, sid, kind, payload):
    if kind not in EVENT_KINDS:
        raise ValueError(f"bad event kind {kind!r}")
    with db() as c:
        cur = _x(c, "INSERT INTO events (load_id, ts, `user`, sid, kind, payload) "
                    "VALUES (%s, %s, %s, %s, %s, %s)",
                 (int(load_id), now_iso(), user or "", sid, kind,
                  json.dumps(payload or {}, ensure_ascii=False, default=str)))
        return int(cur.lastrowid)


def _parse(ev):
    d = dict(ev)
    try:
        d["payload"] = json.loads(d.get("payload") or "{}")
    except ValueError:
        d["payload"] = {}
    return d


def events_for_load(load_id):
    """Every event of one generation in replay order (ts, then id)."""
    with db() as c:
        return [_parse(r) for r in
                _q(c, "SELECT * FROM events WHERE load_id = %s ORDER BY ts, id", (int(load_id),))]


def scenario_changes(load_id, sid, limit=200):
    """§36 change log of one scenario, newest first: change and demand events
    flattened to {ts, user, table, key, col, before, after, recomputed}."""
    if load_id is None:
        return []
    with db() as c:
        rows = _q(c, "SELECT * FROM events WHERE load_id = %s AND sid = %s "
                     f"AND kind IN {_CHANGE_KINDS_SQL} ORDER BY ts DESC, id DESC LIMIT %s",
                  (int(load_id), sid, int(limit)))
    out = []
    for r in rows:
        p = _parse(r)["payload"]
        out.append({"ts": r["ts"], "user": r["user"], "table": p.get("table"),
                    "key": p.get("key"), "col": p.get("col"), "before": p.get("before"),
                    "after": p.get("after"), "recomputed": p.get("recomputed", 0)})
    return out


# -------------------------------------------------------------------- audit

def add_audit(load_id, user, kind, detail, sid=None):
    with db() as c:
        lid = int(load_id) if _load_exists(c, load_id) else None
        cur = _x(c, "INSERT INTO audit (load_id, ts, `user`, kind, detail, sid) "
                    "VALUES (%s, %s, %s, %s, %s, %s)",
                 (lid, now_iso(), user or "", kind, detail or "", sid or None))
        return int(cur.lastrowid)


# ------------------------------------------------------------------ queries

def _scope(clauses, params, col, load_id, all_loads):
    """load=current keeps rows of the current generation plus rows that belong
    to no generation (login, user admin); load=all keeps everything."""
    if all_loads:
        return
    if load_id is None:
        clauses.append(f"{col} IS NULL")
    else:
        clauses.append(f"({col} = %s OR {col} IS NULL)")
        params.append(int(load_id))


def _time(clauses, params, col, since, until):
    since, until = (since or "").strip(), (until or "").strip()
    if since:
        clauses.append(f"{col} >= %s")
        params.append(since)
    if until:
        clauses.append(f"{col} <= %s")
        params.append(until + "T23:59:59" if len(until) == 10 else until)


def _page(limit, offset):
    return max(1, min(int(limit or 100), CSV_MAX_ROWS)), max(0, int(offset or 0))


def query_audit(load_id=None, all_loads=False, user="", kind="", sid="", q="",
                since="", until="", limit=100, offset=0):
    """(rows newest first, total) over the audit table."""
    clauses, params = [], []
    _scope(clauses, params, "load_id", load_id, all_loads)
    for col, val in (("`user`", user), ("kind", kind), ("sid", sid)):
        if val:
            clauses.append(f"{col} = %s")
            params.append(val)
    if q:
        clauses.append("detail LIKE %s")
        params.append(f"%{q}%")
    _time(clauses, params, "ts", since, until)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    lim, off = _page(limit, offset)
    with db() as c:
        total = _one(c, f"SELECT COUNT(*) AS n FROM audit{where}", params)["n"]
        rows = [dict(r) for r in _q(c,
            f"SELECT id, ts, `user`, kind, detail, sid, load_id FROM audit{where} "
            f"ORDER BY ts DESC, id DESC LIMIT %s OFFSET %s", params + [lim, off])]
    return rows, int(total)


# JSON_EXTRACT keeps the payload's JSON typing (a number stays a number, a
# string a string, null -> NULL), which is what SQLite's json_extract returned
_CHANGE_SELECT = """
SELECT e.id, e.ts, e.`user`, e.sid, s.name AS scenario, s.status AS scenario_status, e.kind,
       JSON_EXTRACT(e.payload, '$.table')      AS `table`,
       JSON_EXTRACT(e.payload, '$.key')        AS `key`,
       JSON_EXTRACT(e.payload, '$.col')        AS col,
       JSON_EXTRACT(e.payload, '$.before')     AS `before`,
       JSON_EXTRACT(e.payload, '$.after')      AS `after`,
       JSON_EXTRACT(e.payload, '$.recomputed') AS recomputed,
       e.load_id
FROM events e
LEFT JOIN scenarios s ON s.load_id = e.load_id AND s.sid = e.sid
"""
_JSON_COLS = ("table", "key", "col", "before", "after", "recomputed")


def _unjson(row):
    out = dict(row)
    for k in _JSON_COLS:
        v = out.get(k)
        if v is None:
            continue
        try:
            out[k] = json.loads(v)
        except (TypeError, ValueError):
            pass
    return out


def query_changes(load_id=None, all_loads=False, user="", sid="", table="", key="", col="",
                  q="", since="", until="", limit=100, offset=0):
    """(rows newest first, total) over change/demand events, with the scenario's
    name and status joined in -- discarded and archived ones included."""
    clauses, params = [f"e.kind IN {_CHANGE_KINDS_SQL}"], []
    _scope(clauses, params, "e.load_id", load_id, all_loads)
    for expr, val in (("e.`user`", user), ("e.sid", sid),
                      ("JSON_VALUE(e.payload, '$.table')", table),
                      ("JSON_VALUE(e.payload, '$.key')", key),
                      ("JSON_VALUE(e.payload, '$.col')", col)):
        if val:
            clauses.append(f"{expr} = %s")
            params.append(val)
    if q:
        like = f"%{q}%"
        clauses.append("(JSON_VALUE(e.payload, '$.key') LIKE %s OR "
                       "JSON_VALUE(e.payload, '$.col') LIKE %s OR "
                       "JSON_VALUE(e.payload, '$.before') LIKE %s OR "
                       "JSON_VALUE(e.payload, '$.after') LIKE %s OR "
                       "JSON_VALUE(e.payload, '$.table') LIKE %s)")
        params.extend([like] * 5)
    _time(clauses, params, "e.ts", since, until)
    where = " WHERE " + " AND ".join(clauses)
    lim, off = _page(limit, offset)
    with db() as c:
        total = _one(c, f"SELECT COUNT(*) AS n FROM events e{where}", params)["n"]
        rows = [_unjson(r) for r in _q(c,
            f"{_CHANGE_SELECT}{where} ORDER BY e.ts DESC, e.id DESC LIMIT %s OFFSET %s",
            params + [lim, off])]
    return rows, int(total)


def query_scenarios(load_id=None, all_loads=False, status="all"):
    clauses, params = [], []
    if not all_loads:
        if load_id is None:
            return []
        clauses.append("s.load_id = %s")
        params.append(int(load_id))
    if status and status != "all":
        clauses.append("s.status = %s")
        params.append(status)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    with db() as c:
        return [dict(r) for r in _q(c,
            "SELECT s.id, s.load_id, l.preset, s.sid, s.name, s.owner, s.parent, s.description, "
            "s.status, s.created_at, s.updated_at, s.committed_at, s.discarded_at, s.changes, "
            f"s.created_by, s.base_ver FROM scenarios s JOIN loads l ON l.id = s.load_id{where} "
            "ORDER BY s.load_id DESC, s.id", params)]


# ----------------------------------------------------------------- settings

def get_setting(key, default=None):
    with db() as c:
        r = _one(c, "SELECT value FROM settings WHERE `key` = %s", (key,))
        return r["value"] if r is not None else default


def set_setting(key, value):
    with db() as c:
        _x(c, "INSERT INTO settings (`key`, value) VALUES (%s, %s) "
              "ON DUPLICATE KEY UPDATE value = VALUES(value)",
           (key, None if value is None else str(value)))


# -------------------------------------------------------------------- stats

def stats():
    """Same keys as before (path / size_bytes / journal_mode / counts) so the
    admin card renders unchanged; path is the MariaDB URL, journal_mode the
    storage engine, size the data + index bytes of the whole database."""
    with db() as c:
        counts = {t: int(_one(c, f"SELECT COUNT(*) AS n FROM `{t}`")["n"])
                  for t in ("loads", "scenarios", "events", "audit")}
        size = _one(c, "SELECT COALESCE(SUM(data_length + index_length), 0) AS b "
                       "FROM information_schema.tables WHERE table_schema = DATABASE()")["b"]
        ver = _one(c, "SELECT VERSION() AS v")["v"]
    return {"path": dbconn.url(), "size_bytes": int(size), "journal_mode": f"InnoDB ({ver})",
            "counts": counts}


def to_csv(columns, rows):
    """UTF-8 with BOM so Excel opens Chinese text correctly."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(columns)
    for r in rows:
        w.writerow(["" if r.get(k) is None else r.get(k) for k in columns])
    return ("﻿" + buf.getvalue()).encode("utf-8")
