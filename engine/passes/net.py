"""net: the day-by-day netting loop (section 61.1, section 62.2, section 63, section 64).

Fills ``out`` (the input events plus the planned receipts and, with expiry,
the scrap events), ``planned`` and ``safety_series`` on the NodeContext. One
day is one period: standard MRP raises at most one planned order per period
(several only when PartSource.MaximumQty or a kanban bin splits it), because
netting per individual event makes order counts explode combinatorially down
a multi-level BOM.

Per day, after its receipts and demands are applied to the projected balance,
the shortfall against the safety target in force is covered:

  * the target is Part.SafetyStock (FixedQuantity) or the demand of the next
    Part.SafetyStockDays days (RangeOfCoverage, x SafetyStockPercent % for
    PercentOfDemand); it is zero before today + lead (DateRule LeadTime) or
    before the first demand (FirstDemand), on nodes without demand in the next
    90 days (SafetyStockRule IfDemand), and always when a SafetyStockRule says
    Ignore;
  * OrderPolicy.DaysSupply > 0 widens the need to the worst shortfall of the
    next N days (OrderPolicy.DaysSupplyRule FromDemand) or of the fixed N-day
    period counted from today that the day falls in (ByPeriod), so one order
    covers them all;
  * OrderGenerationRule = NoOrders raises no order at all and records the gap
    as exception "no_orders" (never exploded, not a supply event) -- before
    any order cap is consulted;
  * the order is lot-sized (minimum / multiple as prepare resolved them) and,
    with MaximumUsage = Use, the lot-sized quantity is split into full pieces
    of MaximumQty rounded down to a MultipleQty, the last piece lot-sized or
    exact per LotSizeLastOrder; with MaximumUsage = Kanban (section 64.6) the
    need is covered in whole bins of PartSource.KanbanBinQty, and receipts plus
    planned orders never exceed KanbanBinQty x KanbanBins -- the part of a
    shortage beyond the cap is recorded as exception "kanban" (not supply);
  * inside the planning time fence (MPS parts, AfterPTF sources) the receipt
    is moved onto the fence date and the row carries exception "frozen";
  * the release date is the receipt offset by the lead time (of the source
    effective on the receipt date when SourceEffectivity = Y, time-phased when
    UseTimePhasedLeadTime = Y, in working days when a calendar applies) plus
    the safety lead time, clamped at today -- the clamp and any fence shift
    are recorded as ``late_days``;
  * section 64.1 two-date planning: an order pegged to a demand dated on its
    RequestDate (the event carries ``due``) records the lateness against the
    request as ``request_late_days`` and against the due date as ``late_days``;
  * GlobalSetting.MaxPlannedOrders caps the rows per node over the horizon;
    once the cap is hit the last row absorbs every later shortfall (exception
    "max_orders", or "swallowed" > 0 on a row that is already frozen).

Section 63.4 (PartType.ExpiryRule = Use): the balance is kept as lot layers
[(expiry, qty)]. Receipts open a layer (ScheduledReceipt.ExpiryDate), demand
eats the earliest-expiring eligible layer first -- eligible = expiry >= day +
Part.MinimumShelfLife or no expiry -- and a layer still on hand on its expiry
date is written off as a ``scrap`` event (a lot already expired when it
arrives on its arrival day); the gap is measured against the eligible
balance, so stock that can no longer serve any demand raises an order.

Section 64.3 (PartType.PoolRule = Net): the node is netted as node#pool
sub-nettings -- every event belongs to a pool (its row's Pool, else
Part.Pool, the default pool, which also holds the dependent demand and the
safety stock); each pool keeps its own balance and lots and raises its own
planned orders (``pool`` on the row); with PoolFlowToCommon = Net a pool's
shortage first draws on the default pool's balance above its target. ``unmet``
events (section 64.2) are carried through untouched.

Section 63.1: ConstraintDeferral rows for this node (written by the capacity
pass) move the named planned orders after netting: release = to_bucket start,
receipt = release + lead, late_days against the original need date. Section
64.5: orders pegged to a demand with an MlsDecision of action release_early
waive their fence and their deferral; with SynchronizationRule =
PlanToAvailableDate a late order of a searched part is dated on its real
available date (release + lead time), late_days unchanged.

Every default reproduces the v13 loop exactly.
"""
import math
from datetime import timedelta

from engine.passes.context import EPS, GAP_EXCEPTIONS, KIND_ORDER, latest_at, num, to_date
from engine.policy import resolve

IF_DEMAND_DAYS = 90      # SafetyStockRule = IfDemand looks this far ahead


def lot_size(need, min_qty, multiple_qty):
    q = max(need, min_qty or 0.0)
    if multiple_qty and multiple_qty > 0:
        q = math.ceil(q / multiple_qty - EPS) * multiple_qty
    return round(q, 6)


def schedule_order(ctx, today_d, receipt_iso, receipt_d, day_d, slt_ok, lead=None):
    """(release date, late days, total lead, clamp) of an order received on
    ``receipt_iso`` for a need on ``day_d``. ``lead`` None = the node's own
    lead time (of the source effective on the receipt date when
    SourceEffectivity = Y); section 74 passes an alternate source's lead."""
    if lead is None:
        # section 62.3: the source of an order is the one effective on its
        # due date (the prepared source when SourceEffectivity = N)
        lead = ctx.source_on(receipt_iso)[1] if ctx.source_eff else ctx.lead
    if ctx.tp_lead:
        v = latest_at(ctx.tp_lead, ctx.offset(receipt_iso, lead))
        if v is not None:
            lead = v
    total = lead + (ctx.safety_lead if slt_ok else 0)
    rel = ctx.offset(receipt_iso, total)
    late = 0
    clamp = 0
    if rel < today_d:
        clamp = (today_d - rel).days
        late = clamp
        rel = today_d
    late += (receipt_d - day_d).days
    return rel, late, total, clamp


def _days(events, pool_of):
    """Group the sorted events by day: [(iso, [events], demand, receipts, delta)].

    ``delta`` is {pool: receipts minus demands} accumulated in event order --
    the very sum v13 applied to the balance, kept bit-for-bit (one pool "")
    so the default path reproduces the golden digests; ``demand`` /
    ``receipts`` serve the coverage and days-supply look-aheads only. Unmet
    events (section 64.2) are records, not quantities."""
    out = []
    i, total = 0, len(events)
    while i < total:
        day = events[i]["date"]
        evs = []
        dem = rec = 0.0
        delta = {}
        while i < total and events[i]["date"] == day:
            ev = events[i]
            evs.append(ev)
            i += 1
            if ev["kind"] == "unmet":
                continue
            p = pool_of(ev)
            if ev["kind"] == "receipt":
                rec += ev["qty"]
                delta[p] = delta.get(p, 0.0) + ev["qty"]
            else:
                dem += ev["qty"]
                delta[p] = delta.get(p, 0.0) - ev["qty"]
        out.append((day, evs, dem, rec, delta))
    return out


def _with_scrap_days(ctx, days, today_iso):
    """Section 63.4: the days a lot expires (never before today) join the day
    list as event-less days so the loop can write the scrap off."""
    have = {d[0] for d in days}
    extra = set()
    for exp, _q in ctx.layers:
        if exp is not None:
            extra.add(max(exp, today_iso))
    for d in days:
        for ev in d[1]:
            # a lot that is already dead when it arrives (section 64 review) is
            # scrapped on its arrival day, which is an event day already
            if ev["kind"] == "receipt" and ev.get("expiry") and ev["expiry"] >= ev["date"]:
                extra.add(max(ev["expiry"], today_iso))
    extra -= have
    if not extra:
        return days
    out = list(days) + [(iso, [], 0.0, 0.0, {}) for iso in extra]
    out.sort(key=lambda d: d[0])
    return out


def _safety_fn(ctx, days, today_d):
    """The safety target per day index (section 62.2 safety stock rules).

    Returns ``(target, pre)``: ``target(k)`` is the target on event day k and
    ``pre`` the step series ``[(from_iso, target)]`` in force on a day BEFORE
    the first event day ("" = from the beginning of time). The substitution
    pass (section 63.2) reads ``pre`` when a borrower's shortage is dated
    before the lender's first event: the lender's excess there is its on hand
    minus THIS target, not minus zero. ``pre`` is exact for the fixed rule;
    for the coverage rules it is the window of the last pre-event day (the
    largest pre-event target, so the excess is never overstated); a date rule
    of LeadTime starts it at today + lead, FirstDemand and IfDemand count the
    borrowed demand as the demand that would switch the target on.
    """
    if ctx.ss_off or not ctx.plan_node:
        return (lambda k: 0.0), []
    fixed = ctx.ss_qty_rule not in ("RangeOfCoverage", "PercentOfDemand")
    if fixed and ctx.ss_rule == "Always" and ctx.ss_date_rule == "Always":
        s = ctx.safety
        return (lambda k: s), [("", s)]       # the v13 constant
    dates = [to_date(d[0]) for d in days]
    # cumulative demand for the coverage window (demand strictly after day k
    # within ss_days days)
    cum = [0.0]
    for d in days:
        cum.append(cum[-1] + d[2])
    n = len(days)
    span = timedelta(days=ctx.ss_days)
    pct = ctx.ss_pct / 100.0

    def pre_target():
        # the target of the day before the first event: fixed = the quantity;
        # coverage = the demand inside (first event - 1 day, + span]
        if fixed:
            return ctx.safety
        if not days:
            return 0.0
        end = dates[0] - timedelta(days=1) + span
        j = 0
        while j < n and dates[j] <= end:
            j += 1
        cov = cum[j]
        if ctx.ss_qty_rule == "PercentOfDemand":
            cov *= pct
        return round(cov, 6)

    if ctx.ss_rule == "IfDemand":
        horizon = today_d + timedelta(days=IF_DEMAND_DAYS)
        if not any(d[2] > EPS and dates[i] <= horizon for i, d in enumerate(days)):
            return (lambda k: 0.0), [("", pre_target())]
    start = None
    if ctx.ss_date_rule == "LeadTime":
        start = today_d + timedelta(days=ctx.lead)
    elif ctx.ss_date_rule == "FirstDemand":
        start = next((dates[i] for i, d in enumerate(days) if d[2] > EPS), None)
        if start is None:
            return (lambda k: 0.0), [("", pre_target())]
    pre = [((start.isoformat() if ctx.ss_date_rule == "LeadTime" else ""), pre_target())]

    def target(k):
        if start is not None and dates[k] < start:
            return 0.0
        if fixed:
            return ctx.safety
        end = dates[k] + span
        j = k + 1
        while j < n and dates[j] <= end:
            j += 1
        cov = cum[j] - cum[k + 1]
        if ctx.ss_qty_rule == "PercentOfDemand":
            cov *= pct
        return round(cov, 6)
    return target, pre


class _Lots:
    """Section 63.4: the lot layers of one node, earliest expiry first (``None``
    = never expires, last). ``unmet`` is demand no eligible layer could serve."""

    __slots__ = ("layers", "unmet", "msl", "dead")

    def __init__(self, layers, msl):
        self.layers = [[e, q] for e, q in layers]
        self.unmet = 0.0
        self.msl = int(msl or 0)
        self.dead = 0.0            # received already expired: scrapped on arrival, serves nothing
        self._sort()

    def _sort(self):
        self.layers.sort(key=lambda l: (l[0] is None, l[0] or ""))

    def eligible(self, exp, day):
        if exp is None:
            return True
        return exp >= (to_date(day) + timedelta(days=self.msl)).isoformat()

    def usable(self, day):
        return round(sum(q for e, q in self.layers if self.eligible(e, day)) - self.unmet, 6)

    def expire(self, day):
        """Write off every layer whose expiry is on or before ``day``."""
        gone = self.dead
        self.dead = 0.0
        keep = []
        for l in self.layers:
            if l[0] is not None and l[0] <= day:
                gone += l[1]
            else:
                keep.append(l)
        self.layers = keep
        return round(gone, 6)

    def receive(self, exp, qty, day=None):
        if qty <= 0:
            return
        if exp is not None and day is not None and exp <= day:
            # section 64 review: dead on arrival -- the lot never serves a
            # demand (not even a backlog) and is written off on its arrival day
            self.dead = round(self.dead + qty, 6)
            return
        cover = min(qty, self.unmet)
        self.unmet = round(self.unmet - cover, 6)
        rest = round(qty - cover, 6)
        if rest > EPS:
            self.layers.append([exp, rest])
            self._sort()

    def consume(self, qty, day):
        left = qty
        for l in self.layers:
            if left <= EPS:
                break
            if l[1] <= EPS or not self.eligible(l[0], day):
                continue
            take = min(l[1], left)
            l[1] = round(l[1] - take, 6)
            left = round(left - take, 6)
        self.layers = [l for l in self.layers if l[1] > EPS]
        if left > EPS:
            self.unmet = round(self.unmet + left, 6)


def run(ctx):
    from engine.passes import attributes

    if attributes.wants_attr_path(ctx):
        # section 74: attribute-based allotment replaces the day sweep
        ev_by_ref = attributes.net(ctx)
        _apply_deferrals(ctx, ctx.planned, ctx.out, ev_by_ref, ctx.mls_release_early)
        return ctx
    node = ctx.node
    today_d = ctx.today_date()
    cap = int(num(resolve("GlobalSetting.MaxPlannedOrders", ctx=ctx), 0))
    pooled = ctx.pool_rule
    dpool = ctx.pool_default if pooled else ""

    def pool_of(ev):
        return (ev.get("pool") or dpool) if pooled else ""

    # section 79.1 (guide 14, "Supply"): a Reschedulable / RecommendOnly receipt
    # does not raise the balance on its due date; it is used -- whole, in due
    # date order -- only where a shortfall appears, before any order is
    # planned, and a receipt no shortfall needs is not supply at all
    flex = [ev for ev in ctx.events if ev.get("kind") == "receipt" and ev.get("resched")]
    events = ([ev for ev in ctx.events if not (ev.get("kind") == "receipt" and ev.get("resched"))]
              if flex else ctx.events)
    flex.sort(key=lambda ev: (str(ev["date"]), str(ev.get("ref") or "")))
    days = _days(events, pool_of)
    # the pools of the node: the default one first (it holds the safety stock
    # and lends to the others), then the rest in a fixed order
    pools = [dpool]
    if pooled:
        seen = {dpool}
        for p in sorted(set(ctx.onhand_pools) | {p for d in days for p in d[4]}):
            if p not in seen:
                seen.add(p)
                pools.append(p)
    lots = None
    if ctx.expiry:
        days = _with_scrap_days(ctx, days, ctx.today)
        if pooled:
            lots = {p: _Lots(ctx.layers_pools.get(p, []), ctx.msl) for p in pools}
        else:
            lots = {"": _Lots(ctx.layers, ctx.msl)}
    target, safety_pre = _safety_fn(ctx, days, today_d)
    out, planned, series = [], [], {}
    if pooled:
        bal = {p: ctx.onhand_pools.get(p, 0.0) for p in pools}
    else:
        bal = {"": ctx.onhand}
    seq = 0
    last_ev = None                 # the out event of the last planned row
    ev_by_ref = {}
    scrap_total = 0.0
    n = len(days)
    # section 64.6 kanban: receipts plus planned orders stay within the bins
    kanban = ctx.kanban_qty > EPS
    kanban_room = None
    if kanban and ctx.kanban_bins > 0:
        receipts_total = sum(d[3] for d in days)
        kanban_room = round(ctx.kanban_qty * ctx.kanban_bins - receipts_total, 6)
    waive = ctx.mls_release_early        # section 64.5 release_early demand refs

    def schedule(receipt_iso, receipt_d, day_d, slt_ok):
        return schedule_order(ctx, today_d, receipt_iso, receipt_d, day_d, slt_ok)

    def pieces(need):
        if kanban:
            # section 64.6: whole bins, as many as the cap still allows
            bins = math.ceil(need / ctx.kanban_qty - EPS)
            if kanban_room is not None:
                bins = max(0, min(bins, math.floor(kanban_room / ctx.kanban_qty + EPS)))
            return [round(ctx.kanban_qty, 6)] * bins
        # review of section 62.2: the lot-sized quantity is what gets split,
        # in full pieces of MaximumQty rounded down to a MultipleQty
        total = lot_size(need, ctx.min_q, ctx.mult_q)
        if ctx.max_q > 0 and total > ctx.max_q + EPS:
            piece = round(ctx.max_q, 6)
            if ctx.mult_q > 0:
                full = math.floor(ctx.max_q / ctx.mult_q + EPS) * ctx.mult_q
                if full > EPS:
                    piece = round(full, 6)
            out_q, rest = [], total
            while rest > piece + EPS:
                out_q.append(piece)
                rest = round(rest - piece, 6)
            last = lot_size(rest, ctx.min_q, ctx.mult_q) if ctx.lot_last else round(rest, 6)
            if last > EPS:
                out_q.append(last)
            return out_q
        return [total]

    def receive(q, p):
        bal[p] = round(bal[p] + q, 6)
        if lots is not None:
            lots[p].receive(None, q)

    def swallow(q, p):
        # the cap is hit: the last row absorbs the shortfall; a frozen row
        # keeps its "frozen" (the column holds one value) and counts the
        # swallow separately
        last = planned[-1]
        last["qty"] = round(last["qty"] + q, 6)
        last["swallowed"] = last.get("swallowed", 0) + 1
        if not last.get("exception"):
            last["exception"] = "max_orders"
        if last_ev is not None:
            last_ev["qty"] = last["qty"]
        receive(q, p)

    def gap_row(day, gap, tgt, peg, exc, p):
        # a shortage no order covers (NoOrders / kanban cap): a record, not supply
        nonlocal seq
        po = f"PO:{node}:{seq}"
        seq += 1
        row = {"node": node, "qty": gap, "receipt_date": day,
               "release_date": day, "late_days": 0, "peg": peg, "ref": po,
               "exception": exc, "safety_target": tgt,
               "need": gap, "need_date": day}
        if pooled:
            row["pool"] = p
        planned.append(row)
        receive(gap, p)

    for k, (day, evs, dem, rec, delta) in enumerate(days):
        day_peg = {p: None for p in pools}
        peg_ev = {p: None for p in pools}    # the demand event the day's order is pegged to
        scrap_ev = None

        def write_off(gone):
            nonlocal scrap_ev, scrap_total
            if gone <= EPS:
                return
            if scrap_ev is None:
                scrap_ev = {"date": day, "kind": "scrap", "qty": 0.0,
                            "ref": f"SCRAP:{node}:{day}", "peg": None}
                out.append(scrap_ev)
            scrap_ev["qty"] = round(scrap_ev["qty"] + gone, 6)
            scrap_total = round(scrap_total + gone, 6)

        if lots is not None:
            for p in pools:
                gone = lots[p].expire(day)
                if gone > EPS:
                    write_off(gone)
                    bal[p] = round(bal[p] - gone, 6)
        for ev in evs:
            out.append(ev)
            if ev["kind"] == "unmet":
                continue                   # section 64.2: a record of allocation, not a quantity
            p = pool_of(ev)
            if ev["kind"] != "receipt":
                if peg_ev[p] is None:
                    peg_ev[p] = ev
                if day_peg[p] is None and ev.get("peg") is not None:
                    day_peg[p] = ev.get("peg")        # v13: the first demand with a peg
                    peg_ev[p] = ev
                if lots is not None:
                    lots[p].consume(ev["qty"], day)
            elif lots is not None:
                lots[p].receive(ev.get("expiry"), ev["qty"], day)
        for p in pools:
            if p in delta:
                bal[p] = round(bal[p] + delta[p], 6)
        if lots is not None:
            # section 64 review: a receipt that arrived already expired is
            # written off on its arrival day (merged into the day's scrap event)
            for p in pools:
                dead = lots[p].expire(day)
                if dead > EPS:
                    write_off(dead)
                    bal[p] = round(bal[p] - dead, 6)
        tgt = target(k)
        series[day] = tgt
        if not ctx.plan_node:
            continue
        day_d = to_date(day)
        for p in pools:
            tgt_p = tgt if p == dpool else 0.0
            gap = tgt_p - (lots[p].usable(day) if lots is not None else bal[p])   # unrounded, as v13 fed lot_size
            if gap <= EPS:
                continue
            if pooled and ctx.pool_flow and p != dpool:
                # section 64.3: the pool draws on the default pool's balance
                # above its safety target before raising an order
                avail = (lots[dpool].usable(day) if lots is not None else bal[dpool]) - tgt
                take = round(min(gap, max(0.0, avail)), 6)
                if take > EPS:
                    bal[dpool] = round(bal[dpool] - take, 6)
                    bal[p] = round(bal[p] + take, 6)
                    if lots is not None:
                        lots[dpool].consume(take, day)
                        lots[p].receive(None, take)
                    gap = gap - take
                    if gap <= EPS:
                        continue
            while gap > EPS and flex:
                f = flex.pop(0)
                rule = f["resched"]
                use = dict(f, date=day, due_date=f["date"],
                           avail_date=day if rule == "Reschedulable" else f["date"])
                out.append(use)
                receive(f["qty"], p)
                ctx.resched.append({"ref": f.get("ref"), "node": node, "rule": rule, "qty": f["qty"],
                                    "due_date": str(f["date"])[:10], "recommended_date": day,
                                    "resched_date": day if rule == "Reschedulable" else str(f["date"])[:10]})
                gap = gap - f["qty"]
            if gap <= EPS:
                continue
            peg = day_peg[p]
            pev = peg_ev[p]
            if ctx.gen_rule == "NoOrders":
                gap_row(day, round(gap, 6), tgt, peg, "no_orders", p)
                last_ev = None
                continue
            if cap > 0 and seq >= cap:
                swallow(round(gap, 6), p)
                continue
            need = gap
            if ctx.days_supply > 0:
                # one order for every shortfall inside the window: cover the
                # worst projected deficit of the window (section 62.2), the
                # window being the next N days (FromDemand) or the rest of the
                # fixed N-day period the day falls in (ByPeriod, section 64.6)
                run_bal = bal[p]
                if ctx.ds_rule == "ByPeriod":
                    m = (day_d - today_d).days // ctx.days_supply
                    end = today_d + timedelta(days=(m + 1) * ctx.days_supply - 1)
                else:
                    end = day_d + timedelta(days=ctx.days_supply)
                j = k + 1
                while j < n and to_date(days[j][0]) <= end:
                    run_bal = round(run_bal + days[j][4].get(p, 0.0), 6)
                    need = max(need, (target(j) if p == dpool else 0.0) - run_bal)
                    j += 1
            waived = bool(waive) and peg in waive
            receipt_d, exc = day_d, ""
            if ctx.fence is not None and day_d < ctx.fence and not waived:
                receipt_d, exc = ctx.fence, "frozen"
            receipt_iso = receipt_d.isoformat()
            slt_ok = pev is None or pev.get("slt", True)
            need_r = round(need, 6)
            due_iso = pev.get("due") if pev is not None else None
            qs = pieces(need)
            covered = 0.0
            for q in qs:
                if cap > 0 and seq >= cap:
                    swallow(q, p)
                    covered = round(covered + q, 6)
                    continue
                rel, late, lead_days, clamp = schedule(receipt_iso, receipt_d, day_d, slt_ok)
                rec_iso = receipt_iso
                if ctx.mls_sync and clamp > 0:
                    # section 64.5 PlanToAvailableDate: dated on the day it can
                    # really arrive; late_days keeps the clamp
                    rec_iso = ctx.advance(rel.isoformat(), lead_days).isoformat()
                po = f"PO:{node}:{seq}"
                seq += 1
                row = {"node": node, "qty": q, "receipt_date": rec_iso,
                       "release_date": rel.isoformat(), "late_days": late,
                       "peg": peg, "ref": po, "exception": exc, "safety_target": tgt,
                       "need": need_r, "need_date": day, "lead_days": lead_days}
                if due_iso:
                    # section 64.1: lateness against the request (target) and
                    # against the due date (limit)
                    row["request_late_days"] = late
                    row["late_days"] = max(0, late - (to_date(due_iso) - day_d).days)
                if pooled:
                    row["pool"] = p
                planned.append(row)
                last_ev = {"date": rec_iso, "kind": "planned", "qty": q, "ref": po, "peg": peg}
                ev_by_ref[po] = last_ev
                out.append(last_ev)
                receive(q, p)
                covered = round(covered + q, 6)
                if kanban_room is not None:
                    kanban_room = round(kanban_room - q, 6)
            if kanban and covered + EPS < need:
                # section 64.6: the bins are exhausted; the rest stays short --
                # unless MaxPlannedOrders is hit, which absorbs it like any
                # other shortfall (the row cap takes precedence over the bins)
                if cap > 0 and seq >= cap and planned:
                    swallow(round(need - covered, 6), p)
                else:
                    gap_row(day, round(need - covered, 6), tgt, peg, "kanban", p)
                    last_ev = None

    for f in flex:
        # never needed: no recommended date, not supply (guide 14)
        ctx.resched.append({"ref": f.get("ref"), "node": node, "rule": f["resched"], "qty": f["qty"],
                            "due_date": str(f["date"])[:10], "recommended_date": None, "resched_date": None})
    _apply_deferrals(ctx, planned, out, ev_by_ref, waive)
    ctx.out = out
    ctx.planned = planned
    ctx.safety_series = series
    ctx.safety_pre = safety_pre
    ctx.scrap = scrap_total
    return ctx


def _apply_deferrals(ctx, planned, out, ev_by_ref, waive):
    """Section 63.1: deferrals decided by the capacity pass for this node move
    the named planned orders (shared by the day sweep and the section 74
    attribute path); ``out`` is re-sorted when anything moved."""
    defs = ctx.ix.deferrals.get(ctx.node) if planned else None
    if defs:
        from engine.passes.global_capacity import deferral_fits

        by_ref = {}
        for r in defs:
            if r.get("to_bucket") and r.get("po_ref"):
                by_ref.setdefault(r["po_ref"], []).append(r)
        moved = False
        for p in planned:
            rows_p = by_ref.get(p["ref"])
            if not rows_p or p.get("exception") in GAP_EXCEPTIONS:
                continue
            if waive and p.get("peg") in waive:
                continue                     # section 64.5: released early, not deferred
            # section 64 review: a row is applied only while it still
            # describes this order (its decision-free release lies inside
            # [from_bucket, to_bucket)); the latest to_bucket of the fitting
            # rows wins
            fits = [str(r["to_bucket"])[:10] for r in rows_p if deferral_fits(r, p)]
            if not fits:
                continue
            tb = max(fits)
            rel_d = to_date(tb)
            if rel_d <= to_date(p["release_date"]):
                continue                     # a deferral never pulls an order in
            rec_d = ctx.advance(tb, p.get("lead_days", 0))
            need_d = to_date(p.get("need_date") or p["receipt_date"])
            p["deferred_from"] = p["release_date"]
            p["release_date"] = rel_d.isoformat()
            p["receipt_date"] = rec_d.isoformat()
            p["late_days"] = max(0, (rec_d - need_d).days)
            ev = ev_by_ref.get(p["ref"])
            if ev is not None:
                ev["date"] = p["receipt_date"]
            moved = True
        if moved:
            out.sort(key=lambda e: (e["date"], KIND_ORDER.get(e["kind"], 1), e.get("ref") or ""))
