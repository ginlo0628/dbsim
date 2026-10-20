"""Thin PyMySQL layer. One connection per request (``conn()`` context manager),
autocommit off, dict rows. No cache anywhere: every read is a query."""
from __future__ import annotations

import contextlib
import time

import pymysql
import pymysql.cursors

from . import config


def raw_connect(database=None, user=None, password=None):
    return pymysql.connect(
        host=config.DB_HOST, port=config.DB_PORT,
        user=user or config.DB_USER,
        password=config.DB_PASSWORD if password is None else password,
        database=database,
        charset="utf8mb4", cursorclass=pymysql.cursors.DictCursor,
        autocommit=False, local_infile=False,
    )


@contextlib.contextmanager
def conn(database=None):
    c = raw_connect(database or config.DB_NAME)
    try:
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def query(c, sql, params=()):
    with c.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def one(c, sql, params=()):
    rows = query(c, sql, params)
    return rows[0] if rows else None


def execute(c, sql, params=()):
    with c.cursor() as cur:
        cur.execute(sql, params)
        return cur.rowcount


def executemany(c, sql, rows):
    if not rows:
        return 0
    with c.cursor() as cur:
        return cur.executemany(sql, rows)


def timed(fn, *a, **kw):
    t0 = time.perf_counter()
    out = fn(*a, **kw)
    return out, round((time.perf_counter() - t0) * 1000.0, 2)


def ping() -> dict:
    """Server facts for /api/health."""
    try:
        with conn() as c:
            v = one(c, "SELECT VERSION() AS v, DATABASE() AS db")
            return {"ok": True, "version": v["v"], "database": v["db"]}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}
