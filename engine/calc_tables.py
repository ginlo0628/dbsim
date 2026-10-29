"""Materialise the plan as queryable tables.

Nothing here is stored. A calculated table is produced from the live PlanResult
on request, which is the whole argument for not persisting it: recomputing is
cheaper than keeping a second copy consistent with the first.
"""
from engine.demand import casd as _casd

# §62.5: PlannedOrder carries the exception ("" / frozen / no_orders /
# max_orders / kanban) and the safety target in force; NodePlan the target per
# bucket. §63: PlannedOrder.constraint names the constraints the order loads,
# NodePlan and Shortage carry the scrapped quantity, CapacityLoad is the
# capacity pass's output. §64: PlannedOrder.pool (section 64.3), ATP (64.1),
# Allocation (64.2), WhereUsedDemand / WhereUsedSupply (64.4).
COLUMNS = {
    "PlannedOrder": ["node", "part", "site", "qty", "receipt_date",
                     "release_date", "late_days", "peg", "ref", "constraint", "pool", "exception",
                     "safety_target"],
    "NodePlan": ["node", "bucket", "demand", "sched_receipt",
                 "planned_receipt", "projected", "safety", "scrap"],
    "CASD": ["node", "product", "ed_part", "site", "month", "ceiling",
             "orders", "consumed", "remaining", "over", "in_casd"],
    "Shortage": ["node", "part", "site", "late_days", "orders", "scrap"],
    "DependentDemand": ["node", "source_node", "date", "qty", "peg", "ref"],
    "CapacityLoad": ["constraint", "site", "bucket", "available", "load", "utilization",
                     "overload"],
    "ATP": ["node", "date", "available", "consumed", "remaining"],
    "Allocation": ["node", "bucket", "demand_ref", "customer", "priority", "requested",
                   "allocated", "short"],
    "WhereUsedDemand": ["top_demand", "node", "supply_ref", "qty", "level"],
    "WhereUsedSupply": ["supply_ref", "node", "top_demand", "qty"],
    # section 74 / 75
    "AttributeAllotment": ["node", "demand_ref", "attr", "supply_ref", "supply_kind", "date", "qty"],
    "MLSActivity": ["demand_ref", "level", "node", "action", "param", "late_days", "chosen"],
}

# NodePlan over every node at large scale is ~100k rows of pure formatting
# work; bucketing is only built for as many nodes as a page could show.
_NODEPLAN_NODE_CAP = 400


def _planned_orders(res, ix=None):
    src = getattr(ix, "src_constraints", None) or {}
    for node in sorted(res.nodes):
        part, _, site = node.partition("@")
        constraint = ",".join(sorted({k for k, _f, _fx in src.get(node, ())}))
        for p in res.nodes[node].planned:
            yield [node, part, site, p["qty"], p["receipt_date"],
                   p["release_date"], p["late_days"], p.get("peg"), p["ref"], constraint,
                   p.get("pool") or "", p.get("exception") or "", p.get("safety_target", 0.0)]


def _node_plan(res, bucket="week"):
    n = 0
    for node in sorted(res.nodes):
        if not res.nodes[node].events:
            continue
        n += 1
        if n > _NODEPLAN_NODE_CAP:
            return
        for r in res.node_table(node, bucket):
            yield [node, r["bucket"], r["demand"], r["sched_receipt"],
                   r["planned_receipt"], r["projected"], r.get("safety", 0.0), r.get("scrap", 0.0)]


def _shortage(res):
    # part/site split out so a dashboard can group late nodes by site (§38)
    for r in res.late_nodes(limit=10_000):
        part, _, site = r["node"].partition("@")
        yield [r["node"], part, site, r["late_days"], r["orders"], r.get("scrap", 0.0)]


def _dependent_demand(res):
    """What each assembly handed down to its components -- the spec calls this
    DependentDemand and, like us, treats it as calculated rather than stored."""
    for target in sorted(res.dep):
        for source, events in sorted(res.dep[target].items()):
            for e in events:
                yield [target, source, e["date"], e["qty"], e.get("peg"), e.get("ref")]


def _capacity_load(res):
    """§63.1: one row per constraint and bucket of ``res.capacity``."""
    for key in sorted(res.capacity):
        name, _, site = key.partition("@")
        for b in sorted(res.capacity[key]):
            c = res.capacity[key][b]
            avail, load = round(c["available"], 6), round(c["load"], 6)
            util = round(load / avail, 4) if avail > 0 else None
            yield [key, site, b, avail, load, util, round(max(0.0, load - avail), 6)]


def _atp(sc, res):
    """§64.1: one row per node and supply date (firm supply, what demand took,
    what is left to promise)."""
    from engine.mrp import get_index
    from engine.passes.promise import atp_rows
    from engine.policy import PolicyContext

    pctx = PolicyContext(sc, get_index(sc))
    for node in sorted(res.nodes):
        nr = res.nodes[node]
        if not nr.events and not (getattr(nr, "onhand", 0.0) or 0.0):
            continue
        for d, a, c, r in atp_rows(sc, res, node, res.today, pctx):
            yield [node, d, a, c, r]


def _allocation(sc, res):
    """§64.2: the AllocationDecision rows with the demand's customer and
    planning priority looked up (through the top demand for dependent demand)."""
    from engine.mrp import get_index
    from engine.passes.context import Row, num
    from engine.policy import PolicyContext, resolve

    if not sc.has_table("AllocationDecision"):
        return
    ix = get_index(sc)
    pctx = PolicyContext(sc, ix)
    pegs = {}
    rows = [sc.row_dict("AllocationDecision", i) for i in sc.rows("AllocationDecision")]
    rows.sort(key=lambda r: (str(r.get("node")), str(r.get("bucket")), str(r.get("demand_ref"))))
    for r in rows:
        node, ref = r.get("node"), r.get("demand_ref")
        if node not in pegs:
            nr = res.nodes.get(node)
            pegs[node] = {e.get("ref"): e.get("peg") for e in (nr.events if nr else [])
                          if e["kind"] in ("demand", "unmet")}
        cust, prio = "", 100
        for key in (ref, pegs[node].get(ref)):
            if not key or not sc.has_table("IndependentDemand"):
                continue
            idx = sc.idx_of("IndependentDemand", key)
            if idx is None:
                continue
            row = Row(sc, "IndependentDemand", idx)
            c = row.get("Customer")
            cust = str(c).strip() if c not in (None, "") else ""
            prio = int(num(resolve("OrderPriority.PlanningPriority", order_row=row, ctx=pctx), 100))
            break
        a, s = round(num(r.get("allocated_qty")), 6), round(num(r.get("short_qty")), 6)
        yield [node, r.get("bucket"), ref, cust, prio, round(a + s, 6), a, s]


def _pegging_depth(sc):
    from engine.mrp import get_index
    from engine.passes.context import num
    from engine.policy import PolicyContext, resolve

    try:
        return max(0, int(num(resolve("GlobalSetting.PeggingDepth", ctx=PolicyContext(sc, get_index(sc))), 0)))
    except (TypeError, ValueError):
        return 0


def _where_used_demand(sc, res):
    depth = _pegging_depth(sc)
    if depth <= 0:
        return
    for top, node, sref, qty, level in sorted(res.where_used(depth)):
        yield [top, node, sref, qty, level]


def _where_used_supply(sc, res):
    depth = _pegging_depth(sc)
    if depth <= 0:
        return
    rows = sorted((sref, node, top, qty) for top, node, sref, qty, _lvl in res.where_used(depth))
    for sref, node, top, qty in rows:
        yield [sref, node, top, qty]


def _attribute_allotment(res):
    """§74: the attribute path's supply-to-demand allotment of every node."""
    for node in sorted(res.nodes):
        for a in getattr(res.nodes[node], "attr_alloc", None) or ():
            yield [a.get("node"), a.get("demand_ref"), a.get("attr"), a.get("supply_ref"),
                   a.get("supply_kind"), a.get("date"), a.get("qty")]


def _mls_activity(sc):
    """§75: the MlsDecision rows' trials (LoggingRule = UnsatisfiedDemand), one
    row per candidate tried, the chosen one flagged."""
    import json

    if not sc.has_table("MlsDecision"):
        return
    rows = [sc.row_dict("MlsDecision", i) for i in sc.rows("MlsDecision")]
    rows.sort(key=lambda r: (str(r.get("demand_ref")), int(r.get("level") or 1), str(r.get("id"))))
    for r in rows:
        raw = r.get("trials")
        if not raw:
            continue
        try:
            trials = json.loads(raw)
        except (TypeError, ValueError):
            continue
        for t in trials:
            yield [r.get("demand_ref"), int(r.get("level") or 1), t.get("node"), t.get("action"),
                   t.get("param") or "", t.get("late_days"),
                   "Y" if (t.get("action") == r.get("action") and (t.get("param") or "") == (r.get("param") or "")
                           and t.get("node") == r.get("node")) else "N"]


def _casd_rows(sc, ix):
    cols = COLUMNS["CASD"]
    for r in _casd(sc, ix):
        yield [r.get(c) for c in cols]


def materialize(sc, ip, name, limit=50, offset=0, q="", sort=None, desc=False):
    """Return (rows, total, columns) for one calculated table.

    Filtering and sorting happen here rather than in the browser because the
    full table can be far larger than any page the UI would render.
    """
    from engine.mrp import get_index

    cols = COLUMNS.get(name)
    if cols is None:
        raise KeyError(name)
    res = ip.result()
    if name == "PlannedOrder":
        rows = list(_planned_orders(res, get_index(sc)))
    elif name == "NodePlan":
        rows = list(_node_plan(res))
    elif name == "Shortage":
        rows = list(_shortage(res))
    elif name == "DependentDemand":
        rows = list(_dependent_demand(res))
    elif name == "CapacityLoad":
        rows = list(_capacity_load(res))
    elif name == "ATP":
        rows = list(_atp(sc, res))
    elif name == "Allocation":
        rows = list(_allocation(sc, res))
    elif name == "WhereUsedDemand":
        rows = list(_where_used_demand(sc, res))
    elif name == "WhereUsedSupply":
        rows = list(_where_used_supply(sc, res))
    elif name == "AttributeAllotment":
        rows = list(_attribute_allotment(res))
    elif name == "MLSActivity":
        rows = list(_mls_activity(sc))
    else:
        rows = list(_casd_rows(sc, get_index(sc)))

    if q:
        needle = q.strip().lower()
        rows = [r for r in rows
                if any(needle in str(v).lower() for v in r if v is not None)]
    if sort in cols:
        k = cols.index(sort)

        def key(r):
            v = r[k]
            return (v is None, v if isinstance(v, (int, float)) else str(v))

        rows.sort(key=key, reverse=bool(desc))

    total = len(rows)
    if limit is None:                      # a whole-table read (chart/KPI aggregation)
        return rows, total, cols
    offset = max(0, int(offset))
    limit = max(1, min(int(limit), 500))
    return rows[offset:offset + limit], total, cols
