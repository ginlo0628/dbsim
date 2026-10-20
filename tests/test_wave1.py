# -*- coding: utf-8 -*-
"""v15 acceptance (CONTRACTS.md section 62): the wave-1 node-local rules.

One flip test per knob on hand-built networks whose answers are written out
by hand -- the consumption window and its walking order, the demand time
fence, planning priority on the peg, the planning time fence (MPS and
AfterPTF), NoOrders, minimum / multiple / maximum lot rules and the last
piece of a split, days of supply, yield usage and time-phased yield, the
three safety stock rules and the coverage quantities, safety lead time,
working-day lead times (global and per site), time-phased lead times, BOM
effectivity with both date rules, source effectivity, supply type / status
Ignore, the Balance bucket, and the max-orders swallow. Every default is
checked to reproduce the pre-wave plan on the same network, and the
incremental planner is compared with a cold plan where a new table (Site,
Calendar, SNPTimePhasedLeadTimeValue) drives the change.
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ["DELTASIM_AUTOLOAD"] = "0"

from data import registry  # noqa: E402
from engine import demand as demand_mod  # noqa: E402
from engine.calc_tables import COLUMNS, materialize  # noqa: E402
from engine.incremental import IncrementalPlanner  # noqa: E402
from engine.mrp import TODAY, plan  # noqa: E402

F1 = "F1"


# ----------------------------------------------------------------- builders

def fd(fid, part, qty, date, site=F1, cat="CASD"):
    return {"id": fid, "Category": cat, "CustomerId": "C1", "CustomerSite": "HQ",
            "PartName": part, "PartSite": site, "Date": date, "Quantity": float(qty),
            "DemandType": "CASD", "InputUoM": "EA", "UoMQuantity": None}


def build(H, **kw):
    """Hand network + the registry's default control rows (seeded from the data).
    Every part names the "Default" SafetyStockPolicy so that policy row exists."""
    store, base = H.build_scn(**kw)
    t = store.table("Part")
    for i in range(t.n):
        t.set(i, "SafetyStockPolicy", "Default")
    registry.seed_control(store)
    return store, base


def ctl(store, table, value, col, v):
    """Set one control cell by the row's governed value."""
    t = store.table(table)
    idx = t.idx_of(str(value))
    if idx is None:
        t.append(registry.policy_row(table, value))
        idx = t.idx_of(str(value))
    t.set(idx, col, v)


def cell(store, table, rid, col, v):
    t = store.table(table)
    idx = t.idx_of(rid)
    assert idx is not None, (table, rid)
    t.set(idx, col, v)


def planned(res, node):
    """[(receipt_date, qty, release_date, late_days, peg, exception)] sorted."""
    out = [(p["receipt_date"], round(p["qty"], 6), p["release_date"], p["late_days"],
            p.get("peg"), p.get("exception") or "") for p in res.nodes[node].planned]
    return sorted(out)


def simple(res, node):
    """[(receipt_date, qty)] -- when only the dates and quantities matter."""
    return sorted((p["receipt_date"], round(p["qty"], 6)) for p in res.nodes[node].planned)


def demands(res, node):
    """[(date, qty, ref)] of the node's demand events."""
    return sorted((e["date"], round(e["qty"], 6), e["ref"])
                  for e in res.nodes[node].events if e["kind"] == "demand")


def receipts(res, node):
    return sorted((e["date"], round(e["qty"], 6), e["ref"])
                  for e in res.nodes[node].events if e["kind"] == "receipt")


def one(H, name="A", site=F1, typ="Buy", lead=0, **kw):
    return H.mk_part(name, site, type=typ, lead_time=lead, **kw)


# =============================================================================
# 62.1 demand shaping
# =============================================================================

def test_demand_type_processing_rule(H):
    """Regular / Ignore / SalesForecast / SalesActual on two orders against a
    1000 ceiling: 300 Order @11-10 and 200 Spot @11-15."""
    store, base = build(
        H, parts=[one(H)],
        demands=[H.mk_demand("O1", "A", 300.0, "2026-11-10", demand_type="Order"),
                 H.mk_demand("O2", "A", 200.0, "2026-11-15", demand_type="Spot")],
        forecast=[fd("FC1", "A", 1000.0, "2026-11-30")])
    node = "A@F1"
    # both types are seeded as real orders that consume: remainder 500
    assert simple(plan(base), node) == [("2026-11-10", 300.0), ("2026-11-15", 200.0),
                                        ("2026-11-30", 500.0)]
    br = base.branch("ignore")
    i = br.idx_of("DemandType", "Spot")
    br.set("DemandType", i, "processing_rule", "Ignore")
    assert simple(plan(br), node) == [("2026-11-10", 300.0), ("2026-11-30", 700.0)]
    br.set("DemandType", i, "processing_rule", "SalesForecast")
    # 200 joins the ceiling (1200), only the 300 consumes
    assert simple(plan(br), node) == [("2026-11-10", 300.0), ("2026-11-30", 900.0)]
    casd = {r["month"]: r for r in plan(br).nodes[node].casd}
    assert casd["2026-11"]["ceiling"] == 1200.0 and casd["2026-11"]["orders"] == 300.0
    # Regular with ConsumesCeiling = N stacks the Spot order on top of the ceiling
    br.set("DemandType", i, "processing_rule", "Regular")
    br.set("DemandType", i, "consumes_ceiling", "N")
    assert simple(plan(br), node) == [("2026-11-10", 300.0), ("2026-11-15", 200.0),
                                      ("2026-11-30", 700.0)]
    # SalesActual always consumes, whatever ConsumesCeiling says
    br.set("DemandType", i, "processing_rule", "SalesActual")
    assert simple(plan(br), node) == [("2026-11-10", 300.0), ("2026-11-15", 200.0),
                                      ("2026-11-30", 500.0)]
    # the CASD table agrees with the node (shared classification)
    rows = {r["month"]: r for r in demand_mod.casd(br) if r["node"] == node}
    assert rows["2026-11"]["consumed"] == 500.0 and rows["2026-11"]["remaining"] == 500.0


WINDOW_CEILING = [fd("FO", "A", 400.0, "2026-10-31"), fd("FN", "A", 100.0, "2026-11-30"),
                  fd("FD", "A", 500.0, "2026-12-31")]


def _window_net(H):
    return build(H, parts=[one(H)],
                 demands=[H.mk_demand("O1", "A", 600.0, "2026-11-10", demand_type="Order")],
                 forecast=WINDOW_CEILING)


def test_consumption_window_before_after_and_order(H):
    """Ceilings Oct 400 / Nov 100 / Dec 500, one 600 order in November.

    0/0: Nov consumed 100, 500 over; Oct and Dec remain whole.
    Before 1: the 500 overflow eats Oct's 400, 100 stays over.
    After 1: the overflow eats Dec's 500.
    1/1 Normal: Oct 400 first, then 100 of Dec (Dec keeps 400).
    1/1 Forward: Dec first (500), Oct untouched.
    1/1 Backward: Oct only; Dec untouched, 100 over.
    """
    store, base = _window_net(H)
    node = "A@F1"
    assert simple(plan(base), node) == [("2026-10-31", 400.0), ("2026-11-10", 600.0),
                                        ("2026-12-31", 500.0)]
    pidx = base.idx_of("Part", node)
    br = base.branch("w")
    br.set("Part", pidx, "BeforeForecastInterval", 1)
    assert simple(plan(br), node) == [("2026-11-10", 600.0), ("2026-12-31", 500.0)]
    casd = {r["month"]: r for r in plan(br).nodes[node].casd}
    assert (casd["2026-10"]["consumed"], casd["2026-10"]["remaining"]) == (400.0, 0.0)
    assert (casd["2026-11"]["consumed"], casd["2026-11"]["over"]) == (100.0, 100.0)
    br.set("Part", pidx, "BeforeForecastInterval", 0)
    br.set("Part", pidx, "AfterForecastInterval", 1)
    assert simple(plan(br), node) == [("2026-10-31", 400.0), ("2026-11-10", 600.0)]
    br.set("Part", pidx, "BeforeForecastInterval", 1)
    assert simple(plan(br), node) == [("2026-11-10", 600.0), ("2026-12-31", 400.0)]
    rows = {r["month"]: r for r in demand_mod.casd(br) if r["node"] == node}
    assert [(rows[m]["consumed"], rows[m]["remaining"], rows[m]["over"])
            for m in ("2026-10", "2026-11", "2026-12")] == [(400.0, 0.0, 0.0), (100.0, 0.0, 0.0),
                                                            (100.0, 400.0, 0.0)]
    make = br.idx_of("PartType", "Buy")
    br.set("PartType", make, "forecast_consumption_order", "Forward")
    assert simple(plan(br), node) == [("2026-10-31", 400.0), ("2026-11-10", 600.0)]
    br.set("PartType", make, "forecast_consumption_order", "Backward")
    assert simple(plan(br), node) == [("2026-11-10", 600.0), ("2026-12-31", 500.0)]
    assert {r["month"]: r["over"] for r in plan(br).nodes[node].casd}["2026-11"] == 100.0


def test_consume_function_window_arithmetic():
    """The shared arithmetic on its own (engine.demand.consume)."""
    ceil = {"2026-10": 400.0, "2026-11": 100.0, "2026-12": 500.0}
    orders = [{"date": "2026-11-10", "kind": "demand", "qty": 600.0, "ref": "O1", "peg": "O1"}]
    base = demand_mod.consume(ceil, orders, "A@F1")
    assert [(r["month"], r["consumed"], r["remaining"], r["over"]) for r in base["rows"]] == [
        ("2026-10", 0.0, 400.0, 0.0), ("2026-11", 100.0, 0.0, 500.0), ("2026-12", 0.0, 500.0, 0.0)]
    win = demand_mod.consume(ceil, orders, "A@F1", before=1, after=1, order="Normal")
    assert [(r["month"], r["consumed"], r["remaining"], r["over"]) for r in win["rows"]] == [
        ("2026-10", 400.0, 0.0, 0.0), ("2026-11", 100.0, 0.0, 0.0), ("2026-12", 100.0, 400.0, 0.0)]
    assert [e["ref"] for e in win["events"]] == ["O1", "FC:A@F1:2026-12"]
    assert demand_mod.consumption_window("2026-11", 2, 1, "Normal") == ["2026-10", "2026-09", "2026-12"]
    assert demand_mod.consumption_window("2027-01", 1, 0, "Backward") == ["2026-12"]
    assert demand_mod.consumption_window("2026-12", 1, 1, "Forward") == ["2027-01"]


def test_demand_time_fence_drops_or_moves_remaining_forecast(H):
    """Ceilings Oct 400 (dated 10-31) and Nov 300 (11-30), fence 30 days = 11-07."""
    store, base = build(H, parts=[one(H)],
                        forecast=[fd("FO", "A", 400.0, "2026-10-31"), fd("FN", "A", 300.0, "2026-11-30")])
    node = "A@F1"
    pidx = base.idx_of("Part", node)
    buy = base.idx_of("PartType", "Buy")
    assert simple(plan(base), node) == [("2026-10-31", 400.0), ("2026-11-30", 300.0)]
    br = base.branch("dtf")
    br.set("Part", pidx, "DemandTimeFence", 30)
    assert simple(plan(br), node) == [("2026-10-31", 400.0), ("2026-11-30", 300.0)], "Ignore"
    br.set("PartType", buy, "dtf_rule", "DropForecast")
    assert simple(plan(br), node) == [("2026-11-30", 300.0)]
    br.set("PartType", buy, "dtf_rule", "MoveForecast")
    assert simple(plan(br), node) == [("2026-11-07", 400.0), ("2026-11-30", 300.0)]
    assert demands(plan(br), node) == [("2026-11-07", 400.0, "FC:A@F1:2026-10"),
                                       ("2026-11-30", 300.0, "FC:A@F1:2026-11")]
    # a zero fence ends today: nothing dated 10-31 is inside it
    br.set("Part", pidx, "DemandTimeFence", 0)
    br.set("PartType", buy, "dtf_rule", "DropForecast")
    assert simple(plan(br), node) == [("2026-10-31", 400.0), ("2026-11-30", 300.0)]


def test_planning_priority_decides_the_peg_only_at_commit_level_high(H):
    store, base = build(H, parts=[one(H)],
                        demands=[H.mk_demand("OA", "A", 100.0, "2026-11-10", demand_type="Order", priority=1),
                                 H.mk_demand("OB", "A", 50.0, "2026-11-10", demand_type="Order", priority=2)])
    node = "A@F1"
    assert planned(plan(base), node) == [("2026-11-10", 150.0, "2026-11-10", 0, "OA", "")]
    br = base.branch("prio")
    p2 = br.idx_of("OrderPriority", "2")
    br.set("OrderPriority", p2, "planning_priority", 10)
    assert planned(plan(br), node)[0][4] == "OA", "Low ignores the priority"
    buy = br.idx_of("PartType", "Buy")
    br.set("PartType", buy, "commit_level", "High")
    assert planned(plan(br), node)[0][4] == "OB"
    assert [e["ref"] for e in plan(br).nodes[node].events if e["kind"] == "demand"] == ["OB", "OA"]
    br.set("OrderPriority", p2, "planning_priority", 100)
    assert planned(plan(br), node)[0][4] == "OA", "equal priorities fall back to the ref"


# =============================================================================
# 62.2 netting
# =============================================================================

def _ptf_net(H, typ="Make", lead=5):
    store, base = build(H, parts=[one(H, "M", typ=typ, lead=lead)],
                        demands=[H.mk_demand("D1", "M", 100.0, "2026-10-20"),
                                 H.mk_demand("D2", "M", 200.0, "2026-11-05")])
    return store, base


def test_mps_freezes_shortages_inside_the_planning_time_fence(H):
    """Make is seeded MPS. PTF 20 days -> fence 10-28: the 10-20 shortage is
    received on the fence, released 10-23, 8 days late, exception frozen."""
    store, base = _ptf_net(H)
    node = "M@F1"
    assert planned(plan(base), node) == [("2026-10-20", 100.0, "2026-10-15", 0, "D1", ""),
                                         ("2026-11-05", 200.0, "2026-10-31", 0, "D2", "")]
    assert plan(base).nodes[node].fence is None
    br = base.branch("ptf")
    src = br.idx_of("PartSource", "AUTO-M@F1")
    br.set("PartSource", src, "PlanningTimeFence", 20)
    res = plan(br)
    assert planned(res, node) == [("2026-10-28", 100.0, "2026-10-23", 8, "D1", "frozen"),
                                  ("2026-11-05", 200.0, "2026-10-31", 0, "D2", "")]
    assert res.nodes[node].fence == "2026-10-28"
    assert res.nodes[node].exceptions() == {"frozen": 1}
    # the planned receipt is dated on the fence, so the projected balance dips
    rows = {r["bucket"]: r for r in res.node_table(node, "week")}
    assert rows["2026-10-19"]["projected"] == -100.0 and rows["2026-10-26"]["planned_receipt"] == 100.0
    # MRP parts have no fence; PTFRule Lead puts it at today + lead (10-13)
    make = br.idx_of("PartType", "Make")
    br.set("PartType", make, "processing_rule", "MRP")
    assert planned(plan(br), node) == planned(plan(base), node)
    br.set("PartType", make, "processing_rule", "MPS")
    pol = br.idx_of("OrderPolicy", "LotForLot")
    br.set("OrderPolicy", pol, "ptf_rule", "Lead")
    assert planned(plan(br), node) == planned(plan(base), node)
    assert plan(br).nodes[node].fence == "2026-10-13"


def test_order_generation_rule_after_ptf_and_no_orders(H):
    """A Buy (MRP) part with PTF 20: AfterPTF freezes like MPS does; NoOrders
    records every gap as an exception row that is neither supply nor exploded."""
    store, base = build(H, parts=[one(H, "B", typ="Buy", lead=3), one(H, "C", typ="Buy", lead=0)],
                        boms=[H.mk_bom("B1", "B", "C", qty_per=1.0)],
                        demands=[H.mk_demand("D1", "B", 100.0, "2026-10-20"),
                                 H.mk_demand("D2", "B", 200.0, "2026-11-05")])
    node = "B@F1"
    cell(store, "PartSource", "AUTO-B@F1", "PlanningTimeFence", 20)
    assert planned(plan(base), node) == [("2026-10-20", 100.0, "2026-10-17", 0, "D1", ""),
                                         ("2026-11-05", 200.0, "2026-11-02", 0, "D2", "")]
    br = base.branch("gen")
    pol = br.idx_of("OrderPolicy", "LotForLot")
    br.set("OrderPolicy", pol, "order_generation_rule", "AfterPTF")
    assert planned(plan(br), node) == [("2026-10-28", 100.0, "2026-10-25", 8, "D1", "frozen"),
                                       ("2026-11-05", 200.0, "2026-11-02", 0, "D2", "")]
    br.set("OrderPolicy", pol, "order_generation_rule", "NoOrders")
    res = plan(br)
    assert planned(res, node) == [("2026-10-20", 100.0, "2026-10-20", 0, "D1", "no_orders"),
                                  ("2026-11-05", 200.0, "2026-11-05", 0, "D2", "no_orders")]
    assert [e["kind"] for e in res.nodes[node].events] == ["demand", "demand"], "no planned events"
    assert res.nodes["C@F1"].events == [] and res.nodes["C@F1"].planned == []
    assert res.summary()["planned"] == 0 and res.summary()["shortage_nodes"] == [node]
    assert res.nodes[node].exceptions() == {"no_orders": 2}
    rows, total, cols = materialize(br, IncrementalPlanner(br, TODAY), "PlannedOrder", limit=None)
    assert cols == COLUMNS["PlannedOrder"] and total == 2
    assert [r[cols.index("exception")] for r in rows] == ["no_orders", "no_orders"]


def test_minimum_and_multiple_usage(H):
    store, base = build(H, parts=[one(H, min_qty=100.0, multiple_qty=30.0)],
                        demands=[H.mk_demand("D1", "A", 10.0, "2026-11-10")])
    node = "A@F1"
    assert simple(plan(base), node) == [("2026-11-10", 120.0)]
    br = base.branch("lot")
    pol = br.idx_of("OrderPolicy", "LotForLot")
    br.set("OrderPolicy", pol, "minimum_usage", "Ignore")
    assert simple(plan(br), node) == [("2026-11-10", 30.0)]
    br.set("OrderPolicy", pol, "minimum_usage", "Use")
    br.set("OrderPolicy", pol, "multiple_usage", "Ignore")
    assert simple(plan(br), node) == [("2026-11-10", 100.0)]
    br.set("OrderPolicy", pol, "minimum_usage", "Ignore")
    assert simple(plan(br), node) == [("2026-11-10", 10.0)]


def test_maximum_qty_splits_and_lot_size_last_order(H):
    """Need 250, multiple 30, MaximumQty 100. Section 63.6 (wave-1 review):
    the LOT-SIZED quantity 270 is split, in full pieces of MaximumQty rounded
    down to the multiple (90): 90 + 90 + 90, whatever LotSizeLastOrder says
    (the remainder is already a multiple); Ignore keeps one 270. With no
    multiple the pieces are 100 + 100 + 50 and LotSizeLastOrder = N keeps the
    exact remainder."""
    store, base = build(H, parts=[one(H, multiple_qty=30.0)],
                        demands=[H.mk_demand("D1", "A", 250.0, "2026-11-15")])
    node = "A@F1"
    cell(store, "PartSource", "AUTO-A@F1", "MaximumQty", 100.0)
    assert simple(plan(base), node) == [("2026-11-15", 270.0)], "MaximumUsage Ignore"
    br = base.branch("max")
    pol = br.idx_of("OrderPolicy", "LotForLot")
    br.set("OrderPolicy", pol, "maximum_usage", "Use")
    res = plan(br)
    assert simple(res, node) == [("2026-11-15", 90.0), ("2026-11-15", 90.0), ("2026-11-15", 90.0)]
    assert [p["ref"] for p in res.nodes[node].planned] == ["PO:A@F1:0", "PO:A@F1:1", "PO:A@F1:2"]
    assert all(p["peg"] == "D1" for p in res.nodes[node].planned)
    br.set("OrderPolicy", pol, "lot_size_last_order", "N")
    assert simple(plan(br), node) == [("2026-11-15", 90.0), ("2026-11-15", 90.0), ("2026-11-15", 90.0)]
    # without a multiple the cap itself is the piece: 100 + 100 + 50 either way
    br.set("PartSource", br.idx_of("PartSource", "AUTO-A@F1"), "MultipleQty", 0.0)
    assert simple(plan(br), node) == [("2026-11-15", 50.0), ("2026-11-15", 100.0), ("2026-11-15", 100.0)]
    br.set("OrderPolicy", pol, "lot_size_last_order", "Y")
    assert simple(plan(br), node) == [("2026-11-15", 50.0), ("2026-11-15", 100.0), ("2026-11-15", 100.0)]
    br.set("PartSource", br.idx_of("PartSource", "AUTO-A@F1"), "MultipleQty", 30.0)
    src = br.idx_of("PartSource", "AUTO-A@F1")
    br.set("PartSource", src, "MaximumQty", 0)
    assert simple(plan(br), node) == [("2026-11-15", 270.0)], "0 = no cap"


def test_days_supply_merges_the_shortages_of_the_window(H):
    """Demands 100 @11-10, 50 @11-15, 70 @11-20, 30 @12-20; receipt 20 @11-18.
    Day by day: 100, 50, 50, 30. With 10 days of supply the 11-10 order covers
    the worst deficit of the window (-200 on 11-20) and only 12-20 stays."""
    store, base = build(H, parts=[one(H)],
                        demands=[H.mk_demand("D1", "A", 100.0, "2026-11-10"),
                                 H.mk_demand("D2", "A", 50.0, "2026-11-15"),
                                 H.mk_demand("D3", "A", 70.0, "2026-11-20"),
                                 H.mk_demand("D4", "A", 30.0, "2026-12-20")],
                        supplies=[H.mk_supply("S1", "A", 20.0, "2026-11-18")])
    node = "A@F1"
    assert simple(plan(base), node) == [("2026-11-10", 100.0), ("2026-11-15", 50.0),
                                        ("2026-11-20", 50.0), ("2026-12-20", 30.0)]
    br = base.branch("ds")
    br.set("OrderPolicy", br.idx_of("OrderPolicy", "LotForLot"), "days_supply", 10)
    assert simple(plan(br), node) == [("2026-11-10", 200.0), ("2026-12-20", 30.0)]
    assert plan(br).nodes[node].planned[0]["peg"] == "D1"


def test_yield_usage_and_time_phased_yield(H):
    """A (yield .8) -> C x2, 100 of A: 250 of C; Ignore -> 200; time-phased
    yields SortM .5 x AS_Test .8 = .4 -> 500; a row after the release is not used."""
    store, base = build(H, parts=[one(H, typ="Make", yld=0.8), one(H, "C")],
                        boms=[H.mk_bom("B1", "A", "C", qty_per=2.0)],
                        demands=[H.mk_demand("D1", "A", 100.0, "2026-11-10")])
    assert demands(plan(base), "C@F1") == [("2026-11-10", 250.0, "PO:A@F1:0")]
    br = base.branch("yield")
    pol = br.idx_of("OrderPolicy", "LotForLot")
    br.set("OrderPolicy", pol, "yield_usage", "Ignore")
    assert demands(plan(br), "C@F1") == [("2026-11-10", 200.0, "PO:A@F1:0")]
    br.set("OrderPolicy", pol, "yield_usage", "YieldFraction")
    br.set("OrderPolicy", pol, "use_time_phased_yield", "Y")
    assert demands(plan(br), "C@F1") == [("2026-11-10", 250.0, "PO:A@F1:0")], "no rows: source yield"
    for rid, item, date, v in (("Y1", "SortM", "2026-10-01", 0.5), ("Y2", "AS_Test", "2026-10-01", 0.8),
                               ("Y3", "SortM", "2026-11-15", 0.25)):
        br.insert("YieldValue", {"id": rid, "PartName": "A", "Site": F1, "YieldItem": item,
                                 "EffectiveDate": date, "YieldValue": v})
    assert demands(plan(br), "C@F1") == [("2026-11-10", 500.0, "PO:A@F1:0")]


def test_safety_stock_range_of_coverage_and_percent_of_demand(H):
    """Demands 100 @11-10, 40 @11-15, 30 @11-25; 10 days of coverage.
    Coverage: target 40 on 11-10 (order 140), 30 on 11-15 (order 30), 0 on 11-25.
    50 %: target 20 -> order 120 (stock 20); 11-15: 20 - 40 = -20 against a
    target of 15 -> 35 (stock 15); 11-25: 15 - 30 = -15 against 0 -> 15."""
    store, base = build(H, parts=[one(H)],
                        demands=[H.mk_demand("D1", "A", 100.0, "2026-11-10"),
                                 H.mk_demand("D2", "A", 40.0, "2026-11-15"),
                                 H.mk_demand("D3", "A", 30.0, "2026-11-25")])
    node = "A@F1"
    pidx = base.idx_of("Part", node)
    br = base.branch("ss")
    br.set("Part", pidx, "SafetyStockDays", 10)
    assert simple(plan(br), node) == [("2026-11-10", 100.0), ("2026-11-15", 40.0), ("2026-11-25", 30.0)]
    pol = br.idx_of("SafetyStockPolicy", "Default")
    br.set("SafetyStockPolicy", pol, "safety_stock_quantity_rule", "RangeOfCoverage")
    res = plan(br)
    assert simple(res, node) == [("2026-11-10", 140.0), ("2026-11-15", 30.0)]
    assert [p["safety_target"] for p in res.nodes[node].planned] == [40.0, 30.0]
    assert res.nodes[node].safety == {"2026-11-10": 40.0, "2026-11-15": 30.0, "2026-11-25": 0.0}
    # NodePlan: the target in force at the end of each weekly bucket (11-10 and
    # 11-15 share the week of 11-09, so that bucket reports 30)
    rows = {r["bucket"]: r["safety"] for r in res.node_table(node, "week")}
    assert rows["2026-11-09"] == 30.0 and rows["2026-11-23"] == 0.0
    rows, _, cols = materialize(br, IncrementalPlanner(br, TODAY), "NodePlan", limit=None)
    assert cols == COLUMNS["NodePlan"] and [r[cols.index("safety")] for r in rows] == [30.0, 0.0]
    br.set("SafetyStockPolicy", pol, "safety_stock_quantity_rule", "PercentOfDemand")
    br.set("Part", pidx, "SafetyStockPercent", 50.0)
    assert simple(plan(br), node) == [("2026-11-10", 120.0), ("2026-11-15", 35.0), ("2026-11-25", 15.0)]


def test_safety_stock_rule_if_demand_and_ignore(H):
    """SS 50 with the only demand 130 days out: Always keeps it, IfDemand
    (90-day look-ahead) drops it, Ignore drops it too."""
    store, base = build(H, parts=[one(H, safety_stock=50.0)],
                        demands=[H.mk_demand("D1", "A", 100.0, "2027-02-15")])
    node = "A@F1"
    assert simple(plan(base), node) == [("2027-02-15", 150.0)]
    br = base.branch("rule")
    pol = br.idx_of("SafetyStockPolicy", "Default")
    br.set("SafetyStockPolicy", pol, "safety_stock_rule", "IfDemand")
    assert simple(plan(br), node) == [("2027-02-15", 100.0)]
    br.set("SafetyStockPolicy", pol, "safety_stock_rule", "Ignore")
    assert simple(plan(br), node) == [("2027-02-15", 100.0)]
    # a demand inside 90 days brings the safety stock back under IfDemand
    br.set("SafetyStockPolicy", pol, "safety_stock_rule", "IfDemand")
    br.insert("IndependentDemand", {"id": "D2", "Id": "D2", "Line": "1", "Site": F1, "PartName": "A",
                                    "Customer": "C1", "OrderType": "Forecast", "OrderPriority": 1,
                                    "DueDate": "2026-11-10", "RequestDate": "2026-11-10",
                                    "Quantity": 10.0, "Status": "Open"})
    assert simple(plan(br), node) == [("2026-11-10", 60.0), ("2027-02-15", 100.0)]


def test_safety_stock_date_rule_lead_time_and_first_demand(H):
    """SS 50, lead 20, a 10-piece receipt on 10-10 and 100 of demand on 11-15:
    Always tops the stock up on 10-10 already (40); LeadTime (from 10-28) and
    FirstDemand (from 11-15) wait and cover 140 on 11-15."""
    store, base = build(H, parts=[one(H, lead=20, safety_stock=50.0)],
                        demands=[H.mk_demand("D1", "A", 100.0, "2026-11-15")],
                        supplies=[H.mk_supply("S1", "A", 10.0, "2026-10-10")])
    node = "A@F1"
    assert simple(plan(base), node) == [("2026-10-10", 40.0), ("2026-11-15", 100.0)]
    br = base.branch("date")
    pol = br.idx_of("SafetyStockPolicy", "Default")
    br.set("SafetyStockPolicy", pol, "safety_stock_date_rule", "LeadTime")
    assert simple(plan(br), node) == [("2026-11-15", 140.0)]
    assert plan(br).nodes[node].safety == {"2026-10-10": 0.0, "2026-11-15": 50.0}
    br.set("SafetyStockPolicy", pol, "safety_stock_date_rule", "FirstDemand")
    assert simple(plan(br), node) == [("2026-11-15", 140.0)]


def test_safety_lead_time_pulls_the_release_in(H):
    """Lead 5, safety lead time 3: release 11-05 -> 11-02; a 10-12 demand that
    was 1 day late becomes 4; DemandType.SafetyLeadTimeRule = Ignore exempts
    the orders pegged to that type."""
    store, base = build(H, parts=[one(H, lead=5)],
                        demands=[H.mk_demand("D1", "A", 100.0, "2026-11-10", demand_type="Order"),
                                 H.mk_demand("D2", "A", 50.0, "2026-10-12", demand_type="Order")])
    node = "A@F1"
    cell(store, "Part", node, "SafetyLeadTime", 3)
    assert planned(plan(base), node) == [("2026-10-12", 50.0, "2026-10-08", 1, "D2", ""),
                                         ("2026-11-10", 100.0, "2026-11-05", 0, "D1", "")]
    br = base.branch("slt")
    br.set("PartType", br.idx_of("PartType", "Buy"), "use_safety_lead_time", "Y")
    assert planned(plan(br), node) == [("2026-10-12", 50.0, "2026-10-08", 4, "D2", ""),
                                       ("2026-11-10", 100.0, "2026-11-02", 0, "D1", "")]
    br.set("DemandType", br.idx_of("DemandType", "Order"), "safety_lead_time_rule", "Ignore")
    assert planned(plan(br), node) == planned(plan(base), node)


def _calendar_rows(store, name, start, end, workday):
    """Append Calendar rows ``name`` for every date in [start, end]."""
    from datetime import date, timedelta
    d, stop = date.fromisoformat(start), date.fromisoformat(end)
    t = store.table("Calendar")
    while d <= stop:
        t.append({"id": f"{name}-{d.isoformat()}", "Name": name, "Date": d.isoformat(),
                  "Workday": 1 if workday(d) else 0})
        d += timedelta(days=1)


def test_working_day_lead_time_global_and_per_site(H):
    """Lead 3 for a Wednesday 11-11 receipt: calendar days give Sunday 11-08;
    the Mon-Fri calendar gives Friday 11-06; a site calendar that works every
    day gives 11-08 again; a name with no rows falls back to calendar days."""
    store, base = build(H, parts=[one(H, lead=3)],
                        demands=[H.mk_demand("D1", "A", 100.0, "2026-11-11")])
    node = "A@F1"
    _calendar_rows(store, "Workday", "2026-09-01", "2027-03-31", lambda d: d.weekday() < 5)
    _calendar_rows(store, "AllDays", "2026-09-01", "2027-03-31", lambda d: True)
    store.table("Site").append({"id": F1, "Value": F1, "Description": F1, "Region": "TW",
                                "Type": "Internal", "Calendar": ""})
    assert planned(plan(base), node) == [("2026-11-11", 100.0, "2026-11-08", 0, "D1", "")]
    br = base.branch("cal")
    gs = br.idx_of("GlobalSetting", "default")
    br.set("GlobalSetting", gs, "lead_time_calendar", "Workday")
    assert planned(plan(br), node) == [("2026-11-11", 100.0, "2026-11-06", 0, "D1", "")]
    site = br.idx_of("Site", F1)
    br.set("Site", site, "Calendar", "AllDays")
    assert planned(plan(br), node) == [("2026-11-11", 100.0, "2026-11-08", 0, "D1", "")]
    br.set("Site", site, "Calendar", "NoSuchCalendar")
    assert planned(plan(br), node) == [("2026-11-11", 100.0, "2026-11-08", 0, "D1", "")]
    # the incremental planner follows a Site edit and a Calendar edit
    ip = IncrementalPlanner(br, TODAY)
    ip.full()
    ip.apply_change("Site", site, "Calendar", "Workday")
    H.assert_plans_equal(ip.result(), plan(br, today=TODAY), label="Site.Calendar")
    assert planned(ip.result(), node)[0][2] == "2026-11-06"
    fri = br.idx_of("Calendar", "Workday-2026-11-06")
    ip.apply_change("Calendar", fri, "Workday", 0)     # Friday off: Thursday 11-05
    H.assert_plans_equal(ip.result(), plan(br, today=TODAY), label="Calendar edit")
    assert planned(ip.result(), node)[0][2] == "2026-11-05"


def test_working_day_offset_runs_off_the_calendar_into_calendar_days():
    from datetime import date
    from engine.passes.context import workdays_back
    cal = [date(2026, 11, 9), date(2026, 11, 10)]
    assert workdays_back(cal, date(2026, 11, 11), 2) == date(2026, 11, 9)
    assert workdays_back(cal, date(2026, 11, 11), 3) == date(2026, 11, 8)
    assert workdays_back([], date(2026, 11, 11), 3) == date(2026, 11, 8)


def test_time_phased_lead_time(H):
    """Lead 5; time-phased rows 10 from 10-01 and 2 from 11-01. The row is
    picked at receipt minus the source lead: 11-20 -> 11-15 -> 2 (release 11-18),
    10-20 -> 10-15 -> 10 (release 10-10)."""
    store, base = build(H, parts=[one(H, lead=5)],
                        demands=[H.mk_demand("D1", "A", 100.0, "2026-11-20"),
                                 H.mk_demand("D2", "A", 100.0, "2026-10-20")])
    node = "A@F1"
    t = store.table("SNPTimePhasedLeadTimeValue")
    t.append({"id": "T1", "PartName": "A", "Site": F1, "EffectiveDate": "2026-10-01", "LeadTime": 10})
    t.append({"id": "T2", "PartName": "A", "Site": F1, "EffectiveDate": "2026-11-01", "LeadTime": 2})
    assert [p[2] for p in planned(plan(base), node)] == ["2026-10-15", "2026-11-15"]
    br = base.branch("tp")
    br.set("GlobalSetting", br.idx_of("GlobalSetting", "default"), "use_time_phased_lead_time", "Y")
    assert [p[2] for p in planned(plan(br), node)] == ["2026-10-10", "2026-11-18"]
    ip = IncrementalPlanner(br, TODAY)
    ip.full()
    ip.apply_change("SNPTimePhasedLeadTimeValue", br.idx_of("SNPTimePhasedLeadTimeValue", "T2"), "LeadTime", 4)
    H.assert_plans_equal(ip.result(), plan(br, today=TODAY), label="time-phased edit")
    assert [p[2] for p in planned(ip.result(), node)] == ["2026-10-10", "2026-11-16"]


def test_max_planned_orders_last_order_swallows_the_rest(H):
    store, base = build(H, parts=[one(H)],
                        demands=[H.mk_demand("D1", "A", 100.0, "2026-11-10"),
                                 H.mk_demand("D2", "A", 50.0, "2026-11-15"),
                                 H.mk_demand("D3", "A", 70.0, "2026-11-20")])
    node = "A@F1"
    br = base.branch("cap")
    br.set("GlobalSetting", br.idx_of("GlobalSetting", "default"), "max_planned_orders", 2)
    res = plan(br)
    assert planned(res, node) == [("2026-11-10", 100.0, "2026-11-10", 0, "D1", ""),
                                  ("2026-11-15", 120.0, "2026-11-15", 0, "D2", "max_orders")]
    assert [(e["date"], e["qty"]) for e in res.nodes[node].events if e["kind"] == "planned"] == [
        ("2026-11-10", 100.0), ("2026-11-15", 120.0)]
    assert res.node_table(node, "week")[-1]["projected"] == 0.0


# =============================================================================
# 62.3 explode and sourcing
# =============================================================================

def test_bom_effectivity_rule_and_date_rule(H):
    """A -> C effective [11-01, 11-20). Orders released 10-28 (due 11-02) and
    11-22 (due 11-27). Never: both explode; Always/StartDate: neither;
    Always/DueDate: the 11-02 order only."""
    store, base = build(H, parts=[one(H, typ="Make", lead=5), one(H, "C")],
                        boms=[H.mk_bom("B1", "A", "C", qty_per=1.0)],
                        demands=[H.mk_demand("D1", "A", 100.0, "2026-11-02"),
                                 H.mk_demand("D2", "A", 100.0, "2026-11-27")])
    cell(store, "BillOfMaterial", "B1", "EffectiveInDate", "2026-11-01")
    cell(store, "BillOfMaterial", "B1", "EffectiveOutDate", "2026-11-20")
    assert demands(plan(base), "C@F1") == [("2026-10-28", 100.0, "PO:A@F1:0"),
                                           ("2026-11-22", 100.0, "PO:A@F1:1")]
    br = base.branch("eff")
    bt = br.idx_of("BOMType", "Normal")
    br.set("BOMType", bt, "effectivity_rule", "Always")
    assert demands(plan(br), "C@F1") == []
    br.set("BOMType", bt, "date_rule", "DueDate")
    assert demands(plan(br), "C@F1") == [("2026-10-28", 100.0, "PO:A@F1:0")]
    # a blank date is open-ended
    br.set("BillOfMaterial", br.idx_of("BillOfMaterial", "B1"), "EffectiveOutDate", None)
    assert demands(plan(br), "C@F1") == [("2026-10-28", 100.0, "PO:A@F1:0"),
                                         ("2026-11-22", 100.0, "PO:A@F1:1")]


def test_source_effectivity_picks_the_effective_lowest_priority(H):
    """PS1 (prio 1, lead 5) expired on 10-01, PS2 (prio 2, lead 20): N keeps
    PS1 (release 11-15), Y moves to PS2 (10-31); with PS2 expired too the part
    has no source and plans with lead 0. A Transfer whose row expired pushes
    nothing to the supplying site."""
    store, base = build(H, parts=[one(H, lead=5), one(H, "T", typ="Transfer", lead=2), one(H, "T", "F2", lead=0)],
                        sources=[H.mk_source("PS1", "A", "Buy", lead_time=5, priority=1),
                                 H.mk_source("PS2", "A", "Buy", lead_time=20, priority=2),
                                 H.mk_source("PS-T", "T", "Transfer", site=F1, source_site="F2", lead_time=2)],
                        demands=[H.mk_demand("D1", "A", 100.0, "2026-11-20"),
                                 H.mk_demand("D2", "T", 10.0, "2026-11-20")])
    cell(store, "PartSource", "PS1", "EffectiveOutDate", "2026-10-01")
    cell(store, "PartSource", "PS-T", "EffectiveOutDate", "2026-10-01")
    assert [p[2] for p in planned(plan(base), "A@F1")] == ["2026-11-15"]
    assert demands(plan(base), "T@F2") == [("2026-11-18", 10.0, "PO:T@F1:0")]
    br = base.branch("src")
    gs = br.idx_of("GlobalSetting", "default")
    br.set("GlobalSetting", gs, "source_effectivity", "Y")
    res = plan(br)
    assert [p[2] for p in planned(res, "A@F1")] == ["2026-10-31"]
    assert demands(res, "T@F2") == [], "expired transfer source pushes nothing"
    br.set("PartSource", br.idx_of("PartSource", "PS2"), "EffectiveInDate", "2027-01-01")
    assert [p[2] for p in planned(plan(br), "A@F1")] == ["2026-11-20"], "no effective source: lead 0"


def test_supply_type_and_status_ignore(H):
    store, base = build(H, parts=[one(H)],
                        demands=[H.mk_demand("D1", "A", 100.0, "2026-11-10")],
                        supplies=[H.mk_supply("R1", "A", 30.0, "2026-11-01", supply_type="PO"),
                                  H.mk_supply("R2", "A", 20.0, "2026-11-02", supply_type="WIP")])
    node = "A@F1"
    cell(store, "ScheduledReceipt", "R2", "Status", "Firm")
    store.table("SupplyStatus").append(registry.policy_row("SupplyStatus", "Firm"))
    assert simple(plan(base), node) == [("2026-11-10", 50.0)]
    br = base.branch("sup")
    br.set("SupplyType", br.idx_of("SupplyType", "WIP"), "processing_rule", "Ignore")
    res = plan(br)
    assert simple(res, node) == [("2026-11-10", 70.0)] and receipts(res, node) == [("2026-11-01", 30.0, "R1")]
    br.set("SupplyType", br.idx_of("SupplyType", "WIP"), "processing_rule", "Use")
    br.set("SupplyStatus", br.idx_of("SupplyStatus", "Firm"), "processing_rule", "Ignore")
    assert simple(plan(br), node) == [("2026-11-10", 70.0)]
    br.set("SupplyStatus", br.idx_of("SupplyStatus", "Open"), "processing_rule", "Ignore")
    assert simple(plan(br), node) == [("2026-11-10", 100.0)]


def test_supply_type_bucket_in_the_balance_view(H):
    """The Balance view buckets receipts by SupplyType.Bucket (auto = the v13
    rule) and leaves out what the engine leaves out."""
    import app as appmod

    store, base = build(H, parts=[one(H, "S1", typ="Make"), one(H, "J1", "TW", typ="Config")],
                        boms=[H.mk_bom("B1", "J1", "S1", parent_site="TW", bom_type="Planning", option_ratio=100.0)],
                        demands=[H.mk_demand("D1", "S1", 100.0, "2026-11-10")],
                        supplies=[H.mk_supply("R1", "S1", 30.0, "2026-11-01", supply_type="PO"),
                                  H.mk_supply("R2", "S1", 20.0, "2026-11-02", supply_type="FEJD")])
    store.table("SNPtoJDPtoCASDP").append({"id": "M1", "TM6": "T1", "SNP": "S1", "JDP": "J1", "CASDP": "J1"})

    def cell_of(sc):
        ip = IncrementalPlanner(sc, TODAY)
        ip.full()
        rows, _, _, _ = appmod._balance(sc, ip, "SNP", ["2026-11"])
        return rows[0]

    row = cell_of(base)
    c = row["cells"]["2026-11"]
    assert (c["sr"], c["fe_supply"], c["wip"], c["supply"]) == (30.0, 20.0, 0.0, 100.0)
    # the balance row shape is pinned (section 62.5); the fence and the
    # exception counts travel with the node endpoint instead
    assert "ptf_date" not in row and "exceptions" not in row
    br = base.branch("bucket")
    br.set("SupplyType", br.idx_of("SupplyType", "PO"), "bucket", "wip")
    c = cell_of(br)["cells"]["2026-11"]
    assert (c["sr"], c["fe_supply"], c["wip"]) == (0.0, 20.0, 30.0)
    br.set("SupplyType", br.idx_of("SupplyType", "FEJD"), "processing_rule", "Ignore")
    c = cell_of(br)["cells"]["2026-11"]
    assert (c["sr"], c["fe_supply"], c["wip"], c["planned"]) == (0.0, 0.0, 30.0, 70.0)


# =============================================================================
# defaults and the knob registry
# =============================================================================

def test_every_wave_1_knob_is_implemented_and_registered_on_its_column():
    from data import knobs
    from data.schema import SCHEMA
    wave1 = {k.name for k in knobs.KNOBS.values() if k.wave == 1 and k.status == "implemented"}
    for name in ("DemandType.ProcessingRule", "Part.BeforeForecastInterval", "Part.AfterForecastInterval",
                 "PartType.ForecastConsumptionOrder", "PartType.DTFRule", "Part.DemandTimeFence",
                 "OrderPriority.PlanningPriority", "PartType.CommitLevel", "PartType.ProcessingRule",
                 "OrderPolicy.OrderGenerationRule", "OrderPolicy.PTFRule", "PartSource.PlanningTimeFence",
                 "OrderPolicy.MinimumUsage", "OrderPolicy.MultipleUsage", "OrderPolicy.MaximumUsage",
                 "PartSource.MaximumQty", "OrderPolicy.LotSizeLastOrder", "OrderPolicy.DaysSupply",
                 "OrderPolicy.YieldUsage", "OrderPolicy.UseTimePhasedYield",
                 "SafetyStockPolicy.SafetyStockRule", "SafetyStockPolicy.SafetyStockQuantityRule",
                 "SafetyStockPolicy.SafetyStockDateRule", "Part.SafetyStockDays", "Part.SafetyStockPercent",
                 "Part.SafetyLeadTime", "PartType.UseSafetyLeadTime", "DemandType.SafetyLeadTimeRule",
                 "GlobalSetting.LeadTimeCalendar", "Site.Calendar", "GlobalSetting.UseTimePhasedLeadTime",
                 "GlobalSetting.MaxPlannedOrders", "BOMType.EffectivityRule", "BOMType.DateRule",
                 "GlobalSetting.SourceEffectivity", "SupplyType.ProcessingRule", "SupplyType.Bucket",
                 "SupplyStatus.ProcessingRule"):
        assert name in wave1, name
    for col in ("BeforeForecastInterval", "AfterForecastInterval", "DemandTimeFence", "SafetyStockDays",
                "SafetyStockPercent", "SafetyLeadTime"):
        assert col in SCHEMA["Part"]
    assert SCHEMA["Part"][-1] == "SafetyStockPolicy"
    assert {"MaximumQty", "PlanningTimeFence"} <= set(SCHEMA["PartSource"])
    assert "Calendar" in SCHEMA["Site"] and "SNPTimePhasedLeadTimeValue" in SCHEMA
    assert registry.CONTROL_SCHEMA["SupplyType"].index("bucket") > 0
    # section 63.6 (wave-1 review): "auto" is gone, the v13 rule is the per-type seed
    assert registry.ENUMS[("SupplyType", "bucket")] == ["sr", "fe_supply", "wip", "intransit"]


def test_synth_fills_the_wave_1_columns_neutrally(H):
    store = H.synth_store("small", seed=42)
    part, src = store.table("Part"), store.table("PartSource")
    for col in ("BeforeForecastInterval", "AfterForecastInterval", "DemandTimeFence",
                "SafetyStockDays", "SafetyStockPercent", "SafetyLeadTime"):
        assert set(part.cols[col]) == {0}, col
    assert set(src.cols["MaximumQty"]) == {0} and set(src.cols["PlanningTimeFence"]) == {0}
    assert set(store.table("Site").cols["Calendar"]) == {""}
    cal = store.table("Calendar")
    names = set(cal.cols["Name"])
    assert names == {"Default", "Workday"}
    wd = [(cal.cols["Date"][i], cal.cols["Workday"][i]) for i in range(cal.n) if cal.cols["Name"][i] == "Workday"]
    assert len(wd) == 400 and all((w == 0) == (H.iso_to_date(d).weekday() >= 5) for d, w in wd)
    assert store.table("SNPTimePhasedLeadTimeValue").n == 0


@pytest.mark.parametrize("preset", ["small"])
def test_defaults_reproduce_the_pre_wave_plan_on_synth(H, preset):
    """Every wave-1 knob at its default: the plan has no exceptions, no fence,
    constant safety targets, and the PlannedOrder rows carry the new columns."""
    store = H.synth_store(preset, seed=42)
    registry.seed_control(store)
    base = H.base_scenario(store)
    res = plan(base, today=TODAY)
    assert all(not (p.get("exception") or "") for nr in res.nodes.values() for p in nr.planned)
    assert all(nr.fence is None for nr in res.nodes.values())
    for nr in res.nodes.values():
        if nr.safety:
            assert len(set(nr.safety.values())) == 1
    rows, total, cols = materialize(base, IncrementalPlanner(base, TODAY), "PlannedOrder", limit=5)
    assert cols[-2:] == ["exception", "safety_target"] and total == res.summary()["planned"]


# =============================================================================
# review findings on wave 1 (section 62.7): regression tests
# =============================================================================

def test_source_effectivity_follows_each_orders_due_date(H):
    """PS1 (prio 1, lead 5, yield 1) expires on 12-01; PS2 (prio 2, lead 20,
    yield .5) is open. A has orders due 11-10 and 2027-01-15; A -> C x1.
    N: both orders use PS1 (releases 11-05 / 01-10, C gets 100 / 100).
    Y: the November order keeps PS1, the January order is sourced from PS2
    (release 12-26, C gets 200 for it). A Transfer row that opens on 12-01
    carries the T order due 01-20 to F2 but not the one due 11-10."""
    store, base = build(
        H, parts=[one(H, typ="Make", lead=5), one(H, "C"), one(H, "T", typ="Transfer", lead=2),
                  one(H, "T", "F2")],
        boms=[H.mk_bom("B1", "A", "C", qty_per=1.0)],
        sources=[H.mk_source("PS1", "A", "Buy", lead_time=5, priority=1),
                 H.mk_source("PS2", "A", "Buy", lead_time=20, priority=2, yld=0.5),
                 H.mk_source("PS-T", "T", "Transfer", site=F1, source_site="F2", lead_time=2)],
        demands=[H.mk_demand("D1", "A", 100.0, "2026-11-10"), H.mk_demand("D2", "A", 100.0, "2027-01-15"),
                 H.mk_demand("D3", "T", 10.0, "2026-11-10"), H.mk_demand("D4", "T", 10.0, "2027-01-20")])
    cell(store, "PartSource", "PS1", "EffectiveOutDate", "2026-12-01")
    cell(store, "PartSource", "PS-T", "EffectiveInDate", "2026-12-01")
    res = plan(base)
    assert [p[2] for p in planned(res, "A@F1")] == ["2026-11-05", "2027-01-10"], "N: dates ignored"
    assert demands(res, "C@F1") == [("2026-11-05", 100.0, "PO:A@F1:0"), ("2027-01-10", 100.0, "PO:A@F1:1")]
    assert demands(res, "T@F2") == [("2026-11-08", 10.0, "PO:T@F1:0"), ("2027-01-18", 10.0, "PO:T@F1:1")]
    br = base.branch("dated")
    br.set("GlobalSetting", br.idx_of("GlobalSetting", "default"), "source_effectivity", "Y")
    res = plan(br)
    assert planned(res, "A@F1") == [("2026-11-10", 100.0, "2026-11-05", 0, "D1", ""),
                                    ("2027-01-15", 100.0, "2026-12-26", 0, "D2", "")]
    assert demands(res, "C@F1") == [("2026-11-05", 100.0, "PO:A@F1:0"), ("2026-12-26", 200.0, "PO:A@F1:1")]
    # T has no source effective today: the November order plans with lead 0,
    # the January one with the Transfer row's lead 2, and only it reaches F2
    assert [p[2] for p in planned(res, "T@F1")] == ["2026-11-10", "2027-01-18"]
    assert demands(res, "T@F2") == [("2027-01-18", 10.0, "PO:T@F1:1")]
    # the incremental planner follows the effectivity edits (node-local reads)
    ip = IncrementalPlanner(br, TODAY)
    ip.full()
    ip.apply_change("PartSource", br.idx_of("PartSource", "PS1"), "EffectiveOutDate", "2027-02-01")
    H.assert_plans_equal(ip.result(), plan(br, today=TODAY), label="PS1 reopened")
    assert [p[2] for p in planned(ip.result(), "A@F1")] == ["2026-11-05", "2027-01-10"]
    assert demands(ip.result(), "C@F1") == [("2026-11-05", 100.0, "PO:A@F1:0"), ("2027-01-10", 100.0, "PO:A@F1:1")]
    ip.apply_change("PartSource", br.idx_of("PartSource", "PS-T"), "EffectiveInDate", None)
    H.assert_plans_equal(ip.result(), plan(br, today=TODAY), label="transfer reopened")
    assert demands(ip.result(), "T@F2") == [("2026-11-08", 10.0, "PO:T@F1:0"), ("2027-01-18", 10.0, "PO:T@F1:1")]


@pytest.fixture(scope="module")
def api(tmp_path_factory):
    """An administrator TestClient on an isolated engine with the small preset
    loaded. Every state path (users, secret, workbooks, control, the SQLite
    DB) is redirected to a temp directory exactly like tests/test_api_v7.py::env,
    so nothing under data/ is read or written and no port is bound."""
    import app as appmod
    import auth
    import persist
    from fastapi.testclient import TestClient

    d = tmp_path_factory.mktemp("wave1_api")
    mp = pytest.MonkeyPatch()
    mp.setattr(auth, "USERS_FILE", d / "users.json")
    mp.setattr(auth, "SECRET_FILE", d / ".secret")
    mp.setattr(appmod, "WORKBOOK_FILE", d / "workbooks.json")
    mp.setattr(appmod, "CONTROL_FILE", d / "control.json")
    mp.setattr(appmod, "WB", {"workbooks": {}, "worksheets": {}})
    mp.setattr(appmod, "_wb_seq", {"wb": 0, "ws": 0})
    mp.setattr(appmod, "_wb_state", {"ready": False})
    mp.setattr(persist, "DB_PATH", d / "deltasim.db")
    mp.setattr(appmod, "ST", appmod.State())
    mp.setenv("DELTASIM_AUTOLOAD", "0")
    auth._cache.clear()
    auth._secret_cache.clear()
    c = TestClient(appmod.app)
    r = c.post("/api/login", json={"username": "admin", "password": "admin123"})
    assert r.status_code == 200, r.text
    r = c.post("/api/load", json={"preset": "small"})
    assert r.status_code == 200, r.text
    c.appmod = appmod
    yield c
    mp.undo()


def _api_key(client, table):
    t = client.get(f"/api/table/{table}", params={"sid": "s0", "limit": 1}).json()
    return str(t["rows"][0][t["columns"].index(t["key"])])


def _api_cell(client, table, key, col, sid):
    t = client.get(f"/api/table/{table}", params={"sid": sid, "q": key, "limit": 50}).json()
    ki, ci = t["columns"].index(t["key"]), t["columns"].index(col)
    return next(row[ci] for row in t["rows"] if str(row[ki]) == key)


# the wave-1 int knobs with their registered upper bound, and the number knobs
WAVE1_INT_COLS = (("Part", "BeforeForecastInterval", 12), ("Part", "AfterForecastInterval", 12),
                  ("Part", "DemandTimeFence", 3650), ("Part", "SafetyStockDays", 3650),
                  ("Part", "SafetyLeadTime", 3650), ("PartSource", "PlanningTimeFence", 3650))
WAVE1_NUM_COLS = (("Part", "SafetyStockPercent"), ("PartSource", "MaximumQty"))


def test_change_route_rejects_junk_on_the_wave_1_input_columns(api):
    """Section 62.7: /change and /changes validate the wave-1 columns by their
    registry kind -- nothing non-numeric, fractional, negative or out of range
    reaches the overlay or the change log; valid values land as whole numbers."""
    sid = api.post("/api/scenario", json={"name": "wave-1 guard"}).json()["sid"]
    keys = {"Part": _api_key(api, "Part"), "PartSource": _api_key(api, "PartSource")}
    before = {(t, c): _api_cell(api, t, keys[t], c, sid) for t, c, _ in WAVE1_INT_COLS}
    before.update({(t, c): _api_cell(api, t, keys[t], c, sid) for t, c in WAVE1_NUM_COLS})

    def change(table, col, value):
        return api.post(f"/api/scenario/{sid}/change",
                        json={"table": table, "key": keys[table], "col": col, "value": value})

    for table, col, hi in WAVE1_INT_COLS:
        for bad in ("abc", "", None, "30 days", 2.5, -5, hi + 1, True, "nan"):
            r = change(table, col, bad)
            assert r.status_code == 400, (table, col, bad, r.text)
        assert "number" in change(table, col, "abc").json()["detail"]
        assert "whole number" in change(table, col, 2.5).json()["detail"]
    for table, col in WAVE1_NUM_COLS:
        for bad in ("abc", "", None, "30 days", "nan", "inf", True):
            r = change(table, col, bad)
            assert r.status_code == 400, (table, col, bad, r.text)
    # nothing reached the overlay or the log, every cell still reads as before
    rec = api.get(f"/api/scenario/{sid}").json()
    assert rec["delta_cells"] == 0 and rec["changes"] == 0
    assert api.get(f"/api/scenario/{sid}/changes").json()["changes"] == []
    for (table, col), v in before.items():
        assert _api_cell(api, table, keys[table], col, sid) == v, (table, col)
    # valid values land; int knobs are stored as whole numbers
    r = change("Part", "DemandTimeFence", "30")
    assert r.status_code == 200 and r.json()["after"] == 30, r.text
    r = change("Part", "BeforeForecastInterval", 12.0)
    assert r.status_code == 200 and r.json()["after"] == 12
    r = change("PartSource", "MaximumQty", "12.5")
    assert r.status_code == 200 and r.json()["after"] == 12.5
    assert _api_cell(api, "Part", keys["Part"], "DemandTimeFence", sid) == 30
    assert len(api.get(f"/api/scenario/{sid}/changes").json()["changes"]) == 3
    # the batch route shares the guard: one failure never blocks the rest
    r = api.post(f"/api/scenario/{sid}/changes", json={"changes": [
        {"table": "Part", "key": keys["Part"], "col": "SafetyStockDays", "value": "abc"},
        {"table": "PartSource", "key": keys["PartSource"], "col": "PlanningTimeFence", "value": -1},
        {"table": "PartSource", "key": keys["PartSource"], "col": "MaximumQty", "value": "x"},
        {"table": "Part", "key": keys["Part"], "col": "SafetyLeadTime", "value": 4}]}).json()
    assert r["applied"] == 1 and [f["i"] for f in r["failed"]] == [0, 1, 2], r
    assert _api_cell(api, "Part", keys["Part"], "SafetyLeadTime", sid) == 4
    # the other registry kinds on input tables follow the same rule: Priority
    # is a whole number in 1..99, Type one of the enum's values (any case)
    assert change("PartSource", "Priority", 0).status_code == 400
    assert change("PartSource", "Priority", 2.5).status_code == 400
    assert change("PartSource", "Type", "xfer").status_code == 400
    r = change("PartSource", "Type", "buy")
    assert r.status_code == 200 and r.json()["after"] == "Buy"
    api.delete(f"/api/scenario/{sid}")


def test_validate_value_guards_the_time_phased_lead_time_column():
    """SNPTimePhasedLeadTimeValue.LeadTime is not a registry knob, so the
    route's validator carries it as a whole-number column of its own; the
    v13 message for plain numeric columns is unchanged."""
    from fastapi import HTTPException
    import app as appmod

    vv = appmod.validate_value
    for bad in ("abc", "", None, "30 days", 12.5, -1, 3651, True, "nan"):
        with pytest.raises(HTTPException) as e:
            vv("LeadTime", bad, table="SNPTimePhasedLeadTimeValue")
        assert e.value.status_code == 400, bad
    assert vv("LeadTime", "7", table="SNPTimePhasedLeadTimeValue") == 7
    assert vv("LeadTime", 7.0, table="SNPTimePhasedLeadTimeValue") == 7
    with pytest.raises(HTTPException) as e:
        vv("SafetyStock", "abc", table="Part")
    assert "must be a number (got 'abc')" in str(e.value.detail)
    assert vv("SafetyStock", "12", table="Part") == 12.0
    assert vv("SafetyStock", "12") == 12.0, "without a table the v13 path is untouched"
