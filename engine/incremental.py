"""Incremental replan: recompute only the nodes a change can reach.

The planner caches dependent demand as dep[target][source] = [events]. When a
node is recomputed, its freshly exploded contribution is compared against the
cached one; children are only marked dirty when that contribution actually
changed, so an edit whose effect dies out after two levels stops there instead
of sweeping the whole network.

Candidates are walked in the graph's global topological order, which keeps the
result identical to a full plan -- the property tests in tests/test_incremental.py
assert exactly that after every mutation.
"""
from time import perf_counter

from core.graph import Graph
from data.registry import GOVERNS, PRODUCT_GROUP_DEFAULT_ID
from engine.mrp import TODAY, PlanResult, compute_node, get_index, plan, replan  # noqa: F401
from engine.passes import global_


def planner_shell(sc, graph, res, out_map, today=TODAY):
    """An IncrementalPlanner wrapped around a plan in progress (section 64.5:
    ``plan()`` hands it to the global passes so the multi-level search can
    branch and evaluate candidates with ``clone_planner``)."""
    ip = IncrementalPlanner(sc, today)
    ip.graph = graph
    ip.res = res
    ip._out = out_map
    ip._graph_epoch = sc.chain_epoch()
    return ip


class IncrementalPlanner:
    def __init__(self, sc, today=TODAY):
        self.sc = sc
        self.today = today
        self.graph = None
        self.res = None
        self.dirty = set()
        self._out = {}            # node -> set(targets it feeds)
        self._graph_epoch = None
        self.last = {}
        self.last_recomputed = []

    # ---------- baseline ----------

    def full(self):
        t0 = perf_counter()
        self.graph = Graph.build(self.sc)
        self._graph_epoch = self.sc.chain_epoch()
        self.res = plan(self.sc, self.graph, self.today)
        self._out = {}
        for tgt, srcs in self.res.dep.items():
            for src in srcs:
                self._out.setdefault(src, set()).add(tgt)
        self.dirty = set()
        self.last_recomputed = list(self.res.nodes)
        self.last = {"mode": "full", "recomputed": len(self.res.nodes),
                     "ms": round((perf_counter() - t0) * 1000, 3),
                     "total_nodes": len(self.graph.nodes), "skipped": 0, "nodes": []}
        return self.res

    # ---------- incremental ----------

    def invalidate(self, nodes):
        self.dirty |= {n for n in nodes if n}

    def _resync_graph(self):
        """Rebuild the graph when the scenario changed structurally."""
        ce = self.sc.chain_epoch()
        if ce == self._graph_epoch:
            return
        self.graph = Graph.build(self.sc)
        self._graph_epoch = ce
        live = self.graph.index
        for n in list(self.res.nodes):
            if n not in live:
                del self.res.nodes[n]
                self._out.pop(n, None)
        for n in self.graph.nodes:
            if n not in self.res.nodes:
                self.dirty.add(n)

    def recompute(self, clear=True):
        """Replan the dirty nodes and settle the global passes over their cone.
        ``clear=False`` (section 64.5: a multi-level search evaluation branch)
        keeps the decision rows the cone's nodes carry instead of replanning
        them decision-free first -- the branch asks "the current plan plus
        this candidate", not "the cold plan"."""
        if self.res is None:
            self.full()
            return dict(self.last)
        t0 = perf_counter()
        self._resync_graph()
        if not self.dirty:
            self.last_recomputed = []
            self.last = {"mode": "incremental", "recomputed": 0, "ms": 0.0,
                         "total_nodes": len(self.graph.nodes), "skipped": 0, "nodes": []}
            return dict(self.last)

        ix = get_index(self.sc)
        dirty = set(self.dirty)
        # section 63: the cone a global pass couples to the dirty nodes; its
        # decision-carrying nodes are cleared and replanned decision-free so
        # the iteration below starts where a cold plan starts
        forced = set()
        cone_nodes = dirty | self.graph.descendants(dirty)
        passes = global_.active()
        if passes:
            pctx = global_.PlanContext(sc=self.sc, ix=ix, graph=self.graph, res=self.res,
                                       today=self.today, planner=self)
            cone_nodes = global_.cone(pctx, dirty)
            if clear:
                forced = global_.decided_nodes(ix, cone_nodes)
                if forced and global_.clear_decisions(self.sc, cone_nodes):
                    ix = get_index(self.sc)
        done, ncand = replan(self.sc, self.graph, ix, self.res, dirty, self.today, self._out,
                             forced=forced)
        self.dirty.clear()
        if passes:
            self._settle(ix, cone_nodes, done)
        self.last_recomputed = done
        self.last = {"mode": "incremental", "recomputed": len(done),
                     "ms": round((perf_counter() - t0) * 1000, 3),
                     "total_nodes": len(self.graph.nodes),
                     "skipped": max(0, ncand - len(done)),
                     "nodes": done[:50]}
        return dict(self.last)

    def _settle(self, ix, cone_nodes, done):
        """Run the global passes to their fixed point over ``cone_nodes`` on the
        live result; nodes replanned on the way are appended to ``done``."""
        ctx = global_.PlanContext(sc=self.sc, ix=ix, graph=self.graph, res=self.res,
                                  today=self.today, planner=self)
        seen = set(done)

        def _replan(nodes):
            more, _n = replan(self.sc, self.graph, ctx.ix, self.res, set(), self.today,
                              self._out, forced=nodes)
            for m in more:
                if m not in seen:
                    seen.add(m)
                    done.append(m)
            return more
        return global_.settle(ctx, cone_nodes, _replan)

    def resettle(self):
        """Section 64 review: one settle from a decision-free start over the
        whole graph -- what ``plan()`` does after its node pass -- for a
        planner whose incremental steps ran inside ``global_.suspended()``
        (the section 46 replay). Every decision row is dropped, the nodes that
        carried one are replanned decision-free (their children follow through
        the dependent demand), then the passes iterate over every node. The
        plan is a deterministic function of the inputs, so the result equals
        the cold plan and therefore the plan the per-event path reaches.
        Returns the recompute statistics."""
        t0 = perf_counter()
        if self.res is None:
            self.full()
            return dict(self.last)
        self._resync_graph()
        if self.dirty:
            self.recompute()
        ix = get_index(self.sc)
        forced = global_.decided_nodes(ix)
        if global_.clear_decisions(self.sc):
            ix = get_index(self.sc)
        done, _n = replan(self.sc, self.graph, ix, self.res, set(), self.today, self._out,
                          forced=forced)
        if global_.active():
            self._settle(ix, set(self.graph.nodes), done)
        self.last_recomputed = done
        self.last = {"mode": "resettle", "recomputed": len(done),
                     "ms": round((perf_counter() - t0) * 1000, 3),
                     "total_nodes": len(self.graph.nodes), "skipped": 0, "nodes": done[:50]}
        return dict(self.last)

    def result(self):
        if self.res is None:
            self.full()
        return self.res

    # ---------- convenience ----------

    def _control_nodes(self, table, idx, col):
        """Nodes governed by one control row.

        A control row applies to a whole class of parts, demands or BOM rows, so
        it cannot be expressed as a single node key -- we widen the dirty set to
        exactly the class it governs rather than replanning everything.
        """
        from core.scenario import CONTROL_TABLES
        from engine.mrp import get_index

        if table not in CONTROL_TABLES or self.graph is None:
            return None
        if col == "value":
            return set(self.graph.nodes)          # the row now governs something else
        value = self.sc.get(table, idx, "value")
        if value is None:
            return set(self.graph.nodes)
        sc, ix = self.sc, get_index(self.sc)
        out = set()
        if table == "PartType":
            for node, pidx in ix.part.items():
                if sc.get("Part", pidx, "Type") == value:
                    out.add(node)
        elif table == "DemandType":
            # consumes_ceiling is read off IndependentDemand.OrderType, so the
            # class a DemandType row governs is the nodes carrying such orders
            for node, idxs in ix.demands.items():
                if any(sc.get("IndependentDemand", i, "OrderType") == value
                       for i in idxs):
                    out.add(node)
        elif table == "BOMType":
            for node, idxs in ix.boms.items():
                if any(sc.get("BillOfMaterial", i, "Type") == value
                       for i in idxs):
                    out.add(node)
        elif table == "ForecastCategory":
            # the role of a category moves rows between ceiling / demand / ignored
            # on every node that carries them; widen to everything
            return set(self.graph.nodes)
        elif table == "ConversionPolicy":
            return set()                          # steers conversion, not the plan
        elif table == "ProductGroup":
            # §60.3: a profile governs every node that resolves to the group,
            # through the SNP/JDP/CASDP map and where-used -- widen to everything
            return set(self.graph.nodes)
        elif table == "GlobalSetting":
            return set(self.graph.nodes)          # one row, every node reads it
        elif table == "AttributeMapType":
            return set(self.graph.nodes)          # section 74: rules are global
        elif table == "ConstraintType":
            # §63.1: every node loading a constraint of the type, and below
            for key, c in ix.constraints.items():
                if str(c.get("type")) == str(value):
                    out.update(ix.constraint_nodes.get(key, ()))
            return out | self._descendants(out)
        elif table == "AlternatePartType":
            # §63.2: both sides of every pair of the type, their parents (one
            # where-used level) and their descendants
            for r in ix.alt_pairs:
                if str(r.get("type")) == str(value):
                    out.update((r["primary"], r["substitute"]))
            for n in list(out):
                out.update(ix.where_used.get(n, ()))
            return out | self._descendants(out)
        elif table == "SubstituteGroupType":
            # §63.2: the assemblies whose BOM rows sit in a group of the type,
            # the components of those rows, and their descendants
            groups = {v for (v, _s), g in ix.sub_groups.items() if str(g.get("type")) == str(value)}
            if groups:
                for i in sc.rows("BillOfMaterial"):
                    g = sc.get("BillOfMaterial", i, "SubstituteGroup")
                    if g in (None, "") or str(g) not in groups:
                        continue
                    out.add(f'{sc.get("BillOfMaterial", i, "AssemblyName")}@'
                            f'{sc.get("BillOfMaterial", i, "AssemblySiteValue")}')
                    out.add(f'{sc.get("BillOfMaterial", i, "ComponentName")}@'
                            f'{sc.get("BillOfMaterial", i, "ComponentSiteValue")}')
            return out | self._descendants(out)
        else:
            # section 61.3 / 62.4 policy tables (OrderPolicy, SupplyType,
            # SupplyStatus, SafetyStockPolicy, OrderPriority): the nodes whose
            # governed rows carry the value -- the PartSource nodes of an
            # OrderPolicy, the parts of a SafetyStockPolicy, the nodes with a
            # receipt of that Type / Status, the nodes with demand of that priority.
            for gtable, gcol in GOVERNS.get(table, ()):
                if not sc.has_table(gtable):
                    continue
                for i in sc.rows(gtable):
                    if str(sc.get(gtable, i, gcol)) == str(value):
                        k = sc.node_key_for(gtable, i)
                        if k:
                            out.add(k)
        return out

    # ---------- §60.3: nodes whose product group a row can move ----------

    def _descendants(self, nodes):
        if self.graph is None or not nodes:
            return set()
        return self.graph.descendants(nodes)

    def _grouped(self):
        """True once any ProductGroup row besides the fallback exists: only
        then can a node's resolved group (and so its profile) change at all."""
        return any(g != PRODUCT_GROUP_DEFAULT_ID for g in get_index(self.sc).profiles)

    def _map_dependents(self, node):
        """Nodes that resolve their group through SNPtoJDPtoCASDP to ``node``'s
        part name: its JDPs and their SNPs when it is a CASDP, its SNPs when it
        is a JDP (the reverse of §60.1 step 2)."""
        if not node:
            return set()
        ix = get_index(self.sc)
        name = node.partition("@")[0]
        names = set(ix.snps_of_jdp.get(name, ()))
        for jdp in ix.jdps_of_casdp.get(name, ()):
            names.add(jdp)
            names.update(ix.snps_of_jdp.get(jdp, ()))
        out = set()
        for n in names:
            out.update(ix.name_nodes.get(n, ()))
        return out

    def _row_nodes(self, table, idx):
        """Nodes one row touches as the scenario sees it right now, widened to
        everything whose product group can change with the row (§60.3):

        - BillOfMaterial: the assembly and the component; when a non-default
          group exists, the component's graph descendants too, because they
          resolve their group through where-used (a re-parented component
          moves its whole subtree to another group);
        - SNPtoJDPtoCASDP: the nodes of the SNP / JDP / CASDP names and their
          descendants (the map is step 2 of group resolution);
        - Site: every node at the site (§62.4 Site.Calendar); Calendar: the
          whole graph; YieldValue / SNPTimePhasedLeadTimeValue: their node
          (through node_key_for).

        Called before and after a write, so both the old and the new homes of a
        moved row are covered.
        """
        sc = self.sc
        out = set()
        k = sc.node_key_for(table, idx)
        if k:
            out.add(k)
        if table == "Site":
            # §62.4: Site.Calendar steers the lead-time arithmetic of every
            # node at the site
            ix = get_index(sc)
            site = sc.get("Site", idx, "Value")
            if site in (None, ""):
                site = sc.get("Site", idx, "id")
            out |= {n for n, p in ix.part.items() if sc.get("Part", p, "Site") == site}
        elif table in ("Calendar", "AttributeMap"):
            # §62.4: a calendar is named by GlobalSetting / Site rows anywhere;
            # §74: an attribute rule applies to every node's demand
            if self.graph is not None:
                out |= set(self.graph.nodes)
        elif table == "BillOfMaterial":
            comp = (f'{sc.get(table, idx, "ComponentName")}@'
                    f'{sc.get(table, idx, "ComponentSiteValue")}')
            out.add(comp)
            if self._grouped():
                out |= self._descendants({comp})
        elif table in ("Constraint", "ConstraintAvailable", "SourceConstraint"):
            # §63.1: every node loading the constraint, and below. For a
            # SourceConstraint row the constraint it names is read as the
            # scenario sees it NOW: before the write that is the constraint
            # the node leaves, after it the one it joins, and apply_delete
            # seeds before deleting -- so the nodes still loading the old
            # constraint are replanned too and their deferrals, decided with
            # the departed load, do not outlive it (review of section 63)
            ix = get_index(sc)
            if table == "SourceConstraint":
                key = f'{sc.get(table, idx, "ConstraintName")}@{sc.get(table, idx, "ConstraintSite")}'
            else:
                name = sc.get(table, idx, "Name" if table == "Constraint" else "ConstraintName")
                key = f'{name}@{sc.get(table, idx, "Site")}'
            nodes = set(ix.constraint_nodes.get(key, ()))
            out |= nodes | self._descendants(nodes)
        elif table == "AlternatePart":
            sub = sc.get(table, idx, "SubstitutePartName")
            site = sc.get(table, idx, "SubstitutePartSite")
            if sub is not None and site is not None:
                out.add(f"{sub}@{site}")
        elif table == "SubstituteGroup":
            # §63.2: the assemblies (and components) whose BOM rows name the group
            value = sc.get(table, idx, "Value")
            if value not in (None, ""):
                for i in sc.rows("BillOfMaterial"):
                    if str(sc.get("BillOfMaterial", i, "SubstituteGroup")) == str(value):
                        out.add(f'{sc.get("BillOfMaterial", i, "AssemblyName")}@'
                                f'{sc.get("BillOfMaterial", i, "AssemblySiteValue")}')
                        out.add(f'{sc.get("BillOfMaterial", i, "ComponentName")}@'
                                f'{sc.get("BillOfMaterial", i, "ComponentSiteValue")}')
        elif table == "SNPtoJDPtoCASDP":
            ix = get_index(sc)
            nodes = set()
            for c in ("SNP", "JDP", "CASDP"):
                name = sc.get(table, idx, c)
                if name:
                    nodes.update(ix.name_nodes.get(name, ()))
                    # a JDP resolves to the first CASDP with a group among ALL
                    # its map rows, so editing one row can regroup the SNPs and
                    # JDPs that reach the same JDP / CASDP through other rows
                    if c in ("JDP", "CASDP"):
                        nodes |= self._map_dependents(f"{name}@")
            out |= nodes | self._descendants(nodes)
        return out

    def _seeds_for(self, table, idx, col, before=()):
        """Nodes one row edit can reach: ``before`` holds the row's nodes as
        seen before the write (``_row_nodes``), the rest is read off the row
        as it is now. Descendants are taken from the current structure, so the
        graph is resynced first when the write was structural."""
        from core.scenario import CONTROL_TABLES

        if table in CONTROL_TABLES:
            return set(self._control_nodes(table, idx, col) or ())
        if self.res is not None:
            self._resync_graph()
        seeds = set(before) | self._row_nodes(table, idx)
        if table == "Part" and col == "ProductGroup1":
            # §60.1: components resolve their group through where-used and
            # JDPs / SNPs through the map, so a regrouped node can change the
            # profile of everything below it and of everything mapped to it
            seeds |= self._map_dependents(self.sc.node_key_for("Part", idx))
            seeds |= self._descendants(seeds)
        return seeds

    def apply_change(self, table, idx, col, value):
        """Write through the scenario and invalidate what it touches.

        Transactional: when the replan raises (a value the engine cannot
        digest, say a date that is not ISO), the cell is restored -- dropped
        from the overlay if this scenario had not overridden it, otherwise put
        back to its previous override -- the same nodes are replanned with the
        old value, and the error is re-raised. The overlay never keeps a
        poisoned cell, so the next edit and a later commit still work.
        """
        from core.scenario import CONTROL_TABLES

        sc = self.sc
        d = sc.overlay.get((table, col))
        had = d is not None and idx in d
        old = d[idx] if had else None
        before = set() if table in CONTROL_TABLES else self._row_nodes(table, idx)
        sc.set(table, idx, col, value)
        seeds = self._seeds_for(table, idx, col, before)
        try:
            self.invalidate(seeds)
            return self.recompute()
        except Exception:
            if had:
                sc.set(table, idx, col, old)
            else:
                sc.unset(table, idx, col)
            try:
                self.invalidate(seeds | self._seeds_for(table, idx, col, before))
                self.recompute()
            except Exception:                 # noqa: BLE001 - report the original error
                pass
            raise

    def apply_insert(self, table, row):
        """Insert one row through the scenario and replan what it can reach
        (the same widening as a cell edit: a BOM row re-parents its component,
        a map row regroups its SNP / JDP). Returns (idx, recompute stats)."""
        idx = self.sc.insert(table, row)
        self.invalidate(self._seeds_for(table, idx, None))
        return idx, self.recompute()

    def apply_delete(self, table, idx):
        """Delete one row through the scenario and replan what it touched, as
        seen before the delete (with the row's edges still in the graph)."""
        seeds = self._seeds_for(table, idx, None)
        self.sc.delete(table, idx)
        self.invalidate(seeds)
        return self.recompute()
