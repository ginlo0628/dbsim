# -*- coding: utf-8 -*-
"""v13 acceptance (CONTRACTS.md §60): Product Group balance profiles.

Engine half (hand-built network, numbers computed by hand in the docstrings):
group resolution and inheritance, every switch of the ProductGroup row, the
default-profile equivalence. API half (fresh engine per module, via the v7
fixtures): the admin endpoints, the balance group column / filter / summary,
propagation to child scenarios, control.json round trip and §46 replay.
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
from core.store import Store  # noqa: E402
from data import registry  # noqa: E402
from data.schema import create_tables  # noqa: E402
from data.synth import PRODUCT_GROUPS, generate  # noqa: E402
from engine.incremental import IncrementalPlanner  # noqa: E402
from engine.mrp import TODAY, get_index, normalize_profile, plan  # noqa: E402
from engine import demand as demand_mod  # noqa: E402
from tests.test_api_v7 import admin, anon, env, loaded, login, planner  # noqa: E402,F401

CUR = TODAY[:7]
ADMIN_MSG = "Administrator permission required"
GP = "/api/control/product-groups"


def nxt(month, k=1):
    y, m = int(month[:4]), int(month[5:7])
    carry, mm = divmod(m - 1 + k, 12)
    return f"{y + carry:04d}-{mm + 1:02d}"


def table(client, name, sid="s0", **params):
    r = client.get(f"/api/table/{name}", params={"sid": sid, "limit": 500, **params})
    assert r.status_code == 200, r.text
    t = r.json()
    return [dict(zip(t["columns"], row)) for row in t["rows"]], t["total"]


# ============================================================ engine fixtures

def _fd(fid, cat, part, qty, date, site="F1"):
    return {"id": fid, "Category": cat, "CustomerId": "C1", "CustomerSite": "HQ",
            "PartName": part, "PartSite": site, "Date": date, "Quantity": float(qty),
            "DemandType": "CASD" if cat in ("CASD", "BASECASD_Current") else "Forecast",
            "InputUoM": "EA", "UoMQuantity": None}


def group_net(H):
    """One grouped product line plus the fallback cases.

    C1@F1 (CASDP, Config, group G1) -> J1@F1 (JDP, Config, no group) -> ED2@F1
    (SNP, Make, no group) through a Planning BOM and the SNPtoJDPtoCASDP map;
    ED1@F1 (Make, group G1 directly) with everything the switches touch:

        orders    ORD1 400 @2026-11-10 (Order)
        forecast  CASD 1000 (11-30) + BASECASD_Current 500 (11-01)  = ceiling 1500
                  JD_Current 300 @11-15, RHJD_Current 200 @11-20   = demand rows
        receipts  FECASD 100 @11-01, FEJD 50 @11-02, WIP 70 @11-03, PO 30 @11-04
        on hand   Available 10 + Nettable 20

    RAW@F1 is a component of ED1 (where-used, one level). LONE@F1 has nothing
    (-> default). D0@F1 (group G2) -> D1 -> ... -> D7 is a seven-level chain:
    D6 is six levels below D0 (-> G2), D7 seven (-> default).
    """
    chain = [H.mk_part(f"D{k}", "F1", type="Make" if k < 7 else "Buy", lead_time=0)
             for k in range(8)]
    store, base = H.build_scn(
        parts=[H.mk_part("C1", "F1", type="Config"), H.mk_part("J1", "F1", type="Config"),
               H.mk_part("ED1", "F1", type="Make", lead_time=0, onhand=0.0),
               H.mk_part("ED2", "F1", type="Make", lead_time=0),
               H.mk_part("RAW", "F1", type="Buy", lead_time=0),
               H.mk_part("LONE", "F1", type="Buy", lead_time=0),
               H.mk_part("BAD", "F1", type="Buy", lead_time=0)] + chain,
        boms=[H.mk_bom("B1", "C1", "J1", bom_type="Planning", option_ratio=100.0),
              H.mk_bom("B2", "J1", "ED2", bom_type="Planning", option_ratio=100.0),
              H.mk_bom("B3", "ED1", "RAW", qty_per=2.0)]
             + [H.mk_bom(f"BD{k}", f"D{k}", f"D{k + 1}") for k in range(7)],
        demands=[H.mk_demand("ORD1", "ED1", 400.0, "2026-11-10", demand_type="Order")],
        supplies=[H.mk_supply("SR1", "ED1", 100.0, "2026-11-01", supply_type="FECASD"),
                  H.mk_supply("SR2", "ED1", 50.0, "2026-11-02", supply_type="FEJD"),
                  H.mk_supply("SR3", "ED1", 70.0, "2026-11-03", supply_type="WIP"),
                  H.mk_supply("SR4", "ED1", 30.0, "2026-11-04", supply_type="PO")],
        forecast=[_fd("FC1", "CASD", "ED1", 1000.0, "2026-11-30"),
                  _fd("FC2", "BASECASD_Current", "ED1", 500.0, "2026-11-01"),
                  _fd("FD1", "JD_Current", "ED1", 300.0, "2026-11-15"),
                  _fd("FD2", "RHJD_Current", "ED1", 200.0, "2026-11-20")],
    )
    oh = store.table("OnHand")
    oh.append({"id": "OH1", "PartName": "ED1", "Site": "F1", "Type": "Available",
               "Location": "MAIN", "Quantity": 10.0, "ExpiryDate": None})
    oh.append({"id": "OH2", "PartName": "ED1", "Site": "F1", "Type": "Nettable",
               "Location": "MAIN", "Quantity": 20.0, "ExpiryDate": None})
    tm = store.table("SNPtoJDPtoCASDP")
    tm.append({"id": "M1", "TM6": "T1", "SNP": "ED1", "JDP": "J1", "CASDP": "C1"})
    tm.append({"id": "M2", "TM6": "T1", "SNP": "ED2", "JDP": "J1", "CASDP": "C1"})
    tp = store.table("Part")
    for name, g in (("C1", "G1"), ("ED1", "G1"), ("D0", "G2")):
        tp.set(tp.idx_of(f"{name}@F1"), "ProductGroup1", g)
    registry.seed_control(store)                  # default + G1 + G2, all at the defaults
    tp.set(tp.idx_of("BAD@F1"), "ProductGroup1", "Nope")   # a group with no control row
    return store, base


def group_idx(sc, gid):
    for i in sc.rows("ProductGroup"):
        if sc.get("ProductGroup", i, "id") == gid:
            return i
    raise AssertionError(f"no ProductGroup row {gid!r}")


def refs(H, res, node, kind="demand"):
    return sorted(e["ref"] for e in H.events_of(res, node, kind))


def casd_row(res, node, month):
    return next(r for r in res.nodes[node].casd if r["month"] == month)


def first_planned_qty(H, res, node):
    return H.planned_of(res, node)[0]["qty"]


# ===================================================== §60.1 group resolution

def test_group_resolution_and_inheritance(H):
    store, base = group_net(H)
    ix = get_index(base)
    g = ix.group_of
    assert g("C1@F1") == "G1" and g("ED1@F1") == "G1", "(1) own Part.ProductGroup1"
    assert g("J1@F1") == "G1", "(2) a JDP takes its CASDP's group through the map"
    assert g("ED2@F1") == "G1", "(2) an SNP climbs SNP -> JDP -> CASDP"
    assert g("RAW@F1") == "G1", "(3) where-used: the component of a grouped assembly"
    assert g("D6@F1") == "G2" and g("D7@F1") == "default", "(3) stops after six levels"
    assert g("LONE@F1") == "default" and g("BAD@F1") == "default", \
        "(4) nothing matches / a group the control table does not know"
    assert g("nowhere@F1") == "default"
    prof = ix.profile_of("ED1@F1")
    assert prof["orders_count"] and prof["orders_consume"] and prof["planned_count"]
    assert prof["forecast_categories"] == frozenset() and prof["wip_types"] == {"wip"}
    assert prof["horizon_months"] == 12
    assert ix.profile_of("LONE@F1") == ix.profiles["default"]
    # (1) is read live: a what-if edit of ProductGroup1 moves the node at once
    sc = base.branch("regroup")
    sc.set("Part", sc.idx_of("Part", "ED1@F1"), "ProductGroup1", "G2")
    assert get_index(sc).group_of("ED1@F1") == "G2"
    assert get_index(sc).group_of("RAW@F1") == "G2", "where-used follows the parent"
    assert get_index(base).group_of("ED1@F1") == "G1", "the base is untouched"
    # list columns: trimmed, case-insensitive
    assert registry.split_list(" FECASD , fejd,,WIP ") == ("fecasd", "fejd", "wip")
    assert registry.split_list(None) == () and registry.split_list("") == ()


def test_seed_control_rows_and_control_tables():
    store = Store()
    create_tables(store)
    generate(store, "small")
    made = registry.seed_control(store)
    assert made > 0
    pg = store.table("ProductGroup")
    rows = {pg.get(i, "id"): {c: pg.get(i, c) for c in pg.colnames} for i in range(pg.n)}
    assert "default" in rows and len(rows) >= 2, "default + one row per Part.ProductGroup1 value"
    part = store.table("Part")
    used = {part.get(i, "ProductGroup1") for i in range(part.n)} - {None, ""}
    assert set(rows) == used | {"default"}
    for gid, row in rows.items():
        assert row["value"] == gid
        for col, dflt in registry.PRODUCT_GROUP_DEFAULTS.items():
            assert row[col] == dflt, (gid, col)
        if gid != "default":
            assert row["description"] == "Example group; decide per group"
    assert registry.CONTROL_SCHEMA["ProductGroup"][:3] == ["id", "value", "description"]
    assert registry.GOVERNS["ProductGroup"] == [("Part", "ProductGroup1")]
    assert registry.ENUMS[("ProductGroup", "orders_count")] == ["Y", "N"]
    assert registry.ENUMS[("ProductGroup", "planned_count")] == ["Y", "N"]
    assert scenario_mod.CONTROL_TABLES >= {"ProductGroup"}
    assert registry.layer_of("ProductGroup") == "control" and registry.is_editable("ProductGroup")


def test_synth_groups_are_inherited_down_the_chain():
    for preset in ("small", "medium"):
        store = Store()
        create_tables(store)
        gen = generate(store, preset)
        part = store.table("Part")
        by_name = {part.get(i, "Name"): part.get(i, "ProductGroup1") for i in range(part.n)}
        casdp = {n: g for n, g in by_name.items() if n.startswith("CASDP-")}
        assert casdp and all(g in PRODUCT_GROUPS for g in casdp.values())
        assert gen["product_groups"] == len(set(casdp.values()))
        assert all(by_name[n] is None for n in by_name if n.startswith(("RAW-", "RAWX-"))), \
            "raw material stays blank and falls back to default"
        assert all(g is None or g in PRODUCT_GROUPS for g in by_name.values())
        tm = store.table("SNPtoJDPtoCASDP")
        for i in range(tm.n):
            snp, jdp, c = tm.get(i, "SNP"), tm.get(i, "JDP"), tm.get(i, "CASDP")
            assert by_name[jdp] is not None and by_name[snp] is not None
            # every mapped JDP / SNP inherited from one of its parents
            assert by_name[jdp] in {casdp[x] for x in casdp}
        assert any(by_name[n] for n in by_name if n.startswith("TM32-")), "wafers inherit"
        assert sum(1 for g in by_name.values() if g is None) > 0


# ============================================================= §60.3 switches

def _planned_and_demand(H, res, node):
    return (round(sum(p["qty"] for p in res.nodes[node].planned), 6),
            round(sum(e["qty"] for e in H.events_of(res, node, "demand")), 6))


def test_baseline_of_the_grouped_node(H):
    """ED1: receipts 250 + on hand 30 = 280 before the 400 order on 11-10 ->
    planned 120; JD 300 -> 300; RHJD 200 -> 200; the ceiling 1500 minus the
    900 consuming demands leaves 600 of remaining forecast on 11-30 -> 600."""
    _, base = group_net(H)
    res = plan(base, today=TODAY)
    assert refs(H, res, "ED1@F1") == ["FC:ED1@F1:2026-11", "FD:FD1", "FD:FD2", "ORD1"]
    assert refs(H, res, "ED1@F1", "receipt") == ["SR1", "SR2", "SR3", "SR4"]
    assert [p["qty"] for p in H.planned_of(res, "ED1@F1")] == [120.0, 300.0, 200.0, 600.0]
    assert _planned_and_demand(H, res, "ED1@F1") == (1220.0, 1500.0)
    c = casd_row(res, "ED1@F1", "2026-11")
    assert (c["ceiling"], c["orders"], c["remaining"]) == (1500.0, 900.0, 600.0)
    assert res.nodes["ED1@F1"].onhand == 30.0


def _switched(H, col, value, gid="G1"):
    store, base = group_net(H)
    store.table("ProductGroup").set(group_idx(base, gid), col, value)
    return store, base, plan(base, today=TODAY)


def test_orders_count_n_drops_the_real_orders(H):
    _, base, res = _switched(H, "orders_count", "N")
    assert "ORD1" not in refs(H, res, "ED1@F1")
    c = casd_row(res, "ED1@F1", "2026-11")
    assert (c["orders"], c["remaining"]) == (500.0, 1000.0), "only the two forecast rows consume"
    assert [p["qty"] for p in H.planned_of(res, "ED1@F1")] == [20.0, 200.0, 1000.0]
    rows = [r for r in demand_mod.casd(base) if r["node"] == "ED1@F1"]
    assert rows and rows[0]["orders"] == 500.0, "the CASD table agrees with the planner"


def test_orders_consume_n_stacks_orders_on_top_of_the_ceiling(H):
    _, base, res = _switched(H, "orders_consume", "N")
    assert "ORD1" in refs(H, res, "ED1@F1"), "the order is still demand"
    c = casd_row(res, "ED1@F1", "2026-11")
    assert (c["orders"], c["remaining"]) == (500.0, 1000.0)
    assert _planned_and_demand(H, res, "ED1@F1")[1] == 1900.0, "400 + 300 + 200 + 1000"
    rows = [r for r in demand_mod.casd(base) if r["node"] == "ED1@F1"]
    assert rows[0]["orders"] == 500.0


def test_forecast_categories_filter_demand_rows(H):
    _, base, res = _switched(H, "forecast_categories", " jd_current ")
    assert refs(H, res, "ED1@F1") == ["FC:ED1@F1:2026-11", "FD:FD1", "ORD1"], "RHJD is ignored"
    c = casd_row(res, "ED1@F1", "2026-11")
    assert (c["orders"], c["remaining"]) == (700.0, 800.0)
    conv = get_index(base).conv
    assert conv["ignored"] == 1 and "FD2" not in [base.get("ForecastDetail", i, "id")
                                                  for i in conv["demand_rows"]["ED1@F1"]]


def test_ceiling_categories_filter_ceiling_rows(H):
    _, base, res = _switched(H, "ceiling_categories", "CASD")
    c = casd_row(res, "ED1@F1", "2026-11")
    assert (c["ceiling"], c["orders"], c["remaining"]) == (1000.0, 900.0, 100.0)
    assert _planned_and_demand(H, res, "ED1@F1")[1] == 1000.0
    assert get_index(base).forecast["ED1@F1"] == {"2026-11": 1000.0}


def test_onhand_types_filter_opening_stock(H):
    _, base, res = _switched(H, "onhand_types", "nettable")
    assert res.nodes["ED1@F1"].onhand == 20.0
    assert first_planned_qty(H, res, "ED1@F1") == 130.0, "20 + 250 - 400"
    assert get_index(base).onhand.get("ED1@F1") == 20.0
    assert get_index(base).onhand.get("ED2@F1", 0.0) == 0.0


def test_fe_types_picks_one_front_end_type(H):
    _, base, res = _switched(H, "fe_types", "FECASD")
    assert refs(H, res, "ED1@F1", "receipt") == ["SR1", "SR3", "SR4"], "FEJD dropped, WIP/PO kept"
    assert first_planned_qty(H, res, "ED1@F1") == 170.0, "30 + 200 - 400"


def test_sr_ignore_types_drop_receipts_everywhere(H):
    _, base, res = _switched(H, "sr_ignore_types", " wip , PO ")
    assert refs(H, res, "ED1@F1", "receipt") == ["SR1", "SR2"]
    assert first_planned_qty(H, res, "ED1@F1") == 220.0, "30 + 150 - 400"


def test_switches_on_another_group_leave_the_node_alone(H):
    store, base = group_net(H)
    pg = store.table("ProductGroup")
    i2 = group_idx(base, "G2")
    for col, v in (("orders_count", "N"), ("fe_types", "FECASD"), ("onhand_types", "Nettable"),
                   ("sr_ignore_types", "WIP,PO"), ("ceiling_categories", "CASD")):
        pg.set(i2, col, v)
    before = plan(group_net(H)[1], today=TODAY)
    H.assert_plans_equal(plan(base, today=TODAY), before, label="G2 switched, ED1 is G1",
                         names=("G2 switched", "defaults"))


def _balance_rows(sc, level="SNP", months=("2026-10", "2026-11", "2026-12"), **kw):
    ip = IncrementalPlanner(sc, today=TODAY)
    ip.full()
    rows, totals, groups, profiles = appmod._balance(sc, ip, level, list(months), **kw)
    return {r["node"]: r for r in rows}, totals, groups, profiles


def test_planned_count_n_only_changes_balance_supply_and_short(H):
    store_y, base_y = group_net(H)
    store_n, base_n = group_net(H)
    store_n.table("ProductGroup").set(group_idx(base_n, "G1"), "planned_count", "N")
    H.assert_plans_equal(plan(base_y, today=TODAY), plan(base_n, today=TODAY),
                         label="planned_count", names=("Y", "N"))
    ry, _, _, _ = _balance_rows(base_y)
    rn, _, groups, profiles = _balance_rows(base_n)
    cy, cn = ry["ED1@F1"]["cells"]["2026-11"], rn["ED1@F1"]["cells"]["2026-11"]
    assert cy["planned"] == cn["planned"] == 1220.0, "planned is still reported"
    assert cy["supply"] == pytest.approx(cy["sr"] + cy["fe_supply"] + cy["wip"] + cy["planned"])
    assert cn["supply"] == pytest.approx(cn["sr"] + cn["fe_supply"] + cn["wip"]) == 250.0
    assert (cn["sr"], cn["fe_supply"], cn["wip"]) == (30.0, 150.0, 70.0)
    assert cy["balance"] == pytest.approx(30 + 250 + 1220 - 1500) and cy["short"] is False
    assert cn["balance"] == pytest.approx(30 + 250 - 1500) and cn["short"] is True
    assert rn["ED1@F1"]["group"] == "G1" and rn["LONE@F1"]["group"] == "default" \
        if "LONE@F1" in rn else rn["ED1@F1"]["group"] == "G1"
    assert {g["id"] for g in groups} >= {"G1"} and profiles["G1"]["planned_count"] == "N"
    assert "default" in profiles


def test_balance_buckets_follow_the_profile(H):
    store, base = group_net(H)
    pg = store.table("ProductGroup")
    i1 = group_idx(base, "G1")
    pg.set(i1, "sr_ignore_types", "PO")
    pg.set(i1, "fe_types", "FEJD")
    pg.set(i1, "wip_types", "WIP,FEJD")           # FE* is bucketed as FE first (v12 order)
    pg.set(i1, "orders_count", "N")
    rows, _, _, _ = _balance_rows(base)
    c = rows["ED1@F1"]["cells"]["2026-11"]
    assert c["sr"] == 0.0, "PO ignored, nothing else is plain"
    assert c["fe_supply"] == 50.0 and c["wip"] == 70.0, "FEJD kept as FE, FECASD dropped"
    assert c["orders"] == 0.0 and c["forecast"] == 500.0
    assert c["demand"] == pytest.approx(500.0 + 1000.0), "two forecast rows + the remaining ceiling"


def test_default_profile_reproduces_v12_everywhere(H):
    """The seeded rows and a missing table must give the same plan and the same
    balance, on the hand-built network and on the synthetic one."""
    store_a, base_a = group_net(H)
    store_b, base_b = group_net(H)
    store_b.tables.pop("ProductGroup")
    H.assert_plans_equal(plan(base_a, today=TODAY), plan(base_b, today=TODAY),
                         label="hand-built", names=("seeded", "no table"))

    s1 = H.synth_store("small", seed=42)
    registry.seed_control(s1)
    assert s1.table("ProductGroup").n >= 2
    s2 = H.synth_store("small", seed=42)
    registry.seed_control(s2)
    s2.tables.pop("ProductGroup")
    b1, b2 = H.base_scenario(s1), H.base_scenario(s2)
    H.assert_plans_equal(plan(b1, today=TODAY), plan(b2, today=TODAY),
                         label="synth-small", names=("seeded", "no table"))
    months = [CUR, nxt(CUR), nxt(CUR, 2)]
    for level in ("CASDP", "JDP", "SNP"):
        r1, t1, g1, p1 = _balance_rows(b1, level, months)
        r2, t2, g2, p2 = _balance_rows(b2, level, months)
        assert t1 == t2 and set(r1) == set(r2) and r1
        for node in r1:
            a, b = dict(r1[node]), dict(r2[node])
            assert a.pop("group") in p1 and b.pop("group") == "default"
            assert a == b, (level, node)
        assert sum(g["nodes"] for g in g1) == len(r1) and len(g1) >= 2
        assert g2 == [{"id": "default", "nodes": len(r2), "short_nodes": sum(
            1 for r in r2.values() if any(c["short"] for c in r["cells"].values()))}]
        assert p2 == {}


def test_incremental_after_group_edits_equals_cold_plan(H):
    store, base = group_net(H)
    sc = base.branch("profile what-if")
    ip = IncrementalPlanner(sc, today=TODAY)
    before = ip.full().snapshot()
    i1 = group_idx(sc, "G1")
    moved = 0
    for col, value in (("orders_count", "N"), ("orders_count", "Y"), ("orders_consume", "N"),
                       ("fe_types", "FECASD"), ("sr_ignore_types", "WIP"),
                       ("onhand_types", "Nettable"), ("forecast_categories", "JD_Current"),
                       ("ceiling_categories", "CASD"), ("planned_count", "N")):
        info = ip.apply_change("ProductGroup", i1, col, value)
        assert info["recomputed"] >= 1
        H.assert_plans_equal(ip.result(), plan(sc, today=TODAY), label=f"{col}={value}",
                             names=("incremental", "full"))
        moved += 1 if H.norm_planned(ip.result().nodes["ED1@F1"].planned) != \
            H.norm_planned(before.nodes["ED1@F1"].planned) else 0
    assert moved >= 5
    assert sc.get("ProductGroup", i1, "orders_consume") == "N"
    assert base.get("ProductGroup", i1, "orders_consume") == "Y", "the base keeps its profile"
    H.assert_plans_equal(plan(base, today=TODAY), before, label="base", names=("base", "before"))
    # a what-if regrouping of the node itself is seen by the planner too
    sc2 = base.branch("regroup")
    ip2 = IncrementalPlanner(sc2, today=TODAY)
    ip2.full()
    store.table("ProductGroup").set(group_idx(base, "G2"), "orders_count", "N")
    ip2.invalidate(set(ip2.graph.nodes))
    ip2.recompute()
    info = ip2.apply_change("Part", sc2.idx_of("Part", "ED1@F1"), "ProductGroup1", "G2")
    assert info["recomputed"] >= 1 and "ORD1" not in refs(H, ip2.result(), "ED1@F1")
    H.assert_plans_equal(ip2.result(), plan(sc2, today=TODAY), label="regroup",
                         names=("incremental", "full"))


# ============== §60.3 what-if edits that move a node's group: incremental == cold

def _row_idx(sc, table, rid):
    for i in sc.rows(table):
        if sc.get(table, i, "id") == rid:
            return i
    raise AssertionError(f"no {table} row {rid!r}")


def _order(did, part, qty=100.0, due="2026-11-10"):
    return {"id": did, "Id": did, "Line": "1", "Site": "F1", "PartName": part,
            "Customer": "C1", "OrderType": "Order", "OrderPriority": 1,
            "DueDate": due, "RequestDate": due, "Quantity": float(qty), "Status": "Open"}


def _part(name, typ):
    return {"id": f"{name}@F1", "Name": name, "Site": "F1", "Description": name,
            "Type": typ, "UnitOfMeasure": "EA", "ProductFamily": "GEN",
            "ProductGroup1": None, "TM6": None, "StageSegmentL1": None,
            "GrossDiePerWafer": None, "AdjustedGrossDiePerWafer": None, "SafetyStock": 0.0}


def _bom_row(bid, parent, comp):
    return {"id": bid, "AssemblyName": parent, "AssemblySiteValue": "F1",
            "ComponentName": comp, "ComponentSiteValue": "F1", "QuantityPer": 1.0,
            "Scrap": 0.0, "Type": "Normal", "OptionRatio": 100.0, "Alternate": "Primary",
            "EffectiveInDate": None, "EffectiveOutDate": None}


def _same_as_cold(H, ip, sc, label):
    H.assert_plans_equal(ip.result(), plan(sc, today=TODAY), label=label,
                         names=("incremental", "full"))


def _reparent_net(H):
    """A@F1 (G1) -> X -> Y (order 100); B@F1 (G2) stands alone. Both groups
    drop real orders, so Y's order is planned only while Y resolves to default."""
    store, base = H.build_scn(
        parts=[H.mk_part("A", "F1", type="Make", lead_time=0),
               H.mk_part("B", "F1", type="Make", lead_time=0),
               H.mk_part("X", "F1", type="Make", lead_time=0),
               H.mk_part("Y", "F1", type="Buy", lead_time=0)],
        boms=[H.mk_bom("BAX", "A", "X"), H.mk_bom("BXY", "X", "Y")],
        demands=[H.mk_demand("ORDY", "Y", 100.0, "2026-11-10", demand_type="Order")],
    )
    tp = store.table("Part")
    tp.set(tp.idx_of("A@F1"), "ProductGroup1", "G1")
    tp.set(tp.idx_of("B@F1"), "ProductGroup1", "G2")
    registry.seed_control(store)
    return store, base


def test_map_whatif_edit_regroups_at_once_and_replans(H):
    """Map row M1 (ED1 -> J1 -> C1) is re-pointed to SNP=LONE in a branch. The
    map is a PLANNING_TABLE (light epoch only), yet LONE must resolve to G1
    right away -- the name maps live in the light cache, not in build_index --
    and with G1 at orders_count=N its order must leave the incremental plan."""
    store, base = group_net(H)
    store.table("IndependentDemand").append(_order("ORDL", "LONE"))
    store.table("ProductGroup").set(group_idx(base, "G1"), "orders_count", "N")
    sc = base.branch("map what-if")
    ip = IncrementalPlanner(sc, today=TODAY)
    ip.full()
    assert get_index(sc).group_of("LONE@F1") == "default"
    assert "ORDL" in refs(H, ip.result(), "LONE@F1")
    ce = sc.chain_epoch()
    info = ip.apply_change("SNPtoJDPtoCASDP", _row_idx(sc, "SNPtoJDPtoCASDP", "M1"), "SNP", "LONE")
    assert sc.chain_epoch() == ce, "a map edit never bumps the structural epoch"
    ix = get_index(sc)
    assert ix.group_of("LONE@F1") == "G1", "group_of served a stale SNP/JDP map"
    assert ix.jdp_of_snp.get("LONE") == ["J1"] and "ED1" not in ix.jdp_of_snp
    assert ix.snps_of_jdp["J1"] == ["ED2", "LONE"] and ix.jdps_of_casdp["C1"] == ["J1"]
    assert "LONE@F1" in info["nodes"], "the re-pointed SNP was seeded"
    assert "ORDL" not in refs(H, ip.result(), "LONE@F1")
    _same_as_cold(H, ip, sc, "map SNP=LONE")
    # pointing the row back at ED1 sends LONE back to default (and its order returns)
    info = ip.apply_change("SNPtoJDPtoCASDP", _row_idx(sc, "SNPtoJDPtoCASDP", "M1"), "SNP", "ED1")
    assert "LONE@F1" in info["nodes"], "the SNP the row named before the edit was seeded"
    assert get_index(sc).group_of("LONE@F1") == "default"
    assert "ORDL" in refs(H, ip.result(), "LONE@F1")
    _same_as_cold(H, ip, sc, "map SNP=ED1 again")
    assert get_index(base).group_of("LONE@F1") == "default", "the base keeps its map"
    assert get_index(base).jdp_of_snp["ED1"] == ["J1"]


def test_map_insert_and_delete_regroup_the_snp(H):
    """S9 has no BOM edge to anything; a new map row S9 -> J9 -> C1 is the only
    thing that puts it in G1 (orders_count=N), and deleting it undoes that."""
    store, base = group_net(H)
    tp = store.table("Part")
    tp.append(_part("J9", "Config"))
    tp.append(_part("S9", "Make"))
    store.table("IndependentDemand").append(_order("ORD9", "S9"))
    store.table("ProductGroup").set(group_idx(base, "G1"), "orders_count", "N")
    sc = base.branch("map rows")
    ip = IncrementalPlanner(sc, today=TODAY)
    ip.full()
    assert get_index(sc).group_of("S9@F1") == "default" and "ORD9" in refs(H, ip.result(), "S9@F1")
    idx, info = ip.apply_insert("SNPtoJDPtoCASDP",
                                {"id": "M9", "TM6": "T1", "SNP": "S9", "JDP": "J9", "CASDP": "C1"})
    assert info["recomputed"] >= 1 and "S9@F1" in info["nodes"]
    assert get_index(sc).group_of("S9@F1") == "G1" and get_index(sc).group_of("J9@F1") == "G1"
    assert "ORD9" not in refs(H, ip.result(), "S9@F1")
    _same_as_cold(H, ip, sc, "map insert")
    info = ip.apply_delete("SNPtoJDPtoCASDP", idx)
    assert info["recomputed"] >= 1
    assert get_index(sc).group_of("S9@F1") == "default" and "ORD9" in refs(H, ip.result(), "S9@F1")
    _same_as_cold(H, ip, sc, "map delete")


def test_bom_reparent_moves_the_component_subtree_to_the_new_group(H):
    """Re-parenting X from A (G1) to B (G2, orders_count=N): Y's where-used
    group becomes G2 and its order must vanish from the incremental plan too."""
    store, base = _reparent_net(H)
    store.table("ProductGroup").set(group_idx(base, "G2"), "orders_count", "N")
    sc = base.branch("reparent")
    ip = IncrementalPlanner(sc, today=TODAY)
    ip.full()
    assert get_index(sc).group_of("Y@F1") == "G1"
    assert [p["qty"] for p in H.planned_of(ip.result(), "Y@F1")] == [100.0]
    info = ip.apply_change("BillOfMaterial", _row_idx(sc, "BillOfMaterial", "BAX"), "AssemblyName", "B")
    assert get_index(sc).group_of("Y@F1") == "G2"
    assert "Y@F1" in info["nodes"], "the component's subtree was seeded"
    assert H.planned_of(ip.result(), "Y@F1") == [] and "ORDY" not in refs(H, ip.result(), "Y@F1")
    _same_as_cold(H, ip, sc, "BOM re-parent A -> B")
    ip.apply_change("BillOfMaterial", _row_idx(sc, "BillOfMaterial", "BAX"), "AssemblyName", "A")
    assert [p["qty"] for p in H.planned_of(ip.result(), "Y@F1")] == [100.0]
    _same_as_cold(H, ip, sc, "BOM re-parent B -> A")
    # the swap of the component itself: X leaves A's subtree, B's subtree is unchanged
    ip.apply_change("BillOfMaterial", _row_idx(sc, "BillOfMaterial", "BAX"), "ComponentName", "B")
    assert get_index(sc).group_of("Y@F1") == "default"
    _same_as_cold(H, ip, sc, "BOM component X -> B")


def test_bom_insert_and_delete_regroup_the_subtree(H):
    store, base = _reparent_net(H)
    pg = store.table("ProductGroup")
    pg.set(group_idx(base, "G1"), "orders_count", "N")
    pg.set(group_idx(base, "G2"), "orders_count", "N")
    sc = base.branch("bom rows")
    ip = IncrementalPlanner(sc, today=TODAY)
    ip.full()
    assert get_index(sc).group_of("Y@F1") == "G1" and "ORDY" not in refs(H, ip.result(), "Y@F1")
    info = ip.apply_delete("BillOfMaterial", _row_idx(sc, "BillOfMaterial", "BAX"))
    assert info["recomputed"] >= 1 and "Y@F1" in info["nodes"]
    assert get_index(sc).group_of("Y@F1") == "default" and "ORDY" in refs(H, ip.result(), "Y@F1")
    _same_as_cold(H, ip, sc, "BOM delete A -> X")
    idx, info = ip.apply_insert("BillOfMaterial", _bom_row("BBX", "B", "X"))
    assert info["recomputed"] >= 1 and "Y@F1" in info["nodes"]
    assert get_index(sc).group_of("Y@F1") == "G2" and "ORDY" not in refs(H, ip.result(), "Y@F1")
    _same_as_cold(H, ip, sc, "BOM insert B -> X")
    ip.apply_delete("BillOfMaterial", idx)
    assert get_index(sc).group_of("Y@F1") == "default"
    _same_as_cold(H, ip, sc, "BOM delete B -> X")


def test_bom_edits_widen_to_the_subtree_only_once_a_group_exists(H):
    """Without a non-default ProductGroup row no node can change group, so a
    BOM edit seeds just the assembly and the component (the v12 dirty set)."""
    store, base = _reparent_net(H)
    sc = base.branch("plain")
    ip = IncrementalPlanner(sc, today=TODAY)
    ip.full()
    idx = _row_idx(sc, "BillOfMaterial", "BAX")
    assert ip._row_nodes("BillOfMaterial", idx) == {"A@F1", "X@F1", "Y@F1"}
    store.tables.pop("ProductGroup")
    sc2 = H.base_scenario(store).branch("no groups")
    ip2 = IncrementalPlanner(sc2, today=TODAY)
    ip2.full()
    assert ip2._row_nodes("BillOfMaterial", idx) == {"A@F1", "X@F1"}


def test_regroup_casdp_reaches_the_map_only_snp(H):
    """S9 hangs off C1 through the map alone (J9, no BOM edge). Regrouping C1
    to G2 (orders_count=N) must drop S9's order in the incremental plan too:
    the Part.ProductGroup1 edit seeds the JDPs / SNPs mapped to C1."""
    store, base = group_net(H)
    tp = store.table("Part")
    tp.append(_part("J9", "Config"))
    tp.append(_part("S9", "Make"))
    store.table("SNPtoJDPtoCASDP").append({"id": "M9", "TM6": "T1", "SNP": "S9", "JDP": "J9", "CASDP": "C1"})
    store.table("IndependentDemand").append(_order("ORD9", "S9"))
    store.table("ProductGroup").set(group_idx(base, "G2"), "orders_count", "N")
    sc = base.branch("regroup C1")
    ip = IncrementalPlanner(sc, today=TODAY)
    ip.full()
    assert get_index(sc).group_of("S9@F1") == "G1" and "ORD9" in refs(H, ip.result(), "S9@F1")
    info = ip.apply_change("Part", sc.idx_of("Part", "C1@F1"), "ProductGroup1", "G2")
    assert {"S9@F1", "J9@F1", "J1@F1", "ED2@F1"} <= set(info["nodes"])
    assert get_index(sc).group_of("S9@F1") == "G2" and "ORD9" not in refs(H, ip.result(), "S9@F1")
    _same_as_cold(H, ip, sc, "regroup C1")
    # a JDP regrouped on its own reaches its SNPs the same way
    ip.apply_change("Part", sc.idx_of("Part", "J9@F1"), "ProductGroup1", "G1")
    assert get_index(sc).group_of("S9@F1") == "G1" and "ORD9" in refs(H, ip.result(), "S9@F1")
    _same_as_cold(H, ip, sc, "regroup J9")


def test_balance_buckets_each_member_by_its_own_profile(H):
    """ED2 (an SNP of C1 / J1, which are G1) is itself in G2 with orders_count=N
    and planned_count=N, carrying an order of 100 and a JD_Current row of 100.
    The engine plans ED2 under G2: no order, planned 100. The CASDP row C1 must
    sum ED1 under G1 and ED2 under G2 -- never ED2 under C1's own profile."""
    store, base = group_net(H)
    tp = store.table("Part")
    tp.set(tp.idx_of("ED2@F1"), "ProductGroup1", "G2")
    pg = store.table("ProductGroup")
    pg.set(group_idx(base, "G2"), "orders_count", "N")
    pg.set(group_idx(base, "G2"), "planned_count", "N")
    store.table("IndependentDemand").append(_order("ORD2", "ED2"))
    store.table("ForecastDetail").append(_fd("FD3", "JD_Current", "ED2", 100.0, "2026-11-15"))
    rows_c, _, _, _ = _balance_rows(base, "CASDP")
    rows_j, _, _, _ = _balance_rows(base, "JDP")
    rows_s, _, _, _ = _balance_rows(base, "SNP")
    c, j = rows_c["C1@F1"], rows_j["J1@F1"]
    e1, e2 = rows_s["ED1@F1"]["cells"]["2026-11"], rows_s["ED2@F1"]["cells"]["2026-11"]
    assert c["group"] == j["group"] == "G1" and rows_s["ED2@F1"]["group"] == "G2"
    assert e2["orders"] == 0.0 and e2["planned"] == 100.0 and e2["supply"] == 0.0 and e2["demand"] == 100.0
    assert (e1["orders"], e1["planned"], e1["supply"], e1["demand"]) == (400.0, 1220.0, 1470.0, 1500.0)
    for agg in (c["cells"]["2026-11"], j["cells"]["2026-11"]):
        assert agg["orders"] == 400.0, "ED2's order is not an order under ED2's profile"
        assert agg["planned"] == 1320.0, "planned is still reported for both"
        assert agg["supply"] == 1470.0, "ED2's planned does not count (planned_count=N)"
        assert agg["demand"] == 1600.0
        for k in ("demand", "orders", "forecast", "sr", "fe_supply", "wip", "planned", "supply", "onhand"):
            assert agg[k] == pytest.approx(e1[k] + e2[k]), k
        assert agg["balance"] == pytest.approx(30 + 1470 - 1600) and agg["short"] is True


def test_blank_wip_types_buckets_nothing_as_wip(H):
    assert normalize_profile({})["wip_types"] == {"wip"}, "column absent -> WIP"
    assert normalize_profile({"wip_types": None})["wip_types"] == {"wip"}
    assert normalize_profile({"wip_types": ""})["wip_types"] == frozenset(), "blank -> nothing is wip"
    assert normalize_profile({"wip_types": "  "})["wip_types"] == frozenset()
    assert normalize_profile({"fe_types": ""})["fe_types"] == frozenset(), "blank == no filter elsewhere"
    store, base = group_net(H)
    store.table("ProductGroup").set(group_idx(base, "G1"), "wip_types", "")
    rows, _, _, _ = _balance_rows(base)
    c = rows["ED1@F1"]["cells"]["2026-11"]
    assert c["wip"] == 0.0 and c["sr"] == 100.0, "WIP 70 joins PO 30 as a plain receipt"
    assert c["fe_supply"] == 150.0 and c["supply"] == pytest.approx(100 + 150 + 1220)


# ================================================================ §60.5 API

@pytest.fixture(scope="module")
def groups0(loaded, admin):
    """The seeded rows of the small preset, before any test writes."""
    return admin.get(GP).json()


def test_group_endpoints_are_admin_only(loaded, planner, anon):
    for method, path, body in (("get", GP, None), ("post", GP, {"id": "x"}),
                               ("post", GP + "/example", {}), ("delete", GP + "/x", None),
                               ("patch", GP + "/default", {"orders_count": "N"})):
        r = getattr(planner, method)(path, json=body) if body is not None else getattr(planner, method)(path)
        assert r.status_code == 403 and r.json() == {"detail": ADMIN_MSG}, (method, path, r.text)
    assert anon.get(GP).status_code == 401


def test_get_rows_choices_counts_and_example(loaded, admin, groups0):
    out = groups0
    assert set(out) == {"rows", "columns", "enums", "choices", "node_counts", "example"}
    assert out["columns"] == registry.CONTROL_SCHEMA["ProductGroup"]
    assert out["enums"] == {"orders_count": ["Y", "N"], "orders_consume": ["Y", "N"],
                            "planned_count": ["Y", "N"]}
    ids = [r["id"] for r in out["rows"]]
    assert ids[0] == "default" and len(ids) == len(set(ids)) and len(ids) >= 2
    for r in out["rows"]:
        assert set(r) == set(out["columns"]) and r["value"] == r["id"]
        assert {r[c] for c in ("orders_count", "orders_consume", "planned_count")} == {"Y"}
        assert r["wip_types"] == "WIP" and r["horizon_months"] == 12
    parts, n_parts = table(admin, "Part")
    used = {p["ProductGroup1"] for p in parts if p["ProductGroup1"]}
    assert set(ids) == used | {"default"}
    ch = out["choices"]
    assert set(ch) == {"forecast_categories", "ceiling_categories", "onhand_types", "sr_types"}
    assert {"JD_Current", "RHJD_Current", "CD_Current"} <= set(ch["forecast_categories"])
    assert {"BASECASD_Current", "CASD"} <= set(ch["ceiling_categories"])
    assert "JD_Original" not in ch["forecast_categories"] + ch["ceiling_categories"]
    assert set(ch["onhand_types"]) == {"Available", "Nettable"}
    assert {"FECASD", "WIP", "PO", "WO"} <= set(ch["sr_types"])
    assert sum(out["node_counts"].values()) == n_parts == loaded["nodes"]
    assert set(out["node_counts"]) <= set(ids) and out["node_counts"].get("default", 0) > 0
    ex = out["example"]
    assert set(ex) == set(PRODUCT_GROUPS)
    assert ex["CoWoS-S"] == {**ex["CoWoS-S"], "orders_count": "Y", "orders_consume": "Y",
                             "forecast_categories": "JD_Current", "fe_types": "FENonBookedCASD",
                             "planned_count": "N", "sr_ignore_types": "", "wip_types": "WIP"}
    assert ex["CoWoS-L"]["forecast_categories"] == "JD_Current,RHJD_Current" and ex["CoWoS-L"]["fe_types"] == "FECASD"
    assert ex["SoIC"]["sr_ignore_types"] == "FECASD,FEJD,FERHJD,FENonBookedCASD" and ex["SoIC"]["fe_types"] == ""
    assert ex["MI450"] == {**ex["CoWoS-S"], "id": "MI450", "value": "MI450"}
    assert ex["SAGGITA"]["orders_count"] == "N" and ex["SAGGITA"]["fe_types"] == "FECASD" \
        and ex["SAGGITA"]["planned_count"] == "N"
    assert ex["SOTRA"]["orders_count"] == "N" and ex["SOTRA"]["sr_ignore_types"] == ex["SoIC"]["sr_ignore_types"] \
        and ex["SOTRA"]["planned_count"] == "Y"
    t = admin.get("/api/tables").json()
    by = {x["name"]: x for x in t["tables"]}
    assert by["ProductGroup"]["layer"] == "control" and by["ProductGroup"]["editable"] is True
    assert by["ProductGroup"]["rows"] == len(ids)
    rows, _ = table(admin, "ProductGroup")
    assert sorted(r["id"] for r in rows) == sorted(ids)


def test_add_copy_and_delete_groups(loaded, admin, groups0):
    src = next(r for r in groups0["rows"] if r["id"] != "default")["id"]
    n0 = len(groups0["rows"])
    r = admin.post(GP, json={"id": " SoIC-X ", "copy_from": src})
    assert r.status_code == 200, r.text
    row = r.json()
    assert row["id"] == row["value"] == "SoIC-X" and {"recomputed", "propagated", "ms"} <= set(row)
    assert row["description"] == "Example group; decide per group"
    assert admin.post(GP, json={"id": "SoIC-X"}).status_code == 400
    assert admin.post(GP, json={"id": "SoIC-X"}).json()["detail"] == "Product group SoIC-X already exists"
    assert admin.post(GP, json={"id": "   "}).status_code == 400
    assert admin.post(GP, json={"id": "Y", "copy_from": "nope"}).status_code == 404
    assert admin.delete(GP + "/default").status_code == 400
    assert admin.delete(GP + "/default").json()["detail"].startswith("The default group cannot be deleted")
    assert admin.delete(GP + "/nope").status_code == 404
    rows = admin.get(GP).json()["rows"]
    assert len(rows) == n0 + 1 and "SoIC-X" in {x["id"] for x in rows}
    # the copy carries the source's switches: patch the source, copy again, compare
    r = admin.patch(GP + f"/{src}", json={"fe_types": "FECASD", "planned_count": "N"})
    assert r.status_code == 200, r.text
    copy2 = admin.post(GP, json={"id": "Copy2", "copy_from": src}).json()
    assert copy2["fe_types"] == "FECASD" and copy2["planned_count"] == "N"
    for gid in ("SoIC-X", "Copy2"):
        r = admin.delete(GP + f"/{gid}")
        assert r.status_code == 200 and r.json()["deleted"] == gid
    admin.patch(GP + f"/{src}", json={"fe_types": "", "planned_count": "Y"})
    assert {x["id"] for x in admin.get(GP).json()["rows"]} == {x["id"] for x in groups0["rows"]}
    assert admin.get(GP).json()["rows"] == groups0["rows"], "back to the seeded state"
    kinds = [e["kind"] for e in admin.get("/api/admin/audit").json()["events"]]
    assert kinds.count("control") >= 5
    log = admin.get("/api/scenario/s0/changes").json()["changes"]
    assert {c["table"] for c in log[:6]} == {"ProductGroup"}


def _group_rows_of(client, sid, level="CASDP", months=12):
    out = client.get(f"/api/scenario/{sid}/balance", params={"level": level, "months": months}).json()
    return out


def _all_rows(client, name, sid="s0"):
    out, offset = [], 0
    while True:
        rows, total = table(client, name, sid=sid, offset=offset)
        out.extend(rows)
        offset += len(rows)
        if not rows or offset >= total:
            return out


def _casdp_members(client):
    """CASDP node -> its distinct member SNP nodes, resolved through the map the
    way _balance does it (a part name maps to its plant row, Transfer rows last)."""
    by_name = {}
    for p in _all_rows(client, "Part"):
        cur = by_name.get(p["Name"])
        if cur is None or (p["Type"] != "Transfer" and cur["Type"] == "Transfer"):
            by_name[p["Name"]] = p
    snps_of_jdp, jdps_of_casdp = {}, {}
    for m in _all_rows(client, "SNPtoJDPtoCASDP"):
        if m["SNP"] and m["JDP"]:
            snps_of_jdp.setdefault(m["JDP"], set()).add(m["SNP"])
        if m["JDP"] and m["CASDP"]:
            jdps_of_casdp.setdefault(m["CASDP"], set()).add(m["JDP"])
    out = {}
    for c, jdps in jdps_of_casdp.items():
        if c in by_name:
            mem = [by_name[s]["id"] for j in sorted(jdps) for s in sorted(snps_of_jdp.get(j, ()))
                   if s in by_name]
            out[by_name[c]["id"]] = list(dict.fromkeys(mem))
    return out


def test_patch_validation_and_effect_on_balance(loaded, admin, groups0):
    gid = next(r["id"] for r in groups0["rows"] if r["id"] != "default")
    assert admin.patch(GP + "/nope", json={"orders_count": "N"}).status_code == 404
    for body, text in (({"nope": 1}, "no column"), ({"id": "x"}, "cannot be changed"),
                       ({"orders_count": "maybe"}, "must be one of"),
                       ({"fe_types": {"a": 1}}, "comma-separated"),
                       ({"horizon_months": "abc"}, "must be a number")):
        r = admin.patch(GP + f"/{gid}", json=body)
        assert r.status_code == 400 and text in r.json()["detail"], (body, r.text)
    row0 = next(r for r in groups0["rows"] if r["id"] == gid)
    assert admin.get(GP).json()["rows"] == groups0["rows"], "a rejected PATCH writes nothing"

    before = _group_rows_of(admin, "s0")
    before_by_node = {r["node"]: r for r in before["rows"]}
    mine = [r for r in before["rows"] if r["group"] == gid]
    others = [r for r in before["rows"] if r["group"] != gid]
    assert mine and any(c["planned"] > 0 for r in mine for c in r["cells"].values())
    r = admin.patch(GP + f"/{gid}", json={"planned_count": "n", "fe_types": ["FECASD", " fecasd ", "FEJD"],
                                          "horizon_months": "6", "description": "six months"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert {a["col"] for a in out["applied"]} == {"planned_count", "fe_types", "horizon_months", "description"}
    assert out["row"]["planned_count"] == "N" and out["row"]["fe_types"] == "FECASD,FEJD"
    assert out["row"]["horizon_months"] == 6 and out["row"]["description"] == "six months"
    assert out["recomputed"] >= 1 and isinstance(out["propagated"], list)
    after = _group_rows_of(admin, "s0")
    assert after["profiles"][gid]["planned_count"] == "N"
    # §60.3 / §60.4: an aggregated CASDP row is the sum of its member SNPs, each
    # bucketed by its OWN profile (what the engine planned it with). Members in
    # another group keep counting their planned receipts, so only rows without
    # a member of the patched group are untouched, and a row's supply leaves out
    # exactly the planned of its members in planned_count=N groups.
    snp_after = _group_rows_of(admin, "s0", "SNP")
    snp = {r["node"]: r for r in snp_after["rows"]}
    members = _casdp_members(admin)
    keys = ("demand", "orders", "forecast", "sr", "fe_supply", "wip", "planned", "supply", "onhand")
    rows_with_member, dropped = 0, 0
    for r in after["rows"]:
        mem = [snp[n] for n in members[r["node"]] if n in snp]
        assert mem, r["node"]
        if all(x["group"] != gid for x in mem):
            assert r["group"] != gid and r in others, "rows with no member in the group are untouched"
            continue
        rows_with_member += 1
        b = before_by_node[r["node"]]
        for m, c in r["cells"].items():
            cells = [x["cells"][m] for x in mem]
            for k in keys:
                assert c[k] == pytest.approx(sum(x[k] for x in cells)), (r["node"], m, k)
            counted = sum(x["cells"][m]["planned"] for x in mem
                          if snp_after["profiles"][x["group"]]["planned_count"] == "Y")
            assert c["supply"] == pytest.approx(c["sr"] + c["fe_supply"] + c["wip"] + counted), "planned left out"
            assert c["short"] == (c["balance"] < 0)
            assert c["planned"] == b["cells"][m]["planned"], "still reported"
            assert c["balance"] <= b["cells"][m]["balance"] + 1e-6
            dropped += c["balance"] < b["cells"][m]["balance"] - 1e-6
    assert rows_with_member >= len(mine) and dropped >= 1
    for r in snp_after["rows"]:
        if r["group"] == gid:
            for c in r["cells"].values():
                assert c["supply"] == pytest.approx(c["sr"] + c["fe_supply"] + c["wip"])
    r = admin.patch(GP + f"/{gid}", json={k: row0[k] for k in ("planned_count", "fe_types",
                                                              "horizon_months", "description")})
    assert r.status_code == 200 and admin.get(GP).json()["rows"] == groups0["rows"]
    assert _group_rows_of(admin, "s0")["rows"] == before["rows"], "and the balance is back"


def test_balance_group_column_filter_and_summary(loaded, admin, planner):
    out = planner.get("/api/scenario/s0/balance").json()
    assert set(out) == {"level", "months", "from", "rows", "totals", "groups", "profiles", "ms"}
    assert all("group" in r for r in out["rows"])
    gids = {r["group"] for r in out["rows"]}
    assert len(gids) >= 2
    assert [g["id"] for g in out["groups"]][0] == "default" if "default" in gids else True
    assert sum(g["nodes"] for g in out["groups"]) == len(out["rows"])
    for g in out["groups"]:
        rows = [r for r in out["rows"] if r["group"] == g["id"]]
        assert g["nodes"] == len(rows)
        assert g["short_nodes"] == sum(1 for r in rows if any(c["short"] for c in r["cells"].values()))
    assert set(out["profiles"]) == set(gids) | {"default"}
    assert all(set(p) == set(registry.CONTROL_SCHEMA["ProductGroup"]) for p in out["profiles"].values())
    one = sorted(gids - {"default"})[0]
    filt = planner.get("/api/scenario/s0/balance", params={"group": one}).json()
    assert filt["rows"] and all(r["group"] == one for r in filt["rows"])
    assert [r["node"] for r in filt["rows"]] == [r["node"] for r in out["rows"] if r["group"] == one]
    assert filt["groups"] == out["groups"], "the summary covers the query scope, not the filter"
    for m in filt["months"]:
        assert filt["totals"][m]["demand"] == pytest.approx(sum(r["cells"][m]["demand"] for r in filt["rows"]))
    assert planner.get("/api/scenario/s0/balance", params={"group": "nope"}).json()["rows"] == []
    for level in ("JDP", "SNP"):
        lv = planner.get("/api/scenario/s0/balance", params={"level": level, "months": 2}).json()
        assert lv["rows"] and all(r["group"] in lv["profiles"] for r in lv["rows"])
    # the balance worksheet config may carry the group
    ws = planner.post("/api/worksheets", json={"kind": "balance", "name": "g",
                                               "balance": {"level": "SNP", "group": one}}).json()
    assert ws["balance"]["group"] == one
    plain = planner.post("/api/worksheets", json={"kind": "balance", "name": "p", "balance": {}}).json()
    assert "group" not in plain["balance"]
    for w in (ws, plain):
        planner.delete(f"/api/worksheets/{w['id']}")


def test_patch_propagates_to_child_scenarios(loaded, admin, planner, groups0):
    gid = next(r["id"] for r in groups0["rows"] if r["id"] != "default")
    sid = planner.post("/api/scenario", json={"name": "child"}).json()["sid"]
    base_before = _group_rows_of(admin, "s0", "SNP")
    child_before = _group_rows_of(planner, sid, "SNP")
    assert child_before["rows"] == base_before["rows"]
    mine = [r for r in base_before["rows"] if r["group"] == gid]
    assert any(c["orders"] > 0 for r in mine for c in r["cells"].values())
    r = admin.patch(GP + f"/{gid}", json={"orders_count": "N"})
    assert r.status_code == 200 and [p["sid"] for p in r.json()["propagated"]] == [sid]
    base_after = _group_rows_of(admin, "s0", "SNP")
    child_after = _group_rows_of(planner, sid, "SNP")
    assert child_after["rows"] == base_after["rows"] != base_before["rows"]
    for row in base_after["rows"]:
        if row["group"] == gid:
            assert all(c["orders"] == 0.0 for c in row["cells"].values())
    k0 = admin.get("/api/scenario/s0/kpis").json()
    assert planner.get(f"/api/scenario/{sid}/kpis").json() == k0
    admin.patch(GP + f"/{gid}", json={"orders_count": "Y"})
    assert _group_rows_of(planner, sid, "SNP")["rows"] == base_before["rows"]
    planner.delete(f"/api/scenario/{sid}")


def test_example_load_writes_the_six_groups(loaded, admin, groups0):
    seeded = {r["id"] for r in groups0["rows"]}
    r = admin.post(GP + "/example")
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["written"] == 6 and set(out["inserted"]) == set(PRODUCT_GROUPS) - seeded
    assert out["cells"] > 0 and out["recomputed"] >= 1
    rows = {x["id"]: x for x in admin.get(GP).json()["rows"]}
    assert set(rows) == seeded | set(PRODUCT_GROUPS)
    ex = groups0["example"]
    for gid in PRODUCT_GROUPS:
        for col in registry.PRODUCT_GROUP_DEFAULTS:
            assert rows[gid][col] == ex[gid][col], (gid, col)
    assert rows["default"] == next(x for x in groups0["rows"] if x["id"] == "default")
    # SAGGITA / SOTRA count no orders; CoWoS-S / MI450 / SAGGITA show planned but do not count it
    bal = _group_rows_of(admin, "s0", "SNP")
    for row in bal["rows"]:
        prof = ex.get(row["group"])
        if prof is None:
            continue
        for c in row["cells"].values():
            if prof["orders_count"] == "N":
                assert c["orders"] == 0.0
            parts = c["sr"] + c["fe_supply"] + c["wip"] + (c["planned"] if prof["planned_count"] == "Y" else 0.0)
            assert c["supply"] == pytest.approx(parts)
    assert admin.post(GP + "/example").json()["cells"] == 0, "idempotent"


def test_control_json_round_trip(loaded, admin, env):
    r = admin.post("/api/control/save")
    assert r.status_code == 200 and r.json()["saved"] > 0
    blob = json.loads((env / "control.json").read_text(encoding="utf-8"))
    saved = {x["id"]: x for x in blob["tables"]["ProductGroup"]}
    live = {x["id"]: x for x in admin.get(GP).json()["rows"]}
    assert saved == live and set(saved) >= set(PRODUCT_GROUPS) | {"default"}
    assert "ProductGroup" in admin.get("/api/control/status").json()["tables"]
    store = Store()
    create_tables(store)
    generate(store, "small")
    registry.seed_control(store)
    pg = store.table("ProductGroup")
    assert pg.n < len(saved)
    n = appmod.apply_saved_control(store)
    assert n >= len(saved)
    restored = {pg.get(i, "id"): {c: pg.get(i, c) for c in pg.colnames} for i in range(pg.n)}
    assert restored == saved


def test_restore_replays_group_edits(loaded, admin):
    """§46: add / patch / example / delete are replayed into a reloaded engine."""
    admin.post(GP, json={"id": "Replayed", "copy_from": "SoIC"})
    admin.patch(GP + "/Replayed", json={"orders_count": "N", "horizon_months": 3})
    admin.delete(GP + "/SOTRA")
    want = admin.get(GP).json()["rows"]
    bal = _group_rows_of(admin, "s0")
    lid = appmod.ST.load_id
    import persist
    ops = {(e["payload"] or {}).get("col") for e in persist.events_for_load(lid)
           if e["sid"] == "s0" and e["kind"] == "change"
           and (e["payload"] or {}).get("table") == "ProductGroup"}
    assert {"insert", "delete", "example", "orders_count", "horizon_months"} <= ops
    appmod.ST = appmod.State()
    scenario_mod._sid_seq = count(1)
    r = admin.post("/api/load", json={"preset": "small"})
    assert r.status_code == 200 and r.json()["restored"]["failed"] == 0
    assert admin.get(GP).json()["rows"] == want
    assert _group_rows_of(admin, "s0")["rows"] == bal["rows"]


# ============================================ §60.5 hardening (reviewer probes)

def _rows_by_id(client):
    return {r["id"]: r for r in client.get(GP).json()["rows"]}


def _some_group(client):
    return next(g for g in _rows_by_id(client) if g != "default")


def _cell(client, key, col, value, sid="s0"):
    return client.post("/api/table/ProductGroup/cell",
                       json={"sid": sid, "key": key, "col": col, "value": value})


def test_create_rejects_bad_ids(loaded, admin):
    """A group id becomes a URL path segment of DELETE / PATCH, so the §60.5
    rule applies: ^[A-Za-z0-9][A-Za-z0-9 _.\\-]{0,63}$ and never a route word."""
    before = set(_rows_by_id(admin))
    for bad in ("a/b", "G" * 2048, "G" * 65, "example", "Example", "EXAMPLE", "-lead", " .x",
                "a\tb", "a\nb", "x?y", "x#y", "x%2Fy", "café"):
        r = admin.post(GP, json={"id": bad})
        assert r.status_code == 400, (bad, r.text)
        assert "not valid" in r.json()["detail"], (bad, r.text)
        assert len(r.json()["detail"]) < 300, "a long id is cut in the message"
    assert admin.post(GP, json={"id": "default"}).status_code == 400, "exists"
    assert "already exists" in admin.post(GP, json={"id": "default"}).json()["detail"]
    assert set(_rows_by_id(admin)) == before, "rejected creates write nothing"
    r = admin.post(GP, json={"id": " Ok Group_1.v2-x "})
    assert r.status_code == 200 and r.json()["id"] == "Ok Group_1.v2-x"
    assert admin.post(GP, json={"id": "Ok Group_1.v2-x"}).status_code == 400
    r = admin.patch(GP + "/Ok%20Group_1.v2-x", json={"orders_count": "N"})
    assert r.status_code == 200 and r.json()["row"]["orders_count"] == "N"
    assert admin.delete(GP + "/Ok%20Group_1.v2-x").status_code == 200
    assert set(_rows_by_id(admin)) == before


def test_patch_horizon_rejects_non_finite_numbers(loaded, admin):
    gid = _some_group(admin)
    row0 = _rows_by_id(admin)[gid]
    # JSON 1e999 parses to inf; int(inf) used to escape as an OverflowError (500)
    r = admin.patch(GP + f"/{gid}", content=b'{"horizon_months": 1e999}',
                    headers={"content-type": "application/json"})
    assert r.status_code == 400 and "must be a number" in r.json()["detail"], r.text
    for v in ("Infinity", "-inf", "nan", "NaN", "abc", True, False, None, [1], {"a": 1}):
        r = admin.patch(GP + f"/{gid}", json={"horizon_months": v})
        assert r.status_code == 400 and "must be a number" in r.json()["detail"], (v, r.text)
    r = _cell(admin, gid, "horizon_months", "Infinity")
    assert r.status_code == 400 and "must be a number" in r.json()["detail"]
    assert _rows_by_id(admin)[gid] == row0
    r = admin.patch(GP + f"/{gid}", json={"horizon_months": "6.9"})
    assert r.status_code == 200 and r.json()["row"]["horizon_months"] == 6
    r = admin.patch(GP + f"/{gid}", json={"horizon_months": 99})
    assert r.status_code == 200 and r.json()["row"]["horizon_months"] == 36, "clamped like the UI"
    admin.patch(GP + f"/{gid}", json={"horizon_months": row0["horizon_months"]})
    assert _rows_by_id(admin)[gid] == row0


def test_generic_cell_route_locks_keys_and_validates(loaded, admin, planner):
    """POST /api/table/ProductGroup/cell is the same table through the generic
    control-cell route: id / value stay locked (the engine keys profiles by
    value, the API by id) and every other cell passes _group_value."""
    bal0 = planner.get("/api/scenario/s0/balance", params={"level": "SNP", "months": 3}).json()
    gid = next(g["id"] for g in bal0["groups"] if g["id"] != "default" and g["nodes"] > 0)
    row0 = _rows_by_id(admin)[gid]
    assert _cell(planner, "default", "orders_count", "N").status_code == 403
    for col, value, text in (("id", "x", "cannot be changed"), ("value", "zzz", "cannot be changed"),
                             ("horizon_months", "abc", "must be a number"),
                             ("orders_count", "maybe", "must be one of"),
                             ("fe_types", 5, "comma-separated"),
                             ("sr_ignore_types", ["ok", "a\nb"], "comma-separated")):
        r = _cell(admin, gid, col, value)
        assert r.status_code == 400 and text in r.json()["detail"], (col, value, r.text)
    assert _cell(admin, "default", "id", "was_default").status_code == 400
    assert _cell(admin, "default", "value", "x").status_code == 400
    rows = _rows_by_id(admin)
    assert rows[gid] == row0 and "default" in rows and rows["default"]["value"] == "default"
    # accepted values are canonicalised exactly like PATCH
    r = _cell(admin, gid, "horizon_months", "6")
    assert r.status_code == 200 and r.json()["after"] == 6 and r.json()["recomputed"] >= 0
    r = _cell(admin, gid, "orders_count", "n")
    assert r.status_code == 200 and r.json()["after"] == "N"
    r = _cell(admin, gid, "fe_types", ["FECASD", " fecasd ", "FEJD"])
    assert r.status_code == 200 and r.json()["after"] == "FECASD,FEJD"
    rows = _rows_by_id(admin)[gid]
    assert (rows["horizon_months"], rows["orders_count"], rows["fe_types"]) == (6, "N", "FECASD,FEJD")
    bal = planner.get("/api/scenario/s0/balance", params={"level": "SNP", "months": 3}).json()
    assert bal["profiles"][gid]["orders_count"] == "N"
    assert all(c["orders"] == 0.0 for r in bal["rows"] if r["group"] == gid for c in r["cells"].values())
    for col in ("horizon_months", "orders_count", "fe_types"):
        assert _cell(admin, gid, col, row0[col]).status_code == 200
    assert _rows_by_id(admin)[gid] == row0
    log = admin.get("/api/scenario/s0/changes").json()["changes"]
    assert [c["col"] for c in log[:3]] == ["fe_types", "orders_count", "horizon_months"]


def test_control_json_is_authoritative_for_deleted_groups(loaded, admin, planner, env):
    """Delete a seeded group (one that seed_control re-creates from
    Part.ProductGroup1), save, reload the preset without replay: the group
    stays gone and the edited default row survives. Reloads the engine, so it
    runs last."""
    bal = planner.get("/api/scenario/s0/balance", params={"level": "SNP", "months": 6}).json()
    gid = next(g["id"] for g in bal["groups"] if g["id"] != "default" and g["nodes"] > 0)
    parts, _ = table(admin, "Part")
    assert gid in {p["ProductGroup1"] for p in parts}, "a seeded group"
    assert admin.patch(GP + "/default", json={"orders_count": "N", "horizon_months": 9}).status_code == 200
    nodes = {r["node"] for r in bal["rows"] if r["group"] == gid}
    assert nodes and any(c["orders"] > 0 for r in bal["rows"] if r["group"] == gid for c in r["cells"].values())
    assert admin.delete(GP + f"/{gid}").status_code == 200
    assert admin.post("/api/control/save").status_code == 200
    blob = json.loads((env / "control.json").read_text(encoding="utf-8"))
    saved = {r["id"]: r for r in blob["tables"]["ProductGroup"]}
    assert gid not in saved and saved["default"]["orders_count"] == "N"
    r = admin.post("/api/load", json={"preset": "small", "restore": False})
    assert r.status_code == 200 and r.json()["restored"] is None, r.text
    rows = _rows_by_id(admin)
    assert gid not in rows, "the deleted group must not come back from seed_control"
    assert set(rows) == set(saved), "control.json is the whole ProductGroup table"
    assert rows["default"]["orders_count"] == "N" and rows["default"]["horizon_months"] == 9
    assert rows == saved
    after = {r["node"]: r for r in planner.get("/api/scenario/s0/balance",
                                               params={"level": "SNP", "months": 6}).json()["rows"]
             if r["node"] in nodes}
    assert after and gid not in {r["group"] for r in after.values()}
    fell_back = {n for n, r in after.items() if r["group"] == "default"}
    assert fell_back, "its nodes fall back to default"
    assert all(c["orders"] == 0.0 for n in fell_back for c in after[n]["cells"].values()), \
        "and read the saved default row (orders_count=N)"
    assert admin.get(GP).json()["node_counts"].get(gid) is None
    # the drop happened on the bare store, before the base scenario existed
    store = Store()
    create_tables(store)
    generate(store, "small")
    registry.seed_control(store)
    pg = store.table("ProductGroup")
    assert pg.idx_of(gid) is not None
    appmod.apply_saved_control(store)
    assert pg.idx_of(gid) is None and pg.idx_of("default") is not None
    assert {pg.get(i, "id") for i in range(pg.n)} == set(saved)
    assert all(pg.idx_of(pg.get(i, "id")) == i for i in range(pg.n)), "the id index was rebuilt"


# ------------------------------------------- §60.3 map edits that regroup sibling SNPs

def _map_sibling_net(H):
    """C1 (Config, G1) and A0 (Config, G2; sorts before C1); J1 (Config, no
    group); S2 / S3 are map-only SNPs of J1 (no BOM edge at all), each with an
    order. Rows M2: S2->J1->C1, M3: S3->J1->C1. G2.orders_count = N."""
    due = "2026-11-10"
    store, base = H.build_scn(
        parts=[H.mk_part("C1", "F1", type="Config"), H.mk_part("A0", "F1", type="Config"),
               H.mk_part("J1", "F1", type="Config"),
               H.mk_part("S2", "F1", type="Make", lead_time=0),
               H.mk_part("S3", "F1", type="Make", lead_time=0),
               H.mk_part("S9", "F1", type="Make", lead_time=0)],
        demands=[H.mk_demand("ORD2", "S2", 100.0, due, demand_type="Order"),
                 H.mk_demand("ORD3", "S3", 100.0, due, demand_type="Order"),
                 H.mk_demand("ORD9", "S9", 100.0, due, demand_type="Order")],
    )
    tm = store.table("SNPtoJDPtoCASDP")
    tm.append({"id": "M2", "TM6": "T1", "SNP": "S2", "JDP": "J1", "CASDP": "C1"})
    tm.append({"id": "M3", "TM6": "T1", "SNP": "S3", "JDP": "J1", "CASDP": "C1"})
    tp = store.table("Part")
    tp.set(tp.idx_of("C1@F1"), "ProductGroup1", "G1")
    tp.set(tp.idx_of("A0@F1"), "ProductGroup1", "G2")
    registry.seed_control(store)
    store.table("ProductGroup").set(group_idx(base, "G2"), "orders_count", "N")
    return store, base


def _row_of(sc, table, rid):
    for i in sc.rows(table):
        if sc.get(table, i, "id") == rid:
            return i
    raise AssertionError(rid)


def test_map_casdp_edit_regroups_the_jdps_other_snps(H):
    """Editing M2.CASDP C1 -> A0 makes J1 resolve to A0 (G2); S3, which reaches
    J1 only through the untouched row M3, must be replanned too."""
    store, base = _map_sibling_net(H)
    sc = base.branch("edit M2")
    ip = IncrementalPlanner(sc, today=TODAY)
    ip.full()
    assert get_index(sc).group_of("S3@F1") == "G1" and "ORD3" in refs(H, ip.result(), "S3@F1")
    info = ip.apply_change("SNPtoJDPtoCASDP", _row_of(sc, "SNPtoJDPtoCASDP", "M2"), "CASDP", "A0")
    assert "S3@F1" in info.get("nodes", [])
    assert get_index(sc).group_of("J1@F1") == "G2" and get_index(sc).group_of("S3@F1") == "G2"
    H.assert_plans_equal(ip.result(), plan(sc, today=TODAY), label="map CASDP edit", names=("incremental", "full"))


def test_map_insert_and_delete_regroup_the_jdps_other_snps(H):
    """Inserting M9: S9 -> J1 -> A0 regroups S2 / S3 (not on the row); deleting
    it again moves them back. Both must equal a cold plan."""
    store, base = _map_sibling_net(H)
    sc = base.branch("insert M9")
    ip = IncrementalPlanner(sc, today=TODAY)
    ip.full()
    assert "ORD3" in refs(H, ip.result(), "S3@F1")
    idx, info = ip.apply_insert("SNPtoJDPtoCASDP",
                                {"id": "M9", "TM6": "T1", "SNP": "S9", "JDP": "J1", "CASDP": "A0"})
    assert get_index(sc).group_of("S3@F1") == "G2"
    H.assert_plans_equal(ip.result(), plan(sc, today=TODAY), label="map insert", names=("incremental", "full"))
    ip.apply_delete("SNPtoJDPtoCASDP", idx)
    assert get_index(sc).group_of("S3@F1") == "G1"
    H.assert_plans_equal(ip.result(), plan(sc, today=TODAY), label="map delete", names=("incremental", "full"))
