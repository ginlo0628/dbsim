# -*- coding: utf-8 -*-
"""Forecast consumption must not break incremental equivalence.

Contract: CONTRACTS.md sections 14-17 (追加契約 v3), on top of section 5's
standing rule -- after any change sequence, IncrementalPlanner.recompute()'s
result must equal a cold plan() field for field.

Section 16 changes compute_node itself: a node that carries a forecast now nets
its real orders against the monthly ceiling before netting supply. That is new
state reached through two tables the graph has no edges for (ForecastDetail and
ProductToEDPart), so this module is the regression gate:

1. every kind of v3 mutation, then incremental == cold plan;
2. nodes with no forecast behave exactly as they did before v3;
3. a seeded random walk of 30 mixed mutations, re-checked at every step.

The cold reference plan is always taken through ``cold_plan()``, which drops the
memoised row index first -- see its docstring for why that matters here.
"""

import calendar
import random

import pytest

from core.graph import Graph
from engine.incremental import IncrementalPlanner
from engine.mrp import TODAY, plan

# --- the two forecast tables, in their 追加契約 v5 section 26 shape -----------
FD_COLS = ["id", "Category", "CustomerId", "CustomerSite", "PartName",
           "PartSite", "Date", "Quantity", "DemandType"]
PM_COLS = ["id", "Product", "EDPartName", "EDPartSite"]


def ensure_v3_tables(store):
    for name, cols in (("ForecastDetail", FD_COLS), ("ProductToEDPart", PM_COLS)):
        tbl = store.tables.get(name)
        if tbl is None:
            tbl = store.add_table(name, list(cols))
        missing = [c for c in cols if c not in tbl.colnames]
        assert not missing, (
            "table %s is missing the contract columns %s (CONTRACTS.md 26)"
            % (name, missing))
    return store


def month_end(month):
    """"2026-11" -> "2026-11-30". A local oracle, not demand.month_due_date."""
    year, mon = (int(x) for x in str(month).split("-"))
    return "%s-%02d" % (month, calendar.monthrange(year, mon)[1])


def mk_cd(cid, customer, part, month, qty, site="F1"):
    """One month's ceiling as a ForecastDetail row.

    The ceiling lands straight on PartName@PartSite and is dated on the last
    day of the month; there is no product and no month column any more.
    """
    return {"id": cid, "Category": "CASD", "CustomerId": customer,
            "CustomerSite": "HQ", "PartName": part, "PartSite": site,
            "Date": month_end(month), "Quantity": float(qty),
            "DemandType": "CASD"}


def mk_pm(pid, product, ed_part, ed_site="F1"):
    return {"id": pid, "Product": product, "EDPartName": ed_part,
            "EDPartSite": ed_site}


def mk_order(did, part, qty, due_date, site="F1", demand_type="Order",
             customer="C1", priority=1):
    """A spec-shaped IndependentDemand row for sc.insert().

    conftest's mk_demand speaks the compact vocabulary that build_store
    translates; a row inserted straight into a live scenario has to be in the
    spec shape already.
    """
    return {"id": did, "Id": did, "Line": "1", "Site": site,
            "PartName": part, "Customer": customer,
            "OrderType": demand_type, "OrderPriority": priority,
            "DueDate": due_date, "RequestDate": due_date,
            "Quantity": float(qty), "Status": "Open"}


# =============================================================================
# the network
# =============================================================================
# ED1@F1  Config        <- labelled PX-100, ceiling from ForecastDetail
#   +-- SNP-A@F1  Planning 50%   Make lt 5 yield .95  --> RAW@F1 x2
#   +-- SNP-B@F1  Planning 50%   Make lt 5 yield .90  --> RAW@F1 x3
# ED2@F1  Config        <- labelled PX-200
#   +-- SNP-B@F1  Planning 100%
# ED3@F1  Config        <- no forecast lands here until a test moves one
#   +-- SNP-C@F1  Planning 100%  Make lt 5            --> RAW@F1 x1
# IND@F1  Make lt 3  onhand 10   --> IRAW@F1 x4       (never has a forecast)
#
# The ED nodes are tops of the network: nothing explodes into them, so their
# demand events are exactly "real orders + unconsumed forecast" and can be
# checked by hand. IND@F1 / IRAW@F1 are a disconnected island, which is what
# "a node with no forecast is unchanged" is asserted against.
ED_NODES = ("ED1@F1", "ED2@F1", "ED3@F1")
NO_FORECAST_NODES = ("IND@F1", "IRAW@F1")
ALL_NODES = {"ED1@F1", "ED2@F1", "ED3@F1", "SNP-A@F1", "SNP-B@F1", "SNP-C@F1",
             "RAW@F1", "IND@F1", "IRAW@F1"}

PLANNING_BOMS = ("PB1", "PB2", "PB3", "PB4")


def build_net(H, with_forecast=True):
    """(store, base scenario). ``with_forecast=False`` omits both v3 tables."""
    store, base = H.build_scn(
        parts=[
            H.mk_part("ED1", "F1", type="Config", lead_time=0, yld=1.0),
            H.mk_part("ED2", "F1", type="Config", lead_time=0, yld=1.0),
            H.mk_part("ED3", "F1", type="Config", lead_time=0, yld=1.0),
            H.mk_part("SNP-A", "F1", type="Make", lead_time=5, yld=0.95),
            H.mk_part("SNP-B", "F1", type="Make", lead_time=5, yld=0.90),
            H.mk_part("SNP-C", "F1", type="Make", lead_time=5, yld=1.0),
            H.mk_part("RAW", "F1", type="Buy", lead_time=14, min_qty=100.0,
                      multiple_qty=50.0),
            H.mk_part("IND", "F1", type="Make", lead_time=3, onhand=10.0),
            H.mk_part("IRAW", "F1", type="Buy", lead_time=7,
                      safety_stock=5.0),
        ],
        boms=[
            H.mk_bom("PB1", "ED1", "SNP-A", qty_per=1.0, bom_type="Planning",
                     option_ratio=50.0),
            H.mk_bom("PB2", "ED1", "SNP-B", qty_per=1.0, bom_type="Planning",
                     option_ratio=50.0),
            H.mk_bom("PB3", "ED2", "SNP-B", qty_per=1.0, bom_type="Planning",
                     option_ratio=100.0),
            H.mk_bom("PB4", "ED3", "SNP-C", qty_per=1.0, bom_type="Planning",
                     option_ratio=100.0),
            H.mk_bom("B5", "SNP-A", "RAW", qty_per=2.0),
            H.mk_bom("B6", "SNP-B", "RAW", qty_per=3.0),
            H.mk_bom("B7", "SNP-C", "RAW", qty_per=1.0),
            H.mk_bom("B8", "IND", "IRAW", qty_per=4.0),
        ],
        demands=[
            # real orders on the EDPart nodes (demand_type="Order")
            H.mk_demand("O-1", "ED1", 300.0, "2026-11-10", demand_type="Order",
                        customer="C-ALPHA"),
            H.mk_demand("O-2", "ED1", 200.0, "2026-11-25", demand_type="Order",
                        customer="C-BETA"),
            H.mk_demand("O-3", "ED1", 700.0, "2026-12-15", demand_type="Order",
                        customer="C-ALPHA"),
            H.mk_demand("O-4", "ED2", 50.0, "2026-11-20", demand_type="Order",
                        customer="C-GAMMA"),
            # the island: an ordinary demand on a node that has no forecast
            H.mk_demand("ID-1", "IND", 120.0, "2026-11-18"),
        ],
    )
    ensure_v3_tables(store)
    if with_forecast:
        for row in (mk_pm("PM-1", "PX-100", "ED1", "F1"),
                    mk_pm("PM-2", "PX-200", "ED2", "F1")):
            store.table("ProductToEDPart").append(dict(row))
        for row in (mk_cd("CD-1", "C-ALPHA", "ED1", "2026-11", 600.0),
                    mk_cd("CD-2", "C-BETA", "ED1", "2026-11", 250.0),
                    mk_cd("CD-3", "C-ALPHA", "ED1", "2026-12", 500.0),
                    mk_cd("CD-4", "C-GAMMA", "ED2", "2026-11", 100.0)):
            store.table("ForecastDetail").append(dict(row))
    return store, base


# Hand computed from the rows above (ceiling vs orders per month):
#   ED1@F1  2026-11 ceiling 600+250=850, orders 300+200=500 -> total 850, FC 350
#   ED1@F1  2026-12 ceiling 500,         orders 700         -> total 700, over 200
#   ED2@F1  2026-11 ceiling 100,         orders 50          -> total 100, FC  50
BASE_TOTALS = {("ED1@F1", "2026-11"): 850.0,
               ("ED1@F1", "2026-12"): 700.0,
               ("ED2@F1", "2026-11"): 100.0}
# ED1 plans 850 + 700 = 1550 and splits it 50/50 down the planning BOM;
# ED2 plans 100 and sends all of it to SNP-B.
ED1_PLANNED_TOTAL = 1550.0
SNP_A_BASE = 775.0
SNP_B_BASE = 875.0


# =============================================================================
# helpers
# =============================================================================
def cold_plan(sc, today=TODAY):
    """A full plan computed from a freshly built row index.

    engine/mrp.get_index memoises the index on the scenario's chain epoch, and
    a plain cell write (ForecastDetail.Quantity, ProductToEDPart.EDPartName,
    ...) does not bump that epoch. Without dropping the memo both planners
    could happily agree on an equally stale forecast, and this whole module
    would pass while the feature silently ignored every edit. The reference
    plan therefore always re-reads the data.
    """
    try:
        del sc._mrp_index
    except AttributeError:
        pass
    return plan(sc, today=today)


def is_fc(ev):
    return str(ev.get("peg") or "").startswith("FC:")


def demand_total(res, node, month):
    """Sum of demand-kind event qty for a node inside one calendar month."""
    assert node in res.nodes, "node %r missing from the plan" % node
    total = 0.0
    for ev in res.nodes[node].events:
        if ev.get("kind") != "demand":
            continue
        if str(ev.get("date"))[:7] == month:
            total += float(ev.get("qty") or 0.0)
    return round(total, 6)


def node_demand_total(res, node):
    assert node in res.nodes, "node %r missing from the plan" % node
    return round(sum(float(e.get("qty") or 0.0)
                     for e in res.nodes[node].events
                     if e.get("kind") == "demand"), 6)


def fc_events(res, node):
    """The remaining-forecast demand events on a node.

    Only kind == "demand": a planned order raised to cover a forecast event
    inherits its peg, so peg alone would count the same month twice.
    """
    return sorted((e for e in res.nodes[node].events
                   if is_fc(e) and e.get("kind") == "demand"),
                  key=lambda e: (str(e.get("date")), str(e.get("peg"))))


def planned_total(res, node):
    return round(sum(float(p.get("qty") or 0.0)
                     for p in res.nodes[node].planned), 6)


def casd_key(row):
    """Comparable key for one consumption row.

    No node: NodeResult.casd rows come straight out of consume(), which works
    inside one node and does not repeat it on every row. Both sides of every
    comparison below are already grouped by node.
    """
    return (str(row.get("month")),
            round(float(row.get("ceiling") or 0.0), 6),
            round(float(row.get("orders") or 0.0), 6),
            round(float(row.get("consumed") or 0.0), 6),
            round(float(row.get("remaining") or 0.0), 6),
            round(float(row.get("over") or 0.0), 6))


def casd_of(res, node):
    return sorted(casd_key(r) for r in (getattr(res.nodes[node], "casd", None)
                                        or []))


def assert_casd_equal(a, b, label=""):
    """NodeResult.casd (contract 16) must survive incremental recompute too."""
    tag = ("[%s] " % label) if label else ""
    for node in sorted(set(a.nodes) & set(b.nodes)):
        ka, kb = casd_of(a, node), casd_of(b, node)
        assert ka == kb, "%scasd differs at %s\n  incremental=%s\n  full=%s" % (
            tag, node, ka, kb)


def expected_month_totals(sc):
    """(node, month) -> max(ceiling, orders), straight from the rows.

    An independent oracle: it reads ForecastDetail / IndependentDemand itself
    and never touches the engine, so it catches a forecast that silently stops
    tracking the data as well as a plain arithmetic error. No ProductToEDPart
    lookup: a forecast row names its own node now (section 26), and that table
    only labels the node with a product.
    """
    ceiling = {}
    for i in sc.rows("ForecastDetail"):
        node = "%s@%s" % (sc.get("ForecastDetail", i, "PartName"),
                          sc.get("ForecastDetail", i, "PartSite"))
        key = (node, str(sc.get("ForecastDetail", i, "Date"))[:7])
        ceiling[key] = ceiling.get(key, 0.0) + float(
            sc.get("ForecastDetail", i, "Quantity") or 0.0)

    orders = {}
    for i in sc.rows("IndependentDemand"):
        key = ("%s@%s" % (sc.get("IndependentDemand", i, "PartName"),
                          sc.get("IndependentDemand", i, "Site")),
               str(sc.get("IndependentDemand", i, "DueDate"))[:7])
        orders[key] = orders.get(key, 0.0) + float(
            sc.get("IndependentDemand", i, "Quantity") or 0.0)

    out = {}
    for key in set(ceiling) | set(orders):
        out[key] = round(max(ceiling.get(key, 0.0), orders.get(key, 0.0)), 6)
    return out


def assert_month_totals(res, sc, label="", nodes=ED_NODES):
    """Every ED node's monthly demand is max(ceiling, orders) -- never the sum."""
    tag = ("[%s] " % label) if label else ""
    want = expected_month_totals(sc)
    for node in nodes:
        months = {m for (n, m) in want if n == node}
        for ev in res.nodes[node].events:
            if ev.get("kind") == "demand":
                months.add(str(ev.get("date"))[:7])
        for month in sorted(months):
            expect = want.get((node, month), 0.0)
            got = demand_total(res, node, month)
            assert got == pytest.approx(expect, abs=1e-6), (
                "%s%s / %s: expected max(ceiling, orders) = %s, got %s"
                % (tag, node, month, expect, got))


def row_idx(sc, table, key):
    idx = sc.idx_of(table, key) if hasattr(sc, "idx_of") else None
    if idx is None:
        for i in sc.rows(table):
            if sc.get(table, i, "id") == key:
                idx = i
    assert idx is not None, "no %s row with id %r" % (table, key)
    return idx


@pytest.fixture
def work(H):
    """(store, base, child scenario, planner primed with a full plan, cold)."""
    store, base = build_net(H)
    sc = base.branch("客戶需求模擬")
    ip = IncrementalPlanner(sc, today=TODAY)
    full0 = ip.full().snapshot()
    assert set(full0.nodes) == ALL_NODES, (
        "node set should be %s, got %s" % (sorted(ALL_NODES),
                                           sorted(full0.nodes)))
    return store, base, sc, ip, full0


def step(H, sc, ip, dirty, label):
    """invalidate -> recompute -> must equal a cold plan, casd included."""
    ip.invalidate(set(dirty))
    info = ip.recompute()
    cold = cold_plan(sc)
    H.assert_plans_equal(ip.result(), cold, label=label,
                         names=("incremental", "full"))
    assert_casd_equal(ip.result(), cold, label=label)
    assert_month_totals(cold, sc, label=label)
    return info, cold


# =============================================================================
# the baseline really does consume -- otherwise everything below is vacuous
# =============================================================================
def test_the_ed_nodes_are_tops_of_the_network(H):
    store, base = build_net(H)
    g = Graph.build(base)
    for node in ED_NODES:
        assert not g.edges_up.get(node), (
            "%s must have no consumer above it, else its demand events are not "
            "just orders + forecast" % node)
    assert "ED1@F1" not in g.descendants({"IND@F1"})
    assert "IND@F1" not in g.descendants(set(ED_NODES)), \
        "the no-forecast island must stay disconnected"


def test_forecast_is_netted_against_real_orders(H):
    store, base = build_net(H)
    res = cold_plan(base)

    for (node, month), want in BASE_TOTALS.items():
        assert demand_total(res, node, month) == pytest.approx(want, abs=1e-6), (
            "%s / %s should total %s" % (node, month, want))

    # 2026-11 has 850 of ceiling against 500 of orders: one 350 remainder event
    # dated on the last day of the month. 2026-12 is oversold, so nothing.
    evs = fc_events(res, "ED1@F1")
    assert len(evs) == 1, "expected exactly one forecast event, got %s" % evs
    assert evs[0]["date"] == "2026-11-30"
    assert float(evs[0]["qty"]) == pytest.approx(350.0, abs=1e-6)
    assert evs[0]["kind"] == "demand"
    assert str(evs[0]["peg"]) == "FC:ED1@F1:2026-11", (
        "peg must be FC:<node>:<month>, got %r" % evs[0]["peg"])

    ed2 = fc_events(res, "ED2@F1")
    assert len(ed2) == 1
    assert float(ed2[0]["qty"]) == pytest.approx(50.0, abs=1e-6)

    assert not fc_events(res, "ED3@F1"), "no forecast row lands on ED3"
    assert planned_total(res, "ED1@F1") == pytest.approx(ED1_PLANNED_TOTAL,
                                                         abs=1e-6)
    assert node_demand_total(res, "SNP-A@F1") == pytest.approx(SNP_A_BASE,
                                                               abs=1e-6)
    assert node_demand_total(res, "SNP-B@F1") == pytest.approx(SNP_B_BASE,
                                                               abs=1e-6)
    assert_month_totals(res, base, label="baseline")


def test_full_plan_matches_the_planner_before_any_change(H, work):
    store, base, sc, ip, full0 = work
    H.assert_plans_equal(full0, cold_plan(sc), label="cold",
                         names=("planner.full", "plan"))


def test_recompute_with_nothing_dirty_changes_nothing(H, work):
    store, base, sc, ip, full0 = work
    info = ip.recompute()
    assert info["recomputed"] == 0
    H.assert_plans_equal(ip.result(), full0, label="no-op",
                         names=("result", "full"))


# =============================================================================
# contract 17 -- the dirty-node mapping for the two new tables
# =============================================================================
def test_node_key_for_handles_the_two_new_tables(H):
    store, base = build_net(H)
    # a forecast row for a part that is not in this network at all
    store.table("ForecastDetail").append(
        mk_cd("CD-ORPHAN", "C-ZETA", "ED9", "2026-11", 70.0))

    pm = row_idx(base, "ProductToEDPart", "PM-1")
    assert base.node_key_for("ProductToEDPart", pm) == "ED1@F1", \
        "ProductToEDPart maps to EDPartName@EDPartSite (CONTRACTS.md 17)"

    cd = row_idx(base, "ForecastDetail", "CD-1")
    assert base.node_key_for("ForecastDetail", cd) == "ED1@F1", \
        "ForecastDetail maps to PartName@PartSite (CONTRACTS.md 17)"

    # The old assertion here was "an unmapped product has no node, so
    # node_key_for returns None" -- with the ceiling no longer travelling
    # through ProductToEDPart there is no such thing as an unmapped row. The
    # same risk (a forecast row the plan cannot answer must neither be lost nor
    # invent a node) is now asserted as: the row still maps to its own node
    # key, and that key stays outside the plan.
    orphan = row_idx(base, "ForecastDetail", "CD-ORPHAN")
    assert base.node_key_for("ForecastDetail", orphan) == "ED9@F1", \
        "a forecast row always names a node, even one the network has not got"
    assert "ED9@F1" not in cold_plan(base).nodes, \
        "a forecast row must not invent a node that has no Part row"


# =============================================================================
# one test per kind of v3 mutation
# =============================================================================
def test_change_a_customer_demand_qty(H, work):
    store, base, sc, ip, full0 = work
    idx = row_idx(sc, "ForecastDetail", "CD-1")
    sc.set("ForecastDetail", idx, "Quantity", 1200.0)      # 600 -> 1200

    _info, cold = step(H, sc, ip, {"ED1@F1"}, "CD-1 qty 600 -> 1200")

    # ceiling 1200 + 250 = 1450 against 500 of orders: remainder 950
    assert demand_total(cold, "ED1@F1", "2026-11") == pytest.approx(1450.0,
                                                                    abs=1e-6)
    evs = fc_events(cold, "ED1@F1")
    assert len(evs) == 1
    assert float(evs[0]["qty"]) == pytest.approx(950.0, abs=1e-6)


def test_lowering_a_customer_demand_below_the_orders_turns_it_into_over(H, work):
    store, base, sc, ip, full0 = work
    idx = row_idx(sc, "ForecastDetail", "CD-1")
    sc.set("ForecastDetail", idx, "Quantity", 100.0)       # ceiling 350 < orders 500

    _info, cold = step(H, sc, ip, {"ED1@F1"}, "CD-1 qty 600 -> 100")

    assert demand_total(cold, "ED1@F1", "2026-11") == pytest.approx(500.0,
                                                                    abs=1e-6)
    assert not fc_events(cold, "ED1@F1"), \
        "an oversold month has no forecast remainder left to add"


def test_add_a_customer_demand_row(H, work):
    store, base, sc, ip, full0 = work
    sc.insert("ForecastDetail",
              mk_cd("CD-NEW", "C-DELTA", "ED1", "2027-01", 400.0))

    _info, cold = step(H, sc, ip, {"ED1@F1"}, "insert CD-NEW 2027-01 400")

    assert demand_total(cold, "ED1@F1", "2027-01") == pytest.approx(400.0,
                                                                    abs=1e-6)
    dates = [e["date"] for e in fc_events(cold, "ED1@F1")]
    assert "2027-01-31" in dates, \
        "a brand new month's forecast lands on its month end: %s" % dates


def test_delete_a_customer_demand_row(H, work):
    store, base, sc, ip, full0 = work
    sc.delete("ForecastDetail", row_idx(sc, "ForecastDetail", "CD-2"))

    _info, cold = step(H, sc, ip, {"ED1@F1"}, "delete CD-2 (250)")

    # ceiling 600 against 500 of orders: remainder 100
    assert demand_total(cold, "ED1@F1", "2026-11") == pytest.approx(600.0,
                                                                    abs=1e-6)
    evs = fc_events(cold, "ED1@F1")
    assert len(evs) == 1
    assert float(evs[0]["qty"]) == pytest.approx(100.0, abs=1e-6)


def test_delete_every_customer_demand_row_for_one_product(H, work):
    store, base, sc, ip, full0 = work
    for key in ("CD-1", "CD-2", "CD-3"):
        sc.delete("ForecastDetail", row_idx(sc, "ForecastDetail", key))

    _info, cold = step(H, sc, ip, {"ED1@F1"}, "PX-100 loses every ceiling")

    assert not fc_events(cold, "ED1@F1")
    assert demand_total(cold, "ED1@F1", "2026-11") == pytest.approx(500.0,
                                                                    abs=1e-6)
    assert demand_total(cold, "ED1@F1", "2026-12") == pytest.approx(700.0,
                                                                    abs=1e-6)


def test_change_an_order_qty(H, work):
    store, base, sc, ip, full0 = work
    sc.set("IndependentDemand", row_idx(sc, "IndependentDemand", "O-3"),
           "Quantity", 200.0)                                  # 700 -> 200

    _info, cold = step(H, sc, ip, {"ED1@F1"}, "O-3 qty 700 -> 200")

    # 2026-12 was oversold (700 against 500) and now has 300 of ceiling left
    assert demand_total(cold, "ED1@F1", "2026-12") == pytest.approx(500.0,
                                                                    abs=1e-6)
    dec = [e for e in fc_events(cold, "ED1@F1")
           if str(e["date"]).startswith("2026-12")]
    assert len(dec) == 1
    assert dec[0]["date"] == "2026-12-31"
    assert float(dec[0]["qty"]) == pytest.approx(300.0, abs=1e-6)


def test_move_an_order_into_another_month(H, work):
    store, base, sc, ip, full0 = work
    sc.set("IndependentDemand", row_idx(sc, "IndependentDemand", "O-3"),
           "DueDate", "2026-11-05")

    _info, cold = step(H, sc, ip, {"ED1@F1"}, "O-3 2026-12-15 -> 2026-11-05")

    # 2026-11 now carries 1200 of orders against 850 of ceiling (over 350),
    # and 2026-12's 500 ceiling is untouched by any order.
    assert demand_total(cold, "ED1@F1", "2026-11") == pytest.approx(1200.0,
                                                                    abs=1e-6)
    assert demand_total(cold, "ED1@F1", "2026-12") == pytest.approx(500.0,
                                                                    abs=1e-6)


def test_move_the_ceiling_to_another_node(H, work):
    """Was test_change_the_product_map_target.

    Moving a ceiling used to mean repointing ProductMap.ed_part; a forecast row
    now carries its own PartName, so that is the cell that moves it. The two
    nodes and all four hand-computed numbers are unchanged -- only the column
    being written is different.
    """
    store, base, sc, ip, full0 = work
    for key in ("CD-1", "CD-2", "CD-3"):
        sc.set("ForecastDetail", row_idx(sc, "ForecastDetail", key),
               "PartName", "ED3")

    _info, cold = step(H, sc, ip, {"ED1@F1", "ED3@F1"},
                       "PX-100's ceiling ED1 -> ED3")

    # ED1 keeps its real orders but loses the ceiling entirely
    assert not fc_events(cold, "ED1@F1")
    assert demand_total(cold, "ED1@F1", "2026-11") == pytest.approx(500.0,
                                                                    abs=1e-6)
    # ED3 picks up the whole ceiling and has no orders to consume it
    ed3 = {e["date"]: round(float(e["qty"] or 0.0), 6)
           for e in fc_events(cold, "ED3@F1")}
    assert ed3 == {"2026-11-30": 850.0, "2026-12-31": 500.0}, (
        "ED3 should now carry the whole 850 / 500 ceiling, got %s" % ed3)


def test_a_label_change_moves_nothing_but_stays_equivalent(H, work):
    """ProductToEDPart is only a label now (section 26), so repointing it must
    leave every number where it was -- while still going through the same
    dirty-node mapping (contract 17) and staying equal to a cold plan."""
    store, base, sc, ip, full0 = work
    sc.set("ProductToEDPart", row_idx(sc, "ProductToEDPart", "PM-1"),
           "EDPartName", "ED3")

    _info, cold = step(H, sc, ip, {"ED1@F1", "ED3@F1"},
                       "label PX-100 ED1 -> ED3")

    H.assert_plans_equal(cold, full0, label="label-only edit",
                         names=("after", "before"))
    ed1 = {e["date"]: round(float(e["qty"] or 0.0), 6)
           for e in fc_events(cold, "ED1@F1")}
    assert ed1 == {"2026-11-30": 350.0}, (
        "the ceiling belongs to the forecast row's node, not to the label; "
        "got %s" % ed1)
    assert not fc_events(cold, "ED3@F1")


def test_change_the_forecast_part_site(H, work):
    """Was test_change_the_product_map_site: the site of a ceiling now lives on
    ForecastDetail.PartSite. Same risk, same numbers."""
    store, base, sc, ip, full0 = work
    sc.set("ForecastDetail", row_idx(sc, "ForecastDetail", "CD-4"),
           "PartSite", "F9")

    # F9 is not a node at all: the ceiling simply has nowhere to land
    _info, cold = step(H, sc, ip, {"ED2@F1"}, "PX-200 PartSite F1 -> F9")

    assert not fc_events(cold, "ED2@F1")
    assert demand_total(cold, "ED2@F1", "2026-11") == pytest.approx(50.0,
                                                                    abs=1e-6)
    assert set(cold.nodes) == ALL_NODES, \
        "a dangling forecast row must not invent a node"


def test_change_a_planning_bom_option_ratio_to_sixty_forty(H, work):
    """The user-adjustable mix: baseline 50/50, simulated 60/40."""
    store, base, sc, ip, full0 = work
    assert node_demand_total(full0, "SNP-A@F1") == pytest.approx(SNP_A_BASE,
                                                                 abs=1e-6)
    assert node_demand_total(full0, "SNP-B@F1") == pytest.approx(SNP_B_BASE,
                                                                 abs=1e-6)

    sc.set("BillOfMaterial", row_idx(sc, "BillOfMaterial", "PB1"),
           "OptionRatio", 60.0)
    sc.set("BillOfMaterial", row_idx(sc, "BillOfMaterial", "PB2"),
           "OptionRatio", 40.0)

    _info, cold = step(H, sc, ip, {"ED1@F1"}, "mix 50/50 -> 60/40")

    # ED1 still plans 1550; only the split moves: 60% / 40%.
    assert planned_total(cold, "ED1@F1") == pytest.approx(ED1_PLANNED_TOTAL,
                                                          abs=1e-6)
    assert node_demand_total(cold, "SNP-A@F1") == pytest.approx(930.0,
                                                                abs=1e-6)
    assert node_demand_total(cold, "SNP-B@F1") == pytest.approx(720.0,
                                                                abs=1e-6)


def test_sequence_of_every_v3_mutation_kind(H, work):
    """Six different v3 edits in a row, equivalence re-checked after each."""
    store, base, sc, ip, full0 = work

    sc.set("ForecastDetail", row_idx(sc, "ForecastDetail", "CD-1"), "Quantity",
           1000.0)
    step(H, sc, ip, {"ED1@F1"}, "1 customer demand qty")

    sc.insert("ForecastDetail",
              mk_cd("CD-SEQ", "C-DELTA", "ED2", "2026-12", 480.0))
    step(H, sc, ip, {"ED2@F1"}, "2 insert customer demand")

    sc.delete("ForecastDetail", row_idx(sc, "ForecastDetail", "CD-3"))
    step(H, sc, ip, {"ED1@F1"}, "3 delete customer demand")

    sc.set("IndependentDemand", row_idx(sc, "IndependentDemand", "O-1"),
           "Quantity", 1500.0)
    step(H, sc, ip, {"ED1@F1"}, "4 order qty")

    sc.set("ProductToEDPart", row_idx(sc, "ProductToEDPart", "PM-2"),
           "EDPartName", "ED3")
    step(H, sc, ip, {"ED2@F1", "ED3@F1"}, "5 product label target")

    sc.set("BillOfMaterial", row_idx(sc, "BillOfMaterial", "PB1"),
           "OptionRatio", 70.0)
    step(H, sc, ip, {"ED1@F1"}, "6 option ratio")

    assert sc.delta_cells() > 0
    H.assert_plans_equal(cold_plan(base), full0, label="base-intact",
                         names=("base-now", "base-before"))


def test_reverting_a_customer_demand_edit_restores_the_plan(H, work):
    store, base, sc, ip, full0 = work
    idx = row_idx(sc, "ForecastDetail", "CD-1")
    before = sc.get("ForecastDetail", idx, "Quantity")

    sc.set("ForecastDetail", idx, "Quantity", 9000.0)
    step(H, sc, ip, {"ED1@F1"}, "forward")
    sc.set("ForecastDetail", idx, "Quantity", before)
    step(H, sc, ip, {"ED1@F1"}, "back")

    H.assert_plans_equal(ip.result(), full0, label="round-trip",
                         names=("after-revert", "cold"))


# =============================================================================
# nodes with no forecast must behave exactly as they did before v3
# =============================================================================
def test_a_node_without_forecast_ignores_customer_demand_elsewhere(H):
    """Same network with and without the v3 tables: the island is identical."""
    _store_a, base_a = build_net(H, with_forecast=False)
    _store_b, base_b = build_net(H, with_forecast=True)
    res_a, res_b = cold_plan(base_a), cold_plan(base_b)

    assert set(res_a.nodes) == set(res_b.nodes) == ALL_NODES

    for node in NO_FORECAST_NODES:
        assert H.norm_events(res_a.nodes[node].events) == \
            H.norm_events(res_b.nodes[node].events), \
            "%s events moved although it has no forecast" % node
        assert H.norm_planned(res_a.nodes[node].planned) == \
            H.norm_planned(res_b.nodes[node].planned), \
            "%s planned orders moved although it has no forecast" % node
        assert casd_of(res_b, node) == [], \
            "%s has no ceiling, so NodeResult.casd must stay empty" % node
        assert not fc_events(res_b, node)

    # ...while the EDPart nodes very much did change, so this is not vacuous
    assert node_demand_total(res_a, "ED1@F1") == pytest.approx(1200.0, abs=1e-6)
    assert node_demand_total(res_b, "ED1@F1") == pytest.approx(1550.0, abs=1e-6)


def test_deleting_every_customer_demand_row_leaves_the_island_alone(H):
    store, base = build_net(H)
    sc = base.branch("刪除全部客戶需求")
    for idx in list(sc.rows("ForecastDetail")):
        sc.delete("ForecastDetail", idx)
    for idx in list(sc.rows("ProductToEDPart")):
        sc.delete("ProductToEDPart", idx)

    res_base, res_sc = cold_plan(base), cold_plan(sc)
    for node in NO_FORECAST_NODES:
        assert H.norm_events(res_base.nodes[node].events) == \
            H.norm_events(res_sc.nodes[node].events)
        assert H.norm_planned(res_base.nodes[node].planned) == \
            H.norm_planned(res_sc.nodes[node].planned)
    assert not fc_events(res_sc, "ED1@F1")


def test_an_island_node_survives_forecast_edits_incrementally(H, work):
    store, base, sc, ip, full0 = work
    island_before = {n: (H.norm_events(full0.nodes[n].events),
                         H.norm_planned(full0.nodes[n].planned))
                     for n in NO_FORECAST_NODES}

    sc.set("ForecastDetail", row_idx(sc, "ForecastDetail", "CD-1"), "Quantity",
           4000.0)
    _info, cold = step(H, sc, ip, {"ED1@F1"}, "island untouched")

    for node in NO_FORECAST_NODES:
        got = (H.norm_events(cold.nodes[node].events),
               H.norm_planned(cold.nodes[node].planned))
        assert got == island_before[node], \
            "%s changed after an edit it cannot possibly see" % node


# =============================================================================
# property test -- 30 mixed mutations, equivalence at every step
# =============================================================================
MUT_KINDS = (
    "cd_qty", "cd_month", "cd_insert", "cd_delete",
    "order_qty", "order_date", "order_insert", "order_delete",
    "pm_target", "bom_ratio",
)

MONTHS = ("2026-11", "2026-12", "2027-01", "2027-02")
DATES = ("2026-11-05", "2026-11-28", "2026-12-03", "2026-12-31",
         "2027-01-15", "2027-02-10")
# ED9 is deliberately not a part in this network: a ceiling for a node that
# does not exist took the place of the old "unmapped product", because a
# forecast row now names its node instead of a product (section 26).
FC_PARTS = ("ED1", "ED2", "ED9")
QTYS = (0.0, 25.0, 180.0, 900.0, 5000.0)
RATIOS = (0.0, 25.0, 40.0, 60.0, 75.0, 100.0)


def mutation_schedule(rng, n):
    reps = n // len(MUT_KINDS) + 1
    sched = (list(MUT_KINDS) * reps)[:n]
    rng.shuffle(sched)
    assert set(sched) == set(MUT_KINDS), \
        "the schedule must still cover every mutation kind"
    return sched


def cd_rows(sc):
    return list(sc.rows("ForecastDetail"))


def order_rows(sc):
    """Demand rows sitting on an EDPart node (all of them are real orders)."""
    out = []
    for i in sc.rows("IndependentDemand"):
        node = "%s@%s" % (sc.get("IndependentDemand", i, "PartName"),
                          sc.get("IndependentDemand", i, "Site"))
        if node in ED_NODES:
            out.append(i)
    return out


def cd_dirty(sc, idx):
    """The node a ForecastDetail row belongs to, per contract 17."""
    key = None
    try:
        key = sc.node_key_for("ForecastDetail", idx)
    except Exception:          # noqa: BLE001 - mapping may not be wired yet
        key = None
    # Fall back to every EDPart node: over-invalidating cannot hide a wrong
    # number, only a missed pruning opportunity (covered in test_incremental).
    return {key} if key else set(ED_NODES)


def apply_mutation(H, sc, rng, seq, kind):
    """One deterministic edit. Returns (kind applied, label, dirty nodes)."""
    cds, orders = cd_rows(sc), order_rows(sc)
    if kind in ("cd_qty", "cd_month", "cd_delete") and not cds:
        kind = "cd_insert"
    if kind in ("order_qty", "order_date", "order_delete") and not orders:
        kind = "order_insert"

    if kind == "cd_qty":
        idx = rng.choice(cds)
        val = rng.choice(QTYS)
        dirty = cd_dirty(sc, idx)
        sc.set("ForecastDetail", idx, "Quantity", val)
        return kind, "cd_qty=%s" % val, dirty

    if kind == "cd_month":
        idx = rng.choice(cds)
        val = rng.choice(MONTHS)
        dirty = cd_dirty(sc, idx)
        # a monthly ceiling is dated on the month end, so moving it between
        # months means writing that date
        sc.set("ForecastDetail", idx, "Date", month_end(val))
        return kind, "cd_month=%s" % val, dirty

    if kind == "cd_insert":
        part = rng.choice(FC_PARTS)
        sc.insert("ForecastDetail",
                  mk_cd("P-CD-%03d" % seq, "C-%d" % rng.randrange(1, 4),
                        part, rng.choice(MONTHS), rng.choice(QTYS)))
        return kind, "cd_insert %s" % part, set(ED_NODES)

    if kind == "cd_delete":
        idx = rng.choice(cds)
        dirty = cd_dirty(sc, idx)
        sc.delete("ForecastDetail", idx)
        return kind, "cd_delete", dirty

    if kind == "order_qty":
        idx = rng.choice(orders)
        val = rng.choice(QTYS)
        node = H.node_of_demand_row(sc, idx)
        sc.set("IndependentDemand", idx, "Quantity", val)
        return kind, "order_qty=%s" % val, {node}

    if kind == "order_date":
        idx = rng.choice(orders)
        val = rng.choice(DATES)
        node = H.node_of_demand_row(sc, idx)
        sc.set("IndependentDemand", idx, "DueDate", val)
        return kind, "order_date=%s" % val, {node}

    if kind == "order_insert":
        node = rng.choice(ED_NODES)
        part, site = node.split("@")
        sc.insert("IndependentDemand",
                  mk_order("P-O-%03d" % seq, part, rng.choice(QTYS),
                           rng.choice(DATES), site=site,
                           demand_type="Order", customer="C-ALPHA"))
        return kind, "order_insert %s" % node, {node}

    if kind == "order_delete":
        idx = rng.choice(orders)
        node = H.node_of_demand_row(sc, idx)
        sc.delete("IndependentDemand", idx)
        return kind, "order_delete %s" % node, {node}

    if kind == "pm_target":
        pms = list(sc.rows("ProductToEDPart"))
        if not pms:
            sc.insert("ProductToEDPart",
                      mk_pm("P-PM-%03d" % seq, "PX-100", "ED1", "F1"))
            return kind, "pm_insert", set(ED_NODES)
        idx = rng.choice(pms)
        before = "%s@%s" % (sc.get("ProductToEDPart", idx, "EDPartName"),
                            sc.get("ProductToEDPart", idx, "EDPartSite"))
        target = rng.choice([n for n in ED_NODES if n != before])
        part, site = target.split("@")
        sc.set("ProductToEDPart", idx, "EDPartName", part)
        sc.set("ProductToEDPart", idx, "EDPartSite", site)
        return kind, "pm_target %s -> %s" % (before, target), {before, target}

    # bom_ratio
    bid = rng.choice(PLANNING_BOMS)
    idx = row_idx(sc, "BillOfMaterial", bid)
    val = rng.choice(RATIOS)
    node = H.node_of_bom_parent(sc, idx)
    sc.set("BillOfMaterial", idx, "OptionRatio", val)
    return kind, "bom_ratio %s=%s" % (bid, val), {node}


def test_property_thirty_mixed_mutations_stay_equivalent(H):
    """30 seeded edits across ForecastDetail / IndependentDemand /
    ProductToEDPart / BillOfMaterial."""
    store, base = build_net(H)
    base0 = cold_plan(base)            # the parent must survive untouched
    sc = base.branch("客戶需求亂數壓測")

    ip = IncrementalPlanner(sc, today=TODAY)
    full0 = ip.full()
    total = len(full0.nodes)
    H.assert_plans_equal(full0, cold_plan(sc), label="cold",
                         names=("planner.full", "plan"))

    rng = random.Random(20261008)
    sched = mutation_schedule(rng, 30)
    applied = set()
    recomputed_total = 0

    for seq in range(30):
        kind, label, dirty = apply_mutation(H, sc, rng, seq, sched[seq])
        applied.add(kind)
        ip.invalidate(set(dirty))
        info = ip.recompute()
        recomputed_total += info["recomputed"]
        tag = "step %d: %s (dirty=%s)" % (seq, label, sorted(dirty))

        cold = cold_plan(sc)
        H.assert_plans_equal(ip.result(), cold, label=tag,
                             names=("incremental", "full"))
        assert_casd_equal(ip.result(), cold, label=tag)
        assert_month_totals(cold, sc, label=tag)

    assert applied == set(MUT_KINDS), \
        "the run missed these mutation kinds: %s" % sorted(
            set(MUT_KINDS) - applied)
    assert recomputed_total < 30 * total, (
        "incremental work (%d nodes) was no cheaper than 30 full plans (%d)"
        % (recomputed_total, 30 * total))
    assert sc.delta_cells() > 0
    H.assert_plans_equal(cold_plan(base), base0, label="base-intact",
                         names=("base-now", "base-before"))


# =============================================================================
# contract 16 -- NodeResult.casd is the same data the report serves
# =============================================================================
def test_node_result_casd_matches_the_casd_report(H):
    from engine.demand import casd

    store, base = build_net(H)
    res = cold_plan(base)

    report = {}
    for row in casd(base):
        report.setdefault(str(row["node"]), []).append(casd_key(row))

    assert casd_of(res, "ED1@F1"), \
        "a node with a ceiling must carry its consumption rows (CONTRACTS.md 16)"
    for node in ED_NODES:
        want = sorted(report.get(node, []))
        assert casd_of(res, node) == want, (
            "%s: NodeResult.casd and casd() disagree\n  node=%s\n  report=%s"
            % (node, casd_of(res, node), want))
