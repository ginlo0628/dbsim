"""global_base: the types every global pass is built from (section 61.1, 63, 64).

``engine/passes/global_.py`` registers the passes and runs the settle loop; the
pass modules (global_capacity, global_substitution, global_allocation,
global_mls) subclass ``GlobalPass`` and return ``Decisions``. Keeping the base
types here lets a pass module import them without importing the registry that
imports the pass module -- no import cycle, and a pass can be unit-tested on
its own.

    class GlobalPass:
        name: str            # "capacity" / "substitution" / "allocation" / "mls"
        table: str           # the decision table it owns
        def cone(self, ctx, nodes) -> set[node]   # nodes sharing a resource with ``nodes``
        def run(self, ctx, nodes) -> Decisions    # rows for the nodes of the cone
        def equal(self, before, after) -> bool    # did the rows change?
        def nodes_of(self, row) -> set[node]      # the nodes one row is an input of
        def report(self, ctx, nodes)              # refresh derived output (CapacityLoad)

``PlanContext`` is what a global pass sees: the scenario, the index, the graph,
the live PlanResult and a PolicyContext for ``resolve``.
"""
from dataclasses import dataclass, field


@dataclass
class PlanContext:
    sc: object
    ix: object
    graph: object
    res: object
    today: str
    policy: dict = field(default_factory=dict)
    _pctx: object = None
    planner: object = None        # section 64.5: the live IncrementalPlanner, when there is one

    @property
    def pctx(self):
        """A PolicyContext over the current index (rebuilt when ``ix`` is)."""
        if self._pctx is None or self._pctx.ix is not self.ix:
            from engine.policy import PolicyContext
            self._pctx = PolicyContext(self.sc, self.ix)
        return self._pctx


@dataclass
class Decisions:
    """Rows a global pass wants written back, keyed by table."""
    rows: dict = field(default_factory=dict)       # table -> [row dict]

    def __bool__(self):
        return any(self.rows.values())


def _row_key(row):
    return tuple(sorted((k, round(v, 6) if isinstance(v, float) else v) for k, v in row.items()))


class GlobalPass:
    name = "noop"
    table = None

    def cone(self, ctx, nodes):
        return set()

    def run(self, ctx, nodes):
        return Decisions()

    def equal(self, before, after):
        return sorted(_row_key(r) for r in before) == sorted(_row_key(r) for r in after)

    def nodes_of(self, row):
        return set()

    def report(self, ctx, nodes):
        return None

    # ---- the decision table of the pass, restricted to a set of nodes ----

    def current(self, ctx, nodes):
        """This pass's rows that are an input of any node in ``nodes``."""
        if self.table is None or not ctx.sc.has_table(self.table):
            return []
        sc = ctx.sc
        out = []
        for i in sc.rows(self.table):
            r = sc.row_dict(self.table, i)
            if self.nodes_of(r) & nodes:
                out.append(r)
        return out

    def write(self, ctx, nodes, rows):
        """Replace the rows of ``nodes`` by ``rows`` (every other row is kept).
        Returns the nodes whose rows changed -- the ones to replan."""
        sc = ctx.sc
        keep, old = [], []
        for i in sc.rows(self.table):
            r = sc.row_dict(self.table, i)
            (old if self.nodes_of(r) & nodes else keep).append(r)
        before = {_row_key(r) for r in old}
        after = {_row_key(r) for r in rows}
        changed = set()
        for r in old:
            if _row_key(r) not in after:
                changed |= self.nodes_of(r)
        for r in rows:
            if _row_key(r) not in before:
                changed |= self.nodes_of(r)
        merged = sorted(keep + list(rows), key=lambda r: str(r.get("id")))
        sc.set_decisions(self.table, merged)
        return changed
