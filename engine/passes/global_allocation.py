"""global_allocation: priority allocation, fair share and allotments
(CONTRACTS.md sections 64.2 and 64.3).

A node takes part when its PartType.SupplyShareRule is Use (supply sharing)
or its PartType.AllotmentRule is Cap / Reserve (customer allotments). Its
events are walked bucket by bucket (GlobalSetting.AllocationBucket: week or
month) with a carried-in balance:

    supply of the bucket = carry-in + receipts + planned receipts dated in it
                           - scrap
    requested per demand = the demand event's quantity + what an earlier
                           round already recorded as unmet for it

Supply sharing (within Part.SupplyShareFence days of today; 0 = the whole
horizon): when the requests exceed the supply, the demands are served class
by class -- OrderPriority.PlanningPriority of the demand (of the top demand a
dependent demand is pegged to; 100 when none), lowest number first -- and
inside a class per that priority's OrderPriority.AllocationType:
FirstComeFirstServed in event order, FairShare in proportion to the requests,
EqualShare in equal amounts up to each request (water filling). What a demand
does not get is its ``short``.

Allotments (Allotment rows: PartName, Site, CustomerId, Bucket, Quantity; the
customer of a demand is IndependentDemand.Customer of the row or of the top
demand it is pegged to; an allotment applies to an allocation bucket when its
Bucket normalises to that bucket or is the month containing it): Cap limits a
customer's total allocation in the
bucket to its allotment whatever the supply; Reserve serves the customer up
to its allotment first and lets the others share what is left (the customer's
excess over the allotment competes with them).

Decisions are AllocationDecision rows (node, bucket, demand_ref,
allocated_qty, short_qty) for the demands that come up short; the shape pass
cuts the demand event to allocated_qty and records the rest as an ``unmet``
event, which the net pass neither plans nor explodes. The carry-in of the
next bucket is the supply minus what was allocated, so unmet demand frees
supply for later demands. The cone of a participating node is its demand
sources (parents) and, through the generic rule, its descendants.
"""
from datetime import timedelta

from engine.passes.context import EPS, Row, num, to_date
from engine.passes.global_base import Decisions, GlobalPass
from engine.passes.global_capacity import bucket_start


def fair_share(reqs, supply):
    """[allocated] for requests ``reqs`` sharing ``supply`` in proportion;
    rounding is absorbed by the largest request so the sum equals min(supply,
    total)."""
    total = sum(reqs)
    if total <= supply + EPS:
        return [round(r, 6) for r in reqs]
    out = [round(supply * r / total, 6) for r in reqs]
    diff = round(supply - sum(out), 6)
    if abs(diff) > EPS and out:
        k = max(range(len(reqs)), key=lambda i: (reqs[i], -i))
        out[k] = round(out[k] + diff, 6)
    return out


def equal_share(reqs, supply):
    """[allocated] for ``reqs`` sharing ``supply`` equally, no demand getting
    more than it asked (water filling: the smallest requests are served in
    full first, the rest split the remainder evenly)."""
    total = sum(reqs)
    if total <= supply + EPS:
        return [round(r, 6) for r in reqs]
    out = [0.0] * len(reqs)
    left = supply
    order = sorted(range(len(reqs)), key=lambda i: (reqs[i], i))
    remaining = len(reqs)
    for i in order:
        share = left / remaining if remaining else 0.0
        give = min(reqs[i], share)
        out[i] = round(give, 6)
        left = round(left - give, 6)
        remaining -= 1
    return out


def fcfs(reqs, supply):
    out = []
    left = supply
    for r in reqs:
        give = min(r, max(0.0, left))
        out.append(round(give, 6))
        left = round(left - give, 6)
    return out


SPLIT = {"FairShare": fair_share, "EqualShare": equal_share, "FirstComeFirstServed": fcfs}


class AllocationPass(GlobalPass):
    name = "allocation"
    table = "AllocationDecision"

    # ---- participation ----

    def _rules(self, ctx, node):
        """(share: bool, allotment rule, fence days) of ``node`` or None when it
        does not take part."""
        from engine.policy import resolve

        key = ("allocation.rules", id(ctx.ix), node)
        hit = ctx.policy.get(key)
        if hit is not None:
            return hit or None
        pidx = ctx.ix.part.get(node)
        if pidx is None:
            ctx.policy[key] = ()
            return None
        row = Row(ctx.sc, "Part", pidx)
        share = resolve("PartType.SupplyShareRule", part_row=row, ctx=ctx.pctx) == "Use"
        allot = resolve("PartType.AllotmentRule", part_row=row, ctx=ctx.pctx)
        if allot not in ("Cap", "Reserve"):
            allot = "Ignore"
        if not share and allot == "Ignore":
            ctx.policy[key] = ()
            return None
        fence = max(0, int(num(resolve("Part.SupplyShareFence", part_row=row, ctx=ctx.pctx), 0)))
        hit = (share, allot, fence)
        ctx.policy[key] = hit
        return hit

    def _kind(self, ctx):
        from engine.policy import resolve
        return "month" if resolve("GlobalSetting.AllocationBucket", ctx=ctx.pctx) == "month" else "week"

    def cone(self, ctx, nodes):
        out = set()
        g = ctx.graph
        for n in nodes:
            if self._rules(ctx, n) is not None:
                out.update(g.edges_up.get(n, ()))
        return out

    def nodes_of(self, row):
        n = row.get("node")
        return {n} if n else set()

    # ---- demand facts ----

    def _order_row(self, ctx, ref, peg, memo):
        """The IndependentDemand row behind a demand event: its own ref when it
        is one, else the top demand it is pegged to; None for forecast and
        unpegged dependent demand."""
        for key in (ref, peg):
            if not key:
                continue
            if key in memo:
                if memo[key] is not None:
                    return memo[key]
                continue
            idx = ctx.sc.idx_of("IndependentDemand", key) if ctx.sc.has_table("IndependentDemand") else None
            memo[key] = Row(ctx.sc, "IndependentDemand", idx) if idx is not None else None
            if memo[key] is not None:
                return memo[key]
        return None

    def _facts(self, ctx, row):
        """(customer, planning priority, allocation type) of a demand."""
        from engine.policy import resolve

        if row is None:
            return "", 100, "FirstComeFirstServed"
        cust = row.get("Customer")
        cust = str(cust).strip() if cust not in (None, "") else ""
        prio = int(num(resolve("OrderPriority.PlanningPriority", order_row=row, ctx=ctx.pctx), 100))
        atype = resolve("OrderPriority.AllocationType", order_row=row, ctx=ctx.pctx)
        if atype not in SPLIT:
            atype = "FirstComeFirstServed"
        return cust, prio, atype

    def _allotments(self, ctx, node, kind):
        """({bucket iso: {customer: qty}}, {"YYYY-MM": {customer: qty}}) of the
        node's Allotment rows. Allotment.Bucket may be written at any
        granularity: a day or a week is normalised to the allocation bucket
        that contains it, while a month ("YYYY-MM") is kept monthly because the
        month contains whole allocation buckets rather than sitting inside one
        (normalising it to a bucket start would move a November allotment into
        the week of October 26)."""
        exact, monthly = {}, {}
        for raw, cust, qty in ctx.ix.allotments.get(node, ()):
            s = str(raw).strip()[:10]
            month = len(s) < 10
            try:
                d = to_date(s[:7] + "-01" if month else s)
            except ValueError:
                continue
            if month:
                cb = monthly.setdefault(d.isoformat()[:7], {})
            else:
                cb = exact.setdefault(bucket_start(d, kind).isoformat(), {})
            cb[cust] = round(cb.get(cust, 0.0) + qty, 6)
        return exact, monthly

    @staticmethod
    def _allots_for(exact, monthly, b):
        """The {customer: qty} ceiling in force for allocation bucket ``b``: the
        rows normalised to it plus the rows written as the month containing it
        (several matching rows of one customer add up, as duplicates do)."""
        e = exact.get(b)
        m = monthly.get(b[:7])
        if not m:
            return e or {}
        if not e:
            return dict(m)
        out = dict(e)
        for c, q in m.items():
            out[c] = round(out.get(c, 0.0) + q, 6)
        return out

    # ---- one bucket ----

    def _split(self, reqs, supply, allot, allots):
        """Allocate ``supply`` over ``reqs`` = [{"ref", "req", "cust", "prio",
        "atype"}] under allotment rule ``allot`` with per-customer allotments
        ``allots``. Returns [allocated] in the order of ``reqs``."""
        n = len(reqs)
        alloc = [0.0] * n
        want = [r["req"] for r in reqs]
        if allot == "Cap" and allots:
            # a customer's requests above its allotment are short whatever the supply
            left = dict(allots)
            for i, r in enumerate(reqs):
                c = r["cust"]
                if c in left:
                    take = min(want[i], max(0.0, left[c]))
                    left[c] = round(left[c] - take, 6)
                    want[i] = round(take, 6)
        supply = max(0.0, supply)
        if allot == "Reserve" and allots:
            # the reserved customers are served first, up to their allotments
            left = dict(allots)
            for i, r in enumerate(reqs):
                c = r["cust"]
                if c in left and left[c] > EPS and supply > EPS:
                    give = min(want[i], left[c], supply)
                    alloc[i] = round(give, 6)
                    want[i] = round(want[i] - give, 6)
                    left[c] = round(left[c] - give, 6)
                    supply = round(supply - give, 6)
        # priority classes, most urgent first; one split rule per class
        classes = {}
        for i, r in enumerate(reqs):
            if want[i] > EPS:
                classes.setdefault(r["prio"], []).append(i)
        for prio in sorted(classes):
            idxs = classes[prio]
            atype = reqs[idxs[0]]["atype"]
            got = SPLIT[atype]([want[i] for i in idxs], supply)
            for i, g in zip(idxs, got):
                alloc[i] = round(alloc[i] + g, 6)
                supply = round(supply - g, 6)
        return alloc

    # ---- the pass ----

    def run(self, ctx, nodes):
        res = ctx.res
        kind = self._kind(ctx)
        today = to_date(ctx.today)
        rows = {}
        memo = {}
        for node in sorted(nodes):
            rules = self._rules(ctx, node)
            nr = res.nodes.get(node)
            if rules is None or nr is None:
                continue
            share, allot, fence_days = rules
            fence = (today + timedelta(days=fence_days)) if (share and fence_days > 0) else None
            allots, monthly = self._allotments(ctx, node, kind) if allot != "Ignore" else ({}, {})
            # events by bucket, in event order; requested = demand + earlier unmet
            buckets = {}
            order = []
            for e in nr.events:
                k = e["kind"]
                if k not in ("demand", "unmet", "receipt", "planned", "scrap"):
                    continue
                b = bucket_start(to_date(e["date"]), kind).isoformat()
                if b not in buckets:
                    buckets[b] = {"supply": 0.0, "reqs": {}, "order": []}
                    order.append(b)
                bk = buckets[b]
                if k in ("receipt", "planned"):
                    bk["supply"] = round(bk["supply"] + e["qty"], 6)
                elif k == "scrap":
                    bk["supply"] = round(bk["supply"] - e["qty"], 6)
                else:
                    ref = e.get("ref") or ""
                    if ref not in bk["reqs"]:
                        bk["reqs"][ref] = {"ref": ref, "req": 0.0, "peg": e.get("peg")}
                        bk["order"].append(ref)
                    bk["reqs"][ref]["req"] = round(bk["reqs"][ref]["req"] + e["qty"], 6)
            carry = round(getattr(nr, "onhand", 0.0) or 0.0, 6)
            for b in sorted(order):
                bk = buckets[b]
                avail = round(carry + bk["supply"], 6)
                reqs = []
                for ref in bk["order"]:
                    r = bk["reqs"][ref]
                    if r["req"] <= EPS:
                        continue
                    orow = self._order_row(ctx, ref, r.get("peg"), memo)
                    cust, prio, atype = self._facts(ctx, orow)
                    reqs.append({"ref": ref, "req": r["req"], "cust": cust, "prio": prio, "atype": atype})
                total = round(sum(r["req"] for r in reqs), 6)
                sharing = share and (fence is None or to_date(b) <= fence) and total > avail + EPS
                b_allots = self._allots_for(allots, monthly, b)
                capped = allot == "Cap" and any(r["cust"] in b_allots for r in reqs)
                if reqs and (sharing or capped):
                    supply = avail if sharing else total
                    if not sharing:
                        # only the caps bite: everyone else gets what it asked
                        supply = total
                    alloc = self._split(reqs, supply, allot, b_allots)
                    for r, a in zip(reqs, alloc):
                        short = round(r["req"] - a, 6)
                        if short > EPS:
                            rid = f"AD:{node}:{b}:{r['ref']}"
                            rows[rid] = {"id": rid, "node": node, "bucket": b, "demand_ref": r["ref"],
                                         "allocated_qty": round(a, 6), "short_qty": short}
                    allocated = round(sum(alloc), 6)
                else:
                    allocated = total
                carry = round(avail - allocated, 6)
        out = sorted(rows.values(), key=lambda r: str(r["id"]))
        return Decisions(rows={self.table: out})
