"""Database bootstrap: create the database and the application user (as root,
once), then the tables (idempotent). Also the loader's bulk insert."""
from __future__ import annotations

import time

from . import config, db
from .schema import DATES, NUMERIC, SCHEMA, all_ddl, all_tables, q


def create_database(name=None, user=None, password=None):
    """Needs the root password from the environment; safe to run twice."""
    name = name or config.DB_NAME
    user = user or config.DB_USER
    password = password if password is not None else config.DB_PASSWORD
    c = db.raw_connect(None, user="root", password=config.DB_ROOT_PASSWORD)
    try:
        db.execute(c, f"CREATE DATABASE IF NOT EXISTS {q(name)} CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
        db.execute(c, "CREATE USER IF NOT EXISTS %s@'127.0.0.1' IDENTIFIED BY %s", (user, password))
        db.execute(c, "CREATE USER IF NOT EXISTS %s@'localhost' IDENTIFIED BY %s", (user, password))
        db.execute(c, f"GRANT ALL PRIVILEGES ON {q(name)}.* TO %s@'127.0.0.1'", (user,))
        db.execute(c, f"GRANT ALL PRIVILEGES ON {q(name)}.* TO %s@'localhost'", (user,))
        db.execute(c, "FLUSH PRIVILEGES")
        c.commit()
    finally:
        c.close()


def create_tables(c):
    for stmt in all_ddl():
        db.execute(c, stmt)


def drop_tables(c):
    for t in reversed(all_tables()):
        db.execute(c, f"DROP TABLE IF EXISTS {q(t)}")


def truncate_all(c):
    for t in all_tables():
        db.execute(c, f"TRUNCATE TABLE {q(t)}")


def _clean(col, v):
    if v is None:
        return None
    if col in NUMERIC:
        if v == "":
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None
    if col in DATES:
        s = str(v).strip()
        return s[:10] if s else None
    if isinstance(v, (int, float)):
        return str(v)
    return v


def bulk_insert(c, table, rows, chunk=2000):
    """rows: iterable of dicts keyed by the schema's column names."""
    cols = SCHEMA[table]
    names = ", ".join(q(k) for k in cols)
    ph = ", ".join(["%s"] * len(cols))
    sql = f"INSERT INTO {q(table)} ({names}) VALUES ({ph})"
    buf, n = [], 0
    for r in rows:
        buf.append(tuple(_clean(k, r.get(k)) for k in cols))
        if len(buf) >= chunk:
            db.executemany(c, sql, buf)
            n += len(buf)
            buf = []
    if buf:
        db.executemany(c, sql, buf)
        n += len(buf)
    return n


def set_meta(c, k, v):
    db.execute(c, "INSERT INTO meta (k, v) VALUES (%s, %s) ON DUPLICATE KEY UPDATE v=VALUES(v)", (k, str(v)))


def get_meta(c, k, default=None):
    r = db.one(c, "SELECT v FROM meta WHERE k=%s", (k,))
    return r["v"] if r else default


def counts(c):
    out = {}
    for t in SCHEMA:
        out[t] = db.one(c, f"SELECT COUNT(*) AS n FROM {q(t)}")["n"]
    return out


def wait_for_server(timeout=60):
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        try:
            cc = db.raw_connect(None, user="root", password=config.DB_ROOT_PASSWORD)
            cc.close()
            return True
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1)
    raise RuntimeError(f"MariaDB not reachable: {last}")
