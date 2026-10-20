"""global_capacity: constraint loading and deferral (CONTRACTS.md section 63.1).

Inputs: ``Constraint`` (Name, Site, Type), ``ConstraintAvailable`` (Rate per
day effective from Date), ``SourceConstraint`` (what a node's planned order
loads: qty x ConstraintFactor + FixedConstraintFactor), the ``ConstraintType``
control row of each constraint (processing_rule Unconstrained / LoadOnly /
Constrained, bucket week / month).

LoadOnly (class B): every planned order of a node on the constraint becomes a
load in the bucket of its release date; the pass fills ``res.capacity`` --
constraint -> bucket -> {available, load} -- which the CapacityLoad table and
PlannedOrder.constraint are read from. The plan is unchanged.

Constrained (class C): buckets are walked in date order; in an overloaded
bucket the orders are deferred -- highest OrderPriority.PlanningPriority
number first (least urgent), then the latest receipt date first -- to the
first later bucket with room for the whole load, as ``ConstraintDeferral``
rows (po_ref, node, constraint, from_bucket, to_bucket, qty). The net pass of
the node applies them: the order's release moves to the start of to_bucket,
its receipt to release + lead time, and late_days is measured against the
original need date. Decisions accumulate round by round (an order deferred
again keeps its original from_bucket); whatever is still overloaded after
GlobalSetting.ConstraintIterations rounds stays in CapacityLoad.overload.

An order is deferred together with the orders of the same bucket that its
dependent demand drives (its components' orders due on its release day, and
theirs): their need dates move with it, so the destination bucket must have
room for the whole chain -- otherwise deferring the parent only re-creates the
overload one bucket later, round after round, until the cap. A follower gets no
ConstraintDeferral row of its own (its net pass re-dates it from the moved
demand), and a chain no bucket can hold stays where it is as overload, exactly
as LoadOnly would report it.

``res.capacity`` is pruned of every constraint the plan no longer considers
(type Unconstrained / unknown, or no loader left), so the incremental path
never keeps a load the cold plan would not show.
"""
from datetime import timedelta

from engine.passes.context import EPS, Row, latest_at, num, to_date
from engine.passes.global_base import Decisions, GlobalPass

MAX_SCAN = 120          # buckets looked ahead for a free one (~2 years of weeks)


def deferral_fits(row, p):
    """Section 64 review: does ConstraintDeferral ``row`` still describe
    planned order ``p``? The row names the order by its positional PO ref
    (pinned by section 63.1), which shifts when an earlier order of the node
    disappears, so the row is applied only while the order's identity still
    matches: its decision-free release (``deferred_from`` when the net pass
    moved it, else ``release_date``) lies at or after the row's from_bucket
    start and before its to_bucket start. An order that moved to an earlier
    bucket, or whose own release already reaches to_bucket, is another order
    (or needs no deferral) and the row is ignored and re-decided."""
    fb, tb = row.get("from_bucket"), row.get("to_bucket")
    if not fb or not tb:
        return False
    natural = str(p.get("deferred_from") or p["release_date"])[:10]
    return str(fb)[:10] <= natural < str(tb)[:10]


def bucket_start(d, kind):
    if kind == "month":
        return d.replace(day=1)
    return d - timedelta(days=d.weekday())


def next_bucket(b, kind):
    if kind == "month":
        y, m = b.year + (b.month // 12), b.month % 12 + 1
        return b.replace(year=y, month=m, day=1)
    return b + timedelta(days=7)


def available(series, b, kind):
    """Capacity of bucket ``b``: the sum over its days of the Rate in force
    (the latest ConstraintAvailable row dated at or before the day; none = 0)."""
    if not series:
        return 0.0
    end = next_bucket(b, kind)
    total = 0.0
    d = b
    while d < end:
        r = latest_at(series, d)
        if r:
            total += r
        d += timedelta(days=1)
    return round(total, 6)


class CapacityPass(GlobalPass):
    name = "capacity"
    table = "ConstraintDeferral"

    # ---- what each constraint does ----

    def rules(self, ctx):
        """{constraint key: (processing_rule, bucket)} for every constraint
        whose type is not Unconstrained."""
        from engine.policy import resolve

        cache = ctx.policy.get(("capacity.rules", id(ctx.ix)))
        if cache is not None:
            return cache
        out = {}
        for key, c in ctx.ix.constraints.items():
            row = Row(ctx.sc, "Constraint", c["idx"])
            rule = resolve("ConstraintType.ProcessingRule", constraint_row=row, ctx=ctx.pctx)
            if rule not in ("LoadOnly", "Constrained"):
                continue
            bk = resolve("ConstraintType.Bucket", constraint_row=row, ctx=ctx.pctx)
            out[key] = (rule, "month" if bk == "month" else "week")
        ctx.policy[("capacity.rules", id(ctx.ix))] = out
        return out

    def cone(self, ctx, nodes):
        rules = self.rules(ctx)
        ix = ctx.ix
        out = set()
        for n in nodes:
            for key, _f, _fx in ix.src_constraints.get(n, ()):
                if rules.get(key, ("", ""))[0] == "Constrained":
                    out.update(ix.constraint_nodes.get(key, ()))
        return out

    def nodes_of(self, row):
        n = row.get("node")
        return {n} if n else set()

    # ---- loads ----

    def _orders(self, ctx, key):
        """[{"ref", "node", "load", "p"}] of every planned order loading ``key``."""
        ix, res = ctx.ix, ctx.res
        out = []
        for node in ix.constraint_nodes.get(key, ()):
            nr = res.nodes.get(node)
            if nr is None:
                continue
            factors = [(f, fx) for k, f, fx in ix.src_constraints.get(node, ()) if k == key]
            if not factors:
                continue
            for p in nr.planned:
                if p.get("exception") == "no_orders":
                    continue
                load = sum(p["qty"] * f + fx for f, fx in factors)
                if load <= EPS:
                    continue
                out.append({"ref": p["ref"], "node": node, "load": round(load, 6), "p": p})
        return out

    def _prio(self, ctx, peg, memo):
        """OrderPriority.PlanningPriority of the demand an order is pegged to
        (100 when it is not an IndependentDemand row)."""
        if peg in memo:
            return memo[peg]
        from engine.policy import resolve

        v = 100
        if peg and ctx.sc.has_table("IndependentDemand"):
            idx = ctx.sc.idx_of("IndependentDemand", peg)
            if idx is not None:
                v = int(num(resolve("OrderPriority.PlanningPriority",
                                    order_row=Row(ctx.sc, "IndependentDemand", idx),
                                    ctx=ctx.pctx), 100))
        memo[peg] = v
        return v

    def _touched(self, ctx, nodes, rules):
        keys = set()
        for n in nodes:
            for key, _f, _fx in ctx.ix.src_constraints.get(n, ()):
                if key in rules:
                    keys.add(key)
        return sorted(keys)

    def _record(self, ctx, key, kind, by_bucket, series):
        """res.capacity[key] over the contiguous bucket range of the loads."""
        table = {}
        if by_bucket:
            b, last = min(by_bucket), max(by_bucket)
            while b <= last:
                table[b.isoformat()] = {
                    "available": available(series, b, kind),
                    "load": round(sum(o["load"] for o in by_bucket.get(b, ())), 6)}
                b = next_bucket(b, kind)
        ctx.res.capacity[key] = table

    def _prune(self, ctx, rules):
        """Drop the res.capacity entry of every constraint the plan no longer
        considers: its type became Unconstrained / unknown, or nobody loads it
        any more. On the incremental path nothing else would touch such a key
        (``_touched`` only lists constraints a cone node loads under an active
        rule), so the CapacityLoad table kept showing a load the plan ignored."""
        live = ctx.ix.constraint_nodes
        for key in list(ctx.res.capacity):
            if key not in rules or not live.get(key):
                del ctx.res.capacity[key]

    def _followers(self, ctx, o, pool, seen):
        """The orders of ``pool`` (the same bucket of the same constraint) that
        the dependent demand of order ``o`` drives -- the orders of o's node's
        children due on a day o's explosion reaches them -- and, transitively,
        theirs. A deferral of ``o`` moves their need dates with it, so they
        follow it into the destination bucket (the parent + component pattern:
        BUMP / ASSY -> BOND); the destination must have room for all of them,
        else the chain is never relieved and only the parent gets later."""
        out = []
        nr = ctx.res.nodes.get(o["node"])
        if nr is None:
            return out
        for child, evs in nr.explode.items():
            days = {e["date"] for e in evs if e.get("ref") == o["ref"] and e.get("kind") == "demand"}
            if not days:
                continue
            for x in pool:
                if x["node"] != child or id(x) in seen:
                    continue
                if (x["p"].get("need_date") or x["p"]["receipt_date"]) in days:
                    seen.add(id(x))
                    out.append(x)
                    out.extend(self._followers(ctx, x, pool, seen))
        return out

    def report(self, ctx, nodes):
        rules = self.rules(ctx)
        for key in self._touched(ctx, nodes, rules):
            _rule, kind = rules[key]
            by_bucket = {}
            for o in self._orders(ctx, key):
                by_bucket.setdefault(bucket_start(to_date(o["p"]["release_date"]), kind), []).append(o)
            self._record(ctx, key, kind, by_bucket, ctx.ix.cavail.get(key))
        self._prune(ctx, rules)

    # ---- the pass ----

    def run(self, ctx, nodes):
        rules = self.rules(ctx)
        ix = ctx.ix
        nodes = set(nodes)
        rows = {}
        touched = self._touched(ctx, nodes, rules)
        prio_memo = {}
        # existing rows of the cone: kept unless their order is gone
        existing = {}
        for n in nodes:
            for r in ix.deferrals.get(n, ()):
                existing.setdefault(r.get("constraint"), {})[r.get("po_ref")] = r
        for key in touched:
            rule, kind = rules[key]
            series = ix.cavail.get(key)
            orders = self._orders(ctx, key)
            by_bucket = {}
            for o in orders:
                by_bucket.setdefault(bucket_start(to_date(o["p"]["release_date"]), kind), []).append(o)
            if rule != "Constrained":
                self._record(ctx, key, kind, by_bucket, series)
                continue
            prev = existing.get(key, {})
            # a kept row must still describe the order its ref now names
            # (section 64 review: identity = decision-free release inside
            # [from_bucket, to_bucket)); a row that does not is re-decided
            live = {o["ref"] for o in orders if deferral_fits(prev.get(o["ref"]) or {}, o["p"])
                    or o["ref"] not in prev}
            new = {}
            avail_memo = {}

            def avail(b):
                v = avail_memo.get(b)
                if v is None:
                    v = avail_memo[b] = available(series, b, kind)
                return v

            buckets = sorted(by_bucket)
            i = 0
            while i < len(buckets):
                b = buckets[i]
                i += 1
                orders_b = by_bucket[b]
                load = round(sum(o["load"] for o in orders_b), 6)
                cap = avail(b)
                if load <= cap + EPS:
                    continue
                for o in orders_b:
                    o["prio"] = self._prio(ctx, o["p"].get("peg"), prio_memo)
                cands = sorted(orders_b, key=lambda o: (o["prio"], o["p"]["receipt_date"],
                                                        o["ref"], o["node"]), reverse=True)
                gone = set()
                for o in cands:
                    if load <= cap + EPS:
                        break
                    if id(o) in gone:
                        continue                 # it left the bucket with its parent
                    # the orders of this bucket that follow o (its components'
                    # orders due on o's release day) move with it: the
                    # destination must hold the whole chain, and no row is
                    # written for a follower -- its own net pass re-dates it
                    fol = self._followers(ctx, o, orders_b, {id(o)} | gone)
                    need = round(o["load"] + sum(x["load"] for x in fol), 6)
                    nb, tries, placed = next_bucket(b, kind), 0, False
                    while tries < MAX_SCAN:
                        room = avail(nb) - sum(x["load"] for x in by_bucket.get(nb, ()))
                        if room + EPS >= need:
                            placed = True
                            break
                        nb = next_bucket(nb, kind)
                        tries += 1
                    if not placed:
                        continue
                    moving = [o] + fol
                    gone.update(id(x) for x in moving)
                    orders_b[:] = [x for x in orders_b if id(x) not in gone]
                    load = round(load - need, 6)
                    if nb not in by_bucket:
                        by_bucket[nb] = []
                        buckets.append(nb)
                        buckets.sort()
                    by_bucket[nb].extend(moving)
                    old = prev.get(o["ref"])
                    if old is not None and not deferral_fits(old, o["p"]):
                        old = None               # the old row described another order
                    new[o["ref"]] = {
                        "id": f"CD:{key}:{o['ref']}", "po_ref": o["ref"], "node": o["node"],
                        "constraint": key,
                        "from_bucket": old["from_bucket"] if old else b.isoformat(),
                        "to_bucket": nb.isoformat(), "qty": round(o["p"]["qty"], 6)}
            for ref, r in prev.items():
                if ref in live and ref not in new:
                    new[ref] = dict(r)
            for ref, r in new.items():
                rows[r["id"]] = r
            self._record(ctx, key, kind, by_bucket, series)
        # rows of the cone that belong to constraints no longer touched
        # (the node stopped loading it) are dropped with the rest
        self._prune(ctx, rules)
        out = sorted(rows.values(), key=lambda r: str(r["id"]))
        return Decisions(rows={self.table: out})
