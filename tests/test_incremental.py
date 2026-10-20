# -*- coding: utf-8 -*-
"""engine/incremental.py -- the acceptance gate.

Contract: CONTRACTS.md section 5. The whole PoC claim ("we can replan in
milliseconds instead of hours") is only worth anything if the incremental
result is *identical* to a cold full plan. Every test here ends in the same
assertion: IncrementalPlanner.result() == plan(sc) field by field.
"""

import random
import time

import pytest

from core.graph import Graph
from engine.incremental import IncrementalPlanner
from engine.mrp import TODAY, plan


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


# =============================================================================
# hand-made multi-level network
# =============================================================================
# FG@F1   Make  lt 7  yield .8  onhand 20  ss 5
#  +-- SUB@F1  Make  lt 5  yield .9            (qty_per 2)
#  |     +-- RAW1@F1 Buy  lt 14 onhand 50 ss 10 (qty_per 3)
#  |     +-- MID@F2  Make lt 4  yield 1.0       (qty_per .5)
#  |           +-- RAW2@F1 Buy lt 21 min 100 mult 50  (qty_per 4)
#  +-- RAW2@F1 Buy  lt 21 min 100 mult 50       (qty_per 1)
#
# RAW2@F1 is shared by FG and MID, and is the only leaf reachable from two
# different paths -- good for catching double-counting in the delta cache.
def net(H):
    return H.build_scn(
        parts=[
            H.mk_part("FG", "F1", type="Make", lead_time=7, yld=0.8,
                      onhand=20.0, safety_stock=5.0, family="LOGIC"),
            H.mk_part("SUB", "F1", type="Make", lead_time=5, yld=0.9,
                      onhand=0.0, family="LOGIC"),
            H.mk_part("MID", "F2", type="Make", lead_time=4, yld=1.0,
                      onhand=0.0, family="LOGIC"),
            H.mk_part("RAW1", "F1", type="Buy", lead_time=14,
                      onhand=50.0, safety_stock=10.0, family="MAT"),
            H.mk_part("RAW2", "F1", type="Buy", lead_time=21, onhand=0.0,
                      min_qty=100.0, multiple_qty=50.0, family="MAT"),
        ],
        boms=[
            H.mk_bom("B1", "FG", "SUB", qty_per=2.0),
            H.mk_bom("B2", "FG", "RAW2", qty_per=1.0),
            H.mk_bom("B3", "SUB", "RAW1", qty_per=3.0),
            H.mk_bom("B4", "SUB", "MID", component_site="F2", qty_per=0.5),
            H.mk_bom("B5", "MID", "RAW2", parent_site="F2", qty_per=4.0),
        ],
        demands=[
            H.mk_demand("D1", "FG", 100.0, "2026-12-01"),
            H.mk_demand("D2", "FG", 50.0, "2026-11-15"),
            H.mk_demand("D3", "SUB", 30.0, "2026-11-10"),
        ],
        supplies=[H.mk_supply("S1", "RAW1", 100.0, "2026-11-01")],
    )


ALL_NODES = {"FG@F1", "SUB@F1", "MID@F2", "RAW1@F1", "RAW2@F1"}


@pytest.fixture
def work(H):
    """(store, base, child scenario, planner primed with a full plan)."""
    store, base = net(H)
    sc = base.branch("實驗案")
    ip = IncrementalPlanner(sc, today=TODAY)
    full0 = ip.full().snapshot()
    assert set(full0.nodes) == ALL_NODES
    return store, base, sc, ip, full0


def _step(H, sc, ip, dirty, label):
    """invalidate -> recompute -> must equal a cold full plan."""
    ip.invalidate(set(dirty))
    info = ip.recompute()
    assert isinstance(info, dict)
    assert set(info) >= {"recomputed", "ms", "nodes", "skipped"}
    assert info["recomputed"] >= 1
    assert float(info["ms"]) >= 0.0
    assert isinstance(info["nodes"], list)
    H.assert_plans_equal(ip.result(), plan(sc, today=TODAY), label=label,
                         names=("incremental", "full"))
    return info


def _part_idx(store, part, site="F1"):
    idx = store.table("Part").idx_of("%s@%s" % (part, site))
    assert idx is not None
    return idx


def _row_idx(sc, table, key):
    idx = None
    for i in sc.rows(table):
        if sc.get(table, i, "id") == key:
            idx = i
    assert idx is not None, "no %s row with id %r" % (table, key)
    return idx


# =============================================================================
# baseline sanity
# =============================================================================
def test_full_matches_plan_before_any_change(H, work):
    store, base, sc, ip, full0 = work
    H.assert_plans_equal(full0, plan(sc, today=TODAY), label="cold",
                         names=("planner.full", "plan"))
    H.assert_plans_equal(ip.result(), full0, label="result-after-full",
                         names=("result", "full"))


def test_recompute_with_nothing_dirty_changes_nothing(H, work):
    store, base, sc, ip, full0 = work
    info = ip.recompute()
    assert info["recomputed"] == 0, "no dirty nodes must mean no work"
    H.assert_plans_equal(ip.result(), full0, label="no-op",
                         names=("result", "full"))


# =============================================================================
# single-mutation equivalence -- one test per kind of change
# =============================================================================
def test_lead_time_change(H, work):
    store, base, sc, ip, full0 = work
    i = _part_idx(store, "SUB")
    H.set_param(sc, i, "lead_time", 45)
    _step(H, sc, ip, {"SUB@F1"}, "lead_time 5 -> 45")


def test_yield_change(H, work):
    store, base, sc, ip, full0 = work
    i = _part_idx(store, "FG")
    H.set_param(sc, i, "yield", 0.5)
    _step(H, sc, ip, {"FG@F1"}, "yield .8 -> .5")


def test_onhand_change(H, work):
    store, base, sc, ip, full0 = work
    i = _part_idx(store, "RAW1")
    H.set_param(sc, i, "onhand", 0.0)
    _step(H, sc, ip, {"RAW1@F1"}, "onhand 50 -> 0")


def test_onhand_change_on_an_intermediate_node(H, work):
    store, base, sc, ip, full0 = work
    i = _part_idx(store, "SUB")
    H.set_param(sc, i, "onhand", 100000.0)
    info = _step(H, sc, ip, {"SUB@F1"}, "SUB onhand -> 100000")
    # covering SUB entirely from stock must ripple down to its components
    assert info["recomputed"] >= 2


def test_demand_qty_change(H, work):
    store, base, sc, ip, full0 = work
    i = _row_idx(sc, "IndependentDemand", "D1")
    sc.set("IndependentDemand", i, "Quantity", 4000.0)
    _step(H, sc, ip, {"FG@F1"}, "D1 qty 100 -> 4000")


def test_demand_date_change(H, work):
    store, base, sc, ip, full0 = work
    i = _row_idx(sc, "IndependentDemand", "D1")
    sc.set("IndependentDemand", i, "DueDate", "2026-10-12")
    _step(H, sc, ip, {"FG@F1"}, "D1 due 2026-12-01 -> 2026-10-12")


def test_bom_qty_per_change(H, work):
    store, base, sc, ip, full0 = work
    i = _row_idx(sc, "BillOfMaterial", "B1")
    sc.set("BillOfMaterial", i, "QuantityPer", 9.0)
    _step(H, sc, ip, {"FG@F1"}, "B1 qty_per 2 -> 9")


def test_safety_stock_change(H, work):
    store, base, sc, ip, full0 = work
    i = _part_idx(store, "SUB")
    sc.set("Part", i, "SafetyStock", 777.0)
    _step(H, sc, ip, {"SUB@F1"}, "SUB safety_stock 0 -> 777")


def test_insert_demand(H, work):
    store, base, sc, ip, full0 = work
    sc.insert("IndependentDemand", mk_order("NEW-1", "MID", 1200.0,
                                            "2026-11-20", site="F2"))
    _step(H, sc, ip, {"MID@F2"}, "insert demand on MID@F2")


def test_insert_demand_on_the_top_node(H, work):
    store, base, sc, ip, full0 = work
    sc.insert("IndependentDemand", mk_order("NEW-2", "FG", 900.0, "2026-10-30"))
    info = _step(H, sc, ip, {"FG@F1"}, "insert demand on FG@F1")
    assert info["recomputed"] >= 3, \
        "a new top-level demand must propagate down the chain"


def test_delete_demand(H, work):
    store, base, sc, ip, full0 = work
    i = _row_idx(sc, "IndependentDemand", "D3")
    sc.delete("IndependentDemand", i)
    _step(H, sc, ip, {"SUB@F1"}, "delete D3")


def test_delete_all_demands(H, work):
    store, base, sc, ip, full0 = work
    for key in ("D1", "D2", "D3"):
        sc.delete("IndependentDemand", _row_idx(sc, "IndependentDemand", key))
    _step(H, sc, ip, ALL_NODES, "delete every demand")
    res = ip.result()
    assert res.summary()["planned"] == 0, \
        "with no demand at all nothing should be planned"


def test_supply_change(H, work):
    store, base, sc, ip, full0 = work
    i = _row_idx(sc, "ScheduledReceipt", "S1")
    sc.set("ScheduledReceipt", i, "Quantity", 0.0)
    _step(H, sc, ip, {"RAW1@F1"}, "S1 qty 100 -> 0")


def test_lot_rule_change(H, work):
    store, base, sc, ip, full0 = work
    i = _part_idx(store, "RAW2")
    H.set_param(sc, i, "multiple_qty", 0.0)
    H.set_param(sc, i, "min_qty", 0.0)
    _step(H, sc, ip, {"RAW2@F1"}, "RAW2 lot rules cleared")


def test_option_ratio_change_on_a_planning_bom(H):
    store, base = H.build_scn(
        parts=[
            H.mk_part("CASDP-1", "F1", type="Config", lead_time=0, yld=1.0),
            H.mk_part("JDP-A", "F1", type="Make", lead_time=5, yld=1.0),
            H.mk_part("JDP-B", "F1", type="Make", lead_time=5, yld=1.0),
            H.mk_part("RAW", "F1", type="Buy", lead_time=10),
        ],
        boms=[
            H.mk_bom("PB1", "CASDP-1", "JDP-A", qty_per=1.0,
                     bom_type="Planning", option_ratio=60.0),
            H.mk_bom("PB2", "CASDP-1", "JDP-B", qty_per=1.0,
                     bom_type="Planning", option_ratio=40.0),
            H.mk_bom("B3", "JDP-A", "RAW", qty_per=1.0),
            H.mk_bom("B4", "JDP-B", "RAW", qty_per=1.0),
        ],
        demands=[H.mk_demand("D1", "CASDP-1", 1000.0, "2026-12-01")],
    )
    sc = base.branch("改比例")
    ip = IncrementalPlanner(sc, today=TODAY)
    ip.full()
    i = _row_idx(sc, "BillOfMaterial", "PB1")
    sc.set("BillOfMaterial", i, "OptionRatio", 90.0)
    _step(H, sc, ip, {"CASDP-1@F1"}, "option_ratio 60 -> 90")


# =============================================================================
# sequences
# =============================================================================
def test_sequence_of_every_mutation_kind(H, work):
    """Nine different edits in a row; equivalence re-checked at every step."""
    store, base, sc, ip, full0 = work
    steps = []

    def do(fn, dirty, label):
        fn()
        steps.append(_step(H, sc, ip, dirty, label))

    # lead time / yield live on PartSource and on-hand in OnHand, so those three
    # go through the helper that knows where the cell actually is
    do(lambda: H.set_param(sc, _part_idx(store, "SUB"), "lead_time", 30),
       {"SUB@F1"}, "1 lead_time")
    do(lambda: H.set_param(sc, _part_idx(store, "FG"), "yield", 0.5),
       {"FG@F1"}, "2 yield")
    do(lambda: H.set_param(sc, _part_idx(store, "RAW1"), "onhand", 0.0),
       {"RAW1@F1"}, "3 onhand")
    do(lambda: sc.set("IndependentDemand",
                      _row_idx(sc, "IndependentDemand", "D1"), "Quantity",
                      400.0),
       {"FG@F1"}, "4 demand qty")
    do(lambda: sc.set("IndependentDemand",
                      _row_idx(sc, "IndependentDemand", "D1"), "DueDate",
                      "2026-10-20"),
       {"FG@F1"}, "5 demand date")
    do(lambda: sc.set("BillOfMaterial", _row_idx(sc, "BillOfMaterial", "B1"),
                      "QuantityPer", 5.0),
       {"FG@F1"}, "6 bom qty_per")
    do(lambda: sc.set("Part", _part_idx(store, "SUB"), "SafetyStock", 200.0),
       {"SUB@F1"}, "7 safety_stock")
    do(lambda: sc.insert("IndependentDemand",
                         mk_order("SEQ-1", "MID", 60.0, "2026-11-05",
                                  site="F2")),
       {"MID@F2"}, "8 insert demand")
    do(lambda: sc.delete("IndependentDemand", _row_idx(sc, "IndependentDemand", "D3")),
       {"SUB@F1"}, "9 delete demand")

    assert len(steps) == 9
    # the delta really is a delta
    assert sc.delta_cells() > 0
    assert sc.parent is base
    H.assert_plans_equal(plan(base, today=TODAY), full0, label="base-intact",
                         names=("base-now", "base-before"))


def test_repeating_the_same_edit_is_idempotent(H, work):
    store, base, sc, ip, full0 = work
    i = _part_idx(store, "FG")
    H.set_param(sc, i, "lead_time", 60)
    first = _step(H, sc, ip, {"FG@F1"}, "lead_time -> 60 (a)")
    snap = ip.result().snapshot()   # detached: result() hands back the live object
    H.set_param(sc, i, "lead_time", 60)
    _step(H, sc, ip, {"FG@F1"}, "lead_time -> 60 (b)")
    H.assert_plans_equal(ip.result(), snap, label="idempotent",
                         names=("second", "first"))
    assert first["recomputed"] >= 1


def test_reverting_a_change_restores_the_original_plan(H, work):
    store, base, sc, ip, full0 = work
    i = _part_idx(store, "FG")
    original = H.get_param(sc, i, "lead_time")
    H.set_param(sc, i, "lead_time", 90)
    _step(H, sc, ip, {"FG@F1"}, "forward")
    H.set_param(sc, i, "lead_time", original)
    _step(H, sc, ip, {"FG@F1"}, "back")
    H.assert_plans_equal(ip.result(), full0, label="round-trip",
                         names=("after-revert", "cold"))


# =============================================================================
# pruning
# =============================================================================
def test_leaf_change_prunes_the_rest_of_the_network(H, work):
    store, base, sc, ip, full0 = work
    g = Graph.build(sc)
    assert not (g.edges_down.get("RAW2@F1") or []), "RAW2@F1 should be a leaf"

    H.set_param(sc, _part_idx(store, "RAW2"), "onhand", 123.0)
    info = _step(H, sc, ip, {"RAW2@F1"}, "leaf onhand change")

    total = len(full0.nodes)
    assert info["recomputed"] < total, (
        "a leaf Buy part's onhand cannot affect anything downstream, yet %d of "
        "%d nodes were recomputed" % (info["recomputed"], total))
    assert info["recomputed"] == 1
    assert int(info["skipped"]) >= 0


def test_untouched_branch_is_not_recomputed(H, work):
    store, base, sc, ip, full0 = work
    # RAW1 hangs off SUB only; changing it must not touch FG, MID or RAW2
    sc.set("Part", _part_idx(store, "RAW1"), "SafetyStock", 999.0)
    info = _step(H, sc, ip, {"RAW1@F1"}, "RAW1 safety_stock")
    assert info["recomputed"] < len(full0.nodes)
    touched = set(info["nodes"])
    assert touched <= ALL_NODES
    assert "FG@F1" not in touched, \
        "an upstream consumer must never be dragged into a downstream change"


# =============================================================================
# property test on a generated network
# =============================================================================
MUT_KINDS = (
    "lead_time", "yield", "onhand", "safety_stock",
    "demand_qty", "demand_date", "bom_qty_per",
    "insert_demand", "delete_demand",
)

DATES = [
    "2026-10-10", "2026-10-20", "2026-10-31",
    "2026-11-05", "2026-11-15", "2026-11-28",
    "2026-12-01", "2026-12-20",
    "2027-01-15", "2027-02-28",
]


def mutation_schedule(rng, n=40):
    """A deterministic shuffle that still covers every mutation kind."""
    reps = n // len(MUT_KINDS) + 1
    sched = (list(MUT_KINDS) * reps)[:n]
    rng.shuffle(sched)
    assert set(sched) == set(MUT_KINDS)
    return sched


def _apply_mutation(H, sc, rng, seq, kind):
    """One deterministic edit. Returns (kind actually applied, label, dirty)."""
    parts = list(sc.rows("Part"))
    dems = list(sc.rows("IndependentDemand"))
    boms = list(sc.rows("BillOfMaterial"))

    if kind in ("demand_qty", "demand_date", "delete_demand") and not dems:
        kind = "insert_demand"
    if kind == "bom_qty_per" and not boms:
        kind = "onhand"

    if kind == "lead_time":
        idx = rng.choice(parts)
        val = rng.choice([0, 1, 3, 7, 14, 21, 45, 90])
        H.set_param(sc, idx, "lead_time", val)
        return (kind, "lead_time=%s" % val, {H.node_of_part_row(sc, idx)})

    if kind == "yield":
        idx = rng.choice(parts)
        val = rng.choice([0.5, 0.7, 0.85, 0.95, 1.0])
        H.set_param(sc, idx, "yield", val)
        return (kind, "yield=%s" % val, {H.node_of_part_row(sc, idx)})

    if kind == "onhand":
        idx = rng.choice(parts)
        val = rng.choice([0.0, 10.0, 100.0, 5000.0])
        H.set_param(sc, idx, "onhand", val)
        return (kind, "onhand=%s" % val, {H.node_of_part_row(sc, idx)})

    if kind == "safety_stock":
        idx = rng.choice(parts)
        val = rng.choice([0.0, 5.0, 50.0, 500.0])
        sc.set("Part", idx, "SafetyStock", val)
        return (kind, "safety_stock=%s" % val, {H.node_of_part_row(sc, idx)})

    if kind == "demand_qty":
        idx = rng.choice(dems)
        val = rng.choice([1.0, 25.0, 300.0, 12000.0])
        node = H.node_of_demand_row(sc, idx)
        sc.set("IndependentDemand", idx, "Quantity", val)
        return (kind, "demand_qty=%s" % val, {node})

    if kind == "demand_date":
        idx = rng.choice(dems)
        val = rng.choice(DATES)
        node = H.node_of_demand_row(sc, idx)
        sc.set("IndependentDemand", idx, "DueDate", val)
        return (kind, "demand_date=%s" % val, {node})

    if kind == "bom_qty_per":
        idx = rng.choice(boms)
        val = rng.choice([0.25, 1.0, 2.0, 7.0])
        node = H.node_of_bom_parent(sc, idx)
        sc.set("BillOfMaterial", idx, "QuantityPer", val)
        return (kind, "bom_qty_per=%s" % val, {node})

    if kind == "insert_demand":
        pidx = rng.choice(parts)
        part = sc.get("Part", pidx, "Name")
        site = sc.get("Part", pidx, "Site")
        sc.insert("IndependentDemand",
                  mk_order("PROP-%03d" % seq, part,
                           rng.choice([10.0, 250.0, 3000.0]),
                           rng.choice(DATES), site=site))
        return (kind, "insert_demand %s@%s" % (part, site),
                {"%s@%s" % (part, site)})

    # delete_demand
    idx = rng.choice(dems)
    node = H.node_of_demand_row(sc, idx)
    sc.delete("IndependentDemand", idx)
    return (kind, "delete_demand", {node})


def test_property_forty_random_mutations_stay_equivalent(H):
    """40 deterministic pseudo-random edits; full equivalence after each one."""
    store = H.synth_store("small", seed=42)
    base = H.base_scenario(store)
    sc = base.branch("亂數壓測")

    ip = IncrementalPlanner(sc, today=TODAY)
    full0 = ip.full()
    total = len(full0.nodes)
    assert total > 10, "the 'small' preset looks too small to be meaningful"
    H.assert_plans_equal(full0, plan(sc, today=TODAY), label="cold",
                         names=("planner.full", "plan"))

    rng = random.Random(20261008)
    sched = mutation_schedule(rng, 40)
    pruned_at_least_once = False
    recomputed_total = 0
    applied = set()

    for seq in range(40):
        kind, label, dirty = _apply_mutation(H, sc, rng, seq, sched[seq])
        applied.add(kind)
        ip.invalidate(set(dirty))
        info = ip.recompute()
        recomputed_total += info["recomputed"]
        if info["recomputed"] < total:
            pruned_at_least_once = True
        H.assert_plans_equal(
            ip.result(), plan(sc, today=TODAY),
            label="step %d: %s (dirty=%s)" % (seq, label, sorted(dirty)),
            names=("incremental", "full"),
        )

    assert applied == set(MUT_KINDS), \
        "the run missed these mutation kinds: %s" % sorted(set(MUT_KINDS) - applied)
    assert pruned_at_least_once, \
        "incremental recompute never pruned anything in 40 mutations"
    assert recomputed_total < 40 * total, \
        "incremental work (%d) was no cheaper than 40 full plans (%d)" % (
            recomputed_total, 40 * total)
    assert sc.delta_cells() > 0


def test_leaf_pruning_on_a_generated_network(H):
    store = H.synth_store("small", seed=7)
    base = H.base_scenario(store)
    sc = base.branch("剪枝")

    ip = IncrementalPlanner(sc, today=TODAY)
    full0 = ip.full()
    total = len(full0.nodes)

    leaves = []
    for n in H.leaf_nodes(sc):
        pidx = store.table("Part").idx_of(n)
        if pidx is not None and sc.get("Part", pidx, "Type") == "Buy":
            leaves.append(n)
    assert leaves, "the generated network has no leaf Buy part"
    leaf = sorted(leaves)[0]
    idx = store.table("Part").idx_of(leaf)

    H.set_param(sc, idx, "onhand", 999999.0)
    ip.invalidate({leaf})
    info = ip.recompute()

    assert info["recomputed"] < total, (
        "editing leaf %s recomputed %d of %d nodes" % (leaf, info["recomputed"], total))
    assert info["recomputed"] <= 1
    H.assert_plans_equal(ip.result(), plan(sc, today=TODAY), label="leaf prune",
                         names=("incremental", "full"))


def test_incremental_is_faster_than_a_full_replan(H):
    store = H.synth_store("small", seed=42)
    base = H.base_scenario(store)
    sc = base.branch("效能")

    ip = IncrementalPlanner(sc, today=TODAY)
    full0 = ip.full()
    total = len(full0.nodes)

    t0 = time.perf_counter()
    plan(sc, today=TODAY)
    full_ms = (time.perf_counter() - t0) * 1000.0

    leaf = sorted(H.leaf_nodes(sc))[0]
    idx = store.table("Part").idx_of(leaf)
    H.set_param(sc, idx, "onhand", 4242.0)
    ip.invalidate({leaf})
    info = ip.recompute()

    assert info["recomputed"] < total
    # generous floor so a fast machine's timer noise cannot fail the gate
    assert float(info["ms"]) <= max(full_ms, 3.0), (
        "a one-leaf recompute took %.3f ms against a %.3f ms full plan"
        % (float(info["ms"]), full_ms))
