# -*- coding: utf-8 -*-
"""§77 acceptance: user tables, batches, import / export, undo, the SQL guard,
the read-only account, ref_ copies and SQL worksheets with pivot write-back.

Runs on dbsim_test / dbsim_test_app (conftest creates both, plus dbsim_ro).
Numbers in the assertions are worked out by hand from the rows each test writes.
"""
import io
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ["DELTASIM_AUTOLOAD"] = "0"

import dbconn  # noqa: E402
import usertables as UT  # noqa: E402
from tests.test_api_v7 import admin, anon, env, loaded, login, planner  # noqa: E402,F401

from fastapi.testclient import TestClient  # noqa: E402
import app as appmod  # noqa: E402

ADMIN = {"username": "admin", "role": "admin"}
PLANNER = {"username": "planner", "role": "planner"}
AM = {"username": "am", "role": "am"}

FORECAST = {
    "name": "fc_test", "label": "Forecast", "key": ["Part", "Month"],
    "columns": [
        {"name": "Part", "type": "text", "label": "Part"},
        {"name": "Month", "type": "month"},
        {"name": "Qty", "type": "number", "min": 0, "label": "Quantity"},
        {"name": "Site", "type": "text", "choices": ["F12", "F14"]},
        {"name": "Note", "type": "text"},
    ],
}


@pytest.fixture(scope="module", autouse=True)
def _fresh_app_db():
    with dbconn.db(dbconn.app_database()) as c:
        dbconn.execute(c, "SET FOREIGN_KEY_CHECKS=0")
        for r in dbconn.query(c, "SHOW TABLES"):
            dbconn.execute(c, "DROP TABLE IF EXISTS `%s`" % list(r.values())[0])
    UT._ready.clear()
    yield


def fresh(spec=FORECAST, name=None):
    body = json.loads(json.dumps(spec))
    if name:
        body["name"] = name
    try:
        UT.drop_table(body["name"], body["name"])
    except UT.UTError:
        pass
    return UT.create_table(body, ADMIN)


def seed(name="fc_test"):
    ops = [{"op": "upsert", "row": {"Part": p, "Month": m, "Qty": q, "Site": "F12"}}
           for p, m, q in (("A1", "2026-12", 100), ("A1", "2027-01", 110), ("B2", "2026-12", 50))]
    r = UT.apply_batch(name, ops, ADMIN, dry_run=False)
    assert r["ok"] and r["inserted"] == 3, r
    return r


def rows(name="fc_test"):
    return {(r["Part"], r["Month"]): r for r in UT.query_rows(name)["rows"]}


# ------------------------------------------------------------------- schema

def test_create_table_builds_unique_business_key():
    t = fresh()
    assert t["rows"] == 0 and t["key"] == ["Part", "Month"]
    assert [c["required"] for c in t["columns"][:2]] == [True, True]       # key columns become required
    with dbconn.db(dbconn.app_database()) as c:
        idx = dbconn.query(c, "SHOW INDEX FROM fc_test WHERE Key_name='uk_key'")
    assert [i["Column_name"] for i in idx] == ["Part", "Month"]


@pytest.mark.parametrize("bad, key", [
    ({"name": "ref_x"}, "ut.bad_table_name"),
    ({"name": "1abc"}, "ut.bad_table_name"),
    ({"columns": [{"name": "A", "type": "money"}]}, "ut.bad_type"),
    ({"columns": [{"name": "A"}, {"name": "a"}]}, "ut.dup_column"),
    ({"key": ["Nope"]}, "ut.key_not_column"),
    ({"columns": []}, "ut.no_columns"),
])
def test_create_table_rejects_bad_specs(bad, key):
    body = {**json.loads(json.dumps(FORECAST)), "name": "bad_spec", **bad}
    with pytest.raises(UT.UTError) as e:
        UT.create_table(body, ADMIN)
    assert e.value.key == key


def test_alter_adds_drops_and_checks_type_changes():
    fresh(name="alt_test")
    seed("alt_test")
    UT.alter_table("alt_test", {"add_columns": [{"name": "Price", "type": "number"}]}, ADMIN)
    UT.apply_batch("alt_test", [{"op": "update", "key": {"Part": "A1", "Month": "2026-12"},
                                 "set": {"Note": "x1"}}], ADMIN, dry_run=False)
    with pytest.raises(UT.UTError) as e:          # "x1" is not a number
        UT.alter_table("alt_test", {"update_columns": [{"name": "Note", "type": "int"}]}, ADMIN)
    assert e.value.key == "ut.type_change_bad"
    with pytest.raises(UT.UTError) as e:
        UT.alter_table("alt_test", {"drop_columns": ["Month"]}, ADMIN)
    assert e.value.key == "ut.drop_key_column"
    with pytest.raises(UT.UTError) as e:          # A1 appears twice
        UT.alter_table("alt_test", {"key": ["Part"]}, ADMIN)
    assert e.value.key == "ut.key_not_unique"
    t = UT.alter_table("alt_test", {"drop_columns": ["Note"], "label": "Alt"}, ADMIN)
    assert [c["name"] for c in t["columns"]] == ["Part", "Month", "Qty", "Site", "Price"]
    assert t["label"] == "Alt" and t["rows"] == 3


# ------------------------------------------------------------------- batches

def test_dry_run_writes_nothing_and_write_records_a_batch():
    fresh()
    ops = [{"op": "upsert", "row": {"Part": "A1", "Month": "2026/12", "Qty": "1,200"}}]
    r = UT.apply_batch("fc_test", ops, ADMIN, dry_run=True)
    assert r["ok"] and r["inserted"] == 1 and r["batch_id"] is None
    assert UT.table_info("fc_test")["rows"] == 0
    r = UT.apply_batch("fc_test", ops, ADMIN, dry_run=False, note="first")
    assert r["batch_id"] and rows()[("A1", "2026-12")]["Qty"] == 1200.0     # month and number normalised
    b = UT.batch_detail(r["batch_id"])
    assert b["batch"]["kind"] == "edit" and b["batch"]["note"] == "first" and b["changes"][0]["op"] == "insert"


def test_one_bad_cell_rejects_the_whole_batch():
    fresh()
    seed()
    ops = [{"op": "upsert", "row": {"Part": "A1", "Month": "2026-12", "Qty": 999}},
           {"op": "upsert", "row": {"Part": "C3", "Month": "2026-12", "Qty": "abc"}},
           {"op": "insert", "row": {"Part": "D4", "Month": "2026-12", "Qty": -1}},
           {"op": "insert", "row": {"Part": "E5", "Month": "2026-12", "Site": "F99"}}]
    r = UT.apply_batch("fc_test", ops, ADMIN, dry_run=False)
    assert not r["ok"] and r["batch_id"] is None
    assert sorted((e["i"], e["col"]) for e in r["errors"]) == [(1, "Qty"), (2, "Qty"), (3, "Site")]
    assert rows()[("A1", "2026-12")]["Qty"] == 100.0                       # first op not written either


def test_upsert_matches_on_key_and_counts_unchanged():
    fresh()
    seed()
    ops = [{"op": "upsert", "row": {"Part": "A1", "Month": "2026-12", "Qty": 100}},   # same value
           {"op": "upsert", "row": {"Part": "B2", "Month": "2026-12", "Qty": 55}},
           {"op": "upsert", "row": {"Part": "B2", "Month": "2027-01", "Qty": 60}}]
    r = UT.apply_batch("fc_test", ops, ADMIN, dry_run=False)
    assert (r["inserted"], r["updated"], r["unchanged"]) == (1, 1, 1)
    assert rows()[("B2", "2026-12")]["Qty"] == 55.0 and len(rows()) == 4


def test_stale_old_value_is_a_conflict():
    fresh()
    seed()
    r = UT.apply_batch("fc_test", [{"op": "update", "key": {"Part": "A1", "Month": "2026-12"},
                                    "set": {"Qty": 120}, "old": {"Qty": 90}}], ADMIN, dry_run=False)
    assert not r["ok"] and r["errors"][0]["col"] == "Qty"
    r = UT.apply_batch("fc_test", [{"op": "update", "key": {"Part": "A1", "Month": "2026-12"},
                                    "set": {"Qty": 120}, "old": {"Qty": 100}}], ADMIN, dry_run=False)
    assert r["ok"] and rows()[("A1", "2026-12")]["Qty"] == 120.0


def test_duplicate_keys_and_key_swaps_are_refused():
    fresh()
    seed()
    r = UT.apply_batch("fc_test", [{"op": "insert", "row": {"Part": "A1", "Month": "2026-12"}}], ADMIN)
    assert not r["ok"] and "A1" in r["errors"][0]["message"]
    ids = {k: v["_id"] for k, v in rows().items()}
    swap = [{"op": "update", "_id": ids[("A1", "2026-12")], "set": {"Part": "B2"}},
            {"op": "update", "_id": ids[("B2", "2026-12")], "set": {"Part": "A1"}}]
    r = UT.apply_batch("fc_test", swap, ADMIN, dry_run=False)
    assert not r["ok"] and r["errors"][-1]["message"] == UT.msg("ut.key_swap")
    # moving A1 away first and B2 into its place is an order problem, not a swap
    chain = [{"op": "update", "_id": ids[("B2", "2026-12")], "set": {"Part": "A1"}},
             {"op": "update", "_id": ids[("A1", "2026-12")], "set": {"Part": "Z9"}}]
    r = UT.apply_batch("fc_test", chain, ADMIN, dry_run=False)
    assert r["ok"], r["errors"]
    assert set(rows()) == {("Z9", "2026-12"), ("A1", "2026-12"), ("A1", "2027-01")}


def test_bulk_multiplies_matching_rows_and_undo_restores():
    fresh()
    seed()
    r = UT.bulk_update("fc_test", ADMIN, {"Qty": {"op": "mul", "value": 1.1, "round": 2}},
                       where=[{"col": "Part", "op": "=", "value": "A1"}], dry_run=False)
    assert r["matched"] == 2 and r["updated"] == 2
    got = rows()
    assert (got[("A1", "2026-12")]["Qty"], got[("A1", "2027-01")]["Qty"], got[("B2", "2026-12")]["Qty"]) \
        == (110.0, 121.0, 50.0)
    u = UT.undo_batch(r["batch_id"], ADMIN)
    assert u["ok"] and u["updated"] == 2
    assert rows()[("A1", "2026-12")]["Qty"] == 100.0
    with pytest.raises(UT.UTError) as e:
        UT.undo_batch(r["batch_id"], ADMIN)
    assert e.value.key == "ut.batch_undone"


def test_undo_refuses_when_rows_changed_since():
    fresh()
    first = seed()
    UT.apply_batch("fc_test", [{"op": "update", "key": {"Part": "B2", "Month": "2026-12"}, "set": {"Qty": 7}}],
                   ADMIN, dry_run=False)
    u = UT.undo_batch(first["batch_id"], ADMIN)          # would delete B2, which changed since
    assert not u["ok"] and len(u["conflicts"]) == 1
    assert len(rows()) == 3


def test_undo_of_a_delete_reinserts_the_same_row():
    fresh()
    seed()
    rid = rows()[("B2", "2026-12")]["_id"]
    d = UT.apply_batch("fc_test", [{"op": "delete", "_id": rid}], ADMIN, dry_run=False)
    assert d["deleted"] == 1 and len(rows()) == 2
    UT.undo_batch(d["batch_id"], ADMIN)
    assert rows()[("B2", "2026-12")]["_id"] == rid


def test_edit_roles_gate_writes():
    fresh()
    with pytest.raises(UT.UTError) as e:
        UT.apply_batch("fc_test", [], AM)
    assert e.value.status == 403
    UT.alter_table("fc_test", {"edit_roles": ["am"]}, ADMIN)
    assert UT.apply_batch("fc_test", [], AM)["ok"]


def test_lookup_column_checks_values():
    fresh(name="parts_test", spec={"name": "parts_test", "key": ["Part"],
                                   "columns": [{"name": "Part", "type": "text"}]})
    UT.apply_batch("parts_test", [{"op": "insert", "row": {"Part": "A1"}}], ADMIN, dry_run=False)
    fresh(name="lk_test", spec={"name": "lk_test", "key": ["Part"],
                                "columns": [{"name": "Part", "type": "text",
                                             "lookup": {"table": "parts_test", "column": "Part"}}]})
    r = UT.apply_batch("lk_test", [{"op": "insert", "row": {"Part": "A1"}},
                                   {"op": "insert", "row": {"Part": "NOPE"}}], ADMIN, dry_run=False)
    assert not r["ok"] and r["errors"][0]["col"] == "Part" and "NOPE" in r["errors"][0]["message"]
    assert UT.options("lk_test", "Part")["values"] == ["A1"]


# ------------------------------------------------------------ import / export

def _xlsx(rows_):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    for r in rows_:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_import_upserts_by_key_deletes_marked_rows_and_ignores_unknown_columns():
    fresh()
    seed()
    data = _xlsx([["Part", "Month", "Quantity", "Remark", "_delete"],      # Quantity = label of Qty
                  ["A1", "2026-12", 150, "x", None],
                  ["C3", "2027-02", 30, None, None],
                  ["B2", "2026-12", None, None, 1],
                  [None, None, None, None, None]])
    r = UT.import_rows("fc_test", "fc.xlsx", data, ADMIN, dry_run=True)
    assert (r["inserted"], r["updated"], r["deleted"], r["rows_read"]) == (1, 1, 1, 3)
    assert r["ignored_columns"] == ["Remark"] and len(rows()) == 3
    r = UT.import_rows("fc_test", "fc.xlsx", data, ADMIN, dry_run=False)
    got = rows()
    assert set(got) == {("A1", "2026-12"), ("A1", "2027-01"), ("C3", "2027-02")}
    assert got[("A1", "2026-12")]["Qty"] == 150.0
    assert UT.batch_detail(r["batch_id"])["batch"]["kind"] == "import"


def test_export_round_trips_through_import():
    fresh()
    seed()
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(UT.export_xlsx("fc_test")))
    ws = wb["data"]
    head = [c.value for c in ws[1]]
    assert head == ["_id", "Part", "Month", "Qty", "Site", "Note"] and ws.max_row == 4
    ws.cell(2, 4).value = 999                                   # first row Qty
    buf = io.BytesIO()
    wb.save(buf)
    r = UT.import_rows("fc_test", "back.xlsx", buf.getvalue(), ADMIN, dry_run=False)
    assert (r["inserted"], r["updated"], r["unchanged"]) == (0, 1, 2)


def test_csv_import_reads_utf8_and_cp950():
    fresh()
    text = "Part,Month,Qty,Note\nA1,2026-12,5,備註\n"
    for enc in ("utf-8-sig", "cp950"):
        r = UT.import_rows("fc_test", "x.csv", text.encode(enc), ADMIN, dry_run=True)
        assert r["ok"] and r["inserted"] == 1 and r["preview"][0]["after"]["Note"] == "備註"


# ----------------------------------------------------------------------- SQL

@pytest.mark.parametrize("sql, key", [
    ("DELETE FROM fc_test", "ut.sql_select_only"),
    ("SELECT 1; DROP TABLE fc_test", "ut.sql_one_statement"),
    ("SELECT /*! 1 */ 2", "ut.sql_exec_comment"),
    ("SELECT * INTO OUTFILE '/tmp/x' FROM fc_test", "ut.sql_select_only"),
    ("   ", "ut.sql_empty"),
])
def test_sql_guard_refuses(sql, key):
    with pytest.raises(UT.UTError) as e:
        UT.scan_sql(sql)
    assert e.value.key == key


def test_sql_guard_honours_quotes_and_comments():
    stmt, idents = UT.scan_sql("SELECT ';' AS x, `ref_Part`.Name FROM ref_Part -- DELETE\n;  ")
    assert stmt.endswith("-- DELETE") and UT.sql_refs(idents) == ["Part"]


def test_sql_runs_read_only_and_cannot_reach_the_planning_database():
    fresh()
    seed()
    r = UT.run_sql("SELECT Part, SUM(Qty) AS q FROM fc_test GROUP BY Part ORDER BY Part")
    assert r["columns"] == ["Part", "q"] and r["rows"] == [["A1", 210.0], ["B2", 50.0]]
    with pytest.raises(UT.UTError) as e:
        UT.run_sql(f"SELECT * FROM `{dbconn.DATABASE}`.files")
    assert e.value.key == "ut.sql_error"
    conn = UT._ro_connect()                      # the account itself cannot write either
    try:
        with conn.cursor() as cur, pytest.raises(Exception):
            cur.execute("DELETE FROM fc_test")
    finally:
        conn.close()


def test_sql_row_cap_marks_truncated():
    fresh()
    seed()
    r = UT.run_sql("SELECT * FROM fc_test ORDER BY Qty DESC", limit=2)
    assert len(r["rows"]) == 2 and r["truncated"] and r["rows"][0][3] == 110.0


class FakeRefs:
    def __init__(self):
        self.version, self.copies = 1, 0

    def resolve(self, n):
        return "Thing" if n.lower() == "thing" else None

    def stamp(self, n):
        return str(self.version)

    def rows(self, n):
        self.copies += 1
        return ["Name", "id", "Id", "Qty"], [["a", 1, 7, 1.5], ["b", 2, 8, None]], "Name"


def test_ref_copies_only_when_the_stamp_moves():
    fake = FakeRefs()
    r = UT.run_sql("SELECT Name, Id_, Qty FROM ref_thing ORDER BY Name", provider=fake)
    assert r["rows"] == [["a", 7, 1.5], ["b", 8, None]] and fake.copies == 1   # Id collides with id -> Id_
    UT.run_sql("SELECT COUNT(*) FROM ref_Thing", provider=fake)
    assert fake.copies == 1
    fake.version = 2
    r = UT.run_sql("SELECT COUNT(*) FROM ref_Thing", provider=fake)
    assert fake.copies == 2 and r["refs"][0]["copied"]
    with pytest.raises(UT.UTError) as e:
        UT.run_sql("SELECT * FROM ref_nothing", provider=fake)
    assert e.value.key == "ut.unknown_ref"


# ------------------------------------------------------------------- the API

PIVOT_SHEET = {
    "kind": "sql", "name": "fc pivot",
    "sql": "SELECT Part, Month, Qty FROM fc_test",
    "crosstab": {"rows": ["Part"], "cols": ["Month"], "totals": True,
                 "values": [{"col": "Qty", "agg": "sum", "edit": {"table": "fc_test", "column": "Qty"}}]},
}


def test_api_ddl_is_admin_only_and_sql_sheet_validates_on_save(admin, planner):
    fresh()
    r = planner.post("/api/ut", json={**FORECAST, "name": "nope_test"})
    assert r.status_code == 403
    r = admin.post("/api/worksheets", json={"kind": "sql", "name": "bad", "sql": "DROP TABLE fc_test"})
    assert r.status_code == 400
    r = admin.get("/api/ut")
    assert r.status_code == 200 and "fc_test" in [t["name"] for t in r.json()["tables"]]


def test_api_pivot_is_editable_and_writes_back(admin):
    fresh()
    seed()
    ws = admin.post("/api/worksheets", json=PIVOT_SHEET).json()
    out = admin.post("/api/sqlsheet/run", json={"id": ws["id"]}).json()
    assert out["layout"] == "pivot" and out["cols"] == ["2026-12", "2027-01"]
    assert out["editable"][0] == {"table": "fc_test", "column": "Qty", "keys": {"Part": "Part", "Month": "Month"}}
    a1 = next(d for d in out["data"] if d["keys"] == ["A1"])
    assert a1["cells"]["2026-12"] == [100.0] and a1["total"] == [210.0]
    w = admin.post("/api/sqlsheet/write", json={"id": ws["id"], "dry_run": False, "changes": [
        {"keys": ["A1"], "col": "2026-12", "vi": 0, "old": 100, "new": 130},
        {"keys": ["B2"], "col": "2027-01", "vi": 0, "old": None, "new": 40}]}).json()
    assert w["ok"] and (w["batches"][0]["updated"], w["batches"][0]["inserted"]) == (1, 1)
    out = admin.post("/api/sqlsheet/run", json={"id": ws["id"]}).json()
    assert out["grand_total"] == [130.0 + 110.0 + 50.0 + 40.0]
    stale = admin.post("/api/sqlsheet/write", json={"id": ws["id"], "dry_run": False, "changes": [
        {"keys": ["A1"], "col": "2026-12", "vi": 0, "old": 100, "new": 1}]}).json()
    assert not stale["ok"] and rows()[("A1", "2026-12")]["Qty"] == 130.0


def test_api_pivot_is_read_only_when_grain_or_key_do_not_fit(admin):
    fresh()
    seed()
    dup = {**PIVOT_SHEET, "sql": "SELECT f.Part, f.Month, f.Qty FROM fc_test f JOIN fc_test g ON g.Part = f.Part"}
    ws = admin.post("/api/worksheets", json=dup).json()
    out = admin.post("/api/sqlsheet/run", json={"id": ws["id"]}).json()
    assert out["editable"][0] is None and "2" in out["editable_reason"][0]          # A1 rows doubled
    rows_only = json.loads(json.dumps(PIVOT_SHEET))
    rows_only["crosstab"]["cols"] = []
    ws = admin.post("/api/worksheets", json=rows_only).json()
    out = admin.post("/api/sqlsheet/run", json={"id": ws["id"]}).json()
    assert out["editable"][0] is None and "Part" in out["editable_reason"][0]
    r = admin.post("/api/sqlsheet/write", json={"id": ws["id"], "changes": [
        {"keys": ["A1"], "col": None, "vi": 0, "new": 1}]})
    assert r.status_code == 400


def test_api_sql_chart_sheet_and_inline_runs(admin, planner):
    fresh()
    seed()
    sheet = {"kind": "sql", "name": "by part", "viz": "bar",
             "sql": "SELECT Part, Qty FROM fc_test",
             "chart": {"category": "Part", "measures": [{"col": "Qty", "agg": "sum"}]}}
    out = planner.post("/api/sqlsheet/run", json={"worksheet": sheet}).json()
    assert out["layout"] == "chart" and out["total"] == 3
    pts = dict(zip(out["chart"]["categories"], out["chart"]["series"][0]["values"]))
    assert pts == {"A1": 210.0, "B2": 50.0}
    c = TestClient(appmod.app)
    login(c, "am", "am123")
    assert c.post("/api/sqlsheet/run", json={"worksheet": sheet}).status_code == 403
    ws = admin.post("/api/worksheets", json=sheet).json()
    assert c.post("/api/sqlsheet/run", json={"id": ws["id"]}).status_code == 200    # saved: anyone signed in


def test_api_import_and_export_over_http(admin):
    fresh()
    seed()
    r = admin.get("/api/ut/fc_test/export")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/vnd.openxml")
    data = _xlsx([["Part", "Month", "Qty"], ["Q1", "2027-03", 3]])
    r = admin.post("/api/ut/fc_test/import", params={"filename": "q.xlsx", "dry_run": "false"}, content=data)
    assert r.status_code == 200 and r.json()["inserted"] == 1
    r = admin.post("/api/ut/fc_test/query", json={"where": [{"col": "Part", "op": "starts", "value": "Q"}]})
    assert r.json()["total"] == 1 and r.json()["can_edit"]


def test_api_ref_copy_of_a_dbsim_table(admin, loaded):
    r = admin.post("/api/sql/run", json={"sql": "SELECT COUNT(*) AS n FROM ref_Part"})
    assert r.status_code == 200, r.text
    n_parts = admin.get("/api/table/Part", params={"limit": 1}).json()["total"]
    assert r.json()["rows"] == [[n_parts]] and r.json()["refs"][0]["copied"]
    again = admin.post("/api/sql/run", json={"sql": "SELECT COUNT(*) AS n FROM ref_part"}).json()
    assert not again["refs"][0]["copied"]


# ------------------------------------------------- worksheet lineage (§82)

@pytest.fixture()
def derived_tmp(env):
    """Derived definitions of this test live in the temp dir, never in data/."""
    import data.derived as dvt
    mp = pytest.MonkeyPatch()
    mp.setattr(dvt, "DERIVED_FILE", env / "derived.json")
    mp.setattr(dvt, "DERIVED_DIR", env / "derived")
    dvt.reset()
    yield
    dvt.reset()
    mp.undo()


def test_worksheet_lineage_walks_every_layer_up_to_stored_tables(loaded, admin, planner, derived_tmp):
    fresh()
    am = planner                                    # any signed-in role may read a lineage
    a = planner.post("/api/derived", json={
        "name": "WL A", "id": "dv_wl_a",
        "query": {"source": "Part",
                  "joins": [{"table": "PartSource", "on": [["Name", "PartName"], ["Site", "Site"]],
                             "columns": ["FixedLeadTime"]}]}})
    assert a.status_code == 200, a.text
    b = planner.post("/api/derived", json={
        "name": "WL B", "id": "dv_wl_b",
        "query": {"source": "dv_wl_a", "filter": {"where": [{"col": "Type", "op": "=", "value": "Buy"}]},
                  "group_by": ["Site"], "aggregates": [{"col": None, "agg": "count", "as": "N"}]}})
    assert b.status_code == 200, b.text

    # 1. one stored table shown as it is: direct, one layer
    direct = admin.post("/api/worksheets", json={"kind": "table", "name": "Parts", "source": "Part"}).json()
    ln = am.get(f"/api/worksheets/{direct['id']}/lineage").json()
    assert (ln["mode"], ln["depth"], ln["sources"], ln["intermediates"]) == ("direct", 1, ["Part"], [])

    # 2. a table sheet on a derived table of a derived table, joined to a stored table
    comp = admin.post("/api/worksheets", json={
        "kind": "table", "name": "Buy parts per site", "source": "dv_wl_b",
        "joins": [{"table": "Site", "on": [["Site", "Value"]], "columns": ["Region"]}],
        "filter": {"where": [{"col": "N", "op": ">", "value": 0}]}}).json()
    ln = am.get(f"/api/worksheets/{comp['id']}/lineage").json()
    assert (ln["mode"], ln["depth"]) == ("composed", 3)
    assert ln["sources"] == ["Part", "PartSource", "Site"] and ln["intermediates"] == ["dv_wl_a", "dv_wl_b"]
    by = {n["id"]: n for n in ln["nodes"]}
    assert [by[x]["level"] for x in ("Part", "PartSource", "Site", "dv_wl_a", "dv_wl_b", ln["root"])] == [0, 0, 0, 1, 2, 3]
    assert ln["nodes"][-1]["id"] == ln["root"]                       # upstream first, the sheet last
    assert [o["op"] for o in by["dv_wl_a"]["ops"]] == ["source", "join"]
    assert [o["op"] for o in by["dv_wl_b"]["ops"]] == ["source", "filter", "group"]
    assert by["dv_wl_b"]["ops"][1]["where"] == [{"col": "Type", "op": "=", "value": "Buy"}]
    assert [o["op"] for o in by[ln["root"]]["ops"]] == ["source", "join", "filter"]
    edges = {(e["from"], e["to"], e["role"]) for e in ln["edges"]}
    assert edges == {("Part", "dv_wl_a", "source"), ("PartSource", "dv_wl_a", "join"), ("dv_wl_a", "dv_wl_b", "source"),
                     ("dv_wl_b", ln["root"], "source"), ("Site", ln["root"], "join")}

    # 3. a SQL pivot over a user table and the ref_ copy of a derived table, writing back
    sql = admin.post("/api/worksheets", json={
        "kind": "sql", "name": "Forecast vs sites",
        "sql": "WITH s AS (SELECT Site, N FROM ref_dv_wl_b) SELECT f.Part, f.Month, f.Qty, s.N "
               "FROM fc_test f LEFT JOIN s ON s.Site = f.Site -- not ref_Part\n",
        "crosstab": {"rows": ["Part"], "cols": ["Month"],
                     "values": [{"col": "Qty", "agg": "sum", "edit": {"table": "fc_test", "column": "Qty"}}]}}).json()
    ln = am.get(f"/api/worksheets/{sql['id']}/lineage").json()
    by = {n["id"]: n for n in ln["nodes"]}
    assert (ln["mode"], ln["depth"]) == ("composed", 3)
    assert ln["sources"] == ["Part", "PartSource", "ut:fc_test"] and "ref_Part" not in ln["sql"].split("--")[0]
    assert by["ut:fc_test"]["kind"] == "usertable" and by["ut:fc_test"]["key"] == ["Part", "Month"]
    assert [o["op"] for o in by[ln["root"]]["ops"]] == ["sql", "pivot"]
    assert by[ln["root"]]["ops"][0]["tables"] == ["ref_dv_wl_b", "fc_test"]
    assert by[ln["root"]]["ops"][0]["ctes"] == [{"name": "s", "reads": ["ref_dv_wl_b"]}]
    assert by[ln["root"]]["ops"][0]["final"] == ["s", "fc_test"]            # in the order the statement mentions them
    assert ln["writes"] == [{"table": "fc_test", "column": "Qty"}]
    roles = {(e["from"], e["to"]): e for e in ln["edges"]}
    assert roles[("dv_wl_b", ln["root"])]["ref"] is True and roles[("ut:fc_test", ln["root"])]["ref"] is False
    assert roles[(ln["root"], "ut:fc_test")]["role"] == "writeback"

    # 4. a maintenance grid is direct; an engine view names the engine; a calculated table is its own mode
    grid = admin.post("/api/worksheets", json={"kind": "datagrid", "name": "Maintain", "table": "fc_test"}).json()
    ln = am.get(f"/api/worksheets/{grid['id']}/lineage").json()
    assert (ln["mode"], ln["depth"], ln["writes"]) == ("direct", 1, [{"table": "fc_test", "column": None}])
    piv = admin.post("/api/worksheets", json={"kind": "pivot", "name": "Plan"}).json()
    ln = am.get(f"/api/worksheets/{piv['id']}/lineage").json()
    assert ln["mode"] == "engine" and [n["kind"] for n in ln["nodes"]] == ["engine", "worksheet"]
    calc = admin.post("/api/worksheets", json={"kind": "table", "name": "Planned", "source": "PlannedOrder"}).json()
    assert am.get(f"/api/worksheets/{calc['id']}/lineage").json()["mode"] == "calculated"

    # the summary has one entry per worksheet, with the same numbers
    summ = am.get("/api/worksheet-lineage").json()["worksheets"]
    assert summ[direct["id"]] == {"mode": "direct", "depth": 1, "sources": 1, "intermediates": 0}
    assert summ[comp["id"]] == {"mode": "composed", "depth": 3, "sources": 3, "intermediates": 2}
    assert summ[sql["id"]]["intermediates"] == 2
    assert am.get("/api/worksheets/ws_nope/lineage").status_code == 404

    for w in (direct, comp, sql, grid, piv, calc):
        assert admin.delete(f"/api/worksheets/{w['id']}").status_code == 200
    for did in ("dv_wl_b", "dv_wl_a"):
        assert planner.delete(f"/api/derived/{did}").status_code == 200
