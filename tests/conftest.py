# -*- coding: utf-8 -*-
"""Shared fixtures and helpers for the DeltaSim acceptance suite.

Everything the test modules need is exposed through the session-scoped ``H``
fixture (a SimpleNamespace), so the tests never have to ``import conftest``
directly -- that keeps working whether or not ``tests/`` ends up being a
package.

This file only knows CONTRACTS.md. It never reaches into engine internals.
"""

import os
import sys
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

# --- project root on sys.path -------------------------------------------------
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


# --- schema -------------------------------------------------------------------
# Mirror of CONTRACTS.md section 1. Used as a fallback so the store/scenario
# tests do not depend on data/schema.py existing yet.
FALLBACK_SCHEMA = {
    "Part": ["id", "part", "site", "type", "lead_time", "yield", "min_qty",
             "multiple_qty", "safety_stock", "onhand", "uom", "family"],
    "PartSource": ["id", "part", "site", "source_type", "source_site",
                   "lead_time", "yield", "priority"],
    "BillOfMaterial": ["id", "parent", "parent_site", "component", "component_site",
            "qty_per", "bom_type", "option_ratio", "scrap"],
    "IndependentDemand": ["id", "part", "site", "qty", "due_date", "priority",
               "demand_type", "customer"],
    "ScheduledReceipt": ["id", "part", "site", "qty", "due_date", "supply_type"],
    "Calendar": ["id", "date", "workday"],
}


def get_schema():
    """Prefer data/schema.py's SCHEMA, fall back to the contract text."""
    try:
        from data.schema import SCHEMA  # noqa: WPS433
        return {k: list(v) for k, v in SCHEMA.items()}
    except Exception:
        return {k: list(v) for k, v in FALLBACK_SCHEMA.items()}


# --- date helpers -------------------------------------------------------------
def iso_to_date(iso):
    y, m, d = (int(x) for x in str(iso).split("-"))
    return date(y, m, d)


def shift(iso, days):
    """ISO date string shifted by ``days`` calendar days."""
    return (iso_to_date(iso) + timedelta(days=int(days))).isoformat()


def days_between(a, b):
    """(b - a) in calendar days."""
    return (iso_to_date(b) - iso_to_date(a)).days


# --- store / row builders -----------------------------------------------------
def new_store(schema=None):
    """Empty Store with every schema table created."""
    from core.store import Store

    store = Store()
    for name, cols in (schema or get_schema()).items():
        if name not in getattr(store, "tables", {}):
            store.add_table(name, cols)
    return store


def mk_part(part, site="F1", yld=1.0, **kw):
    row = {
        "id": "%s@%s" % (part, site),
        "part": part,
        "site": site,
        "type": "Buy",
        "lead_time": 0,
        "yield": yld,
        "min_qty": 0.0,
        "multiple_qty": 0.0,
        "safety_stock": 0.0,
        "onhand": 0.0,
        "uom": "EA",
        "family": "GEN",
    }
    row.update(kw)
    return row


def mk_bom(bid, parent, component, parent_site="F1", component_site="F1",
           qty_per=1.0, bom_type="Normal", option_ratio=100.0, scrap=0.0):
    return {
        "id": bid,
        "parent": parent,
        "parent_site": parent_site,
        "component": component,
        "component_site": component_site,
        "qty_per": qty_per,
        "bom_type": bom_type,
        "option_ratio": option_ratio,
        "scrap": scrap,
    }


def mk_demand(did, part, qty, due_date, site="F1", priority=1,
              demand_type="Forecast", customer="C1"):
    return {
        "id": did,
        "part": part,
        "site": site,
        "qty": qty,
        "due_date": due_date,
        "priority": priority,
        "demand_type": demand_type,
        "customer": customer,
    }


def mk_supply(sup_id, part, qty, due_date, site="F1", supply_type="PO"):
    return {
        "id": sup_id,
        "part": part,
        "site": site,
        "qty": qty,
        "due_date": due_date,
        "supply_type": supply_type,
    }


def mk_source(ps_id, part, source_type, site="F1", source_site="",
              lead_time=0, yld=1.0, priority=1):
    return {
        "id": ps_id,
        "part": part,
        "site": site,
        "source_type": source_type,
        "source_site": source_site,
        "lead_time": lead_time,
        "yield": yld,
        "priority": priority,
    }


def build_store(parts=(), boms=(), demands=(), supplies=(), sources=(),
                calendar=(), forecast=(), product_map=()):
    """Hand-made Store from plain row dicts.

    The mk_* builders above speak the tests' compact vocabulary (part / qty /
    lead_time); this is the one place that translates it into the vendor Data
    Spec shape the engine reads. A part with no explicit source row also gets
    an implicit PartSource, because lead time, yield and lot sizing live there
    in the spec rather than on Part.
    """
    store = new_store()
    t_part, t_src = store.table("Part"), store.table("PartSource")
    t_bom, t_oh = store.table("BillOfMaterial"), store.table("OnHand")
    t_id, t_fc = store.table("IndependentDemand"), store.table("ForecastDetail")
    t_sr, t_cal = store.table("ScheduledReceipt"), store.table("Calendar")
    t_pm = store.table("ProductToEDPart")

    explicit = {(r.get("part"), r.get("site")) for r in sources}
    lot = {}
    n_oh = 0
    for r in parts:
        node = r.get("id") or "%s@%s" % (r["part"], r["site"])
        lot[(r["part"], r["site"])] = (r.get("min_qty", 0.0),
                                       r.get("multiple_qty", 0.0))
        t_part.append({
            "id": node, "Name": r["part"], "Site": r["site"],
            "Description": r.get("description", r["part"]),
            "Type": r.get("type", "Buy"), "UnitOfMeasure": r.get("uom", "EA"),
            "ProductFamily": r.get("family", "GEN"), "ProductGroup1": None,
            "TM6": None, "StageSegmentL1": None,
            "GrossDiePerWafer": None, "AdjustedGrossDiePerWafer": None,
            "SafetyStock": r.get("safety_stock", 0.0),
        })
        if r.get("onhand"):
            n_oh += 1
            t_oh.append({"id": "OH%05d" % n_oh, "PartName": r["part"],
                         "Site": r["site"], "Type": "Available",
                         "Location": "MAIN", "Quantity": r["onhand"],
                         "ExpiryDate": None})
        if (r["part"], r["site"]) not in explicit:
            t_src.append({
                "id": "AUTO-%s" % node, "PartName": r["part"], "Site": r["site"],
                "SupplierId": "INTERNAL", "SourceId": "AUTO-%s" % node,
                "Type": r.get("type", "Buy"),
                "TransferPartName": None, "TransferPartSite": None,
                "Priority": 1, "FixedLeadTime": r.get("lead_time", 0),
                "DockToStockLeadTime": 0,
                "MinimumQty": r.get("min_qty", 0.0),
                "MultipleQty": r.get("multiple_qty", 0.0),
                "Yield": r.get("yield", 1.0), "OrderPolicy": "LotForLot",
                "EffectiveInDate": None, "EffectiveOutDate": None,
            })

    for r in sources:
        transfer = r.get("source_type") == "Transfer"
        mn, mu = lot.get((r["part"], r["site"]), (0.0, 0.0))
        primary = r.get("priority", 1) == 1
        t_src.append({
            "id": r["id"], "PartName": r["part"], "Site": r["site"],
            "SupplierId": "XFER" if transfer else "INTERNAL",
            "SourceId": r["id"], "Type": r.get("source_type"),
            "TransferPartName": r["part"] if transfer else None,
            "TransferPartSite": (r.get("source_site") or None) if transfer else None,
            "Priority": r.get("priority", 1),
            "FixedLeadTime": r.get("lead_time", 0), "DockToStockLeadTime": 0,
            "MinimumQty": mn if primary else 0.0,
            "MultipleQty": mu if primary else 0.0,
            "Yield": r.get("yield", 1.0), "OrderPolicy": "LotForLot",
            "EffectiveInDate": None, "EffectiveOutDate": None,
        })

    for r in boms:
        t_bom.append({
            "id": r["id"], "AssemblyName": r["parent"],
            "AssemblySiteValue": r["parent_site"],
            "ComponentName": r["component"],
            "ComponentSiteValue": r["component_site"],
            "QuantityPer": r["qty_per"], "Scrap": r.get("scrap", 0.0),
            "Type": r.get("bom_type", "Normal"),
            "OptionRatio": r.get("option_ratio"), "Alternate": "Primary",
            "EffectiveInDate": None, "EffectiveOutDate": None,
        })

    # Hand-made demand rows are demands *on a node* whatever their type label,
    # so they all land in IndependentDemand. A test that wants a ceiling builds
    # ForecastDetail rows explicitly through the `forecast=` argument.
    for r in demands:
        t_id.append({
            "id": r["id"], "Id": r["id"], "Line": "1", "Site": r["site"],
            "PartName": r["part"], "Customer": r.get("customer"),
            "OrderType": r.get("demand_type", "Order"),
            "OrderPriority": r.get("priority", 1),
            "DueDate": r["due_date"], "RequestDate": r["due_date"],
            "Quantity": r["qty"], "Status": "Open",
        })

    for r in supplies:
        t_sr.append({
            "id": r["id"], "Id": r["id"], "Line": "1", "Site": r["site"],
            "Type": r.get("supply_type", "PO"), "PartName": r["part"],
            "Status": "Open", "Supplier": "INTERNAL",
            "StartDate": r["due_date"], "DueDate": r["due_date"],
            "Quantity": r["qty"],
        })

    for r in forecast:
        t_fc.append(dict(r))
    for r in product_map:
        t_pm.append(dict(r))
    for r in calendar:
        t_cal.append({"id": r.get("id", r.get("date")), "Name": "Default",
                      "Date": r.get("date"), "Workday": r.get("workday", 1)})
    return store


# --- logical parameter access -------------------------------------------------
# Lead time, yield and lot sizing moved to PartSource and on-hand moved to its
# own table, so a test that wants "this part's lead time" has to be told where
# it actually lives. These two helpers do that lookup once instead of every
# test knowing the spec's layout.
_PARAM_ON_SOURCE = {"lead_time": "FixedLeadTime", "yield": "Yield",
                    "min_qty": "MinimumQty", "multiple_qty": "MultipleQty"}


def param_cell(sc, part_idx, logical):
    """(table, idx, column) for a logical part parameter."""
    node = sc.get("Part", part_idx, "id")
    if logical in _PARAM_ON_SOURCE:
        best, best_pr = None, None
        for i in sc.rows("PartSource"):
            k = "%s@%s" % (sc.get("PartSource", i, "PartName"),
                           sc.get("PartSource", i, "Site"))
            if k != node:
                continue
            pr = sc.get("PartSource", i, "Priority") or 1
            if best is None or pr < best_pr:
                best, best_pr = i, pr
        if best is None:
            raise AssertionError("no PartSource for %s" % node)
        return "PartSource", best, _PARAM_ON_SOURCE[logical]
    if logical == "onhand":
        for i in sc.rows("OnHand"):
            k = "%s@%s" % (sc.get("OnHand", i, "PartName"),
                           sc.get("OnHand", i, "Site"))
            if k == node:
                return "OnHand", i, "Quantity"
        part, _, site = node.partition("@")
        idx = sc.insert("OnHand", {"id": "OH-%s" % node, "PartName": part,
                                   "Site": site, "Type": "Available",
                                   "Location": "MAIN", "Quantity": 0.0,
                                   "ExpiryDate": None})
        return "OnHand", idx, "Quantity"
    raise AssertionError("unknown logical parameter %r" % logical)


def get_param(sc, part_idx, logical):
    table, idx, col = param_cell(sc, part_idx, logical)
    return sc.get(table, idx, col)


def set_param(sc, part_idx, logical, value):
    table, idx, col = param_cell(sc, part_idx, logical)
    sc.set(table, idx, col, value)
    return table, idx, col


def apply_param(ip, part_idx, logical, value):
    """Same, but routed through IncrementalPlanner.apply_change."""
    table, idx, col = param_cell(ip.sc, part_idx, logical)
    return ip.apply_change(table, idx, col, value)


# --- scenario construction ----------------------------------------------------
def base_scenario(store, name="Enterprise Data"):
    """Build the base ("s0") Scenario.

    CONTRACTS.md pins the attributes and methods of Scenario but not its
    constructor signature, so try the plausible spellings and verify the
    result really wraps ``store``.
    """
    from core.scenario import Scenario

    attempts = []
    factory = getattr(Scenario, "base", None)
    if callable(factory):
        attempts.append(("Scenario.base(store)", lambda: factory(store)))
    attempts += [
        ("Scenario(store)", lambda: Scenario(store)),
        ("Scenario(store, 's0', name)", lambda: Scenario(store, "s0", name)),
        ("Scenario(store, 's0', name, None)",
         lambda: Scenario(store, "s0", name, None)),
        ("Scenario(store=..., sid=..., name=..., parent=None)",
         lambda: Scenario(store=store, sid="s0", name=name, parent=None)),
        ("Scenario(sid=..., name=..., parent=None, store=...)",
         lambda: Scenario(sid="s0", name=name, parent=None, store=store)),
    ]
    problems = []
    for label, fn in attempts:
        try:
            sc = fn()
        except Exception as exc:  # noqa: BLE001 - probing a signature
            problems.append("%s -> %r" % (label, exc))
            continue
        if getattr(sc, "store", None) is store and getattr(sc, "parent", None) is None:
            return sc
        problems.append("%s -> built but store/parent not wired" % label)
    raise AssertionError(
        "cannot construct a base Scenario per CONTRACTS.md; tried:\n  "
        + "\n  ".join(problems)
    )


def build_scn(**kw):
    """(store, base_scenario) from hand-made rows."""
    store = build_store(**kw)
    return store, base_scenario(store)


def graph_of(sc):
    from core.graph import Graph

    return Graph.build(sc)


def leaf_nodes(sc):
    """Nodes with no downstream (supply-side) edges."""
    g = graph_of(sc)
    return [n for n in g.nodes if not (g.edges_down.get(n) or [])]


def idx_by_id(store, table, key):
    """Base-layer row index for a primary key, or None."""
    return store.table(table).idx_of(key)


def node_of_part_row(sc, idx):
    return "%s@%s" % (sc.get("Part", idx, "Name"), sc.get("Part", idx, "Site"))


def node_of_demand_row(sc, idx):
    return "%s@%s" % (sc.get("IndependentDemand", idx, "PartName"), sc.get("IndependentDemand", idx, "Site"))


def node_of_bom_parent(sc, idx):
    return "%s@%s" % (sc.get("BillOfMaterial", idx, "AssemblyName"),
                      sc.get("BillOfMaterial", idx, "AssemblySiteValue"))


def find_row(sc, table, col, value):
    """First row index in ``sc`` whose ``col`` equals ``value``."""
    for idx in sc.rows(table):
        if sc.get(table, idx, col) == value:
            return idx
    return None


# --- synthetic data -----------------------------------------------------------
def synth_store(preset="small", seed=42):
    """Store populated by data/synth.py (tolerant about who creates tables)."""
    from core.store import Store
    from data.synth import generate

    store = Store()
    try:
        generate(store, preset, seed)
    except Exception:
        store = new_store()
        generate(store, preset, seed)
    assert store.table_names(), "synth.generate produced no tables"
    assert store.table("Part").n > 0, "synth.generate produced no parts"
    return store


# --- PlanResult comparison ----------------------------------------------------
def _f(x):
    return 0.0 if x is None else float(x)


def _s(x):
    return "" if x is None else str(x)


def event_key(e):
    """Sort/compare key for an event: date / kind / qty / peg."""
    return (_s(e.get("date")), _s(e.get("kind")), round(_f(e.get("qty")), 6),
            _s(e.get("peg")))


def planned_key(p):
    return (_s(p.get("node")), round(_f(p.get("qty")), 6),
            _s(p.get("receipt_date")), _s(p.get("release_date")),
            int(_f(p.get("late_days"))), _s(p.get("peg")))


def norm_events(events):
    return sorted(event_key(e) for e in events)


def norm_planned(planned):
    return sorted(planned_key(p) for p in planned)


def norm_summary(summary):
    out = dict(summary)
    if isinstance(out.get("shortage_nodes"), (list, tuple, set)):
        out["shortage_nodes"] = sorted(str(x) for x in out["shortage_nodes"])
    return out


def assert_plans_equal(a, b, label="", names=("A", "B")):
    """Field-by-field equality of two PlanResults (events sorted first)."""
    tag = ("[%s] " % label) if label else ""
    na, nb = names
    assert a.today == b.today, "%stoday differs: %s=%r %s=%r" % (
        tag, na, a.today, nb, b.today)

    ka, kb = set(a.nodes), set(b.nodes)
    assert ka == kb, "%snode set differs: only in %s=%s / only in %s=%s" % (
        tag, na, sorted(ka - kb)[:8], nb, sorted(kb - ka)[:8])

    for node in sorted(ka):
        ea, eb = norm_events(a.nodes[node].events), norm_events(b.nodes[node].events)
        assert ea == eb, "%sevents differ at %s\n  %s=%s\n  %s=%s" % (
            tag, node, na, ea, nb, eb)
        pa, pb = norm_planned(a.nodes[node].planned), norm_planned(b.nodes[node].planned)
        assert pa == pb, "%splanned differ at %s\n  %s=%s\n  %s=%s" % (
            tag, node, na, pa, nb, pb)

    sa, sb = norm_summary(a.summary()), norm_summary(b.summary())
    assert sa == sb, "%ssummary differs\n  %s=%s\n  %s=%s" % (tag, na, sa, nb, sb)


def planned_of(res, node):
    """Planned orders for a node, sorted by (receipt_date, qty)."""
    assert node in res.nodes, "node %r missing from PlanResult (%s)" % (
        node, sorted(res.nodes))
    return sorted(res.nodes[node].planned,
                  key=lambda p: (_s(p.get("receipt_date")), _f(p.get("qty"))))


def events_of(res, node, kind=None):
    assert node in res.nodes, "node %r missing from PlanResult (%s)" % (
        node, sorted(res.nodes))
    evs = res.nodes[node].events
    if kind is not None:
        evs = [e for e in evs if e.get("kind") == kind]
    return sorted(evs, key=event_key)


def rows_snapshot(sc, store):
    """Row-visibility snapshot across every table, for mutation-freedom checks."""
    return {name: list(sc.rows(name)) for name in sorted(store.table_names())}


def cells_snapshot(sc, store):
    """Full visible cell snapshot across every table."""
    out = {}
    for name in sorted(store.table_names()):
        cols = store.table(name).colnames
        for idx in sc.rows(name):
            for col in cols:
                out[(name, idx, col)] = sc.get(name, idx, col)
    return out


# --- the single public fixture ------------------------------------------------
_HELPERS = SimpleNamespace(
    ROOT=ROOT,
    FALLBACK_SCHEMA=FALLBACK_SCHEMA,
    get_schema=get_schema,
    iso_to_date=iso_to_date,
    shift=shift,
    days_between=days_between,
    new_store=new_store,
    mk_part=mk_part,
    mk_bom=mk_bom,
    mk_demand=mk_demand,
    mk_supply=mk_supply,
    mk_source=mk_source,
    build_store=build_store,
    param_cell=param_cell,
    get_param=get_param,
    set_param=set_param,
    apply_param=apply_param,
    base_scenario=base_scenario,
    build_scn=build_scn,
    graph_of=graph_of,
    leaf_nodes=leaf_nodes,
    idx_by_id=idx_by_id,
    node_of_part_row=node_of_part_row,
    node_of_demand_row=node_of_demand_row,
    node_of_bom_parent=node_of_bom_parent,
    find_row=find_row,
    synth_store=synth_store,
    event_key=event_key,
    planned_key=planned_key,
    norm_events=norm_events,
    norm_planned=norm_planned,
    norm_summary=norm_summary,
    assert_plans_equal=assert_plans_equal,
    planned_of=planned_of,
    events_of=events_of,
    rows_snapshot=rows_snapshot,
    cells_snapshot=cells_snapshot,
)


@pytest.fixture(scope="session")
def H():
    """Namespace of every shared helper (see module docstring)."""
    return _HELPERS


# --- §63 / §64 decisions as data ----------------------------------------------
# The global passes write ConstraintDeferral / SubstitutionDecision (§63) and
# AllocationDecision / MlsDecision (§64) rows into the scenario; a cold plan()
# rewrites them, so a test that compares the incremental planner with a cold
# plan snapshots the rows BEFORE calling plan().
DECISION_TABLES = ("ConstraintDeferral", "SubstitutionDecision", "AllocationDecision", "MlsDecision")


def _dec_key(row):
    return tuple(sorted((k, round(v, 6) if isinstance(v, float) else v) for k, v in row.items()))


def decision_snapshot(sc):
    """{table: sorted list of row tuples} of the scenario's own decision rows."""
    out = {}
    for table in DECISION_TABLES:
        if not sc.has_table(table):
            out[table] = []
            continue
        out[table] = sorted(_dec_key(sc.row_dict(table, i)) for i in sc.rows(table))
    return out


def assert_decisions_equal(a, b, label="", names=("A", "B")):
    """Equality of two decision snapshots (see decision_snapshot)."""
    tag = ("[%s] " % label) if label else ""
    na, nb = names
    for table in DECISION_TABLES:
        ra, rb = a.get(table, []), b.get(table, [])
        assert ra == rb, "%s%s differs\n  %s=%s\n  %s=%s" % (
            tag, table, na, ra[:6], nb, rb[:6])


_HELPERS.DECISION_TABLES = DECISION_TABLES
_HELPERS.decision_snapshot = decision_snapshot
_HELPERS.assert_decisions_equal = assert_decisions_equal


# --- DB edition -----------------------------------------------------------------
# The persist / dbstore / dbfs modules write to MariaDB. The suite runs against
# its own database (dbsim_test) and empties it at the start of every module,
# which is what the file edition's per-module temp directory gave the tests.
import pytest as _pytest  # noqa: E402


@_pytest.fixture(scope="session", autouse=True)
def _dbsim_test_database():
    import dbconn
    dbconn.DATABASE = "dbsim_test"
    dbconn.create_database("dbsim_test")
    yield


@_pytest.fixture(scope="module", autouse=True)
def _dbsim_fresh_module_db(_dbsim_test_database):
    import dbconn
    import dbstore
    import persist
    with dbconn.db() as c:
        dbconn.execute(c, "SET FOREIGN_KEY_CHECKS=0")
        for r in dbconn.query(c, "SHOW TABLES"):
            dbconn.execute(c, "DROP TABLE IF EXISTS `%s`" % list(r.values())[0])
        dbconn.execute(c, "SET FOREIGN_KEY_CHECKS=1")
    persist._ready.clear()
    dbstore._ready.clear()
    import dbplan
    dbplan._ready.clear()
    import dbfs
    dbfs._ready.clear()
    import master
    master._ready.clear()
    yield
