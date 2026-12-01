"""MariaDB connection for the DB-backed DeltaSim.

Everything the in-memory edition kept in files or SQLite lives in one MariaDB
database: the persist tables (loads / scenarios / events / audit / settings),
the base data of the current generation (dbstore), each scenario's delta
mirror, and the JSON documents (users, workbooks, control, derived) through
dbfs. Settings come from the environment; ``.env`` next to this file is read
once (git-ignored, holds the credentials).

``DATABASE`` is a module attribute on purpose: tests point it at their own
database the way the file edition pointed paths at a temp directory.
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import os
from pathlib import Path

import pymysql
import pymysql.cursors

ROOT = Path(__file__).resolve().parent


def _load_dotenv() -> None:
    p = ROOT / ".env"
    if not p.is_file():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


_load_dotenv()

HOST = os.environ.get("DBSIM_DB_HOST", "127.0.0.1")
PORT = int(os.environ.get("DBSIM_DB_PORT", "3307"))
DATABASE = os.environ.get("DBSIM_DB_NAME", "dbsim")
USER = os.environ.get("DBSIM_DB_USER", "dbsim")
PASSWORD = os.environ.get("DBSIM_DB_PASSWORD", "")
ROOT_PASSWORD = os.environ.get("DBSIM_DB_ROOT_PASSWORD", "")
# §77: user tables live in "<DATABASE>_app"; SQL worksheets read it through an
# account that may only SELECT there. Its password defaults to one derived from
# the application password (whoever has that one can read everything anyway),
# so no new secret has to be managed.
RO_USER = os.environ.get("DBSIM_DB_RO_USER", "dbsim_ro")
RO_PASSWORD = os.environ.get("DBSIM_DB_RO_PASSWORD") or     hmac.new(PASSWORD.encode("utf-8"), b"dbsim-ro", hashlib.sha256).hexdigest()[:32]


def app_database(name=None):
    """The user-table database next to ``name`` (default: the current one)."""
    return (name or DATABASE) + "_app"


def url() -> str:
    return f"mariadb://{USER}@{HOST}:{PORT}/{DATABASE}"


# the database this process was configured for (tests switch DATABASE to their own)
_CONFIGURED = DATABASE


def _refuse_configured_database_in_tests(database):
    """A test must never open the configured database. tests/conftest.py moves
    the suite to dbsim_test, but a test file kept outside tests/ does not get
    that conftest: its fixtures would load a preset over the live data (this
    happened on 2026-12-01). pytest sets PYTEST_CURRENT_TEST while a test runs."""
    if (database and os.environ.get("PYTEST_CURRENT_TEST") and not _CONFIGURED.endswith("_test")
            and database in (_CONFIGURED, _CONFIGURED + "_app")):
        raise RuntimeError(
            f"a test tried to open the configured database {database!r}; keep test files under tests/ "
            "so tests/conftest.py switches them to dbsim_test")


def raw_connect(database=None, user=None, password=None):
    _refuse_configured_database_in_tests(database)
    return pymysql.connect(
        host=HOST, port=PORT, user=user or USER,
        password=PASSWORD if password is None else password,
        database=database, charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor, autocommit=False, local_infile=False,
    )


class _Tx:
    """`with db() as c:` -- commit on success, roll back on error, always close."""

    def __init__(self, database=None):
        self.database = database

    def __enter__(self):
        self.conn = raw_connect(self.database or DATABASE)
        return self.conn

    def __exit__(self, et, ev, tb):
        try:
            if et is None:
                self.conn.commit()
            else:
                self.conn.rollback()
        finally:
            self.conn.close()
        return False


def db(database=None):
    return _Tx(database)


def query(c, sql, params=()):
    with c.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def one(c, sql, params=()):
    rows = query(c, sql, params)
    return rows[0] if rows else None


def execute(c, sql, params=()):
    """rowcount; ``cur.lastrowid`` is on the returned cursor when needed."""
    with c.cursor() as cur:
        cur.execute(sql, params)
        return cur


def executemany(c, sql, rows):
    if not rows:
        return 0
    with c.cursor() as cur:
        return cur.executemany(sql, rows)


def create_database(name=None, user=None, password=None):
    """As root, once: the database and the application user. Idempotent."""
    name = name or DATABASE
    user = user or USER
    password = PASSWORD if password is None else password
    c = raw_connect(None, user="root", password=ROOT_PASSWORD)
    try:
        execute(c, f"CREATE DATABASE IF NOT EXISTS `{name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
        for host in ("127.0.0.1", "localhost"):
            execute(c, f"CREATE USER IF NOT EXISTS %s@'{host}' IDENTIFIED BY %s", (user, password))
            execute(c, f"GRANT ALL PRIVILEGES ON `{name}`.* TO %s@'{host}'", (user,))
        # §77: the user-table database, and the read-only account of SQL worksheets
        app = app_database(name)
        execute(c, f"CREATE DATABASE IF NOT EXISTS `{app}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
        for host in ("127.0.0.1", "localhost"):
            execute(c, f"GRANT ALL PRIVILEGES ON `{app}`.* TO %s@'{host}'", (user,))
            execute(c, f"CREATE USER IF NOT EXISTS %s@'{host}' IDENTIFIED BY %s", (RO_USER, RO_PASSWORD))
            execute(c, f"ALTER USER %s@'{host}' IDENTIFIED BY %s", (RO_USER, RO_PASSWORD))
            execute(c, f"GRANT SELECT ON `{app}`.* TO %s@'{host}'", (RO_USER,))
        execute(c, "FLUSH PRIVILEGES")
        c.commit()
    finally:
        c.close()


def drop_database(name):
    c = raw_connect(None, user="root", password=ROOT_PASSWORD)
    try:
        execute(c, f"DROP DATABASE IF EXISTS `{name}`")
        execute(c, f"DROP DATABASE IF EXISTS `{app_database(name)}`")
        c.commit()
    finally:
        c.close()


def ping() -> dict:
    try:
        with db() as c:
            v = one(c, "SELECT VERSION() AS v, DATABASE() AS d")
            return {"ok": True, "version": v["v"], "database": v["d"]}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


@contextlib.contextmanager
def using(database):
    """Temporarily switch the module's DATABASE (tests)."""
    global DATABASE
    old = DATABASE
    DATABASE = database
    try:
        yield
    finally:
        DATABASE = old
