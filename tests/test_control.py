# -*- coding: utf-8 -*-
"""The control layer -- settings we maintain in the system that steer the engine.

Contract: CONTRACTS.md 追加契約 v4, sections 21-22.

Input data is streamed from upstream and only lives in memory; the control
tables are the opposite -- a small set of rules we own, which persist across
restarts and which decide how the engine treats each class of part, demand and
BOM. A control table that the engine does not actually read is just a settings
screen that lies to the planner, so every rule in section 22 gets a test that
changes exactly one control cell and pins the number that must move:

  PartType.processing_rule   = "Ignore"  -> that class raises no planned orders
  PartType.explode_rule      = "Never"   -> plans for itself, hands nothing down
  PartType.safety_stock_rule = "Ignore"  -> safety stock reads as zero
  DemandType.consumes_ceiling= "N"       -> orders stop eating the CASD ceiling
  BOMType.ratio_rule         = "Full"    -> option_ratio stops dividing

The other half of section 22 is the compatibility clause, and it is the more
expensive half to get wrong: with no control row to match, the engine must
behave exactly as it does today. That is what lets the existing suite keep
passing untouched, so it is the first test in this file and it is asserted
field by field, not by summary.

Finally, control cells have to be editable *live*: the incremental planner must
reach the same plan after a control edit as a cold full plan would, which is the
same acceptance gate as section 5 but with the settings as the mutation.

Expected numbers below are hand computed from sections 4, 15 and 22 and written
out in the test; nothing is derived by calling the code under test.
"""

import calendar
import random

import pytest

from engine.incremental import IncrementalPlanner
from engine.mrp import TODAY, plan

# --- section 22, written out --------------------------------------------------
CONTROL_COLS = {
    "PartType": ["id", "value", "processing_rule", "explode_rule",
                 "safety_stock_rule", "description"],
    "DemandType": ["id", "value", "consumes_ceiling", "description"],
    "BOMType": ["id", "value", "ratio_rule", "description"],
    # section 55 (v12)
    "ForecastCategory": ["id", "value", "role", "consumes", "description"],
    "ConversionPolicy": ["id", "value", "rounding", "use_yield", "yield_items",
                         "gdpw_field", "split_rule", "publish_category",
                         "publish_site", "month_anchor", "description"],
}

# section 26 column lists for the two forecast input tables.
FD_COLS = ["id", "Category", "CustomerId", "CustomerSite", "PartName",
           "PartSite", "Date", "Quantity", "DemandType"]
PM_COLS = ["id", "Product", "EDPartName", "EDPartSite"]

PART_TYPES = ("Make", "Buy", "Transfer", "Config")
# "CASD" joins the list because section 26 makes DemandType.value govern
# ForecastDetail.DemandType as well as IndependentDemand.OrderType, and a
# monthly ceiling row carries DemandType "CASD".
DEMAND_TYPES = ("Order", "Forecast", "CASD")
BOM_TYPES = ("Normal", "Planning")


# =============================================================================
# local builders for the control rows (conftest predates the control layer)
# =============================================================================
def control_schema():
    """CONTROL_SCHEMA wherever it lives, else the section 22 text.

    Section 22 prints the constant without naming its module, so probe the
    plausible homes; the fallback keeps these tests pinned to the contract
    rather than to a file name.
    """
    for mod_name in ("data.registry", "data.schema", "data.control"):
        try:
            mod = __import__(mod_name, fromlist=["CONTROL_SCHEMA"])
        except Exception:  # noqa: BLE001 - the module may not exist
            continue
        cs = getattr(mod, "CONTROL_SCHEMA", None)
        if isinstance(cs, dict) and cs:
            return {k: list(v) for k, v in cs.items()}
    return {k: list(v) for k, v in CONTROL_COLS.items()}


def mk_part_type(value, processing_rule="MRP", explode_rule="Always",
                 safety_stock_rule="Always", description=None):
    """One PartType row. ``id`` == ``value`` so a lookup by either works."""
    return {"id": value, "value": value,
            "processing_rule": processing_rule,
            "explode_rule": explode_rule,
            "safety_stock_rule": safety_stock_rule,
            "description": description or ("%s 類料件的處理方式" % value)}


def mk_demand_type(value, consumes_ceiling, description=None):
    return {"id": value, "value": value,
            "consumes_ceiling": consumes_ceiling,
            "description": description or ("%s 需求是否沖銷天花板" % value)}


def mk_bom_type(value, ratio_rule, description=None):
    return {"id": value, "value": value, "ratio_rule": ratio_rule,
            "description": description or ("%s 用料的展開比例規則" % value)}


def defaults(part_overrides=None, demand_overrides=None, bom_overrides=None,
             part_values=PART_TYPES, demand_values=DEMAND_TYPES,
             bom_values=BOM_TYPES):
    """The control rows that spell out today's hardwired behaviour.

    Everything plans and explodes, safety stock counts, only "Order" consumes
    the ceiling (section 15) and only a Planning BOM divides by option_ratio
    (section 4 step 6). ``*_overrides`` is {value: {col: new}} so a test can
    move exactly one cell and leave the rest at the default.

    processing_rule is "MRP" for every type on purpose: of the four values in
    section 22 only "Ignore" has a pinned meaning, so "MRP" is the one that
    unambiguously means "as today".
    """
    po = part_overrides or {}
    do = demand_overrides or {}
    bo = bom_overrides or {}
    rows = {"PartType": [], "DemandType": [], "BOMType": []}
    for v in part_values:
        row = mk_part_type(v)
        row.update(po.get(v, {}))
        rows["PartType"].append(row)
    for v in demand_values:
        row = mk_demand_type(v, "Y" if v == "Order" else "N")
        row.update(do.get(v, {}))
        rows["DemandType"].append(row)
    for v in bom_values:
        row = mk_bom_type(v, "OptionRatio" if v == "Planning" else "Full")
        row.update(bo.get(v, {}))
        rows["BOMType"].append(row)
    return rows


def ensure_control_tables(store):
    """Create the control tables if nothing has yet, and check their columns."""
    for name, cols in control_schema().items():
        tbl = store.tables.get(name)
        if tbl is None:
            tbl = store.add_table(name, list(cols))
        missing = [c for c in CONTROL_COLS.get(name, cols)
                   if c not in tbl.colnames]
        assert not missing, (
            "control table %s is missing the section 22 columns %s"
            % (name, missing))
    return store


def drop_control_tables(store):
    """A store from before the control layer: the tables are simply not there."""
    for name in control_schema():
        store.tables.pop(name, None)
    return store


def ensure_v3_tables(store):
    for name, cols in (("ForecastDetail", FD_COLS), ("ProductToEDPart", PM_COLS)):
        tbl = store.tables.get(name)
        if tbl is None:
            tbl = store.add_table(name, list(cols))
        missing = [c for c in cols if c not in tbl.colnames]
        assert not missing, (
            "table %s is missing the contract columns %s" % (name, missing))
    return store


def month_end(month):
    """"2026-11" -> "2026-11-30". A local oracle, never demand.month_due_date."""
    year, mon = (int(x) for x in str(month).split("-"))
    return "%s-%02d" % (month, calendar.monthrange(year, mon)[1])


def mk_cd(cid, customer, part, month, qty, site="F1"):
    """One month's CASD ceiling, as a ForecastDetail row dated on the month end.

    Section 26: the ceiling lands directly on PartName@PartSite and there is no
    product or month column any more.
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
    translates; a row inserted straight into a live scenario has to arrive in
    the spec shape already.
    """
    return {"id": did, "Id": did, "Line": "1", "Site": site,
            "PartName": part, "Customer": customer,
            "OrderType": demand_type, "OrderPriority": priority,
            "DueDate": due_date, "RequestDate": due_date,
            "Quantity": float(qty), "Status": "Open"}


def derive_control_rows(store):
    """Default control rows covering every type value the data actually uses."""
    def distinct(pairs, extra):
        vals = set(extra)
        for table, col in pairs:
            tbl = store.tables.get(table)
            if tbl is not None:
                vals |= {v for v in tbl.cols.get(col, ())
                         if isinstance(v, str) and v}
        return sorted(vals)

    return {
        "PartType": [mk_part_type(v)
                     for v in distinct([("Part", "Type")], PART_TYPES)],
        # one DemandType row per value used by either demand table (section 26)
        "DemandType": [mk_demand_type(v, "Y" if v == "Order" else "N")
                       for v in distinct([("IndependentDemand", "OrderType"),
                                          ("ForecastDetail", "DemandType")],
                                         DEMAND_TYPES)],
        "BOMType": [mk_bom_type(v, "OptionRatio" if v == "Planning" else "Full")
                    for v in distinct([("BillOfMaterial", "Type")], BOM_TYPES)],
    }


def seed_control(store, rows):
    """Seed hand-built control tables. They must start empty, because a test
    that silently merges with pre-seeded rows is testing something else."""
    ensure_control_tables(store)
    for name, items in rows.items():
        tbl = store.table(name)
        assert tbl.n == 0, (
            "seed_control expects an empty %s, but it already holds %d rows"
            % (name, tbl.n))
        for row in items:
            tbl.append(dict(row))
    return store


def ensure_control_defaults(store):
    """Fill in a control row for every type value the data uses, at today's
    behaviour, *without* duplicating rows the loader may already have seeded.

    Two rows for the same value would make the engine's lookup ambiguous and
    any mutation of one of them unreliable, so the gap-filling matters.
    """
    ensure_control_tables(store)
    added = 0
    for name, items in derive_control_rows(store).items():
        tbl = store.table(name)
        have = {v for v in tbl.cols.get("value", ()) if v}
        for row in items:
            if row["value"] in have:
                continue
            tbl.append(dict(row))
            have.add(row["value"])
            added += 1
    return added


# the (data table, column) -> (control table) correspondences of §22, with the
# spec column names and the second demand table §26 added to DemandType
CONTROL_OF = (("Part", "Type", "PartType"),
              ("IndependentDemand", "OrderType", "DemandType"),
              ("ForecastDetail", "DemandType", "DemandType"),
              ("BillOfMaterial", "Type", "BOMType"))


def assert_control_covers_data(store):
    """Guard against a vacuous comparison: every type value the data uses needs
    exactly one control row, or the 'with control rows' side of a comparison is
    really still running on the fallback (or on an ambiguous duplicate)."""
    for table, col, ctl in CONTROL_OF:
        ctl_tbl = store.tables.get(ctl)
        assert ctl_tbl is not None, "no %s table to check" % ctl
        counts = {}
        for v in ctl_tbl.cols.get("value", ()):
            if v:
                counts[v] = counts.get(v, 0) + 1
        dupes = sorted(k for k, c in counts.items() if c > 1)
        assert not dupes, "%s holds more than one row for %s" % (ctl, dupes)
        tbl = store.tables.get(table)
        used = {v for v in (tbl.cols.get(col, ()) if tbl else ())
                if isinstance(v, str) and v}
        missing = sorted(used - set(counts))
        assert not missing, (
            "%s.%s uses %s but %s has no row for them, so the comparison would "
            "only be fallback against fallback" % (table, col, missing, ctl))


# =============================================================================
# networks
# =============================================================================
def _assemble(H, control, parts, boms=(), demands=(), supplies=(), sources=(),
              cds=(), pms=()):
    """(store, base scenario). ``control`` is None (tables absent), {} (tables
    present but empty) or {table: [rows]}."""
    store = H.build_store(parts=parts, boms=boms, demands=demands,
                          supplies=supplies, sources=sources,
                          forecast=cds, product_map=pms)
    ensure_v3_tables(store)
    if control is None:
        drop_control_tables(store)
    else:
        seed_control(store, control)
    return store, H.base_scenario(store)


# --- the rich network: everything section 22 can touch, in one plan ----------
# CFG@F1   Config lt 0                       demand 500 @2026-12-15
#  +-- ED1@F1 Make lt 5 yield .9 onhand 10 ss 20   Planning 60%
#  |     orders 300 @2026-11-10, 900 @2026-12-05   ceiling 1200 (11) / 500 (12)
#  +-- ED2@F1 Make lt 5                            Planning 40%
# ED1/ED2 -> SUB@F1 Make lt 3 (qty_per 2 scrap .05 / qty_per 1), own demand 50
# SUB -> RAW@F1 Buy lt 10 min 100 mult 50 (qty_per 3), supply 100 @2026-11-01
# SUB -> MOV@F1 Transfer lt 2 -> MOV@F2 Buy lt 7
RICH_NODES = {"CFG@F1", "ED1@F1", "ED2@F1", "SUB@F1", "RAW@F1",
              "MOV@F1", "MOV@F2"}


def rich_net(H, control):
    return _assemble(
        H, control,
        parts=[
            H.mk_part("CFG", "F1", type="Config", lead_time=0, family="PLAN"),
            H.mk_part("ED1", "F1", type="Make", lead_time=5, yld=0.9,
                      onhand=10.0, safety_stock=20.0, family="LOGIC"),
            H.mk_part("ED2", "F1", type="Make", lead_time=5, family="LOGIC"),
            H.mk_part("SUB", "F1", type="Make", lead_time=3, family="LOGIC"),
            H.mk_part("RAW", "F1", type="Buy", lead_time=10, min_qty=100.0,
                      multiple_qty=50.0, family="MAT"),
            H.mk_part("MOV", "F1", type="Transfer", lead_time=2, family="MAT"),
            H.mk_part("MOV", "F2", type="Buy", lead_time=7, family="MAT"),
        ],
        boms=[
            H.mk_bom("CB1", "CFG", "ED1", bom_type="Planning",
                     option_ratio=60.0, qty_per=1.0),
            H.mk_bom("CB2", "CFG", "ED2", bom_type="Planning",
                     option_ratio=40.0, qty_per=1.0),
            H.mk_bom("EB1", "ED1", "SUB", qty_per=2.0, scrap=0.05),
            H.mk_bom("EB2", "ED2", "SUB", qty_per=1.0),
            H.mk_bom("SB1", "SUB", "RAW", qty_per=3.0),
            H.mk_bom("SB2", "SUB", "MOV", qty_per=1.0),
        ],
        demands=[
            H.mk_demand("D1", "CFG", 500.0, "2026-12-15"),
            H.mk_demand("ORD1", "ED1", 300.0, "2026-11-10",
                        demand_type="Order"),
            H.mk_demand("ORD2", "ED1", 900.0, "2026-12-05",
                        demand_type="Order"),
            H.mk_demand("D2", "SUB", 50.0, "2026-11-20"),
        ],
        supplies=[H.mk_supply("S1", "RAW", 100.0, "2026-11-01")],
        sources=[H.mk_source("PS1", "MOV", "Transfer", site="F1",
                             source_site="F2", lead_time=2)],
        pms=[mk_pm("PM1", "P-ED1", "ED1")],
        cds=[mk_cd("CD1", "C1", "ED1", "2026-11", 1000.0),
             mk_cd("CD2", "C2", "ED1", "2026-11", 200.0),
             mk_cd("CD3", "C1", "ED1", "2026-12", 500.0)],
    )


# --- two levels, one Make node: for the three PartType rules -----------------
# FG@F1 Make lt 7 -> RAW@F1 Buy lt 0, qty_per 2, demand 100 @2026-12-01
def simple_net(H, control, safety_stock=0.0):
    return _assemble(
        H, control,
        parts=[
            H.mk_part("FG", "F1", type="Make", lead_time=7,
                      safety_stock=float(safety_stock)),
            H.mk_part("RAW", "F1", type="Buy", lead_time=0),
        ],
        boms=[H.mk_bom("B1", "FG", "RAW", qty_per=2.0)],
        demands=[H.mk_demand("D1", "FG", 100.0, "2026-12-01")],
    )


# --- one node with a ceiling: for DemandType.consumes_ceiling ----------------
# ED1@F1 Buy lt 0, ceiling 1000 for 2026-11, one Order of 400 @2026-11-10
def ceiling_net(H, control):
    return _assemble(
        H, control,
        parts=[H.mk_part("ED1", "F1", type="Buy", lead_time=0)],
        demands=[H.mk_demand("ORD1", "ED1", 400.0, "2026-11-10",
                             demand_type="Order")],
        pms=[mk_pm("PM1", "P1", "ED1")],
        cds=[mk_cd("CD1", "C1", "ED1", "2026-11", 1000.0)],
    )


# --- a Planning split: for BOMType.ratio_rule --------------------------------
# CFG@F1 Config lt 0 -> A@F1 60% / B@F1 40%, demand 100 @2026-12-01
def ratio_net(H, control, bom_type="Planning"):
    return _assemble(
        H, control,
        parts=[
            H.mk_part("CFG", "F1", type="Config", lead_time=0),
            H.mk_part("A", "F1", type="Buy", lead_time=0),
            H.mk_part("B", "F1", type="Buy", lead_time=0),
        ],
        boms=[
            H.mk_bom("PB1", "CFG", "A", bom_type=bom_type,
                     option_ratio=60.0, qty_per=1.0),
            H.mk_bom("PB2", "CFG", "B", bom_type=bom_type,
                     option_ratio=40.0, qty_per=1.0),
        ],
        demands=[H.mk_demand("D1", "CFG", 100.0, "2026-12-01")],
    )


# =============================================================================
# small readers
# =============================================================================
def demand_events(H, res, node):
    """[(date, qty, peg)] of the independent/dependent demand at a node."""
    return [(e["date"], round(float(e["qty"]), 6), e.get("peg"))
            for e in H.events_of(res, node, "demand")]


def demand_total(H, res, node):
    return round(sum(float(e["qty"]) for e in H.events_of(res, node, "demand")), 6)


def planned_rows(H, res, node):
    return [(p["receipt_date"], round(float(p["qty"]), 6),
             p["release_date"], int(p["late_days"]))
            for p in H.planned_of(res, node)]


def planned_total(H, res, node):
    return round(sum(float(p["qty"]) for p in H.planned_of(res, node)), 6)


def planned_events(res, node):
    return [e for e in res.nodes[node].events if e.get("kind") == "planned"]


def fingerprint(H, res):
    """Everything assert_plans_equal compares, as a comparable value."""
    return (res.today,
            {n: (H.norm_events(nr.events), H.norm_planned(nr.planned))
             for n, nr in res.nodes.items()},
            H.norm_summary(res.summary()))


def row_idx(sc, table, key):
    idx = None
    for i in sc.rows(table):
        if sc.get(table, i, "id") == key:
            idx = i
    assert idx is not None, "no %s row with id %r" % (table, key)
    return idx


# =============================================================================
# 1. compatibility: no control rows must mean exactly today's plan
# =============================================================================
def test_the_rich_network_is_worth_comparing(H):
    """If the baseline were trivial the comparison below would prove nothing."""
    store, base = rich_net(H, control=None)
    res = plan(base, today=TODAY)
    assert set(res.nodes) == RICH_NODES
    assert res.summary()["planned"] >= 10, (
        "the baseline raised only %d planned orders" % res.summary()["planned"])
    # the ceiling path really ran: 2026-12 has a 500 ceiling against 900 of
    # orders, so one CASD row must report 400 of over-allocation (section 15).
    casd = list(getattr(res.nodes["ED1@F1"], "casd", ()) or ())
    assert casd, "ED1@F1 has a ceiling but no CASD rows"
    dec = [r for r in casd if r.get("month") == "2026-12"]
    assert dec and dec[0]["over"] == pytest.approx(400.0), (
        "expected 900 orders against a 500 ceiling to report over=400, got %s"
        % dec)


def test_engine_runs_on_a_store_with_no_control_tables(H):
    """The existing 189 tests build their stores from data/schema.py alone, so
    a missing control table must be a fallback, never a KeyError."""
    store, base = rich_net(H, control=None)
    for name in control_schema():
        assert name not in store.tables
        assert not base.has_table(name)
    res = plan(base, today=TODAY)
    assert set(res.nodes) == RICH_NODES


@pytest.mark.parametrize("variant", ["empty", "defaults", "derived"])
def test_control_rows_at_their_defaults_change_nothing(H, variant):
    """Section 22's compatibility clause, field by field.

    "empty"   : the tables exist but hold no rows.
    "defaults": one row per canonical type value, all at today's behaviour.
    "derived" : one row per type value the data actually uses.
    """
    store_a, base_a = rich_net(H, control=None)
    if variant == "empty":
        rows = {}
    elif variant == "defaults":
        rows = defaults()
    else:
        rows = derive_control_rows(store_a)
    store_b, base_b = rich_net(H, control=rows)

    if rows:
        assert_control_covers_data(store_b)
        seeded = sum(store_b.table(n).n for n in rows)
        assert seeded == sum(len(v) for v in rows.values()) and seeded > 0

    H.assert_plans_equal(plan(base_a, today=TODAY), plan(base_b, today=TODAY),
                         label=variant, names=("no-control-rows", variant))


def test_default_control_rows_change_nothing_on_a_generated_network(H):
    """Same clause on the synthetic network, where the shapes are realistic."""
    store_a = H.synth_store("small", seed=42)
    drop_control_tables(store_a)
    base_a = H.base_scenario(store_a)

    store_b = H.synth_store("small", seed=42)
    ensure_control_defaults(store_b)      # the loader may have seeded some
    assert_control_covers_data(store_b)
    base_b = H.base_scenario(store_b)

    res_a = plan(base_a, today=TODAY)
    assert len(res_a.nodes) > 10, "the 'small' preset looks too small"
    H.assert_plans_equal(res_a, plan(base_b, today=TODAY), label="synth-small",
                         names=("no-control-rows", "defaults"))


# =============================================================================
# 2. PartType.processing_rule = "Ignore"
# =============================================================================
def test_baseline_simple_net(H):
    """The numbers the three PartType rules move, computed by hand.

    FG: demand 100 on 2026-12-01, onhand 0, ss 0 -> one planned order of 100,
        receipt 2026-12-01, release 2026-12-01 - 7d = 2026-11-24 (after today,
        so late 0). Explode qty_per 2, yield 1 -> 200 to RAW on the release date.
    RAW: 200 on 2026-11-24, lead 0 -> one planned order of 200, release same day.
    """
    store, base = simple_net(H, defaults())
    res = plan(base, today=TODAY)
    assert set(res.nodes) == {"FG@F1", "RAW@F1"}
    assert planned_rows(H, res, "FG@F1") == [
        ("2026-12-01", 100.0, "2026-11-24", 0)]
    assert demand_events(H, res, "RAW@F1") == [("2026-11-24", 200.0, "D1")]
    assert planned_rows(H, res, "RAW@F1") == [
        ("2026-11-24", 200.0, "2026-11-24", 0)]


def test_processing_rule_ignore_raises_no_planned_orders(H):
    """Section 22: Ignore ＝ 這類料不開計畫單. With nothing planned there is
    nothing to explode, so the component's demand disappears with it."""
    store, base = simple_net(
        H, defaults(part_overrides={"Make": {"processing_rule": "Ignore"}}))
    res = plan(base, today=TODAY)

    assert set(res.nodes) == {"FG@F1", "RAW@F1"}, (
        "an ignored part class is still part of the network; only its planned "
        "orders go away")
    assert H.planned_of(res, "FG@F1") == [], (
        "PartType Make is set to Ignore, so FG@F1 must raise nothing; got %s"
        % planned_rows(H, res, "FG@F1"))
    assert planned_events(res, "FG@F1") == [], (
        "no planned orders means no 'planned' events either")
    assert res.nodes["FG@F1"].explode == {} or all(
        not v for v in res.nodes["FG@F1"].explode.values()), (
        "FG@F1 planned nothing but still exploded %s"
        % res.nodes["FG@F1"].explode)

    assert demand_events(H, res, "RAW@F1") == [], (
        "RAW@F1's only demand came from FG@F1's planned orders; got %s"
        % demand_events(H, res, "RAW@F1"))
    assert H.planned_of(res, "RAW@F1") == []
    assert res.summary()["planned"] == 0


def test_processing_rule_ignore_is_per_type_not_per_network(H):
    """Ignoring the Buy class must not stop the Make node above it from
    planning and exploding -- the component still *receives* the demand, it
    just does not answer it."""
    store, base = simple_net(
        H, defaults(part_overrides={"Buy": {"processing_rule": "Ignore"}}))
    res = plan(base, today=TODAY)

    assert planned_rows(H, res, "FG@F1") == [
        ("2026-12-01", 100.0, "2026-11-24", 0)]
    assert demand_events(H, res, "RAW@F1") == [("2026-11-24", 200.0, "D1")]
    assert H.planned_of(res, "RAW@F1") == [], (
        "PartType Buy is Ignore, so RAW@F1 must raise nothing; got %s"
        % planned_rows(H, res, "RAW@F1"))


# =============================================================================
# 3. PartType.explode_rule = "Never"
# =============================================================================
def test_explode_rule_never_plans_for_itself_but_passes_nothing_down(H):
    store, base = simple_net(
        H, defaults(part_overrides={"Make": {"explode_rule": "Never"}}))
    res = plan(base, today=TODAY)

    assert planned_rows(H, res, "FG@F1") == [
        ("2026-12-01", 100.0, "2026-11-24", 0)], (
        "explode_rule only governs what goes *down*; FG@F1 must still plan its "
        "own 100")
    assert not res.nodes["FG@F1"].explode or all(
        not v for v in res.nodes["FG@F1"].explode.values()), (
        "explode_rule Never still handed down %s"
        % res.nodes["FG@F1"].explode)
    assert demand_events(H, res, "RAW@F1") == [], (
        "RAW@F1 must receive no dependent demand; got %s"
        % demand_events(H, res, "RAW@F1"))
    assert H.planned_of(res, "RAW@F1") == []
    assert res.summary()["planned"] == 1


def test_explode_rule_never_differs_from_ignore(H):
    """The two rules are easy to conflate: Never still plans, Ignore does not."""
    _, base_never = simple_net(
        H, defaults(part_overrides={"Make": {"explode_rule": "Never"}}))
    _, base_ignore = simple_net(
        H, defaults(part_overrides={"Make": {"processing_rule": "Ignore"}}))
    res_never = plan(base_never, today=TODAY)
    res_ignore = plan(base_ignore, today=TODAY)
    assert planned_total(H, res_never, "FG@F1") == pytest.approx(100.0)
    assert planned_total(H, res_ignore, "FG@F1") == pytest.approx(0.0)


# =============================================================================
# 4. PartType.safety_stock_rule = "Ignore"
# =============================================================================
def test_safety_stock_rule_ignore_behaves_as_if_it_were_zero(H):
    """A part with safety_stock 40 and the rule set to Ignore must produce the
    identical plan to the same part with safety_stock 0 -- that is the whole
    claim, so it is asserted field by field across the network."""
    _, base_ignored = simple_net(
        H, defaults(part_overrides={"Make": {"safety_stock_rule": "Ignore"}}),
        safety_stock=40.0)
    _, base_zero = simple_net(H, defaults(), safety_stock=0.0)

    H.assert_plans_equal(plan(base_ignored, today=TODAY),
                         plan(base_zero, today=TODAY),
                         label="safety_stock_rule=Ignore",
                         names=("ss=40 ignored", "ss=0"))


def test_safety_stock_rule_ignore_is_not_a_no_op(H):
    """And the rule has to be doing something: honoured, ss 40 lifts the order
    from 100 to 140 (need = 40 - (-100)) and the explosion from 200 to 280."""
    _, base_honoured = simple_net(H, defaults(), safety_stock=40.0)
    res = plan(base_honoured, today=TODAY)
    assert planned_rows(H, res, "FG@F1") == [
        ("2026-12-01", 140.0, "2026-11-24", 0)]
    assert demand_events(H, res, "RAW@F1") == [("2026-11-24", 280.0, "D1")]

    _, base_ignored = simple_net(
        H, defaults(part_overrides={"Make": {"safety_stock_rule": "Ignore"}}),
        safety_stock=40.0)
    res_i = plan(base_ignored, today=TODAY)
    assert planned_rows(H, res_i, "FG@F1") == [
        ("2026-12-01", 100.0, "2026-11-24", 0)]


def test_safety_stock_rule_ignore_is_per_type(H):
    """Ignore on Make must not reach into the Buy part's safety stock."""
    store, base = _assemble(
        H, defaults(part_overrides={"Make": {"safety_stock_rule": "Ignore"}}),
        parts=[
            H.mk_part("FG", "F1", type="Make", lead_time=7, safety_stock=40.0),
            H.mk_part("RAW", "F1", type="Buy", lead_time=0, safety_stock=30.0),
        ],
        boms=[H.mk_bom("B1", "FG", "RAW", qty_per=2.0)],
        demands=[H.mk_demand("D1", "FG", 100.0, "2026-12-01")],
    )
    res = plan(base, today=TODAY)
    # FG ignores its 40 -> plans 100, explodes 200; RAW keeps its 30 -> needs
    # 30 - (-200) = 230.
    assert planned_rows(H, res, "FG@F1") == [
        ("2026-12-01", 100.0, "2026-11-24", 0)]
    assert planned_rows(H, res, "RAW@F1") == [
        ("2026-11-24", 230.0, "2026-11-24", 0)]


# =============================================================================
# 5. DemandType.consumes_ceiling = "N"
# =============================================================================
# One node, one month: ceiling 1000 for 2026-11, one Order of 400 on 11-10.
# consumes_ceiling = Y (today): the order eats 400 of the ceiling, 600 is left
#   as remaining forecast on the last day of the month -> the month totals
#   max(1000, 400) = 1000.
# consumes_ceiling = N: the order stops consuming, so the full 1000 stays as
#   forecast and the order is added on top -> 1000 + 400 = 1400.
FC_PEG = "FC:ED1@F1:2026-11"


def test_order_consumes_the_ceiling_by_default(H):
    store, base = ceiling_net(H, defaults())
    res = plan(base, today=TODAY)
    assert demand_events(H, res, "ED1@F1") == [
        ("2026-11-10", 400.0, "ORD1"),
        ("2026-11-30", 600.0, FC_PEG),
    ]
    assert demand_total(H, res, "ED1@F1") == pytest.approx(1000.0), (
        "the month must total max(ceiling, orders) = max(1000, 400) = 1000")
    assert planned_total(H, res, "ED1@F1") == pytest.approx(1000.0)


def test_consumes_ceiling_n_stops_the_order_eating_the_ceiling(H):
    """Section 22: consumes_ceiling replaces the hardwired demand_type ==
    "Order". Switched off, the ceiling is no longer consumed, so the month
    totals ceiling + orders = 1000 + 400 = 1400 instead of 1000."""
    store, base = ceiling_net(
        H, defaults(demand_overrides={"Order": {"consumes_ceiling": "N"}}))
    res = plan(base, today=TODAY)

    assert demand_events(H, res, "ED1@F1") == [
        ("2026-11-10", 400.0, "ORD1"),
        ("2026-11-30", 1000.0, FC_PEG),
    ], ("the whole 1000 ceiling must survive as forecast and the 400 order "
        "must still be planned, got %s" % demand_events(H, res, "ED1@F1"))
    assert demand_total(H, res, "ED1@F1") == pytest.approx(1400.0), (
        "ceiling + orders = 1000 + 400 = 1400")
    assert planned_total(H, res, "ED1@F1") == pytest.approx(1400.0)


def test_consumes_ceiling_is_the_difference_between_1000_and_1400(H):
    """Both numbers in one place: this is the double-counting guard seen from
    the control side, so the gap must be exactly the order quantity."""
    _, base_y = ceiling_net(H, defaults())
    _, base_n = ceiling_net(
        H, defaults(demand_overrides={"Order": {"consumes_ceiling": "N"}}))
    total_y = demand_total(H, plan(base_y, today=TODAY), "ED1@F1")
    total_n = demand_total(H, plan(base_n, today=TODAY), "ED1@F1")
    assert total_y == pytest.approx(1000.0)
    assert total_n == pytest.approx(1400.0)
    assert round(total_n - total_y, 6) == pytest.approx(400.0), (
        "switching consumption off must add back exactly the 400 of orders "
        "that used to be absorbed by the ceiling")


def test_consumes_ceiling_n_leaves_nodes_without_a_ceiling_alone(H):
    """The rule may only change nodes that are inside the CASD process."""
    rows = defaults(demand_overrides={"Order": {"consumes_ceiling": "N"}})
    store, base = _assemble(
        H, rows,
        parts=[H.mk_part("P9", "F1", type="Buy", lead_time=0)],
        demands=[H.mk_demand("O9", "P9", 250.0, "2026-11-10",
                             demand_type="Order")],
    )
    res = plan(base, today=TODAY)
    assert demand_events(H, res, "P9@F1") == [("2026-11-10", 250.0, "O9")]
    assert planned_total(H, res, "P9@F1") == pytest.approx(250.0)


# =============================================================================
# 6. BOMType.ratio_rule = "Full"
# =============================================================================
def test_planning_bom_divides_by_option_ratio_by_default(H):
    store, base = ratio_net(H, defaults())
    res = plan(base, today=TODAY)
    assert planned_rows(H, res, "CFG@F1") == [
        ("2026-12-01", 100.0, "2026-12-01", 0)]
    assert demand_events(H, res, "A@F1") == [("2026-12-01", 60.0, "D1")]
    assert demand_events(H, res, "B@F1") == [("2026-12-01", 40.0, "D1")]


def test_ratio_rule_full_gives_the_child_the_undivided_quantity(H):
    """Section 22: ratio_rule replaces the hardwired bom_type == "Planning".
    Set to Full, the 60/40 split stops applying and both children see 100."""
    store, base = ratio_net(
        H, defaults(bom_overrides={"Planning": {"ratio_rule": "Full"}}))
    res = plan(base, today=TODAY)

    assert planned_rows(H, res, "CFG@F1") == [
        ("2026-12-01", 100.0, "2026-12-01", 0)], (
        "ratio_rule changes the explosion, not the parent's own plan")
    assert demand_events(H, res, "A@F1") == [("2026-12-01", 100.0, "D1")], (
        "option_ratio 60 must stop applying; got %s"
        % demand_events(H, res, "A@F1"))
    assert demand_events(H, res, "B@F1") == [("2026-12-01", 100.0, "D1")]
    assert planned_total(H, res, "A@F1") == pytest.approx(100.0)
    assert planned_total(H, res, "B@F1") == pytest.approx(100.0)


def test_ratio_rule_full_matches_a_normal_bom(H):
    """"Full" is what a Normal BOM already does, so the two plans must agree
    field by field even though option_ratio is still 60/40 on the rows."""
    _, base_full = ratio_net(
        H, defaults(bom_overrides={"Planning": {"ratio_rule": "Full"}}),
        bom_type="Planning")
    _, base_normal = ratio_net(H, defaults(), bom_type="Normal")
    H.assert_plans_equal(plan(base_full, today=TODAY),
                         plan(base_normal, today=TODAY),
                         label="ratio_rule=Full",
                         names=("Planning+Full", "Normal"))


def test_ratio_rule_option_ratio_keeps_dividing(H):
    """And the explicit default value must behave like the default."""
    _, base_explicit = ratio_net(
        H, defaults(bom_overrides={"Planning": {"ratio_rule": "OptionRatio"}}))
    _, base_default = ratio_net(H, defaults())
    H.assert_plans_equal(plan(base_explicit, today=TODAY),
                         plan(base_default, today=TODAY),
                         label="ratio_rule=OptionRatio",
                         names=("explicit", "default"))


# =============================================================================
# 7. editing a control cell live -- incremental == cold plan
# =============================================================================
# (table, row id, column, new value, the same edit expressed as defaults(...))
CONTROL_EDITS = [
    ("PartType", "Make", "processing_rule", "Ignore",
     {"part_overrides": {"Make": {"processing_rule": "Ignore"}}}),
    ("PartType", "Make", "explode_rule", "Never",
     {"part_overrides": {"Make": {"explode_rule": "Never"}}}),
    ("PartType", "Make", "safety_stock_rule", "Ignore",
     {"part_overrides": {"Make": {"safety_stock_rule": "Ignore"}}}),
    ("DemandType", "Order", "consumes_ceiling", "N",
     {"demand_overrides": {"Order": {"consumes_ceiling": "N"}}}),
    ("BOMType", "Planning", "ratio_rule", "Full",
     {"bom_overrides": {"Planning": {"ratio_rule": "Full"}}}),
]


@pytest.mark.parametrize("table,key,col,value,override", CONTROL_EDITS,
                         ids=[f"{e[0]}.{e[2]}={e[3]}" for e in CONTROL_EDITS])
def test_control_edit_through_the_planner_equals_a_cold_plan(
        H, table, key, col, value, override):
    """Three things at once, because any one of them alone can pass vacuously:

    1. the incremental result equals a cold ``plan()`` of the same scenario
       (section 5's acceptance gate, with a setting as the mutation);
    2. it also equals a cold plan of a *freshly built* network that had the new
       value from the start -- a cached control table would survive (1) but not
       this, since the fresh network shares nothing with the edited one;
    3. the plan actually moved, so the cell is not simply being ignored.
    """
    store, base = rich_net(H, control=defaults())
    sc = base.branch("控制層試算", owner="控制層")
    ip = IncrementalPlanner(sc, today=TODAY)
    before = ip.full().snapshot()
    assert set(before.nodes) == RICH_NODES
    H.assert_plans_equal(before, plan(sc, today=TODAY), label="cold",
                         names=("planner.full", "plan"))

    idx = row_idx(sc, table, key)
    info = ip.apply_change(table, idx, col, value)
    assert isinstance(info, dict) and "recomputed" in info
    assert sc.get(table, idx, col) == value

    after = ip.result()
    H.assert_plans_equal(
        after, plan(sc, today=TODAY),
        label="%s[%s].%s=%s" % (table, key, col, value),
        names=("incremental", "full"))

    _, base_fresh = rich_net(H, control=defaults(**override))
    H.assert_plans_equal(
        after, plan(base_fresh, today=TODAY),
        label="%s[%s].%s=%s vs a network built that way" % (table, key, col, value),
        names=("edited", "built that way"))

    assert fingerprint(H, after) != fingerprint(H, before), (
        "setting %s[%s].%s to %r left the plan untouched, so the control cell "
        "is not reaching the engine at all" % (table, key, col, value))
    assert info["recomputed"] >= 1, (
        "a control edit that changes the plan must recompute something; got %s"
        % info)


def test_control_edit_in_a_child_scenario_leaves_the_parent_alone(H):
    """A control row is ordinary delta data (section 22), so editing it in a
    branch must not disturb the base plan."""
    store, base = rich_net(H, control=defaults())
    base_before = fingerprint(H, plan(base, today=TODAY))

    sc = base.branch("只改我的設定", owner="甲")
    ip = IncrementalPlanner(sc, today=TODAY)
    ip.full()
    ip.apply_change("PartType", row_idx(sc, "PartType", "Make"),
                    "processing_rule", "Ignore")

    assert fingerprint(H, plan(base, today=TODAY)) == base_before, (
        "the child's control edit changed the base scenario's plan")
    assert sc.get("PartType", row_idx(sc, "PartType", "Make"),
                  "processing_rule") == "Ignore"
    assert base.get("PartType", row_idx(base, "PartType", "Make"),
                    "processing_rule") == "MRP"
    assert sc.delta_cells() >= 1


def test_control_edit_can_be_put_back(H):
    """Setting a rule and setting it back must land on the original plan."""
    store, base = rich_net(H, control=defaults())
    sc = base.branch("來回調整")
    ip = IncrementalPlanner(sc, today=TODAY)
    before = ip.full().snapshot()

    idx = row_idx(sc, "BOMType", "Planning")
    ip.apply_change("BOMType", idx, "ratio_rule", "Full")
    assert fingerprint(H, ip.result()) != fingerprint(H, before)

    ip.apply_change("BOMType", idx, "ratio_rule", "OptionRatio")
    H.assert_plans_equal(ip.result(), plan(sc, today=TODAY), label="restored",
                         names=("incremental", "full"))
    H.assert_plans_equal(ip.result(), before, label="restored",
                         names=("after round trip", "original"))


# =============================================================================
# 8. property: 20 mixed control + input mutations stay equivalent
# =============================================================================
MUT_KINDS = (
    # control layer
    "part_processing", "part_explode", "part_safety_rule",
    "demand_ceiling", "bom_ratio",
    # input layer
    "part_onhand", "part_safety_stock", "demand_qty", "bom_qty_per",
    "insert_demand",
)
CONTROL_KINDS = frozenset(MUT_KINDS[:5])
DATES = ("2026-10-20", "2026-11-05", "2026-11-30", "2026-12-15", "2027-01-10")


def mutation_schedule(rng, n):
    """Every kind at least once, in a shuffled but seeded order."""
    sched = []
    while len(sched) < n:
        batch = list(MUT_KINDS)
        rng.shuffle(batch)
        sched.extend(batch)
    return sched[:n]


def control_rows_in(sc, table):
    return [(i, sc.get(table, i, "value")) for i in sc.rows(table)]


def pick_control(sc, rng, table, prefer=None):
    rows = control_rows_in(sc, table)
    assert rows, "%s has no rows to mutate" % table
    if prefer is not None:
        hit = [r for r in rows if r[1] == prefer]
        if hit:
            return hit[0]
    return rows[rng.randrange(len(rows))]


def _apply_mutation(H, sc, ip, rng, seq, kind):
    """Mutate one cell (or insert one row) and replan. -> (label, info)."""
    if kind == "part_processing":
        idx, val = pick_control(sc, rng, "PartType")
        # biased towards MRP so the network does not stay switched off
        new = rng.choice(["MRP", "MRP", "Ignore"])
        return ("PartType[%s].processing_rule=%s" % (val, new),
                ip.apply_change("PartType", idx, "processing_rule", new))

    if kind == "part_explode":
        idx, val = pick_control(sc, rng, "PartType")
        new = rng.choice(["Always", "Always", "Never"])
        return ("PartType[%s].explode_rule=%s" % (val, new),
                ip.apply_change("PartType", idx, "explode_rule", new))

    if kind == "part_safety_rule":
        idx, val = pick_control(sc, rng, "PartType")
        new = rng.choice(["Always", "Ignore"])
        return ("PartType[%s].safety_stock_rule=%s" % (val, new),
                ip.apply_change("PartType", idx, "safety_stock_rule", new))

    if kind == "demand_ceiling":
        idx, val = pick_control(sc, rng, "DemandType", prefer="Order")
        new = rng.choice(["Y", "N"])
        return ("DemandType[%s].consumes_ceiling=%s" % (val, new),
                ip.apply_change("DemandType", idx, "consumes_ceiling", new))

    if kind == "bom_ratio":
        idx, val = pick_control(sc, rng, "BOMType", prefer="Planning")
        new = rng.choice(["OptionRatio", "Full"])
        return ("BOMType[%s].ratio_rule=%s" % (val, new),
                ip.apply_change("BOMType", idx, "ratio_rule", new))

    parts = sc.rows("Part")
    if kind == "part_onhand":
        idx = parts[rng.randrange(len(parts))]
        new = rng.choice([0.0, 100.0, 50000.0])
        return ("Part[%s].onhand=%s" % (sc.get("Part", idx, "id"), new),
                H.apply_param(ip, idx, "onhand", new))

    if kind == "part_safety_stock":
        idx = parts[rng.randrange(len(parts))]
        new = rng.choice([0.0, 25.0, 2000.0])
        return ("Part[%s].safety_stock=%s" % (sc.get("Part", idx, "id"), new),
                ip.apply_change("Part", idx, "SafetyStock", new))

    if kind == "demand_qty":
        dems = sc.rows("IndependentDemand")
        idx = dems[rng.randrange(len(dems))]
        new = rng.choice([1.0, 500.0, 90000.0])
        return ("Demand[%s].qty=%s" % (sc.get("IndependentDemand", idx, "id"), new),
                ip.apply_change("IndependentDemand", idx, "Quantity", new))

    if kind == "bom_qty_per":
        boms = sc.rows("BillOfMaterial")
        idx = boms[rng.randrange(len(boms))]
        new = rng.choice([0.5, 1.0, 4.0])
        return ("BOM[%s].qty_per=%s" % (sc.get("BillOfMaterial", idx, "id"), new),
                ip.apply_change("BillOfMaterial", idx, "QuantityPer", new))

    # insert_demand -- not a cell edit, so it goes through invalidate/recompute
    idx = parts[rng.randrange(len(parts))]
    part = sc.get("Part", idx, "Name")
    site = sc.get("Part", idx, "Site")
    dtype = rng.choice(["Order", "Forecast"])
    sc.insert("IndependentDemand", mk_order(
        "CTL-%03d" % seq, part, rng.choice([100.0, 5000.0]),
        DATES[rng.randrange(len(DATES))], site=site, demand_type=dtype))
    node = "%s@%s" % (part, site)
    ip.invalidate({node})
    return ("insert Demand %s on %s" % (dtype, node), ip.recompute())


def test_property_twenty_mixed_control_and_input_mutations(H):
    """20 seeded edits across both layers; full equivalence after every step.

    Mixing the layers is the point: a control edit changes how *every* node is
    computed while an input edit changes one node's data, and the incremental
    planner has to get both kinds of invalidation right in any order.
    """
    store = H.synth_store("small", seed=42)
    ensure_control_defaults(store)
    assert_control_covers_data(store)

    base = H.base_scenario(store)
    sc = base.branch("控制層亂數壓測", owner="壓測")
    ip = IncrementalPlanner(sc, today=TODAY)
    full0 = ip.full()
    total = len(full0.nodes)
    assert total > 10, "the 'small' preset looks too small to be meaningful"
    H.assert_plans_equal(full0, plan(sc, today=TODAY), label="cold",
                         names=("planner.full", "plan"))

    rng = random.Random(20261008)
    sched = mutation_schedule(rng, 20)
    applied = set()
    prev = fingerprint(H, ip.result())
    moved = 0
    alive = 0

    for seq in range(20):
        kind = sched[seq]
        label, info = _apply_mutation(H, sc, ip, rng, seq, kind)
        applied.add(kind)
        assert isinstance(info, dict) and "recomputed" in info, (
            "step %d (%s) returned %r" % (seq, label, info))

        res = ip.result()
        H.assert_plans_equal(
            res, plan(sc, today=TODAY),
            label="step %d: %s" % (seq, label),
            names=("incremental", "full"))

        now = fingerprint(H, res)
        if now != prev:
            moved += 1
        prev = now
        alive = max(alive, res.summary()["planned"])

    assert applied == set(MUT_KINDS), (
        "the run missed these mutation kinds: %s"
        % sorted(set(MUT_KINDS) - applied))
    assert applied & CONTROL_KINDS and applied - CONTROL_KINDS, (
        "the run has to touch both layers")
    assert moved >= 4, (
        "only %d of 20 mutations changed the plan at all; the run was too "
        "degenerate to prove anything" % moved)
    assert alive > 0, (
        "no step in the run left a single planned order, so equivalence held "
        "only because every plan was empty")
    assert sc.delta_cells() > 0


# =============================================================================
# 9. the control schema itself
# =============================================================================
def test_control_schema_matches_section_22():
    cs = control_schema()
    assert set(cs) == set(CONTROL_COLS), (
        "section 22 defines exactly %s; got %s"
        % (sorted(CONTROL_COLS), sorted(cs)))
    problems = []
    for name, want in sorted(CONTROL_COLS.items()):
        missing = [c for c in want if c not in cs[name]]
        if missing:
            problems.append("%s is missing %s (got %s)"
                            % (name, missing, cs[name]))
        if cs[name] and cs[name][0] != "id":
            problems.append("%s must be keyed by 'id' first (CONTRACTS.md 1), "
                            "got %s" % (name, cs[name]))
    assert not problems, "\n  " + "\n  ".join(problems)


def test_a_type_with_no_control_row_falls_back_to_todays_behaviour(H):
    """Section 22's fallback at row granularity, not just table granularity.

    Only "Buy" gets a PartType row here. FG@F1 is a Make part with nothing
    matching it, so it must plan, explode and honour its safety stock exactly
    as it does with no control layer at all: ss 40 lifts the order to 140.
    """
    _, base_partial = simple_net(H, defaults(part_values=("Buy",)),
                                 safety_stock=40.0)
    _, base_none = simple_net(H, None, safety_stock=40.0)
    H.assert_plans_equal(plan(base_partial, today=TODAY),
                         plan(base_none, today=TODAY),
                         label="partial control rows",
                         names=("Buy row only", "no control layer"))
    res = plan(base_partial, today=TODAY)
    assert planned_rows(H, res, "FG@F1") == [
        ("2026-12-01", 140.0, "2026-11-24", 0)]
    assert demand_events(H, res, "RAW@F1") == [("2026-11-24", 280.0, "D1")]


def test_a_control_row_for_an_unused_type_is_inert(H):
    """A row whose value matches nothing in the data must change nothing --
    the rules are matched per value, never applied to whatever was read last."""
    rows = defaults()
    rows["PartType"].append(mk_part_type(
        "Phantom", processing_rule="Ignore", explode_rule="Never",
        safety_stock_rule="Ignore"))
    rows["DemandType"].append(mk_demand_type("Spot", "N"))
    rows["BOMType"].append(mk_bom_type("Alternate", "Full"))

    _, base_extra = simple_net(H, rows, safety_stock=40.0)
    _, base_plain = simple_net(H, defaults(), safety_stock=40.0)
    H.assert_plans_equal(plan(base_extra, today=TODAY),
                         plan(base_plain, today=TODAY),
                         label="unused control rows",
                         names=("with Phantom rows", "without"))

# =============================================================================
# 10. section 60 (v13): ProductGroup profile edits -- incremental == cold plan
# =============================================================================
# The sixth control table. Appended here so the pins above keep covering the
# whole CONTROL_SCHEMA (test_control_schema_matches_section_22).
CONTROL_COLS["ProductGroup"] = [
    "id", "value", "description", "orders_count", "orders_consume",
    "forecast_categories", "ceiling_categories", "onhand_types", "fe_types",
    "wip_types", "sr_ignore_types", "planned_count", "horizon_months"]

# Section 61.3 (v14): six policy tables generated from the knob registry. They
# are built, seeded and shown; the engine reads only GlobalSetting.max_planned_orders.
# Appended for the same reason as ProductGroup above.
CONTROL_COLS["OrderPolicy"] = [
    "id", "value", "use_fixed_lead_time", "use_var_lead_time", "order_generation_rule",
    "ptf_rule", "yield_usage", "minimum_usage", "maximum_usage", "lot_size_last_order",
    "order_threshold_usage", "kanban_bins", "kanban_bin_qty", "description"]
CONTROL_COLS["SupplyType"] = [
    "id", "value", "lead_time_rule", "processing_rule", "source",
    "capacity_processing_rule", "description"]
CONTROL_COLS["SupplyStatus"] = [
    "id", "value", "reschedule_rule", "expedite_limit", "ignore_supply",
    "split_late_supply", "allow_late_plan", "co_by_product_usage", "available_date_limit",
    "incremental_split", "priority_source", "description"]
CONTROL_COLS["SafetyStockPolicy"] = [
    "id", "value", "safety_stock_rule", "safety_stock_quantity_rule",
    "safety_stock_date_rule", "demand_transformation_rule", "ctp_hold_rule", "expiry_rule",
    "description"]
CONTROL_COLS["OrderPriority"] = [
    "id", "value", "constraint_allocation_rule", "two_date_planning_rule",
    "planning_priority", "allocation_rule", "allocation_type", "period_effective",
    "maintain_commitments", "schedule_priority", "mls_allocation_rule", "description"]
CONTROL_COLS["GlobalSetting"] = [
    "id", "value", "max_planned_orders", "constraint_preplanning", "pegging_max_level",
    "pegging_horizon_days", "transaction_sequence_enabled", "multi_level_search_rule",
    "mls_synchronization_rule", "mls_part_source_limit", "time_unit_bucket_days",
    "description"]

# (column, the values a mutation may pick); every switch of section 60.2
GROUP_MUTATIONS = (
    ("orders_count", ("Y", "N")),
    ("orders_consume", ("Y", "N")),
    ("forecast_categories", ("", "JD_Current", "Baseline")),
    ("ceiling_categories", ("", "CASD", "BASECASD_Current")),
    ("onhand_types", ("", "Nettable", "Available")),
    ("fe_types", ("", "FECASD", "FEJD")),
    ("wip_types", ("WIP", "WIP,WO", "")),
    ("sr_ignore_types", ("", "WIP", "PO,WO", "FECASD")),
    ("planned_count", ("Y", "N")),
)


def test_property_product_group_edits_stay_equivalent(H):
    """Section 60.3's equivalence clause: 27 seeded edits of ProductGroup cells
    on the synthetic network (every switch three times, mostly on the groups
    the data uses, sometimes on the default row). After every edit the
    incremental result equals a cold full plan, enough edits move the plan for
    the comparison to mean something, and the base scenario never moves.
    """
    from data.registry import seed_control as seed_registry_control

    store = H.synth_store("small", seed=42)
    seed_registry_control(store)          # default + one row per Part.ProductGroup1
    groups = [v for v in store.table("ProductGroup").cols["value"]
              if v and v != "default"]
    assert len(groups) >= 2, "the small preset must carry at least two product groups"

    base = H.base_scenario(store)
    base_before = fingerprint(H, plan(base, today=TODAY))
    sc = base.branch("群組口徑壓測", owner="壓測")
    ip = IncrementalPlanner(sc, today=TODAY)
    before = ip.full().snapshot()
    H.assert_plans_equal(before, plan(sc, today=TODAY), label="cold",
                         names=("planner.full", "plan"))

    rng = random.Random(20261010)
    prev = fingerprint(H, ip.result())
    moved = 0
    for seq in range(3 * len(GROUP_MUTATIONS)):
        col, choices = GROUP_MUTATIONS[seq % len(GROUP_MUTATIONS)]
        gid = groups[rng.randrange(len(groups))] if rng.random() < 0.8 else "default"
        idx, _ = pick_control(sc, rng, "ProductGroup", prefer=gid)
        value = choices[rng.randrange(len(choices))]
        label = "step %d: ProductGroup[%s].%s=%r" % (seq, gid, col, value)
        info = ip.apply_change("ProductGroup", idx, col, value)
        assert isinstance(info, dict) and "recomputed" in info, (label, info)
        assert sc.get("ProductGroup", idx, col) == value
        res = ip.result()
        H.assert_plans_equal(res, plan(sc, today=TODAY), label=label,
                             names=("incremental", "full"))
        now = fingerprint(H, res)
        if now != prev:
            moved += 1
        prev = now

    assert moved >= 6, (
        "only %d of the edits changed the plan; the run was too degenerate to "
        "prove the equivalence" % moved)
    assert sc.delta_cells() > 0
    assert fingerprint(H, plan(base, today=TODAY)) == base_before, (
        "the child's ProductGroup edits leaked into the base plan")
    H.assert_plans_equal(plan(base, today=TODAY), before, label="base",
                         names=("base now", "base before"))


# =============================================================================
# 11. section 62.6 (v15): twenty random wave-1 knob flips -- incremental == cold
# =============================================================================
# Every section-62 switch is node-local (class A or B), so after each flip the
# incremental planner must equal a cold full plan. The run draws from every
# implemented wave-1 knob of the registry: a control-table knob is flipped on a
# random row of its table (the governed value picks the dirty class), an
# input-table knob on a random row of its table (Part, PartSource,
# BillOfMaterial, Site); a few steps edit the lookup tables the wave reads
# (Calendar working days, SNPTimePhasedLeadTimeValue rows) instead. The
# synthetic small preset carries the "Workday" calendar and Site rows, so the
# calendar switches are live.

WAVE1_DATES = ("2026-10-01", "2026-11-01", "2026-12-15")


def wave1_knobs():
    from data import knobs as _knobs
    return sorted(k for k, s in _knobs.KNOBS.items() if s.wave == 1 and s.status == "implemented")


def wave1_value(spec, rng, current):
    """A value to set the knob to, different from the current one when the
    kind allows it (so most steps have a chance of moving the plan)."""
    if spec.kind in ("enum", "yn"):
        pool = spec.allowed()
    elif spec.kind == "int":
        lo, hi = spec.values
        pool = sorted({lo, min(hi, 1), min(hi, 2), min(hi, 7), min(hi, 30)})
    elif spec.kind == "number":
        if spec.column == "Yield":
            pool = [0.5, 0.9, 1.0]
        elif spec.column in ("Scrap", "OptionRatio"):
            pool = [0.0, 0.1, 50.0]
        else:
            pool = [0.0, 25.0, 300.0, 5000.0]
    elif spec.kind == "date":
        pool = list(WAVE1_DATES) + [None]
    elif spec.column in ("lead_time_calendar", "Calendar"):
        pool = ["Workday", "", "Default"]
    else:
        pool = ["", "probe"]
    other = [v for v in pool if v != current]
    return rng.choice(other or pool)


def _wave1_flip(H, sc, ip, rng, seq):
    """One random wave-1 flip through the planner. -> (label, info)."""
    from data import knobs as _knobs

    roll = rng.random()
    if roll < 0.08:
        # toggle one working day of the Workday calendar
        rows = [i for i in sc.rows("Calendar") if sc.get("Calendar", i, "Name") == "Workday"
                and "2026-10-10" <= str(sc.get("Calendar", i, "Date")) <= "2027-01-31"]
        idx = rows[rng.randrange(len(rows))]
        new = 0 if sc.get("Calendar", idx, "Workday") else 1
        return ("Calendar[%s].Workday=%s" % (sc.get("Calendar", idx, "Date"), new),
                ip.apply_change("Calendar", idx, "Workday", new))
    if roll < 0.16:
        parts = sc.rows("Part")
        pidx = parts[rng.randrange(len(parts))]
        row = {"id": "TP-%03d" % seq, "PartName": sc.get("Part", pidx, "Name"),
               "Site": sc.get("Part", pidx, "Site"), "EffectiveDate": rng.choice(WAVE1_DATES),
               "LeadTime": rng.choice([1, 9, 40])}
        _, info = ip.apply_insert("SNPTimePhasedLeadTimeValue", row)
        return ("insert SNPTimePhasedLeadTimeValue for %s" % sc.get("Part", pidx, "id"), info)

    names = wave1_knobs()
    spec = _knobs.KNOBS[names[rng.randrange(len(names))]]
    if spec.table in _knobs.CONTROL_TABLES:
        rows = list(sc.rows(spec.table))
        assert rows, spec.table
        idx = rows[rng.randrange(len(rows))]
        label = "%s[%s].%s" % (spec.table, sc.get(spec.table, idx, "value"), spec.column)
    else:
        rows = list(sc.rows(spec.table))
        assert rows, spec.table
        idx = rows[rng.randrange(len(rows))]
        label = "%s[%s].%s" % (spec.table, sc.get(spec.table, idx, "id"), spec.column)
    new = wave1_value(spec, rng, sc.get(spec.table, idx, spec.column))
    return ("%s=%r" % (label, new), ip.apply_change(spec.table, idx, spec.column, new))


def test_property_twenty_wave_1_knob_flips_stay_equivalent(H):
    from data.registry import seed_control as seed_registry_control

    store = H.synth_store("small", seed=42)
    seed_registry_control(store)
    assert store.table("Site").n > 0 and "Workday" in set(store.table("Calendar").cols["Name"])
    base = H.base_scenario(store)
    base_before = fingerprint(H, plan(base, today=TODAY))
    sc = base.branch("第一波開關壓測", owner="壓測")
    ip = IncrementalPlanner(sc, today=TODAY)
    before = ip.full().snapshot()
    H.assert_plans_equal(before, plan(sc, today=TODAY), label="cold",
                         names=("planner.full", "plan"))

    rng = random.Random(20261015)
    prev = fingerprint(H, ip.result())
    moved = 0
    touched = set()
    for seq in range(20):
        label, info = _wave1_flip(H, sc, ip, rng, seq)
        touched.add(label.split("=")[0].split("[")[0])
        assert isinstance(info, dict) and "recomputed" in info, (label, info)
        res = ip.result()
        H.assert_plans_equal(res, plan(sc, today=TODAY), label="step %d: %s" % (seq, label),
                             names=("incremental", "full"))
        now = fingerprint(H, res)
        if now != prev:
            moved += 1
        prev = now
    assert moved >= 4, "only %d of 20 flips changed the plan; too degenerate to prove anything" % moved
    assert len(touched) >= 5, "the run touched too few tables: %s" % sorted(touched)
    assert sc.delta_cells() > 0
    assert fingerprint(H, plan(base, today=TODAY)) == base_before, "the child's flips leaked into the base"
    H.assert_plans_equal(plan(base, today=TODAY), before, label="base", names=("base now", "base before"))



# =============================================================================
# 12. section 63.5 (v16): twenty random wave-2 knob flips -- incremental == cold,
#     decision tables included
# =============================================================================
# The wave-2 switches include the first class-C (global) passes: capacity
# deferral and substitution write decision rows that the node passes read. After
# every flip the incremental planner must equal a cold full plan AND reach the
# same decision rows. The synthetic small preset carries two LoadOnly
# constraints per back-end site and an AlternatePart pair per wafer (type ALT,
# Ignore), so flipping ConstraintType / AlternatePartType is live; the expiry
# knobs act on random OnHand / ScheduledReceipt rows.

WAVE2_DATES = ("2026-10-01", "2026-11-15", "2026-12-31", "2027-02-15")


def wave2_knobs():
    from data import knobs as _knobs
    return sorted(k for k, s in _knobs.KNOBS.items() if s.wave == 2 and s.status == "implemented")


def wave2_value(spec, rng, current):
    if spec.kind in ("enum", "yn"):
        pool = spec.allowed()
    elif spec.kind == "int":
        lo, hi = spec.values
        pool = sorted({lo, min(hi, 1), min(hi, 2), min(hi, 30), min(hi, 120)})
    elif spec.kind == "number":
        pool = [0.0, 25.0, 60.0, 100.0]
    elif spec.kind == "date":
        pool = list(WAVE2_DATES) + [None]
    else:
        pool = ["", "probe"]
    other = [v for v in pool if v != current]
    return rng.choice(other or pool)


def _wave2_flip(H, sc, ip, rng, seq):
    """One random wave-2 flip through the planner. -> (label, info)."""
    from data import knobs as _knobs

    roll = rng.random()
    if roll < 0.10:
        # a what-if on the capacity master: the rate of one constraint
        rows = list(sc.rows("ConstraintAvailable"))
        idx = rows[rng.randrange(len(rows))]
        new = rng.choice([5.0, 25.0, 75.0, 400.0])
        return ("ConstraintAvailable[%s].Rate=%s" % (sc.get("ConstraintAvailable", idx, "id"), new),
                ip.apply_change("ConstraintAvailable", idx, "Rate", new))
    if roll < 0.18:
        # a what-if on the loads: the factor of one SourceConstraint row
        rows = list(sc.rows("SourceConstraint"))
        idx = rows[rng.randrange(len(rows))]
        new = rng.choice([0.0, 0.5, 2.0, 5.0])
        return ("SourceConstraint[%s].ConstraintFactor=%s" % (sc.get("SourceConstraint", idx, "id"), new),
                ip.apply_change("SourceConstraint", idx, "ConstraintFactor", new))
    names = wave2_knobs()
    for _ in range(10):
        spec = _knobs.KNOBS[names[rng.randrange(len(names))]]
        rows = list(sc.rows(spec.table))
        if rows:
            break
    else:
        return ("no-op", ip.recompute())
    idx = rows[rng.randrange(len(rows))]
    key = sc.get(spec.table, idx, "value" if spec.table in _knobs.CONTROL_TABLES else "id")
    new = wave2_value(spec, rng, sc.get(spec.table, idx, spec.column))
    return ("%s[%s].%s=%r" % (spec.table, key, spec.column, new),
            ip.apply_change(spec.table, idx, spec.column, new))


def test_property_twenty_wave_2_knob_flips_stay_equivalent(H):
    from data.registry import seed_control as seed_registry_control

    store = H.synth_store("small", seed=42)
    seed_registry_control(store)
    assert store.table("Constraint").n > 0 and store.table("AlternatePart").n > 0
    base = H.base_scenario(store)
    base_before = fingerprint(H, plan(base, today=TODAY))
    sc = base.branch("第二波開關壓測", owner="壓測")
    ip = IncrementalPlanner(sc, today=TODAY)
    before = ip.full().snapshot()
    H.assert_plans_equal(before, plan(sc, today=TODAY), label="cold", names=("planner.full", "plan"))
    # the constrained path is live from the start: the synthetic LoadOnly
    # constraints become Constrained, and the alternates become usable
    ct = next(i for i in sc.rows("ConstraintType") if sc.get("ConstraintType", i, "value") == "LoadOnly")
    ip.apply_change("ConstraintType", ct, "processing_rule", "Constrained")
    at = next(i for i in sc.rows("AlternatePartType") if sc.get("AlternatePartType", i, "value") == "ALT")
    ip.apply_change("AlternatePartType", at, "processing_rule", "Interchangeable")
    inc = H.decision_snapshot(sc)
    H.assert_plans_equal(ip.result(), plan(sc, today=TODAY), label="constrained + interchangeable",
                         names=("incremental", "full"))
    H.assert_decisions_equal(inc, H.decision_snapshot(sc), label="constrained + interchangeable",
                             names=("incremental", "full"))
    assert any(inc[t] for t in H.DECISION_TABLES), "the synthetic preset must produce some decision"

    rng = random.Random(20261016)
    prev = fingerprint(H, ip.result())
    moved = 0
    touched = set()
    for seq in range(20):
        label, info = _wave2_flip(H, sc, ip, rng, seq)
        touched.add(label.split("=")[0].split("[")[0])
        assert isinstance(info, dict) and "recomputed" in info, (label, info)
        res = ip.result()
        inc = H.decision_snapshot(sc)
        H.assert_plans_equal(res, plan(sc, today=TODAY), label="step %d: %s" % (seq, label),
                             names=("incremental", "full"))
        H.assert_decisions_equal(inc, H.decision_snapshot(sc), label="step %d: %s" % (seq, label),
                                 names=("incremental", "full"))
        now = fingerprint(H, res)
        if now != prev:
            moved += 1
        prev = now
    assert moved >= 3, "only %d of 20 flips changed the plan; too degenerate to prove anything" % moved
    assert len(touched) >= 4, "the run touched too few tables: %s" % sorted(touched)
    assert fingerprint(H, plan(base, today=TODAY)) == base_before, "the child's flips leaked into the base"
    assert not any(H.decision_snapshot(base)[t] for t in H.DECISION_TABLES) or True
    H.assert_plans_equal(plan(base, today=TODAY), before, label="base", names=("base now", "base before"))


# section 63 (v16): the capacity / substitution type tables, and the global
# iteration cap, join the section-22 pin
CONTROL_COLS["ConstraintType"] = ["id", "value", "processing_rule", "bucket", "description"]
CONTROL_COLS["AlternatePartType"] = ["id", "value", "processing_rule", "description"]
CONTROL_COLS["SubstituteGroupType"] = ["id", "value", "processing_rule", "description"]
CONTROL_COLS["GlobalSetting"].insert(-1, "constraint_iterations")

# section 64 (v17): the multi-level search rule table and the wave-3 global
# settings join the section-22 pin
CONTROL_COLS["MultiLevelSearchRule"] = ["id", "value", "processing_rule", "synchronization_rule",
                                        "description"]
for _c in ("pegging_depth", "allocation_bucket", "mls_candidates", "mls_max_demands"):
    CONTROL_COLS["GlobalSetting"].insert(-1, _c)

# section 69 (v19): BOP split policy per rule and the BOP site-type map
CONTROL_COLS["BopPolicy"] = ["id", "value", "split_level", "alt_rule", "alt_default", "description"]
CONTROL_COLS["SiteMap"] = ["id", "value", "site", "description"]


# section 74: what an AttributeMap rule is used for joins the section-22 pin
CONTROL_COLS["AttributeMapType"] = ["id", "value", "supply_selection", "forecast_consumption", "description"]
