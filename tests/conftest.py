"""Tests run against their own database (``dbsim_test``) on the same MariaDB;
the small preset is loaded once per session."""
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["DBSIM_DB_NAME"] = "dbsim_test"

from dbsim import admin, config, db, loader  # noqa: E402
from dbsim.scenario import ensure_base  # noqa: E402
import app as APP  # noqa: E402  (ours, before the loader puts DeltaSim on sys.path)

assert config.DB_NAME == "dbsim_test"


@pytest.fixture(scope="session", autouse=True)
def database():
    admin.wait_for_server(30)
    admin.create_database("dbsim_test")
    with db.conn() as c:
        admin.drop_tables(c)
        admin.create_tables(c)
        ensure_base(c)
    loader.load("small", 42)
    yield


@pytest.fixture
def client():
    from fastapi.testclient import TestClient
    return TestClient(APP.app)


@pytest.fixture
def conn():
    with db.conn() as c:
        yield c
