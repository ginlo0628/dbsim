# -*- coding: utf-8 -*-
"""Engine-level guarantees behind the v7 API fixes.

(1) IncrementalPlanner.apply_change is transactional: a value the engine cannot
    digest never stays in the overlay, and the plan afterwards equals a cold plan.
(2) Scenario.touched_nodes() covers both the child's and the parent's view of an
    edited row, so committing a key-column change (a demand moved to another
    part) replans the row's OLD home in the parent too.
"""
import pytest

from engine.incremental import IncrementalPlanner
from engine.mrp import TODAY, plan


def net(H):
    """FG -> SUB -> RAW, one order on FG (same shape as tests/test_concurrent.py)."""
    return H.build_scn(
        parts=[
            H.mk_part("FG", "F1", type="Make", lead_time=7, yld=0.8, onhand=0.0),
            H.mk_part("SUB", "F1", type="Make", lead_time=5, yld=0.9, onhand=0.0),
            H.mk_part("RAW", "F1", type="Buy", lead_time=14, onhand=50.0),
        ],
        boms=[
            H.mk_bom("B1", "FG", "SUB", qty_per=2.0),
            H.mk_bom("B2", "SUB", "RAW", qty_per=3.0),
        ],
        demands=[H.mk_demand("D1", "FG", 100.0, "2026-12-01")],
    )


def _demand(store, did="D1"):
    idx = store.table("IndependentDemand").idx_of(did)
    assert idx is not None
    return idx


# --------------------------------------------------------- (1) transactional

def test_apply_change_rolls_back_a_value_the_engine_rejects(H):
    store, base = net(H)
    sc = base.branch("A", owner="阿凱")
    ip = IncrementalPlanner(sc, today=TODAY)
    ip.full()
    didx = _demand(store)

    with pytest.raises(ValueError):
        ip.apply_change("IndependentDemand", didx, "DueDate", "2026/12/01")

    assert sc.delta_cells() == 0, "the poisoned cell must not stay in the overlay"
    assert ("IndependentDemand", "DueDate") not in sc.overlay
    assert sc.get("IndependentDemand", didx, "DueDate") == "2026-12-01"
    H.assert_plans_equal(ip.result(), plan(sc, today=TODAY),
                         label="還原後", names=("incr", "cold"))

    # the same row takes the next valid edit, and the plan is still exact
    ip.apply_change("IndependentDemand", didx, "DueDate", "2026-12-15")
    assert sc.get("IndependentDemand", didx, "DueDate") == "2026-12-15"
    H.assert_plans_equal(ip.result(), plan(sc, today=TODAY),
                         label="後續改動", names=("incr", "cold"))


def test_apply_change_restores_a_previous_override_not_the_base(H):
    store, base = net(H)
    sc = base.branch("A", owner="阿凱")
    ip = IncrementalPlanner(sc, today=TODAY)
    ip.full()
    didx = _demand(store)
    ip.apply_change("IndependentDemand", didx, "DueDate", "2026-12-20")

    with pytest.raises(ValueError):
        ip.apply_change("IndependentDemand", didx, "DueDate", "garbage")

    assert sc.get("IndependentDemand", didx, "DueDate") == "2026-12-20"
    assert sc.delta_cells() == 1
    H.assert_plans_equal(ip.result(), plan(sc, today=TODAY),
                         label="還原到自己的值", names=("incr", "cold"))


def test_commit_after_a_rolled_back_change_is_clean(H):
    store, base = net(H)
    pip = IncrementalPlanner(base, today=TODAY)
    pip.full()
    sc = base.branch("A", owner="阿凱")
    ip = IncrementalPlanner(sc, today=TODAY)
    ip.full()
    didx = _demand(store)
    with pytest.raises(ValueError):
        ip.apply_change("IndependentDemand", didx, "DueDate", "2026/12/01")
    ip.apply_change("IndependentDemand", didx, "Quantity", 150.0)

    touched = sc.touched_nodes()
    sc.commit()
    pip.invalidate(touched)
    pip.recompute()                      # must not raise: nothing poisoned reached the parent
    assert base.get("IndependentDemand", didx, "DueDate") == "2026-12-01"
    assert base.get("IndependentDemand", didx, "Quantity") == 150.0
    H.assert_plans_equal(pip.result(), plan(base, today=TODAY),
                         label="提交後", names=("incr", "cold"))


# ---------------------------------------------- (2) key-column commit replan

def test_touched_nodes_sees_the_row_as_the_parent_does(H):
    store, base = net(H)
    a = base.branch("A", owner="阿凱")
    didx = _demand(store)
    a.set("IndependentDemand", didx, "PartName", "SUB")
    assert {"FG@F1", "SUB@F1"} <= a.touched_nodes(), \
        "the old home (parent's view) and the new home (child's view) both count"


def test_touched_nodes_includes_both_sides_of_a_bom_row(H):
    store, base = net(H)
    a = base.branch("A", owner="阿凱")
    bidx = store.table("BillOfMaterial").idx_of("B2")
    a.set("BillOfMaterial", bidx, "ComponentName", "FG")   # SUB now consumes FG (nonsense, but a move)
    assert {"SUB@F1", "RAW@F1", "FG@F1"} <= a.touched_nodes()


def test_commit_of_a_moved_demand_replans_its_old_home(H):
    """Mirror of test_concurrent.test_propagated_replan_matches_cold_plan, but
    the child moves the order to another part before committing. The parent's
    live plan must forget the demand at FG, not just learn it at SUB."""
    store, base = net(H)
    pip = IncrementalPlanner(base, today=TODAY)   # the parent's warm plan (ST.planners[s0])
    pip.full()
    assert pip.result().nodes["FG@F1"].planned, "FG had the order before the move"

    a = base.branch("A", owner="阿凱")
    didx = _demand(store)
    a.set("IndependentDemand", didx, "PartName", "SUB")
    touched = a.touched_nodes()
    a.commit()

    pip.invalidate(touched)
    pip.recompute()
    cold = plan(base, today=TODAY)
    assert not cold.nodes["FG@F1"].planned, "cold plan: FG has nothing to do now"
    assert not pip.result().nodes["FG@F1"].planned, "warm plan must agree: FG stale otherwise"
    H.assert_plans_equal(pip.result(), cold, label="移動需求後提交", names=("incr", "cold"))
