"""The per-node planning pipeline (CONTRACTS.md section 61.1).

``engine.mrp.compute_node`` is a chain of fixed-order passes, one module each:

    prepare   engine/passes/prepare.py   node context: primary source, lead / yield /
                                         lot rules, safety stock, on hand, part-type
                                         switches, product-group profile, calendar
    shape     engine/passes/shape.py     demand and supply events: orders, demand-role
                                         forecast, ceiling consumption, receipts,
                                         dependent demand -> one sorted event list
    net       engine/passes/net.py       the day-by-day netting loop that raises
                                         lot-sized planned orders (``lot_size`` lives here)
    explode   engine/passes/explode.py   BOM and Transfer explosion of the planned orders
    global    engine/passes/global_.py   network-wide passes (``GLOBAL_PASSES``: capacity and
                                         substitution since v16, section 63) iterated after
                                         the node passes; they write DECISION rows the node
                                         passes read (ConstraintDeferral, SubstitutionDecision)
    promise   engine/passes/promise.py   capable-to-promise (engine/ctp.py re-exports it)
    publish   engine/calc_tables.py      materialisation; untouched by the pipeline

THE NODE-LOCALITY RULE. Every node pass (prepare, shape, net, explode) is a pure
function of one ``NodeContext``: the node's own rows, the dependent demand its
parents handed down, and the policy it resolves. A node pass MUST NOT read
another node's result, planned orders or events. This is what makes the
incremental planner equivalent to a cold full plan by construction: when a
node's inputs are unchanged its output is unchanged, so the planner may skip
it. Anything that needs to look across nodes (pegging, allocation, pooling,
capacity levelling) is a *global* pass and goes through ``global_.GLOBAL_PASSES``,
whose ``cone`` method declares which nodes it may touch.

Passes communicate only through the ``NodeContext`` fields they are documented
to fill; the order of the chain is fixed and ``compute_node`` is the only
caller.
"""
from engine.passes.context import EPS, KIND_ORDER, TODAY, NodeContext, Row, num, to_date  # noqa: F401
