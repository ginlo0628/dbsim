"""The policy resolver (CONTRACTS.md section 61.2).

    resolve(knob, *, node=None, part_row=None, source_row=None, order_row=None,
            bom_row=None, fc_row=None, sr_row=None, oh_row=None, site_row=None, ctx) -> value

One function answers "what is the value of this switch for this node / row?"
for every knob in data/knobs.py, in one fixed order of precedence:

  (1) a row-level column -- the knob lives on an input table (Part, PartSource,
      IndependentDemand, BillOfMaterial, ForecastDetail, ScheduledReceipt,
      OnHand, Site): the cell of the row passed in, else the built-in default;
  (2) the ProductGroup profile -- the knob is a ProductGroup column: the
      normalised profile of the node (``Index.profile_of``), which already
      falls back to the ``default`` row and then to the built-in defaults;
  (3) a policy control row -- the knob is a column of PartType, DemandType,
      BOMType, ForecastCategory, OrderPolicy, SupplyType, SupplyStatus,
      SafetyStockPolicy or OrderPriority: the row whose ``value`` equals the
      governed cell of the row passed in (GOVERNS: PartType <- Part.Type, ...);
  (4) the single GlobalSetting / ConversionPolicy row (id "default");
  (5) the registry's built-in default, which is the v13 behaviour. A missing
      row, a missing table or a blank cell all end here, so an unconfigured
      switch never changes a number.

Results are cached on ``ctx.policy`` keyed by (knob, governed value), so a
node pays for each lookup once; row-level knobs (tier 1) are not cached
because their value is the row's own cell.

``ctx`` is the NodeContext of a node pass, or a ``PolicyContext`` for code
that runs outside a node (demand conversion, the CASD table, the Balance
view). Both expose ``ix`` (the engine index with ``ctl`` and ``profile_of``)
and ``policy`` (the cache).
"""
from data.knobs import CONTROL_TABLES, KNOBS, SINGLE_ROW_ID

# which keyword argument carries the row of each input table (section 63 adds
# the capacity / substitution master tables)
_ROW_KW = {"Part": "part_row", "PartSource": "source_row", "IndependentDemand": "order_row",
           "BillOfMaterial": "bom_row", "ForecastDetail": "fc_row",
           "ScheduledReceipt": "sr_row", "OnHand": "oh_row", "Site": "site_row",
           "Constraint": "constraint_row", "AlternatePart": "alt_row",
           "SubstituteGroup": "sg_row", "AttributeMap": "am_row"}


class PolicyContext:
    """Minimal resolver context for code that is not a node pass.

    ``ctl`` comes from the index when one is given, else is built from the
    scenario's control tables (cheap: they hold a few hundred rows at most).
    ``ctl={}`` means "no control rows at all" and is what callers pass to
    reproduce the pre-control-layer behaviour exactly.
    """

    __slots__ = ("sc", "ix", "_ctl", "policy", "node")

    def __init__(self, sc=None, ix=None, ctl=None, node=None):
        self.sc = sc
        self.ix = ix
        self._ctl = ctl
        self.policy = {}
        self.node = node

    @property
    def ctl(self):
        if self._ctl is None:
            if self.ix is not None and getattr(self.ix, "ctl", None) is not None:
                self._ctl = self.ix.ctl
            elif self.sc is not None:
                from engine.mrp import build_control
                self._ctl = build_control(self.sc)
            else:
                self._ctl = {}
        return self._ctl

    def profile_of(self, node):
        if self.ix is not None:
            return self.ix.profile_of(node)
        from engine.mrp import DEFAULT_PROFILE
        return DEFAULT_PROFILE


def _ctl_of(ctx):
    ctl = getattr(ctx, "ctl", None)
    if ctl is not None:
        return ctl
    ix = getattr(ctx, "ix", None)
    return (getattr(ix, "ctl", None) or {}) if ix is not None else {}


def _profile_of(ctx, node):
    own = getattr(ctx, "profile", None)
    if own is not None and (node is None or node == getattr(ctx, "node", None)):
        return own
    node = node if node is not None else getattr(ctx, "node", None)
    prof_fn = getattr(ctx, "profile_of", None)
    if prof_fn is not None:
        return prof_fn(node)
    return ctx.ix.profile_of(node)


def resolve(knob, *, node=None, part_row=None, source_row=None, order_row=None, bom_row=None,
            fc_row=None, sr_row=None, oh_row=None, site_row=None, constraint_row=None,
            alt_row=None, sg_row=None, am_row=None, ctx=None):
    spec = KNOBS[knob]
    table, col = spec.table, spec.column
    rows = {"Part": part_row, "PartSource": source_row, "IndependentDemand": order_row,
            "BillOfMaterial": bom_row, "ForecastDetail": fc_row, "ScheduledReceipt": sr_row,
            "OnHand": oh_row, "Site": site_row, "Constraint": constraint_row,
            "AlternatePart": alt_row, "SubstituteGroup": sg_row, "AttributeMap": am_row}
    if ctx is not None:
        if rows["Part"] is None:
            rows["Part"] = getattr(ctx, "part_row", None)
        if rows["PartSource"] is None:
            rows["PartSource"] = getattr(ctx, "source_row", None)
        if rows["Site"] is None:
            rows["Site"] = getattr(ctx, "site_row", None)

    meta = CONTROL_TABLES.get(table)
    # (1) row-level column
    if meta is None:
        row = rows.get(table)
        if row is not None:
            v = row.get(col)
            if v is not None and v != "":
                return v
        return spec.default

    # (2) product-group profile (already normalised and defaulted)
    if table == "ProductGroup":
        return _profile_of(ctx, node)[col]

    # (3) / (4) a control row keyed by the governed value (or the single row)
    if meta.single:
        gv = SINGLE_ROW_ID
    else:
        gv = None
        for t, c in meta.governs:
            r = rows.get(t)
            if r is not None:
                gv = r.get(c)
                if gv is not None:
                    break
    cache = getattr(ctx, "policy", None)
    key = (knob, gv)
    if cache is not None and key in cache:
        return cache[key]

    trows = _ctl_of(ctx).get(table) or {}
    row = None
    if meta.single:
        row = trows.get(SINGLE_ROW_ID)
        if row is None and trows:
            row = next(iter(trows.values()))
    elif gv is not None:
        row = trows.get(gv)
        if row is None:
            row = trows.get(str(gv))
    v = row.get(col) if row is not None else None
    if v is None or v == "":
        v = spec.default_for(gv)                    # (5) built-in default
    if cache is not None:
        cache[key] = v
    return v


def resolve_all(table, ctx, **rows):
    """{knob name: value} for every knob of one control table (used by
    conversion.load_policy and the knobs API)."""
    out = {}
    for spec in KNOBS.values():
        if spec.table == table:
            out[spec.name] = resolve(spec.name, ctx=ctx, **rows)
    return out
