# -*- coding: utf-8 -*-
"""engine/ctp.py -- capable-to-promise.

Contract: CONTRACTS.md section 6. Two things are being proved here:
1. the promise date is right (same day for a feasible order, pushed out by
   max(late_days) with a non-empty bottleneck list for an impossible one), and
2. asking the question does not change the answer -- ctp() runs in a throwaway
   branch and must leave the caller's scenario byte-for-byte as it was, unless
   keep=True.

Anchor: TODAY == "2026-10-08".
"""

import pytest

from engine.ctp import ctp
from engine.mrp import TODAY, plan


REQUIRED_KEYS = {"promise_date", "late_days", "feasible", "bottlenecks",
                 "nodes_recomputed", "ms", "scenario"}


def mk_order(did, part, qty, due_date, site="F1", demand_type="Forecast",
             customer="C1", priority=1):
    """A spec-shaped IndependentDemand row for sc.insert().

    conftest's mk_demand speaks the compact vocabulary that build_store
    translates into spec rows; a row inserted straight into a live scenario has
    to arrive in the spec shape already.
    """
    return {"id": did, "Id": did, "Line": "1", "Site": site,
            "PartName": part, "Customer": customer,
            "OrderType": demand_type, "OrderPriority": priority,
            "DueDate": due_date, "RequestDate": due_date,
            "Quantity": float(qty), "Status": "Open"}


def _check_shape(res):
    assert isinstance(res, dict)
    assert set(res) >= REQUIRED_KEYS, "missing keys: %s" % (
        sorted(REQUIRED_KEYS - set(res)),)
    assert isinstance(res["promise_date"], str)
    assert len(res["promise_date"]) == 10 and res["promise_date"][4] == "-"
    assert isinstance(res["late_days"], int)
    assert isinstance(res["feasible"], bool)
    assert isinstance(res["bottlenecks"], list)
    assert len(res["bottlenecks"]) <= 5, "bottlenecks must be the top 5 only"
    assert int(res["nodes_recomputed"]) >= 0
    assert float(res["ms"]) >= 0.0
    for b in res["bottlenecks"]:
        assert set(b) >= {"node", "late_days", "qty"}
        assert int(b["late_days"]) > 0, "a bottleneck with no lateness is noise"
    lates = [int(b["late_days"]) for b in res["bottlenecks"]]
    assert lates == sorted(lates, reverse=True), \
        "bottlenecks must be ordered by late_days descending"


# =============================================================================
# stores
# =============================================================================
def _stocked(H):
    """One Buy part with plenty on hand."""
    return H.build_scn(parts=[
        H.mk_part("RAW", "F1", type="Buy", lead_time=30, onhand=1000.0),
    ])


def _single_long_lead(H):
    """One Buy part, 200 day lead time, nothing on hand."""
    return H.build_scn(parts=[
        H.mk_part("RAW", "F1", type="Buy", lead_time=200, onhand=0.0),
    ])


def _deep_chain(H, levels=8, lead=30):
    """Linear Make chain L0 -> L1 -> ... -> L(n-1), nothing on hand."""
    parts, boms = [], []
    for i in range(levels):
        kind = "Buy" if i == levels - 1 else "Make"
        parts.append(H.mk_part("L%d" % i, "F1", type=kind, lead_time=lead,
                               yld=1.0, onhand=0.0))
        if i:
            boms.append(H.mk_bom("B%d" % i, "L%d" % (i - 1), "L%d" % i,
                                 qty_per=1.0))
    return H.build_scn(parts=parts, boms=boms,
                       demands=[H.mk_demand("D1", "L0", 10.0, "2027-06-01")])


# =============================================================================
# feasible
# =============================================================================
def test_feasible_order_promises_the_requested_date(H):
    store, sc = _stocked(H)
    res = ctp(sc, "RAW", "F1", 100.0, "2026-12-01", today=TODAY)
    _check_shape(res)

    # 1000 on hand - 100 = 900 >= 0 -> no planned order at all
    assert res["feasible"] is True
    assert res["late_days"] == 0
    assert res["promise_date"] == "2026-12-01"
    assert res["bottlenecks"] == []
    assert res["scenario"] is None


def test_feasible_through_a_make_chain(H):
    store, sc = H.build_scn(
        parts=[
            H.mk_part("FG", "F1", type="Make", lead_time=7, yld=1.0, onhand=5000.0),
            H.mk_part("SUB", "F1", type="Buy", lead_time=5, onhand=5000.0),
        ],
        boms=[H.mk_bom("B1", "FG", "SUB", qty_per=1.0)],
    )
    res = ctp(sc, "FG", "F1", 1000.0, "2027-01-15", today=TODAY)
    _check_shape(res)
    assert res["feasible"] is True
    assert res["late_days"] == 0
    assert res["promise_date"] == "2027-01-15"
    assert res["bottlenecks"] == []


# =============================================================================
# infeasible -- exact, hand computed
# =============================================================================
def test_impossible_single_node_order_is_late_by_the_exact_amount(H):
    store, sc = _single_long_lead(H)
    res = ctp(sc, "RAW", "F1", 500.0, "2026-10-09", today=TODAY)
    _check_shape(res)

    # receipt 2026-10-09, release = 2026-10-09 - 200d = 2026-03-23 < TODAY
    # late_days = (2026-10-08 - 2026-03-23).days = 199
    assert res["late_days"] == 199
    assert res["feasible"] is False
    # promise = 2026-10-09 + 199d = 2027-04-26
    assert res["promise_date"] == "2027-04-26"
    assert res["promise_date"] == H.shift("2026-10-09", 199)

    assert len(res["bottlenecks"]) == 1
    b = res["bottlenecks"][0]
    assert b["node"] == "RAW@F1"
    assert int(b["late_days"]) == 199
    assert float(b["qty"]) == pytest.approx(500.0, abs=1e-6)


def test_stock_absorbs_part_of_the_order_and_the_rest_is_late(H):
    store, sc = _stocked(H)   # RAW@F1, lead 30, onhand 1000
    res = ctp(sc, "RAW", "F1", 5000.0, "2026-10-20", today=TODAY)
    _check_shape(res)

    # balance 1000 - 5000 = -4000 -> planned 4000, receipt 2026-10-20,
    # release 2026-09-20 < TODAY -> late_days = 10 + 8 = 18
    assert res["late_days"] == 18
    assert res["feasible"] is False
    assert res["promise_date"] == "2026-11-07"          # 2026-10-20 + 18d
    assert res["promise_date"] == H.shift("2026-10-20", 18)
    assert [b["node"] for b in res["bottlenecks"]] == ["RAW@F1"]


def test_promise_date_is_always_due_date_plus_late_days(H):
    store, sc = _deep_chain(H)
    for qty, due in [(10.0, "2026-10-09"), (1000000.0, "2026-10-20"),
                     (50.0, "2027-12-31")]:
        res = ctp(sc, "L0", "F1", qty, due, today=TODAY)
        _check_shape(res)
        assert res["promise_date"] == H.shift(due, res["late_days"]), \
            "promise_date must be due_date + late_days (qty=%s due=%s)" % (qty, due)
        assert res["feasible"] == (res["late_days"] == 0)


# =============================================================================
# infeasible -- deep chain, bottleneck list
# =============================================================================
def test_impossible_deep_order_reports_bottlenecks(H):
    """8 x 30 day levels against a next-day due date: every level is late.

    Hand computed, with TODAY = 2026-10-08:
      L0  receipt 2026-10-09, release 2026-09-09 -> clamp, late 29
      L1  dependent demand lands on L0's clamped release (2026-10-08),
          release 2026-09-08 -> clamp, late 30
      L2..L7  same shape as L1 -> late 30 each
    so max(late_days) = 30, promise = 2026-10-09 + 30d = 2026-11-08, and
    8 nodes carry a late order pegged to this quote -> top 5 are reported.
    """
    store, sc = _deep_chain(H, levels=8, lead=30)
    res = ctp(sc, "L0", "F1", 1000000.0, "2026-10-09", today=TODAY)
    _check_shape(res)

    assert res["feasible"] is False
    assert res["late_days"] > 0
    assert res["promise_date"] > "2026-10-09"

    chain = {"L%d@F1" % i for i in range(8)}
    nodes = [b["node"] for b in res["bottlenecks"]]
    assert set(nodes) <= chain
    assert len(set(nodes)) == len(nodes), "a node appears twice in bottlenecks"
    assert int(res["nodes_recomputed"]) >= 1

    # The lateness of a quote is the WORST lateness anywhere under it, not just
    # at the node the order was typed against. ctp() must therefore scan every
    # node carrying this quote's peg -- scanning only the nodes the incremental
    # pass happened to recompute under-reports, because the trial demand is
    # already in the plan by the time the first recompute runs.
    assert res["late_days"] == 30, (
        "expected max(late_days) = 30 from L1..L7, got %d -- only the seed "
        "node's lateness was considered" % res["late_days"])
    assert res["promise_date"] == "2026-11-08"
    assert res["promise_date"] == H.shift("2026-10-09", 30)
    assert len(res["bottlenecks"]) == 5, (
        "8 nodes are late under this quote, so the top-5 list must be full; "
        "got %s" % (res["bottlenecks"],))
    assert res["late_days"] == max(int(b["late_days"]) for b in res["bottlenecks"])


def test_bigger_quantity_is_never_easier_to_promise(H):
    store, sc = _deep_chain(H, levels=4, lead=45)
    small = ctp(sc, "L0", "F1", 1.0, "2027-06-01", today=TODAY)
    large = ctp(sc, "L0", "F1", 9000000.0, "2026-10-10", today=TODAY)
    _check_shape(small)
    _check_shape(large)
    assert large["late_days"] >= small["late_days"]


# =============================================================================
# ctp() must not mutate the caller's scenario
# =============================================================================
def _snapshot(H, sc, store):
    return {
        "cells": H.cells_snapshot(sc, store),
        "rows": H.rows_snapshot(sc, store),
        "delta_cells": sc.delta_cells(),
        "children": sorted(c.sid for c in sc.children),
        "plan": plan(sc, today=TODAY),
    }


def _assert_unchanged(H, sc, store, snap, label):
    assert sc.delta_cells() == snap["delta_cells"], \
        "%s: ctp() changed delta_cells %d -> %d" % (
            label, snap["delta_cells"], sc.delta_cells())
    assert H.rows_snapshot(sc, store) == snap["rows"], \
        "%s: ctp() changed which rows the scenario sees" % label
    assert H.cells_snapshot(sc, store) == snap["cells"], \
        "%s: ctp() changed a visible cell" % label
    H.assert_plans_equal(plan(sc, today=TODAY), snap["plan"], label=label,
                         names=("after-ctp", "before-ctp"))


def test_ctp_leaves_the_scenario_untouched(H):
    store, base = _deep_chain(H, levels=5, lead=40)
    sc = base.branch("業務詢單")
    H.set_param(sc, 0, "onhand", 25.0)        # the scenario owns a real delta
    sc.insert("IndependentDemand", mk_order("EXIST-1", "L1", 70.0,
                                            "2026-12-15"))

    snap = _snapshot(H, sc, store)
    assert snap["delta_cells"] > 0

    res = ctp(sc, "L0", "F1", 500000.0, "2026-10-15", today=TODAY)
    _check_shape(res)
    assert res["scenario"] is None, \
        "with keep=False the temporary branch must be discarded"
    assert sorted(c.sid for c in sc.children) == snap["children"], \
        "the ctp-tmp branch was left hanging on the scenario"
    _assert_unchanged(H, sc, store, snap, "after one ctp")

    # and the parent of the scenario is equally untouched
    assert all("ctp" not in (c.name or "").lower() for c in base.children)


def test_repeated_ctp_calls_give_the_same_answer(H):
    store, base = _deep_chain(H, levels=5, lead=40)
    sc = base.branch("重複詢單")
    snap = _snapshot(H, sc, store)

    answers = []
    for _ in range(4):
        res = ctp(sc, "L0", "F1", 500000.0, "2026-10-15", today=TODAY)
        _check_shape(res)
        answers.append((
            res["promise_date"], res["late_days"], res["feasible"],
            tuple((b["node"], int(b["late_days"]), round(float(b["qty"]), 6))
                  for b in res["bottlenecks"]),
        ))
    assert len(set(answers)) == 1, \
        "ctp() is not idempotent -- state leaked between calls: %s" % (answers,)
    _assert_unchanged(H, sc, store, snap, "after four ctp calls")


def test_ctp_does_not_disturb_sibling_scenarios(H):
    store, base = _deep_chain(H, levels=5, lead=40)
    a = base.branch("A")
    b = base.branch("B")
    H.set_param(b, 0, "onhand", 999.0)
    snap_b = _snapshot(H, b, store)

    ctp(a, "L0", "F1", 500000.0, "2026-10-15", today=TODAY)

    _assert_unchanged(H, b, store, snap_b, "sibling after ctp on A")
    assert H.get_param(b, 0, "onhand") == 999.0


# =============================================================================
# keep=True
# =============================================================================
def test_keep_true_retains_the_branch(H):
    store, base = _deep_chain(H, levels=5, lead=40)
    sc = base.branch("留存詢單")
    H.set_param(sc, 0, "onhand", 25.0)

    before_children = sorted(c.sid for c in sc.children)
    before_cells = sc.delta_cells()
    before_rows = H.rows_snapshot(sc, store)
    before_plan = plan(sc, today=TODAY)

    res = ctp(sc, "L0", "F1", 500000.0, "2026-10-15", today=TODAY, keep=True)
    _check_shape(res)

    sid = res["scenario"]
    assert isinstance(sid, str) and sid, \
        "keep=True must report the kept scenario's sid"
    after_children = sorted(c.sid for c in sc.children)
    assert sid in after_children
    assert len(after_children) == len(before_children) + 1

    kept = [c for c in sc.children if c.sid == sid]
    assert len(kept) == 1
    kept = kept[0]

    # the trial demand lives in the kept branch only
    assert len(kept.rows("IndependentDemand")) == len(sc.rows("IndependentDemand")) + 1
    assert H.rows_snapshot(sc, store) == before_rows, \
        "keep=True still must not push the trial demand into the parent"
    assert sc.delta_cells() == before_cells
    H.assert_plans_equal(plan(sc, today=TODAY), before_plan, label="keep=True parent",
                         names=("after", "before"))

    # the kept branch really does carry the order
    new_rows = [i for i in kept.rows("IndependentDemand") if i not in set(sc.rows("IndependentDemand"))]
    assert len(new_rows) == 1
    idx = new_rows[0]
    assert kept.get("IndependentDemand", idx, "PartName") == "L0"
    assert kept.get("IndependentDemand", idx, "Site") == "F1"
    assert float(kept.get("IndependentDemand", idx, "Quantity")) == pytest.approx(500000.0, abs=1e-6)
    assert kept.get("IndependentDemand", idx, "DueDate") == "2026-10-15"


def test_keep_true_branch_reproduces_the_promise(H):
    store, base = _single_long_lead(H)
    sc = base.branch("留存單一件")
    res = ctp(sc, "RAW", "F1", 500.0, "2026-10-09", today=TODAY, keep=True)
    kept = [c for c in sc.children if c.sid == res["scenario"]][0]

    kept_plan = plan(kept, today=TODAY)
    po = H.planned_of(kept_plan, "RAW@F1")
    assert len(po) == 1
    assert po[0]["late_days"] == res["late_days"] == 199
    assert float(po[0]["qty"]) == pytest.approx(500.0, abs=1e-6)
    assert kept_plan.summary()["max_late_days"] == 199
