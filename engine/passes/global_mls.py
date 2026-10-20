"""global_mls: the simplified multi-level search (CONTRACTS.md section 64.5).

For every late top-level demand (an IndependentDemand row) of a part whose
MultiLevelSearchRule.ProcessingRule is Use, the pass looks at the worst
bottleneck of the demand's pegged chain (the node whose planned order pegged
to the demand is latest) and enumerates, in this fixed order, up to
GlobalSetting.MlsCandidates candidate actions:

    release_early   the bottleneck's late orders waive their planning fence and
                    their capacity deferral (only when one of them is frozen or
                    deferred)
    substitute      borrow the bottleneck's shortage from an alternate part
                    (AlternatePart pair of ANY type, the substitute's excess as
                    the substitution pass measures it)
    alt_source      plan the bottleneck from its next-priority PartSource

Each candidate is tried in a CTP-style branch: the scenario is branched, the
planner cloned, the candidate written as an MlsDecision row of the branch, the
bottleneck replanned incrementally (this pass switched off inside), and the
demand's lateness read back. The candidate with the smallest lateness wins
when it beats the current one; the chosen row is written to the scenario and
the node passes read it (prepare: alt_source; shape: substitute; net:
release_early). A demand no candidate helps gets a row with an empty action,
so it is not evaluated again. At most GlobalSetting.MlsMaxDemands demands
(worst lateness first) are searched per plan. Everything is sorted, so the
decisions are a deterministic function of the plan.

SynchronizationRule is node-local (the net pass dates a late order of a
searched part on its real available date with PlanToAvailableDate) and is
not part of the search.
"""
from engine.passes.context import EPS, Row, num
from engine.passes.global_base import Decisions, GlobalPass

ACTIONS = ("release_early", "substitute", "alt_source")


def _late_by_peg(res):
    """{peg: (max late, [(late, node, planned row)])} over the whole plan."""
    out = {}
    for n in sorted(res.nodes):
        for p in res.nodes[n].planned:
            peg = p.get("peg")
            if not peg or p.get("exception") in ("no_orders", "kanban"):
                continue
            cur = out.setdefault(peg, [0, []])
            late = int(p.get("late_days") or 0)
            if late > cur[0]:
                cur[0] = late
            if late > 0:
                cur[1].append((late, n, p))
    return out


class MlsPass(GlobalPass):
    name = "mls"
    table = "MlsDecision"

    def __init__(self):
        self._evaluating = 0

    # ---- participation ----

    def _uses(self, ctx, node):
        from engine.policy import resolve

        key = ("mls.use", id(ctx.ix), node)
        hit = ctx.policy.get(key)
        if hit is None:
            pidx = ctx.ix.part.get(node)
            hit = False
            if pidx is not None:
                hit = resolve("MultiLevelSearchRule.ProcessingRule", part_row=Row(ctx.sc, "Part", pidx),
                              ctx=ctx.pctx) == "Use"
            ctx.policy[key] = hit
        return hit

    def _caps(self, ctx):
        from engine.policy import resolve

        cands = int(num(resolve("GlobalSetting.MlsCandidates", ctx=ctx.pctx), 6))
        dem = int(num(resolve("GlobalSetting.MlsMaxDemands", ctx=ctx.pctx), 200))
        return max(1, min(50, cands)), max(0, dem)

    def _top_node(self, ctx, ref):
        """The node of IndependentDemand ``ref`` (the top demand), or None."""
        sc = ctx.sc
        if not sc.has_table("IndependentDemand"):
            return None
        idx = sc.idx_of("IndependentDemand", ref)
        if idx is None:
            return None
        return f'{sc.get("IndependentDemand", idx, "PartName")}@{sc.get("IndependentDemand", idx, "Site")}'

    def cone(self, ctx, nodes):
        """A decision couples its bottleneck node (and lender) to the top
        demand's node, and a searched top node to the nodes its decisions sit
        on; descendants are added by the generic cone."""
        ix = ctx.ix
        out = set()
        rows_by_node = getattr(ix, "mls", {}) or {}
        for n in nodes:
            for r in rows_by_node.get(n, ()):
                top = self._top_node(ctx, r.get("demand_ref"))
                if top:
                    out.add(top)
                if r.get("action") == "substitute" and r.get("param"):
                    out.add(r["param"])
            for r in (getattr(ix, "mls_to", {}) or {}).get(n, ()):
                out.add(r["node"])
                top = self._top_node(ctx, r.get("demand_ref"))
                if top:
                    out.add(top)
        if any(self._uses(ctx, n) for n in nodes):
            for lst in rows_by_node.values():
                for r in lst:
                    if self._top_node(ctx, r.get("demand_ref")) in nodes:
                        out.add(r["node"])
                        if r.get("action") == "substitute" and r.get("param"):
                            out.add(r["param"])
        return out

    def nodes_of(self, row):
        out = set()
        if row.get("node"):
            out.add(row["node"])
        if row.get("action") == "substitute" and row.get("param"):
            out.add(row["param"])
        return out

    # ---- candidates ----

    def _candidates(self, ctx, demand_ref, chain, cap):
        """[(action, node, param, date, qty)] for the demand's worst bottleneck."""
        from engine.passes.global_substitution import SubstitutionPass

        sc, ix = ctx.sc, ctx.ix
        chain = sorted(chain, key=lambda t: (-t[0], t[1], t[2]["ref"]))
        late, node, p = chain[0]
        out = []
        rows_here = [x for _l, n, x in chain if n == node]
        if any(x.get("exception") == "frozen" or x.get("deferred_from") for x in rows_here):
            out.append(("release_early", node, "", None, 0.0))
        pairs = ix.alt_of.get(node, ())
        if pairs:
            d = p.get("need_date") or p["receipt_date"]
            need = round(num(p.get("need"), p["qty"]), 6)
            excess_fn = {}
            for r in sorted(pairs, key=lambda r: (r["seq"], r["substitute"])):
                lender = r["substitute"]
                if lender not in ctx.res.nodes or lender == node:
                    continue
                if (r.get("in") and d < r["in"]) or (r.get("out") and d >= r["out"]):
                    continue
                fn = excess_fn.get(lender)
                if fn is None:
                    fn = excess_fn[lender] = SubstitutionPass()._excess_fn(ctx, lender, "Primary")
                ex = round(fn(d), 6)
                if ex > EPS and need > EPS:
                    out.append(("substitute", node, lender, d, round(min(need, ex), 6)))
        cur = ix.source.get(node)
        srcs = [i for i in ix.sources.get(node, ()) if i != cur and sc.get("PartSource", i, "Type") != "Transfer"]
        if srcs:
            srcs.sort(key=lambda i: (num(sc.get("PartSource", i, "Priority"), 1.0), i))
            sid = sc.get("PartSource", srcs[0], "id")
            if sid:
                out.append(("alt_source", node, str(sid), None, 0.0))
        return out[:cap]

    def _row(self, demand_ref, cand, before, after):
        action, node, param, d, q = cand
        return {"id": f"MLS:{demand_ref}:{node}:{action or 'none'}", "demand_ref": demand_ref, "node": node,
                "action": action, "param": param or "", "date": d, "qty": round(q, 6),
                "before_late": int(before), "after_late": int(after)}

    def _evaluate(self, ctx, demand_ref, cand, keep_rows):
        """The demand's lateness when ``cand`` is applied on top of ``keep_rows``
        (a CTP-style branch of the scenario)."""
        from engine.passes.promise import clone_planner

        planner = ctx.planner
        br = ctx.sc.branch("mls-eval")
        self._evaluating += 1
        try:
            ip = clone_planner(planner, br)
            row = self._row(demand_ref, cand, 0, 0)
            br.set_decisions(self.table, sorted(keep_rows + [row], key=lambda r: str(r["id"])))
            ip._graph_epoch = br.chain_epoch()
            dirty = {cand[1]}
            if cand[0] == "substitute" and cand[2]:
                dirty.add(cand[2])
            ip.invalidate(dirty)
            ip.recompute(clear=False)        # the current plan plus the candidate
            late = 0
            for nr in ip.res.nodes.values():
                for p in nr.planned:
                    if p.get("peg") == demand_ref and p.get("exception") not in ("no_orders", "kanban"):
                        late = max(late, int(p.get("late_days") or 0))
            return late
        finally:
            self._evaluating -= 1
            br.discard()

    # ---- the pass ----

    def run(self, ctx, nodes):
        ix, res = ctx.ix, ctx.res
        nodes = set(nodes)
        existing = {}
        for n in nodes:
            for r in (getattr(ix, "mls", {}) or {}).get(n, ()):
                existing[r["id"]] = dict(r)
            for r in (getattr(ix, "mls_to", {}) or {}).get(n, ()):
                existing[r["id"]] = dict(r)
        if self._evaluating or ctx.planner is None:
            return Decisions(rows={self.table: sorted(existing.values(), key=lambda r: str(r["id"]))})
        tops = [n for n in sorted(nodes) if self._uses(ctx, n) and ix.demands.get(n)]
        rows = {}
        # kept: rows whose demand still exists and whose node still has pegged rows
        live_refs = set()
        for n in tops:
            for i in ix.demands[n]:
                ref = ctx.sc.get("IndependentDemand", i, "id")
                if ref:
                    live_refs.add(ref)
        for rid, r in existing.items():
            top = self._top_node(ctx, r.get("demand_ref"))
            if top is None or top not in res.nodes:
                continue
            if top in nodes and r.get("demand_ref") not in live_refs:
                continue
            rows[rid] = r
        if not tops:
            return Decisions(rows={self.table: sorted(rows.values(), key=lambda r: str(r["id"]))})
        decided = {r["demand_ref"]: r for r in rows.values()}
        late_map = _late_by_peg(res)
        cap_c, cap_d = self._caps(ctx)
        # GlobalSetting.MlsMaxDemands caps the late demands searched PER
        # SEARCHED NODE: its demands rank by lateness (a decided demand by the
        # lateness it had when decided), worst first, then ref; only the first
        # cap_d are eligible, so the cap is a node-local, deterministic rule
        todo = []
        for n in tops:
            ranked = []
            for i in ix.demands[n]:
                ref = ctx.sc.get("IndependentDemand", i, "id")
                if not ref:
                    continue
                if ref in decided:
                    ranked.append((-int(decided[ref].get("before_late") or 0), ref, True))
                else:
                    late, chain = late_map.get(ref, (0, []))
                    if late > 0 and chain:
                        ranked.append((-late, ref, False))
            ranked.sort()
            for neg, ref, done in ranked[:cap_d]:
                if not done:
                    todo.append((neg, ref))
        todo.sort()
        keep_rows = sorted(rows.values(), key=lambda r: str(r["id"]))
        for _neg, ref in todo:
            late, chain = late_map[ref]
            best, best_late = None, late
            for cand in self._candidates(ctx, ref, chain, cap_c):
                after = self._evaluate(ctx, ref, cand, keep_rows)
                if after < best_late:
                    best, best_late = cand, after
            if best is None:
                node = sorted(chain, key=lambda t: (-t[0], t[1]))[0][1]
                row = self._row(ref, ("", node, "", None, 0.0), late, late)
            else:
                row = self._row(ref, best, late, best_late)
            rows[row["id"]] = row
            keep_rows = sorted(rows.values(), key=lambda r: str(r["id"]))
        return Decisions(rows={self.table: keep_rows})
