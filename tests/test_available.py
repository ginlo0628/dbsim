# -*- coding: utf-8 -*-
"""Section 78: the bottom-up availability pass (Maestro's CTP after netting),
owner-filtered full-level pegging and the Transfer source rule.

Two hand-checked networks:
  * the vendor guide's own example (Data Model and Analytics Guide, chapter
    18): AAA <- 4 BBB + 2 CCC, lead 1; BBB has a receipt on time, CCC only a
    late receipt and no orders allowed -> AAA available one day after CCC,
    gating part CCC, late supply on CCC and on AAA;
  * the "four capabilities" slide case: FP <- AS (10 d) <- CoW (14 d) <- 8 HBM,
    FP lead 5; HBM 3,000 on hand and new HBM only from the fence date; A 400
    (priority 1) and B 600 (priority 2) due 12-20 -> A 375 on time + 25 late,
    B 600 late, both gated by HBM; pegging 3,000 + 200 for A, 4,800 for B.
"""
import os

import pytest
import sys
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ["DELTASIM_AUTOLOAD"] = "0"

from data import registry  # noqa: E402
from engine import available  # noqa: E402
from engine.calc_tables import COLUMNS, materialize  # noqa: E402
from engine.incremental import IncrementalPlanner  # noqa: E402
from engine.mrp import TODAY, plan  # noqa: E402

F1 = "F1"


def _days(iso):
    return (date.fromisoformat(iso) - date.fromisoformat(TODAY)).days


def build(H, **kw):
    store, base = H.build_scn(**kw)
    t = store.table("Part")
    for i in range(t.n):
        t.set(i, "SafetyStockPolicy", "Default")
        t.set(i, "MultiLevelSearchRule", "Default")
    registry.seed_control(store)
    return store, base


def ctl(sc, table, value, col, v):
    idx = sc.idx_of(table, str(value))
    if idx is None:
        idx = sc.insert(table, registry.policy_row(table, value))
    sc.set(table, idx, col, v)


def src_set(store, part, col, v, site=F1):
    t = store.table("PartSource")
    for i in range(t.n):
        if t.get(i, "PartName") == part and t.get(i, "Site") == site:
            t.set(i, col, v)


def onhand(store, part, qty, site=F1):
    store.table("OnHand").append({"id": f"OH-{part}", "PartName": part, "Site": site, "Type": "Available",
                                  "Location": "MAIN", "Quantity": float(qty)})


def receipt(store, rid, part, qty, due, site=F1):
    store.table("ScheduledReceipt").append({"id": rid, "Id": rid, "Line": "1", "Site": site, "Type": "PO",
                                            "PartName": part, "Status": "Open", "Supplier": "X",
                                            "StartDate": due, "DueDate": due, "Quantity": float(qty)})


def order(store, did, part, qty, due, prio, site=F1):
    store.table("IndependentDemand").append({"id": did, "Id": did, "Line": "1", "Site": site, "PartName": part,
                                             "Customer": did, "OrderType": "Order", "OrderPriority": prio,
                                             "DueDate": due, "RequestDate": due, "Quantity": float(qty),
                                             "Status": "Open"})


def incremental(store, parts=None, rule="On"):
    """Part.IncrementalRule (section 79.3): On lets an order be available in pieces."""
    t = store.table("Part")
    for i in range(t.n):
        if parts is None or t.get(i, "part") in parts:
            t.set(i, "IncrementalRule", rule)


# ============================================================================ guide example

def _guide(H):
    store, base = build(H, parts=[H.mk_part("AAA", F1, type="Make", lead_time=1),
                                  H.mk_part("BBB", F1, type="Make", lead_time=1),
                                  H.mk_part("CCC", F1, type="Buy", lead_time=1),
                                  H.mk_part("DDD", F1, type="Buy", lead_time=1)],
                        boms=[H.mk_bom("B1", "AAA", "BBB", qty_per=4.0), H.mk_bom("B2", "AAA", "CCC", qty_per=2.0),
                              H.mk_bom("B3", "BBB", "DDD", qty_per=4.0)])
    receipt(store, "SR-BBB", "BBB", 400, "2026-11-08")
    receipt(store, "SR-CCC", "CCC", 250, "2026-11-21")
    order(store, "D-AAA", "AAA", 100, "2026-11-10", 1)
    ctl(base, "OrderPolicy", "NoOrd", "order_generation_rule", "NoOrders")
    src_set(store, "CCC", "OrderPolicy", "NoOrd")
    return store, base


def test_guide_example_available_date_gating_part_and_late_supply(H):
    store, base = _guide(H)
    res = plan(base, today=TODAY)
    av = available.compute(base, res, TODAY)
    t = av.tops["D-AAA"]
    # CCC arrives 11-21, AAA one day of lead later
    assert t["available_date"] == "2026-11-22" and t["on_time_qty"] == 0.0 and t["late_days"] == 12
    assert t["gating_part"] == "CCC" and t["gating_reason"] == "receipt"
    late = available.late_supply(av, ["D-AAA"])
    got = sorted((r["node"], r["need_date"], r["available_date"], r["qty"]) for r in late)
    assert ("AAA@F1", "2026-11-10", "2026-11-22", 100.0) in got
    assert ("CCC@F1", "2026-11-09", "2026-11-21", 200.0) in got
    assert all(r["node"] != "BBB@F1" for r in late), "BBB's receipt is on time"
    # the excess 50 CCC served nobody
    peg = available.consumed_for_demand(av, ["D-AAA"])
    assert round(sum(r["qty"] for r in peg if r["node"] == "CCC@F1"), 6) == 200.0
    assert round(sum(r["qty"] for r in peg if r["node"] == "BBB@F1"), 6) == 400.0


# ============================================================================ slide case

def _slide(H, fence_iso="2027-01-10", rule="All"):
    store, base = build(H, parts=[H.mk_part("FP", F1, type="Make", lead_time=5),
                                  H.mk_part("AS", F1, type="Make", lead_time=10),
                                  H.mk_part("COW", F1, type="Make", lead_time=14),
                                  H.mk_part("HBM", F1, type="Buy", lead_time=0),
                                  H.mk_part("RW", F1, type="Buy", lead_time=0)],
                        boms=[H.mk_bom("B1", "FP", "AS"), H.mk_bom("B2", "AS", "COW"),
                              H.mk_bom("B3", "COW", "HBM", qty_per=8.0), H.mk_bom("B4", "COW", "RW")])
    onhand(store, "HBM", 3000)
    incremental(store)
    ctl(base, "OrderPolicy", "Frz", "order_generation_rule", "AfterPTF")
    src_set(store, "HBM", "OrderPolicy", "Frz")
    src_set(store, "HBM", "PlanningTimeFence", _days(fence_iso))
    ctl(base, "OrderPriority", "Hi", "planning_priority", 1)
    ctl(base, "OrderPriority", "Lo", "planning_priority", 2)
    order(store, "A", "FP", 400, "2026-12-20", "Hi")
    order(store, "B", "FP", 600, "2026-12-20", "Lo")
    return store, base


def test_slide_case_splits_the_order_by_component_availability_and_priority(H):
    store, base = _slide(H)
    res = plan(base, today=TODAY)
    # netting: backward dates 12-15 / 12-05 / 11-21, the HBM gap frozen to 01-10
    assert [p["release_date"] for p in res.nodes["FP@F1"].planned] == ["2026-12-15"]
    assert [p["release_date"] for p in res.nodes["COW@F1"].planned] == ["2026-11-21"]
    hbm = res.nodes["HBM@F1"].planned
    assert [(p["receipt_date"], p["qty"], p["late_days"], p["exception"]) for p in hbm] == \
        [("2027-01-10", 5000.0, 50, "frozen")]
    av = available.compute(base, res, TODAY)
    a, b = av.tops["A"], av.tops["B"]
    assert (a["on_time_qty"], a["late_qty"], a["available_date"]) == (375.0, 25.0, "2027-02-08")
    assert a["segments"] == [{"date": "2026-12-20", "qty": 375.0}, {"date": "2027-02-08", "qty": 25.0}]
    assert (b["on_time_qty"], b["late_qty"], b["available_date"]) == (0.0, 600.0, "2027-02-08")
    assert a["gating_part"] == b["gating_part"] == "HBM" and a["gating_reason"] == "fence"
    assert a["late_days"] == b["late_days"] == 50
    # the order's segments level by level (forward dates of the slide)
    segs = lambda n: [(s.avail, s.qty) for s in av.supplies[(n, res.nodes[n].planned[0]["ref"])].segs]  # noqa: E731
    assert segs("COW@F1") == [("2026-12-05", 375.0), ("2027-01-24", 625.0)]
    assert segs("AS@F1") == [("2026-12-15", 375.0), ("2027-02-03", 625.0)]
    assert segs("FP@F1") == [("2026-12-20", 375.0), ("2027-02-08", 625.0)]
    # pegging down from each demand (owner = IndependentDemand)
    hbm_ref = hbm[0]["ref"]
    peg = available.consumed_for_demand(av, ["A", "B"])
    at_hbm = {(r["demand"], r["supply"]): r["qty"] for r in peg if r["node"] == "HBM@F1"}
    assert at_hbm == {("A", "OH:HBM@F1"): 3000.0, ("A", hbm_ref): 200.0, ("B", hbm_ref): 4800.0}
    # and up from the late HBM order (owner = the part): 25 of A, 600 of B
    up = available.where_consumed(av, "HBM@F1", hbm_ref)
    assert sorted((r["demand"], r["qty"]) for r in up) == [("A", 25.0), ("B", 600.0)]
    # the plan never moves
    H.assert_plans_equal(plan(base, today=TODAY), res, label="availability does not plan")


def test_slide_simulations_move_the_late_625(H):
    for fence, avail, late in (("2026-12-01", "2026-12-30", 10), ("2026-12-20", "2027-01-18", 29)):
        store, base = _slide(H, fence)
        res = plan(base, today=TODAY)
        av = available.compute(base, res, TODAY)
        assert av.tops["A"]["on_time_qty"] == 375.0
        assert av.tops["A"]["available_date"] == av.tops["B"]["available_date"] == avail, fence
        assert av.tops["B"]["late_days"] == late


def test_tables_need_an_owner_and_follow_the_plan(H):
    store, base = _slide(H)
    ip = IncrementalPlanner(base, TODAY)
    rows, total, cols = materialize(base, ip, "CTPDemand", limit=None)
    assert cols == COLUMNS["CTPDemand"] and total == 2
    rows, total, cols = materialize(base, ip, "WhereConsumedForDemand", limit=None, owner="A")
    assert total > 0 and all(r[0] == "A" for r in rows)
    rows, total, _ = materialize(base, ip, "WhereConsumedForDemand", limit=None)
    assert total == 0, "no owner -> nothing computed"
    rows, total, _ = materialize(base, ip, "LateSupply", limit=None, owner="B")
    assert total > 0 and {r[COLUMNS["LateSupply"].index("node")] for r in rows} >= {"HBM@F1", "FP@F1"}
    rows, total, _ = materialize(base, ip, "WhereConsumed", limit=None, owner="HBM@F1")
    assert total == 3


# ============================================================================ 78.1 transfer source rule

def test_transfer_source_rule_primary_feeds_one_site(H):
    store, base = build(H, parts=[H.mk_part("P", "DC", type="Buy"), H.mk_part("P", "S1", type="Buy"),
                                  H.mk_part("P", "S2", type="Buy")],
                        sources=[H.mk_source("T1", "P", "Transfer", site="DC", source_site="S1", priority=1),
                                 H.mk_source("T2", "P", "Transfer", site="DC", source_site="S2", priority=2)])
    order(store, "D1", "P", 100, "2026-11-20", 1, site="DC")
    res = plan(base, today=TODAY)
    demand = lambda n: round(sum(e["qty"] for e in res.nodes[n].events if e["kind"] == "demand"), 6)  # noqa: E731
    assert demand("P@S1") == 100.0 and demand("P@S2") == 100.0, "All (default): every Transfer row"
    ctl(base, "GlobalSetting", "default", "transfer_source_rule", "Primary")
    res = plan(base, today=TODAY)
    demand = lambda n: round(sum(e["qty"] for e in res.nodes[n].events if e["kind"] == "demand"), 6)  # noqa: E731
    assert demand("P@S1") == 100.0 and demand("P@S2") == 0.0


# ============================================================================ section 79

def constraint(store, name, typ, rate, nodes, site=F1, date_="2026-10-01"):
    store.table("Constraint").append({"id": f"C-{name}", "Name": name, "Site": site, "Type": typ, "Calendar": ""})
    store.table("ConstraintAvailable").append({"id": f"CA-{name}", "ConstraintName": name, "Site": site,
                                               "Date": date_, "Rate": rate})
    for n in nodes:
        store.table("SourceConstraint").append({"id": f"SC-{name}-{n}", "PartName": n, "Site": site,
                                                "ConstraintName": name, "ConstraintSite": site,
                                                "ConstraintFactor": 1.0, "FixedConstraintFactor": 0.0})
    registry.seed_control(store)


def receipt_st(store, rid, part, qty, due, status):
    store.table("ScheduledReceipt").append({"id": rid, "Id": rid, "Line": "1", "Site": F1, "Type": "PO",
                                            "PartName": part, "Status": status, "Supplier": "X",
                                            "StartDate": due, "DueDate": due, "Quantity": float(qty)})


def _segs(t):
    return [(s["date"], s["qty"]) for s in t["segments"]]


def _resched_net(H, rule):
    store, base = build(H, parts=[H.mk_part("RS", F1, type="Buy", lead_time=5)])
    receipt_st(store, "SR-A", "RS", 100, "2026-12-01", "Resch")      # late for D1
    receipt_st(store, "SR-C", "RS", 50, "2026-12-10", "Resch")       # nothing needs it
    order(store, "D1", "RS", 100, "2026-11-20", 1)
    registry.seed_control(store)
    ctl(base, "SupplyStatus", "Resch", "reschedule_rule", rule)
    return store, base


def test_reschedulable_receipt_is_netted_where_needed_and_available_on_its_resched_date(H):
    # Scheduled: the receipts count on their due dates, D1 needs a planned order
    _s, base = _resched_net(H, "Scheduled")
    res = plan(base, today=TODAY)
    assert [p["qty"] for p in res.nodes["RS@F1"].planned] == [100.0] and res.nodes["RS@F1"].resched == []
    # Reschedulable: SR-A is pulled in to 11-20 (no order), SR-C is no supply
    _s, base = _resched_net(H, "Reschedulable")
    res = plan(base, today=TODAY)
    nr = res.nodes["RS@F1"]
    assert nr.planned == []
    assert [(e["date"], e["qty"]) for e in nr.events if e["kind"] == "receipt"] == [("2026-11-20", 100.0)]
    av = available.compute(base, res, TODAY)
    assert (av.tops["D1"]["available_date"], av.tops["D1"]["on_time_qty"]) == ("2026-11-20", 100.0)
    ip = IncrementalPlanner(base, TODAY)
    ip.full()
    rows, total, cols = materialize(base, ip, "RescheduleRecommendation", limit=10)
    assert cols == COLUMNS["RescheduleRecommendation"] and total == 2
    got = {r[0]: dict(zip(cols, r)) for r in rows}
    assert (got["SR-A"]["recommended_date"], got["SR-A"]["resched_date"]) == ("2026-11-20", "2026-11-20")
    assert (got["SR-C"]["recommended_date"], got["SR-C"]["resched_date"]) == (None, None)
    # RecommendOnly: netted on 11-20 as well, but available only on its due date
    _s, base = _resched_net(H, "RecommendOnly")
    res = plan(base, today=TODAY)
    assert res.nodes["RS@F1"].planned == []
    t = available.compute(base, res, TODAY).tops["D1"]
    assert (t["available_date"], t["on_time_qty"], t["gating_reason"]) == ("2026-12-01", 0, "receipt")


def test_incremental_rule_off_keeps_an_order_whole(H):
    store, base = _slide(H)
    br = base.branch("off")
    for n in ("FP@F1", "AS@F1", "COW@F1"):
        br.set("Part", br.idx_of("Part", n), "IncrementalRule", "Off")
    av = available.compute(br, plan(br, today=TODAY), TODAY)
    a, b = av.tops["A"], av.tops["B"]
    # the CoW order waits for its last HBM: nothing of A is on time any more
    assert (a["on_time_qty"], a["available_date"]) == (0, "2027-02-08")
    assert _segs(a) == [("2027-02-08", 400.0)] and b["available_date"] == "2027-02-08"
    br.discard()


def test_constrained_capacity_is_scheduled_inside_the_availability_pass(H):
    store, base = _slide(H, fence_iso="2026-12-01")
    constraint(store, "CW", "CoWLine", 250.0 / 7, ["COW"])            # 250 CoW a week
    av = available.compute(base, plan(base, today=TODAY), TODAY)
    assert (av.tops["A"]["on_time_qty"], av.tops["A"]["available_date"]) == (375.0, "2026-12-30")
    assert av.capacity == {}, "an Unconstrained type uses no capacity"
    br = base.branch("constrained")
    ctl(br, "ConstraintType", "CoWLine", "processing_rule", "Constrained")
    res = plan(br, today=TODAY)
    av = available.compute(br, res, TODAY)
    a, b = av.tops["A"], av.tops["B"]
    # the order starts 11-21: 250 in its week, 125 the next (HBM on hand), the
    # 625 the fence date frees from 12-01 on, 250 / 250 / 125; A (priority 1)
    # gets the earliest pieces
    assert _segs(a) == [("2026-12-20", 250.0), ("2026-12-22", 125.0), ("2026-12-30", 25.0)]
    assert _segs(b) == [("2026-12-30", 225.0), ("2027-01-05", 250.0), ("2027-01-12", 125.0)]
    assert (b["gating_part"], b["gating_reason"], b["gating_constraint"]) == ("COW", "capacity", "CW@F1")
    assert (a["gating_part"], a["gating_reason"]) == ("HBM", "fence")
    ip = IncrementalPlanner(br, TODAY)
    ip.full()
    rows, total, cols = materialize(br, ip, "CTPCapacity", limit=20)
    assert cols == COLUMNS["CTPCapacity"]
    assert [(r[1], r[3]) for r in rows] == [("2026-11-16", 250.0), ("2026-11-23", 125.0), ("2026-11-30", 250.0),
                                            ("2026-12-07", 250.0), ("2026-12-14", 125.0)]
    assert all(abs(r[2] - 250.0) < 1e-6 for r in rows)
    po = {r[0]: dict(zip(COLUMNS["CTPPlannedOrder"], r)) for r in materialize(br, ip, "CTPPlannedOrder")[0]}
    assert po["PO:COW@F1:0"]["gating_constraint"] == "CW@F1"
    br.discard()


def _share_net(H, atype, short=False):
    store, base = build(H, parts=[H.mk_part("FS", F1, type="Buy", lead_time=5)])
    onhand(store, "FS", 100)
    receipt(store, "SR-F", "FS", 100, "2026-11-25" if short else "2026-11-11")
    ctl(base, "OrderPolicy", "NoOrd", "order_generation_rule", "NoOrders")
    src_set(store, "FS", "OrderPolicy", "NoOrd")
    ctl(base, "OrderPriority", "Fs", "planning_priority", 1)
    ctl(base, "OrderPriority", "Fs", "allocation_type", atype)
    order(store, "X", "FS", 150 if short else 100, "2026-11-10" if short else "2026-11-13", "Fs")
    order(store, "Y", "FS", 50 if short else 100, "2026-11-12" if short else "2026-11-13", "Fs")
    ctl(base, "PartType", base.get("Part", base.idx_of("Part", "FS@F1"), "Type"), "supply_share_rule", "Use")
    return store, base


def test_fair_share_spreads_each_supply_over_the_demands_of_one_priority(H):
    # the week has enough (stock + a receipt on 11-11): the netting cuts
    # nothing, and first come first served gives one demand each supply
    _s, base = _share_net(H, "FirstComeFirstServed")
    av = available.compute(base, plan(base, today=TODAY), TODAY)
    assert sorted([_segs(av.tops["X"]), _segs(av.tops["Y"])]) == [[(TODAY, 100.0)], [("2026-11-11", 100.0)]]
    # FairShare / EqualShare: both get half of the stock and half of the receipt
    for at in ("FairShare", "EqualShare"):
        _s, base = _share_net(H, at)
        av = available.compute(base, plan(base, today=TODAY), TODAY)
        for r in ("X", "Y"):
            assert _segs(av.tops[r]) == [(TODAY, 50.0), ("2026-11-11", 50.0)], (at, r)


def test_demand_the_netting_left_unmet_still_receives_late_supply(H):
    # short week: the allocation pass cuts X 150 / Y 50 to the stock (75 / 25,
    # the rest unmet); the 11-25 receipt still reaches the unmet units late
    _s, base = _share_net(H, "FairShare", short=True)
    res = plan(base, today=TODAY)
    assert sum(e["qty"] for e in res.nodes["FS@F1"].events if e["kind"] == "unmet") == 100.0
    av = available.compute(base, res, TODAY)
    assert _segs(av.tops["X"]) == [(TODAY, 75.0), ("2026-11-25", 75.0)]
    assert _segs(av.tops["Y"]) == [(TODAY, 25.0), ("2026-11-25", 25.0)]


def test_ctp_quote_returns_the_availability_answer(H):
    from engine.passes.promise import ctp

    store, base = _slide(H)
    q = ctp(base, "FP", F1, 100.0, "2026-12-20", today=TODAY)
    assert "ctp" not in q
    q = ctp(base, "FP", F1, 100.0, "2026-12-20", today=TODAY, forward=True)
    f = q["ctp"]
    assert f["gating_part"] == "HBM" and f["available_date"] > "2026-12-20"
    assert round(sum(s["qty"] for s in f["segments"]), 6) == 100.0


# ---------------------------------------------------------------- 79.5 API

@pytest.fixture(scope="module")
def api(tmp_path_factory):
    """An administrator TestClient on an isolated engine with the small preset
    (state paths redirected like tests/test_wave3.py::api)."""
    import app as appmod
    import auth
    import persist
    from fastapi.testclient import TestClient

    d = tmp_path_factory.mktemp("avail_api")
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
    assert c.post("/api/login", json={"username": "admin", "password": "admin123"}).status_code == 200
    assert c.post("/api/load", json={"preset": "small"}).status_code == 200
    yield c, appmod
    mp.undo()


def _plan_rows(res):
    return sorted((n, p["ref"], p["qty"], str(p["receipt_date"])) for n, nr in res.nodes.items() for p in nr.planned)


def test_a_parent_edit_replans_every_scenario_below_it(api):
    c, appmod = api
    p = c.post("/api/scenario", json={"name": "parent", "parent": "s0"}).json()["sid"]
    k = c.post("/api/scenario", json={"name": "child", "parent": p}).json()["sid"]
    g = c.post("/api/scenario", json={"name": "grandchild", "parent": k}).json()["sid"]
    ip = appmod.ST.planner(p)
    node = next(n for n, nr in sorted(ip.res.nodes.items()) if nr.planned)
    before = _plan_rows(appmod.ST.planner(k).res)

    def fresh(sid):
        f = IncrementalPlanner(appmod.ST.sc(sid), TODAY)
        f.full()
        return _plan_rows(f.res)

    # an input cell on the parent
    r = c.post(f"/api/scenario/{p}/change", json={"table": "Part", "key": node, "col": "SafetyStock",
                                                 "value": 1e6})
    assert r.status_code == 200, r.text
    assert {x["sid"] for x in r.json()["propagated"]} == {k, g}
    assert _plan_rows(appmod.ST.planner(k).res) != before
    for sid in (k, g):
        assert _plan_rows(appmod.ST.planner(sid).res) == fresh(sid), sid
    # a control cell on the parent (what went wrong in the four-capabilities case)
    sc = appmod.ST.sc(p)
    ptype = sc.get("Part", sc.idx_of("Part", node), "Type")
    before = _plan_rows(appmod.ST.planner(k).res)
    r = c.post("/api/table/PartType/cell", json={"sid": p, "key": ptype, "col": "processing_rule",
                                                 "value": "Ignore"})
    assert r.status_code == 200, r.text
    assert {x["sid"] for x in r.json()["propagated"]} == {k, g}
    assert _plan_rows(appmod.ST.planner(k).res) != before
    for sid in (k, g):
        assert _plan_rows(appmod.ST.planner(sid).res) == fresh(sid), sid


def test_a_scoped_pass_equals_the_full_pass_below_its_roots(H):
    store, base = _slide(H, fence_iso="2026-12-01")
    res = plan(base, today=TODAY)
    full = available.compute(base, res, TODAY)
    part = available.compute(base, res, TODAY, roots={"AS@F1"})
    assert {k[0] for k in part.supplies} == {"AS@F1", "COW@F1", "HBM@F1", "RW@F1"}
    for k, s in part.supplies.items():
        assert [(g.avail, g.qty, g.gate) for g in s.segs] == [(g.avail, g.qty, g.gate) for g in full.supplies[k].segs]
    assert getattr(res, "_available")[1] is full, "a scoped pass does not replace the cached one"
