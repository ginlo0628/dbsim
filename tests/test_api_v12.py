# -*- coding: utf-8 -*-
"""v12 acceptance (CONTRACTS.md §54–§59): Demand Conversion (engine/conversion.py
unit tests on a hand-built store + the convert / summary / publish round trip),
Balance Check and CASD write, am/buod roles, the §59 seeds, and restore replaying
a publish. Reuses the fixtures of tests/test_api_v7.py and the conftest H fixture.
"""
import json
import os
import sys
from itertools import count

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ["DELTASIM_AUTOLOAD"] = "0"

import app as appmod  # noqa: E402
import core.scenario as scenario_mod  # noqa: E402
from core.scenario import Scenario  # noqa: E402
import persist  # noqa: E402
from engine import conversion  # noqa: E402
from engine.mrp import TODAY  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from tests.test_api_v7 import (  # noqa: E402,F401
    admin, anon, cell, env, first_key, loaded, login, planner)
from tests.test_api_v8 import _v7_file  # noqa: E402

CUR = TODAY[:7]


def nxt(month, k=1):
    y, m = int(month[:4]), int(month[5:7])
    carry, mm = divmod(m - 1 + k, 12)
    return f"{y + carry:04d}-{mm + 1:02d}"


@pytest.fixture(scope="module")
def am(env):
    c = TestClient(appmod.app)
    c.login = login(c, "am", "am123")
    return c


@pytest.fixture(scope="module")
def buod(env):
    c = TestClient(appmod.app)
    c.login = login(c, "buod", "buod123")
    return c


def table(client, name, sid="s0", **params):
    r = client.get(f"/api/table/{name}", params={"sid": sid, "limit": 500, **params})
    assert r.status_code == 200, r.text
    t = r.json()
    return [dict(zip(t["columns"], row)) for row in t["rows"]], t["total"]


def ws_run(client, sid, ws):
    r = client.post("/api/worksheet/run", json={"sid": sid, "worksheet": ws})
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------- §56.1 conversion (unit)

def _conv_store(H):
    """CPN P1 -> JDP-1 -> SNPs S1 (60%) / S2 (40%) via a Planning BOM; TM6 T00001
    carries GDPW 500 on the WF part W1; yields SortM 0.95 x AS_Test 0.9 = 0.855.
    CPN P2 -> JDP-2 -> S3 whose TM6 has no GDPW. CPN PX is unmapped."""
    store, base = H.build_scn(
        parts=[
            H.mk_part("JDP-1", "TW", type="Config"), H.mk_part("JDP-2", "TW", type="Config"),
            H.mk_part("S1", "F1", type="Make"), H.mk_part("S2", "F1", type="Make"),
            H.mk_part("S3", "F1", type="Make"), H.mk_part("W1", "F1", type="Make"),
        ],
        boms=[
            H.mk_bom("B1", "JDP-1", "S1", parent_site="TW", bom_type="Planning", option_ratio=60.0),
            H.mk_bom("B2", "JDP-1", "S2", parent_site="TW", bom_type="Planning", option_ratio=40.0),
            H.mk_bom("B3", "S1", "W1", qty_per=0.002), H.mk_bom("B4", "S2", "W1", qty_per=0.002),
        ],
        product_map=[{"id": "PM1", "Product": "P1", "EDPartName": "JDP-1", "EDPartSite": "TW"},
                     {"id": "PM2", "Product": "P2", "EDPartName": "JDP-2", "EDPartSite": "TW"}],
    )
    tp = store.table("Part")
    for name, tm6, g in (("W1", "T00001", 500.0), ("S1", "T00001", None), ("S2", "T00001", None),
                         ("S3", "T99999", None)):
        idx = tp.idx_of(f"{name}@F1")
        tp.set(idx, "TM6", tm6)
        if g:
            tp.set(idx, "GrossDiePerWafer", g)
            tp.set(idx, "AdjustedGrossDiePerWafer", g)
    tm = store.table("SNPtoJDPtoCASDP")
    tm.append({"id": "M1", "TM6": "T00001", "SNP": "S1", "JDP": "JDP-1", "CASDP": "CASDP-1"})
    tm.append({"id": "M2", "TM6": "T00001", "SNP": "S2", "JDP": "JDP-1", "CASDP": "CASDP-1"})
    tm.append({"id": "M3", "TM6": "T99999", "SNP": "S3", "JDP": "JDP-2", "CASDP": "CASDP-1"})
    ty = store.table("YieldValue")
    for n, snp in enumerate(("S1", "S2")):
        ty.append({"id": f"Y{n}a", "PartName": snp, "Site": "F1", "YieldItem": "SortM",
                   "EffectiveDate": "2026-01-01", "YieldValue": 0.95})
        ty.append({"id": f"Y{n}b", "PartName": snp, "Site": "F1", "YieldItem": "AS_Test",
                   "EffectiveDate": "2026-01-01", "YieldValue": 0.90})
    tc = store.table("CustomerDemand")
    tc.append({"id": "CD1", "CustomerId": "KA-1", "CustomerSite": "HQ", "Product": "P1", "Category": "JD",
               "Month": "2026-11", "InputUoM": "EA", "Quantity": 10000.0, "Version": "20261008",
               "Status": "New", "ReceivedAt": TODAY})
    return store, base


def test_conversion_splits_rounds_and_units(H):
    store, base = _conv_store(H)
    pol = conversion.load_policy(base)
    assert pol["rounding"] == "Up" and pol["items"] == ["AS_Test", "SortM"]
    out = conversion.convert_demands(base, pol)
    assert out["errors"] == [] and out["warnings"] == []
    rows = {r["SNP"]: r for r in out["rows"]}
    assert set(rows) == {"S1", "S2"} and out["stats"]["demands"] == 1
    s1, s2 = rows["S1"], rows["S2"]
    assert s1["id"] == "CD1|S1" and s1["JDP"] == "JDP-1" and s1["CASDP"] == "CASDP-1" and s1["TM6"] == "T00001"
    assert s1["RequestedQty"] == 6000.0 and s2["RequestedQty"] == 4000.0
    # 6000 / (500 x 0.855) = 14.035 -> Up 15 ; 4000 / 427.5 = 9.357 -> Up 10
    assert s1["RequestedWafers"] == 15 and s2["RequestedWafers"] == 10
    assert s1["AllocatedQty"] == 6000.0 and s1["AllocMonth"] == "2026-11" and s1["Status"] == "Draft"
    assert s1["AllocatedWafers"] == 15 and s1["UpdatedBy"] == "" and s1["Note"] is None
    assert out["stats"]["wafers_total"] == 25
    down = conversion.convert_demands(base, {**pol, "rounding": "Down"})
    assert {r["SNP"]: r["RequestedWafers"] for r in down["rows"]} == {"S1": 14, "S2": 9}
    near = conversion.convert_demands(base, {**pol, "rounding": "Nearest"})
    assert {r["SNP"]: r["RequestedWafers"] for r in near["rows"]} == {"S1": 14, "S2": 9}
    noy = conversion.convert_demands(base, {**pol, "use_yield": "N"})
    assert {r["SNP"]: r["RequestedWafers"] for r in noy["rows"]} == {"S1": 12, "S2": 8}
    eq = conversion.convert_demands(base, {**pol, "split_rule": "Equal"})
    assert {r["SNP"]: r["RequestedQty"] for r in eq["rows"]} == {"S1": 5000.0, "S2": 5000.0}

    tc = store.table("CustomerDemand")
    tc.set(tc.idx_of("CD1"), "InputUoM", "WF")
    tc.set(tc.idx_of("CD1"), "Quantity", 10.0)
    wf = {r["SNP"]: r for r in conversion.convert_demands(base, pol)["rows"]}
    assert wf["S1"]["RequestedWafers"] == 6 and wf["S2"]["RequestedWafers"] == 4
    assert wf["S1"]["RequestedQty"] == pytest.approx(6 * 500 * 0.855) and \
        wf["S2"]["RequestedQty"] == pytest.approx(4 * 500 * 0.855)
    tc.set(tc.idx_of("CD1"), "InputUoM", "MEA")
    tc.set(tc.idx_of("CD1"), "Quantity", 0.01)
    mea = {r["SNP"]: r for r in conversion.convert_demands(base, pol)["rows"]}
    assert mea["S1"]["RequestedQty"] == 6000.0 and mea["S1"]["RequestedWafers"] == 15


def test_conversion_errors_warnings_and_kept_edits(H):
    store, base = _conv_store(H)
    tc = store.table("CustomerDemand")
    tc.append({"id": "CD2", "CustomerId": "KA-1", "CustomerSite": "HQ", "Product": "PX", "Category": "JD",
               "Month": "2026-11", "InputUoM": "EA", "Quantity": 100.0, "Version": "20261008",
               "Status": "New", "ReceivedAt": TODAY})
    tc.append({"id": "CD3", "CustomerId": "KA-2", "CustomerSite": "HQ", "Product": "P2", "Category": "JD",
               "Month": "2026-12", "InputUoM": "EA", "Quantity": 500.0, "Version": "20261008",
               "Status": "New", "ReceivedAt": TODAY})
    tc.append({"id": "CD4", "CustomerId": "KA-2", "CustomerSite": "HQ", "Product": "P1", "Category": "JD",
               "Month": "2026-12", "InputUoM": "EA", "Quantity": 1000.0, "Version": "20261001",
               "Status": "Published", "ReceivedAt": TODAY})
    pol = conversion.load_policy(base)
    out = conversion.convert_demands(base, pol)
    assert [(e["id"], e["code"]) for e in out["errors"]] == [("CD2", "no_jdp_mapping")]
    assert ("CD3", "no_gdpw") in [(w["id"], w["code"]) for w in out["warnings"]]
    assert ("CD3", "no_yield") in [(w["id"], w["code"]) for w in out["warnings"]]
    s3 = next(r for r in out["rows"] if r["SNP"] == "S3")
    assert s3["RequestedQty"] == 500.0 and s3["RequestedWafers"] is None and s3["AllocatedWafers"] is None
    assert out["stats"]["skipped"] == 1 and out["stats"]["demands"] == 2, "Published rows are skipped"
    forced = conversion.convert_demands(base, pol, force=True)
    assert forced["stats"]["demands"] == 3 and forced["stats"]["skipped"] == 0
    only_old = conversion.convert_demands(base, pol, version="20261001", force=True)
    assert {r["CustomerDemandId"] for r in only_old["rows"]} == {"CD4"}

    # the AM's edits survive a re-run; untouched rows are recomputed
    ta = store.table("DemandAllocation")
    for r in out["rows"]:
        ta.append(r)
    ta.set(ta.idx_of("CD1|S1"), "AllocatedQty", 5000.0)
    ta.set(ta.idx_of("CD1|S1"), "AllocMonth", "2026-12")
    ta.set(ta.idx_of("CD1|S1"), "Note", "cut by AM")
    ta.set(ta.idx_of("CD1|S1"), "UpdatedBy", "am")
    ta.set(ta.idx_of("CD1|S2"), "AllocatedQty", 1.0)          # edited without UpdatedBy: not kept
    base = Scenario(store)                                      # rows appended behind the scenario's back
    again = {r["id"]: r for r in conversion.convert_demands(base, pol)["rows"]}
    assert again["CD1|S1"]["AllocatedQty"] == 5000.0 and again["CD1|S1"]["AllocMonth"] == "2026-12"
    assert again["CD1|S1"]["Note"] == "cut by AM" and again["CD1|S1"]["UpdatedBy"] == "am"
    assert again["CD1|S1"]["RequestedQty"] == 6000.0 and again["CD1|S1"]["AllocatedWafers"] == 12, \
        "wafers follow the allocated quantity (5000 / 427.5 = 11.7 -> Up 12)"
    assert again["CD1|S2"]["AllocatedQty"] == 4000.0, "an edit without UpdatedBy is reset"
    assert conversion.convert_demands(base, pol)["stats"]["kept_edits"] == 1


# -------------------------------------------------------- synthetic facts

def test_synthetic_data_facts(loaded, admin):
    parts, n_parts = table(admin, "Part")
    wf = [p for p in parts if p["StageSegmentL1"] == "WF"]
    assert len(wf) == 30 and all(p["UnitOfMeasure"] == "WF" for p in wf), "the 30 wafer items are the WF stage"
    assert all(300 <= p["GrossDiePerWafer"] <= 800 and p["TM6"] for p in wf)
    assert all(p["Name"].startswith("TM32-") and "-" not in p["Name"][5:] for p in wf)
    snps = [p for p in parts if p["Name"].startswith("SNP-") and p["Type"] == "Make"]
    assert snps and all(p["TM6"] for p in snps), "every plant SNP carries the TM6 of its wafer"
    assert loaded["generate"]["parts"] == n_parts == 261, "node count unchanged by v12"
    cds, n_cd = table(admin, "CustomerDemand")
    fcs, _ = table(admin, "ForecastDetail")
    assert n_cd == sum(1 for f in fcs if f["Category"] == "CASD") > 0, "one inbox row per ceiling row"
    assert all(c["Category"] == "JD" and c["InputUoM"] == "EA" and c["Status"] == "New"
               and c["Version"] == TODAY.replace("-", "") for c in cds)
    assert {c["Month"] for c in cds} <= set(appmod._months_from("2026-10", 6))
    maps, n_map = table(admin, "SNPtoJDPtoCASDP")
    assert n_map > 0 and all(m["TM6"] and m["SNP"].startswith("SNP-") and m["JDP"].startswith("JDP-")
                             and m["CASDP"].startswith("CASDP-") for m in maps)
    yv, n_yv = table(admin, "YieldValue")
    assert n_yv == 2 * len(snps) and {y["YieldItem"] for y in yv} == {"SortM", "AS_Test"}
    assert all(0.9 <= y["YieldValue"] <= 0.99 for y in yv)
    srs, _ = table(admin, "ScheduledReceipt")
    types = {s["Type"] for s in srs}
    assert {"FECASD", "WIP", "PO", "WO"} <= types
    wf_nodes = {f"{p['Name']}@{p['Site']}" for p in wf}
    assert all(f"{s['PartName']}@{s['Site']}" in wf_nodes for s in srs if s["Type"] == "FECASD")
    ohs, _ = table(admin, "OnHand")
    assert {o["Type"] for o in ohs} == {"Available", "Nettable"}
    sites, _ = table(admin, "Site")
    assert "DummyDC" in {s["id"] for s in sites}
    fc, _ = table(admin, "ForecastCategory")
    byv = {r["value"]: r for r in fc}
    assert byv["JD_Current"]["role"] == "demand" and byv["BASECASD_Current"]["role"] == "ceiling"
    assert byv["JD_Original"]["role"] == "ignore" and byv["CASD"]["role"] == "ceiling"
    cp, _ = table(admin, "ConversionPolicy")
    assert len(cp) == 1 and cp[0]["id"] == "default" and cp[0]["rounding"] == "Up"
    assert cp[0]["gdpw_field"] == "AdjustedGrossDiePerWafer" and cp[0]["publish_category"] == "JD_Current"
    t = admin.get("/api/tables").json()
    by = {x["name"]: x for x in t["tables"]}
    assert by["DemandAllocation"]["whatif_columns"] == ["AllocatedQty", "AllocMonth", "Note"]
    assert by["Part"]["whatif_columns"] is None and by["CustomerDemand"]["label"]["en"] == "Customer Demand"
    assert by["ForecastCategory"]["layer"] == "control" and by["ConversionPolicy"]["editable"] is True


# ------------------------------------------------- §56.2 convert / publish

def test_convert_summary_publish_round_trip(loaded, am, admin):
    assert am.get("/api/me").json()["role"] == "am"
    r = am.post("/api/scenario/s0/demand/convert", json={})
    assert r.status_code == 400, "AM must branch first, like everyone else"
    sid = am.post("/api/scenario", json={"name": "AM conversion"}).json()["sid"]
    kpi0 = am.get(f"/api/scenario/{sid}/kpis").json()
    n_cd = table(am, "CustomerDemand", sid=sid)[1]

    r = am.post(f"/api/scenario/{sid}/demand/convert", json={})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["converted"] == n_cd and out["allocations"] >= n_cd and out["kept_edits"] == 0
    assert out["errors"] == [] and isinstance(out["warnings"], list) and out["ms"] >= 0
    allocs, n_alloc = table(am, "DemandAllocation", sid=sid)
    assert n_alloc == out["allocations"]
    assert all(a["Status"] == "Draft" and a["AllocatedQty"] == a["RequestedQty"]
               and a["AllocMonth"] == a["Month"] and a["RequestedWafers"] is not None for a in allocs)
    assert all(c["Status"] == "Converted" for c in table(am, "CustomerDemand", sid=sid)[0])
    assert table(am, "DemandAllocation", sid="s0")[1] == 0, "the base is untouched"
    assert am.get(f"/api/scenario/{sid}").json()["changes"] == out["allocations"]
    log = am.get(f"/api/scenario/{sid}/changes").json()["changes"]
    assert log[0]["table"] == "DemandAllocation" and log[0]["col"] == "convert"

    s = am.get(f"/api/scenario/{sid}/demand/summary").json()
    assert set(s) == {"rows", "totals", "unmapped"} and s["unmapped"] == []
    assert s["rows"] and set(s["rows"][0]) == {"customer", "product", "jdp", "casdp", "month", "requested",
                                               "allocated", "cut_pct", "shifted", "wafers_req",
                                               "wafers_alloc", "published"}
    assert s["totals"]["requested"] == s["totals"]["allocated"] > 0 and s["totals"]["cut_pct"] == 0.0
    assert s["totals"]["customers"] >= 1 and s["totals"]["products"] >= 1
    assert all(r["published"] is False and r["shifted"] is False for r in s["rows"])
    one = s["rows"][0]
    filt = am.get(f"/api/scenario/{sid}/demand/summary",
                  params={"customer": one["customer"], "product": one["product"], "month": one["month"]}).json()
    assert len(filt["rows"]) >= 1 and all(r["customer"] == one["customer"] for r in filt["rows"])

    # the AM cuts one allocation and shifts another through the usual simulate path
    a0, a1 = allocs[0], allocs[1]
    r = am.post(f"/api/scenario/{sid}/changes", json={"changes": [
        {"table": "DemandAllocation", "key": a0["id"], "col": "AllocatedQty", "value": a0["AllocatedQty"] / 2},
        {"table": "DemandAllocation", "key": a1["id"], "col": "AllocMonth", "value": nxt(a1["Month"])},
        {"table": "DemandAllocation", "key": a0["id"], "col": "RequestedQty", "value": 1},
        {"table": "DemandAllocation", "key": a1["id"], "col": "AllocMonth", "value": "2026/12"},
    ]}).json()
    assert r["applied"] == 2 and [f["i"] for f in r["failed"]] == [2, 3]
    assert "cannot be changed" in r["failed"][0]["error"] and "YYYY-MM" in r["failed"][1]["error"]
    run = ws_run(am, sid, {"source": "DemandAllocation", "limit": 1})
    assert run["editable_columns"] == ["AllocatedQty", "AllocMonth", "Note"]
    s2 = am.get(f"/api/scenario/{sid}/demand/summary").json()
    assert s2["totals"]["allocated"] < s2["totals"]["requested"] and s2["totals"]["cut_pct"] > 0
    assert any(r["shifted"] for r in s2["rows"])

    # publish: forecast rows of the policy category land on the JDP nodes and the plan moves
    fd_before = table(am, "ForecastDetail", sid=sid)[1]
    r = am.post(f"/api/scenario/{sid}/demand/publish", json={})
    assert r.status_code == 200, r.text
    pub = r.json()
    assert pub["published"] == n_alloc and pub["forecast_rows"] > 0 and pub["category"] == "JD_Current"
    fds, fd_after = table(am, "ForecastDetail", sid=sid)
    jd = [f for f in fds if f["Category"] == "JD_Current"]
    assert fd_after == fd_before + pub["forecast_rows"] and len(jd) == pub["forecast_rows"]
    assert all(f["InputUoM"] == "EA" and f["Date"].endswith("-01") and f["PartName"].startswith(("CASDP-", "JDP-"))
               for f in jd)
    assert sum(f["Quantity"] for f in jd) == pytest.approx(s2["totals"]["allocated"])
    assert all(a["Status"] == "Published" for a in table(am, "DemandAllocation", sid=sid)[0])
    assert all(c["Status"] == "Published" for c in table(am, "CustomerDemand", sid=sid)[0])
    assert all(r["published"] for r in am.get(f"/api/scenario/{sid}/demand/summary").json()["rows"])
    kpi1 = am.get(f"/api/scenario/{sid}/kpis").json()
    assert kpi1 != kpi0 and kpi1["planned_orders"] >= kpi0["planned_orders"]
    assert am.post(f"/api/scenario/{sid}/demand/publish", json={}).status_code == 400, "nothing left to publish"
    ev = admin.get("/api/admin/audit", params={"sid": sid}).json()["events"]
    assert any(e["detail"].startswith("Published") for e in ev) and any("Demand conversion" in e["detail"] for e in ev)

    # re-convert (force) and re-publish replaces the same (customer, JDP, month) rows
    r = am.post(f"/api/scenario/{sid}/demand/convert", json={"force": True}).json()
    assert r["converted"] == n_cd and r["kept_edits"] == 0, "the earlier edits were applied via /changes, no UpdatedBy"
    r = am.post(f"/api/scenario/{sid}/demand/publish", json={}).json()
    assert r["forecast_rows"] == pub["forecast_rows"]
    fds2, _ = table(am, "ForecastDetail", sid=sid)
    assert len([f for f in fds2 if f["Category"] == "JD_Current"]) == pub["forecast_rows"], "replaced, not duplicated"
    # an allocation moved into the past cannot be published
    r = am.post(f"/api/scenario/{sid}/demand/convert", json={"force": True}).json()
    a = table(am, "DemandAllocation", sid=sid)[0][0]
    am.post(f"/api/scenario/{sid}/changes", json={"changes": [
        {"table": "DemandAllocation", "key": a["id"], "col": "AllocMonth", "value": "2020-01"}]})
    r = am.post(f"/api/scenario/{sid}/demand/publish", json={})
    assert r.status_code == 400 and "in the past" in r.json()["detail"]
    am.delete(f"/api/scenario/{sid}")


def test_forecast_category_roles_route_rows(loaded, admin):
    """A JD_Current row is demand; a BASECASD_Current row is a ceiling; JD_Original is ignored."""
    sid = admin.post("/api/scenario", json={"name": "roles"}).json()["sid"]
    parts, _ = table(admin, "Part", sid=sid)
    jdp = next(p for p in parts if p["Name"].startswith("JDP-"))
    node = f"{jdp['Name']}@{jdp['Site']}"
    month = nxt(CUR, 2)
    k0 = admin.get(f"/api/scenario/{sid}/kpis").json()
    r = admin.post(f"/api/scenario/{sid}/balance/casd",
                   json={"rows": [{"node": node, "month": month, "qty": 123456.0}], "category": "JD_Original"})
    assert r.status_code == 200 and r.json()["written"] == 1
    assert admin.get(f"/api/scenario/{sid}/kpis").json() == k0, "ignored categories never reach the plan"
    r = admin.post(f"/api/scenario/{sid}/balance/casd",
                   json={"rows": [{"node": node, "month": month, "qty": 5e6}], "category": "JD_Current"})
    k1 = admin.get(f"/api/scenario/{sid}/kpis").json()
    assert k1["planned_orders"] > k0["planned_orders"], "a demand-role row is planned"
    admin.delete(f"/api/scenario/{sid}")


# ------------------------------------------------------- §57 balance / CASD

def test_balance_shape_levels_and_casd_write(loaded, buod, admin):
    assert buod.get("/api/me").json()["role"] == "buod"
    out = buod.get("/api/scenario/s0/balance").json()
    assert set(out) == {"level", "months", "from", "rows", "totals", "groups", "profiles", "ms"}   # §60.4 adds groups/profiles
    assert out["level"] == "CASDP" and out["from"] == CUR and out["months"] == appmod._months_from(CUR, 12)
    assert out["rows"] and all(r["node"].startswith("CASDP-") for r in out["rows"])
    cell_keys = {"demand", "orders", "forecast", "supply", "onhand", "sr", "fe_supply", "wip", "planned",
                 "balance", "casd", "short"}
    for row in out["rows"]:
        assert set(row) == {"node", "part", "site", "type", "tm6", "stage", "fe", "group", "cells", "shortage_total",
                            "late_days"}                                                   # §60.4 adds group
        assert set(row["cells"]) == set(out["months"])
        for m, c in row["cells"].items():
            assert set(c) == cell_keys
            assert c["supply"] == pytest.approx(c["sr"] + c["fe_supply"] + c["wip"] + c["planned"])
            assert c["short"] == (c["balance"] < 0)
        assert row["fe"] is False
    assert any(c["casd"] is not None for r in out["rows"] for c in r["cells"].values()), \
        "the synthetic CASD ceilings sit on the CASDP nodes"
    assert any(c["demand"] > 0 for r in out["rows"] for c in r["cells"].values())
    for m in out["months"]:
        t = out["totals"][m]
        assert set(t) == {"demand", "supply", "balance", "short_nodes"}
        assert t["demand"] == pytest.approx(sum(r["cells"][m]["demand"] for r in out["rows"]))
        assert t["short_nodes"] == sum(1 for r in out["rows"] if r["cells"][m]["short"])

    jdp = buod.get("/api/scenario/s0/balance", params={"level": "JDP", "months": 3}).json()
    snp = buod.get("/api/scenario/s0/balance", params={"level": "SNP", "months": 3, "from": nxt(CUR)}).json()
    assert len(jdp["months"]) == 3 and all(r["node"].startswith("JDP-") for r in jdp["rows"])
    assert snp["from"] == nxt(CUR) and all(r["node"].startswith("SNP-") and r["tm6"] for r in snp["rows"])
    # JDP/CASDP cells aggregate their SNPs: the CASDP demand equals the sum over its SNPs (via the map)
    maps, _ = table(buod, "SNPtoJDPtoCASDP")
    snp_rows = {r["part"]: r for r in buod.get("/api/scenario/s0/balance", params={"level": "SNP", "months": 1}).json()["rows"]}
    casdp_rows = {r["part"]: r for r in buod.get("/api/scenario/s0/balance", params={"level": "CASDP", "months": 1}).json()["rows"]}
    c0 = next(iter(casdp_rows))
    members = {m["SNP"] for m in maps if m["CASDP"] == c0}
    assert casdp_rows[c0]["cells"][CUR]["demand"] == pytest.approx(
        sum(snp_rows[s]["cells"][CUR]["demand"] for s in members if s in snp_rows))
    short = buod.get("/api/scenario/s0/balance", params={"only_short": "true"}).json()
    assert all(any(c["short"] for c in r["cells"].values()) for r in short["rows"])
    qq = buod.get("/api/scenario/s0/balance", params={"q": c0}).json()
    assert [r["part"] for r in qq["rows"]] == [c0]
    assert buod.get("/api/scenario/s0/balance", params={"level": "X"}).status_code == 400
    assert buod.get("/api/scenario/s0/balance", params={"from": "2026/01"}).status_code == 400

    # CASD write: a planner-equivalent must branch; the write replaces same (node, month) rows
    assert buod.post("/api/scenario/s0/balance/casd", json={"rows": [{"node": f"{c0}@CORP", "month": CUR, "qty": 1}]}).status_code == 400
    sid = buod.post("/api/scenario", json={"name": "BUOD casd"}).json()["sid"]
    node = casdp_rows[c0]["node"]
    m = nxt(CUR)
    r = buod.post(f"/api/scenario/{sid}/balance/casd", json={"rows": [{"node": node, "month": m, "qty": 777000.0}]})
    assert r.status_code == 200, r.text
    assert r.json()["written"] == 1 and set(r.json()) == {"written", "recomputed", "ms"}
    rows = buod.get(f"/api/scenario/{sid}/balance", params={"q": c0, "months": 3}).json()["rows"]
    base_rows = buod.get("/api/scenario/s0/balance", params={"q": c0, "months": 3}).json()["rows"][0]["cells"]
    assert base_rows[m]["casd"] is not None, "the synthetic CASD-category ceiling sits on that month"
    assert rows[0]["cells"][m]["casd"] == pytest.approx(777000.0), \
        "the written ceiling supersedes the seeded CASD-category rows of that node-month: the user sees the number typed"
    other = nxt(CUR, 2)
    assert rows[0]["cells"][other]["casd"] == pytest.approx(base_rows[other]["casd"]), "other months untouched"
    fds, _ = table(buod, "ForecastDetail", sid=sid)
    part = node.partition("@")[0]
    ceil_rows = [f for f in fds if f["PartName"] == part and str(f["Date"])[:7] == m and f["Category"] in ("CASD", "BASECASD_Current")]
    assert len(ceil_rows) == 1 and ceil_rows[0]["Category"] == "BASECASD_Current" \
        and ceil_rows[0]["Quantity"] == 777000.0 and ceil_rows[0]["Date"] == f"{m}-01"
    assert [f for f in fds if f["PartName"] == part and f["Category"] == "JD_Current"] == \
        [f for f in table(buod, "ForecastDetail")[0] if f["PartName"] == part and f["Category"] == "JD_Current"], \
        "demand-role rows are never touched by a CASD write"
    buod.post(f"/api/scenario/{sid}/balance/casd", json={"rows": [{"node": node, "month": m, "qty": 1000.0}]})
    fds, _ = table(buod, "ForecastDetail", sid=sid)
    mine = [f for f in fds if f["Category"] == "BASECASD_Current"]
    assert len(mine) == 1 and mine[0]["Quantity"] == 1000.0, "same key replaced, not duplicated"
    assert buod.get(f"/api/scenario/{sid}/balance", params={"q": c0, "months": 3}).json()["rows"][0]["cells"][m]["casd"] == pytest.approx(1000.0)
    assert buod.get(f"/api/scenario/{sid}").json()["changes"] == 2
    assert buod.get(f"/api/scenario/{sid}/changes").json()["changes"][0]["table"] == "ForecastDetail"
    for bad in ([], [{"node": "nosite", "month": m, "qty": 1}], [{"node": node, "month": "2026-13", "qty": 1}],
                [{"node": node, "month": m, "qty": -1}]):
        assert buod.post(f"/api/scenario/{sid}/balance/casd", json={"rows": bad}).status_code == 400
    buod.delete(f"/api/scenario/{sid}")


# ------------------------------------------------------------ §58 roles

def test_roles_am_buod_ppd(loaded, am, buod, admin, anon):
    users = {u["username"]: u for u in admin.get("/api/users").json()["users"]}
    assert users["am"] == {**users["am"], "name": "Account Manager", "role": "am"}
    assert users["buod"]["name"] == "BUOD Planner" and users["buod"]["role"] == "buod"
    for c in (am, buod):
        assert c.post("/api/load", json={"preset": "small"}).status_code == 403
        assert c.get("/api/admin/engine").status_code == 403
        sid = c.post("/api/scenario", json={"name": "mine"}).json()["sid"]
        assert c.get(f"/api/scenario/{sid}").json()["owner"] == c.login["user"]["username"]
        assert c.post(f"/api/scenario/{sid}/commit").status_code == 200
        assert c.delete(f"/api/scenario/{sid}").status_code == 200
    theirs = am.post("/api/scenario", json={"name": "am only"}).json()["sid"]
    assert buod.delete(f"/api/scenario/{theirs}").status_code == 403
    # someone else's scenario: every planning write is refused with the owner
    # message (the one the UI shows next to its Branch button), never the
    # misleading "administrator required"
    owner_msg = "Only the scenario owner or an administrator can change this scenario; branch your own copy"
    for path, body in ((f"/api/scenario/{theirs}/balance/casd", {"rows": [{"node": "x@y", "month": "2026-11", "qty": 1}]}),
                       (f"/api/scenario/{theirs}/demand/convert", {}),
                       (f"/api/scenario/{theirs}/demand/publish", {})):
        r = buod.post(path, json=body)
        assert r.status_code == 403 and r.json() == {"detail": owner_msg}, (path, r.text)
    assert admin.post(f"/api/scenario/{theirs}/demand/convert", json={}).status_code == 200, "admin passes the owner rule"
    am.delete(f"/api/scenario/{theirs}")
    r = admin.post("/api/users", json={"username": "pp", "name": "PPD", "role": "ppd", "password": "pp"})
    assert r.status_code == 200 and r.json()["role"] == "ppd"
    r = admin.post("/api/users", json={"username": "zz", "name": "Z", "role": "root", "password": "x"})
    assert r.status_code == 400 and r.json()["detail"] == "role must be one of planner, admin, am, buod, ppd"
    pp = TestClient(appmod.app)
    login(pp, "pp", "pp")
    assert pp.get("/api/me").json()["role"] == "ppd" and pp.get("/api/workbooks").status_code == 200
    admin.delete("/api/users/pp")


# ------------------------------------------------------------- §59 seeds

def test_seeds_and_balance_kind(loaded, planner, env):
    out = planner.get("/api/workbooks").json()
    books = {w["id"]: w for w in out["workbooks"]}
    sheets = {w["id"]: w for w in out["worksheets"]}
    assert books["wb_demand"]["name"] == "Demand Conversion (AM)" and books["wb_demand"]["owner"] == "system"
    assert books["wb_demand"]["sheets"] == ["ws_customer_demand", "ws_allocation", "ws_alloc_by_month"]
    assert books["wb_balance"]["name"] == "Balance Check"
    assert books["wb_balance"]["sheets"] == ["ws_balance", "ws_forecast_detail", "ws_sched_receipts"]
    assert sheets["ws_balance"] == {**sheets["ws_balance"], "kind": "balance", "name": "Balance (CASDP)",
                                    "balance": {"level": "CASDP", "months": 12, "measure": "balance",
                                                "only_short": False}}
    assert sheets["ws_customer_demand"]["source"] == "CustomerDemand"
    assert sheets["ws_alloc_by_month"]["kind"] == "crosstab" and sheets["ws_alloc_by_month"]["crosstab"]["cols"] == ["AllocMonth"]
    tile = next(t for t in books["wb4"]["tiles"] if t["worksheet"] == "ws_balance")
    assert tile == {"worksheet": "ws_balance", "w": 12, "h": 3, "title": "Balance (CASDP)"}
    for wid in ("ws_customer_demand", "ws_allocation", "ws_forecast_detail", "ws_sched_receipts"):
        assert ws_run(planner, "s0", sheets[wid])["columns"] == sheets[wid]["columns"]
    r = planner.post("/api/worksheet/crosstab", json={"sid": "s0", "worksheet": sheets["ws_alloc_by_month"]})
    assert r.status_code == 200
    # kind validation
    r = planner.post("/api/worksheets", json={"kind": "balance", "name": "b",
                                               "balance": {"level": "XX", "months": 99, "measure": "nope",
                                                           "only_short": True}})
    assert r.json()["balance"] == {"level": "CASDP", "months": 36, "measure": "balance", "only_short": True}
    inferred = planner.post("/api/worksheets", json={"name": "b2", "balance": {"level": "SNP"}}).json()
    assert inferred["kind"] == "balance" and inferred["balance"]["level"] == "SNP" and inferred["balance"]["months"] == 12
    for w in (r.json(), inferred):
        planner.delete(f"/api/worksheets/{w['id']}")
    # upgrade of an existing seeded file adds both workbooks, their sheets and the tile
    d = env / "v12up"
    d.mkdir()
    f = d / "workbooks.json"
    f.write_text(json.dumps(_v7_file(), ensure_ascii=False), encoding="utf-8")
    mp = pytest.MonkeyPatch()
    mp.setattr(appmod, "WORKBOOK_FILE", f)
    mp.setattr(appmod, "WB", {"workbooks": {}, "worksheets": {}})
    mp.setattr(appmod, "_wb_seq", {"wb": 0, "ws": 0})
    mp.setattr(appmod, "_wb_state", {"ready": False})
    try:
        up = planner.get("/api/workbooks").json()
        ub = {w["id"]: w for w in up["workbooks"]}
        assert ub["wb_demand"]["sheets"] == ["ws_customer_demand", "ws_allocation", "ws_alloc_by_month"]
        assert ub["wb_balance"]["sheets"] == ["ws_balance", "ws_forecast_detail", "ws_sched_receipts"]
        assert any(t["worksheet"] == "ws_balance" and t["w"] == 12 for t in ub["wb4"]["tiles"])
        assert ub["wb5"]["sheets"] == ["ws20"], "user workbook untouched"
    finally:
        mp.undo()


# ------------------------------------------------- §46 restore replays a publish

def test_restore_replays_convert_edit_and_publish(loaded, am, admin):
    sid = am.post("/api/scenario", json={"name": "replay me"}).json()["sid"]
    am.post(f"/api/scenario/{sid}/demand/convert", json={})
    a = table(am, "DemandAllocation", sid=sid)[0][0]
    am.post(f"/api/scenario/{sid}/changes", json={"changes": [
        {"table": "DemandAllocation", "key": a["id"], "col": "AllocatedQty", "value": a["AllocatedQty"] / 4}]})
    pub = am.post(f"/api/scenario/{sid}/demand/publish", json={}).json()
    parts, _ = table(am, "Part", sid=sid)
    node = next(f"{p['Name']}@{p['Site']}" for p in parts if p["Name"].startswith("CASDP-"))
    am.post(f"/api/scenario/{sid}/balance/casd", json={"rows": [{"node": node, "month": nxt(CUR), "qty": 4321.0}]})

    def snapshot():
        fds, _ = table(am, "ForecastDetail", sid=sid)
        mine = sorted([f for f in fds if f["Category"] in ("JD_Current", "BASECASD_Current")],
                      key=lambda f: f["id"])
        allocs, _ = table(am, "DemandAllocation", sid=sid)
        return (mine, sorted((x["id"], x["AllocatedQty"], x["Status"]) for x in allocs),
                am.get(f"/api/scenario/{sid}/kpis", params={"vs": "s0"}).json(),
                am.get(f"/api/scenario/{sid}").json()["changes"])

    before = snapshot()
    assert before[0] and before[3] > 0
    lid = appmod.ST.load_id
    kinds = [e["kind"] for e in persist.events_for_load(lid) if e["sid"] == sid]
    assert kinds == ["branch", "demand_convert", "change", "demand_publish", "casd_publish"]

    appmod.ST = appmod.State()                          # a new process
    scenario_mod._sid_seq = count(1)
    r = admin.post("/api/load", json={"preset": "small"})
    assert r.status_code == 200 and r.json()["restored"]["failed"] == 0
    after = snapshot()
    assert after == before, "forecast rows, allocations, KPIs and the change count come back identical"
    assert r.json()["restored"]["events"] >= 5
