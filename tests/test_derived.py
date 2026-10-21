# -*- coding: utf-8 -*-
"""§67 derived tables (CONTRACTS.md v18) through the API.

Reuses the fixtures of tests/test_api_v7.py (temp files, fresh engine, admin /
planner clients, the small preset). The derived definition file and the
snapshot directory are pointed at the same temp directory, so nothing under
data/ is read or written. Tests share state and run in file order.
"""
import os
import re
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ["DELTASIM_AUTOLOAD"] = "0"

import app as appmod  # noqa: E402
from data import derived as dvt  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from tests.test_api_v7 import (  # noqa: E402,F401
    admin, anon, env, loaded, login, planner)

CJK = re.compile(r"[　-〿一-鿿＀-￯]")


def has_cjk(obj, skip=()):
    if isinstance(obj, dict):
        return any(has_cjk(v, skip) for k, v in obj.items() if k not in skip)
    if isinstance(obj, list):
        return any(has_cjk(v, skip) for v in obj)
    return isinstance(obj, str) and bool(CJK.search(obj))


@pytest.fixture(scope="module", autouse=True)
def denv(env):
    """Definitions and snapshots live in the test's temp dir; the in-memory
    registry is reset on both sides so other modules see an empty one."""
    mp = pytest.MonkeyPatch()
    mp.setattr(dvt, "DERIVED_FILE", env / "derived.json")
    mp.setattr(dvt, "DERIVED_DIR", env / "derived")
    dvt.reset()
    yield env
    dvt.reset()
    mp.undo()


@pytest.fixture(scope="module")
def am(env, admin):
    r = admin.post("/api/users", json={"username": "amy", "name": "Amy", "role": "am",
                                       "password": "amy12345"})
    assert r.status_code == 200, r.text
    c = TestClient(appmod.app)
    c.login = login(c, "amy", "amy12345")
    return c


def table(client, name, sid="s0", **params):
    r = client.get(f"/api/table/{name}", params={"sid": sid, "limit": 500, **params})
    assert r.status_code == 200, r.text
    return r.json()


def col(t, name):
    return t["columns"].index(name)


def store_rows(name):
    t = appmod.ST.store.tables[name]
    return [{c: t.cols[c][i] for c in t.colnames} for i in range(t.n)]


# ------------------------------------------------------------ definitions

def test_create_validates_id_name_and_source(loaded, planner):
    assert planner.post("/api/derived", json={"query": {"source": "Part"}}).status_code == 400
    r = planner.post("/api/derived", json={"name": "x", "id": "Bad-Id", "query": {"source": "Part"}})
    assert r.status_code == 400 and "dv_" in r.json()["detail"]
    r = planner.post("/api/derived", json={"name": "x", "query": {"source": "NoSuchTable"}})
    assert r.status_code == 400 and "NoSuchTable" in r.json()["detail"]
    r = planner.post("/api/derived", json={"name": "x", "query": {
        "source": "Part", "joins": [{"table": "Nope", "on": [["Name", "Name"]]}]}})
    assert r.status_code == 400 and "Nope" in r.json()["detail"]
    assert planner.get("/api/derived").json()["derived"] == []


def test_planner_roles_only(loaded, am):
    body = {"name": "Amy's table", "query": {"source": "Part"}}
    assert am.post("/api/derived", json=body).status_code == 403
    assert am.get("/api/derived").status_code == 200           # reading is fine


def test_input_join_filter_materialises(loaded, planner):
    body = {"name": "Buy parts with lead time",
            "description": "Buy parts joined to their first source",
            "query": {"source": "Part",
                      "joins": [{"table": "PartSource", "on": [["Name", "PartName"], ["Site", "Site"]],
                                 "columns": ["FixedLeadTime", "Type"]}],
                      "filter": {"where": [{"col": "Type", "op": "=", "value": "Buy"}]},
                      "columns": [{"col": "id"}, {"col": "Name"}, {"col": "Site"},
                                  {"col": "PartSource.FixedLeadTime", "as": "LT"}]},
            "key": "id"}
    r = planner.post("/api/derived", json=body)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["id"] == "dv_buy_parts_with_lead_time"      # slug from the name
    assert d["version"] == 1 and d["owner"] == "planner" and d["refresh"] == "auto"
    assert d["visible"] is True and d["publish"] is None
    assert d["status"]["rows"] > 0 and d["status"]["stale"] is False and d["status"]["snapshot"] is False

    t = table(planner, d["id"])
    assert t["layer"] == "derived" and t["columns"] == ["id", "Name", "Site", "LT"]
    assert t["key"] == "id" and t["editable"] is False and t["persisted"] is False
    # hand-made expectation from the base Store
    src = {(r["PartName"], r["Site"]): r["FixedLeadTime"] for r in reversed(store_rows("PartSource"))}
    want = [[p["id"], p["Name"], p["Site"], src.get((p["Name"], p["Site"]))]
            for p in store_rows("Part") if p["Type"] == "Buy"]
    assert t["total"] == len(want) == len(t["rows"])
    assert sorted(map(str, t["rows"])) == sorted(map(str, want))
    # q / sort / paging on the materialised rows
    t2 = table(planner, d["id"], sort="LT", desc=True, limit=5)
    assert len(t2["rows"]) == 5 and t2["total"] == len(want)
    lts = [r[3] for r in t2["rows"]]
    assert lts == sorted(lts, reverse=True)
    t3 = table(planner, d["id"], q=want[0][1])
    assert all(want[0][1].lower() in str(r).lower() for r in t3["rows"]) and t3["total"] >= 1


def test_group_by_and_aggregates(loaded, planner):
    body = {"name": "Parts per site", "id": "dv_site_stats",
            "query": {"source": "Part", "group_by": ["Site"],
                      "columns": [{"col": "Site", "as": "Plant"}],
                      "aggregates": [{"col": None, "agg": "count", "as": "n"},
                                     {"col": "SafetyStock", "agg": "sum", "as": "ss"},
                                     {"col": "Type", "agg": "distinct"},
                                     {"col": "SafetyStock", "agg": "max", "as": "mx"},
                                     {"col": "Name", "agg": "first", "as": "first_name"}]}}
    r = planner.post("/api/derived", json=body)
    assert r.status_code == 200, r.text
    t = table(planner, "dv_site_stats")
    assert t["columns"] == ["id", "Plant", "n", "ss", "distinct_Type", "mx", "first_name"]
    assert t["key"] == "Plant"                                # first non-id column
    exp = {}
    for p in store_rows("Part"):
        g = exp.setdefault(p["Site"], {"n": 0, "ss": 0.0, "types": set(), "mx": 0.0, "first": None})
        g["n"] += 1
        g["ss"] += float(p["SafetyStock"] or 0)
        g["types"].add(p["Type"])
        g["mx"] = max(g["mx"], float(p["SafetyStock"] or 0))
        g["first"] = g["first"] or p["Name"]
    got = {r[1]: r for r in t["rows"]}
    assert set(got) == set(exp) and [r[0] for r in t["rows"]] == [str(i) for i in range(len(exp))]
    for site, g in exp.items():
        row = got[site]
        assert row[2] == g["n"] and row[3] == pytest.approx(g["ss"]) and row[4] == len(g["types"])
        assert row[5] == pytest.approx(g["mx"]) and row[6] == g["first"]


def test_derived_from_derived_and_delete_in_use(loaded, planner):
    body = {"name": "Big sites", "id": "dv_big_sites",
            "query": {"source": "dv_site_stats",
                      "filter": {"where": [{"col": "n", "op": ">=", "value": 10}]},
                      "columns": [{"col": "Plant"}, {"col": "n"}]}}
    r = planner.post("/api/derived", json=body)
    assert r.status_code == 200, r.text
    t = table(planner, "dv_big_sites")
    parent = table(planner, "dv_site_stats")
    want = [[r[1], r[2]] for r in parent["rows"] if r[2] >= 10]
    assert [r[1:] for r in t["rows"]] == want and t["columns"] == ["id", "Plant", "n"]
    # the parent is in use: 409 with the dependents
    r = planner.delete("/api/derived/dv_site_stats")
    assert r.status_code == 409 and r.json()["detail"]["dependents"] == ["dv_big_sites"]
    g = planner.get("/api/derived/graph").json()
    kinds = {n["id"]: n["kind"] for n in g["nodes"]}
    assert kinds["Part"] == "table" and kinds["dv_site_stats"] == "derived" and kinds["dv_big_sites"] == "derived"
    assert ["Part", "dv_site_stats"] in g["edges"] and ["dv_site_stats", "dv_big_sites"] in g["edges"]


def test_cycle_and_depth_are_rejected(loaded, planner):
    r = planner.put("/api/derived/dv_site_stats", json={"name": "Parts per site",
                                                        "query": {"source": "dv_big_sites"}})
    assert r.status_code == 400 and "dv_site_stats" in r.json()["detail"], r.text
    r = planner.post("/api/derived", json={"name": "self", "id": "dv_self", "query": {"source": "dv_self"}})
    assert r.status_code == 400
    # a chain of 11 derived tables: the 11th is one level too deep
    prev = "Part"
    made = []
    for i in range(10):
        did = f"dv_chain_{i}"
        r = planner.post("/api/derived", json={"name": f"chain {i}", "id": did,
                                               "query": {"source": prev, "columns": [{"col": "id"}, {"col": "Name"}]}})
        assert r.status_code == 200, r.text
        made.append(did)
        prev = did
    r = planner.post("/api/derived", json={"name": "chain 10", "id": "dv_chain_10", "query": {"source": prev}})
    assert r.status_code == 400 and "10" in r.json()["detail"]
    for did in reversed(made):
        assert planner.delete(f"/api/derived/{did}").status_code == 200
    assert planner.delete("/api/derived/dv_chain_0").status_code == 404


def test_update_bumps_version_and_preview_does_not_save(loaded, planner):
    before = planner.get("/api/derived").json()["derived"]
    n = len(before)
    r = planner.post("/api/derived/preview", json={"query": {
        "source": "Part", "group_by": ["Type"], "aggregates": [{"col": None, "agg": "count", "as": "n"}]},
        "limit": 2})
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["columns"] == ["id", "Type", "n"] and len(p["rows"]) == 2 and p["total"] == 4
    assert len(planner.get("/api/derived").json()["derived"]) == n
    r = planner.post("/api/derived/preview", json={"query": {"source": "Nope"}})
    assert r.status_code == 400

    r = planner.put("/api/derived/dv_big_sites", json={
        "name": "Big sites (renamed)", "description": "sites with ten parts or more",
        "query": {"source": "dv_site_stats", "filter": {"where": [{"col": "n", "op": ">=", "value": 20}]},
                  "columns": [{"col": "Plant"}, {"col": "n"}]}})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["version"] == 2 and d["name"] == "Big sites (renamed)" and d["id"] == "dv_big_sites"
    t = table(planner, "dv_big_sites")
    assert all(r[2] >= 20 for r in t["rows"]) and t["zh"] == "Big sites (renamed)"
    assert planner.put("/api/derived/dv_nope", json={"name": "x", "query": {"source": "Part"}}).status_code == 404


# ---------------------------------------------------------- visibility

def test_invisible_table_hidden_from_planner_visible_to_admin(loaded, admin, planner, am):
    r = admin.post("/api/derived", json={
        "name": "Hidden helper", "id": "dv_hidden", "visible": False,
        "query": {"source": "Part", "columns": [{"col": "id"}, {"col": "Name"}, {"col": "Type"}]}})
    assert r.status_code == 200 and r.json()["visible"] is False
    names_planner = {t["name"] for t in planner.get("/api/tables").json()["tables"]}
    names_am = {t["name"] for t in am.get("/api/tables").json()["tables"]}
    by_admin = {t["name"]: t for t in admin.get("/api/tables").json()["tables"]}
    assert "dv_hidden" not in names_planner and "dv_hidden" not in names_am
    assert "dv_site_stats" in names_planner and "dv_site_stats" in names_am
    assert by_admin["dv_hidden"]["visible"] is False and by_admin["dv_hidden"]["layer"] == "derived"
    assert by_admin["dv_site_stats"]["visible"] is True
    assert by_admin["dv_hidden"]["columns"] == ["id", "Name", "Type"] and by_admin["dv_hidden"]["rows"] > 0
    layers = admin.get("/api/tables").json()["layers"]
    assert layers["derived"]["label"] == {"en": "Derived", "zh": "衍生層"}
    # the list endpoint: an am sees visible definitions only, a planner sees all
    assert "dv_hidden" not in {d["id"] for d in am.get("/api/derived").json()["derived"]}
    assert "dv_hidden" in {d["id"] for d in planner.get("/api/derived").json()["derived"]}
    # still usable as a source by another derived table and by a worksheet
    r = planner.post("/api/derived", json={
        "name": "Make parts", "id": "dv_make_parts",
        "query": {"source": "dv_hidden", "filter": {"where": [{"col": "Type", "op": "=", "value": "Make"}]}}})
    assert r.status_code == 200, r.text
    assert table(planner, "dv_make_parts")["total"] == sum(1 for p in store_rows("Part") if p["Type"] == "Make")
    r = am.post("/api/worksheet/run", json={"sid": "s0", "worksheet": {"source": "dv_hidden", "limit": 5}})
    assert r.status_code == 200 and r.json()["total"] == appmod.ST.store.tables["Part"].n


# ------------------------------------------------------- auto vs manual

def _branch(client, name):
    r = client.post("/api/scenario", json={"name": name, "parent": "s0"})
    assert r.status_code == 200, r.text
    return r.json()["sid"]


def _bump_safety_stock(client, sid, delta=1000.0):
    """Raise SafetyStock of the first HUB part in the scenario; returns (key, site)."""
    part = next(p for p in store_rows("Part") if p["Site"] == "HUB")
    before = float(part["SafetyStock"] or 0)
    r = client.post(f"/api/scenario/{sid}/change", json={"table": "Part", "key": part["id"],
                                                         "col": "SafetyStock", "value": before + delta})
    assert r.status_code == 200, r.text
    return part["id"], part["Site"]


def _site_ss(client, did, sid, site):
    t = table(client, did, sid=sid)
    row = next(r for r in t["rows"] if r[col(t, "Plant")] == site)
    return row[col(t, "ss")]


def test_auto_follows_whatif_in_child_only(loaded, planner):
    base_hub = _site_ss(planner, "dv_site_stats", "s0", "HUB")
    sid = _branch(planner, "auto what-if")
    assert _site_ss(planner, "dv_site_stats", sid, "HUB") == base_hub       # cloned view, same data
    _key, site = _bump_safety_stock(planner, sid)
    assert _site_ss(planner, "dv_site_stats", sid, site) == pytest.approx(base_hub + 1000.0)
    assert _site_ss(planner, "dv_site_stats", "s0", site) == base_hub         # s0 untouched
    # the dependent table follows too (its stamp carries the parent's data)
    t = table(planner, "dv_big_sites", sid=sid)
    assert t["total"] >= 0
    st = {d["id"]: d["status"] for d in planner.get("/api/derived", params={"sid": sid}).json()["derived"]}
    assert st["dv_site_stats"]["rows"] > 0 and st["dv_site_stats"]["stale"] is False


def test_manual_is_a_snapshot_until_recompute_and_survives_reload(loaded, admin, planner, denv):
    r = planner.post("/api/derived", json={
        "name": "Frozen site stats", "id": "dv_frozen", "refresh": "manual",
        "query": {"source": "Part", "group_by": ["Site"], "columns": [{"col": "Site", "as": "Plant"}],
                  "aggregates": [{"col": "SafetyStock", "agg": "sum", "as": "ss"}]}})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["status"]["snapshot"] is True and d["status"]["rows"] > 0
    assert (denv / "derived" / "dv_frozen.json").exists()
    frozen = table(planner, "dv_frozen")
    assert frozen["persisted"] is True
    hub0 = _site_ss(planner, "dv_frozen", "s0", "HUB")

    sid = _branch(planner, "manual what-if")
    _key, site = _bump_safety_stock(planner, sid)
    assert _site_ss(planner, "dv_frozen", sid, site) == hub0          # unchanged in the child
    assert table(planner, "dv_frozen", sid=sid)["rows"] == frozen["rows"]
    # the auto table on the same source did move
    assert _site_ss(planner, "dv_site_stats", sid, site) == pytest.approx(
        _site_ss(planner, "dv_site_stats", "s0", site) + 1000.0)

    # reload the data set: the snapshot is reused, not recomputed
    r = admin.post("/api/load", json={"preset": "small"})
    assert r.status_code == 200, r.text
    assert table(planner, "dv_frozen")["rows"] == frozen["rows"]
    st = next(x for x in planner.get("/api/derived").json()["derived"] if x["id"] == "dv_frozen")["status"]
    assert st["snapshot"] is True and st["computed_at"] == d["status"]["computed_at"]

    # recompute in a child where the data differs -> the snapshot is rebuilt in s0, so it still shows s0
    sid2 = _branch(planner, "manual what-if 2")
    _bump_safety_stock(planner, sid2)
    r = planner.post("/api/derived/dv_frozen/recompute", json={"sid": sid2})
    assert r.status_code == 200 and r.json()["snapshot"] is True
    assert _site_ss(planner, "dv_frozen", sid2, "HUB") == hub0
    assert table(planner, "dv_frozen")["rows"] == frozen["rows"]
    # recompute of an auto table just drops its cache
    r = planner.post("/api/derived/dv_site_stats/recompute", json={"sid": "s0"})
    assert r.status_code == 200 and r.json()["snapshot"] is False and r.json()["rows"] > 0


# -------------------------------------------------------------- worksheets

def test_worksheet_run_and_crosstab_over_derived(loaded, planner):
    ws = {"source": "dv_site_stats", "viz": "bar", "group_by": "Plant", "measure": "ss", "agg": "sum",
          "joins": [{"table": "Site", "on": [["Plant", "id"]], "columns": ["Region"]}],
          "filter": {"where": [{"col": "n", "op": ">", "value": 0}]}, "limit": 100}
    r = planner.post("/api/worksheet/run", json={"sid": "s0", "worksheet": ws})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["key"] == "Plant" and out["editable_columns"] == []
    assert "Site.Region" in out["columns"] and len(out["series"]) == out["total"] > 0
    assert out["column_groups"][0]["name"] == "dv_site_stats"
    assert out["column_groups"][0]["label"] == {"en": "Parts per site", "zh": "Parts per site"}
    r = planner.post("/api/worksheet/crosstab", json={"sid": "s0", "worksheet": {
        "source": "dv_site_stats", "crosstab": {"rows": ["Plant"], "cols": [],
                                                "values": [{"col": "ss", "agg": "sum"}]}}})
    assert r.status_code == 200, r.text
    ct = r.json()
    assert ct["total_rows"] == out["total"]
    assert ct["grand_total"][0] == pytest.approx(sum(float(p["SafetyStock"] or 0) for p in store_rows("Part")))
    # a worksheet joining a derived table onto an input table
    r = planner.post("/api/worksheet/run", json={"sid": "s0", "worksheet": {
        "source": "Part", "joins": [{"table": "dv_site_stats", "on": [["Site", "Plant"]], "columns": ["n"]}],
        "limit": 3}})
    assert r.status_code == 200 and "dv_site_stats.n" in r.json()["columns"]
    r = planner.get("/api/join/suggest", params={"left": "Part", "right": "dv_site_stats"})
    assert r.status_code == 200
    # deleting a table a saved worksheet uses only warns
    r = planner.post("/api/worksheets", json={"id": "ws_dv_test", "name": "Derived sheet", "kind": "table",
                                              "source": "dv_make_parts"})
    assert r.status_code in (200, 201), r.text
    assert "ws_dv_test" in {n["id"] for n in planner.get("/api/derived/graph").json()["nodes"]
                            if n["kind"] == "worksheet"}
    r = planner.delete("/api/derived/dv_make_parts")
    assert r.status_code == 200 and r.json()["worksheets"] == ["ws_dv_test"]


def test_english_payloads_have_no_chinese(loaded, planner, admin):
    skip = ("zh", "desc", "desc_zh", "persist", "persist_zh", "source", "note", "label")
    assert not has_cjk(planner.get("/api/tables").json(), skip=skip)
    assert not has_cjk(admin.get("/api/tables").json(), skip=skip)
    assert not has_cjk(planner.get("/api/derived").json())
    assert not has_cjk(planner.get("/api/derived/graph").json())
    assert not has_cjk(table(planner, "dv_site_stats"), skip=("zh", "desc"))
    r = planner.post("/api/derived/preview", json={"query": {"source": "Nope"}})
    assert not has_cjk(r.json())
    r = planner.post("/api/derived/preview", json={"query": {"source": "Nope"}},
                     headers={"Accept-Language": "zh-TW"})
    assert has_cjk(r.json())


# ----------------------------------------------------------------- publish

def test_publish_is_admin_only(loaded, planner):
    pub = {"table": "ProductToEDPart", "mode": "replace", "map": {}}
    r = planner.post("/api/derived", json={"name": "p", "id": "dv_p", "publish": pub,
                                           "query": {"source": "Part"}})
    assert r.status_code == 403
    r = planner.put("/api/derived/dv_hidden", json={"name": "Hidden helper", "publish": pub})
    assert r.status_code == 403
    assert planner.post("/api/derived/dv_hidden/publish").status_code == 403


def test_publish_dest_must_be_input_non_decision(loaded, admin):
    for dest in ("PlannedOrder", "PartType", "ConstraintDeferral", "Nope"):
        r = admin.post("/api/derived", json={"name": "bad", "id": "dv_bad_pub", "query": {"source": "Part"},
                                             "publish": {"table": dest, "mode": "replace", "map": {}}})
        assert r.status_code == 400, (dest, r.text)
    assert admin.post("/api/derived/dv_hidden/publish").status_code == 400     # no target set


def test_publish_reference_part_into_product_map_and_replan(loaded, admin, planner):
    part_t = appmod.ST.store.tables["Part"]
    picked = [i for i in range(part_t.n) if part_t.cols["Type"][i] == "Make"][:3]
    for n, i in enumerate(picked):
        part_t.cols["ReferencePart"][i] = f"CPN-{n + 1:03d}"
    before = store_rows("ProductToEDPart")
    assert len(before) == 3 and before[0]["id"] == "PM00001"
    res_before = appmod.ST.planners["s0"].res

    r = admin.post("/api/derived", json={
        "name": "Reference parts", "id": "dv_refparts",
        "query": {"source": "Part",
                  "filter": {"where": [{"col": "ReferencePart", "op": "contains", "value": "CPN-"}]},
                  "columns": [{"col": "ReferencePart", "as": "Product"}, {"col": "Name", "as": "EDPartName"},
                              {"col": "Site", "as": "EDPartSite"}]},
        "publish": {"table": "ProductToEDPart", "mode": "replace", "map": {}}})
    assert r.status_code == 200, r.text
    assert table(admin, "dv_refparts")["total"] == 3

    r = admin.post("/api/derived/dv_refparts/publish")
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["table"] == "ProductToEDPart" and out["published_rows"] == 3 and out["replanned_ms"] >= 0
    after = store_rows("ProductToEDPart")
    assert [r["id"] for r in after] == ["dv_refparts:0", "dv_refparts:1", "dv_refparts:2"]
    assert {r["Product"] for r in after} == {"CPN-001", "CPN-002", "CPN-003"}
    for r in after:
        assert r["EDPartName"] == part_t.cols["Name"][part_t.idx_of(f"{r['EDPartName']}@{r['EDPartSite']}")]
    assert appmod.ST.planners["s0"].res is not res_before                 # base plan rebuilt
    assert appmod.ST.planners["s0"].last["mode"] == "full"
    assert table(planner, "ProductToEDPart")["total"] == 3                 # the scenario view follows
    assert appmod.ST.counts["ProductToEDPart"] == 3
    ev = admin.get("/api/admin/audit", params={"kind": "derived.publish"}).json()["events"]
    assert any("dv_refparts" in e["detail"] and "3 rows" in e["detail"] for e in ev)


def test_publish_runs_on_load_in_dag_order(loaded, admin):
    assert admin.delete("/api/derived/dv_refparts").status_code == 200
    r = admin.post("/api/derived", json={
        "name": "Config parts", "id": "dv_cfg", "visible": False,
        "query": {"source": "Part", "filter": {"where": [{"col": "Type", "op": "=", "value": "Config"}]},
                  "columns": [{"col": "Name"}, {"col": "Site"}]}})
    assert r.status_code == 200, r.text
    r = admin.post("/api/derived", json={
        "name": "Config products", "id": "dv_cfg_products",
        "query": {"source": "dv_cfg", "columns": [{"col": "Name", "as": "Product"}, {"col": "Site"}]},
        "publish": {"table": "ProductToEDPart", "mode": "replace",
                    "map": {"EDPartName": "Product", "EDPartSite": "Site"}}})
    assert r.status_code == 200, r.text
    r = admin.post("/api/load", json={"preset": "small"})
    assert r.status_code == 200, r.text
    assert r.json()["generate"]["derived_published"] == 1
    rows = store_rows("ProductToEDPart")
    cfg = [p for p in store_rows("Part") if p["Type"] == "Config"]
    assert len(rows) == len(cfg) == 11
    assert all(r["Product"] == r["EDPartName"] and r["id"].startswith("dv_cfg_products:") for r in rows)
    assert r.json()["counts"]["ProductToEDPart"] == 11
    assert appmod.ST.planners["s0"].last["mode"] == "full"


# ----------------------------------------------------------- lineage (§67.8)

def _chain(tr):
    return [(s["node"], s["col"]) for s in tr]


def test_lineage_traces_columns_back_to_source_tables(loaded, planner, am):
    a = planner.post("/api/derived", json={
        "name": "Lineage A", "id": "dv_ln_a",
        "query": {"source": "Part",
                  "joins": [{"table": "PartSource", "on": [["Name", "PartName"], ["Site", "Site"]],
                             "columns": ["FixedLeadTime", "Type"]}],
                  "columns": [{"col": "id"}, {"col": "Name"}, {"col": "Site"},
                              {"col": "Type", "as": "PartType"},
                              {"col": "PartSource.FixedLeadTime", "as": "LT"}]}})
    assert a.status_code == 200, a.text
    b = planner.post("/api/derived", json={
        "name": "Lineage B", "id": "dv_ln_b",
        "query": {"source": "dv_ln_a",
                  "filter": {"where": [{"col": "PartType", "op": "=", "value": "Buy"}]},
                  "group_by": ["Site"], "columns": [{"col": "Site", "as": "Plant"}],
                  "aggregates": [{"col": "LT", "agg": "avg", "as": "AvgLT"},
                                 {"col": None, "agg": "count", "as": "N"}]}})
    assert b.status_code == 200, b.text
    c = planner.post("/api/derived", json={
        "name": "Lineage C", "id": "dv_ln_c", "visible": False,
        "query": {"source": "dv_ln_b",
                  "joins": [{"table": "Site", "on": [["Plant", "Value"]], "columns": ["Region"],
                             "prefix": "S."}]}})
    assert c.status_code == 200, c.text

    r = planner.get("/api/derived/dv_ln_c/lineage")
    assert r.status_code == 200, r.text
    ln = r.json()
    assert ln["root"] == "dv_ln_c"
    kinds = {n["id"]: n["kind"] for n in ln["nodes"]}
    assert kinds == {"dv_ln_c": "derived", "dv_ln_b": "derived", "dv_ln_a": "derived",
                     "Part": "table", "PartSource": "table", "Site": "table"}
    layers = {n["id"]: n["layer"] for n in ln["nodes"]}
    assert layers["Part"] == "input" and layers["dv_ln_a"] == "derived"
    cols = {n["id"]: n["columns"] for n in ln["nodes"]}
    assert cols["dv_ln_a"] == ["id", "Name", "Site", "PartType", "LT"]
    assert cols["dv_ln_b"] == ["id", "Plant", "AvgLT", "N"]          # synthetic id first
    assert cols["dv_ln_c"] == ["id", "Plant", "AvgLT", "N", "S.Region"]
    assert "FixedLeadTime" in cols["PartSource"] and "Region" in cols["Site"]

    edges = {(e["from"], e["to"]): e for e in ln["edges"]}
    assert edges[("dv_ln_b", "dv_ln_c")]["role"] == "source"
    j = edges[("Site", "dv_ln_c")]
    assert j["role"] == "join" and j["type"] == "left" and j["mode"] == "first" and j["prefix"] == "S."
    assert j["on"] == [{"left": "Plant", "right": "Value", "left_from": {"table": "dv_ln_b", "col": "Plant"}}]
    assert edges[("Part", "dv_ln_a")]["role"] == "source"
    assert edges[("PartSource", "dv_ln_a")]["on"][0]["left_from"] == {"table": "Part", "col": "Name"}
    assert set(edges) == {("dv_ln_b", "dv_ln_c"), ("Site", "dv_ln_c"), ("dv_ln_a", "dv_ln_b"),
                          ("Part", "dv_ln_a"), ("PartSource", "dv_ln_a")}

    # one step up, per derived table
    la = {x["col"]: x for x in ln["lineage"]["dv_ln_a"]["columns"]}
    assert la["Name"]["from"] == {"table": "Part", "col": "Name"} and la["Name"]["via"] == []
    assert la["PartType"]["from"] == {"table": "Part", "col": "Type"} and la["PartType"]["via"] == ["rename"]
    assert la["LT"]["from"] == {"table": "PartSource", "col": "FixedLeadTime"} and la["LT"]["via"] == ["join", "rename"]
    lb = {x["col"]: x for x in ln["lineage"]["dv_ln_b"]["columns"]}
    assert lb["id"]["from"] is None and lb["id"]["via"] == ["synthetic"]
    assert lb["Plant"]["from"] == {"table": "dv_ln_a", "col": "Site"} and lb["Plant"]["via"] == ["group", "rename"]
    assert lb["AvgLT"]["from"] == {"table": "dv_ln_a", "col": "LT"} and lb["AvgLT"]["via"] == ["agg:avg"]
    assert lb["N"]["from"] == {"table": "dv_ln_a", "col": None} and lb["N"]["via"] == ["count"]
    assert ln["lineage"]["dv_ln_b"]["filter"]["where"] == [
        {"col": "PartType", "op": "=", "value": "Buy", "from": {"table": "dv_ln_a", "col": "PartType"}}]
    assert ln["lineage"]["dv_ln_b"]["group_by"] == [{"col": "Site", "from": {"table": "dv_ln_a", "col": "Site"}}]
    lc = {x["col"]: x for x in ln["lineage"]["dv_ln_c"]["columns"]}
    assert lc["S.Region"]["from"] == {"table": "Site", "col": "Region"} and lc["S.Region"]["via"] == ["join"]
    assert lc["AvgLT"]["from"] == {"table": "dv_ln_b", "col": "AvgLT"} and lc["AvgLT"]["via"] == []

    # the whole way back from the result table
    tr = ln["trace"]
    assert _chain(tr["AvgLT"]) == [("dv_ln_c", "AvgLT"), ("dv_ln_b", "AvgLT"), ("dv_ln_a", "LT"),
                                   ("PartSource", "FixedLeadTime")]
    assert [s.get("via") for s in tr["AvgLT"]] == [[], ["agg:avg"], ["join", "rename"], None]
    assert _chain(tr["Plant"]) == [("dv_ln_c", "Plant"), ("dv_ln_b", "Plant"), ("dv_ln_a", "Site"), ("Part", "Site")]
    assert _chain(tr["S.Region"]) == [("dv_ln_c", "S.Region"), ("Site", "Region")]
    assert _chain(tr["N"]) == [("dv_ln_c", "N"), ("dv_ln_b", "N"), ("dv_ln_a", None)]
    assert _chain(tr["id"]) == [("dv_ln_c", "id"), ("dv_ln_b", "id")]

    # a hidden table is 404 for am, the graph itself works for a middle node too
    assert am.get("/api/derived/dv_ln_c/lineage").status_code == 404
    assert planner.get("/api/derived/dv_ln_a/lineage").json()["trace"]["LT"][-1]["node"] == "PartSource"
    assert planner.get("/api/derived/dv_nope/lineage").status_code == 404

    for did in ("dv_ln_c", "dv_ln_b", "dv_ln_a"):
        assert planner.delete(f"/api/derived/{did}").status_code == 200
