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
    # section 78: the bottom-up availability pass (Maestro's CTP after netting)
    "CTPDemand": ["demand", "node", "part", "site", "due", "qty", "priority", "available_date",
                  "on_time_qty", "late_qty", "late_days", "gating_part", "gating_node", "gating_reason",
                  "gating_constraint"],
    "CTPPlannedOrder": ["ref", "node", "part", "site", "qty", "receipt_date", "available_date",
                        "on_time_qty", "late_days", "gating_node", "gating_reason", "gating_constraint"],
    "SupplyDemand": ["node", "supply_ref", "demand_ref", "qty", "available_date", "need_date"],
    # owner-filtered (section 78.3): nothing is computed without an owner
    "WhereConsumedForDemand": ["demand", "level", "node", "supply_ref", "kind", "qty", "need_date",
                               "available_date", "late"],
    "LateSupply": ["demand", "level", "node", "supply_ref", "kind", "qty", "need_date", "available_date"],
    "WhereConsumed": ["supply_ref", "node", "demand", "qty", "level", "need_date", "available_date"],
    # section 79: rescheduled receipts and the constraint capacity the availability pass used
    "RescheduleRecommendation": ["ref", "node", "part", "site", "rule", "qty", "due_date", "recommended_date",
                                 "resched_date"],
    "CTPCapacity": ["constraint", "bucket", "available", "used", "remaining"],
}

# section 78.3: the owner reference of each owner-filtered table (what the
# ``owner`` argument names) -- the guide: "filters go through the owner
# reference so only those records need to be processed"
OWNER = {"WhereConsumedForDemand": "IndependentDemand", "LateSupply": "IndependentDemand",
         "WhereConsumed": "Part@Site"}

# section 78.3: chaining every node's pegging up to every top demand at once
# (WhereUsedDemand / WhereUsedSupply, section 64.4) multiplies with the sharing
# of a real network (0723: 9-10 GB, never finished). Above this many nodes the
# whole-network tables refuse and point at the owner-filtered ones.
FULL_PEG_NODE_LIMIT = 5000


class PeggingTooLarge(ValueError):
    """The whole-network pegging table was asked for on a network too large."""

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


def _guard_full_pegging(res):
    if len(res.nodes) > FULL_PEG_NODE_LIMIT:
        raise PeggingTooLarge(len(res.nodes))


def _where_used_demand(sc, res):
    depth = _pegging_depth(sc)
    if depth <= 0:
        return
    _guard_full_pegging(res)
    for top, node, sref, qty, level in sorted(res.where_used(depth)):
        yield [top, node, sref, qty, level]


def _where_used_supply(sc, res):
    depth = _pegging_depth(sc)
    if depth <= 0:
        return
    _guard_full_pegging(res)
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


def _owners(owner):
    return [o.strip() for o in str(owner or "").split(",") if o.strip()]


def _ctp_demand(sc, res, today):
    from engine import available

    av = available.compute(sc, res, today)
    cols = COLUMNS["CTPDemand"]
    for ref in sorted(av.tops):
        t = av.tops[ref]
        yield [t.get(c) for c in cols]


def _ctp_planned_order(sc, res, today):
    from engine import available

    av = available.compute(sc, res, today)
    for (node, ref), s in sorted(av.supplies.items()):
        if s.kind != "planned":
            continue
        due = str(s.row["receipt_date"])[:10]
        dates = [g.avail for g in s.segs]
        avail = None if (not dates or any(d is None for d in dates)) else max(dates)
        on_time = round(sum(g.qty for g in s.segs if g.avail is not None and g.avail <= due), 6)
        late = None if avail is None else max(0, (available._d(avail) - available._d(due)).days)
        last = max(s.segs, key=lambda g: available._key(g.avail)) if s.segs else None
        gate = last.gate if (last is not None and (avail is None or avail > due)) else None
        part, _, site = node.partition("@")
        yield [ref, node, part, site, s.qty, due, avail, on_time, late,
               gate[0] if gate else None, gate[1] if gate else None,
               gate[2] if (gate and len(gate) > 2) else None]


def _reschedule(res):
    """Section 79.1: every Reschedulable / RecommendOnly receipt -- where the
    netting used it (recommended date) or that nothing needs (both None)."""
    for node in sorted(res.nodes):
        part, _, site = node.partition("@")
        for r in getattr(res.nodes[node], "resched", None) or ():
            yield [r["ref"], node, part, site, r["rule"], r["qty"], r["due_date"], r["recommended_date"],
                   r["resched_date"]]


def _ctp_capacity(sc, res, today):
    """Section 79.2: per Constrained constraint and bucket, the capacity the
    availability pass handed out."""
    from engine import available
    from engine.mrp import get_index
    from engine.passes.global_capacity import available as cap_of

    av = available.compute(sc, res, today)
    ix = get_index(sc)
    rules = getattr(av, "capacity_rules", {}) or {}
    for key in sorted(av.capacity):
        kind = rules.get(key, "week")
        for b in sorted(av.capacity[key]):
            cap = cap_of(ix.cavail.get(key), b, kind)
            used = av.capacity[key][b]
            yield [key, b.isoformat(), cap, used, round(cap - used, 6)]


def _supply_demand(sc, res, today):
    from engine import available

    av = available.compute(sc, res, today)
    for (node, sref), lst in sorted(av.by_supply.items()):
        for a in lst:
            yield [node, sref, a.dref, a.qty, a.avail, a.need]


def _consumed(sc, res, today, owner, late_only=False):
    from engine import available

    refs = _owners(owner)
    if not refs:
        return
    av = available.compute(sc, res, today)
    fn = available.late_supply if late_only else available.consumed_for_demand
    for r in fn(av, refs):
        row = [r["demand"], r["level"], r["node"], r["supply"], r["kind"], r["qty"], r["need_date"],
               r["available_date"]]
        yield row if late_only else row + [r["late"]]


def _where_consumed(sc, res, today, owner):
    from engine import available

    nodes = _owners(owner)
    if not nodes:
        return
    av = available.compute(sc, res, today)
    for node in nodes:
        for r in available.where_consumed(av, node):
            yield [r["supply"], r["node"], r["demand"], r["qty"], r["level"], r["need_date"], r["available_date"]]


def materialize(sc, ip, name, limit=50, offset=0, q="", sort=None, desc=False, owner=""):
    """Return (rows, total, columns) for one calculated table.

    Filtering and sorting happen here rather than in the browser because the
    full table can be far larger than any page the UI would render. Section
    78.3: the owner-filtered tables (``OWNER``) compute only for ``owner`` --
    a comma-separated list of IndependentDemand ids or Part@Site nodes -- and
    are empty without one.
    """
    from engine.mrp import get_index

    cols = COLUMNS.get(name)
    if cols is None:
        raise KeyError(name)
    res = ip.result()
    today = getattr(ip, "today", None) or res.today
    if name == "CTPDemand":
        rows = list(_ctp_demand(sc, res, today))
    elif name == "CTPPlannedOrder":
        rows = list(_ctp_planned_order(sc, res, today))
    elif name == "SupplyDemand":
        rows = list(_supply_demand(sc, res, today))
    elif name == "WhereConsumedForDemand":
        rows = list(_consumed(sc, res, today, owner))
    elif name == "LateSupply":
        rows = list(_consumed(sc, res, today, owner, late_only=True))
    elif name == "WhereConsumed":
        rows = list(_where_consumed(sc, res, today, owner))
    elif name == "RescheduleRecommendation":
        rows = list(_reschedule(res))
    elif name == "CTPCapacity":
        rows = list(_ctp_capacity(sc, res, today))
    elif name == "PlannedOrder":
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
