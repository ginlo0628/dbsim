"""global_substitution: alternate parts (CONTRACTS.md section 63.2).

Pairs come from two places:

  * ``AlternatePart`` rows whose ``AlternatePartType.processing_rule`` is
    Substitute (the primary may borrow from the substitute) or Interchangeable
    (either may borrow from the other), inside their effectivity window;
  * BOM rows of one ``SubstituteGroup`` whose ``SubstituteGroupType`` rule is
    Substitute: the lowest SubstitutionSequence component is the primary and
    every other component of the group is its one-way substitute (the
    explode pass already hands that group's demand to the primary alone).

For each planned order of a borrowing node (a shortage on its need date d of
``need`` units) the pass looks at the lender's EXCESS on d: the smallest
projected surplus over its safety target from d onwards, counting its on hand
and scheduled receipts (PartType.SubstitutionPreference = Primary) or its on
hand only (OnHand) -- never its planned supply, so a shortage is not moved
onto another part's future order. With PartType.ExcessRule = Fence on the
lender only shortages dated within today + Part.ExcessFence are served. The
moved quantity is min(need, excess, the borrower's own demand on d) and is
taken from the day's demand events last-first, one ``SubstitutionDecision``
row per (borrower, lender, date, demand ref): the shape pass of the borrower
reduces that demand event, the shape pass of the lender gains one with ref
"SUB:<ref>" and the same peg. Decisions accumulate round by round until no
new borrowing is possible.
"""
from datetime import timedelta

from engine.passes.context import EPS, Row, num, to_date
from engine.passes.global_base import Decisions, GlobalPass


class SubstitutionPass(GlobalPass):
    name = "substitution"
    table = "SubstitutionDecision"

    # ---- the active pairs ----

    def pairs(self, ctx):
        """[(primary, substitute, seq, rule, in, out)] of every active pair."""
        from engine.policy import resolve

        cache = ctx.policy.get(("substitution.pairs", id(ctx.ix)))
        if cache is not None:
            return cache
        sc, ix = ctx.sc, ctx.ix
        out = []
        for r in ix.alt_pairs:
            rule = resolve("AlternatePartType.ProcessingRule",
                           alt_row=Row(sc, "AlternatePart", r["idx"]), ctx=ctx.pctx)
            if rule not in ("Substitute", "Interchangeable"):
                continue
            out.append((r["primary"], r["substitute"], r["seq"], rule, r["in"], r["out"]))
        # BOM-level groups with rule Substitute (only when a group of such a
        # type exists at all: the scan touches every BOM row)
        sub_groups = {}
        for (value, site), g in ix.sub_groups.items():
            rule = resolve("SubstituteGroupType.ProcessingRule",
                           sg_row=Row(sc, "SubstituteGroup", g["idx"]), ctx=ctx.pctx)
            if rule == "Substitute":
                sub_groups[(value, site)] = True
        if sub_groups:
            for asm, bidxs in ix.boms.items():
                site = asm.partition("@")[2]
                groups = {}
                for b in bidxs:
                    gv = sc.get("BillOfMaterial", b, "SubstituteGroup")
                    if gv in (None, ""):
                        continue
                    gv = str(gv)
                    if (gv, site) in sub_groups or (gv, None) in sub_groups:
                        groups.setdefault(gv, []).append(b)
                for gv, rows in groups.items():
                    ranked = sorted((num(sc.get("BillOfMaterial", b, "SubstitutionSequence"), 0.0), k, b)
                                    for k, b in enumerate(rows))
                    comps = [f'{sc.get("BillOfMaterial", b, "ComponentName")}@'
                             f'{sc.get("BillOfMaterial", b, "ComponentSiteValue")}' for _s, _k, b in ranked]
                    primary = comps[0]
                    for seq, comp in enumerate(comps[1:], start=1):
                        if comp != primary:
                            out.append((primary, comp, float(seq), "Substitute", None, None))
        out.sort(key=lambda t: (t[0], t[2], t[1]))
        ctx.policy[("substitution.pairs", id(ctx.ix))] = out
        return out

    def cone(self, ctx, nodes):
        out = set()
        for p, s, _seq, _rule, _in, _out in self.pairs(ctx):
            if p in nodes or s in nodes:
                out.update((p, s))
        return out

    def nodes_of(self, row):
        return {n for n in (row.get("from_node"), row.get("to_node")) if n}

    # ---- the lender's excess ----

    def _excess_fn(self, ctx, lender, pref):
        """excess(day) of ``lender``: the smallest projected surplus over its
        safety target on or after ``day`` without its planned supply (and
        without its receipts when pref == OnHand), floored at 0."""
        nr = ctx.res.nodes.get(lender)
        if nr is None:
            return lambda d: 0.0
        days = []
        bal = getattr(nr, "onhand", 0.0) or 0.0
        cur_day, cur_bal = None, bal
        for e in sorted(nr.events, key=lambda e: (e["date"], e["kind"] != "scrap")):
            k = e["kind"]
            if k == "planned" or k == "unmet" or (k == "receipt" and pref == "OnHand"):
                continue
            if e["date"] != cur_day:
                if cur_day is not None:
                    days.append((cur_day, cur_bal))
                cur_day = e["date"]
            cur_bal = round(cur_bal + (e["qty"] if k == "receipt" else -e["qty"]), 6)
        if cur_day is not None:
            days.append((cur_day, cur_bal))
        safety = sorted((nr.safety or {}).items())
        # the target in force before the lender's first event day (the series
        # only has event days): the net pass publishes it as a step series, so a
        # shortage dated before every lender event is measured against the
        # lender's real target, not against zero (review of section 63.2)
        pre = sorted(getattr(nr, "safety_pre", None) or [])

        def safety_at(d):
            v = 0.0
            if not safety or d < safety[0][0]:
                for sd, tgt in pre:
                    if sd <= d:
                        v = tgt
                return v
            for sd, tgt in safety:
                if sd <= d:
                    v = tgt
                else:
                    break
            return v

        margins = [b - safety_at(d) for d, b in days]
        suffix = [0.0] * len(days)
        m = float("inf")
        for i in range(len(days) - 1, -1, -1):
            m = min(m, margins[i])
            suffix[i] = m

        def excess(d):
            before = bal
            idx = None
            for i, (dd, b) in enumerate(days):
                if dd < d:
                    before = b
                else:
                    idx = i
                    break
            v = before - safety_at(d)
            if idx is not None:
                v = min(v, suffix[idx])
            return max(0.0, round(v, 6))
        return excess

    # ---- the pass ----

    def run(self, ctx, nodes):
        from engine.policy import resolve

        sc, ix, res = ctx.sc, ctx.ix, ctx.res
        nodes = set(nodes)
        today = to_date(ctx.today)
        lenders_of = {}
        for p, s, seq, rule, d_in, d_out in self.pairs(ctx):
            lenders_of.setdefault(p, []).append((seq, s, d_in, d_out))
            if rule == "Interchangeable":
                lenders_of.setdefault(s, []).append((seq, p, d_in, d_out))
        rows = {}
        # existing decisions of the cone, validated against the borrower's
        # pre-substitution demand (a demand that moved or shrank drops them)
        seen = set()
        for n in nodes:
            for r in ix.sub_from.get(n, ()):
                if r["id"] in seen:
                    continue
                seen.add(r["id"])
                nr = res.nodes.get(n)
                raw = getattr(nr, "raw_demand", None) if nr is not None else None
                if raw is not None and raw.get((r.get("demand_ref"), r.get("date")), 0.0) + EPS < num(r.get("qty")):
                    continue
                if r.get("to_node") not in res.nodes:
                    continue
                rows[r["id"]] = dict(r)
        excess_memo = {}
        borrowed = {}            # lender -> quantity lent in this round

        def excess(lender, pref, d):
            fn = excess_memo.get((lender, pref))
            if fn is None:
                fn = excess_memo[(lender, pref)] = self._excess_fn(ctx, lender, pref)
            return fn(d) - borrowed.get(lender, 0.0)

        for borrower in sorted(lenders_of):
            if borrower not in nodes:
                continue
            nr = res.nodes.get(borrower)
            if nr is None or not nr.planned:
                continue
            pidx = ix.part.get(borrower)
            if pidx is None:
                continue
            pref = resolve("PartType.SubstitutionPreference", part_row=Row(sc, "Part", pidx), ctx=ctx.pctx)
            by_day = {}
            for e in nr.events:
                if e["kind"] == "demand" and not str(e.get("ref") or "").startswith("SUB:"):
                    by_day.setdefault(e["date"], []).append(e)
            remaining = {}
            lenders = sorted(lenders_of[borrower])
            for p in sorted(nr.planned, key=lambda p: (p.get("need_date") or p["receipt_date"], p["ref"])):
                d = p.get("need_date") or p["receipt_date"]
                gap = num(p.get("need"), p["qty"])
                if gap <= EPS or d not in by_day:
                    continue
                for seq, lender, d_in, d_out in lenders:
                    if gap <= EPS:
                        break
                    if (d_in and d < d_in) or (d_out and d >= d_out):
                        continue
                    lidx = ix.part.get(lender)
                    if lidx is None or lender not in res.nodes:
                        continue
                    lrow = Row(sc, "Part", lidx)
                    if resolve("PartType.ExcessRule", part_row=lrow, ctx=ctx.pctx) == "Fence":
                        fence = today + timedelta(days=max(0, int(num(resolve("Part.ExcessFence", part_row=lrow,
                                                                                ctx=ctx.pctx), 0))))
                        if to_date(d) > fence:
                            continue
                    ex = excess(lender, pref, d)
                    if ex <= EPS:
                        continue
                    for e in reversed(by_day[d]):
                        if gap <= EPS or ex <= EPS:
                            break
                        ekey = (e["ref"], d)
                        left = remaining.get(ekey, e["qty"])
                        m = round(min(gap, ex, left), 6)
                        if m <= EPS:
                            continue
                        rid = f"SD:{borrower}>{lender}:{d}:{e['ref']}"
                        r = rows.get(rid)
                        if r is not None:
                            r["qty"] = round(num(r["qty"]) + m, 6)
                        else:
                            rows[rid] = {"id": rid, "demand_ref": e["ref"], "from_node": borrower,
                                         "to_node": lender, "date": d, "qty": m, "peg": e.get("peg")}
                        gap = round(gap - m, 6)
                        ex = round(ex - m, 6)
                        remaining[ekey] = round(left - m, 6)
                        borrowed[lender] = round(borrowed.get(lender, 0.0) + m, 6)
        out = sorted(rows.values(), key=lambda r: str(r["id"]))
        return Decisions(rows={self.table: out})
