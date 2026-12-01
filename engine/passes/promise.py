"""promise: available-to-promise and capable-to-promise (section 61.1, 64.1).

CTP: branch, insert the order, replan incrementally, answer. The branch
inherits the parent's warm plan cache by reference, so quoting an order costs
one incremental recompute of the affected sub-network rather than a full plan.
The temporary branch is discarded afterwards unless keep=True, which is what
makes this safe to run on every inbound order. ``engine.ctp`` re-exports
``ctp`` and ``clone_planner`` so existing imports keep working.

Section 64.1 adds to the CTP answer ``segments`` -- one (date, qty) per piece
of the quote when Part.IncrementalRule = On (what stock covers at the due
date, what each planned order covers when the chain can deliver it), a single
segment otherwise -- and ``request_late_days`` (lateness against the request
date; equal to late_days unless OrderPriority.TwoDatePlanningRule plans the
quote to an earlier RequestDate).

ATP (``atp`` / ``atp_rows``) reads the plan without changing it: a node's
firm supply -- on hand today and the scheduled receipts, each available from
the date SupplyStatus.AvailableDateLimit allows (CalcStart = its StartDate,
never before today; Now = today; Due = its DueDate) -- is matched to the
node's demand events in date order. PartType.ATPCTPRule = Earliest matches a
demand to the LATEST supply available before it (so the earliest supply stays
uncommitted); Latest matches it to the earliest supply first (FIFO). What no
demand took is the ATP of the supply's date; the cumulative ATP at a date is
what can be promised by then.
"""
from datetime import date, timedelta
from itertools import count
from time import perf_counter

from engine.incremental import IncrementalPlanner
from engine.mrp import TODAY, PlanResult, get_index
from engine.passes.context import EPS, GAP_EXCEPTIONS, KIND_ORDER, Row, num

_ctp_seq = count(1)


def clone_planner(base, sc2):
    """Shallow-copy a planner's caches onto a branch scenario.

    Recompute replaces NodeResult objects and dep entries rather than mutating
    them in place, so copying the outer containers is enough to isolate the
    branch from its parent.
    """
    ip = IncrementalPlanner(sc2, base.today)
    ip.graph = base.graph
    res = PlanResult(today=base.res.today)
    res.nodes = dict(base.res.nodes)
    res.dep = {k: dict(v) for k, v in base.res.dep.items()}
    res.capacity = {k: dict(v) for k, v in base.res.capacity.items()}
    ip.res = res
    ip._out = {k: set(v) for k, v in base._out.items()}
    ip._graph_epoch = sc2.chain_epoch()
    # section 63: the warm plan was computed with the parent's decisions, so
    # the branch starts from the same decision rows (its own copy)
    sc2.copy_decisions_from(base.sc)
    return ip


# --------------------------------------------------------------------------
# ATP (section 64.1)
# --------------------------------------------------------------------------

def _avail_date(sc, idx, today, pctx):
    """The date ScheduledReceipt row ``idx`` counts as available to promise."""
    from engine.policy import resolve

    row = Row(sc, "ScheduledReceipt", idx)
    due = str(sc.get("ScheduledReceipt", idx, "DueDate") or today)[:10]
    limit = resolve("SupplyStatus.AvailableDateLimit", sr_row=row, ctx=pctx)
    if limit == "Now":
        return today
    if limit == "Due":
        return due
    start = sc.get("ScheduledReceipt", idx, "StartDate")
    start = str(start)[:10] if start not in (None, "") else due
    return max(today, min(start, due))


def atp_supplies(sc, res, node, today, pctx=None):
    """[(avail_date, qty, ref, consumed)] of ``node``'s firm supply after the
    node's demand took its share per PartType.ATPCTPRule."""
    from engine.policy import PolicyContext, resolve

    nr = res.nodes.get(node)
    if nr is None:
        return []
    ix = get_index(sc)
    pctx = pctx or PolicyContext(sc, ix)
    pidx = ix.part.get(node)
    rule = "Earliest"
    if pidx is not None:
        rule = resolve("PartType.ATPCTPRule", part_row=Row(sc, "Part", pidx), ctx=pctx)
    supplies = []
    oh = round(getattr(nr, "onhand", 0.0) or 0.0, 6)
    if oh > EPS:
        supplies.append([today, oh, f"OH:{node}", 0.0])
    for e in nr.events:
        if e["kind"] != "receipt" or e["qty"] <= EPS:
            continue
        ref = e.get("ref")
        idx = sc.idx_of("ScheduledReceipt", ref) if (ref and sc.has_table("ScheduledReceipt")) else None
        d = _avail_date(sc, idx, today, pctx) if idx is not None else str(e["date"])[:10]
        if e.get("avail_date"):
            # section 79.1: a rescheduled receipt is available on its resched date
            d = max(d, str(e["avail_date"])[:10])
        supplies.append([d, round(e["qty"], 6), ref or f"receipt:{node}:{e['date']}", 0.0])
    supplies.sort(key=lambda s: (s[0], s[2]))
    demands = [e for e in nr.events if e["kind"] == "demand" and e["qty"] > EPS]
    demands.sort(key=lambda e: (e["date"], KIND_ORDER.get(e["kind"], 1), e.get("ref") or ""))
    for e in demands:
        left = round(e["qty"], 6)
        d = str(e["date"])[:10]
        eligible = [s for s in supplies if s[0] <= d and s[1] - s[3] > EPS]
        if rule == "Latest":
            order = eligible                 # FIFO: the earliest supply first
        else:
            order = list(reversed(eligible))  # the latest supply before the demand first
        for s in order:
            if left <= EPS:
                break
            free = round(s[1] - s[3], 6)
            take = min(free, left)
            s[3] = round(s[3] + take, 6)
            left = round(left - take, 6)
    return [(s[0], s[1], s[2], s[3]) for s in supplies]


def atp_rows(sc, res, node, today=TODAY, pctx=None):
    """ATP table rows of one node: [(date, available, consumed, remaining)]
    with the supplies of one date summed."""
    by_date = {}
    for d, qty, _ref, used in atp_supplies(sc, res, node, today, pctx):
        cur = by_date.setdefault(d, [0.0, 0.0])
        cur[0] = round(cur[0] + qty, 6)
        cur[1] = round(cur[1] + used, 6)
    return [(d, a, c, round(a - c, 6)) for d, (a, c) in sorted(by_date.items())]


def atp(sc, node, qty, date_iso, today=TODAY, res=None, planner=None):
    """{available, by_date, source, feasible, shortfall} for ``qty`` of
    ``node`` wanted by ``date_iso`` -- read off the plan, nothing changes."""
    if res is None:
        if planner is not None:
            res = planner.result()
        else:
            from engine.mrp import plan
            res = plan(sc, today=today)
    if node not in res.nodes:
        raise KeyError(node)
    qty = float(qty)
    date_iso = str(date_iso)[:10]
    supplies = atp_supplies(sc, res, node, today)
    cum = 0.0
    by_date = []
    for d, a, _ref, used in supplies:
        free = round(a - used, 6)
        if free <= EPS:
            continue
        cum = round(cum + free, 6)
        if by_date and by_date[-1]["date"] == d:
            by_date[-1]["qty"] = cum
        else:
            by_date.append({"date": d, "qty": cum})
    available = 0.0
    for b in by_date:
        if b["date"] <= date_iso:
            available = b["qty"]
    source = []
    left = qty
    for d, a, ref, used in supplies:
        if left <= EPS or d > date_iso:
            break
        free = round(a - used, 6)
        if free <= EPS:
            continue
        take = min(free, left)
        source.append({"ref": ref, "date": d, "qty": round(take, 6)})
        left = round(left - take, 6)
    return {"node": node, "qty": qty, "date": date_iso,
            "available": round(available, 6), "by_date": by_date, "source": source,
            "feasible": available + EPS >= qty, "shortfall": round(max(0.0, qty - available), 6)}


# --------------------------------------------------------------------------
# CTP (section 61.1, 64.1)
# --------------------------------------------------------------------------

def _segments(ip, node, did, qty, due_date, late, incremental):
    """The pieces of the quote: one segment unless Part.IncrementalRule = On."""
    due = date.fromisoformat(due_date)
    nr = ip.res.nodes.get(node)
    own = sorted((p for p in (nr.planned if nr else []) if p.get("peg") == did
                  and p.get("exception") not in GAP_EXCEPTIONS),
                 key=lambda p: (p["receipt_date"], p["ref"]))
    if not incremental or not own:
        return [{"date": (due + timedelta(days=late)).isoformat(), "qty": round(qty, 6)}]
    comp_late = 0
    for n, other in ip.res.nodes.items():
        if n == node:
            continue
        for p in other.planned:
            if p.get("peg") == did:
                comp_late = max(comp_late, int(p.get("late_days") or 0))
    order_part = round(min(qty, sum(p["qty"] for p in own)), 6)
    segs = {}
    stock_part = round(qty - order_part, 6)
    if stock_part > EPS:
        segs[due_date] = stock_part
    left = order_part
    for p in own:
        if left <= EPS:
            break
        q = round(min(left, p["qty"]), 6)
        d = (due + timedelta(days=max(int(p.get("late_days") or 0), comp_late))).isoformat()
        segs[d] = round(segs.get(d, 0.0) + q, 6)
        left = round(left - q, 6)
    return [{"date": d, "qty": q} for d, q in sorted(segs.items())]


def ctp(sc, part, site, qty, due_date, today=TODAY, keep=False, base_planner=None, request_date=None,
        forward=False):
    """Quote ``qty`` of part @ site due ``due_date`` on a branch. ``forward``
    (section 79.4) also runs the bottom-up availability pass on the branch's
    plan and returns its answer for the quote as ``ctp`` -- Maestro's CTP
    available date, on-time quantity, pieces and gating part / constraint."""
    t0 = perf_counter()
    node = f"{part}@{site}"
    br = sc.branch(f"ctp-{part}-{site}")

    # Establish the baseline plan BEFORE the quote exists, so that recomputing
    # after the insert actually walks the affected cone. Planning first and
    # inserting afterwards would fold the new demand into the baseline and
    # leave nothing for the cascade to discover.
    if base_planner is not None and base_planner.res is not None:
        ip = clone_planner(base_planner, br)
    else:
        ip = IncrementalPlanner(br, today)
        ip.full()

    did = f"CTP-{next(_ctp_seq):05d}"
    br.insert("IndependentDemand", {
        "id": did, "Id": did, "Line": "1", "Site": site, "PartName": part,
        "Customer": "quote", "OrderType": "Order", "OrderPriority": 1,
        "DueDate": due_date, "RequestDate": request_date or due_date,
        "Quantity": float(qty), "Status": "Quote", "Pool": None,
    })
    # Adding a Demand row changes no nodes or edges, so keep the warm graph
    # instead of letting the epoch bump force a rebuild.
    ip._graph_epoch = br.chain_epoch()
    ip.invalidate({node})
    stats = ip.recompute()

    late = 0
    request_late = 0
    bottlenecks = []
    for n in ip.last_recomputed:
        nr = ip.res.nodes.get(n)
        if not nr:
            continue
        for p in nr.planned:
            if p.get("peg") != did:
                continue
            if p["late_days"] > late:
                late = p["late_days"]
            rl = int(p.get("request_late_days", p["late_days"]) or 0)
            if rl > request_late:
                request_late = rl
            if p["late_days"] > 0:
                bottlenecks.append({"node": n, "late_days": p["late_days"],
                                    "qty": p["qty"]})
    bottlenecks.sort(key=lambda b: (-b["late_days"], -b["qty"]))

    promise = (date.fromisoformat(due_date) + timedelta(days=late)).isoformat()
    # section 64.1: Part.IncrementalRule of the quoted part decides whether the
    # answer is one promise date or a batch per piece
    from engine.policy import PolicyContext, resolve

    ix = get_index(br)
    pidx = ix.part.get(node)
    incremental = False
    if pidx is not None:
        incremental = resolve("Part.IncrementalRule", part_row=Row(br, "Part", pidx),
                              ctx=PolicyContext(br, ix)) == "On"
    segments = _segments(ip, node, did, float(qty), due_date, late, incremental)
    forward_out = None
    if forward:
        from engine import available

        av = available.compute(br, ip.res, today, roots={node})
        t = av.tops.get(did)
        if t is not None:
            forward_out = {k: t.get(k) for k in ("available_date", "on_time_qty", "late_qty", "late_days",
                                                 "gating_part", "gating_node", "gating_reason",
                                                 "gating_constraint", "segments")}
            forward_out["ms"] = av.ms

    sid = None
    if keep:
        br.name = f"CTP {did}"
        sid = br.sid
    else:
        br.discard()

    return {
        "demand_id": did,
        "part": part, "site": site, "qty": float(qty), "due_date": due_date,
        "request_date": request_date or due_date,
        "promise_date": promise,
        "late_days": late,
        "request_late_days": request_late,
        "segments": segments,
        "feasible": late == 0,
        "bottlenecks": bottlenecks[:5],
        "nodes_recomputed": stats.get("recomputed", 0),
        "ms": round((perf_counter() - t0) * 1000, 3),
        "scenario": sid,
        **({"ctp": forward_out} if forward else {}),
    }
