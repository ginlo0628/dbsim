"""JSON documents in MariaDB behind a Path-shaped handle.

The file edition kept users.json, workbooks.json, control*.json, the derived
definitions and their snapshots as files under data/ and touched them through
a handful of pathlib calls (read_text / write_text / exists / with_name /
parent.mkdir / unlink / os.replace). ``DbPath`` offers exactly those calls on
top of one table::

    files(name VARCHAR(191) PRIMARY KEY, body LONGTEXT, updated_at)

so the modules keep their code and tests keep pointing the constants at real
temp-directory Paths. ``replace(src, dst)`` is the os.replace stand-in that
works for both kinds of handle (an atomic file write becomes one UPDATE).

A document that is not in the database yet but ships with the repository
under data/ is read from there the first time (seed), so a fresh database
starts from the same users / workbooks / control values the file edition had.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

import dbconn
from dbconn import db

ROOT = Path(__file__).resolve().parent
SEED_DIR = ROOT / "data"

_DDL = """CREATE TABLE IF NOT EXISTS files (
  name       VARCHAR(191) NOT NULL PRIMARY KEY,
  body       LONGTEXT NULL,
  updated_at VARCHAR(40) NOT NULL
) ENGINE=InnoDB"""
_ready = set()


def _ensure(c):
    if dbconn.DATABASE not in _ready:
        dbconn.execute(c, _DDL)
        _ready.add(dbconn.DATABASE)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read(name):
    """Body text or None when the document does not exist."""
    with db() as c:
        _ensure(c)
        r = dbconn.one(c, "SELECT body FROM files WHERE name = %s", (name,))
    if r is not None:
        return r["body"]
    seed = SEED_DIR / name
    if seed.is_file():
        try:
            body = seed.read_text(encoding="utf-8-sig")
        except OSError:
            return None
        write(name, body)
        return body
    return None


def write(name, body):
    with db() as c:
        _ensure(c)
        dbconn.execute(c, "INSERT INTO files (name, body, updated_at) VALUES (%s, %s, %s) "
                          "ON DUPLICATE KEY UPDATE body = VALUES(body), updated_at = VALUES(updated_at)",
                       (name, body, _now()))


def exists(name):
    with db() as c:
        _ensure(c)
        if dbconn.one(c, "SELECT 1 AS x FROM files WHERE name = %s", (name,)) is not None:
            return True
    return (SEED_DIR / name).is_file()


def delete(name):
    with db() as c:
        _ensure(c)
        dbconn.execute(c, "DELETE FROM files WHERE name = %s", (name,))


def updated_at(name):
    with db() as c:
        _ensure(c)
        r = dbconn.one(c, "SELECT updated_at FROM files WHERE name = %s", (name,))
    return r["updated_at"] if r else None


def listing():
    with db() as c:
        _ensure(c)
        return dbconn.query(c, "SELECT name, LENGTH(body) AS bytes, updated_at FROM files ORDER BY name")


class _Dir:
    """``path.parent`` of a DbPath: mkdir is a no-op."""

    def __init__(self, prefix):
        self.prefix = prefix

    def mkdir(self, parents=False, exist_ok=False):
        return None

    def __truediv__(self, name):
        return DbPath(f"{self.prefix}/{name}" if self.prefix else str(name))

    def __str__(self):
        return f"{dbconn.url()}/files/{self.prefix}"


class _Stat:
    def __init__(self, ts):
        try:
            dt = datetime.fromisoformat(ts) if ts else None
        except ValueError:
            dt = None
        self.st_mtime_ns = int(dt.timestamp() * 1e9) if dt else 0
        self.st_size = 0


class DbPath:
    """A pathlib.Path look-alike whose text lives in the files table."""

    __slots__ = ("name",)

    def __init__(self, name):
        self.name = str(name).replace("\\", "/").lstrip("/")

    # ---- pathlib surface
    @property
    def parent(self):
        return _Dir(self.name.rsplit("/", 1)[0] if "/" in self.name else "")

    @property
    def stem(self):
        return self.name.rsplit("/", 1)[-1].rsplit(".", 1)[0]

    def with_name(self, name):
        return self.parent / name

    def __truediv__(self, name):
        return DbPath(f"{self.name}/{name}")

    def exists(self):
        return exists(self.name)

    def is_file(self):
        return exists(self.name)

    def is_dir(self):
        return False

    def mkdir(self, parents=False, exist_ok=False):
        return None

    def read_text(self, encoding="utf-8", errors=None):
        body = read(self.name)
        if body is None:
            raise FileNotFoundError(self.name)
        return body

    def write_text(self, text, encoding="utf-8", errors=None, newline=None):
        write(self.name, text)
        return len(text)

    def unlink(self, missing_ok=False):
        if not missing_ok and not exists(self.name):
            raise FileNotFoundError(self.name)
        delete(self.name)

    def stat(self):
        ts = updated_at(self.name)
        if ts is None and not exists(self.name):
            raise FileNotFoundError(self.name)
        return _Stat(ts)

    def __str__(self):
        return f"{dbconn.url()}/files/{self.name}"

    def __repr__(self):
        return f"DbPath({self.name!r})"

    def __eq__(self, other):
        return isinstance(other, DbPath) and other.name == self.name

    def __hash__(self):
        return hash(("DbPath", self.name))


def is_db(p):
    return isinstance(p, DbPath)


def replace(src, dst):
    """os.replace for files and DbPaths alike: the temp document's body moves
    under the real name in one UPDATE and the temp row disappears."""
    if is_db(src) or is_db(dst):
        body = src.read_text() if is_db(src) else Path(src).read_text(encoding="utf-8")
        if is_db(dst):
            dst.write_text(body)
        else:
            Path(dst).write_text(body, encoding="utf-8")
        if is_db(src):
            delete(src.name)
        else:
            os.remove(src)
        return
    os.replace(src, dst)


def as_path(p):
    """``Path(p)`` for anything that is not already a DbPath."""
    return p if is_db(p) else Path(p)
