"""global: the hook for network-wide passes (section 61.1, section 63, section 64).

A node pass may not look across nodes (see the package docstring). Anything
that must -- capacity levelling, substitution, allocation, multi-level search
-- is a ``GlobalPass`` registered in ``GLOBAL_PASSES``. The base types live in
``engine/passes/global_base.py`` so the pass modules import them without a
cycle; this module re-exports them.

DECISIONS AS DATA (section 63). A global pass never edits the plan. It writes
its decisions as rows of a PLANNING table of the scenario (``ConstraintDeferral``,
``SubstitutionDecision``, ``AllocationDecision``, ``MlsDecision``) and the node
passes read those rows as input, so a node's plan stays a pure function of its
NodeContext. ``plan()`` and ``IncrementalPlanner.recompute()`` therefore run

    node passes -> settle(): for up to GlobalSetting.ConstraintIterations rounds
        every pass computes its decisions from the current plan;
        a pass whose rows changed writes them and the nodes they touch are
        replanned (with their descendants); no change anywhere -> stop

The incremental planner replans only ``cone(ctx, dirty)``: the dirty nodes,
their descendants and -- closed transitively -- every node that shares a
Constrained constraint, an active alternate pair, an allocation parent or an
MLS decision with them. Nodes of the cone that carry decisions are cleared and
replanned decision-free first, so the cone starts exactly where a cold plan
starts and reaches the same fixed point (tests/conftest.assert_plans_equal plus
assert_decisions_equal).

SUSPENSION (section 64 review). ``with suspended():`` makes ``active()`` return
no pass at all: incremental recomputes inside the block run the node passes
only and leave the decision rows alone. The section 46 replay uses it to
re-apply a generation's events cheaply and then calls
``IncrementalPlanner.resettle()`` once per restored scenario -- one settle from
a decision-free start over the whole graph, which is exactly what ``plan()``
does, so the result is the cold plan.
"""
from contextlib import contextmanager

from engine.passes.context import num
from engine.passes.global_base import Decisions, GlobalPass, PlanContext, _row_key  # noqa: F401

GLOBAL_PASSES = []          # filled below (section 63: capacity, substitution; 64: allocation, mls)

_SUSPENDED = [0]


@contextmanager
def suspended():
    """Run the block with every global pass switched off (see module docstring)."""
    _SUSPENDED[0] += 1
    try:
        yield
    finally:
        _SUSPENDED[0] -= 1


def is_suspended():
    return _SUSPENDED[0] > 0


def active():
    """The passes the planner runs right now: all of them, or none inside
    ``suspended()``."""
    return () if _SUSPENDED[0] else GLOBAL_PASSES


def decision_tables():
    return [gp.table for gp in GLOBAL_PASSES if gp.table]


def clear_decisions(sc, nodes=None):
    """Drop the scenario's decision rows: all of them (a cold plan) or the ones
    that are an input of a node in ``nodes`` (an incremental cone). Returns
    True when anything was dropped. Works on every registered table whether
    or not the passes are suspended: the rows are data of the scenario."""
    changed = False
    for gp in GLOBAL_PASSES:
        if gp.table is None or not sc.has_table(gp.table):
            continue
        if nodes is None:
            changed = sc.set_decisions(gp.table, []) or changed
            continue
        keep = []
        for i in sc.rows(gp.table):
            r = sc.row_dict(gp.table, i)
            if not (gp.nodes_of(r) & nodes):
                keep.append(r)
        changed = sc.set_decisions(gp.table, keep) or changed
    return changed


def decided_nodes(ix, nodes=None):
    """The nodes (of ``nodes``, default all) that currently carry a decision row."""
    keys = (set(ix.deferrals) | set(ix.sub_from) | set(ix.sub_to)
            | set(getattr(ix, "allocations", {}) or {}) | set(getattr(ix, "mls_nodes", ()) or ()))
    if nodes is None:
        return keys
    return {n for n in nodes if n in keys}


def _ancestors(g, nodes):
    out = set()
    stack = [n for n in nodes if n in g.edges_up]
    while stack:
        n = stack.pop()
        for p in g.edges_up.get(n, ()):
            if p not in out:
                out.add(p)
                stack.append(p)
    return out


def cone(ctx, dirty):
    """The nodes an incremental replan of ``dirty`` must cover so that it
    starts exactly where a cold plan starts: the dirty nodes, their
    descendants and, transitively, (a) every node a registered pass couples to
    them (same Constrained constraint, same active pair, same allocation
    parent, same MLS decision) with its descendants, and (b) every ANCESTOR of
    the cone that carries a decision, with its descendants -- a cold plan
    replans that ancestor decision-free in round one, so the cone's inputs
    match only when it does too. Nodes outside the cone then hold
    decision-free plans (no decided ancestor) that no round of the iteration
    changes, in either path."""
    g = ctx.graph
    cone_nodes = set(dirty) | g.descendants(dirty)
    passes = active()
    if not passes or len(cone_nodes) >= len(g.nodes):
        return cone_nodes
    decided = decided_nodes(ctx.ix)
    while True:
        extra = set()
        for gp in passes:
            extra |= gp.cone(ctx, cone_nodes)
        if decided:
            extra |= _ancestors(g, cone_nodes) & decided
        extra -= cone_nodes
        if not extra:
            return cone_nodes
        cone_nodes |= extra | g.descendants(extra)


def iterations(ctx):
    from engine.policy import resolve
    try:
        n = int(num(resolve("GlobalSetting.ConstraintIterations", ctx=ctx.pctx), 5))
    except (TypeError, ValueError):
        n = 5
    return max(1, min(20, n))


def settle(ctx, cone_nodes, replan):
    """Section 63: iterate global passes over ``cone_nodes`` until no pass
    changes its decision rows or the iteration cap is hit. ``replan(nodes)``
    recomputes the given nodes (and what their explosions reach) on the live
    result. Returns {"iterations": n, "changed": [nodes per round]}."""
    from engine.mrp import get_index

    stats = {"iterations": 0, "changed": []}
    passes = active()
    if not passes or not cone_nodes:
        return stats
    cone_nodes = set(cone_nodes)
    cap = iterations(ctx)
    capped = False
    for k in range(cap):
        stats["iterations"] += 1
        results = [(gp, gp.run(ctx, cone_nodes)) for gp in passes]
        changed = set()
        for gp, dec in results:
            if gp.table is None:
                continue
            after = dec.rows.get(gp.table, [])
            before = gp.current(ctx, cone_nodes)
            if gp.equal(before, after):
                continue
            changed |= gp.write(ctx, cone_nodes, after)
        if not changed:
            break
        stats["changed"].append(sorted(changed))
        ctx.ix = get_index(ctx.sc)          # the decision index the node passes read
        replan(changed)
        capped = k == cap - 1
    if capped:
        # the last round replanned after its passes ran: refresh the derived
        # output (CapacityLoad) from the final plan
        for gp in passes:
            gp.report(ctx, cone_nodes)
    return stats


def run_all(ctx, dirty=None):
    """Run every registered global pass over its cone without writing anything
    back. Returns {pass name: Decisions}; empty when nothing is registered."""
    out = {}
    passes = active()
    if not passes:
        return out
    dirty = set(dirty or ())
    for gp in passes:
        nodes = gp.cone(ctx, dirty) | dirty
        out[gp.name] = gp.run(ctx, nodes)
    return out


# section 63 / 64: the registered passes (imported last: they subclass GlobalPass)
from engine.passes.global_allocation import AllocationPass  # noqa: E402
from engine.passes.global_capacity import CapacityPass  # noqa: E402
from engine.passes.global_mls import MlsPass  # noqa: E402
from engine.passes.global_substitution import SubstitutionPass  # noqa: E402

GLOBAL_PASSES[:] = [CapacityPass(), SubstitutionPass(), AllocationPass(), MlsPass()]
