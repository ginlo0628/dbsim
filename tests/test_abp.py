# -*- coding: utf-8 -*-
"""Section 74 acceptance: attribute-based planning (ABP).

Hand-computed networks. Z is a component made at three foundries (one
PartSource per Fab, Attribute1 = the Fab); customers BPM, CPT and DMO only
accept certain Fabs (AttributeMap rules on IndependentDemand.Customer), AMC
accepts anything. TODAY is 2026-10-08.
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ["DELTASIM_AUTOLOAD"] = "0"

from data import knobs, registry  # noqa: E402
from engine.calc_tables import materialize  # noqa: E402
from engine.incremental import IncrementalPlanner  # noqa: E402
from engine.mrp import TODAY, plan  # noqa: E402
from engine.passes.attributes import Rule, make_sig, parse_sig  # noqa: E402

F1 = "F1"


def build(H, parts):
    store, base = H.build_scn(parts=parts)
    t = store.table("Part")
    for i in range(t.n):
        t.set(i, "SafetyStockPolicy", "Default")
        t.set(i, "MultiLevelSearchRule", "Default")
    registry.seed_control(store)
    return store, base


def one(H, name, typ="Buy", lead=0, **kw):
    return H.mk_part(name, F1, type=typ, lead_time=lead, **kw)


def order(store, did, part, qty, due, cust, prio=1):
    store.table("IndependentDemand").append({"id": did, "Id": did, "Line": "1", "Site": F1, "PartName": part,
                                             "Customer": cust, "OrderType": "Order", "OrderPriority": prio,
                                             "DueDate": due, "RequestDate": due, "Quantity": float(qty),
                                             "Status": "Open", "Pool": None})


def source(store, sid, part, prio, lead, fab, minq=0.0, typ="Buy"):
    store.table("PartSource").append({"id": sid, "PartName": part, "Site": F1, "SupplierId": fab,
                                      "SourceId": sid, "Type": typ, "Priority": prio, "FixedLeadTime": lead,
                                      "DockToStockLeadTime": 0, "MinimumQty": float(minq), "MultipleQty": 0.0,
                                      "Yield": 1.0, "OrderPolicy": "LotForLot", "MaximumQty": 0,
                                      "PlanningTimeFence": 0, "Attribute1": fab})


def rule(sc, rid, cust, to_value, typ="SpSlct", weight=None, from_name="Customer", to_name="Attribute1"):
    sc.insert("AttributeMap", {"id": rid, "Type": typ, "FromAttributeName": from_name,
                               "FromAttributeValue": cust, "ToAttributeName": to_name,
                               "ToAttributeValue": to_value, "Enabled": "Y", "Weight": weight})


def part_type(store, name, typ, **cols):
    t = store.table("Part")
    t.set(t.idx_of(f"{name}@{F1}"), "Type", typ)
    pt = store.table("PartType")
    if pt.idx_of(typ) is None:
        pt.append({"id": typ, "value": typ, **knobs.seed_defaults("PartType"),
                   "processing_rule": "MRP", "explode_rule": "Always", "safety_stock_rule": "Always",
                   "description": typ, **cols})


def ctl(sc, table, value, col, v):
    idx = sc.idx_of(table, str(value))
    if idx is None:
        idx = sc.insert(table, registry.policy_row(table, value))
    sc.set(table, idx, col, v)


def planned(res, node):
    """[(receipt, qty, release, late, peg, exception, source)] sorted."""
    return sorted((p["receipt_date"], round(p["qty"], 6), p["release_date"], p["late_days"],
                   p.get("peg"), p.get("exception") or "", p.get("source") or "")
                  for p in res.nodes[node].planned)


def fab_net(H, sr_due="2026-11-05", z_type="ABP"):
    """Z: AUTO source = Fab1 (prio 1, lead 10), PS-Z2 = Fab2 (prio 2, lead 10),
    PS-Z3 = Fab3 (prio 3, lead 20); on hand 100 made at Fab2; a receipt of 100
    from Fab1. Orders: AMC 100 and BPM 100 on 11-01, CPT 100 and DMO 100 on 11-02."""
    store, base = build(H, [one(H, "Z", lead=10, onhand=0.0)])
    src = store.table("PartSource")
    src.set(src.idx_of("AUTO-Z@F1"), "Attribute1", "Fab1")
    source(store, "PS-Z2", "Z", 2, 10, "Fab2")
    source(store, "PS-Z3", "Z", 3, 20, "Fab3")
    store.table("OnHand").append({"id": "OH-Z2", "PartName": "Z", "Site": F1, "Type": "Available",
                                  "Location": "MAIN", "Quantity": 100.0, "ExpiryDate": None, "Pool": None,
                                  "Attribute1": "Fab2"})
    store.table("ScheduledReceipt").append({"id": "SR-Z1", "Id": "SR-Z1", "Line": "1", "Site": F1, "Type": "PO",
                                            "PartName": "Z", "Status": "Open", "Supplier": "Fab1",
                                            "StartDate": "2026-10-10", "DueDate": sr_due, "Quantity": 100.0,
                                            "ExpiryDate": None, "Attribute1": "Fab1", "Pool": None})
    order(store, "D-AMC", "Z", 100, "2026-11-01", "AMC")
    order(store, "D-BPM", "Z", 100, "2026-11-01", "BPM")
    order(store, "D-CPT", "Z", 100, "2026-11-02", "CPT")
    order(store, "D-DMO", "Z", 100, "2026-11-02", "DMO")
    part_type(store, "Z", z_type, attribute_rule="Net")
    registry.seed_control(store)
    return store, base


def fab_rules(sc, **weights):
    rule(sc, "R-BPM", "BPM", "Fab1, Fab2", weight=weights.get("BPM"))
    rule(sc, "R-CPT", "CPT", "Fab2", weight=weights.get("CPT"))
    rule(sc, "R-DMO", "DMO", "Fab3", weight=weights.get("DMO"))
    ctl(sc, "AttributeMapType", "SpSlct", "supply_selection", "Y")


def alloc(sc, ip=None):
    ip = ip or IncrementalPlanner(sc, TODAY)
    rows, _total, cols = materialize(sc, ip, "AttributeAllotment", limit=None)
    return sorted((r[cols.index("demand_ref")], r[cols.index("supply_ref")], r[cols.index("qty")]) for r in rows)


# =============================================================================
# rule parsing
# =============================================================================

def test_rule_syntax_weights_and_tests():
    def r(to, w=None, frm="X"):
        return Rule({"id": "r", "Type": "T", "FromAttributeName": "ns::Customer", "FromAttributeValue": frm,
                     "ToAttributeName": "Speed", "ToAttributeValue": to, "Enabled": None, "Weight": w}, {})
    assert r("Fab1").kind == "in" and r("Fab1").weight == 1.0 and r("Fab1").from_name == "Customer"
    assert r("Fab1, Fab2, Fab3").weight == pytest.approx(1 / 3)
    assert r("Fab1, Fab2").test("Fab2", "X") and not r("Fab1, Fab2").test("Fab3", "X")
    assert r("<>Fab3").weight == 0.25 and r("<>Fab3").test("Fab1", "X") and not r("<>Fab3").test("Fab3", "X")
    assert r("< 4000").weight == 0.5 and r("< 4000").test("3999", "X") and not r("< 4000").test(4000, "X")
    assert r("5000..7500").test(7500, "X") and not r("5000..7500").test(7501, "X")
    assert r(">= 2026-11-01").test("2026-11-01", "X") and not r(">= 2026-11-01").test("2026-10-31", "X")
    assert r("").kind == "same" and r("").test("Q", "Q") and not r("").test("Q", "P")
    assert r("Fab1", w=3).weight == 3.0
    assert r("5000..abc").errors and not r("5000..abc").usable
    assert r("Fab1").enabled and r("Fab1").usable
    assert not Rule({"id": "x", "FromAttributeName": "C", "ToAttributeName": "S", "ToAttributeValue": "a",
                     "Enabled": "N"}, {}).usable
    assert r("Fab1").applies("X") and not r("Fab1").applies("Y") and r("Fab1", frm=None).applies("Y")
    assert parse_sig(make_sig({"b": "2", "a": "1"})) == {"a": "1", "b": "2"} and make_sig({}) == ""


# =============================================================================
# supply allotment
# =============================================================================

def test_no_rule_or_disabled_rule_keeps_the_plain_netting(H):
    store, base = fab_net(H)
    res0 = plan(base, today=TODAY)
    # plain netting: 100 on hand, 100 arriving 11-05; 200 due 11-01 and 200 on 11-02
    assert planned(res0, "Z@F1") == [("2026-11-01", 100.0, "2026-10-22", 0, "D-AMC", "", ""),
                                      ("2026-11-02", 200.0, "2026-10-23", 0, "D-CPT", "", "")]
    fab_rules(base)
    for i in base.rows("AttributeMap"):
        base.set("AttributeMap", i, "Enabled", "N")
    assert planned(plan(base, today=TODAY), "Z@F1") == planned(res0, "Z@F1")


def test_customers_only_take_supply_from_their_fabs(H):
    store, base = fab_net(H)
    fab_rules(base)
    res = plan(base, today=TODAY)
    # weights: CPT 1, DMO 1, BPM 1/2, AMC 0 -> CPT takes the Fab2 stock; DMO
    # has no Fab3 supply -> PS-Z3 (lead 20); BPM's Fab1 receipt arrives 11-05,
    # too late -> the Fab1 primary source; AMC -> the primary source
    assert planned(res, "Z@F1") == [
        ("2026-11-01", 100.0, "2026-10-22", 0, "D-AMC", "", ""),
        ("2026-11-01", 100.0, "2026-10-22", 0, "D-BPM", "", ""),
        ("2026-11-02", 100.0, "2026-10-13", 0, "D-DMO", "", "PS-Z3")]
    assert alloc(base) == [("D-AMC", "PO:Z@F1:2", 100.0), ("D-BPM", "PO:Z@F1:1", 100.0),
                           ("D-CPT", "OH:OH-Z2", 100.0), ("D-DMO", "PO:Z@F1:0", 100.0)]
    rows = {p["peg"]: p for p in res.nodes["Z@F1"].planned}
    # only a restricted demand carries its signature (AMC has no rule)
    assert rows["D-DMO"]["attr"] == "Customer=DMO" and "attr" not in rows["D-AMC"]
    # the 11-05 receipt arrived after every demand: it is not allotted
    assert not any(a[1] == "SR-Z1" for a in alloc(base))
    # the receipt on 10-20 instead is BPM's (latest eligible lot first)
    store2, base2 = fab_net(H, sr_due="2026-10-20")
    fab_rules(base2)
    res2 = plan(base2, today=TODAY)
    assert ("D-BPM", "SR-Z1", 100.0) in alloc(base2)
    assert [p[4] for p in planned(res2, "Z@F1")] == ["D-AMC", "D-DMO"]


def test_weight_override_changes_who_gets_the_scarce_lot(H):
    store, base = fab_net(H)
    fab_rules(base, BPM=2.0)
    res = plan(base, today=TODAY)
    # BPM now goes first and takes the Fab2 stock; CPT (Fab2 only) needs the
    # Fab2 source PS-Z2
    assert ("D-BPM", "OH:OH-Z2", 100.0) in alloc(base)
    assert ("2026-11-02", 100.0, "2026-10-23", 0, "D-CPT", "", "PS-Z2") in planned(res, "Z@F1")


def test_excess_rule_decides_who_may_use_lot_sizing_excess(H):
    store, base = fab_net(H)
    src = store.table("PartSource")
    src.set(src.idx_of("PS-Z3"), "MinimumQty", 150.0)
    base.set("IndependentDemand", base.idx_of("IndependentDemand", "D-AMC"), "DueDate", "2026-11-03")
    fab_rules(base)
    res = plan(base, today=TODAY)
    # Ignore: DMO's 50 excess is DMO's only; AMC gets its own order
    assert ("2026-11-02", 150.0, "2026-10-13", 0, "D-DMO", "", "PS-Z3") in planned(res, "Z@F1")
    assert ("2026-11-03", 100.0, "2026-10-24", 0, "D-AMC", "", "") in planned(res, "Z@F1")
    ctl(base, "PartType", "ABP", "attribute_excess_rule", "Use")
    res = plan(base, today=TODAY)
    # Use: AMC (no requirement) takes the 50 and orders the other 50
    assert ("D-AMC", "PO:Z@F1:0", 50.0) in alloc(base)
    assert ("2026-11-03", 50.0, "2026-10-24", 0, "D-AMC", "", "") in planned(res, "Z@F1")


def test_no_qualifying_source_is_an_attribute_exception(H):
    store, base = fab_net(H)
    src = store.table("PartSource")
    src.set(src.idx_of("PS-Z3"), "Attribute1", "Fab9")
    fab_rules(base)
    res = plan(base, today=TODAY)
    rows = [p for p in res.nodes["Z@F1"].planned if p.get("peg") == "D-DMO"]
    assert len(rows) == 1 and rows[0]["exception"] == "attribute" and rows[0]["qty"] == 100.0
    assert res.nodes["Z@F1"].exceptions().get("attribute") == 1
    # a blank source attribute matches any demand
    src.set(src.idx_of("PS-Z3"), "Attribute1", None)
    src.set(src.idx_of("AUTO-Z@F1"), "Attribute1", None)
    res = plan(base, today=TODAY)
    assert not res.nodes["Z@F1"].exceptions().get("attribute")
    assert ("2026-11-02", 100.0, "2026-10-23", 0, "D-DMO", "", "") in planned(res, "Z@F1")


def test_attributes_travel_down_through_an_ignore_assembly(H):
    store, base = build(H, [one(H, "X", typ="Make", lead=2), one(H, "Z", lead=10)])
    store.table("BillOfMaterial").append({"id": "B1", "AssemblyName": "X", "AssemblySiteValue": F1,
                                          "ComponentName": "Z", "ComponentSiteValue": F1, "QuantityPer": 1.0,
                                          "Scrap": 0.0, "Type": "Normal", "OptionRatio": 100.0})
    src = store.table("PartSource")
    src.set(src.idx_of("AUTO-Z@F1"), "Attribute1", "Fab1")
    source(store, "PS-Z3", "Z", 3, 20, "Fab3")
    order(store, "D-DMO", "X", 100, "2026-11-20", "DMO")
    order(store, "D-AMC", "X", 40, "2026-11-20", "AMC")
    part_type(store, "Z", "ABP", attribute_rule="Net")
    registry.seed_control(store)
    rule(base, "R-DMO", "DMO", "Fab3")
    res = plan(base, today=TODAY)
    # X is not checked (Ignore) but raises one order per signature; Z sources
    # DMO's share at Fab3 and AMC's at the primary
    assert sorted((p["peg"], p["qty"], p.get("attr", "")) for p in res.nodes["X@F1"].planned) == [
        ("D-AMC", 40.0, ""), ("D-DMO", 100.0, "Customer=DMO")]
    assert planned(res, "Z@F1") == [("2026-11-18", 40.0, "2026-11-08", 0, "D-AMC", "", ""),
                                    ("2026-11-18", 100.0, "2026-10-29", 0, "D-DMO", "", "PS-Z3")]


def test_incremental_equals_cold_under_rule_edits(H):
    store, base = fab_net(H)
    fab_rules(base)
    ip = IncrementalPlanner(base, TODAY)
    ip.full()
    idx = base.idx_of("AttributeMap", "R-CPT")
    ip.apply_change("AttributeMap", idx, "ToAttributeValue", "Fab1")
    inc = ip.result().snapshot()
    H.assert_plans_equal(inc, plan(base, today=TODAY), label="rule edit", names=("inc", "cold"))
    # CPT now needs Fab1: the 11-05 receipt is too late, the primary (Fab1) source serves it
    assert ("2026-11-02", 100.0, "2026-10-23", 0, "D-CPT", "", "") in planned(inc, "Z@F1")
    ip.apply_change("OnHand", base.idx_of("OnHand", "OH-Z2"), "Attribute1", "Fab3")
    inc = ip.result().snapshot()
    H.assert_plans_equal(inc, plan(base, today=TODAY), label="supply attribute edit", names=("inc", "cold"))
    assert ("D-DMO", "OH:OH-Z2", 100.0) in alloc(base, ip)


def test_allotment_conserves_each_demand(H):
    store, base = fab_net(H, sr_due="2026-10-20")
    fab_rules(base)
    plan(base, today=TODAY)
    got = {}
    for d, _s, q in alloc(base):
        got[d] = round(got.get(d, 0.0) + q, 6)
    assert got == {"D-AMC": 100.0, "D-BPM": 100.0, "D-CPT": 100.0, "D-DMO": 100.0}


# =============================================================================
# forecast consumption by attribute
# =============================================================================

def _fc_net(H):
    store, base = build(H, [one(H, "E", lead=0)])
    for fid, cust in (("FD1", "C1"), ("FD0", None)):
        store.table("ForecastDetail").append({"id": fid, "Category": "BASECASD_Current", "CustomerId": cust,
                                              "CustomerSite": "HQ", "PartName": "E", "PartSite": F1,
                                              "Date": "2026-11-15", "Quantity": 100.0, "DemandType": "CASD",
                                              "InputUoM": "EA", "UoMQuantity": None})
    order(store, "D-C1", "E", 150, "2026-11-10", "C1")
    part_type(store, "E", "ABP", attribute_rule="Net")
    registry.seed_control(store)
    return store, base


def _demand_total(res, node):
    return round(sum(e["qty"] for e in res.nodes[node].events if e["kind"] == "demand"), 6)


def test_forecast_is_consumed_by_its_own_customer_first(H):
    store, base = _fc_net(H)
    assert _demand_total(plan(base, today=TODAY), "E@F1") == 200.0, "max(ceiling 200, orders 150)"
    rule(base, "R-FC", None, None, typ="FCOnly", to_name="Customer")
    ctl(base, "AttributeMapType", "FCOnly", "supply_selection", "N")
    ctl(base, "AttributeMapType", "FCOnly", "forecast_consumption", "Y")
    res = plan(base, today=TODAY)
    # C1's 150 eats C1's 100; the common 100 stays (FlowToCommon Ignore)
    assert _demand_total(res, "E@F1") == 250.0
    fc = sorted((e["ref"], e["qty"]) for e in res.nodes["E@F1"].events if str(e["ref"]).startswith("FC:"))
    assert fc == [("FC:E@F1:2026-11", 100.0)]
    casd = res.nodes["E@F1"].casd
    assert [(r["ceiling"], r["orders"], r["consumed"], r["remaining"], r["over"]) for r in casd] == [
        (200.0, 150.0, 100.0, 100.0, 50.0)]
    ctl(base, "PartType", "ABP", "attribute_flow_to_common", "Forecast")
    res = plan(base, today=TODAY)
    # the 50 left over goes on to the common forecast
    assert _demand_total(res, "E@F1") == 200.0
    assert [(r["ceiling"], r["orders"], r["consumed"], r["remaining"], r["over"]) for r in res.nodes["E@F1"].casd] == [
        (200.0, 150.0, 150.0, 50.0, 0.0)]
