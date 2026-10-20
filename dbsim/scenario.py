"""Scenarios as rows plus deltas, entirely in the database.

``s0`` is the base: its data IS the base tables. A branch ``sN`` has a
``parent_sid``; its data is the parent's view with the branch's ``T_delta``
rows laid on top. A chain can be any depth; the nearest ancestor that touched
a row wins (``FIELD(sid, root..leaf)``).

``view_sql(table, chain)`` returns a SELECT that yields the scenario's effective
rows of ``table`` -- used as a derived table by every read and by the balance
query, so nothing is ever materialised in Python.
"""
from __future__ import annotations

import json
import time

from . import db
from .schema import BASE_SID, DATES, NUMERIC, SCHEMA, q


# ----------------------------------------------------------------- scenarios
def list_scenarios(c):
    rows = db.query(c, "SELECT sid, name, parent_sid, owner, description, changes, "
                       "DATE_FORMAT(created_at, '%%Y-%%m-%%dT%%H:%%i:%%s') AS created_at, "
                       "DATE_FORMAT(updated_at, '%%Y-%%m-%%dT%%H:%%i:%%s') AS updated_at "
                       "FROM scenario ORDER BY created_at, sid")
    return rows


def get_scenario(c, sid):
    return db.one(c, "SELECT sid, name, parent_sid, owner, description, changes FROM scenario WHERE sid=%s", (sid,))


def chain_of(c, sid) -> list[str]:
    """[root, ..., sid]; raises KeyError when the sid does not exist."""
    out = []
    cur = sid
    seen = set()
    while cur is not None and cur not in seen:
        seen.add(cur)
        row = db.one(c, "SELECT sid, parent_sid FROM scenario WHERE sid=%s", (cur,))
        if row is None:
            raise KeyError(sid)
        out.append(row["sid"])
        cur = row["parent_sid"]
    out.reverse()
    return out


def next_sid(c) -> str:
    row = db.one(c, "SELECT MAX(CAST(SUBSTRING(sid, 2) AS UNSIGNED)) AS n FROM scenario WHERE sid REGEXP '^s[0-9]+$'")
    n = (row["n"] or 0) + 1
    return f"s{n}"


def create_scenario(c, name, parent_sid=BASE_SID, owner="", description=None):
    if get_scenario(c, parent_sid) is None:
        raise KeyError(parent_sid)
    sid = next_sid(c)
    db.execute(c, "INSERT INTO scenario (sid, name, parent_sid, owner, description) VALUES (%s,%s,%s,%s,%s)",
               (sid, name, parent_sid, owner, description))
    return get_scenario(c, sid)


def delete_scenario(c, sid):
    """Drops the scenario and its descendants with their delta rows."""
    if sid == BASE_SID:
        raise ValueError("base")
    kids = db.query(c, "SELECT sid FROM scenario WHERE parent_sid=%s", (sid,))
    for k in kids:
        delete_scenario(c, k["sid"])
    for t in SCHEMA:
        db.execute(c, f"DELETE FROM {q(t + '_delta')} WHERE sid=%s", (sid,))
    db.execute(c, "DELETE FROM scenario WHERE sid=%s", (sid,))


def ensure_base(c, name="Enterprise Data"):
    if get_scenario(c, BASE_SID) is None:
        db.execute(c, "INSERT INTO scenario (sid, name, parent_sid, owner) VALUES (%s,%s,NULL,'system')",
                   (BASE_SID, name))


# ------------------------------------------------------------------- views
def _in(sids):
    return "(" + ",".join("'" + s.replace("'", "") + "'" for s in sids) + ")"


def _field(sids):
    return "FIELD(d2.sid," + ",".join("'" + s.replace("'", "") + "'" for s in sids) + ")"


def view_sql(table: str, chain: list[str]) -> str:
    """SELECT of the effective rows of ``table`` for a scenario chain.

    chain = [s0] -> the base table as is. Otherwise base rows nobody in the
    chain touched, plus the upsert row of the chain member closest to the leaf
    for every touched id (a delete closest to the leaf hides the row)."""
    cols = ", ".join(q(cc) for cc in SCHEMA[table])
    deltas = [s for s in chain if s != BASE_SID]
    if not deltas:
        return f"SELECT {cols} FROM {q(table)}"
    t, d = q(table), q(table + "_delta")
    ins = _in(deltas)
    nearest = (f"(SELECT d2.sid FROM {d} d2 WHERE d2.id = d.id AND d2.sid IN {ins} "
               f"ORDER BY {_field(deltas)} DESC LIMIT 1)")
    return (f"SELECT {', '.join('b.' + q(cc) for cc in SCHEMA[table])} FROM {t} b "
            f"WHERE NOT EXISTS (SELECT 1 FROM {d} x WHERE x.id = b.id AND x.sid IN {ins})\n"
            f"UNION ALL\n"
            f"SELECT {', '.join('d.' + q(cc) for cc in SCHEMA[table])} FROM {d} d "
            f"WHERE d.sid IN {ins} AND d.op = 'upsert' AND d.sid = {nearest}")


def rows(c, table, chain, limit=200, offset=0, where="", params=()):
    """Page of the effective rows (``where`` is a trusted fragment over column names)."""
    if table not in SCHEMA:
        raise KeyError(table)
    sql = f"SELECT * FROM ({view_sql(table, chain)}) v"
    if where:
        sql += " WHERE " + where
    sql += " ORDER BY v.id LIMIT %s OFFSET %s"
    return db.query(c, sql, tuple(params) + (int(limit), int(offset)))


def count(c, table, chain, where="", params=()):
    sql = f"SELECT COUNT(*) AS n FROM ({view_sql(table, chain)}) v"
    if where:
        sql += " WHERE " + where
    return db.one(c, sql, tuple(params))["n"]


def get_row(c, table, chain, rid):
    sql = f"SELECT * FROM ({view_sql(table, chain)}) v WHERE v.id = %s"
    return db.one(c, sql, (rid,))


# ------------------------------------------------------------------- edits
def _coerce(col, val):
    if val is None or val == "":
        return None if (col in NUMERIC or col in DATES) else val
    if col in NUMERIC:
        return float(val)
    return str(val)


def _serial(row):
    out = {}
    for k, v in row.items():
        if hasattr(v, "isoformat"):
            v = v.isoformat()
        out[k] = v
    return out


def set_cell(c, sid, chain, table, rid, col, val):
    """Change one cell. On the base this writes the base table; on a branch it
    writes (or extends) the branch's delta row for that id, recording which
    columns differ from the parent's view in ``cols``."""
    if table not in SCHEMA or col not in SCHEMA[table] or col == "id":
        raise KeyError(f"{table}.{col}")
    val = _coerce(col, val)
    if sid == BASE_SID:
        n = db.execute(c, f"UPDATE {q(table)} SET {q(col)} = %s WHERE id = %s", (val, rid))
        if n == 0 and get_row(c, table, chain, rid) is None:
            raise KeyError(rid)
        _bump(c, sid)
        return {"table": table, "id": rid, "col": col, "val": val, "delta": False}
    parent_chain = chain[:-1]
    parent_row = get_row(c, table, parent_chain, rid)
    mine = db.one(c, f"SELECT * FROM {q(table + '_delta')} WHERE sid=%s AND id=%s", (sid, rid))
    if mine is None:
        if parent_row is None:
            raise KeyError(rid)
        base = dict(parent_row)
        changed = []
    else:
        base = {k: mine[k] for k in SCHEMA[table]}
        changed = json.loads(mine["cols"] or "[]") if mine["cols"] else []
    base[col] = val
    if parent_row is not None:
        changed = sorted(set(k for k in base if base[k] != parent_row.get(k)) & set(SCHEMA[table]))
    else:
        changed = sorted(SCHEMA[table])      # an inserted row: every column is new
    if parent_row is not None and not changed:
        # back to the parent's values: the delta row disappears
        db.execute(c, f"DELETE FROM {q(table + '_delta')} WHERE sid=%s AND id=%s", (sid, rid))
    else:
        _upsert_delta(c, sid, table, base, "upsert", changed)
    _bump(c, sid)
    return {"table": table, "id": rid, "col": col, "val": val, "delta": True, "cols": changed}


def insert_row(c, sid, chain, table, row):
    if table not in SCHEMA:
        raise KeyError(table)
    rid = row.get("id")
    if not rid:
        raise ValueError("id")
    if get_row(c, table, chain, rid) is not None:
        raise ValueError("exists")
    full = {k: _coerce(k, row.get(k)) for k in SCHEMA[table]}
    if sid == BASE_SID:
        cols = ", ".join(q(k) for k in SCHEMA[table])
        ph = ", ".join(["%s"] * len(SCHEMA[table]))
        db.execute(c, f"INSERT INTO {q(table)} ({cols}) VALUES ({ph})", tuple(full[k] for k in SCHEMA[table]))
    else:
        _upsert_delta(c, sid, table, full, "upsert", sorted(SCHEMA[table]))
    _bump(c, sid)
    return full


def delete_row(c, sid, chain, table, rid):
    if table not in SCHEMA:
        raise KeyError(table)
    if get_row(c, table, chain, rid) is None:
        raise KeyError(rid)
    if sid == BASE_SID:
        db.execute(c, f"DELETE FROM {q(table)} WHERE id=%s", (rid,))
    else:
        parent_row = get_row(c, table, chain[:-1], rid)
        if parent_row is None:
            # the row only existed in this branch: forget it
            db.execute(c, f"DELETE FROM {q(table + '_delta')} WHERE sid=%s AND id=%s", (sid, rid))
        else:
            _upsert_delta(c, sid, table, {k: None for k in SCHEMA[table]} | {"id": rid}, "delete", [])
    _bump(c, sid)


def _upsert_delta(c, sid, table, full, op, changed):
    cols = SCHEMA[table]
    names = ", ".join(["`sid`", "`op`", "`cols`"] + [q(k) for k in cols])
    ph = ", ".join(["%s"] * (3 + len(cols)))
    upd = ", ".join([f"`op`=VALUES(`op`)", "`cols`=VALUES(`cols`)"] + [f"{q(k)}=VALUES({q(k)})" for k in cols])
    db.execute(c, f"INSERT INTO {q(table + '_delta')} ({names}) VALUES ({ph}) ON DUPLICATE KEY UPDATE {upd}",
               (sid, op, json.dumps(changed)) + tuple(full.get(k) for k in cols))


def _bump(c, sid):
    db.execute(c, "UPDATE scenario SET changes = changes + 1 WHERE sid=%s", (sid,))


# ------------------------------------------------------------------- deltas
def delta_summary(c, sid):
    """What the branch stores: rows and changed cells per table."""
    out = {"sid": sid, "tables": [], "rows": 0, "cells": 0, "inserted": 0, "deleted": 0}
    if sid == BASE_SID:
        return out
    for t in SCHEMA:
        r = db.one(c, f"SELECT COUNT(*) AS n, "
                      f"COALESCE(SUM(CASE WHEN op='upsert' THEN JSON_LENGTH(cols) ELSE 0 END),0) AS cells, "
                      f"SUM(op='delete') AS deleted "
                      f"FROM {q(t + '_delta')} WHERE sid=%s", (sid,))
        if r["n"]:
            out["tables"].append({"table": t, "rows": int(r["n"]), "cells": int(r["cells"]), "deleted": int(r["deleted"] or 0)})
            out["rows"] += int(r["n"])
            out["cells"] += int(r["cells"])
            out["deleted"] += int(r["deleted"] or 0)
    return out


def delta_rows(c, sid, limit=200):
    out = []
    for t in SCHEMA:
        for r in db.query(c, f"SELECT * FROM {q(t + '_delta')} WHERE sid=%s ORDER BY id LIMIT %s", (sid, int(limit))):
            r = _serial(r)
            r["table"] = t
            r["cols"] = json.loads(r["cols"]) if r.get("cols") else []
            out.append(r)
    return out


def serial_rows(rows_):
    return [_serial(r) for r in rows_]


def now_ms(t0):
    return round((time.perf_counter() - t0) * 1000.0, 2)
