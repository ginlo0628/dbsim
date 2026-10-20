# -*- coding: utf-8 -*-
"""v16 acceptance (CONTRACTS.md section 63): capacity, substitution,
co-products, expiry, and the wave-1 housekeeping of section 63.6.

Hand-computed networks, one or two per rule: LoadOnly loads and the
CapacityLoad table, Constrained deferral (order, determinism, the iteration
cap, the overload left behind), substitution that never exceeds the lender's
excess (Primary / OnHand preference, Interchangeable, the excess fence), the
BOM-level OptionRatio split by Target and sequence, co-product receipts, FEFO
netting with scrap and minimum shelf life, and decisions as data (own rows per
scenario, never committed, cold == incremental). Defaults reproduce the v15
plan on every network and on the synthetic preset.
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

F1 = "F1"


# ----------------------------------------------------------------- builders

def build(H, **kw):
    store, base = H.build_scn(**kw)
    t = store.table("Part")
    for i in range(t.n):
        t.set(i, "SafetyStockPolicy", "Default")
    registry.seed_control(store)
    return store, base


def ctl(sc, table, value, col, v):
    """Set one control cell by the row's governed value THROUGH the scenario,
    so the light caches refresh after a plan; a missing row is inserted."""
    idx = sc.idx_of(table, str(value))
    if idx is None:
        idx = sc.insert(table, registry.policy_row(table, value))
    sc.set(table, idx, col, v)


def constraint(store, name, typ, rate, nodes, site=F1, factor=1.0, fixed=0.0, date="2026-10-01"):
    """One constraint of ``typ`` with a flat daily ``rate`` loaded by ``nodes``
    (part names at ``site``); seeds its ConstraintType row from the value."""
    store.table("Constraint").append({"id": f"C-{name}", "Name": name, "Site": site, "Type": typ, "Calendar": ""})
    store.table("ConstraintAvailable").append({"id": f"CA-{name}", "ConstraintName": name, "Site": site,
                                               "Date": date, "Rate": rate})
    for n in nodes:
        f, fx = (factor, fixed) if not isinstance(factor, dict) else factor[n]
        store.table("SourceConstraint").append({"id": f"SC-{name}-{n}", "PartName": n, "Site": site,
                                                "ConstraintName": name, "ConstraintSite": site,
                                                "ConstraintFactor": f, "FixedConstraintFactor": fx})
    registry.seed_control(store)


def alternate(store, primary, substitute, typ, seq=1, site=F1, d_in=None, d_out=None):
    store.table("AlternatePart").append({"id": f"AP-{primary}-{substitute}", "PrimaryPartName": primary,
                                         "PrimaryPartSite": site, "SubstitutePartName": substitute,
                                         "SubstitutePartSite": site, "Sequence": seq, "Type": typ,
                                         "EffectiveInDate": d_in, "EffectiveOutDate": d_out})
    registry.seed_control(store)


def onhand(store, part, qty, expiry=None, rid=None, site=F1, typ="Available"):
    store.table("OnHand").append({"id": rid or f"OH-{part}-{expiry or 'none'}", "PartName": part, "Site": site,
                                  "Type": typ, "Location": "MAIN", "Quantity": float(qty), "ExpiryDate": expiry})


def receipt(store, rid, part, qty, due, expiry=None, site=F1, typ="PO"):
    store.table("ScheduledReceipt").append({"id": rid, "Id": rid, "Line": "1", "Site": site, "Type": typ,
                                            "PartName": part, "Status": "Open", "Supplier": "INTERNAL",
                                            "StartDate": due, "DueDate": due, "Quantity": float(qty),
                                            "ExpiryDate": expiry})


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


def one(H, name, typ="Buy", lead=0, **kw):
    return H.mk_part(name, F1, type=typ, lead_time=lead, **kw)


# =============================================================================
# 63 preamble: decisions as data
# =============================================================================

def test_decision_tables_are_planning_rows_of_the_scenario_alone(H):
    """The two decision tables exist as schema / registry tables; a scenario
    sees only its own rows, a branch inherits none, commit carries none, the
    delta statistics ignore them, and a cold plan rewrites them."""
    from core.scenario import DECISION_TABLES, LIGHT_TABLES, PLANNING_TABLES
    # section 64 adds AllocationDecision / MlsDecision to the two of section 63
    assert DECISION_TABLES == {"ConstraintDeferral", "SubstitutionDecision", "AllocationDecision", "MlsDecision"}
    assert DECISION_TABLES <= PLANNING_TABLES <= LIGHT_TABLES
    for t in DECISION_TABLES:
        assert registry.TABLES[t]["layer"] == "input" and not registry.TABLES[t]["editable"]
    assert set(gp.table for gp in global_.GLOBAL_PASSES) == DECISION_TABLES
    assert [gp.table for gp in global_.GLOBAL_PASSES[:2]] == sorted(DECISION_TABLES - {"AllocationDecision", "MlsDecision"})

    store, base = build(H, parts=[one(H, "A", lead=2), one(H, "B", lead=2)],
                        demands=[H.mk_demand("D1", "A", 100.0, "2026-11-10", priority=1),
                                 H.mk_demand("D2", "B", 100.0, "2026-11-11", priority=2),
                                 H.mk_demand("D3", "A", 50.0, "2026-11-12", priority=1)])
    constraint(store, "K", "Constrained", 20.0, ("A", "B"))
    ctl(base, "OrderPriority", "2", "planning_priority", 200)
    cells = base.delta_cells()
    res = plan(base, today=TODAY)
    rows = decisions(base, "ConstraintDeferral")
    assert len(rows) == 1 and rows[0]["node"] == "B@F1"
    assert base.delta_cells() == cells == 1, "decision rows are not scenario edits (the ctl cell is)"
    assert base.touched_nodes() == set() and base.touched_control()
    br = base.branch("child")
    assert br.rows("ConstraintDeferral") == [], "a branch starts without its parent's decisions"
    res_br = plan(br, today=TODAY)
    H.assert_plans_equal(res, res_br, label="child cold plan", names=("base", "child"))
    assert decisions(br, "ConstraintDeferral") == rows
    assert base.rows("ConstraintDeferral") != br.rows("ConstraintDeferral"), "own row indices"
    assert br.commit() == {"cells": 0, "rows": 0}, "decisions never commit"
    assert decisions(base, "ConstraintDeferral") == rows
    # a cold plan clears and rewrites the rows (two decision-epoch bumps) and
    # lands on the same rows; the decision epoch never touches the others
    de, fe, ce = base.depoch, base.fepoch, base.epoch
    plan(base, today=TODAY)
    assert base.depoch > de and (base.fepoch, base.epoch) == (fe, ce)
    assert decisions(base, "ConstraintDeferral") == rows
    # a planner branch warmed from its parent copies the parent's decisions
    from engine.passes.promise import clone_planner
    ip = IncrementalPlanner(base, TODAY)
    ip.full()
    br2 = base.branch("warm")
    ip2 = clone_planner(ip, br2)
    assert decisions(br2, "ConstraintDeferral") == rows
    ip2.apply_change("IndependentDemand", br2.idx_of("IndependentDemand", "D1"), "Quantity", 10.0)
    inc = H.decision_snapshot(br2)
    H.assert_plans_equal(ip2.result(), plan(br2, today=TODAY), label="warm branch")
    H.assert_decisions_equal(inc, H.decision_snapshot(br2), label="warm branch")


# =============================================================================
# 63.1 capacity
# =============================================================================

def _cap_net(H, typ="LoadOnly", rate=20.0):
    """A (lead 2): 100 @11-10 (release 11-08, week of 11-02) and 50 @11-12
    (release 11-10, week of 11-09); B (lead 2): 100 @11-11 (release 11-09,
    week of 11-09). A loads 1 per unit, B 0.5 per unit + 10 fixed."""
    store, base = build(H, parts=[one(H, "A", lead=2), one(H, "B", lead=2)],
                        demands=[H.mk_demand("D1", "A", 100.0, "2026-11-10", priority=1),
                                 H.mk_demand("D2", "B", 100.0, "2026-11-11", priority=2),
                                 H.mk_demand("D3", "A", 50.0, "2026-11-12", priority=1)])
    constraint(store, "K", typ, rate, ("A", "B"), factor={"A": (1.0, 0.0), "B": (0.5, 10.0)})
    ctl(base, "OrderPriority", "2", "planning_priority", 200)
    return store, base


def test_load_only_loads_match_the_hand_sum_and_leave_the_plan_alone(H):
    store, base = _cap_net(H, "LoadOnly")
    assert store.table("ConstraintType").cols["processing_rule"] == ["LoadOnly"], "seeded from the value"
    res = plan(base, today=TODAY)
    # the plan is the unconstrained plan
    br = base.branch("off")
    br.set("ConstraintType", br.idx_of("ConstraintType", "LoadOnly"), "processing_rule", "Unconstrained")
    H.assert_plans_equal(res, plan(br, today=TODAY), label="LoadOnly == Unconstrained")
    assert plan(br, today=TODAY).capacity == {}, "Unconstrained: nothing is loaded"
    # loads by release week: A 100 in the week of 11-02; A 50 + B (100 x .5 + 10) in the week of 11-09
    assert res.capacity == {"K@F1": {"2026-11-02": {"available": 140.0, "load": 100.0},
                                     "2026-11-09": {"available": 140.0, "load": 110.0}}}
    assert decisions(base, "ConstraintDeferral") == []
    rows, total, cols = materialize(base, IncrementalPlanner(base, TODAY), "CapacityLoad", limit=None)
    assert cols == COLUMNS["CapacityLoad"] and total == 2
    assert rows == [["K@F1", "F1", "2026-11-02", 140.0, 100.0, 0.7143, 0.0],
                    ["K@F1", "F1", "2026-11-09", 140.0, 110.0, 0.7857, 0.0]]
    rows, _, cols = materialize(base, IncrementalPlanner(base, TODAY), "PlannedOrder", limit=None)
    assert cols == COLUMNS["PlannedOrder"]
    assert {r[cols.index("constraint")] for r in rows} == {"K@F1"}
    # a month bucket sums the whole month: 30 days x 20, both loads
    br.set("ConstraintType", br.idx_of("ConstraintType", "LoadOnly"), "processing_rule", "LoadOnly")
    br.set("ConstraintType", br.idx_of("ConstraintType", "LoadOnly"), "bucket", "month")
    assert plan(br, today=TODAY).capacity == {"K@F1": {"2026-11-01": {"available": 600.0, "load": 210.0}}}
    # a rate change from a date: 10/day before 11-05, 20/day after -> 3 x 10 + 4 x 20
    br.set("ConstraintType", br.idx_of("ConstraintType", "LoadOnly"), "bucket", "week")
    br.set("ConstraintAvailable", br.idx_of("ConstraintAvailable", "CA-K"), "Rate", 10.0)
    br.insert("ConstraintAvailable", {"id": "CA-K2", "ConstraintName": "K", "Site": F1, "Date": "2026-11-05",
                                      "Rate": 20.0})
    cap = plan(br, today=TODAY).capacity["K@F1"]
    assert cap["2026-11-02"]["available"] == 110.0 and cap["2026-11-09"]["available"] == 140.0
    # the overload column: 1000 of load against 140 a week stays where it is
    store2, base2 = build(H, parts=[one(H, "A", lead=2)], demands=[H.mk_demand("D1", "A", 1000.0, "2026-11-10")])
    constraint(store2, "K", "Constrained", 20.0, ("A",))
    res2 = plan(base2, today=TODAY)
    assert simple(res2, "A@F1") == [("2026-11-10", 1000.0)] and decisions(base2, "ConstraintDeferral") == []
    assert res2.overloaded() == [("K@F1", "2026-11-02", 860.0)]
    rows, _, cols = materialize(base2, IncrementalPlanner(base2, TODAY), "CapacityLoad", limit=None)
    assert rows == [["K@F1", "F1", "2026-11-02", 140.0, 1000.0, 7.1429, 860.0]]


def test_constrained_defers_the_least_urgent_latest_order_to_the_first_free_bucket(H):
    """Week of 11-09 carries A 50 (priority 100, receipt 11-12) and B 60
    (priority 200, receipt 11-11): 110 <= 140, no overload. With rate 10/day
    (70 a week) B goes first: its 60 moves to the week of 11-16 (room 70),
    release 11-16, receipt 11-18, 7 days late against its need date."""
    store, base = _cap_net(H, "Constrained", rate=20.0)
    res = plan(base, today=TODAY)
    assert decisions(base, "ConstraintDeferral") == []
    br = base.branch("tight")
    br.set("ConstraintAvailable", br.idx_of("ConstraintAvailable", "CA-K"), "Rate", 10.0)
    res = plan(br, today=TODAY)
    assert planned(res, "A@F1") == [("2026-11-10", 100.0, "2026-11-08", 0, "D1", ""),
                                    ("2026-11-12", 50.0, "2026-11-10", 0, "D3", "")], "A 100 overloads 70 but fits nowhere"
    assert planned(res, "B@F1") == [("2026-11-18", 100.0, "2026-11-16", 7, "D2", "")]
    assert decisions(br, "ConstraintDeferral") == [
        {"id": "CD:K@F1:PO:B@F1:0", "po_ref": "PO:B@F1:0", "node": "B@F1", "constraint": "K@F1",
         "from_bucket": "2026-11-09", "to_bucket": "2026-11-16", "qty": 100.0}]
    assert res.capacity["K@F1"] == {"2026-11-02": {"available": 70.0, "load": 100.0},
                                    "2026-11-09": {"available": 70.0, "load": 50.0},
                                    "2026-11-16": {"available": 70.0, "load": 60.0}}
    assert res.overloaded() == [("K@F1", "2026-11-02", 30.0)]
    # the deferred order's planned event moved with it; the balance dips in between
    assert events(res, "B@F1", "planned") == [("2026-11-18", "planned", 100.0, "PO:B@F1:0")]
    rows = {r["bucket"]: r for r in res.node_table("B@F1", "week")}
    assert rows["2026-11-09"]["projected"] == -100.0 and rows["2026-11-16"]["planned_receipt"] == 100.0
    # with equal priorities the latest receipt goes first: A's 11-12 order
    ctl(base, "OrderPriority", "2", "planning_priority", 100)
    res = plan(br, today=TODAY)
    assert [r["po_ref"] for r in decisions(br, "ConstraintDeferral")] == ["PO:A@F1:1"]
    assert planned(res, "A@F1")[1] == ("2026-11-18", 50.0, "2026-11-16", 6, "D3", "")
    # determinism: the same scenario planned again, and a fresh copy, agree
    rows1 = decisions(br, "ConstraintDeferral")
    plan(br, today=TODAY)
    assert decisions(br, "ConstraintDeferral") == rows1
    store2, base2 = _cap_net(H, "Constrained", rate=10.0)
    ctl(base2, "OrderPriority", "2", "planning_priority", 100)
    assert decisions(base2, "ConstraintDeferral") == [] and plan(base2, today=TODAY)
    assert decisions(base2, "ConstraintDeferral") == rows1


def test_constrained_iterations_cascade_and_the_cap_bounds_them(H):
    """CX (demand 11-18) and CP (demand 11-20) load the week of 11-16 with 200
    against 140; CP's child CC (lead 6) sits in the week of 11-09. Round 1
    defers CP (latest receipt) to the week of 11-23; its new release pulls CC
    into the week of 11-16, which overloads again, so round 2 defers CC to
    the week of 11-30 (the week of 11-23 only has room for 40). Round 3 finds
    nothing new. With ConstraintIterations = 1 only CP moves."""
    store, base = build(H, parts=[one(H, "CP", "Make", 1), one(H, "CC", lead=6), one(H, "CX", lead=1)],
                        boms=[H.mk_bom("B1", "CP", "CC", qty_per=1.0)],
                        demands=[H.mk_demand("D1", "CP", 100.0, "2026-11-20"),
                                 H.mk_demand("D2", "CX", 100.0, "2026-11-18")])
    constraint(store, "K", "Constrained", 20.0, ("CP", "CC", "CX"))
    res = plan(base, today=TODAY)
    assert planned(res, "CP@F1") == [("2026-11-24", 100.0, "2026-11-23", 4, "D1", "")]
    assert planned(res, "CC@F1") == [("2026-12-06", 100.0, "2026-11-30", 13, "D1", "")]
    assert planned(res, "CX@F1") == [("2026-11-18", 100.0, "2026-11-17", 0, "D2", "")]
    assert {(r["po_ref"], r["from_bucket"], r["to_bucket"]) for r in decisions(base, "ConstraintDeferral")} == {
        ("PO:CP@F1:0", "2026-11-16", "2026-11-23"), ("PO:CC@F1:0", "2026-11-16", "2026-11-30")}
    assert res.overloaded() == []
    br = base.branch("one round")
    br.set("GlobalSetting", br.idx_of("GlobalSetting", "default"), "constraint_iterations", 1)
    res1 = plan(br, today=TODAY)
    assert planned(res1, "CP@F1") == planned(res, "CP@F1")
    assert planned(res1, "CC@F1") == [("2026-11-23", 100.0, "2026-11-17", 0, "D1", "")], "no second round"
    assert [r["po_ref"] for r in decisions(br, "ConstraintDeferral")] == ["PO:CP@F1:0"]
    assert res1.overloaded() == [("K@F1", "2026-11-16", 60.0)], "the overload the cap left behind"
    # the cap is a knob: 2 rounds already reach the fixed point
    br.set("GlobalSetting", br.idx_of("GlobalSetting", "default"), "constraint_iterations", 2)
    H.assert_plans_equal(plan(br, today=TODAY), res, label="two rounds suffice")
    # incremental == cold, decisions included, through the cascade
    ip = IncrementalPlanner(base, TODAY)
    ip.full()
    for table, rid, col, v in (("IndependentDemand", "D2", "Quantity", 30.0),
                               ("IndependentDemand", "D2", "Quantity", 100.0),
                               ("ConstraintAvailable", "CA-K", "Rate", 15.0),
                               ("SourceConstraint", "SC-K-CC", "ConstraintFactor", 0.2),
                               ("Constraint", "C-K", "Type", "Nope")):
        ip.apply_change(table, base.idx_of(table, rid), col, v)
        inc = H.decision_snapshot(base)
        H.assert_plans_equal(ip.result(), plan(base, today=TODAY), label=f"{rid}.{col}={v}")
        H.assert_decisions_equal(inc, H.decision_snapshot(base), label=f"{rid}.{col}={v}")
    assert decisions(base, "ConstraintDeferral") == [], "an unknown type is Unconstrained"


def test_constrained_month_bucket_and_the_knob_controls(H):
    store, base = build(H, parts=[one(H, "CP", "Make", 1), one(H, "CC", lead=6), one(H, "CX", lead=1)],
                        boms=[H.mk_bom("B1", "CP", "CC", qty_per=1.0)],
                        demands=[H.mk_demand("D1", "CP", 100.0, "2026-11-20"),
                                 H.mk_demand("D2", "CX", 100.0, "2026-11-18")])
    constraint(store, "K", "Constrained", 20.0, ("CP", "CC", "CX"))
    br = base.branch("month")
    br.set("ConstraintType", br.idx_of("ConstraintType", "Constrained"), "bucket", "month")
    res = plan(br, today=TODAY)
    assert decisions(br, "ConstraintDeferral") == [], "300 of load against 600 a month"
    assert res.capacity["K@F1"] == {"2026-11-01": {"available": 600.0, "load": 300.0}}
    assert all(p["late_days"] == 0 for n in res.nodes.values() for p in n.planned)
    # the registry: the knobs exist, are implemented and governed as section 63.1 says
    for name in ("ConstraintType.ProcessingRule", "ConstraintType.Bucket", "GlobalSetting.ConstraintIterations"):
        assert knobs.KNOBS[name].status == "implemented" and knobs.KNOBS[name].wave == 2
    assert knobs.KNOBS["GlobalSetting.ConstraintIterations"].default == 5
    assert registry.ENUMS[("ConstraintType", "processing_rule")] == ["Unconstrained", "LoadOnly", "Constrained"]


# =============================================================================
# 63.2 substitution
# =============================================================================

def _sub_net(H, typ="Substitute", pri_type="Buy", sub_type="Buy"):
    """P: 100 @11-10. S: 80 on hand, 40 receipt @11-15, 30 own demand @11-20.
    S's excess on 11-10: Primary = min(80, 80 + 40 - 30) = 80; OnHand = 50."""
    store, base = build(H, parts=[one(H, "P", pri_type, 1), one(H, "S", sub_type, 1, onhand=80.0)],
                        demands=[H.mk_demand("D1", "P", 100.0, "2026-11-10"),
                                 H.mk_demand("D2", "S", 30.0, "2026-11-20")],
                        supplies=[H.mk_supply("R1", "S", 40.0, "2026-11-15")])
    alternate(store, "P", "S", typ)
    return store, base


def test_substitution_moves_the_shortage_without_exceeding_the_excess(H):
    store, base = _sub_net(H, "ALT")
    res0 = plan(base, today=TODAY)
    assert simple(res0, "P@F1") == [("2026-11-10", 100.0)] and decisions(base, "SubstitutionDecision") == []
    ctl(base, "AlternatePartType", "ALT", "processing_rule", "Substitute")
    res = plan(base, today=TODAY)
    assert simple(res, "P@F1") == [("2026-11-10", 20.0)]
    assert events(res, "P@F1", "demand") == [("2026-11-10", "demand", 20.0, "D1")]
    assert events(res, "S@F1", "demand") == [("2026-11-10", "demand", 80.0, "SUB:D1"), ("2026-11-20", "demand", 30.0, "D2")]
    assert res.nodes["S@F1"].planned == [], "the lender never pays with a planned order"
    assert decisions(base, "SubstitutionDecision") == [
        {"id": "SD:P@F1>S@F1:2026-11-10:D1", "demand_ref": "D1", "from_node": "P@F1", "to_node": "S@F1",
         "date": "2026-11-10", "qty": 80.0, "peg": "D1"}]
    assert all(e["peg"] == "D1" for e in res.nodes["S@F1"].events if e["ref"] == "SUB:D1"), "peg travels"
    # OnHand preference: only the 80 on hand minus the 30 own demand
    ctl(base, "PartType", "Buy", "substitution_preference", "OnHand")
    res = plan(base, today=TODAY)
    assert simple(res, "P@F1") == [("2026-11-10", 50.0)] and res.nodes["S@F1"].planned == []
    assert decisions(base, "SubstitutionDecision")[0]["qty"] == 50.0
    ctl(base, "PartType", "Buy", "substitution_preference", "Primary")
    # the lender's own later demand bounds the excess: 30 -> 100 leaves 20 to lend
    br = base.branch("greedy S")
    br.set("IndependentDemand", br.idx_of("IndependentDemand", "D2"), "Quantity", 100.0)
    res = plan(br, today=TODAY)
    assert simple(res, "P@F1") == [("2026-11-10", 80.0)] and res.nodes["S@F1"].planned == []
    # one-way: S short, P rich -> nothing moves under Substitute, 60 under Interchangeable
    store2, base2 = build(H, parts=[one(H, "P", lead=1, onhand=60.0), one(H, "S", lead=1)],
                          demands=[H.mk_demand("D1", "S", 100.0, "2026-11-10")])
    alternate(store2, "P", "S", "ALT")
    ctl(base2, "AlternatePartType", "ALT", "processing_rule", "Substitute")
    assert simple(plan(base2, today=TODAY), "S@F1") == [("2026-11-10", 100.0)]
    ctl(base2, "AlternatePartType", "ALT", "processing_rule", "Interchangeable")
    res = plan(base2, today=TODAY)
    assert simple(res, "S@F1") == [("2026-11-10", 40.0)] and res.nodes["P@F1"].planned == []
    assert events(res, "P@F1", "demand") == [("2026-11-10", "demand", 60.0, "SUB:D1")]


def test_excess_fence_effectivity_and_incremental_equivalence(H):
    store, base = _sub_net(H, "ALT")
    ctl(base, "AlternatePartType", "ALT", "processing_rule", "Substitute")
    # the lender's type says Fence: the 11-10 shortage is 33 days out
    ctl(base, "PartType", "Buy", "excess_rule", "Fence")
    assert simple(plan(base, today=TODAY), "P@F1") == [("2026-11-10", 100.0)], "ExcessFence 0 = today only"
    store.table("Part").set(store.table("Part").idx_of("S@F1"), "ExcessFence", 40)
    assert simple(plan(base, today=TODAY), "P@F1") == [("2026-11-10", 20.0)]
    store.table("Part").set(store.table("Part").idx_of("S@F1"), "ExcessFence", 30)
    assert simple(plan(base, today=TODAY), "P@F1") == [("2026-11-10", 100.0)], "today + 30 = 11-07 < 11-10"
    ctl(base, "PartType", "Buy", "excess_rule", "Ignore")
    # the pair's effectivity window
    ap = base.idx_of("AlternatePart", "AP-P-S")
    base.set("AlternatePart", ap, "EffectiveInDate", "2026-11-11")
    assert simple(plan(base, today=TODAY), "P@F1") == [("2026-11-10", 100.0)]
    base.set("AlternatePart", ap, "EffectiveInDate", "2026-11-10")
    base.set("AlternatePart", ap, "EffectiveOutDate", "2026-11-10")
    assert simple(plan(base, today=TODAY), "P@F1") == [("2026-11-10", 100.0)]
    base.set("AlternatePart", ap, "EffectiveOutDate", None)
    assert simple(plan(base, today=TODAY), "P@F1") == [("2026-11-10", 20.0)]
    # incremental == cold with the decisions, through edits on both sides
    ip = IncrementalPlanner(base, TODAY)
    ip.full()
    for table, rid, col, v in (("IndependentDemand", "D1", "Quantity", 60.0),
                               ("IndependentDemand", "D2", "Quantity", 90.0),
                               ("ScheduledReceipt", "R1", "Quantity", 10.0),
                               ("Part", "S@F1", "ExcessFence", 5),
                               ("PartType", "Buy", "excess_rule", "Fence"),
                               ("AlternatePart", "AP-P-S", "EffectiveInDate", "2026-12-01"),
                               ("AlternatePartType", "ALT", "processing_rule", "Ignore")):
        ip.apply_change(table, base.idx_of(table, rid), col, v)
        inc = H.decision_snapshot(base)
        H.assert_plans_equal(ip.result(), plan(base, today=TODAY), label=f"{rid}.{col}={v}")
        H.assert_decisions_equal(inc, H.decision_snapshot(base), label=f"{rid}.{col}={v}")
    assert decisions(base, "SubstitutionDecision") == []


def test_bom_level_substitute_group_splits_by_target_or_sequence(H):
    """ASM 100 @11-20 -> C1 (seq 1, Target 70) and C2 (seq 2, Target 30) in
    group G. Ignore: both get 100. OptionRatio: 70 / 30; blank Targets: all
    to the lowest sequence. Substitute: all to C1, and C2's 40 on hand covers
    40 of C1's shortage through the global pass."""
    store, base = build(H, parts=[one(H, "ASM", "Make", 1), one(H, "C1", lead=1), one(H, "C2", lead=1, onhand=40.0)],
                        boms=[H.mk_bom("GB1", "ASM", "C1", qty_per=1.0), H.mk_bom("GB2", "ASM", "C2", qty_per=1.0)],
                        demands=[H.mk_demand("D1", "ASM", 100.0, "2026-11-20")])
    bom = store.table("BillOfMaterial")
    for bid, seq, tgt in (("GB1", 1, 70.0), ("GB2", 2, 30.0)):
        bom.set(bom.idx_of(bid), "SubstituteGroup", "G")
        bom.set(bom.idx_of(bid), "SubstitutionSequence", seq)
        bom.set(bom.idx_of(bid), "Target", tgt)
    store.table("SubstituteGroup").append({"id": "SG-G", "Value": "G", "Site": F1, "Type": "SG"})
    registry.seed_control(store)
    assert store.table("SubstituteGroupType").cols["processing_rule"] == ["Ignore"]
    res = plan(base, today=TODAY)
    assert simple(res, "C1@F1") == [("2026-11-19", 100.0)] and simple(res, "C2@F1") == [("2026-11-19", 60.0)]
    ctl(base, "SubstituteGroupType", "SG", "processing_rule", "OptionRatio")
    res = plan(base, today=TODAY)
    assert simple(res, "C1@F1") == [("2026-11-19", 70.0)] and simple(res, "C2@F1") == []
    assert events(res, "C2@F1", "demand") == [("2026-11-19", "demand", 30.0, "PO:ASM@F1:0")]
    bom.set(bom.idx_of("GB1"), "Target", 0.0)
    bom.set(bom.idx_of("GB2"), "Target", 0.0)
    res = plan(base, today=TODAY)
    assert simple(res, "C1@F1") == [("2026-11-19", 100.0)] and events(res, "C2@F1") == [], "blank = lowest sequence"
    bom.set(bom.idx_of("GB1"), "SubstitutionSequence", 9)
    res = plan(base, today=TODAY)
    assert events(res, "C1@F1") == [] and simple(res, "C2@F1") == [("2026-11-19", 60.0)]
    bom.set(bom.idx_of("GB1"), "SubstitutionSequence", 1)
    ctl(base, "SubstituteGroupType", "SG", "processing_rule", "Substitute")
    res = plan(base, today=TODAY)
    assert simple(res, "C1@F1") == [("2026-11-19", 60.0)] and res.nodes["C2@F1"].planned == []
    assert events(res, "C2@F1", "demand") == [("2026-11-19", "demand", 40.0, "SUB:PO:ASM@F1:0")]
    assert [(r["from_node"], r["to_node"], r["qty"], r["peg"]) for r in decisions(base, "SubstitutionDecision")] == [
        ("C1@F1", "C2@F1", 40.0, "D1")]
    # a group with no master row (or a type with no control row) is Ignore
    base.set("SubstituteGroup", base.idx_of("SubstituteGroup", "SG-G"), "Value", "H")
    res = plan(base, today=TODAY)
    assert simple(res, "C1@F1") == [("2026-11-19", 100.0)] and simple(res, "C2@F1") == [("2026-11-19", 60.0)]


# =============================================================================
# 63.3 co-products
# =============================================================================

def test_negative_bom_rows_yield_receipts_only_for_co_product_types_with_explode_negatives(H):
    store, base = build(H, parts=[one(H, "ASM", "Make", 2), one(H, "BYP", lead=1), one(H, "C", lead=1)],
                        boms=[H.mk_bom("B1", "ASM", "C", qty_per=1.0),
                              H.mk_bom("B2", "ASM", "BYP", qty_per=-0.5, bom_type="Co")],
                        demands=[H.mk_demand("D1", "ASM", 100.0, "2026-11-20"),
                                 H.mk_demand("D2", "BYP", 30.0, "2026-11-25")])
    res = plan(base, today=TODAY)
    assert simple(res, "BYP@F1") == [("2026-11-25", 30.0)] and simple(res, "C@F1") == [("2026-11-18", 100.0)]
    assert events(res, "BYP@F1", "receipt") == [], "a negative row is skipped by default"
    ctl(base, "BOMType", "Co", "product_type", "CoProduct")
    assert simple(plan(base, today=TODAY), "BYP@F1") == [("2026-11-25", 30.0)], "ExplodeNegatives still N"
    ctl(base, "BOMType", "Co", "explode_negatives", "Y")
    res = plan(base, today=TODAY)
    assert events(res, "BYP@F1", "receipt") == [("2026-11-20", "receipt", 50.0, "CO:PO:ASM@F1:0")]
    assert res.nodes["BYP@F1"].planned == [], "the co-product covers the 11-25 demand"
    assert simple(res, "C@F1") == [("2026-11-18", 100.0)], "the component row is untouched"
    rows, _, cols = materialize(base, IncrementalPlanner(base, TODAY), "DependentDemand", limit=None)
    assert ["BYP@F1", "ASM@F1", "2026-11-20", 50.0, None, "CO:PO:ASM@F1:0"] in rows
    ctl(base, "BOMType", "Co", "product_type", "ByProduct")
    H.assert_plans_equal(plan(base, today=TODAY), res, label="ByProduct == CoProduct")
    ctl(base, "BOMType", "Co", "product_type", "Normal")
    assert events(plan(base, today=TODAY), "BYP@F1", "receipt") == [], "Normal + Y: still skipped"
    # a planning ratio scales the yield too
    ctl(base, "BOMType", "Co", "product_type", "CoProduct")
    ctl(base, "BOMType", "Co", "ratio_rule", "OptionRatio")
    store.table("BillOfMaterial").set(store.table("BillOfMaterial").idx_of("B2"), "OptionRatio", 50.0)
    assert events(plan(base, today=TODAY), "BYP@F1", "receipt") == [("2026-11-20", "receipt", 25.0, "CO:PO:ASM@F1:0")]
    # incremental == cold
    ip = IncrementalPlanner(base, TODAY)
    ip.full()
    ip.apply_change("IndependentDemand", base.idx_of("IndependentDemand", "D1"), "Quantity", 200.0)
    H.assert_plans_equal(ip.result(), plan(base, today=TODAY), label="co-product incremental")


# =============================================================================
# 63.4 expiry
# =============================================================================

def _exp_net(H):
    """E: lots 50 (expires 11-20) and 30 (never); demands 30 @11-10, 30 @12-10,
    40 @12-20; receipt 20 @12-01 expiring 12-15."""
    store, base = build(H, parts=[one(H, "E", lead=0)],
                        demands=[H.mk_demand("D1", "E", 30.0, "2026-11-10"), H.mk_demand("D2", "E", 30.0, "2026-12-10"),
                                 H.mk_demand("D3", "E", 40.0, "2026-12-20")])
    onhand(store, "E", 50.0, "2026-11-20", rid="OH-A")
    onhand(store, "E", 30.0, None, rid="OH-B")
    receipt(store, "R1", "E", 20.0, "2026-12-01", expiry="2026-12-15")
    return store, base


def test_fefo_netting_scraps_expired_lots_and_honours_the_shelf_life(H):
    store, base = _exp_net(H)
    res = plan(base, today=TODAY)
    assert res.nodes["E@F1"].planned == [] and res.nodes["E@F1"].scrap == 0.0, "Ignore: one balance of 100"
    ctl(base, "PartType", "Buy", "expiry_rule", "Use")
    res = plan(base, today=TODAY)
    # 11-10 eats 30 of the 11-20 lot (FEFO), the other 20 is scrapped on 11-20;
    # 12-10 eats the 12-15 lot (20) then 10 of the open lot; 12-20 finds 20 -> order 20
    assert events(res, "E@F1", "scrap") == [("2026-11-20", "scrap", 20.0, "SCRAP:E@F1:2026-11-20")]
    assert simple(res, "E@F1") == [("2026-12-20", 20.0)]
    assert res.nodes["E@F1"].scrap == 20.0
    rows = {r["bucket"]: r for r in res.node_table("E@F1", "week")}
    assert rows["2026-11-09"]["projected"] == 50.0, "80 on hand - 30"
    assert rows["2026-11-16"]["scrap"] == 20.0 and rows["2026-11-16"]["projected"] == 30.0, "- the scrap"
    assert rows["2026-12-14"]["projected"] == 0.0
    nrows, _, cols = materialize(base, IncrementalPlanner(base, TODAY), "NodePlan", limit=None)
    assert cols == COLUMNS["NodePlan"] and cols[-1] == "scrap"
    assert [r[cols.index("scrap")] for r in nrows if r[1] == "2026-11-16"] == [20.0]
    # minimum shelf life 30: the 11-20 lot cannot serve 11-10 (needs >= 12-10), so
    # all 50 scraps; the 12-15 lot cannot serve 12-10 -> order 30 and scrap 20;
    # 12-20 has nothing left -> order 40
    store.table("Part").set(store.table("Part").idx_of("E@F1"), "MinimumShelfLife", 30)
    res = plan(base, today=TODAY)
    assert events(res, "E@F1", "scrap") == [("2026-11-20", "scrap", 50.0, "SCRAP:E@F1:2026-11-20"),
                                            ("2026-12-15", "scrap", 20.0, "SCRAP:E@F1:2026-12-15")]
    assert simple(res, "E@F1") == [("2026-12-10", 30.0), ("2026-12-20", 40.0)]
    assert res.nodes["E@F1"].scrap == 70.0
    # an already expired lot is written off today; the KEY_COLS bump keeps the planner in step
    store.table("Part").set(store.table("Part").idx_of("E@F1"), "MinimumShelfLife", 0)
    ip = IncrementalPlanner(base, TODAY)
    ip.full()
    ip.apply_change("OnHand", base.idx_of("OnHand", "OH-A"), "ExpiryDate", "2026-10-01")
    res = ip.result()
    assert events(res, "E@F1", "scrap") == [(TODAY, "scrap", 50.0, f"SCRAP:E@F1:{TODAY}")]
    H.assert_plans_equal(res, plan(base, today=TODAY), label="expired on hand")
    ip.apply_change("ScheduledReceipt", base.idx_of("ScheduledReceipt", "R1"), "ExpiryDate", None)
    H.assert_plans_equal(ip.result(), plan(base, today=TODAY), label="receipt never expires")
    assert events(ip.result(), "E@F1", "scrap") == [(TODAY, "scrap", 50.0, f"SCRAP:E@F1:{TODAY}")]
    from core.scenario import KEY_COLS
    assert "ExpiryDate" in KEY_COLS
    # Use with no dates anywhere is the Ignore plan
    br = base.branch("undated")
    br.set("OnHand", br.idx_of("OnHand", "OH-A"), "ExpiryDate", None)
    br.set("ScheduledReceipt", br.idx_of("ScheduledReceipt", "R1"), "ExpiryDate", None)
    res_use = plan(br, today=TODAY)
    br.set("PartType", br.idx_of("PartType", "Buy"), "expiry_rule", "Ignore")
    H.assert_plans_equal(res_use, plan(br, today=TODAY), label="Use without dates == Ignore")


def test_scrap_reaches_the_shortage_table_and_the_lot_layers_api(H):
    from engine.mrp import get_index
    store, base = build(H, parts=[one(H, "E", lead=30)],
                        demands=[H.mk_demand("D1", "E", 100.0, "2026-10-20")])
    onhand(store, "E", 50.0, "2026-10-01", rid="OH-A")
    ctl(base, "PartType", "Buy", "expiry_rule", "Use")
    res = plan(base, today=TODAY)
    assert res.nodes["E@F1"].scrap == 50.0 and res.late_nodes() == [{"node": "E@F1", "late_days": 18, "orders": 1,
                                                                        "scrap": 50.0}]
    rows, _, cols = materialize(base, IncrementalPlanner(base, TODAY), "Shortage", limit=None)
    assert cols == COLUMNS["Shortage"] and rows == [["E@F1", "E", "F1", 18, 1, 50.0]]
    ix = get_index(base)
    assert ix.onhand.layers("E@F1") == [("2026-10-01", 50.0)] and ix.onhand.get("E@F1") == 50.0
    onhand(store, "E", 10.0, None, rid="OH-B")
    base._bump()
    ix = get_index(base)
    assert ix.onhand.layers("E@F1") == [("2026-10-01", 50.0), (None, 10.0)]


# =============================================================================
# 63.6 wave-1 housekeeping
# =============================================================================

def test_no_orders_is_decided_before_the_order_cap(H):
    store, base = build(H, parts=[one(H, "B", lead=0)],
                        demands=[H.mk_demand("D1", "B", 100.0, "2026-10-20"), H.mk_demand("D2", "B", 200.0, "2026-11-05")])
    ctl(base, "OrderPolicy", "LotForLot", "order_generation_rule", "NoOrders")
    ctl(base, "GlobalSetting", "default", "max_planned_orders", 1)
    res = plan(base, today=TODAY)
    assert planned(res, "B@F1") == [("2026-10-20", 100.0, "2026-10-20", 0, "D1", "no_orders"),
                                    ("2026-11-05", 200.0, "2026-11-05", 0, "D2", "no_orders")]
    assert res.nodes["B@F1"].exceptions() == {"no_orders": 2}


def test_swallow_keeps_the_frozen_exception_and_counts_the_swallow(H):
    store, base = build(H, parts=[one(H, "M", "Make", 5)],
                        demands=[H.mk_demand("D1", "M", 100.0, "2026-10-20"), H.mk_demand("D2", "M", 200.0, "2026-11-05")])
    store.table("PartSource").set(store.table("PartSource").idx_of("AUTO-M@F1"), "PlanningTimeFence", 20)
    ctl(base, "GlobalSetting", "default", "max_planned_orders", 1)
    res = plan(base, today=TODAY)
    p, = res.nodes["M@F1"].planned
    assert (p["receipt_date"], p["qty"], p["exception"], p["swallowed"]) == ("2026-10-28", 300.0, "frozen", 1)
    assert res.nodes["M@F1"].exceptions() == {"frozen": 1, "max_orders": 1}
    assert res.nodes["M@F1"].fence == "2026-10-28"
    # an unfrozen first order takes the plain max_orders exception as before
    store.table("PartSource").set(store.table("PartSource").idx_of("AUTO-M@F1"), "PlanningTimeFence", 0)
    res = plan(base, today=TODAY)
    p, = res.nodes["M@F1"].planned
    assert (p["exception"], p["swallowed"]) == ("max_orders", 1) and res.nodes["M@F1"].exceptions() == {"max_orders": 1}


def test_fence_reports_only_the_binding_fence(H):
    store, base = build(H, parts=[one(H, "B", lead=3)],
                        demands=[H.mk_demand("D1", "B", 100.0, "2026-10-20")])
    store.table("PartSource").set(store.table("PartSource").idx_of("AUTO-B@F1"), "PlanningTimeFence", 20)
    res = plan(base, today=TODAY)
    assert res.nodes["B@F1"].fence is None, "an MRP part with a PTF but AnyTime: nothing binds"
    assert planned(res, "B@F1") == [("2026-10-20", 100.0, "2026-10-17", 0, "D1", "")]
    ctl(base, "OrderPolicy", "LotForLot", "order_generation_rule", "AfterPTF")
    res = plan(base, today=TODAY)
    assert res.nodes["B@F1"].fence == "2026-10-28" and planned(res, "B@F1")[0][5] == "frozen"


def test_supply_type_bucket_is_seeded_per_type_without_auto(H):
    assert registry.ENUMS[("SupplyType", "bucket")] == ["sr", "fe_supply", "wip", "intransit"]
    assert knobs.KNOBS["SupplyType.Bucket"].default == "sr"
    assert registry.supply_type_bucket("FECASD") == "fe_supply"
    # wip is the group's wip_types (a group that blanks it buckets nothing as
    # wip, as v13 did), so the type seed never says wip
    assert registry.supply_type_bucket("WIP") == "sr" and registry.supply_type_bucket("wip") == "sr"
    assert registry.supply_type_bucket("PO") == "sr" and registry.supply_type_bucket(None) == "sr"
    store = H.synth_store("small", seed=42)
    registry.seed_control(store)
    st = store.table("SupplyType")
    assert dict(zip(st.cols["value"], st.cols["bucket"])) == {"FECASD": "fe_supply", "PO": "sr", "WIP": "sr",
                                                             "WO": "sr", "XFER": "sr"}
    assert registry.policy_row("SupplyType", "FEJD")["bucket"] == "fe_supply"


def test_apply_saved_control_drops_stale_int_and_text_values(tmp_path, monkeypatch):
    import json
    import app as appmod
    from core.store import Store
    from data.schema import create_tables

    store = Store()
    create_tables(store)
    registry.seed_control(store)
    blob = {"tables": {"GlobalSetting": [{"id": "default", "max_planned_orders": "lots",
                                          "constraint_iterations": 2.5, "lead_time_calendar": ["x"],
                                          "pegging_max_level": 7, "source_effectivity": "Maybe",
                                          "use_time_phased_lead_time": "Y"}]}}
    f = tmp_path / "control.json"
    f.write_text(json.dumps(blob), encoding="utf-8")
    monkeypatch.setattr(appmod, "CONTROL_FILE", f)
    assert appmod.apply_saved_control(store) == 1
    gs = store.table("GlobalSetting")
    assert gs.get(0, "max_planned_orders") == 0, "a word is not an int"
    assert gs.get(0, "constraint_iterations") == 5, "2.5 is not a whole number"
    assert gs.get(0, "lead_time_calendar") == "", "a list is not text"
    assert gs.get(0, "pegging_max_level") == 7, "a valid int lands"
    assert gs.get(0, "source_effectivity") == "N", "an unknown enum value stays stale"
    assert gs.get(0, "use_time_phased_lead_time") == "Y"


# =============================================================================
# the synthetic preset and the registry
# =============================================================================

def test_synth_capacity_and_alternates_are_behaviour_neutral(H):
    store = H.synth_store("small", seed=42)
    registry.seed_control(store)
    base = H.base_scenario(store)
    con = store.table("Constraint")
    assert con.n == 16 and set(con.cols["Type"]) == {"LoadOnly"} and set(con.cols["Name"]) == {"BOND", "TEST"}
    assert store.table("SourceConstraint").n == 90 and store.table("ConstraintAvailable").n == 16
    assert set(store.table("SourceConstraint").cols["ConstraintFactor"]) == {1.0}
    assert all(r >= 25.0 and r % 25.0 == 0.0 for r in store.table("ConstraintAvailable").cols["Rate"])
    alt = store.table("AlternatePart")
    assert alt.n == 30 and set(alt.cols["Type"]) == {"ALT"}
    assert all(p != s for p, s in zip(alt.cols["PrimaryPartName"], alt.cols["SubstitutePartName"]))
    assert all(a == b for a, b in zip(alt.cols["PrimaryPartSite"], alt.cols["SubstitutePartSite"]))
    assert store.table("ConstraintType").cols["processing_rule"] == ["LoadOnly"]
    assert store.table("AlternatePartType").cols["processing_rule"] == ["Ignore"]
    assert set(store.table("Part").cols["ExcessFence"]) == {0} and set(store.table("Part").cols["MinimumShelfLife"]) == {0}
    assert set(store.table("ScheduledReceipt").cols["ExpiryDate"]) == {None}
    assert set(store.table("BillOfMaterial").cols["SubstituteGroup"]) == {None}
    res = plan(base, today=TODAY)
    assert decisions(base, "ConstraintDeferral") == [] and decisions(base, "SubstitutionDecision") == []
    loaded = {f'{store.table("SourceConstraint").get(i, "ConstraintName")}@'
              f'{store.table("SourceConstraint").get(i, "ConstraintSite")}'
              for i in range(store.table("SourceConstraint").n)}
    assert set(res.capacity) == loaded and len(loaded) == 10, "a constraint nobody loads has no buckets"
    assert all(nr.scrap == 0.0 for nr in res.nodes.values())
    br = base.branch("off")
    br.set("ConstraintType", br.idx_of("ConstraintType", "LoadOnly"), "processing_rule", "Unconstrained")
    H.assert_plans_equal(res, plan(br, today=TODAY), label="LoadOnly is load only")
    rows, total, cols = materialize(base, IncrementalPlanner(base, TODAY), "CapacityLoad", limit=None)
    assert total > 0 and {r[0].split("@")[0] for r in rows} == {"BOND", "TEST"}


@pytest.fixture(scope="module")
def api(tmp_path_factory):
    """An administrator TestClient on an isolated engine with the small preset
    loaded; every state path is redirected like tests/test_api_v7.py::env."""
    import app as appmod
    import auth
    import persist
    from fastapi.testclient import TestClient

    d = tmp_path_factory.mktemp("wave2_api")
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


def test_api_serves_the_wave_2_tables_and_the_node_scrap(api):
    tables = {t["name"]: t for t in api.get("/api/tables").json()["tables"]}
    for name in ("Constraint", "ConstraintAvailable", "SourceConstraint", "AlternatePart", "SubstituteGroup",
                 "ConstraintDeferral", "SubstitutionDecision"):
        assert tables[name]["layer"] == "input", name
    assert tables["CapacityLoad"]["layer"] == "calculated"
    assert tables["CapacityLoad"]["columns"] == COLUMNS["CapacityLoad"]
    for name, n in (("ConstraintType", 1), ("AlternatePartType", 1), ("SubstituteGroupType", 0)):
        t = api.get(f"/api/table/{name}", params={"sid": "s0"}).json()
        assert t["layer"] == "control" and t["editable"] and t["total"] == n, name
        assert t["columns"] == registry.CONTROL_SCHEMA[name]
    cap = api.get("/api/table/CapacityLoad", params={"sid": "s0", "sort": "overload", "desc": True}).json()
    assert cap["total"] > 0 and cap["columns"] == COLUMNS["CapacityLoad"]
    assert api.get("/api/table/ConstraintDeferral", params={"sid": "s0"}).json()["total"] == 0
    po = api.get("/api/table/PlannedOrder", params={"sid": "s0", "q": "TEST@AP", "limit": 5}).json()
    assert po["total"] > 0 and all(r[po["columns"].index("constraint")].startswith(("BOND@", "TEST@")) for r in po["rows"])
    node = po["rows"][0][0]
    j = api.get("/api/scenario/s0/node", params={"node": node}).json()
    assert j["scrap"] == 0.0 and j["ptf_date"] is None and "scrap" in j["rows"][0]
    # flipping the type to Constrained through the control endpoint writes decisions the browser can list
    r = api.post("/api/table/ConstraintType/cell", json={"sid": "s0", "key": "LoadOnly", "col": "processing_rule",
                                                          "value": "Constrained"})
    assert r.status_code == 200 and r.json()["recomputed"] > 0
    assert api.get("/api/table/ConstraintDeferral", params={"sid": "s0"}).json()["total"] > 0
    r = api.post("/api/table/ConstraintType/cell", json={"sid": "s0", "key": "LoadOnly", "col": "processing_rule",
                                                          "value": "LoadOnly"})
    assert r.status_code == 200
    assert api.get("/api/table/ConstraintDeferral", params={"sid": "s0"}).json()["total"] == 0
    # the knobs API shows the wave-2 family counts
    j = api.get("/api/knobs").json()
    flat = {k["name"]: k for f in j["families"] for k in f["knobs"]}
    assert flat["ConstraintType.ProcessingRule"]["current"] == {"LoadOnly": "LoadOnly"}
    assert flat["AlternatePartType.ProcessingRule"]["current"] == {"ALT": "Ignore"}
    assert flat["GlobalSetting.ConstraintIterations"]["current"] == 5


# =============================================================================
# 63.6 integration: the "deferred" exception kind the Balance drawer lists
# =============================================================================

def test_a_deferred_order_counts_under_the_deferred_exception_kind(H):
    """An order the capacity pass pushed to a later bucket (section 63.1) keeps
    its exception column as it was but counts under "deferred" in
    NodeResult.exceptions() -- the dict /api/scenario/{sid}/node hands the
    Balance drawer, whose kinds are frozen / no_orders / max_orders / deferred.
    An overloaded order that fits nowhere is not deferred, and the
    unconstrained plan of the same network reports nothing."""
    store, base = _cap_net(H, "Constrained", rate=20.0)
    assert plan(base, today=TODAY).nodes["B@F1"].exceptions() == {}
    br = base.branch("tight")
    br.set("ConstraintAvailable", br.idx_of("ConstraintAvailable", "CA-K"), "Rate", 10.0)
    res = plan(br, today=TODAY)
    assert [r["po_ref"] for r in decisions(br, "ConstraintDeferral")] == ["PO:B@F1:0"]
    assert res.nodes["B@F1"].exceptions() == {"deferred": 1}
    assert res.nodes["A@F1"].exceptions() == {}, "A 100 overloads 70 but fits nowhere: not a deferral"
    assert planned(res, "B@F1") == [("2026-11-18", 100.0, "2026-11-16", 7, "D2", "")], "the exception column stays empty"
    rows, _, cols = materialize(br, IncrementalPlanner(br, TODAY), "PlannedOrder", limit=None)
    assert {r[cols.index("exception")] for r in rows if r[cols.index("node")] == "B@F1"} == {""}


# =============================================================================
# section 63 review (wave-2 fixes, CONTRACTS 63.6): one regression per finding
# =============================================================================

S1, S2 = "S1", "S2"


def _two_site(H, rate=20.0, typ="Constrained"):
    """FG@S1 (Transfer from S2, lead 1) <- FG@S2 (Make, lead 2) <- C@S2 (Buy,
    lead 3); X@S1 (Buy, lead 1). K@S2 is loaded by FG@S2 (1/unit), C@S2
    (0.5/unit) and, across the site border, X@S1 (1/unit + 5 fixed); K2@S1 is
    loaded by X@S1 only. Priority 2 demands defer first."""
    parts = [H.mk_part("FG", S1, type="Buy", lead_time=0), H.mk_part("FG", S2, type="Make", lead_time=2),
             H.mk_part("C", S2, type="Buy", lead_time=3), H.mk_part("X", S1, type="Buy", lead_time=1)]
    sources = [H.mk_source("T-FG", "FG", "Transfer", site=S1, source_site=S2, lead_time=1)]
    boms = [H.mk_bom("B1", "FG", "C", parent_site=S2, component_site=S2, qty_per=2.0)]
    demands = [H.mk_demand("D1", "FG", 60.0, "2026-11-12", site=S1, priority=1),
               H.mk_demand("D2", "FG", 40.0, "2026-11-13", site=S1, priority=2),
               H.mk_demand("D3", "X", 50.0, "2026-11-11", site=S1, priority=2),
               H.mk_demand("D4", "X", 30.0, "2026-11-26", site=S1, priority=1)]
    store, base = build(H, parts=parts, sources=sources, boms=boms, demands=demands)
    store.table("Constraint").append({"id": "C-K", "Name": "K", "Site": S2, "Type": typ, "Calendar": ""})
    store.table("ConstraintAvailable").append({"id": "CA-K", "ConstraintName": "K", "Site": S2,
                                               "Date": "2026-10-01", "Rate": rate})
    for sid, part, site, f, fx in (("SC-K-FG", "FG", S2, 1.0, 0.0), ("SC-K-C", "C", S2, 0.5, 0.0),
                                   ("SC-K-X", "X", S1, 1.0, 5.0)):
        store.table("SourceConstraint").append({"id": sid, "PartName": part, "Site": site, "ConstraintName": "K",
                                                "ConstraintSite": S2, "ConstraintFactor": f,
                                                "FixedConstraintFactor": fx})
    store.table("Constraint").append({"id": "C-K2", "Name": "K2", "Site": S1, "Type": typ, "Calendar": ""})
    store.table("ConstraintAvailable").append({"id": "CA-K2", "ConstraintName": "K2", "Site": S1,
                                               "Date": "2026-10-01", "Rate": 1000.0})
    store.table("SourceConstraint").append({"id": "SC-K2-X", "PartName": "X", "Site": S1, "ConstraintName": "K2",
                                            "ConstraintSite": S1, "ConstraintFactor": 1.0,
                                            "FixedConstraintFactor": 0.0})
    registry.seed_control(store)
    ctl(base, "OrderPriority", "2", "planning_priority", 200)
    return store, base


def _cmp_cold(H, ip, sc, label):
    """incremental == cold on the plan, the decision rows AND res.capacity
    (assert_plans_equal does not compare the capacity table)."""
    inc_res = ip.result().snapshot()
    inc_dec = H.decision_snapshot(sc)
    cold = plan(sc, today=TODAY)
    H.assert_plans_equal(inc_res, cold, label=label, names=("inc", "cold"))
    H.assert_decisions_equal(inc_dec, H.decision_snapshot(sc), label=label, names=("inc", "cold"))
    assert inc_res.capacity == cold.capacity, f"[{label}] res.capacity inc={inc_res.capacity} cold={cold.capacity}"
    return cold


def test_lender_excess_before_its_first_event_is_measured_against_its_safety_target(H):
    """Review finding 1 (blocker). S holds 100 with SafetyStock 60 and its only
    event is a receipt on 12-20; P is short 100 on 11-10. NodeResult.safety
    has entries for event days only, so the excess on 11-10 used to read a
    target of 0 and S lent 50 (then raised an order of its own). The net pass
    now publishes the target in force before the first event
    (NodeResult.safety_pre) and the excess reads it: S lends 100 - 60 = 40."""
    store, base = build(H, parts=[one(H, "P", lead=0), one(H, "S", lead=0, onhand=100.0, safety_stock=60.0)],
                        demands=[H.mk_demand("D1", "P", 100.0, "2026-11-10")],
                        supplies=[H.mk_supply("R1", "S", 10.0, "2026-12-20")])
    alternate(store, "P", "S", "ALT")
    res0 = plan(base, today=TODAY)
    assert res0.nodes["S@F1"].planned == [] and res0.nodes["S@F1"].safety_pre == [("", 60.0)]
    assert list(res0.nodes["S@F1"].safety) == ["2026-12-20"], "the series knows event days only"
    ctl(base, "AlternatePartType", "ALT", "processing_rule", "Substitute")
    res = plan(base, today=TODAY)
    assert [(r["date"], r["qty"]) for r in decisions(base, "SubstitutionDecision")] == [("2026-11-10", 40.0)]
    assert simple(res, "P@F1") == [("2026-11-10", 60.0)]
    assert events(res, "S@F1", "demand") == [("2026-11-10", "demand", 40.0, "SUB:D1")]
    assert res.nodes["S@F1"].planned == [], "lending never pushes the lender under its safety target"
    assert res.nodes["S@F1"].safety["2026-11-10"] == 60.0
    # the snapshot used by the incremental comparisons carries the series
    assert res.snapshot().nodes["S@F1"].safety_pre == [("", 60.0)]
    # a coverage rule: S's target is the demand of the next 30 days. Before
    # its first event (the 12-01 receipt) that window holds the 80 due 12-10,
    # so the 100 on hand carry 20 of excess -- not 70 (the margin on 12-01)
    store2, base2 = build(H, parts=[one(H, "P", lead=0), one(H, "S", lead=0, onhand=100.0)],
                          demands=[H.mk_demand("D1", "P", 100.0, "2026-11-10"),
                                   H.mk_demand("D2", "S", 80.0, "2026-12-10")],
                          supplies=[H.mk_supply("R1", "S", 50.0, "2026-12-01")])
    alternate(store2, "P", "S", "ALT")
    store2.table("Part").set(store2.table("Part").idx_of("S@F1"), "SafetyStockDays", 30)
    ctl(base2, "SafetyStockPolicy", "Default", "safety_stock_quantity_rule", "RangeOfCoverage")
    res = plan(base2, today=TODAY)
    assert res.nodes["S@F1"].safety_pre == [("", 80.0)] and res.nodes["S@F1"].safety == {"2026-12-01": 80.0,
                                                                                         "2026-12-10": 0.0}
    ctl(base2, "AlternatePartType", "ALT", "processing_rule", "Substitute")
    res = plan(base2, today=TODAY)
    assert [r["qty"] for r in decisions(base2, "SubstitutionDecision")] == [20.0]
    assert simple(res, "P@F1") == [("2026-11-10", 80.0)] and res.nodes["S@F1"].planned == []
    # the borrowed demand is now S's first event, so its pre-event window moved
    assert res.nodes["S@F1"].safety["2026-11-10"] == 80.0 and res.nodes["S@F1"].safety_pre == [("", 20.0)]
    # DateRule LeadTime: no target before today + lead, the quantity after it
    store3, base3 = build(H, parts=[one(H, "P", lead=0), one(H, "S", lead=10, onhand=100.0, safety_stock=60.0)],
                          demands=[H.mk_demand("D1", "P", 100.0, "2026-11-10")],
                          supplies=[H.mk_supply("R1", "S", 10.0, "2026-12-20")])
    alternate(store3, "P", "S", "ALT")
    ctl(base3, "SafetyStockPolicy", "Default", "safety_stock_date_rule", "LeadTime")
    ctl(base3, "AlternatePartType", "ALT", "processing_rule", "Substitute")
    res = plan(base3, today=TODAY)
    assert res.nodes["S@F1"].safety_pre == [("2026-10-18", 60.0)]
    assert [r["qty"] for r in decisions(base3, "SubstitutionDecision")] == [40.0], "11-10 is after today + 10"
    assert res.nodes["S@F1"].planned == []


def test_synth_interchangeable_lenders_never_raise_orders_for_what_they_lend(H):
    """Review finding 1 on the shipped preset: with the cyclic ALT pairs set to
    Interchangeable, five of nine lenders used to raise planned orders they
    did not have under Ignore (their excess was overstated by the safety
    stock). A lender's plan never grows by lending; a lender that did not
    borrow itself keeps exactly its old plan."""
    store = H.synth_store("small", seed=42)
    registry.seed_control(store)
    base = H.base_scenario(store)
    res_off = plan(base, today=TODAY)
    ctl(base, "AlternatePartType", "ALT", "processing_rule", "Interchangeable")
    res = plan(base, today=TODAY)
    rows = decisions(base, "SubstitutionDecision")
    lenders = {r["to_node"] for r in rows}
    borrowers = {r["from_node"] for r in rows}
    assert len(lenders) >= 5, "the preset lends between its wafers"
    for n in sorted(lenders - borrowers):
        assert simple(res, n) == simple(res_off, n), f"{n} lent and its plan changed"
    for n in sorted(lenders):
        assert len(res.nodes[n].planned) <= len(res_off.nodes[n].planned), n
        assert sum(p["qty"] for p in res.nodes[n].planned) <= sum(p["qty"] for p in res_off.nodes[n].planned) + 1e-6, n
    # the real invariant behind it: what a lender lent up to any day never
    # exceeds its pre-substitution margin (balance - target) on that day
    for n in sorted(lenders):
        nr = res_off.nodes[n]
        lent_rows = [r for r in rows if r["to_node"] == n]
        bal = nr.onhand
        for e in sorted(nr.events, key=lambda e: e["date"]):
            if e["kind"] == "planned":
                continue
            bal = round(bal + (e["qty"] if e["kind"] == "receipt" else -e["qty"]), 6)
            lent = sum(r["qty"] for r in lent_rows if r["date"] <= e["date"])
            assert lent <= bal - nr.safety.get(e["date"], 0.0) + 1e-6, (n, e["date"], lent, bal)


def test_incremental_follows_a_source_constraint_move_or_delete_and_prunes_stale_capacity(H):
    """Review findings 2 and 3. Moving a SourceConstraint row to another
    constraint (ConstraintName / ConstraintSite edit) or deleting it used to
    recompute only the row's own node: the nodes still loading the OLD
    constraint kept deferrals decided with the departed load, so the
    incremental plan stayed deferred where a cold plan un-defers it. And a
    constraint whose type turned Unconstrained / unknown, or that lost its
    last loader, kept its old res.capacity buckets. Both paths now equal the
    cold plan -- plan, decisions and capacity table."""
    store, base = _two_site(H)
    res = plan(base, today=TODAY)
    assert [r["node"] for r in decisions(base, "ConstraintDeferral")], "the cross-site network overloads K@S2"
    assert set(res.capacity) == {"K@S2", "K2@S1"}
    ip = IncrementalPlanner(base, TODAY)
    ip.full()
    for table, rid, col, v in (("SourceConstraint", "SC-K-X", "ConstraintName", "K2"),
                               ("SourceConstraint", "SC-K-X", "ConstraintSite", S1),
                               ("SourceConstraint", "SC-K-X", "ConstraintName", "K"),
                               ("SourceConstraint", "SC-K-X", "ConstraintSite", S2),
                               ("Constraint", "C-K", "Type", "Nope"),
                               ("Constraint", "C-K", "Type", "Constrained"),
                               ("ConstraintType", "Constrained", "processing_rule", "Unconstrained"),
                               ("ConstraintType", "Constrained", "processing_rule", "LoadOnly"),
                               ("ConstraintType", "Constrained", "processing_rule", "Constrained"),
                               ("IndependentDemand", "D3", "Quantity", 90.0)):
        ip.apply_change(table, base.idx_of(table, rid), col, v)
        cold = _cmp_cold(H, ip, base, f"{rid}.{col}={v}")
        if (col, v) == ("Type", "Nope") or v == "Unconstrained":
            assert "K@S2" not in cold.capacity, "a constraint the plan ignores has no buckets"
    assert "K@S2" in ip.result().capacity
    # the row leaves K: the nodes still on K are replanned with the seeds taken
    # before the delete, and the cold plan agrees
    ip.apply_delete("SourceConstraint", base.idx_of("SourceConstraint", "SC-K-X"))
    _cmp_cold(H, ip, base, "delete SC-K-X")
    ip.apply_insert("SourceConstraint", {"id": "SC-K-X2", "PartName": "X", "Site": S1, "ConstraintName": "K",
                                         "ConstraintSite": S2, "ConstraintFactor": 2.0, "FixedConstraintFactor": 0.0})
    _cmp_cold(H, ip, base, "insert SC-K-X2")
    # the last loader of K2 goes: so does its capacity entry
    ip.apply_delete("SourceConstraint", base.idx_of("SourceConstraint", "SC-K2-X"))
    _cmp_cold(H, ip, base, "delete SC-K2-X")
    assert set(ip.result().capacity) == {"K@S2"}


def test_a_deferred_parent_takes_its_same_bucket_components_along_and_the_chain_converges(H):
    """Review finding 4. P (Make, lead 3, 100 due 11-18, release 11-15) and
    its component C (lead 0, due on P's release) both load K in the week of
    11-09: 200 against 140. Deferring P alone re-creates the overload in
    whatever bucket P lands in, because C follows its dependent demand; v16
    chased P one bucket later per round up to the iteration cap (141 days late
    at 20 rounds) with the overload never relieved. Now the destination must
    hold P together with the orders of the bucket that follow it (none can:
    140 a week), so P stays and C -- which fits alone -- is deferred: the
    overload is gone after one round, P is on time, C is late against P's
    release, and the cap no longer matters."""
    def net(rate, q_due, q_qty):
        store, base = build(H, parts=[one(H, "P", "Make", 3), one(H, "C", lead=0), one(H, "Q", lead=0)],
                            boms=[H.mk_bom("B1", "P", "C", qty_per=1.0)],
                            demands=[H.mk_demand("D1", "P", 100.0, "2026-11-18"),
                                     H.mk_demand("D3", "Q", q_qty, q_due)])
        constraint(store, "K", "Constrained", rate, ("P", "C", "Q"),
                   factor={"P": (1.0, 0.0), "C": (1.0, 0.0), "Q": (0.5, 0.0)})
        return store, base

    store, base = net(20.0, "2026-11-16", 100.0)
    off = base.branch("load only")
    off.set("ConstraintType", off.idx_of("ConstraintType", "Constrained"), "processing_rule", "LoadOnly")
    res_off = plan(off, today=TODAY)
    assert res_off.overloaded() == [("K@F1", "2026-11-09", 60.0)] and res_off.summary()["max_late_days"] == 0
    results = {}
    for it in (1, 5, 20):
        ctl(base, "GlobalSetting", "default", "constraint_iterations", it)
        res = plan(base, today=TODAY)
        results[it] = res
        assert res.overloaded() == [], f"iterations={it}: the overload is relieved"
        assert planned(res, "P@F1") == [("2026-11-18", 100.0, "2026-11-15", 0, "D1", "")], f"iterations={it}"
        assert planned(res, "C@F1") == [("2026-11-23", 100.0, "2026-11-23", 8, "D1", "")], f"iterations={it}"
        assert [(r["po_ref"], r["from_bucket"], r["to_bucket"]) for r in decisions(base, "ConstraintDeferral")] == [
            ("PO:C@F1:0", "2026-11-09", "2026-11-23")]
        assert res.capacity["K@F1"] == {"2026-11-09": {"available": 140.0, "load": 100.0},
                                        "2026-11-16": {"available": 140.0, "load": 50.0},
                                        "2026-11-23": {"available": 140.0, "load": 100.0}}
    H.assert_plans_equal(results[1], results[20], label="no chase: 1 round == 20 rounds")
    # when a later bucket has room for the whole chain, P moves and takes C with
    # it in ONE deferral row (C gets none: its net pass re-dates it from the
    # moved demand); 280 a week, Q's 100 of load shares the week of 11-09
    store2, base2 = net(40.0, "2026-11-12", 200.0)
    res = plan(base2, today=TODAY)
    assert [(r["po_ref"], r["from_bucket"], r["to_bucket"]) for r in decisions(base2, "ConstraintDeferral")] == [
        ("PO:P@F1:0", "2026-11-09", "2026-11-16")]
    assert planned(res, "P@F1") == [("2026-11-19", 100.0, "2026-11-16", 1, "D1", "")]
    assert planned(res, "C@F1") == [("2026-11-16", 100.0, "2026-11-16", 0, "D1", "")], "C followed, on time for P"
    assert res.overloaded() == []
    assert res.capacity["K@F1"] == {"2026-11-09": {"available": 280.0, "load": 100.0},
                                    "2026-11-16": {"available": 280.0, "load": 200.0}}
    assert res.nodes["P@F1"].exceptions() == {"deferred": 1} and res.nodes["C@F1"].exceptions() == {}
    # incremental == cold through the chain, decisions and capacity included
    ip = IncrementalPlanner(base2, TODAY)
    ip.full()
    for table, rid, col, v in (("IndependentDemand", "D1", "Quantity", 120.0),
                               ("IndependentDemand", "D3", "Quantity", 300.0),
                               ("ConstraintAvailable", "CA-K", "Rate", 20.0),
                               ("PartSource", "AUTO-C@F1", "FixedLeadTime", 2)):
        ip.apply_change(table, base2.idx_of(table, rid), col, v)
        _cmp_cold(H, ip, base2, f"{rid}.{col}={v}")


def _api_cell(api, table, key, col, sid):
    t = api.get(f"/api/table/{table}", params={"sid": sid, "q": key, "limit": 50}).json()
    ki, ci = t["columns"].index(t["key"]), t["columns"].index(col)
    for row in t["rows"]:
        if str(row[ki]) == key:
            return row[ci]
    raise AssertionError(f"{table} row {key} not found")


def test_api_rejects_decision_table_edits_and_keeps_them_out_of_the_diff(api):
    """Review findings 5 and 6. A fresh branch of a Constrained base inherits
    the parent's decision rows (its warm plan) but reports no diff cells for
    them; a what-if edit on a decision row -- its own or the parent's id -- is
    a 400 that reaches neither the overlay nor the change log; worksheets
    expose no editable column on the decision tables; /api/tables flags them
    as engine output (whatif stays layer-derived)."""
    r = api.post("/api/table/ConstraintType/cell", json={"sid": "s0", "key": "LoadOnly", "col": "processing_rule",
                                                          "value": "Constrained"})
    assert r.status_code == 200
    s0 = api.get("/api/table/ConstraintDeferral", params={"sid": "s0", "limit": 5}).json()
    assert s0["total"] > 0
    sid = api.post("/api/scenario", json={"name": "review"}).json()["sid"]
    try:
        assert api.get(f"/api/scenario/{sid}/diff").json()["cells"] == []
        rec = api.get(f"/api/scenario/{sid}").json()
        assert rec["delta_cells"] == 0 and rec["changes"] == 0
        mine = api.get("/api/table/ConstraintDeferral", params={"sid": sid, "limit": 5}).json()
        assert mine["total"] == s0["total"], "the branch starts from the warm plan's decisions"
        key = str(mine["rows"][0][mine["columns"].index("id")])
        qty = mine["rows"][0][mine["columns"].index("qty")]
        r = api.post(f"/api/scenario/{sid}/change", json={"table": "ConstraintDeferral", "key": key, "col": "qty",
                                                          "value": 1.0})
        assert r.status_code == 400 and "engine output" in r.json()["detail"]
        r = api.post(f"/api/scenario/{sid}/change", json={"table": "SubstitutionDecision", "key": "nope", "col": "qty",
                                                          "value": 1.0})
        assert r.status_code == 400 and "engine output" in r.json()["detail"]
        pkey = str(s0["rows"][0][s0["columns"].index("id")])
        r = api.post(f"/api/scenario/{sid}/changes", json={"changes": [
            {"table": "ConstraintDeferral", "key": pkey, "col": "qty", "value": 1.0},
            {"table": "ConstraintDeferral", "key": key, "col": "to_bucket", "value": "2027-01-04"}]}).json()
        assert r["applied"] == 0 and [f["i"] for f in r["failed"]] == [0, 1]
        rec = api.get(f"/api/scenario/{sid}").json()
        assert rec["delta_cells"] == 0 and rec["changes"] == 0
        assert api.get(f"/api/scenario/{sid}/changes").json()["changes"] == []
        assert _api_cell(api, "ConstraintDeferral", key, "qty", sid) == qty
        assert api.get(f"/api/scenario/{sid}/diff").json()["cells"] == []
        run = api.post("/api/worksheet/run", json={"sid": sid, "worksheet": {"source": "ConstraintDeferral",
                                                                              "limit": 5}}).json()
        assert run["total"] > 0 and run["editable_columns"] == []
        run = api.post("/api/worksheet/run", json={"sid": sid, "worksheet": {"source": "Part", "limit": 1}}).json()
        assert run["editable_columns"], "ordinary input tables stay editable on a branch"
        r = api.post("/api/table/ConstraintDeferral/cell", json={"sid": sid, "key": key, "col": "qty", "value": 1.0})
        assert r.status_code == 403
        tables = {t["name"]: t for t in api.get("/api/tables").json()["tables"]}
        for name in ("ConstraintDeferral", "SubstitutionDecision"):
            assert tables[name]["engine_output"] is True and tables[name]["whatif"] is True, name
        assert tables["Part"]["engine_output"] is False and tables["Part"]["whatif"] is True
    finally:
        api.delete(f"/api/scenario/{sid}")
        r = api.post("/api/table/ConstraintType/cell", json={"sid": "s0", "key": "LoadOnly", "col": "processing_rule",
                                                              "value": "LoadOnly"})
        assert r.status_code == 200


def test_api_rejects_junk_in_the_wave_2_numeric_columns(api):
    """Review finding 7. ConstraintAvailable.Rate, SourceConstraint
    .ConstraintFactor / FixedConstraintFactor, AlternatePart.Sequence and
    BillOfMaterial.Target (a number knob) accepted 'abc' / True with 200 --
    the engine then read 0 capacity while the cell showed the junk. They are
    now validated like the wave-1 columns (section 62.7): 400, nothing in the
    overlay, nothing in the change log; good values land typed."""
    sid = api.post("/api/scenario", json={"name": "junk"}).json()["sid"]
    try:
        def first(table):
            t = api.get(f"/api/table/{table}", params={"sid": sid, "limit": 1}).json()
            return str(t["rows"][0][t["columns"].index(t["key"])])
        ca, scn, ap, bom = first("ConstraintAvailable"), first("SourceConstraint"), first("AlternatePart"), \
            first("BillOfMaterial")
        bad = [("ConstraintAvailable", ca, "Rate", "abc"), ("ConstraintAvailable", ca, "Rate", True),
               ("ConstraintAvailable", ca, "Rate", "inf"),
               ("SourceConstraint", scn, "ConstraintFactor", "abc"),
               ("SourceConstraint", scn, "FixedConstraintFactor", "abc"),
               ("AlternatePart", ap, "Sequence", "abc"), ("AlternatePart", ap, "Sequence", 2.5),
               ("AlternatePart", ap, "Sequence", -1),
               ("BillOfMaterial", bom, "Target", "x"), ("BillOfMaterial", bom, "Target", None)]
        before = {(t, k, c): _api_cell(api, t, k, c, sid) for t, k, c, _v in bad}
        r = api.post(f"/api/scenario/{sid}/changes", json={"changes": [
            {"table": t, "key": k, "col": c, "value": v} for t, k, c, v in bad]}).json()
        assert r["applied"] == 0 and [f["i"] for f in r["failed"]] == list(range(len(bad)))
        assert all("number" in f["error"] for f in r["failed"]), [f["error"] for f in r["failed"]]
        rec = api.get(f"/api/scenario/{sid}").json()
        assert rec["delta_cells"] == 0 and rec["changes"] == 0, "nothing may reach the overlay"
        assert api.get(f"/api/scenario/{sid}/changes").json()["changes"] == []
        for (t, k, c), v in before.items():
            assert _api_cell(api, t, k, c, sid) == v, (t, k, c)
        r = api.post(f"/api/scenario/{sid}/change", json={"table": "ConstraintAvailable", "key": ca, "col": "Rate",
                                                          "value": "abc"})
        assert r.status_code == 400 and "number" in r.json()["detail"]
        r = api.post(f"/api/scenario/{sid}/changes", json={"changes": [
            {"table": "ConstraintAvailable", "key": ca, "col": "Rate", "value": "80"},
            {"table": "SourceConstraint", "key": scn, "col": "ConstraintFactor", "value": 1.5},
            {"table": "SourceConstraint", "key": scn, "col": "FixedConstraintFactor", "value": 0},
            {"table": "AlternatePart", "key": ap, "col": "Sequence", "value": 3.0},
            {"table": "BillOfMaterial", "key": bom, "col": "Target", "value": "25"}]}).json()
        assert r["applied"] == 5 and r["failed"] == []
        assert _api_cell(api, "ConstraintAvailable", ca, "Rate", sid) == 80.0
        assert _api_cell(api, "SourceConstraint", scn, "ConstraintFactor", sid) == 1.5
        assert _api_cell(api, "AlternatePart", ap, "Sequence", sid) == 3
        assert _api_cell(api, "BillOfMaterial", bom, "Target", sid) == 25.0
        assert api.get(f"/api/scenario/{sid}").json()["changes"] == 5
    finally:
        api.delete(f"/api/scenario/{sid}")
