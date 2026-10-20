# -*- coding: utf-8 -*-
"""engine/mrp.py -- single-node netting and the full plan.

Contract: CONTRACTS.md section 4. Every expected number below is computed by
hand in the test body (or in the comment next to it) and asserted exactly.
No synthetic data here on purpose: each case is a minimal hand-made Store so
a failure points at one rule of the algorithm.

Anchor: TODAY == "2026-10-08". 2026 is not a leap year.
"""

import pytest

from engine.mrp import TODAY, compute_node, plan


def test_today_anchor_is_the_contract_value():
    # Every hand-computed date in this module depends on this constant.
    assert TODAY == "2026-10-08"


# =============================================================================
# 1. Buy part, no shortfall
# =============================================================================
def test_buy_enough_onhand_means_no_planned_order(H):
    store, sc = H.build_scn(
        parts=[H.mk_part("RAW-A", "F1", type="Buy", lead_time=10, onhand=100.0)],
        demands=[H.mk_demand("D1", "RAW-A", 40.0, "2026-11-01")],
    )
    res = plan(sc, today=TODAY)

    # 100 - 40 = 60 >= safety 0 -> nothing to plan
    assert H.planned_of(res, "RAW-A@F1") == []

    dem = H.events_of(res, "RAW-A@F1", "demand")
    assert len(dem) == 1
    assert dem[0]["date"] == "2026-11-01"
    assert dem[0]["qty"] == pytest.approx(40.0, abs=1e-6)
    assert dem[0]["peg"] == "D1"

    s = res.summary()
    assert set(s) == {"planned", "late", "max_late_days", "shortage_nodes"}
    assert s["planned"] == 0
    assert s["late"] == 0
    assert s["max_late_days"] == 0
    assert list(s["shortage_nodes"]) == []
    assert res.today == TODAY


# =============================================================================
# 2. Buy part, shortfall -> exactly one planned order
# =============================================================================
def test_buy_shortfall_makes_one_planned_order(H):
    store, sc = H.build_scn(
        parts=[H.mk_part("RAW-A", "F1", type="Buy", lead_time=10, onhand=10.0)],
        demands=[H.mk_demand("D1", "RAW-A", 40.0, "2026-11-01")],
    )
    res = plan(sc, today=TODAY)

    # balance 10 - 40 = -30 -> need = 0 - (-30) = 30, no lot sizing
    po = H.planned_of(res, "RAW-A@F1")
    assert len(po) == 1
    p = po[0]
    assert p["qty"] == pytest.approx(30.0, abs=1e-6)
    assert p["receipt_date"] == "2026-11-01"
    assert p["release_date"] == "2026-10-22"   # 2026-11-01 minus 10 days
    assert p["late_days"] == 0
    assert p["peg"] == "D1"
    assert p["node"] == "RAW-A@F1"

    s = res.summary()
    assert s["planned"] == 1
    assert s["late"] == 0
    assert s["max_late_days"] == 0
    assert list(s["shortage_nodes"]) == ["RAW-A@F1"]


def test_compute_node_matches_plan_for_one_node(H):
    store, sc = H.build_scn(
        parts=[H.mk_part("RAW-A", "F1", type="Buy", lead_time=10, onhand=10.0)],
        demands=[H.mk_demand("D1", "RAW-A", 40.0, "2026-11-01")],
    )
    nr = compute_node(sc, "RAW-A@F1", [], TODAY)
    assert nr.node == "RAW-A@F1"
    assert len(nr.planned) == 1
    assert nr.planned[0]["qty"] == pytest.approx(30.0, abs=1e-6)
    assert nr.planned[0]["release_date"] == "2026-10-22"
    assert nr.explode == {} or all(not v for v in nr.explode.values()), \
        "a Buy leaf must not explode anything"

    res = plan(sc, today=TODAY)
    assert H.norm_planned(nr.planned) == H.norm_planned(res.nodes["RAW-A@F1"].planned)
    assert H.norm_events(nr.events) == H.norm_events(res.nodes["RAW-A@F1"].events)


# =============================================================================
# 3. Lot sizing: min_qty and multiple_qty
# =============================================================================
@pytest.mark.parametrize("need,min_qty,multiple_qty,expect", [
    # need below min_qty -> lifted to the minimum
    (5.0, 100.0, 0.0, 100.0),
    # pure multiple rounding
    (30.0, 0.0, 25.0, 50.0),
    # need just above a multiple -> next multiple
    (51.0, 0.0, 25.0, 75.0),
    # need exactly on a multiple -> must NOT over-round
    (50.0, 0.0, 25.0, 50.0),
    # min first, then round up to the multiple: max(50,100)=100 -> 120
    (50.0, 100.0, 30.0, 120.0),
    # min applied, already a multiple
    (120.0, 100.0, 30.0, 120.0),
    # just above a multiple with a min in play
    (121.0, 100.0, 30.0, 150.0),
    # no lot rules at all
    (7.0, 0.0, 0.0, 7.0),
])
def test_lot_sizing(H, need, min_qty, multiple_qty, expect):
    store, sc = H.build_scn(
        parts=[H.mk_part("RAW-A", "F1", type="Buy", lead_time=0, onhand=0.0,
                         min_qty=min_qty, multiple_qty=multiple_qty)],
        demands=[H.mk_demand("D1", "RAW-A", need, "2026-11-01")],
    )
    res = plan(sc, today=TODAY)
    po = H.planned_of(res, "RAW-A@F1")
    assert len(po) == 1
    assert po[0]["qty"] == pytest.approx(expect, abs=1e-6)
    assert po[0]["receipt_date"] == "2026-11-01"
    assert po[0]["release_date"] == "2026-11-01"   # lead_time 0
    assert po[0]["late_days"] == 0


def test_lot_size_excess_carries_into_the_balance(H):
    """min_qty 100 against a need of 40 leaves 60 on hand for the next demand."""
    store, sc = H.build_scn(
        parts=[H.mk_part("RAW-A", "F1", type="Buy", lead_time=0, onhand=0.0,
                         min_qty=100.0)],
        demands=[
            H.mk_demand("D1", "RAW-A", 40.0, "2026-10-20"),
            H.mk_demand("D2", "RAW-A", 40.0, "2026-11-20"),
        ],
    )
    res = plan(sc, today=TODAY)
    po = H.planned_of(res, "RAW-A@F1")
    # 2026-10-20: 0-40 = -40 -> need 40 -> lot 100 -> balance 60
    # 2026-11-20: 60-40 =  20 -> no shortfall
    assert len(po) == 1, "the lot-size excess was not carried forward: %s" % po
    assert po[0]["qty"] == pytest.approx(100.0, abs=1e-6)
    assert po[0]["receipt_date"] == "2026-10-20"
    assert po[0]["peg"] == "D1"


# =============================================================================
# 4. Lead time pushing release_date before TODAY -> clamp + late_days
# =============================================================================
def test_release_date_clamped_to_today_with_late_days(H):
    store, sc = H.build_scn(
        parts=[H.mk_part("RAW-A", "F1", type="Buy", lead_time=30, onhand=0.0)],
        demands=[H.mk_demand("D1", "RAW-A", 40.0, "2026-10-15")],
    )
    res = plan(sc, today=TODAY)
    po = H.planned_of(res, "RAW-A@F1")
    assert len(po) == 1
    p = po[0]
    assert p["qty"] == pytest.approx(40.0, abs=1e-6)
    assert p["receipt_date"] == "2026-10-15"
    # raw release = 2026-10-15 - 30d = 2026-09-15 < TODAY -> clamp to TODAY
    assert p["release_date"] == "2026-10-08"
    # (2026-10-08 - 2026-09-15).days = 15 (to Sep 30) + 8 = 23
    assert p["late_days"] == 23

    s = res.summary()
    assert s["planned"] == 1
    assert s["late"] == 1
    assert s["max_late_days"] == 23

    peg = res.pegging()
    assert "D1" in peg
    assert peg["D1"]["late_days"] == 23
    assert "RAW-A@F1" in peg["D1"]["nodes"]
    assert peg["D1"]["qty"] > 0


def test_release_date_exactly_on_today_is_not_late(H):
    # due 2026-10-15 with lead_time 7 -> release 2026-10-08 == TODAY
    store, sc = H.build_scn(
        parts=[H.mk_part("RAW-A", "F1", type="Buy", lead_time=7, onhand=0.0)],
        demands=[H.mk_demand("D1", "RAW-A", 40.0, "2026-10-15")],
    )
    res = plan(sc, today=TODAY)
    po = H.planned_of(res, "RAW-A@F1")
    assert len(po) == 1
    assert po[0]["release_date"] == "2026-10-08"
    assert po[0]["late_days"] == 0, "release == today must not count as late"
    assert res.summary()["late"] == 0


# =============================================================================
# 5. safety_stock raises the trigger point
# =============================================================================
def test_safety_stock_raises_the_trigger(H):
    parts_hi = [H.mk_part("RAW-A", "F1", type="Buy", lead_time=5, onhand=100.0,
                          safety_stock=60.0)]
    parts_lo = [H.mk_part("RAW-A", "F1", type="Buy", lead_time=5, onhand=100.0,
                          safety_stock=0.0)]
    dem = [H.mk_demand("D1", "RAW-A", 50.0, "2026-11-01")]

    store_lo, sc_lo = H.build_scn(parts=parts_lo, demands=dem)
    assert H.planned_of(plan(sc_lo, today=TODAY), "RAW-A@F1") == [], \
        "100 - 50 = 50 >= 0 means nothing to plan without safety stock"

    store_hi, sc_hi = H.build_scn(parts=parts_hi, demands=dem)
    po = H.planned_of(plan(sc_hi, today=TODAY), "RAW-A@F1")
    # balance 100-50 = 50 < safety 60 -> need = 60 - 50 = 10
    assert len(po) == 1
    assert po[0]["qty"] == pytest.approx(10.0, abs=1e-6)
    assert po[0]["receipt_date"] == "2026-11-01"
    assert po[0]["release_date"] == "2026-10-27"   # minus 5 days
    assert po[0]["late_days"] == 0


def test_safety_stock_adds_on_top_of_a_shortfall(H):
    store, sc = H.build_scn(
        parts=[H.mk_part("RAW-A", "F1", type="Buy", lead_time=0, onhand=0.0,
                         safety_stock=50.0)],
        demands=[H.mk_demand("D1", "RAW-A", 40.0, "2026-11-01")],
    )
    po = H.planned_of(plan(sc, today=TODAY), "RAW-A@F1")
    # balance -40 < 50 -> need = 50 - (-40) = 90
    assert len(po) == 1
    assert po[0]["qty"] == pytest.approx(90.0, abs=1e-6)


# =============================================================================
# 6. Event ordering: same-day receipt settles before the demand
# =============================================================================
def test_same_day_receipt_settles_before_demand(H):
    store, sc = H.build_scn(
        parts=[H.mk_part("RAW-A", "F1", type="Buy", lead_time=5, onhand=0.0)],
        demands=[H.mk_demand("D1", "RAW-A", 50.0, "2026-11-01")],
        supplies=[H.mk_supply("S1", "RAW-A", 50.0, "2026-11-01")],
    )
    res = plan(sc, today=TODAY)
    assert H.planned_of(res, "RAW-A@F1") == [], \
        "same-day supply must be netted before the demand (先收後扣)"
    assert len(H.events_of(res, "RAW-A@F1", "receipt")) == 1
    assert len(H.events_of(res, "RAW-A@F1", "demand")) == 1


def test_demand_before_a_later_supply_still_plans(H):
    store, sc = H.build_scn(
        parts=[H.mk_part("RAW-A", "F1", type="Buy", lead_time=5, onhand=0.0)],
        demands=[H.mk_demand("D1", "RAW-A", 50.0, "2026-10-20")],
        supplies=[H.mk_supply("S1", "RAW-A", 50.0, "2026-11-01")],
    )
    po = H.planned_of(plan(sc, today=TODAY), "RAW-A@F1")
    assert len(po) == 1
    assert po[0]["qty"] == pytest.approx(50.0, abs=1e-6)
    assert po[0]["receipt_date"] == "2026-10-20"
    assert po[0]["release_date"] == "2026-10-15"


def test_running_balance_carries_across_periods(H):
    store, sc = H.build_scn(
        parts=[H.mk_part("RAW-A", "F1", type="Buy", lead_time=10, onhand=100.0)],
        demands=[
            H.mk_demand("D1", "RAW-A", 60.0, "2026-10-20"),
            H.mk_demand("D2", "RAW-A", 60.0, "2026-11-20"),
        ],
    )
    po = H.planned_of(plan(sc, today=TODAY), "RAW-A@F1")
    # 2026-10-20: 100-60 = 40 (ok); 2026-11-20: 40-60 = -20 -> need 20
    assert len(po) == 1
    assert po[0]["qty"] == pytest.approx(20.0, abs=1e-6)
    assert po[0]["receipt_date"] == "2026-11-20"
    assert po[0]["release_date"] == "2026-11-10"
    assert po[0]["peg"] == "D2"


# =============================================================================
# 7. Two-level Make BOM
# =============================================================================
def _two_level(H):
    return H.build_scn(
        parts=[
            H.mk_part("FG", "F1", type="Make", lead_time=7, yld=0.8, onhand=0.0),
            H.mk_part("SUB", "F1", type="Make", lead_time=5, yld=0.5, onhand=0.0),
            H.mk_part("RAW", "F1", type="Buy", lead_time=14, yld=1.0, onhand=0.0),
        ],
        boms=[
            H.mk_bom("B1", "FG", "SUB", qty_per=2.0),
            H.mk_bom("B2", "SUB", "RAW", qty_per=3.0),
        ],
        demands=[H.mk_demand("D1", "FG", 100.0, "2026-12-01")],
    )


def test_two_level_make_bom_explodes_and_dates_at_release(H):
    store, sc = _two_level(H)
    res = plan(sc, today=TODAY)

    fg = H.planned_of(res, "FG@F1")
    assert len(fg) == 1
    assert fg[0]["qty"] == pytest.approx(100.0, abs=1e-6)
    assert fg[0]["receipt_date"] == "2026-12-01"
    assert fg[0]["release_date"] == "2026-11-24"   # minus 7 days
    assert fg[0]["late_days"] == 0

    # dependent demand on SUB = 100 / 0.8 * 2 = 250, dated at FG's release
    sub_dem = H.events_of(res, "SUB@F1", "demand")
    assert len(sub_dem) == 1
    assert sub_dem[0]["qty"] == pytest.approx(250.0, abs=1e-6)
    assert sub_dem[0]["date"] == "2026-11-24"
    assert sub_dem[0]["peg"] == "D1"

    sub = H.planned_of(res, "SUB@F1")
    assert len(sub) == 1
    assert sub[0]["qty"] == pytest.approx(250.0, abs=1e-6)
    assert sub[0]["receipt_date"] == "2026-11-24"
    assert sub[0]["release_date"] == "2026-11-19"   # minus 5 days

    # dependent demand on RAW = 250 / 0.5 * 3 = 1500, dated at SUB's release
    raw_dem = H.events_of(res, "RAW@F1", "demand")
    assert len(raw_dem) == 1
    assert raw_dem[0]["qty"] == pytest.approx(1500.0, abs=1e-6)
    assert raw_dem[0]["date"] == "2026-11-19"

    raw = H.planned_of(res, "RAW@F1")
    assert len(raw) == 1
    assert raw[0]["qty"] == pytest.approx(1500.0, abs=1e-6)
    assert raw[0]["receipt_date"] == "2026-11-19"
    assert raw[0]["release_date"] == "2026-11-05"   # minus 14 days
    assert raw[0]["late_days"] == 0

    assert res.summary()["planned"] == 3
    assert res.summary()["late"] == 0


def test_graph_edges_follow_the_bom(H):
    store, sc = _two_level(H)
    g = H.graph_of(sc)
    assert set(g.nodes) == {"FG@F1", "SUB@F1", "RAW@F1"}
    assert g.edges_down.get("FG@F1") == ["SUB@F1"]
    assert g.edges_down.get("SUB@F1") == ["RAW@F1"]
    assert not g.edges_down.get("RAW@F1")
    assert "FG@F1" in g.edges_up.get("SUB@F1", [])
    # topological order: consumer before supplier
    assert g.topo.index("FG@F1") < g.topo.index("SUB@F1") < g.topo.index("RAW@F1")
    assert g.descendants({"FG@F1"}) >= {"SUB@F1", "RAW@F1"}
    assert g.descendants({"RAW@F1"}) - {"RAW@F1"} == set()


def test_scrap_factor_in_the_explosion(H):
    store, sc = H.build_scn(
        parts=[
            H.mk_part("FG", "F1", type="Make", lead_time=0, yld=0.8, onhand=0.0),
            H.mk_part("CHILD", "F1", type="Buy", lead_time=0, onhand=0.0),
        ],
        boms=[H.mk_bom("B1", "FG", "CHILD", qty_per=2.0, scrap=0.25)],
        demands=[H.mk_demand("D1", "FG", 100.0, "2026-12-01")],
    )
    res = plan(sc, today=TODAY)
    # 100 / 0.8 * 2 * (1 + 0.25) = 312.5
    dem = H.events_of(res, "CHILD@F1", "demand")
    assert len(dem) == 1
    assert dem[0]["qty"] == pytest.approx(312.5, abs=1e-6)
    assert dem[0]["date"] == "2026-12-01"
    po = H.planned_of(res, "CHILD@F1")
    assert len(po) == 1
    assert po[0]["qty"] == pytest.approx(312.5, abs=1e-6)


# =============================================================================
# 8. Planning BOM with option_ratio
# =============================================================================
def test_planning_bom_splits_demand_60_40(H):
    store, sc = H.build_scn(
        parts=[
            H.mk_part("CFG", "F1", type="Make", lead_time=0, yld=1.0, onhand=0.0),
            H.mk_part("OPT-A", "F1", type="Buy", lead_time=10, onhand=0.0),
            H.mk_part("OPT-B", "F1", type="Buy", lead_time=20, onhand=0.0),
        ],
        boms=[
            H.mk_bom("PB1", "CFG", "OPT-A", qty_per=1.0,
                     bom_type="Planning", option_ratio=60.0),
            H.mk_bom("PB2", "CFG", "OPT-B", qty_per=1.0,
                     bom_type="Planning", option_ratio=40.0),
        ],
        demands=[H.mk_demand("D1", "CFG", 1000.0, "2026-11-30")],
    )
    res = plan(sc, today=TODAY)

    cfg = H.planned_of(res, "CFG@F1")
    assert len(cfg) == 1
    assert cfg[0]["qty"] == pytest.approx(1000.0, abs=1e-6)
    assert cfg[0]["release_date"] == "2026-11-30"   # lead_time 0

    a_dem = H.events_of(res, "OPT-A@F1", "demand")
    b_dem = H.events_of(res, "OPT-B@F1", "demand")
    assert len(a_dem) == 1 and len(b_dem) == 1
    # 1000 / 1.0 * 1 * 60/100 = 600 ; * 40/100 = 400
    assert a_dem[0]["qty"] == pytest.approx(600.0, abs=1e-6)
    assert b_dem[0]["qty"] == pytest.approx(400.0, abs=1e-6)
    assert a_dem[0]["date"] == "2026-11-30"
    assert b_dem[0]["date"] == "2026-11-30"
    assert a_dem[0]["peg"] == "D1"
    assert b_dem[0]["peg"] == "D1"

    a_po = H.planned_of(res, "OPT-A@F1")
    b_po = H.planned_of(res, "OPT-B@F1")
    assert len(a_po) == 1 and len(b_po) == 1
    assert a_po[0]["qty"] == pytest.approx(600.0, abs=1e-6)
    assert a_po[0]["release_date"] == "2026-11-20"   # 11-30 minus 10
    assert b_po[0]["qty"] == pytest.approx(400.0, abs=1e-6)
    assert b_po[0]["release_date"] == "2026-11-10"   # 11-30 minus 20

    # the two option legs must add back up to the parent quantity
    assert a_po[0]["qty"] + b_po[0]["qty"] == pytest.approx(1000.0, abs=1e-6)


def test_normal_bom_ignores_option_ratio(H):
    """A Normal BOM must use qty_per as-is even when option_ratio is set."""
    store, sc = H.build_scn(
        parts=[
            H.mk_part("FG", "F1", type="Make", lead_time=0, yld=1.0, onhand=0.0),
            H.mk_part("CHILD", "F1", type="Buy", lead_time=0, onhand=0.0),
        ],
        boms=[H.mk_bom("B1", "FG", "CHILD", qty_per=1.0,
                       bom_type="Normal", option_ratio=25.0)],
        demands=[H.mk_demand("D1", "FG", 200.0, "2026-11-30")],
    )
    res = plan(sc, today=TODAY)
    dem = H.events_of(res, "CHILD@F1", "demand")
    assert len(dem) == 1
    assert dem[0]["qty"] == pytest.approx(200.0, abs=1e-6)


# =============================================================================
# 9. Transfer sourcing
# =============================================================================
def test_transfer_pushes_demand_to_the_source_site(H):
    store, sc = H.build_scn(
        parts=[
            H.mk_part("DIE", "F1", type="Transfer", lead_time=3, yld=1.0, onhand=0.0),
            H.mk_part("DIE", "F2", type="Buy", lead_time=7, yld=1.0, onhand=0.0),
        ],
        sources=[H.mk_source("PS1", "DIE", "Transfer", site="F1",
                             source_site="F2", lead_time=3, yld=1.0)],
        demands=[H.mk_demand("D1", "DIE", 100.0, "2026-12-01", site="F1")],
    )
    res = plan(sc, today=TODAY)

    f1 = H.planned_of(res, "DIE@F1")
    assert len(f1) == 1
    assert f1[0]["qty"] == pytest.approx(100.0, abs=1e-6)
    assert f1[0]["receipt_date"] == "2026-12-01"
    assert f1[0]["release_date"] == "2026-11-28"   # minus 3 days

    # same quantity pushed to the source site, dated at the release
    f2_dem = H.events_of(res, "DIE@F2", "demand")
    assert len(f2_dem) == 1
    assert f2_dem[0]["qty"] == pytest.approx(100.0, abs=1e-6)
    assert f2_dem[0]["date"] == "2026-11-28"
    assert f2_dem[0]["peg"] == "D1"

    f2 = H.planned_of(res, "DIE@F2")
    assert len(f2) == 1
    assert f2[0]["qty"] == pytest.approx(100.0, abs=1e-6)
    assert f2[0]["release_date"] == "2026-11-21"   # 11-28 minus 7

    g = H.graph_of(sc)
    assert "DIE@F2" in g.edges_down.get("DIE@F1", [])


# =============================================================================
# 10. Pegging
# =============================================================================
def test_component_planned_order_carries_the_independent_demand_id(H):
    store, sc = _two_level(H)
    res = plan(sc, today=TODAY)
    for node in ("FG@F1", "SUB@F1", "RAW@F1"):
        po = H.planned_of(res, node)
        assert len(po) == 1
        assert po[0]["peg"] == "D1", \
            "%s lost the peg back to the originating demand" % node

    peg = res.pegging()
    assert "D1" in peg
    assert set(peg["D1"]) >= {"late_days", "nodes", "qty"}
    assert {"FG@F1", "SUB@F1", "RAW@F1"} <= set(peg["D1"]["nodes"])
    assert peg["D1"]["late_days"] == 0


def test_two_demands_keep_separate_pegs_down_the_chain(H):
    store, sc = H.build_scn(
        parts=[
            H.mk_part("FG", "F1", type="Make", lead_time=0, yld=1.0, onhand=0.0),
            H.mk_part("RAW", "F1", type="Buy", lead_time=0, onhand=0.0),
        ],
        boms=[H.mk_bom("B1", "FG", "RAW", qty_per=1.0)],
        demands=[
            H.mk_demand("D1", "FG", 100.0, "2026-11-01"),
            H.mk_demand("D2", "FG", 200.0, "2026-12-01"),
        ],
    )
    res = plan(sc, today=TODAY)

    fg = H.planned_of(res, "FG@F1")
    assert len(fg) == 2
    assert [p["peg"] for p in fg] == ["D1", "D2"]
    assert [round(float(p["qty"]), 6) for p in fg] == [100.0, 200.0]

    raw = H.planned_of(res, "RAW@F1")
    assert len(raw) == 2
    assert [(p["peg"], round(float(p["qty"]), 6), p["receipt_date"]) for p in raw] == [
        ("D1", 100.0, "2026-11-01"),
        ("D2", 200.0, "2026-12-01"),
    ]

    peg = res.pegging()
    assert {"D1", "D2"} <= set(peg)


# =============================================================================
# 11. node_table buckets
# =============================================================================
def test_node_table_buckets_reconcile_with_the_events(H):
    store, sc = H.build_scn(
        parts=[H.mk_part("RAW-A", "F1", type="Buy", lead_time=10, onhand=100.0)],
        demands=[
            H.mk_demand("D1", "RAW-A", 60.0, "2026-10-20"),
            H.mk_demand("D2", "RAW-A", 60.0, "2026-11-20"),
        ],
        supplies=[H.mk_supply("S1", "RAW-A", 5.0, "2026-10-26")],
    )
    res = plan(sc, today=TODAY)
    rows = res.node_table("RAW-A@F1", bucket="week")
    assert isinstance(rows, list)
    assert rows, "node_table returned no buckets"
    for r in rows:
        assert set(r) >= {"bucket", "demand", "sched_receipt",
                          "planned_receipt", "projected"}

    assert sum(float(r["demand"]) for r in rows) == pytest.approx(120.0, abs=1e-6)
    assert sum(float(r["sched_receipt"]) for r in rows) == pytest.approx(5.0, abs=1e-6)
    planned_total = sum(float(p["qty"]) for p in H.planned_of(res, "RAW-A@F1"))
    assert sum(float(r["planned_receipt"]) for r in rows) == pytest.approx(
        planned_total, abs=1e-6)
    # buckets must be ordered
    labels = [str(r["bucket"]) for r in rows]
    assert labels == sorted(labels)


# =============================================================================
# 12. Shared component across two parents
# =============================================================================
def test_shared_component_merges_demand_from_two_parents(H):
    store, sc = H.build_scn(
        parts=[
            H.mk_part("FG1", "F1", type="Make", lead_time=0, yld=1.0, onhand=0.0),
            H.mk_part("FG2", "F1", type="Make", lead_time=0, yld=1.0, onhand=0.0),
            H.mk_part("RAW", "F1", type="Buy", lead_time=0, onhand=50.0),
        ],
        boms=[
            H.mk_bom("B1", "FG1", "RAW", qty_per=1.0),
            H.mk_bom("B2", "FG2", "RAW", qty_per=2.0),
        ],
        demands=[
            H.mk_demand("D1", "FG1", 100.0, "2026-11-01"),
            H.mk_demand("D2", "FG2", 100.0, "2026-11-01"),
        ],
    )
    res = plan(sc, today=TODAY)
    dem = H.events_of(res, "RAW@F1", "demand")
    # 100*1 from FG1 and 100*2 from FG2, both dated 2026-11-01
    assert len(dem) == 2
    assert sorted(round(float(e["qty"]), 6) for e in dem) == [100.0, 200.0]
    assert {e["peg"] for e in dem} == {"D1", "D2"}

    po = H.planned_of(res, "RAW@F1")
    # onhand 50 absorbs part of the first shortfall; total planned = 300 - 50 = 250
    assert sum(round(float(p["qty"]), 6) for p in po) == pytest.approx(250.0, abs=1e-6)
    assert res.summary()["planned"] == len(po) + 2


# =============================================================================
# 13. Zero / degenerate inputs must not explode
# =============================================================================
def test_zero_qty_demand_plans_nothing(H):
    store, sc = H.build_scn(
        parts=[H.mk_part("RAW-A", "F1", type="Buy", lead_time=5, onhand=0.0)],
        demands=[H.mk_demand("D1", "RAW-A", 0.0, "2026-11-01")],
    )
    res = plan(sc, today=TODAY)
    assert H.planned_of(res, "RAW-A@F1") == []


def test_plan_covers_every_part_in_the_graph(H):
    store, sc = H.build_scn(
        parts=[
            H.mk_part("FG", "F1", type="Make", lead_time=3, yld=1.0, onhand=0.0),
            H.mk_part("RAW", "F1", type="Buy", lead_time=3, onhand=0.0),
            H.mk_part("ORPHAN", "F1", type="Buy", lead_time=3, onhand=0.0),
        ],
        boms=[H.mk_bom("B1", "FG", "RAW", qty_per=1.0)],
        demands=[H.mk_demand("D1", "FG", 10.0, "2026-11-01")],
    )
    res = plan(sc, today=TODAY)
    g = H.graph_of(sc)
    assert set(g.nodes) == {"FG@F1", "RAW@F1", "ORPHAN@F1"}
    assert set(res.nodes) == set(g.nodes), \
        "plan() must produce a NodeResult for every node in the graph"
    assert H.planned_of(res, "ORPHAN@F1") == []


def test_plan_reads_through_a_scenario_overlay(H):
    store, sc = H.build_scn(
        parts=[H.mk_part("RAW-A", "F1", type="Buy", lead_time=10, onhand=100.0)],
        demands=[H.mk_demand("D1", "RAW-A", 40.0, "2026-11-01")],
    )
    assert H.planned_of(plan(sc, today=TODAY), "RAW-A@F1") == []

    what_if = sc.branch("拉高需求")
    what_if.set("IndependentDemand", 0, "Quantity", 140.0)
    po = H.planned_of(plan(what_if, today=TODAY), "RAW-A@F1")
    assert len(po) == 1
    assert po[0]["qty"] == pytest.approx(40.0, abs=1e-6)   # 100 - 140 = -40
    # and the base is untouched
    assert H.planned_of(plan(sc, today=TODAY), "RAW-A@F1") == []
