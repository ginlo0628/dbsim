"""shape: the node's demand and supply events (section 61.1, section 62.1, section 64).

Fills ``events`` (sorted by date, then receipt < planned < demand < unmet,
then ref -- or priority then ref when PartType.CommitLevel = High) and
``casd`` on the NodeContext:

  * IndependentDemand rows -> order events. ``DemandType.ProcessingRule``
    classifies them: Regular rows eat the monthly ceiling when
    ``DemandType.ConsumesCeiling`` and the group's ``orders_consume`` say so
    (``orders``) and stack on top of it otherwise (``plain``); SalesActual rows
    always eat it; SalesForecast rows are not demand at all, their quantity
    joins the month's ceiling; Ignore rows are dropped. ``orders_count=N``
    drops every row. Section 64.1: with OrderPriority.TwoDatePlanningRule =
    UseRequestDate a row whose RequestDate is earlier than its DueDate is dated
    on the RequestDate and carries ``due`` (the limit the net pass measures
    late_days against).
  * ForecastDetail rows whose category has role=demand -> demand events due on
    their Date; ``ForecastCategory.Consumes`` says whether they eat the ceiling
  * the ceiling (role=ceiling forecast, by month, plus SalesForecast rows) is
    consumed by the ``orders`` through engine.demand.consume inside the
    Part's consumption window (Before/AfterForecastInterval, walked per
    PartType.ForecastConsumptionOrder); the remainder stays as forecast demand
    dated on each month's due date, unless the demand time fence
    (PartType.DTFRule + Part.DemandTimeFence) drops it or moves it to the fence
  * ScheduledReceipt rows -> receipt events, filtered by the group's
    ``sr_ignore_types`` / ``fe_types`` and by SupplyType.ProcessingRule /
    SupplyStatus.ProcessingRule = Ignore
  * the dependent demand handed down by the parents is appended as is
  * section 64.3: with PartType.PoolRule = Net the rows' Pool column rides on
    the events (``pool``; blank = the part's default pool, resolved by the
    net pass)
  * section 63.2 / 64.5: substitution decisions (SubstitutionDecision rows and
    MlsDecision rows of action substitute) move demand to the lender
  * section 64.2: AllocationDecision rows cut a demand event to its allocated
    quantity and record the shortfall as an ``unmet`` event (ref and peg kept)
    -- which the net pass neither plans nor explodes

``demand_events`` is shared with ``engine.demand.casd`` so the CASD table and
the plan classify and consume identically.
"""
from datetime import timedelta

from engine.passes.context import EPS, KIND_ORDER, Row, num, to_date
from engine.policy import resolve


def receipt_counts(profile, sr_type):
    """section 60.3: does a ScheduledReceipt of ``sr_type`` count under
    ``profile``? Types in sr_ignore_types never do; FE* types only when
    fe_types is empty or names them."""
    t = str(sr_type or "").strip().lower()
    if t in profile["sr_ignore_types"]:
        return False
    fe = profile["fe_types"]
    if fe and t.startswith("fe") and t not in fe:
        return False
    return True


def receipt_ignored(sc, i, ctx):
    """section 62.3: SupplyType.ProcessingRule / SupplyStatus.ProcessingRule
    = Ignore leaves the ScheduledReceipt row ``i`` out of the supply."""
    row = Row(sc, "ScheduledReceipt", i)
    if resolve("SupplyType.ProcessingRule", sr_row=row, ctx=ctx) == "Ignore":
        return True
    return resolve("SupplyStatus.ProcessingRule", sr_row=row, ctx=ctx) == "Ignore"


def receipt_date(sc, i, ctx):
    """section 70.4: the day ScheduledReceipt row ``i`` arrives. Its DueDate,
    unless SupplyType.LeadTimeRule = Override and the row has a StartDate: then
    StartDate + round(node lead time x SupplyStatus.LeadTimeFactor), so a WIP
    lot's remaining cycle time follows its expedite class (Status) instead of
    the date the feed system wrote."""
    due = sc.get("ScheduledReceipt", i, "DueDate")
    row = Row(sc, "ScheduledReceipt", i)
    if resolve("SupplyType.LeadTimeRule", sr_row=row, ctx=ctx) != "Override":
        return due
    start = sc.get("ScheduledReceipt", i, "StartDate")
    if start in (None, ""):
        return due
    factor = num(resolve("SupplyStatus.LeadTimeFactor", sr_row=row, ctx=ctx), 1.0)
    days = max(0, int(round(num(getattr(ctx, "lead", 0), 0.0) * factor)))
    return (to_date(start) + timedelta(days=days)).isoformat()


def _pool_of(v):
    return str(v).strip() if v not in (None, "") else None


def _tag_attr(ev, rules, sig, ctx):
    """Section 74: a demand carries its signature as ``attr`` only when a
    supply-selection rule restricts it (an unrestricted demand leaves the node
    on the plain netting); with forecast consumption by attribute the part of
    the signature the consumption rules look at rides as ``fcattr``."""
    if not sig:
        return
    if rules.requirement(sig):
        ev["attr"] = sig
    if getattr(ctx, "attr_fc", False):
        f = rules.fc_sig(sig)
        if f:
            ev["fcattr"] = f


def demand_events(sc, ix, node, ctx, part_row=None, meta=True):
    """(ceiling_by_month, orders, plain) of ``node`` under the knobs.

    ``orders`` are the demand events that consume the ceiling, ``plain`` the
    ones that do not; the ceiling is the node's role=ceiling forecast plus the
    SalesForecast rows of IndependentDemand. ``ctx`` is a NodeContext (the
    shape pass) or a PolicyContext (the CASD table). With ``meta`` the events
    carry the planning priority (CommitLevel High), the safety-lead-time
    flag, the two-date limit and the pool the net pass reads.
    """
    orders, plain = [], []
    orders_count = resolve("ProductGroup.OrdersCount", node=node, ctx=ctx)
    orders_consume = resolve("ProductGroup.OrdersConsume", node=node, ctx=ctx)
    ceiling = dict(ix.forecast.get(node) or {})
    commit_high = bool(meta) and resolve("PartType.CommitLevel", part_row=part_row,
                                         node=node, ctx=ctx) == "High"
    pooled = bool(meta) and bool(getattr(ctx, "pool_rule", False))
    # section 74: the demand's attribute signature rides on the event
    rules = getattr(ctx, "attr_rules", None) if meta else None
    for i in (ix.demands.get(node, ()) if orders_count else ()):
        row = Row(sc, "IndependentDemand", i)
        rule = resolve("DemandType.ProcessingRule", order_row=row, ctx=ctx)
        if rule == "Ignore":
            continue
        qty = round(num(sc.get("IndependentDemand", i, "Quantity")), 6)
        due = sc.get("IndependentDemand", i, "DueDate")
        if rule == "SalesForecast":
            m = str(due)[:7]
            ceiling[m] = round(ceiling.get(m, 0.0) + qty, 6)
            continue
        ref = sc.get("IndependentDemand", i, "id")
        ev = {"date": due, "kind": "demand", "qty": qty, "ref": ref, "peg": ref}
        if meta:
            if commit_high:
                ev["prio"] = int(num(resolve("OrderPriority.PlanningPriority", order_row=row,
                                             ctx=ctx), 100))
            if resolve("DemandType.SafetyLeadTimeRule", order_row=row, ctx=ctx) == "Ignore":
                ev["slt"] = False
            # section 64.1: two-date planning -- the request date is the target
            # the order is planned to, the due date the limit late_days counts from
            if resolve("OrderPriority.TwoDatePlanningRule", order_row=row, ctx=ctx) == "UseRequestDate":
                req = resolve("IndependentDemand.RequestDate", order_row=row, ctx=ctx)
                if req not in (None, "") and due not in (None, "") and str(req)[:10] < str(due)[:10]:
                    ev["date"] = str(req)[:10]
                    ev["due"] = str(due)[:10]
            if pooled:
                p = _pool_of(sc.get("IndependentDemand", i, "Pool"))
                if p is not None:
                    ev["pool"] = p
            if rules is not None:
                _tag_attr(ev, rules, rules.sig_of_row(sc, "IndependentDemand", i), ctx)
        if rule == "SalesActual":
            consumes = True
        else:
            consumes = (resolve("DemandType.ConsumesCeiling", order_row=row, ctx=ctx) == "Y"
                        and bool(orders_consume))
        (orders if consumes else plain).append(ev)

    # section 56: demand-role forecast rows are planned like independent demand
    for i in (getattr(ix, "conv", None) or {}).get("demand_rows", {}).get(node, ()):
        fid = sc.get("ForecastDetail", i, "id")
        ev = {"date": sc.get("ForecastDetail", i, "Date"), "kind": "demand",
              "qty": round(num(sc.get("ForecastDetail", i, "Quantity")), 6),
              "ref": f"FD:{fid}", "peg": f"FD:{fid}"}
        if rules is not None:
            _tag_attr(ev, rules, rules.sig_of_row(sc, "ForecastDetail", i), ctx)
        consumes = resolve("ForecastCategory.Consumes",
                           fc_row=Row(sc, "ForecastDetail", i), ctx=ctx) == "Y"
        (orders if consumes else plain).append(ev)
    return ceiling, orders, plain


def _bucket_iso(iso, kind):
    from engine.passes.global_capacity import bucket_start
    return bucket_start(to_date(iso), kind).isoformat()


def _take_from_demand(events, match, left):
    """Reduce the demand events for which ``match(e)`` holds by ``left`` in
    total, in event order (events are replaced by copies: dependent-demand
    events are shared with the parent's result). Returns what could not be
    taken."""
    for j in range(len(events)):
        if left <= EPS:
            break
        e = events[j]
        if e["kind"] != "demand" or not match(e):
            continue
        take = min(left, e["qty"])
        events[j] = dict(e, qty=round(e["qty"] - take, 6))
        left = round(left - take, 6)
    return left


def run(ctx):
    sc, ix, node = ctx.sc, ctx.ix, ctx.node
    events = []

    ceiling, orders, plain = demand_events(sc, ix, node, ctx)
    if ceiling:
        # real orders eat into the monthly ceiling; whatever is left over stays
        # in the plan as remaining forecast, so the month totals max(ceiling, orders)
        if ctx.attr_fc:
            # section 74.4: forecast consumption by attribute signature
            from engine.passes.attributes import consume_by_attr
            ctx.casd, remainder = consume_by_attr(ctx, ctx.attr_rules, ceiling, orders)
        else:
            from engine.demand import consume
            c = consume(ceiling, orders, node, before=ctx.before, after=ctx.after,
                        order=ctx.cons_order)
            ctx.casd = c["rows"]
            remainder = c["events"]
        if ctx.dtf_rule != "Ignore":
            # section 62.1: remaining forecast dated before the demand time
            # fence is dropped (DropForecast) or moved onto the fence (MoveForecast)
            fence = (ctx.today_date() + timedelta(days=int(ctx.dtf_days or 0))).isoformat()
            kept = []
            for e in remainder:
                if str(e["ref"]).startswith("FC:") and e["date"] < fence:
                    if ctx.dtf_rule == "DropForecast":
                        continue
                    e = dict(e, date=fence)
                kept.append(e)
            remainder = kept
        events.extend(remainder)
    else:
        events.extend(orders)
    events.extend(plain)

    prof = ctx.profile
    for i in ix.supplies.get(node, ()):
        if not receipt_counts(prof, sc.get("ScheduledReceipt", i, "Type")):
            continue
        if receipt_ignored(sc, i, ctx):
            continue
        ev = {"date": receipt_date(sc, i, ctx),
              "kind": "receipt",
              "qty": round(num(sc.get("ScheduledReceipt", i, "Quantity")), 6),
              "ref": sc.get("ScheduledReceipt", i, "id"), "peg": None}
        if ctx.expiry:
            # section 63.4: the lot this receipt opens expires on ExpiryDate
            x = sc.get("ScheduledReceipt", i, "ExpiryDate")
            ev["expiry"] = str(x)[:10] if x not in (None, "") else None
        if ctx.pool_rule:
            p = _pool_of(sc.get("ScheduledReceipt", i, "Pool"))
            if p is not None:
                ev["pool"] = p
        if ctx.attr_rules is not None:
            ev["srow"] = i            # section 74: the lot's supply attributes are read off the row
        # section 79.1: a Reschedulable / RecommendOnly receipt is netted where
        # it is needed (net pass), not on its due date; pools, expiry lots and
        # an attribute-netted part keep every receipt on its due date
        if not ctx.pool_rule and not ctx.expiry and not (ctx.attr_rules is not None and ctx.attr_rule):
            rr = resolve("SupplyStatus.RescheduleRule", sr_row=Row(sc, "ScheduledReceipt", i), ctx=ctx)
            if rr in ("Reschedulable", "RecommendOnly"):
                ev["resched"] = rr
        events.append(ev)
    for e in ctx.dep_demand:
        events.append(e)

    # section 63.2: substitution decisions move demand between nodes. The
    # borrower's demand event shrinks (a copy: dependent-demand events are
    # shared with the parent's result), the lender gains one with ref SUB:.
    # Section 64.5: an MlsDecision of action substitute does the same for the
    # demand events pegged to its top demand on its date.
    subs_out = ix.sub_from.get(node)
    subs_in = ix.sub_to.get(node)
    mls_rows = (getattr(ix, "mls", None) or {}).get(node) or ()
    mls_out = [r for r in mls_rows if r.get("action") == "substitute" and r.get("param")]
    mls_in = (getattr(ix, "mls_to", None) or {}).get(node) or ()
    if subs_out or mls_out:
        ctx.raw_demand = {}
        for e in events:
            if e["kind"] == "demand":
                k = (e["ref"], e["date"])
                ctx.raw_demand[k] = round(ctx.raw_demand.get(k, 0.0) + e["qty"], 6)
        for r in subs_out or ():
            _take_from_demand(events, lambda e, r=r: e["ref"] == r.get("demand_ref") and e["date"] == r.get("date"),
                              round(num(r.get("qty")), 6))
        for r in mls_out:
            _take_from_demand(events, lambda e, r=r: e.get("peg") == r.get("demand_ref") and e["date"] == r.get("date"),
                              round(num(r.get("qty")), 6))
        events = [e for e in events if not (e["kind"] == "demand" and e["qty"] <= EPS)]
    if subs_in:
        for r in subs_in:
            events.append({"date": r.get("date"), "kind": "demand", "qty": round(num(r.get("qty")), 6),
                           "ref": f"SUB:{r.get('demand_ref')}", "peg": r.get("peg")})
    for r in mls_in:
        if r.get("date") and num(r.get("qty")) > EPS:
            events.append({"date": r.get("date"), "kind": "demand", "qty": round(num(r.get("qty")), 6),
                           "ref": f"SUB:{r.get('demand_ref')}", "peg": r.get("demand_ref")})

    # section 64.2: allocation decisions cut a demand to what the bucket's
    # supply allows and record the rest as an unmet event; a row whose
    # requested quantity no longer matches the events is stale and ignored
    alloc = (getattr(ix, "allocations", None) or {}).get(node)
    unmet = []
    if alloc:
        kind = "month" if resolve("GlobalSetting.AllocationBucket", ctx=ctx) == "month" else "week"
        for r in alloc:
            ref, b = r.get("demand_ref"), str(r.get("bucket") or "")[:10]
            allocated = round(num(r.get("allocated_qty")), 6)
            short = round(num(r.get("short_qty")), 6)
            if not ref or not b or short <= EPS:
                continue
            idxs = [j for j, e in enumerate(events)
                    if e["kind"] == "demand" and e["ref"] == ref and _bucket_iso(e["date"], kind) == b]
            if not idxs:
                continue
            total = round(sum(events[j]["qty"] for j in idxs), 6)
            if abs(total - (allocated + short)) > 1e-6:
                continue
            left = allocated
            for j in idxs:
                e = events[j]
                take = min(e["qty"], left)
                left = round(left - take, 6)
                cut = round(e["qty"] - take, 6)
                events[j] = dict(e, qty=round(take, 6))
                if cut > EPS:
                    unmet.append({"date": e["date"], "kind": "unmet", "qty": cut, "ref": ref,
                                  "peg": e.get("peg")})
        if unmet:
            events = [e for e in events if not (e["kind"] == "demand" and e["qty"] <= EPS)]
            events.extend(unmet)
            ctx.unmet = round(sum(u["qty"] for u in unmet), 6)

    # section 75: a top demand the multi-level search gave up on (Partial
    # planning) is recorded as unmet -- it no longer takes supply
    unsat = {r.get("demand_ref") for r in mls_rows if r.get("action") == "unsatisfied"}
    if unsat:
        given_up = []
        kept = []
        for e in events:
            if e["kind"] == "demand" and e.get("ref") in unsat:
                given_up.append({"date": e["date"], "kind": "unmet", "qty": e["qty"], "ref": e["ref"],
                                 "peg": e.get("peg")})
            else:
                kept.append(e)
        if given_up:
            events = kept + given_up
            ctx.unmet = round(ctx.unmet + sum(u["qty"] for u in given_up), 6)

    if ctx.commit_high:
        # section 62.1: same-day demands rank by planning priority (lower
        # first), which decides the peg of the day's planned order
        default_prio = int(num(resolve("OrderPriority.PlanningPriority", ctx=ctx), 100))
        events.sort(key=lambda e: (e["date"], KIND_ORDER[e["kind"]],
                                   e.get("prio", default_prio), e["ref"] or ""))
    else:
        events.sort(key=lambda e: (e["date"], KIND_ORDER[e["kind"]], e["ref"] or ""))
    ctx.events = events
    return ctx
