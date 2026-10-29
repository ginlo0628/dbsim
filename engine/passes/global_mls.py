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

Section 75 (phase 2): GlobalSetting.MultiLevelSearchRule overrides the part
rule (Use / Ignore; PerPart = the part's); the alternate-source candidates are
every other non-Transfer source of the bottleneck, ranked Priority,
MLSPreTargetSequence, SecondaryPriority, EffectiveInDate, id, cut at
GlobalSetting.MLSPartSourceLimit, filtered by SourceEffectivityRule (DueDate:
effective on the need date) and dropped altogether with FutureAvailability =
Ignore. GlobalSetting.MlsDepth > 1 searches round after round: the winner of
a round is kept, the demand re-read in the winner's branch, and the worst
bottleneck not yet acted on is searched next. With DemandType.PlanningRule =
Partial a demand still later than GlobalSetting.MlsLatenessTolerance days is
given up (action ``unsatisfied``; the shape pass turns it into unmet). With
LoggingRule = UnsatisfiedDemand each row keeps its round's trials (JSON).
The search-level settings (FutureAvailability, SourceEffectivityRule,
LoggingRule) are read off the searched (top) part's rule.
"""
import json
from engine.passes.context import EPS, GAP_EXCEPTIONS, Row, num
from engine.passes.global_base import Decisions, GlobalPass

ACTIONS = ("release_early", "substitute", "alt_source")


def _late_by_peg(res):
    """{peg: (max late, [(late, node, planned row)])} over the whole plan."""
    out = {}
    for n in sorted(res.nodes):
        for p in res.nodes[n].planned:
            peg = p.get("peg")
            if not peg or p.get("exception") in GAP_EXCEPTIONS:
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
                g = resolve("GlobalSetting.MultiLevelSearchRule", ctx=ctx.pctx)
                if g == "Use":
                    hit = True
                elif g != "Ignore":
                    hit = resolve("MultiLevelSearchRule.ProcessingRule", part_row=Row(ctx.sc, "Part", pidx),
                                  ctx=ctx.pctx) == "Use"
            ctx.policy[key] = hit
        return hit

    def _rule(self, ctx, node, knob):
        """A MultiLevelSearchRule column of ``node``'s part (section 75)."""
        from engine.policy import resolve

        pidx = ctx.ix.part.get(node)
        row = Row(ctx.sc, "Part", pidx) if pidx is not None else None
        return resolve(knob, part_row=row, ctx=ctx.pctx)

    def _partial(self, ctx, ref):
        """Is the top demand ``ref`` of a DemandType with PlanningRule = Partial?"""
        from engine.policy import resolve

        sc = ctx.sc
        idx = sc.idx_of("IndependentDemand", ref) if sc.has_table("IndependentDemand") else None
        if idx is None:
            return False
        return resolve("DemandType.PlanningRule", order_row=Row(sc, "IndependentDemand", idx),
                       ctx=ctx.pctx) == "Partial"

    def _caps(self, ctx):
        from engine.policy import resolve

        cands = int(num(resolve("GlobalSetting.MlsCandidates", ctx=ctx.pctx), 6))
        dem = int(num(resolve("GlobalSetting.MlsMaxDemands", ctx=ctx.pctx), 200))
        return max(1, min(50, cands)), max(0, dem)

    def _caps2(self, ctx):
        """(depth, source limit, lateness tolerance) of section 75."""
        from engine.policy import resolve

        depth = int(num(resolve("GlobalSetting.MlsDepth", ctx=ctx.pctx), 1))
        limit = int(num(resolve("GlobalSetting.MLSPartSourceLimit", ctx=ctx.pctx), 0))
        tol = int(num(resolve("GlobalSetting.MlsLatenessTolerance", ctx=ctx.pctx), 0))
        return max(1, min(10, depth)), max(0, limit), max(0, tol)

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

    def _candidates(self, ctx, demand_ref, chain, cap, top=None, skip=()):
        """[(action, node, param, date, qty)] for the demand's worst bottleneck
        (the worst node not in ``skip``; section 75)."""
        from engine.passes.global_substitution import SubstitutionPass

        sc, ix = ctx.sc, ctx.ix
        chain = sorted((t for t in chain if t[1] not in skip), key=lambda t: (-t[0], t[1], t[2]["ref"]))
        if not chain:
            return []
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
        rule_node = top or node
        if self._rule(ctx, rule_node, "MultiLevelSearchRule.FutureAvailability") != "Ignore":
            out.extend(self._source_candidates(ctx, node, p, top=rule_node))
        return out[:cap]

    def _source_candidates(self, ctx, node, p, top=None):
        """Section 75: every other non-Transfer source of ``node``, ranked
        Priority, MLSPreTargetSequence, SecondaryPriority, EffectiveInDate, id;
        SourceEffectivityRule DueDate keeps the sources effective on the need
        date (the others also accept a window that opens later); cut at
        GlobalSetting.MLSPartSourceLimit."""
        sc, ix = ctx.sc, ctx.ix
        cur = ix.source.get(node)
        need = str(p.get("need_date") or p["receipt_date"])[:10]
        rule = self._rule(ctx, top or node, "MultiLevelSearchRule.SourceEffectivityRule")
        _depth, limit, _tol = self._caps2(ctx)
        srcs = []
        for i in ix.sources.get(node, ()):
            if i == cur or sc.get("PartSource", i, "Type") == "Transfer":
                continue
            d_in = sc.get("PartSource", i, "EffectiveInDate")
            d_out = sc.get("PartSource", i, "EffectiveOutDate")
            if d_out not in (None, "") and need >= str(d_out)[:10]:
                continue                       # expired before the need date
            if rule == "DueDate" and d_in not in (None, "") and need < str(d_in)[:10]:
                continue                       # not yet effective on the need date
            srcs.append(i)
        srcs.sort(key=lambda i: (num(sc.get("PartSource", i, "Priority"), 1.0),
                                 num(sc.get("PartSource", i, "MLSPreTargetSequence"), 0.0),
                                 num(sc.get("PartSource", i, "SecondaryPriority"), 0.0),
                                 str(sc.get("PartSource", i, "EffectiveInDate") or ""), i))
        if limit > 0:
            srcs = srcs[:limit]
        out = []
        for i in srcs:
            sid = sc.get("PartSource", i, "id")
            if sid:
                out.append(("alt_source", node, str(sid), None, 0.0))
        return out

    def _row(self, demand_ref, cand, before, after, level=1, trials=None):
        action, node, param, d, q = cand
        return {"id": f"MLS:{demand_ref}:{node}:{action or 'none'}", "demand_ref": demand_ref, "node": node,
                "action": action, "param": param or "", "date": d, "qty": round(q, 6),
                "before_late": int(before), "after_late": int(after), "level": int(level),
                "trials": json.dumps(trials, sort_keys=True) if trials is not None else ""}

    def _evaluate(self, ctx, demand_ref, cand, keep_rows, with_chain=False):
        """The demand's lateness when ``cand`` is applied on top of ``keep_rows``
        (a CTP-style branch of the scenario); with ``with_chain`` also the
        demand's late rows there [(late, node, planned row)] (section 75)."""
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
            chain = []
            for n in sorted(ip.res.nodes):
                for p in ip.res.nodes[n].planned:
                    if p.get("peg") == demand_ref and p.get("exception") not in GAP_EXCEPTIONS:
                        lt = int(p.get("late_days") or 0)
                        late = max(late, lt)
                        if with_chain and lt > 0:
                            chain.append((lt, n, dict(p)))
            return (late, chain) if with_chain else late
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
        depth, _limit, tol = self._caps2(ctx)
        # section 75: rounds beyond the current depth are dropped, so a
        # scenario whose depth was lowered agrees with one searched afresh
        rows = {rid: r for rid, r in rows.items() if int(r.get("level") or 1) <= depth
                or r.get("action") == "unsatisfied"}
        by_ref = {}
        for r in rows.values():
            by_ref.setdefault(r["demand_ref"], []).append(r)
        for lst in by_ref.values():
            lst.sort(key=lambda r: (int(r.get("level") or 1), str(r["id"])))
        late_map = _late_by_peg(res)
        # section 75: an unsatisfied row stands only while the demand is still
        # Partial and was given up beyond the tolerance in force
        for ref, lst in list(by_ref.items()):
            if any(r.get("action") == "unsatisfied" for r in lst):
                r = lst[-1]
                if not (self._partial(ctx, ref) and int(r.get("after_late") or 0) > tol):
                    for x in lst:
                        rows.pop(x["id"], None)
                    del by_ref[ref]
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
                if ref in by_ref:
                    ranked.append((-int(by_ref[ref][0].get("before_late") or 0), ref, True))
                else:
                    late, chain = late_map.get(ref, (0, []))
                    if late > 0 and chain:
                        ranked.append((-late, ref, False))
            ranked.sort()
            for neg, ref, done in ranked[:cap_d]:
                todo.append((neg, ref, done))
        todo.sort()
        keep_rows = sorted(rows.values(), key=lambda r: str(r["id"]))
        for _neg, ref, done in todo:
            prior = by_ref.get(ref, [])
            if any(r.get("action") == "unsatisfied" for r in prior):
                continue
            late, chain = late_map.get(ref, (0, []))
            top = self._top_node(ctx, ref)
            first_before = int(prior[0].get("before_late") or 0) if prior else late
            mine = []
            if done:
                # a decided demand goes on only where the last round improved it
                # and rounds are left (the depth was raised)
                last = prior[-1]
                level0 = int(last.get("level") or 1)
                if level0 < depth and last.get("action") and late > 0 and chain:
                    acted = {r["node"] for r in prior}
                    mine = self._search(ctx, ref, top, late, chain, acted, level0 + 1, depth, cap_c, keep_rows)
                cur_late = int(mine[-1]["after_late"]) if mine else late
            else:
                mine = self._search(ctx, ref, top, late, chain, set(), 1, depth, cap_c, keep_rows)
                cur_late = int(mine[-1]["after_late"]) if mine else late
            if cur_late > tol and top is not None and self._partial(ctx, ref) and (prior or mine or late > 0):
                # section 75: Partial planning gives the demand up -- it keeps
                # no other action (a substitute would leave phantom demand at
                # the lender) and the shape pass turns it into unmet
                for x in prior:
                    rows.pop(x["id"], None)
                mine = [self._row(ref, ("unsatisfied", top, "", None, 0.0), first_before, cur_late,
                                  len(prior) + len(mine) + 1, None)]
            for row in mine:
                rows[row["id"]] = row
            keep_rows = sorted(rows.values(), key=lambda r: str(r["id"]))
        return Decisions(rows={self.table: keep_rows})

    def _search(self, ctx, ref, top, late, chain, acted, level_from, depth, cap_c, keep_rows):
        """Rounds ``level_from``..``depth`` of the search for top demand
        ``ref`` (late ``late`` with late rows ``chain``); the rows it decides."""
        log = top is not None and self._rule(ctx, top, "MultiLevelSearchRule.LoggingRule") == "UnsatisfiedDemand"
        cur_late, cur_chain = late, chain
        acted = set(acted)
        mine = []
        for level in range(level_from, depth + 1):
            cands = self._candidates(ctx, ref, cur_chain, cap_c, top=top, skip=acted)
            best, best_late, best_chain = None, cur_late, None
            trials = [] if log else None
            for cand in cands:
                after, br_chain = self._evaluate(ctx, ref, cand, keep_rows + mine, with_chain=True)
                if trials is not None:
                    trials.append({"node": cand[1], "action": cand[0], "param": cand[2] or "",
                                   "late_days": int(after)})
                if after < best_late:
                    best, best_late, best_chain = cand, after, br_chain
            if best is None:
                if level == 1 and cur_chain:
                    # nothing helps: an empty row, so the demand is not searched again
                    node = sorted(cur_chain, key=lambda t: (-t[0], t[1]))[0][1]
                    mine.append(self._row(ref, ("", node, "", None, 0.0), cur_late, cur_late, level, trials))
                break
            mine.append(self._row(ref, best, cur_late, best_late, level, trials))
            acted.add(best[1])
            cur_late, cur_chain = best_late, best_chain or []
            if cur_late <= 0:
                break
        return mine
