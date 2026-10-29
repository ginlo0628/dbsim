# -*- coding: utf-8 -*-
"""v17 acceptance (CONTRACTS.md section 64): promising (ATP / CTP), priority
allocation and fair share, allotments and pools, full-level pegging, the
simplified multi-level search, kanban and the days-supply rule, plus the
wave-2 housekeeping of the section 64 review (deferral identity, dead-on-arrival
scrap, the replay suspension).

Hand-computed networks, one or two per rule. Defaults reproduce the v16 plan
(the golden digests of tests/test_pipeline_golden.py stay put); every switch is
flipped on a branch and compared with the hand sum; decisions are data (own
rows per scenario, cold == incremental, the decision tables included).
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ["DELTASIM_AUTOLOAD"] = "0"

from data import knobs, registry  # noqa: E402
from engine.calc_tables import COLUMNS, materialize  # noqa: E402
from engine.incremental import IncrementalPlanner  # noqa: E402
from engine.mrp import TODAY, plan  # noqa: E402
from engine.passes import global_  # noqa: E402
from engine.passes.promise import atp, atp_rows, ctp  # noqa: E402

F1 = "F1"


# ----------------------------------------------------------------- builders

def build(H, **kw):
    store, base = H.build_scn(**kw)
    t = store.table("Part")
    for i in range(t.n):
        t.set(i, "SafetyStockPolicy", "Default")
        t.set(i, "MultiLevelSearchRule", "Default")
    registry.seed_control(store)
    return store, base


def ctl(sc, table, value, col, v):
    """Set one control cell by the row's governed value THROUGH the scenario,
    so the light caches refresh after a plan; a missing row is inserted."""
    idx = sc.idx_of(table, str(value))
    if idx is None:
        idx = sc.insert(table, registry.policy_row(table, value))
    sc.set(table, idx, col, v)


def part_type(store, name, typ):
    """Give part ``name`` the PartType ``typ`` (a control row is seeded for it)."""
    t = store.table("Part")
    t.set(t.idx_of(f"{name}@{F1}"), "Type", typ)
    pt = store.table("PartType")
    if pt.idx_of(typ) is None:
        pt.append({"id": typ, "value": typ, **knobs.seed_defaults("PartType"),
                   "processing_rule": "MRP", "explode_rule": "Always", "safety_stock_rule": "Always",
                   "description": typ})


def onhand(store, part, qty, rid=None, pool=None, expiry=None, site=F1):
    store.table("OnHand").append({"id": rid or f"OH-{part}-{pool or 'c'}", "PartName": part, "Site": site,
                                  "Type": "Available", "Location": "MAIN", "Quantity": float(qty),
                                  "ExpiryDate": expiry, "Pool": pool})


def receipt(store, rid, part, qty, due, start=None, pool=None, expiry=None, site=F1):
    store.table("ScheduledReceipt").append({"id": rid, "Id": rid, "Line": "1", "Site": site, "Type": "PO",
                                            "PartName": part, "Status": "Open", "Supplier": "INTERNAL",
                                            "StartDate": start or due, "DueDate": due, "Quantity": float(qty),
                                            "ExpiryDate": expiry, "Pool": pool})


def order(store, did, part, qty, due, prio=1, cust="C1", request=None, pool=None, site=F1):
    store.table("IndependentDemand").append({"id": did, "Id": did, "Line": "1", "Site": site, "PartName": part,
                                             "Customer": cust, "OrderType": "Order", "OrderPriority": prio,
                                             "DueDate": due, "RequestDate": request or due, "Quantity": float(qty),
                                             "Status": "Open", "Pool": pool})


def one(H, name, typ="Buy", lead=0, **kw):
    return H.mk_part(name, F1, type=typ, lead_time=lead, **kw)


def planned(res, node):
    """[(receipt_date, qty, release_date, late_days, peg, exception)] sorted."""
    return sorted((p["receipt_date"], round(p["qty"], 6), p["release_date"], p["late_days"],
                   p.get("peg"), p.get("exception") or "") for p in res.nodes[node].planned)


def simple(res, node):
    return sorted((p["receipt_date"], round(p["qty"], 6)) for p in res.nodes[node].planned)


def events(res, node, kind=None):
    return sorted((e["date"], e["kind"], round(e["qty"], 6), e["ref"]) for e in res.nodes[node].events
                  if kind is None or e["kind"] == kind)


def decisions(sc, table):
    return sorted(({k: v for k, v in sc.row_dict(table, i).items()} for i in sc.rows(table)),
                  key=lambda r: r["id"])


def alloc_rows(sc):
    return sorted((r["demand_ref"], r["bucket"], r["allocated_qty"], r["short_qty"])
                  for r in decisions(sc, "AllocationDecision"))


def cmp_cold(H, ip, sc, label):
    """incremental == cold on the plan and all four decision tables."""
    inc_res = ip.result().snapshot()
    inc_dec = H.decision_snapshot(sc)
    cold = plan(sc, today=TODAY)
    H.assert_plans_equal(inc_res, cold, label=label, names=("inc", "cold"))
    H.assert_decisions_equal(inc_dec, H.decision_snapshot(sc), label=label, names=("inc", "cold"))
    return cold


# =============================================================================
# 64 preamble: the four decision tables, the passes, the schema
# =============================================================================

def test_wave_3_tables_passes_and_schema():
    from core.scenario import CONTROL_TABLES, DECISION_TABLES, LIGHT_TABLES, LOOKUP_TABLES
    from data.schema import SCHEMA
    assert [gp.name for gp in global_.GLOBAL_PASSES] == ["capacity", "substitution", "allocation", "mls"]
    assert {"AllocationDecision", "MlsDecision"} <= DECISION_TABLES
    assert "Allotment" in LOOKUP_TABLES and "Allotment" in LIGHT_TABLES
    assert "MultiLevelSearchRule" in CONTROL_TABLES
    assert SCHEMA["AllocationDecision"] == ["id", "node", "bucket", "demand_ref", "allocated_qty", "short_qty"]
    assert SCHEMA["MlsDecision"] == ["id", "demand_ref", "node", "action", "param", "date", "qty",
                                     "before_late", "after_late", "level", "trials"]  # section 75 adds level / trials
    assert SCHEMA["Allotment"] == ["id", "PartName", "Site", "CustomerId", "Bucket", "Quantity"]
    for t in ("Allotment", "AllocationDecision", "MlsDecision"):
        assert registry.TABLES[t]["layer"] == "input"
    for t in ("ATP", "Allocation", "WhereUsedDemand", "WhereUsedSupply"):
        assert registry.TABLES[t]["layer"] == "calculated" and t in COLUMNS
    assert COLUMNS["PlannedOrder"][-3:] == ["pool", "exception", "safety_target"]
    # the base types import without the registry (no cycle)
    from engine.passes import global_base
    assert global_.GlobalPass is global_base.GlobalPass and global_.PlanContext is global_base.PlanContext
    for gp in global_.GLOBAL_PASSES:
        assert isinstance(gp, global_base.GlobalPass)


# =============================================================================
# review housekeeping: deferral identity, dead-on-arrival scrap, suspension
# =============================================================================

def test_deferral_rows_apply_only_while_they_describe_the_order():
    from engine.passes.global_capacity import deferral_fits
    row = {"po_ref": "PO:B@F1:0", "from_bucket": "2026-11-09", "to_bucket": "2026-11-16"}
    assert deferral_fits(row, {"release_date": "2026-11-10"})
    assert deferral_fits(row, {"release_date": "2026-11-09"})
    assert deferral_fits(row, {"release_date": "2026-11-16", "deferred_from": "2026-11-11"}), "applied: natural release"
    assert not deferral_fits(row, {"release_date": "2026-11-02"}), "an earlier order under the same ref"
    assert not deferral_fits(row, {"release_date": "2026-11-16"}), "already at or past to_bucket"
    assert not deferral_fits({}, {"release_date": "2026-11-10"})


def test_deferral_identity_survives_a_ref_shift(H):
    """Two orders of B share the week of 11-09 with A; B's later order (PO:B:1)
    is deferred. When B's earlier demand disappears the surviving order becomes
    PO:B:0 with the deferred order's identity -- the row's ref no longer names
    the order it described, the stale row is ignored and the pass re-decides;
    incremental == cold throughout."""
    store, base = build(H, parts=[one(H, "A", lead=2), one(H, "B", lead=2)],
                        demands=[H.mk_demand("D1", "A", 60.0, "2026-11-11", priority=1),
                                 H.mk_demand("D2", "B", 30.0, "2026-11-10", priority=1),
                                 H.mk_demand("D3", "B", 50.0, "2026-11-12", priority=2)])
    store.table("Constraint").append({"id": "C-K", "Name": "K", "Site": F1, "Type": "Constrained", "Calendar": ""})
    store.table("ConstraintAvailable").append({"id": "CA-K", "ConstraintName": "K", "Site": F1,
                                               "Date": "2026-10-01", "Rate": 14.0})
    for n in ("A", "B"):
        store.table("SourceConstraint").append({"id": f"SC-K-{n}", "PartName": n, "Site": F1, "ConstraintName": "K",
                                                "ConstraintSite": F1, "ConstraintFactor": 1.0,
                                                "FixedConstraintFactor": 0.0})
    registry.seed_control(store)
    ctl(base, "OrderPriority", "2", "planning_priority", 200)
    res = plan(base, today=TODAY)
    rows = decisions(base, "ConstraintDeferral")
    assert [r["po_ref"] for r in rows] == ["PO:B@F1:1"], rows
    assert planned(res, "B@F1")[1][3] > 0, "D3's order is deferred"
    ip = IncrementalPlanner(base, TODAY)
    ip.full()
    # D2 goes: the former PO:B:1 is now PO:B:0 (same need date and peg)
    ip.apply_change("IndependentDemand", base.idx_of("IndependentDemand", "D2"), "Quantity", 0.0)
    cmp_cold(H, ip, base, "D2 -> 0")
    rows = decisions(base, "ConstraintDeferral")
    assert [(r["po_ref"], r["from_bucket"]) for r in rows] == [("PO:B@F1:0", "2026-11-09")]
    ip.apply_change("IndependentDemand", base.idx_of("IndependentDemand", "D2"), "Quantity", 30.0)
    cmp_cold(H, ip, base, "D2 back")
    assert [r["po_ref"] for r in decisions(base, "ConstraintDeferral")] == ["PO:B@F1:1"]


def test_a_receipt_already_expired_on_arrival_is_scrapped_that_day(H):
    """E (ExpiryRule Use): a 50 lot due 11-10 that expired on 11-05 never
    serves the 40 demand of 11-12 -- it is scrapped on 11-10 and the demand
    raises an order; v16 kept it as a live layer because the day's expiry
    check ran before the receipt arrived."""
    store, base = build(H, parts=[one(H, "E", "Make", 0)], demands=[H.mk_demand("D1", "E", 40.0, "2026-11-12")])
    receipt(store, "R1", "E", 50.0, "2026-11-10", expiry="2026-11-05")
    ctl(base, "PartType", "Make", "expiry_rule", "Use")
    res = plan(base, today=TODAY)
    assert events(res, "E@F1", "scrap") == [("2026-11-10", "scrap", 50.0, "SCRAP:E@F1:2026-11-10")]
    assert simple(res, "E@F1") == [("2026-11-12", 40.0)] and res.nodes["E@F1"].scrap == 50.0
    rows = {r["bucket"]: r for r in res.node_table("E@F1", "week")}
    assert rows["2026-11-09"]["projected"] == 0.0, "50 in, 50 scrapped, 40 out, 40 planned"
    # a lot expiring on the day it arrives is dead on arrival too; one that
    # expires the day after serves the demand due that day
    br = base.branch("edge")
    br.set("ScheduledReceipt", br.idx_of("ScheduledReceipt", "R1"), "ExpiryDate", "2026-11-10")
    assert events(plan(br, today=TODAY), "E@F1", "scrap")[0][2] == 50.0
    br.set("ScheduledReceipt", br.idx_of("ScheduledReceipt", "R1"), "ExpiryDate", "2026-11-13")
    br.set("IndependentDemand", br.idx_of("IndependentDemand", "D1"), "DueDate", "2026-11-11")
    res2 = plan(br, today=TODAY)
    assert simple(res2, "E@F1") == [] and events(res2, "E@F1", "scrap") == [("2026-11-13", "scrap", 10.0, "SCRAP:E@F1:2026-11-13")]
    # the default path is untouched: Ignore nets the lot as a plain receipt
    ctl(base, "PartType", "Make", "expiry_rule", "Ignore")
    assert simple(plan(base, today=TODAY), "E@F1") == []


def _constrained_net(H):
    """FG (Make, lead 2) -> C (Buy, lead 1); K is Constrained at 20 a day and
    loaded by both; three demands keep K overloaded in two weeks."""
    store, base = build(H, parts=[one(H, "FG", "Make", 2), one(H, "C", lead=1)],
                        boms=[H.mk_bom("B1", "FG", "C", qty_per=1.0)],
                        demands=[H.mk_demand("D1", "FG", 100.0, "2026-11-12", priority=1),
                                 H.mk_demand("D2", "FG", 80.0, "2026-11-19", priority=2),
                                 H.mk_demand("D3", "FG", 60.0, "2026-11-26", priority=1)])
    store.table("Constraint").append({"id": "C-K", "Name": "K", "Site": F1, "Type": "Constrained", "Calendar": ""})
    store.table("ConstraintAvailable").append({"id": "CA-K", "ConstraintName": "K", "Site": F1,
                                               "Date": "2026-10-01", "Rate": 20.0})
    for n in ("FG", "C"):
        store.table("SourceConstraint").append({"id": f"SC-K-{n}", "PartName": n, "Site": F1, "ConstraintName": "K",
                                                "ConstraintSite": F1, "ConstraintFactor": 1.0,
                                                "FixedConstraintFactor": 0.0})
    registry.seed_control(store)
    ctl(base, "OrderPriority", "2", "planning_priority", 200)
    return store, base


def test_replay_with_the_passes_suspended_then_one_settle_equals_replay_per_event(H):
    """Section 64 review: the section-46 replay runs the events with the
    global passes suspended and settles each scenario once. On a Constrained
    network the same event sequence applied per event (settle after each)
    and applied suspended + resettle() reach the same plan and the same
    decision rows -- and both equal the cold plan."""
    store, base = _constrained_net(H)
    assert decisions(base, "ConstraintDeferral") == [] and plan(base, today=TODAY)
    assert decisions(base, "ConstraintDeferral"), "the network is constrained"
    steps = (("IndependentDemand", "D1", "Quantity", 140.0),
             ("IndependentDemand", "D2", "DueDate", "2026-11-13"),
             ("ConstraintAvailable", "CA-K", "Rate", 15.0),
             ("PartSource", "AUTO-C@F1", "FixedLeadTime", 3),
             ("IndependentDemand", "D3", "Quantity", 120.0))
    # per event
    a = base.branch("per-event")
    ip_a = IncrementalPlanner(a, TODAY)
    ip_a.full()
    for table, rid, col, v in steps:
        ip_a.apply_change(table, a.idx_of(table, rid), col, v)
    # suspended, then one settle
    b = base.branch("suspended")
    ip_b = IncrementalPlanner(b, TODAY)
    ip_b.full()
    dec_before = H.decision_snapshot(b)
    with global_.suspended():
        assert global_.active() == () and global_.is_suspended()
        for table, rid, col, v in steps:
            ip_b.apply_change(table, b.idx_of(table, rid), col, v)
        assert H.decision_snapshot(b) == dec_before, "suspended steps leave the decision rows alone"
    assert not global_.is_suspended() and len(global_.active()) == 4
    stats = ip_b.resettle()
    assert stats["mode"] == "resettle" and stats["recomputed"] > 0
    H.assert_plans_equal(ip_a.result(), ip_b.result(), label="per-event vs suspended+settle",
                         names=("per-event", "suspended"))
    H.assert_decisions_equal(H.decision_snapshot(a), H.decision_snapshot(b), label="decisions",
                             names=("per-event", "suspended"))
    cold = plan(b, today=TODAY)
    H.assert_plans_equal(ip_b.result(), cold, label="suspended+settle vs cold", names=("suspended", "cold"))
    H.assert_decisions_equal(H.decision_snapshot(b), H.decision_snapshot(b), label="cold rows")
    # resettle is idempotent and a second one changes nothing
    snap = ip_b.result().snapshot()
    ip_b.resettle()
    H.assert_plans_equal(snap, ip_b.result(), label="resettle twice")


# =============================================================================
# 64.1 promising: ATP, CTP segments, two-date planning
# =============================================================================

def _atp_net(H):
    store, base = build(H, parts=[one(H, "A", lead=0, onhand=50.0)],
                        demands=[H.mk_demand("D1", "A", 80.0, "2026-11-10"),
                                 H.mk_demand("D2", "A", 30.0, "2026-12-01")])
    receipt(store, "R1", "A", 100.0, "2026-11-05", start="2026-10-20")
    return store, base


def test_atp_matches_the_hand_sum_under_both_rules_and_the_date_limit(H):
    store, base = _atp_net(H)
    res = plan(base, today=TODAY)
    assert knobs.KNOBS["PartType.ATPCTPRule"].default == "Earliest"
    assert knobs.KNOBS["SupplyStatus.AvailableDateLimit"].default == "CalcStart"
    # Earliest: D1 takes the latest supply before it (R1, available from its
    # 10-20 start), D2 the rest of R1 then 10 of stock -> 40 of stock stays free
    assert atp_rows(base, res, "A@F1") == [("2026-10-08", 50.0, 10.0, 40.0), ("2026-10-20", 100.0, 100.0, 0.0)]
    q = atp(base, "A@F1", 30.0, "2026-10-15", res=res)
    assert q["available"] == 40.0 and q["feasible"] and q["shortfall"] == 0.0
    assert q["by_date"] == [{"date": "2026-10-08", "qty": 40.0}]
    assert q["source"] == [{"ref": "OH:A@F1", "date": "2026-10-08", "qty": 30.0}]
    assert atp(base, "A@F1", 45.0, "2026-10-15", res=res)["shortfall"] == 5.0
    # Latest: FIFO -- D1 eats the stock then 30 of R1, D2 30 more of R1 -> 40 of R1 stays free
    ctl(base, "PartType", "Buy", "atp_ctp_rule", "Latest")
    res = plan(base, today=TODAY)
    assert atp_rows(base, res, "A@F1") == [("2026-10-08", 50.0, 50.0, 0.0), ("2026-10-20", 100.0, 60.0, 40.0)]
    q = atp(base, "A@F1", 30.0, "2026-10-15", res=res)
    assert q["available"] == 0.0 and not q["feasible"] and q["shortfall"] == 30.0
    assert q["by_date"] == [{"date": "2026-10-20", "qty": 40.0}]
    assert atp(base, "A@F1", 30.0, "2026-10-20", res=res)["source"] == [{"ref": "R1", "date": "2026-10-20", "qty": 30.0}]
    # the date limit: Now pulls R1 to today (one 150 row), Due holds it at 11-05
    ctl(base, "PartType", "Buy", "atp_ctp_rule", "Earliest")
    ctl(base, "SupplyStatus", "Open", "available_date_limit", "Now")
    res = plan(base, today=TODAY)
    assert atp_rows(base, res, "A@F1") == [("2026-10-08", 150.0, 110.0, 40.0)]
    ctl(base, "SupplyStatus", "Open", "available_date_limit", "Due")
    res = plan(base, today=TODAY)
    assert atp_rows(base, res, "A@F1") == [("2026-10-08", 50.0, 10.0, 40.0), ("2026-11-05", 100.0, 100.0, 0.0)]
    # the plan itself never moves with a promise knob
    H.assert_plans_equal(plan(base, today=TODAY), plan(base.branch("x"), today=TODAY), label="plan")
    # the ATP table
    rows, total, cols = materialize(base, IncrementalPlanner(base, TODAY), "ATP", limit=None)
    assert cols == COLUMNS["ATP"] and total == 2
    assert rows == [["A@F1", "2026-10-08", 50.0, 10.0, 40.0], ["A@F1", "2026-11-05", 100.0, 100.0, 0.0]]
    with pytest.raises(KeyError):
        atp(base, "NOPE@F1", 1.0, "2026-10-15", res=res)


def test_ctp_segments_follow_the_incremental_rule_and_the_request_date(H):
    """Q (lead 60, 20 on hand): a quote of 50 due 12-01 needs an order of 30
    whose release (10-02) is clamped at today -> 6 days late. Off: one promise
    date; On: the stock part at the due date, the order part when it can be
    built. With the quote planned to an earlier request date the lateness
    against the request is reported separately."""
    store, base = build(H, parts=[one(H, "Q", lead=60, onhand=20.0)])
    r = ctp(base, "Q", F1, 50.0, "2026-12-01", today=TODAY)
    assert (r["late_days"], r["promise_date"], r["request_late_days"]) == (6, "2026-12-07", 6)
    assert r["segments"] == [{"date": "2026-12-07", "qty": 50.0}] and r["request_date"] == "2026-12-01"
    assert {"segments", "request_late_days", "request_date"} <= set(r)
    base.set("Part", base.idx_of("Part", "Q@F1"), "IncrementalRule", "On")
    r = ctp(base, "Q", F1, 50.0, "2026-12-01", today=TODAY)
    assert r["segments"] == [{"date": "2026-12-01", "qty": 20.0}, {"date": "2026-12-07", "qty": 30.0}]
    assert r["late_days"] == 6 and r["promise_date"] == "2026-12-07"
    assert sum(s["qty"] for s in r["segments"]) == 50.0
    # a feasible quote is one segment either way
    r = ctp(base, "Q", F1, 10.0, "2026-12-01", today=TODAY)
    assert r["segments"] == [{"date": "2026-12-01", "qty": 10.0}] and r["feasible"]
    # two-date: priority 1 plans to the request date 11-20 (release 09-21,
    # 17 days late against the request, 6 against the due date)
    ctl(base, "OrderPriority", "1", "two_date_planning_rule", "UseRequestDate")
    r = ctp(base, "Q", F1, 50.0, "2026-12-01", today=TODAY, request_date="2026-11-20")
    assert (r["late_days"], r["request_late_days"], r["promise_date"]) == (6, 17, "2026-12-07")
    assert r["segments"] == [{"date": "2026-12-01", "qty": 20.0}, {"date": "2026-12-07", "qty": 30.0}]
    # the scenario is untouched by quoting
    assert base.rows("IndependentDemand") == []


def test_two_date_planning_targets_the_request_date_and_limits_at_the_due_date(H):
    store, base = build(H, parts=[one(H, "T", lead=3)])
    order(store, "D1", "T", 100.0, "2026-11-20", prio=1, request="2026-11-12")
    res0 = plan(base, today=TODAY)
    assert planned(res0, "T@F1") == [("2026-11-20", 100.0, "2026-11-17", 0, "D1", "")], "Ignore: the due date"
    assert "request_late_days" not in res0.nodes["T@F1"].planned[0]
    ctl(base, "OrderPriority", "1", "two_date_planning_rule", "UseRequestDate")
    res = plan(base, today=TODAY)
    assert planned(res, "T@F1") == [("2026-11-12", 100.0, "2026-11-09", 0, "D1", "")]
    assert res.nodes["T@F1"].planned[0]["request_late_days"] == 0
    assert events(res, "T@F1", "demand") == [("2026-11-12", "demand", 100.0, "D1")]
    # lead 40: release 10-03 is clamped 5 days -> 5 late against the request,
    # still inside the due date; lead 50: 15 against the request, 7 past the due date
    base.set("PartSource", base.idx_of("PartSource", "AUTO-T@F1"), "FixedLeadTime", 40)
    p = plan(base, today=TODAY).nodes["T@F1"].planned[0]
    assert (p["late_days"], p["request_late_days"], p["release_date"]) == (0, 5, TODAY)
    base.set("PartSource", base.idx_of("PartSource", "AUTO-T@F1"), "FixedLeadTime", 50)
    p = plan(base, today=TODAY).nodes["T@F1"].planned[0]
    assert (p["late_days"], p["request_late_days"]) == (7, 15)
    # a request date at or after the due date, or blank, changes nothing
    base.set("IndependentDemand", base.idx_of("IndependentDemand", "D1"), "RequestDate", "2026-11-25")
    assert planned(plan(base, today=TODAY), "T@F1")[0][0] == "2026-11-20"
    base.set("IndependentDemand", base.idx_of("IndependentDemand", "D1"), "RequestDate", None)
    assert planned(plan(base, today=TODAY), "T@F1")[0][0] == "2026-11-20"


# =============================================================================
# 64.2 allocation: FCFS / FairShare / EqualShare, bucket, fence; 64.3 allotments
# =============================================================================

def _alloc_net(H, third=False):
    """ALC (Buy, lead 0, orders frozen to a 60-day fence = 12-07) holds 100;
    D1 60 @11-10 (CA) and D2 90 @11-12 (CB) share the week of 11-09 -> 150
    against 100. ``third``: D3 30 @11-25 (CA) and a receipt of 50 @11-25."""
    store, base = build(H, parts=[one(H, "ALC", lead=0, onhand=100.0)])
    order(store, "D1", "ALC", 60.0, "2026-11-10", cust="CA")
    order(store, "D2", "ALC", 90.0, "2026-11-12", cust="CB")
    if third:
        order(store, "D3", "ALC", 30.0, "2026-11-25", cust="CA")
        receipt(store, "R1", "ALC", 50.0, "2026-11-25")
    src = store.table("PartSource")
    src.set(src.idx_of("AUTO-ALC@F1"), "OrderPolicy", "Frz")
    src.set(src.idx_of("AUTO-ALC@F1"), "PlanningTimeFence", 60)
    part_type(store, "ALC", "Alloc")
    registry.seed_control(store)
    ctl(base, "OrderPolicy", "Frz", "order_generation_rule", "AfterPTF")
    return store, base


def test_fair_share_and_equal_share_split_a_short_bucket_by_the_hand_sums(H):
    store, base = _alloc_net(H)
    res0 = plan(base, today=TODAY)
    assert planned(res0, "ALC@F1") == [("2026-12-07", 50.0, "2026-12-07", 25, "D2", "frozen")], "the frozen gap"
    assert decisions(base, "AllocationDecision") == [] and res0.nodes["ALC@F1"].unmet == 0.0
    ctl(base, "PartType", "Alloc", "supply_share_rule", "Use")
    # FirstComeFirstServed (default): D1 in full, D2 40 of 90
    res = plan(base, today=TODAY)
    assert alloc_rows(base) == [("D2", "2026-11-09", 40.0, 50.0)]
    assert events(res, "ALC@F1", "demand") == [("2026-11-10", "demand", 60.0, "D1"), ("2026-11-12", "demand", 40.0, "D2")]
    assert events(res, "ALC@F1", "unmet") == [("2026-11-12", "unmet", 50.0, "D2")]
    assert res.nodes["ALC@F1"].planned == [], "unmet demand is not planned"
    assert res.nodes["ALC@F1"].unmet == 50.0 and res.nodes["ALC@F1"].exceptions() == {}
    rows = {r["bucket"]: r for r in res.node_table("ALC@F1", "week")}
    assert rows["2026-11-09"] == {**rows["2026-11-09"], "demand": 100.0, "unmet": 50.0, "projected": 0.0}
    # FairShare: in proportion to the requests (40 / 60)
    ctl(base, "OrderPriority", "1", "allocation_type", "FairShare")
    res = plan(base, today=TODAY)
    assert alloc_rows(base) == [("D1", "2026-11-09", 40.0, 20.0), ("D2", "2026-11-09", 60.0, 30.0)]
    assert events(res, "ALC@F1", "unmet") == [("2026-11-10", "unmet", 20.0, "D1"), ("2026-11-12", "unmet", 30.0, "D2")]
    assert res.nodes["ALC@F1"].planned == [] and res.nodes["ALC@F1"].unmet == 50.0
    # EqualShare: 50 each
    ctl(base, "OrderPriority", "1", "allocation_type", "EqualShare")
    res = plan(base, today=TODAY)
    assert alloc_rows(base) == [("D1", "2026-11-09", 50.0, 10.0), ("D2", "2026-11-09", 50.0, 40.0)]
    # the sum of the allocations is the supply and never exceeds any request
    for rule in ("FirstComeFirstServed", "FairShare", "EqualShare"):
        ctl(base, "OrderPriority", "1", "allocation_type", rule)
        res = plan(base, today=TODAY)
        got = {r["demand_ref"]: r for r in decisions(base, "AllocationDecision")}
        req = {"D1": 60.0, "D2": 90.0}
        allocated = sum(got[d]["allocated_qty"] if d in got else req[d] for d in req)
        assert allocated == 100.0, rule
        for d, r in got.items():
            assert r["allocated_qty"] + r["short_qty"] == req[d] and 0 <= r["allocated_qty"] <= req[d]
    # the Allocation table carries customer and priority
    rows, total, cols = materialize(base, IncrementalPlanner(base, TODAY), "Allocation", limit=None)
    assert cols == COLUMNS["Allocation"] and total == 2
    assert rows == [["ALC@F1", "2026-11-09", "D1", "CA", 100, 60.0, 50.0, 10.0],
                    ["ALC@F1", "2026-11-09", "D2", "CB", 100, 90.0, 50.0, 40.0]]
    # priority classes: a demand of a more urgent class is served first
    ctl(base, "OrderPriority", "1", "allocation_type", "FirstComeFirstServed")
    base.set("IndependentDemand", base.idx_of("IndependentDemand", "D2"), "OrderPriority", 2)
    ctl(base, "OrderPriority", "2", "planning_priority", 10)
    plan(base, today=TODAY)
    assert alloc_rows(base) == [("D1", "2026-11-09", 10.0, 50.0)], "D2 (priority 10) first, D1 gets the remaining 10"


def test_allocation_bucket_and_share_fence(H):
    store, base = _alloc_net(H, third=True)
    ctl(base, "PartType", "Alloc", "supply_share_rule", "Use")
    plan(base, today=TODAY)
    # weeks: 11-09 short 50 (D2 gets 40); 11-23 carries 0 + the receipt 50 >= 30
    assert alloc_rows(base) == [("D2", "2026-11-09", 40.0, 50.0)]
    ctl(base, "GlobalSetting", "default", "allocation_bucket", "month")
    plan(base, today=TODAY)
    # November as one bucket: 150 of supply against 180 -> FCFS serves D1 and D2, D3 is short
    assert alloc_rows(base) == [("D3", "2026-11-01", 0.0, 30.0)]
    ctl(base, "GlobalSetting", "default", "allocation_bucket", "week")
    # a fence of 1 day: no bucket of November is allocated any more
    base.set("Part", base.idx_of("Part", "ALC@F1"), "SupplyShareFence", 1)
    res = plan(base, today=TODAY)
    assert alloc_rows(base) == [] and planned(res, "ALC@F1")[0][5] == "frozen"
    base.set("Part", base.idx_of("Part", "ALC@F1"), "SupplyShareFence", 60)
    plan(base, today=TODAY)
    assert alloc_rows(base) == [("D2", "2026-11-09", 40.0, 50.0)], "11-09 is inside today + 60"
    # Ignore switches the pass off for the type
    ctl(base, "PartType", "Alloc", "supply_share_rule", "Ignore")
    plan(base, today=TODAY)
    assert alloc_rows(base) == []


def test_allotments_cap_and_reserve_by_the_hand_sums(H):
    store, base = _alloc_net(H)
    t = store.table("Allotment")
    t.append({"id": "AL-CA", "PartName": "ALC", "Site": F1, "CustomerId": "CA", "Bucket": "2026-11-09", "Quantity": 20.0})
    t.append({"id": "AL-CB", "PartName": "ALC", "Site": F1, "CustomerId": "CB", "Bucket": "2026-11", "Quantity": 50.0})
    ctl(base, "PartType", "Alloc", "supply_share_rule", "Use")
    plan(base, today=TODAY)
    assert alloc_rows(base) == [("D2", "2026-11-09", 40.0, 50.0)], "Ignore: allotments are not read"
    # Cap: CA may take 20, CB 50, whatever the supply (70 <= 100)
    ctl(base, "PartType", "Alloc", "allotment_rule", "Cap")
    res = plan(base, today=TODAY)
    assert alloc_rows(base) == [("D1", "2026-11-09", 20.0, 40.0), ("D2", "2026-11-09", 50.0, 40.0)]
    assert res.nodes["ALC@F1"].unmet == 80.0 and res.nodes["ALC@F1"].planned == []
    # Cap bites even without supply sharing
    ctl(base, "PartType", "Alloc", "supply_share_rule", "Ignore")
    plan(base, today=TODAY)
    assert alloc_rows(base) == [("D1", "2026-11-09", 20.0, 40.0), ("D2", "2026-11-09", 50.0, 40.0)]
    ctl(base, "PartType", "Alloc", "supply_share_rule", "Use")
    # Reserve: CA gets its 20 and CB its 50 first, the remaining 30 go FCFS (D1)
    ctl(base, "PartType", "Alloc", "allotment_rule", "Reserve")
    plan(base, today=TODAY)
    assert alloc_rows(base) == [("D1", "2026-11-09", 50.0, 10.0), ("D2", "2026-11-09", 50.0, 40.0)]
    # a customer without an allotment only shares what is left
    base.set("Allotment", base.idx_of("Allotment", "AL-CA"), "CustomerId", "CX")
    plan(base, today=TODAY)
    assert alloc_rows(base) == [("D1", "2026-11-09", 50.0, 10.0), ("D2", "2026-11-09", 50.0, 40.0)], \
        "CB reserved 50, then FCFS: D1 50, D2 nothing more"
    base.set("Allotment", base.idx_of("Allotment", "AL-CB"), "Quantity", 80.0)
    plan(base, today=TODAY)
    assert alloc_rows(base) == [("D1", "2026-11-09", 20.0, 40.0), ("D2", "2026-11-09", 80.0, 10.0)]


def test_allocation_decisions_are_data_and_incremental_equals_cold(H):
    store, base = _alloc_net(H, third=True)
    t = store.table("Allotment")
    t.append({"id": "AL-CB", "PartName": "ALC", "Site": F1, "CustomerId": "CB", "Bucket": "2026-11-09", "Quantity": 50.0})
    ctl(base, "PartType", "Alloc", "supply_share_rule", "Use")
    ip = IncrementalPlanner(base, TODAY)
    ip.full()
    cmp_cold(H, ip, base, "warm")
    for table, rid, col, v in (("OrderPriority", "1", "allocation_type", "FairShare"),
                               ("IndependentDemand", "D1", "Quantity", 120.0),
                               ("PartType", "Alloc", "allotment_rule", "Reserve"),
                               ("Allotment", "AL-CB", "Quantity", 70.0),
                               ("OnHand", "OH00001", "Quantity", 40.0),
                               ("GlobalSetting", "default", "allocation_bucket", "month"),
                               ("ScheduledReceipt", "R1", "DueDate", "2026-11-10"),
                               ("PartType", "Alloc", "allotment_rule", "Cap"),
                               ("OrderPriority", "1", "allocation_type", "EqualShare"),
                               ("PartType", "Alloc", "supply_share_rule", "Ignore")):
        ip.apply_change(table, base.idx_of(table, rid), col, v)
        cmp_cold(H, ip, base, f"{rid}.{col}={v}")
    # the decision rows belong to the scenario alone and never commit
    br = base.branch("child")
    assert br.rows("AllocationDecision") == []
    plan(br, today=TODAY)
    assert br.commit() == {"cells": 0, "rows": 0}


# =============================================================================
# 64.3 pools
# =============================================================================

def _pool_net(H):
    """PLN (Buy, lead 0): the default pool holds 100 and owes 50 @11-10; pool X
    holds 30, receives 20 @11-11 and owes 60 @11-12."""
    store, base = build(H, parts=[one(H, "PLN", lead=0)])
    onhand(store, "PLN", 100.0, rid="OH-C")
    onhand(store, "PLN", 30.0, rid="OH-X", pool="X")
    order(store, "D1", "PLN", 50.0, "2026-11-10")
    order(store, "D2", "PLN", 60.0, "2026-11-12", pool="X")
    receipt(store, "R1", "PLN", 20.0, "2026-11-11", pool="X")
    part_type(store, "PLN", "Pool")
    registry.seed_control(store)
    return store, base


def test_pool_netting_keeps_the_pools_apart_and_flows_to_common_on_request(H):
    store, base = _pool_net(H)
    res0 = plan(base, today=TODAY)
    assert res0.nodes["PLN@F1"].planned == [], "Ignore: 150 of supply against 110"
    ctl(base, "PartType", "Pool", "pool_rule", "Net")
    res = plan(base, today=TODAY)
    assert planned(res, "PLN@F1") == [("2026-11-12", 10.0, "2026-11-12", 0, "D2", "")], "pool X: 30 + 20 - 60"
    assert res.nodes["PLN@F1"].planned[0]["pool"] == "X"
    rows = res.node_table("PLN@F1", "week")
    assert rows[-1]["projected"] == 50.0, "the node still reconciles: 150 of supply (130 on hand + 20) + 10 - 110"
    prow = materialize(base, IncrementalPlanner(base, TODAY), "PlannedOrder", limit=None)[0][0]
    assert prow[COLUMNS["PlannedOrder"].index("pool")] == "X"
    # PoolFlowToCommon = Net: X draws its 10 from the common pool (100 - 50 above a 0 target)
    ctl(base, "PartType", "Pool", "pool_flow_to_common", "Net")
    assert plan(base, today=TODAY).nodes["PLN@F1"].planned == []
    base.set("Part", base.idx_of("Part", "PLN@F1"), "SafetyStock", 45.0)
    res = plan(base, today=TODAY)
    assert simple(res, "PLN@F1") == [("2026-11-12", 5.0)], "only 5 above the common pool's target of 45"
    base.set("Part", base.idx_of("Part", "PLN@F1"), "SafetyStock", 0.0)
    ctl(base, "PartType", "Pool", "pool_flow_to_common", "Ignore")
    # the row-level pools move the events between the sub-nettings
    br = base.branch("pools")
    br.set("Part", br.idx_of("Part", "PLN@F1"), "Pool", "X")
    assert plan(br, today=TODAY).nodes["PLN@F1"].planned == [], "everything is pool X now"
    br.discard()
    br = base.branch("d1")
    br.set("IndependentDemand", br.idx_of("IndependentDemand", "D1"), "Pool", "X")
    assert simple(plan(br, today=TODAY), "PLN@F1") == [("2026-11-10", 20.0), ("2026-11-12", 40.0)], \
        "X: 30 - 50 on 11-10, then + 20 - 60"
    br.discard()
    br = base.branch("oh")
    br.set("OnHand", br.idx_of("OnHand", "OH-C"), "Pool", "X")
    assert simple(plan(br, today=TODAY), "PLN@F1") == [("2026-11-10", 50.0)], "the common pool is empty"
    br.discard()
    br = base.branch("sr")
    br.set("ScheduledReceipt", br.idx_of("ScheduledReceipt", "R1"), "Pool", "")
    assert simple(plan(br, today=TODAY), "PLN@F1") == [("2026-11-12", 30.0)]
    br.discard()
    # a pooled parent hands its pool down the BOM; incremental == cold
    store2, base2 = build(H, parts=[one(H, "P", "Make", 0), one(H, "C", lead=0)],
                          boms=[H.mk_bom("B1", "P", "C", qty_per=1.0)])
    order(store2, "D1", "P", 40.0, "2026-11-10", pool="X")
    order(store2, "D2", "P", 40.0, "2026-11-10")
    onhand(store2, "C", 50.0, rid="OH-CC")
    onhand(store2, "C", 10.0, rid="OH-CX", pool="X")
    part_type(store2, "P", "Pool")
    part_type(store2, "C", "Pool")
    registry.seed_control(store2)
    ctl(base2, "PartType", "Pool", "pool_rule", "Net")
    res = plan(base2, today=TODAY)
    assert sorted((p["qty"], p.get("pool")) for p in res.nodes["P@F1"].planned) == [(40.0, ""), (40.0, "X")]
    assert sorted((e["qty"], e.get("pool") or "") for e in res.nodes["C@F1"].events if e["kind"] == "demand") == \
        [(40.0, ""), (40.0, "X")]
    assert sorted((p["qty"], p.get("pool")) for p in res.nodes["C@F1"].planned) == [(30.0, "X")], "X: 10 - 40"
    ip = IncrementalPlanner(base2, TODAY)
    ip.full()
    for table, rid, col, v in (("IndependentDemand", "D1", "Quantity", 70.0), ("OnHand", "OH-CX", "Pool", None),
                               ("PartType", "Pool", "pool_flow_to_common", "Net"), ("Part", "C@F1", "Pool", "X")):
        ip.apply_change(table, base2.idx_of(table, rid), col, v)
        cmp_cold(H, ip, base2, f"{rid}.{col}={v}")


# =============================================================================
# 64.4 full-level pegging
# =============================================================================

def test_full_level_pegging_conserves_every_unit_of_supply(H):
    """FG (Make) -> RAW (x2, 150 on hand): D1 100 @11-01 and D2 200 @12-01.
    Level 0 pegs each node's supply to its demand FIFO; depth 1 chains RAW's
    pegs through FG's planned orders up to D1 / D2."""
    store, base = build(H, parts=[one(H, "FG", "Make", 0), one(H, "RAW", lead=0, onhand=150.0)],
                        boms=[H.mk_bom("B1", "FG", "RAW", qty_per=2.0)],
                        demands=[H.mk_demand("D1", "FG", 100.0, "2026-11-01"), H.mk_demand("D2", "FG", 200.0, "2026-12-01")])
    res = plan(base, today=TODAY)
    peg0 = res.pegging()
    assert set(peg0) == {"D1", "D2"} and "segments" not in peg0["D1"], "depth 0: today's single peg"
    segs = res.peg_segments()
    assert segs["FG@F1"] == [("PO:FG@F1:0", "D1", 100.0), ("PO:FG@F1:1", "D2", 200.0)]
    assert segs["RAW@F1"] == [("OH:RAW@F1", "PO:FG@F1:0", 150.0), ("PO:RAW@F1:0", "PO:FG@F1:0", 50.0),
                              ("PO:RAW@F1:1", "PO:FG@F1:1", 400.0)]
    wu = res.where_used(1)
    assert sorted(wu) == [("D1", "FG@F1", "PO:FG@F1:0", 100.0, 0), ("D1", "RAW@F1", "OH:RAW@F1", 150.0, 1),
                          ("D1", "RAW@F1", "PO:RAW@F1:0", 50.0, 1), ("D2", "FG@F1", "PO:FG@F1:1", 200.0, 0),
                          ("D2", "RAW@F1", "PO:RAW@F1:1", 400.0, 1)]
    assert res.pegging(depth=1)["D1"]["segments"] == [("FG@F1", "PO:FG@F1:0", 100.0, 0), ("RAW@F1", "OH:RAW@F1", 150.0, 1),
                                                       ("RAW@F1", "PO:RAW@F1:0", 50.0, 1)]
    # conservation: every supply pegged at most once, the pegged total equals what demand consumed
    supply = {}
    for n, nr in res.nodes.items():
        if nr.onhand:
            supply[(n, f"OH:{n}")] = nr.onhand
        for e in nr.events:
            if e["kind"] in ("receipt", "planned"):
                supply[(n, e["ref"])] = e["qty"]
    pegged = {}
    for n, lst in segs.items():
        for sref, _d, q in lst:
            pegged[(n, sref)] = round(pegged.get((n, sref), 0.0) + q, 6)
    for k, q in pegged.items():
        assert q <= supply[k] + 1e-6, k
    consumed = sum(e["qty"] for nr in res.nodes.values() for e in nr.events if e["kind"] == "demand")
    assert round(sum(pegged.values()), 6) == round(consumed, 6) == 900.0
    by_top = {}
    for top, _n, _s, q, _l in wu:
        by_top[top] = round(by_top.get(top, 0.0) + q, 6)
    assert by_top == {"D1": 300.0, "D2": 600.0}
    # the tables follow GlobalSetting.PeggingDepth
    ip = IncrementalPlanner(base, TODAY)
    rows, total, cols = materialize(base, ip, "WhereUsedDemand", limit=None)
    assert cols == COLUMNS["WhereUsedDemand"] and total == 0, "depth 0: no full-level pegging"
    ctl(base, "GlobalSetting", "default", "pegging_depth", 1)
    ip = IncrementalPlanner(base, TODAY)
    rows, total, cols = materialize(base, ip, "WhereUsedDemand", limit=None)
    assert total == 5 and rows[0] == ["D1", "FG@F1", "PO:FG@F1:0", 100.0, 0]
    rows, total, cols = materialize(base, ip, "WhereUsedSupply", limit=None)
    assert cols == COLUMNS["WhereUsedSupply"] and total == 5
    assert ["OH:RAW@F1", "RAW@F1", "D1", 150.0] in rows
    # a demand split over two supplies splits its share proportionally one level up
    store2, base2 = build(H, parts=[one(H, "FG", "Make", 0), one(H, "RAW", lead=0)],
                          boms=[H.mk_bom("B1", "FG", "RAW", qty_per=1.0)],
                          demands=[H.mk_demand("D1", "FG", 100.0, "2026-11-01"), H.mk_demand("D2", "FG", 100.0, "2026-11-01")])
    receipt(store2, "R1", "RAW", 150.0, "2026-11-01")
    res2 = plan(base2, today=TODAY)
    wu2 = {(top, sref): q for top, n, sref, q, _l in res2.where_used(2) if n == "RAW@F1"}
    assert wu2 == {("D1", "R1"): 100.0, ("D2", "R1"): 50.0, ("D2", "PO:RAW@F1:0"): 50.0}
    # the plan never moves with the depth
    H.assert_plans_equal(plan(base, today=TODAY), res, label="depth does not plan")


# =============================================================================
# 64.5 simplified multi-level search
# =============================================================================

def _mls_net(H):
    """MLS1 (lead 40, late 16 on D1 @11-01) has a full substitute ALTM (200 on
    hand); MLS2 (lead 40) a partial substitute ALTM2 (30) and a second source
    of lead 5; MLS3 (lead 40) nothing; FRZ (lead 1, fence 60 days) is frozen
    and late only because of the fence."""
    store, base = build(H, parts=[one(H, "MLS1", lead=40), one(H, "MLS2", lead=40), one(H, "MLS3", lead=40),
                                  one(H, "FRZ", lead=1), one(H, "ALTM", lead=0, onhand=200.0),
                                  one(H, "ALTM2", lead=0, onhand=30.0)])
    for name in ("MLS1", "MLS2", "MLS3", "FRZ"):
        order(store, f"D-{name}", name, 100.0, "2026-11-01")
    order(store, "D-MLS1B", "MLS1", 50.0, "2026-11-03")
    t_alt = store.table("AlternatePart")
    t_alt.append({"id": "AP1", "PrimaryPartName": "MLS1", "PrimaryPartSite": F1, "SubstitutePartName": "ALTM",
                  "SubstitutePartSite": F1, "Sequence": 1, "Type": "ALT", "EffectiveInDate": None, "EffectiveOutDate": None})
    t_alt.append({"id": "AP2", "PrimaryPartName": "MLS2", "PrimaryPartSite": F1, "SubstitutePartName": "ALTM2",
                  "SubstitutePartSite": F1, "Sequence": 1, "Type": "ALT", "EffectiveInDate": None, "EffectiveOutDate": None})
    store.table("PartSource").append({"id": "PS-MLS2B", "PartName": "MLS2", "Site": F1, "SupplierId": "ALT",
                                      "SourceId": "PS-MLS2B", "Type": "Buy", "Priority": 2, "FixedLeadTime": 5,
                                      "DockToStockLeadTime": 0, "MinimumQty": 0.0, "MultipleQty": 0.0, "Yield": 1.0,
                                      "OrderPolicy": "LotForLot", "MaximumQty": 0, "PlanningTimeFence": 0})
    src = store.table("PartSource")
    src.set(src.idx_of("AUTO-FRZ@F1"), "OrderPolicy", "Frz")
    src.set(src.idx_of("AUTO-FRZ@F1"), "PlanningTimeFence", 60)
    t = store.table("Part")
    for name in ("MLS1", "MLS2", "MLS3", "FRZ"):
        t.set(t.idx_of(f"{name}@F1"), "MultiLevelSearchRule", "Search")
    registry.seed_control(store)
    ctl(base, "OrderPolicy", "Frz", "order_generation_rule", "AfterPTF")
    return store, base


def _mls_rows(sc):
    return sorted((r["demand_ref"], r["node"], r["action"], r["param"], r["before_late"], r["after_late"])
                  for r in decisions(sc, "MlsDecision"))


def test_multi_level_search_picks_the_best_candidate_per_late_demand(H):
    store, base = _mls_net(H)
    res0 = plan(base, today=TODAY)
    assert decisions(base, "MlsDecision") == [], "Ignore (the seeded default rule)"
    assert planned(res0, "MLS1@F1")[0][3] == 16 and planned(res0, "FRZ@F1") == [
        ("2026-12-07", 100.0, "2026-12-06", 36, "D-FRZ", "frozen")]
    ctl(base, "MultiLevelSearchRule", "Search", "processing_rule", "Use")
    res = plan(base, today=TODAY)
    assert _mls_rows(base) == [
        ("D-FRZ", "FRZ@F1", "release_early", "", 36, 0),
        ("D-MLS1", "MLS1@F1", "substitute", "ALTM@F1", 16, 0),
        ("D-MLS1B", "MLS1@F1", "substitute", "ALTM@F1", 14, 0),
        ("D-MLS2", "MLS2@F1", "alt_source", "PS-MLS2B", 16, 0),
        ("D-MLS3", "MLS3@F1", "", "", 16, 16)]
    assert res.nodes["MLS1@F1"].planned == [] and events(res, "ALTM@F1", "demand") == [
        ("2026-11-01", "demand", 100.0, "SUB:D-MLS1"), ("2026-11-03", "demand", 50.0, "SUB:D-MLS1B")]
    assert planned(res, "MLS2@F1") == [("2026-11-01", 100.0, "2026-10-27", 0, "D-MLS2", "")], "the lead-5 source"
    assert planned(res, "FRZ@F1") == [("2026-11-01", 100.0, "2026-10-31", 0, "D-FRZ", "")], "released early: no fence"
    assert planned(res, "MLS3@F1")[0][3] == 16, "nothing helps MLS3"
    assert res.nodes["ALTM2@F1"].planned == [] and events(res, "ALTM2@F1", "demand") == [], "a partial substitute loses to the source"
    # deterministic: the same scenario again and a fresh copy agree
    rows1 = _mls_rows(base)
    plan(base, today=TODAY)
    assert _mls_rows(base) == rows1
    store2, base2 = _mls_net(H)
    ctl(base2, "MultiLevelSearchRule", "Search", "processing_rule", "Use")
    plan(base2, today=TODAY)
    assert _mls_rows(base2) == rows1
    # bounded: one candidate per demand -> MLS2 only tries its (partial) substitute
    ctl(base, "GlobalSetting", "default", "mls_candidates", 1)
    res = plan(base, today=TODAY)
    assert ("D-MLS2", "MLS2@F1", "", "", 16, 16) in _mls_rows(base) and planned(res, "MLS2@F1")[0][3] == 16
    assert len(_mls_rows(base)) == 5
    ctl(base, "GlobalSetting", "default", "mls_candidates", 6)
    # bounded: one demand per searched part -> MLS1's second demand stays late
    ctl(base, "GlobalSetting", "default", "mls_max_demands", 1)
    res = plan(base, today=TODAY)
    rows = _mls_rows(base)
    assert ("D-MLS1", "MLS1@F1", "substitute", "ALTM@F1", 16, 0) in rows
    assert not any(r[0] == "D-MLS1B" for r in rows) and planned(res, "MLS1@F1") == [
        ("2026-11-03", 50.0, "2026-10-08", 14, "D-MLS1B", "")]
    ctl(base, "GlobalSetting", "default", "mls_max_demands", 200)
    # PlanToAvailableDate: MLS3's order is dated when it can really arrive
    ctl(base, "MultiLevelSearchRule", "Search", "synchronization_rule", "PlanToAvailableDate")
    res = plan(base, today=TODAY)
    assert planned(res, "MLS3@F1") == [("2026-11-17", 100.0, "2026-10-08", 16, "D-MLS3", "")]
    assert events(res, "MLS3@F1", "planned") == [("2026-11-17", "planned", 100.0, "PO:MLS3@F1:0")]
    # the decision count is bounded by the demands searched; a demand that
    # stops being late loses its row
    base.set("IndependentDemand", base.idx_of("IndependentDemand", "D-MLS3"), "DueDate", "2026-12-15")
    plan(base, today=TODAY)
    assert not any(r[0] == "D-MLS3" for r in _mls_rows(base))


def test_mls_decisions_are_data_and_incremental_equals_cold(H):
    store, base = _mls_net(H)
    ctl(base, "MultiLevelSearchRule", "Search", "processing_rule", "Use")
    ip = IncrementalPlanner(base, TODAY)
    ip.full()
    cmp_cold(H, ip, base, "warm")
    for table, rid, col, v in (("IndependentDemand", "D-MLS1", "Quantity", 150.0),
                               ("OnHand", "OH00001", "Quantity", 120.0),
                               ("PartSource", "PS-MLS2B", "FixedLeadTime", 30),
                               ("IndependentDemand", "D-MLS3", "DueDate", "2026-12-20"),
                               ("GlobalSetting", "default", "mls_candidates", 1),
                               ("MultiLevelSearchRule", "Search", "synchronization_rule", "PlanToAvailableDate"),
                               ("PartSource", "AUTO-FRZ@F1", "PlanningTimeFence", 0),
                               ("MultiLevelSearchRule", "Search", "processing_rule", "Ignore")):
        ip.apply_change(table, base.idx_of(table, rid), col, v)
        cmp_cold(H, ip, base, f"{rid}.{col}={v}")
    assert decisions(base, "MlsDecision") == []
    # a branch warmed from the parent carries the rows; a cold branch has none
    ctl(base, "MultiLevelSearchRule", "Search", "processing_rule", "Use")
    plan(base, today=TODAY)
    assert decisions(base, "MlsDecision")
    br = base.branch("cold")
    assert br.rows("MlsDecision") == []
    H.assert_plans_equal(plan(br, today=TODAY), plan(base, today=TODAY), label="branch")
    assert _mls_rows(br) == _mls_rows(base)


# =============================================================================
# 64.6 kanban and the days-supply rule
# =============================================================================

def test_kanban_orders_whole_bins_within_the_bin_cap(H):
    store, base = build(H, parts=[one(H, "K", lead=0)])
    order(store, "D1", "K", 110.0, "2026-11-10")
    src = store.table("PartSource")
    k = src.idx_of("AUTO-K@F1")
    src.set(k, "OrderPolicy", "Kanban")
    src.set(k, "KanbanBinQty", 25.0)
    src.set(k, "KanbanBins", 4)
    registry.seed_control(store)
    res0 = plan(base, today=TODAY)
    assert simple(res0, "K@F1") == [("2026-11-10", 110.0)], "Ignore: lot for lot"
    ctl(base, "OrderPolicy", "Kanban", "maximum_usage", "Kanban")
    res = plan(base, today=TODAY)
    assert simple(res, "K@F1") == [("2026-11-10", 10.0)] + [("2026-11-10", 25.0)] * 4
    gap = [p for p in res.nodes["K@F1"].planned if p.get("exception")]
    assert len(gap) == 1 and gap[0]["exception"] == "kanban" and gap[0]["qty"] == 10.0
    assert res.summary()["planned"] == 4 and res.nodes["K@F1"].exceptions() == {"kanban": 1}
    assert events(res, "K@F1", "planned") == [("2026-11-10", "planned", 25.0, f"PO:K@F1:{i}") for i in range(4)]
    # no cap: five bins; a receipt uses up bin room
    base.set("PartSource", k, "KanbanBins", 0)
    assert simple(plan(base, today=TODAY), "K@F1") == [("2026-11-10", 25.0)] * 5
    base.set("PartSource", k, "KanbanBins", 4)
    receipt(store, "R1", "K", 30.0, "2026-11-05")
    base._bump()
    res = plan(base, today=TODAY)
    assert simple(res, "K@F1") == [("2026-11-10", 25.0), ("2026-11-10", 25.0), ("2026-11-10", 30.0)], \
        "need 80 after the receipt; room for 2 bins (100 - 30 = 70); 30 short"
    assert [p["exception"] for p in res.nodes["K@F1"].planned if p["qty"] == 30.0] == ["kanban"]
    # a kanban gap row is never exploded
    store2, base2 = build(H, parts=[one(H, "P", "Make", 0), one(H, "C", lead=0)], boms=[H.mk_bom("B1", "P", "C", qty_per=1.0)])
    order(store2, "D1", "P", 110.0, "2026-11-10")
    s2 = store2.table("PartSource")
    kk = s2.idx_of("AUTO-P@F1")
    s2.set(kk, "OrderPolicy", "Kanban")
    s2.set(kk, "KanbanBinQty", 25.0)
    s2.set(kk, "KanbanBins", 4)
    registry.seed_control(store2)
    ctl(base2, "OrderPolicy", "Kanban", "maximum_usage", "Kanban")
    res = plan(base2, today=TODAY)
    assert sum(e["qty"] for e in res.nodes["C@F1"].events if e["kind"] == "demand") == 100.0
    # BinQty 0 = no kanban; incremental == cold
    ip = IncrementalPlanner(base, TODAY)
    ip.full()
    for col, v in (("KanbanBinQty", 40.0), ("KanbanBins", 2), ("KanbanBinQty", 0.0), ("KanbanBinQty", 25.0),
                   ("KanbanBins", 4)):
        ip.apply_change("PartSource", k, col, v)
        cmp_cold(H, ip, base, f"{col}={v}")
    assert simple(ip.result(), "K@F1")[0] == ("2026-11-10", 25.0)


def test_days_supply_rule_by_period_aligns_the_window_to_fixed_periods(H):
    store, base = build(H, parts=[one(H, "D", lead=0)])
    for i, due in enumerate(("2026-11-11", "2026-11-16", "2026-11-19"), start=1):
        order(store, f"D{i}", "D", 30.0, due)
    src = store.table("PartSource")
    src.set(src.idx_of("AUTO-D@F1"), "OrderPolicy", "DS7")
    registry.seed_control(store)
    ctl(base, "OrderPolicy", "DS7", "days_supply", 7)
    assert simple(plan(base, today=TODAY), "D@F1") == [("2026-11-11", 60.0), ("2026-11-19", 30.0)], "FromDemand"
    ctl(base, "OrderPolicy", "DS7", "days_supply_rule", "ByPeriod")
    assert simple(plan(base, today=TODAY), "D@F1") == [("2026-11-11", 30.0), ("2026-11-16", 30.0), ("2026-11-19", 30.0)], \
        "periods of 7 days from today end 11-11, 11-18, 11-25"
    base.set("IndependentDemand", base.idx_of("IndependentDemand", "D3"), "DueDate", "2026-11-18")
    assert simple(plan(base, today=TODAY), "D@F1") == [("2026-11-11", 30.0), ("2026-11-16", 60.0)]
    ctl(base, "OrderPolicy", "DS7", "days_supply_rule", "FromDemand")
    assert simple(plan(base, today=TODAY), "D@F1") == [("2026-11-11", 90.0)], "11-11 + 7 covers 11-16 and 11-18"


# =============================================================================
# defaults on the synthetic preset, and the API
# =============================================================================

def test_defaults_reproduce_the_v16_plan_on_synth(H):
    store = H.synth_store("small", seed=42)
    registry.seed_control(store)
    base = H.base_scenario(store)
    res = plan(base, today=TODAY)
    for t in ("AllocationDecision", "MlsDecision"):
        assert base.rows(t) == []
    assert all(e["kind"] != "unmet" for nr in res.nodes.values() for e in nr.events)
    assert all("pool" not in p and "request_late_days" not in p for nr in res.nodes.values() for p in nr.planned)
    assert res.where_used(0) == [] and all("segments" not in v for v in res.pegging().values())
    part = store.table("Part")
    assert set(part.cols["MultiLevelSearchRule"]) == {"Default"} and set(part.cols["IncrementalRule"]) == {"Off"}
    assert store.table("MultiLevelSearchRule").cols["value"] == ["Default"]
    assert store.table("Allotment").n == 0


@pytest.fixture(scope="module")
def api(tmp_path_factory):
    """An administrator TestClient on an isolated engine with the small preset
    loaded; every state path is redirected like tests/test_api_v7.py::env."""
    import app as appmod
    import auth
    import persist
    from fastapi.testclient import TestClient

    d = tmp_path_factory.mktemp("wave3_api")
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
    yield c
    mp.undo()


def test_api_serves_atp_ctp_the_wave_3_tables_and_the_seeds(api):
    tables = {t["name"]: t for t in api.get("/api/tables").json()["tables"]}
    for name in ("Allotment", "AllocationDecision", "MlsDecision"):
        assert tables[name]["layer"] == "input", name
    for name in ("AllocationDecision", "MlsDecision"):
        assert tables[name]["engine_output"] is True
    for name in ("ATP", "Allocation", "WhereUsedDemand", "WhereUsedSupply"):
        assert tables[name]["layer"] == "calculated" and tables[name]["columns"] == COLUMNS[name], name
    t = api.get("/api/table/MultiLevelSearchRule", params={"sid": "s0"}).json()
    assert t["layer"] == "control" and t["editable"] and t["total"] == 1
    atp_t = api.get("/api/table/ATP", params={"sid": "s0", "limit": 5}).json()
    assert atp_t["total"] > 0 and atp_t["columns"] == COLUMNS["ATP"]
    node = atp_t["rows"][0][0]
    # ATP and CTP on one scenario
    r = api.post("/api/scenario/s0/atp", json={"node": node, "qty": 1.0, "date": "2027-01-15"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert {"available", "by_date", "source", "feasible", "shortfall"} <= set(j) and j["sid"] == "s0"
    assert all({"date", "qty"} <= set(b) for b in j["by_date"])
    part, _, site = node.partition("@")
    r = api.post("/api/scenario/s0/ctp", json={"part": part, "site": site, "qty": 5.0, "due_date": "2027-01-15"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert {"promise_date", "late_days", "request_late_days", "segments", "bottlenecks", "feasible"} <= set(j)
    assert sum(s["qty"] for s in j["segments"]) == 5.0 and j["sid"] == "s0"
    r2 = api.post("/api/scenario/s0/ctp", json={"node": node, "qty": 5.0, "date": "2027-01-15"})
    assert r2.status_code == 200 and r2.json()["promise_date"] == j["promise_date"]
    assert api.post("/api/scenario/s0/atp", json={"node": node, "qty": 0, "date": "2027-01-15"}).status_code == 400
    assert api.post("/api/scenario/s0/atp", json={"node": "NOPE@X", "qty": 1, "date": "2027-01-15"}).status_code == 404
    assert api.post("/api/scenario/s0/ctp", json={"node": "NOPE@X", "qty": 1, "date": "2027-01-15"}).status_code == 404
    assert api.post("/api/scenario/s0/atp", json={"qty": 1, "date": "2027-01-15"}).status_code == 400
    assert api.post("/api/scenario/s0/atp", json={"node": node, "qty": 1, "date": "nope"}).status_code == 400
    # the node endpoint carries the wave-3 keys
    n = api.get("/api/scenario/s0/node", params={"node": node}).json()
    assert n["unmet"] == 0.0 and n["allocations"] == [] and n["mls_decisions"] == []
    # the seeds: Capacity and Promising workbooks, the overload KPI tile
    out = api.get("/api/workbooks").json()
    books = {w["id"]: w for w in out["workbooks"]}
    sheets = {w["id"]: w for w in out["worksheets"]}
    assert books["wb_capacity"]["name"] == "Capacity" and books["wb_capacity"]["sheets"] == [
        "ws_capacity_load", "ws_load_by_week", "ws_overloaded"]
    assert books["wb_promising"]["name"] == "Promising" and books["wb_promising"]["sheets"] == [
        "ws_atp", "ws_allocation_dec", "ws_where_used_demand"]
    assert sheets["ws_capacity_load"]["source"] == "CapacityLoad" and sheets["ws_capacity_load"]["sort"] == {
        "col": "overload", "desc": True}
    assert sheets["ws_load_by_week"]["kind"] == "crosstab" and sheets["ws_load_by_week"]["crosstab"]["rows"] == ["constraint"]
    assert sheets["ws_load_by_week"]["crosstab"]["cols"] == ["bucket"]
    assert [v["col"] for v in sheets["ws_load_by_week"]["crosstab"]["values"]] == ["load", "available"]
    tile = next(t for t in books["wb4"]["tiles"] if t["worksheet"] == "ws_overloaded")
    assert tile == {"worksheet": "ws_overloaded", "w": 3, "h": 1, "title": "Overloaded constraints"}
    assert sheets["ws_overloaded"]["viz"] == "kpi"
    for wid in ("ws_capacity_load", "ws_atp", "ws_allocation_dec", "ws_where_used_demand", "ws_overloaded"):
        r = api.post("/api/worksheet/run", json={"sid": "s0", "worksheet": sheets[wid]})
        assert r.status_code == 200, (wid, r.text)
    r = api.post("/api/worksheet/crosstab", json={"sid": "s0", "worksheet": sheets["ws_load_by_week"]})
    assert r.status_code == 200, r.text
    kpi = api.post("/api/worksheet/run", json={"sid": "s0", "worksheet": sheets["ws_overloaded"]}).json()
    # The tile counts the distinct constraints carrying overload. It cannot assert zero: the synthetic
    # ConstraintAvailable.Rate is undersized (CONTRACTS 63.1 / 64.9), and tests/test_wave2.py needs a bucket
    # to stay overloaded so that flipping ConstraintType to Constrained writes ConstraintDeferral rows.
    # So pin the tile against the table it reads, not against a calibration the data does not have yet.
    cap = api.get("/api/table/CapacityLoad", params={"sid": "s0", "limit": 100000}).json()
    ci, oi = cap["columns"].index("constraint"), cap["columns"].index("overload")
    want = len({r[ci] for r in cap["rows"] if (r[oi] or 0) > 0})
    assert want > 0 and kpi["series"][0]["value"] == want, "the tile counts distinct overloaded constraints"
    # the knobs API lists the wave-3 family counts
    j = api.get("/api/knobs").json()
    flat = {k["name"]: k for f in j["families"] for k in f["knobs"]}
    assert flat["MultiLevelSearchRule.ProcessingRule"]["current"] == {"Default": "Ignore"}
    assert flat["GlobalSetting.PeggingDepth"]["current"] == 0 and flat["GlobalSetting.MlsCandidates"]["current"] == 6
    assert flat["PartType.SupplyShareRule"]["status"] == "implemented" and flat["PartType.SupplyShareRule"]["wave"] == 3
