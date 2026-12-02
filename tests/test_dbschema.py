# -*- coding: utf-8 -*-
"""§86 acceptance: the admin catalogue of every MariaDB table -- purpose and
DDL -- on dbsim_test / dbsim_test_app."""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ["DELTASIM_AUTOLOAD"] = "0"

import dbcatalog  # noqa: E402
import dbconn  # noqa: E402
import master  # noqa: E402
import usertables as UT  # noqa: E402
from tests.test_api_v7 import admin, anon, env, loaded, login, planner  # noqa: E402,F401

ADMIN = {"username": "admin", "role": "admin"}
NOTES = {"name": "cat_notes", "label": "Planner notes", "description": "One remark per part and month",
         "key": ["Part", "Month"],
         "columns": [{"name": "Part", "type": "text"}, {"name": "Month", "type": "month"},
                     {"name": "Remark", "type": "long_text"}]}


@pytest.fixture(scope="module", autouse=True)
def _fresh_app_db():
    with dbconn.db(dbconn.app_database()) as c:
        dbconn.execute(c, "SET FOREIGN_KEY_CHECKS=0")
        for r in dbconn.query(c, "SHOW TABLES"):
            dbconn.execute(c, "DROP TABLE IF EXISTS `%s`" % list(r.values())[0])
    UT._ready.clear()
    yield


def _physical(database):
    with dbconn.db(database) as c:
        return {r["n"].lower() for r in dbconn.query(
            c, "SELECT table_name AS n FROM information_schema.tables WHERE table_schema = %s", (database,))}


def _columns(c, table):
    return [(r["n"].lower(), r["t"]) for r in dbconn.query(
        c, "SELECT column_name AS n, column_type AS t FROM information_schema.columns "
           "WHERE table_schema = DATABASE() AND LOWER(table_name) = LOWER(%s) ORDER BY ordinal_position", (table,))]


def test_every_fixed_table_says_what_it_is_for():
    code = dbcatalog.code_ddl()
    assert set(code) == set(dbcatalog.FIXED), "a module's fixed table and dbcatalog.FIXED must list the same names"
    groups = {g["key"]: g for g in dbcatalog.GROUPS}
    for name, (group, purpose) in dbcatalog.FIXED.items():
        assert groups[group]["db"] == code[name][0] and not groups[group]["generated"], name
        assert len(purpose["en"]) > 20 and len(purpose["zh"]) > 10, name
        assert code[name][1].startswith("CREATE TABLE IF NOT EXISTS") and code[name][1].endswith(";"), name
    assert "ADD COLUMN IF NOT EXISTS base_ver" in code["scenarios"][1]        # the ALTER the module runs is kept
    for g in dbcatalog.GROUPS:
        assert g["label"]["zh"] and g["desc"]["zh"] and g["created"]["zh"], g["key"]
        assert bool(g.get("template")) == g["generated"] and bool(g.get("name_rule")) == g["generated"], g["key"]


def test_catalog_is_the_database(admin, loaded):
    UT.create_table(json.loads(json.dumps(NOTES)), ADMIN)
    out = admin.get("/api/admin/dbschema")
    assert out.status_code == 200, out.text
    assert dbconn.PASSWORD not in out.text and dbconn.RO_PASSWORD not in out.text
    out = out.json()
    main, app = dbconn.DATABASE, dbconn.app_database()
    assert (main, app) == ("dbsim_test", "dbsim_test_app")
    assert [(d["name"], d["role"], d["exists"]) for d in out["databases"]] == [(main, "main", True), (app, "app", True)]
    assert out["server"]["version"]

    tables = out["tables"]
    for db in (main, app):                                   # every physical table is listed, once
        listed = [t["name"].lower() for t in tables if t["db"] == db and t["exists"]]
        assert sorted(listed) == sorted(_physical(db)), db
    assert out["counts"]["tables"] == sum(1 for t in tables if t["exists"]) == len(_physical(main)) + len(_physical(app))
    assert out["counts"]["other"] == 0 and not any(g["key"] == "other" for g in out["groups"])
    by = {(t["role"], t["name"]): t for t in tables}
    assert len(by) == len(tables)
    for t in tables:
        assert t["purpose"]["en"] and t["purpose"]["zh"], t["name"]
        assert "AUTO_INCREMENT=" not in t["ddl"] and t["ddl"].endswith(";"), t["name"]
        if t["exists"]:
            assert t["source"] == "database" and t["ddl"].startswith("CREATE TABLE `%s` (" % t["name"]), t["name"]
            assert t["columns"] > 0
        else:
            assert t["source"] == "code" and t["fixed"] and t["ddl"].startswith("CREATE TABLE IF NOT EXISTS"), t["name"]
    # every fixed table is on the page whether or not the database has it yet, in the declared order
    fixed = [t["name"] for t in tables if t["fixed"]]
    assert fixed == list(dbcatalog.FIXED)
    assert by[("main", "loads")]["group"] == "gen" and by[("main", "plan_run")]["exists"]
    assert "base_ver" in by[("main", "scenarios")]["ddl"]
    # snapshot tables carry the Store's own spelling and the registry's description
    part = by[("main", "Part")]
    assert part["group"] == "snapshot" and not part["fixed"] and "`idx` int(11) NOT NULL" in part["ddl"]
    assert part["purpose"]["zh"].startswith("料號主檔") and part["note"] is None
    snap = [t for t in tables if t["group"] == "snapshot"]
    assert len(snap) == len(appmod_store_tables()) and all(t["exists"] for t in snap)
    # a user table brings its own label and description; its key is the note
    notes = by[("app", "cat_notes")]
    assert notes["group"] == "usertable" and notes["purpose"]["zh"] == "Planner notes — One remark per part and month"
    assert notes["note"]["en"] == "Business key: Part, Month" and "UNIQUE KEY `uk_key`" in notes["ddl"]
    assert by[("app", "_tables")]["group"] == "ut_meta" and by[("app", "_tables")]["fixed"]
    # groups: counts add up, generated families explain their rule even when they have no table
    g = {x["key"]: x for x in out["groups"]}
    assert sum(x["tables"] for x in g.values()) == out["counts"]["tables"]
    assert g["usertable"]["tables"] == 1 and g["snapshot"]["tables"] == len(snap)
    assert g["hist"]["template"].startswith("CREATE TABLE `hist_<Table>`") and g["hist"]["name_rule"] == "hist_<Table>"
    assert g["gen"]["template"] is None and g["gen"]["module"] == "persist.py"
    # the setup statements name both databases and leave the passwords as placeholders
    for lang in ("en", "zh"):
        sql = out["setup_sql"][lang]
        assert f"CREATE DATABASE IF NOT EXISTS `{main}`" in sql and f"CREATE DATABASE IF NOT EXISTS `{app}`" in sql
        assert "IDENTIFIED BY '<DBSIM_DB_PASSWORD>'" in sql and f"GRANT SELECT ON `{app}`.*" in sql


def appmod_store_tables():
    import app as appmod

    return list(appmod.ST.store.tables)


def test_copied_ddl_builds_the_same_table(admin, loaded):
    """What the page hands over is runnable: paste it under another name and
    the copy has the same columns."""
    tables = admin.get("/api/admin/dbschema").json()["tables"]
    done = 0
    for t in tables:
        if not t["exists"] or "CONSTRAINT" in t["ddl"]:          # a foreign-key name is unique per database
            continue
        copy = "zz_" + t["name"].lower().lstrip("_")
        head = "CREATE TABLE `%s` (" % t["name"]
        with dbconn.db(t["db"]) as c:
            dbconn.execute(c, "DROP TABLE IF EXISTS `%s`" % copy)
            dbconn.execute(c, "CREATE TABLE `%s` (" % copy + t["ddl"][len(head):].rstrip(";"))
            try:
                assert _columns(c, copy) == _columns(c, t["name"]), t["name"]
            finally:
                dbconn.execute(c, "DROP TABLE IF EXISTS `%s`" % copy)
        done += 1
    assert done >= len(tables) - 3 - sum(1 for t in tables if not t["exists"])   # all but scenarios / events / audit


def test_generated_families_and_missing_tables(admin, loaded):
    made = master.ensure_stage({"Part": ["id", "Name", "Site"]})
    assert made == ["Part"]
    with dbconn.db() as c:
        dbconn.execute(c, "CREATE TABLE zz_stranger (x INT)")
        dbconn.execute(c, "DROP TABLE IF EXISTS master_retention")
    try:
        out = admin.get("/api/admin/dbschema").json()
        by = {(t["role"], t["name"]): t for t in out["tables"]}
        stage = by[("main", "stage_Part")]
        assert stage["group"] == "stage" and "`_batch` varchar(64)" in stage["ddl"] and "Part" in stage["purpose"]["en"]
        stranger = by[("main", "zz_stranger")]
        assert stranger["group"] == "other" and not stranger["fixed"] and out["counts"]["other"] == 1
        assert [g["key"] for g in out["groups"]][-1] == "other"
        gone = by[("main", "master_retention")]
        assert not gone["exists"] and gone["source"] == "code" and gone["rows"] is None and out["counts"]["missing"] >= 1
        assert gone["ddl"].startswith("CREATE TABLE IF NOT EXISTS master_retention (") and gone["note"]["zh"]
    finally:
        with dbconn.db() as c:
            dbconn.execute(c, "DROP TABLE IF EXISTS zz_stranger")
            dbconn.execute(c, "DROP TABLE IF EXISTS `stage_part`")
        master._ready.clear()                                    # master_retention comes back on next use


def test_requires_admin(anon, planner, loaded):
    assert anon.get("/api/admin/dbschema").status_code == 401
    assert planner.get("/api/admin/dbschema").status_code == 403
