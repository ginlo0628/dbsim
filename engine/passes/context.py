"""NodeContext: everything one node pass is allowed to see (section 61.1).

The context is built once per ``compute_node`` call and handed through the
chain prepare -> shape -> net -> explode. Each pass fills the fields listed in
its docstring and reads only what earlier passes filled plus the node's own
rows. ``policy`` is the per-node cache of ``engine.policy.resolve``.

v15 (section 62) adds the wave-1 parameters prepare resolves for the later
passes -- lot caps, the planning time fence, the safety stock rules, the
safety lead time, the working-day calendar, the time-phased lookups and the
forecast consumption window -- and the two hooks the spec names:
``source_for(day)`` (effectivity-aware primary source) and ``offset(iso, days)``
(working-day arithmetic when a calendar applies). ``source_on(iso)`` is the
per-order view of the first hook: with GlobalSetting.SourceEffectivity = Y
the source of a planned order is the one effective on its due date, so its
lead time, its yield and the Transfer targets it feeds follow that row.
"""
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from datetime import date, timedelta

def _today_from_env(default="2026-10-08"):
    """The planning date. ``DELTASIM_TODAY=YYYY-MM-DD`` overrides the built-in
    constant for the whole process (a real data set is planned at its export
    date; the synthetic presets and the golden digests stay at the default). A
    malformed value is ignored, never fatal."""
    import os
    v = (os.environ.get("DELTASIM_TODAY") or "").strip()
    if not v:
        return default
    try:
        return date.fromisoformat(v[:10]).isoformat()
    except ValueError:
        return default


TODAY = _today_from_env()
EPS = 1e-9
# receipts first, then planned orders, then demand on the same day; a scrap
# (section 63.4: a lot expiring that day) is written off before anything else;
# an unmet event (section 64.2: demand the allocation pass could not serve) is
# a record, not a quantity the netting applies
KIND_ORDER = {"scrap": -1, "receipt": 0, "planned": 1, "demand": 2, "unmet": 3}
# event kinds the netting applies to the balance
BALANCE_KINDS = frozenset({"scrap", "receipt", "planned", "demand"})
# planned rows that are records of an uncovered shortage, not supply (section
# 62.5 no_orders, section 64.6 kanban): never exploded, never counted as orders
# (section 74 attribute: no PartSource has qualifying attributes)
GAP_EXCEPTIONS = frozenset({"no_orders", "kanban", "attribute"})

_date_memo = {}


def to_date(iso):
    """ISO string -> date, memoised (the same few hundred dates recur)."""
    v = _date_memo.get(iso)
    if v is None:
        v = date.fromisoformat(str(iso)[:10])
        _date_memo[iso] = v
    return v


def num(v, default=0.0):
    if v is None or v == "":
        return default
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def workdays_back(cal, d, n):
    """The ``n``-th working day strictly before ``d`` on ``cal`` (a sorted list
    of working-day dates). Days the calendar does not cover are calendar days,
    so a lead time that runs off the start of the calendar still lands."""
    k = bisect_left(cal, d)          # working days strictly before d
    j = k - n
    if j >= 0:
        return cal[j]
    if not cal:
        return d - timedelta(days=n)
    return cal[0] - timedelta(days=-j)


def workdays_fwd(cal, d, n):
    """The ``n``-th working day strictly after ``d`` on ``cal`` (the inverse of
    ``workdays_back``; days past the calendar's end are calendar days)."""
    k = bisect_right(cal, d)         # index of the first working day after d
    j = k + n - 1
    if j < len(cal):
        return cal[j]
    if not cal:
        return d + timedelta(days=n)
    return cal[-1] + timedelta(days=j - len(cal) + 1)


def latest_at(series, d):
    """``series`` is a sorted list of (date, value); the value of the latest
    entry dated at or before ``d``, or None."""
    if not series:
        return None
    i = bisect_right(series, (d, float("inf")))
    return series[i - 1][1] if i > 0 else None


class Row:
    """A lazy view of one row for the policy resolver: ``.get(col)`` reads the
    cell through the scenario only when asked, so hot loops pay for the columns
    they touch rather than for a full row_dict."""

    __slots__ = ("sc", "table", "idx")

    def __init__(self, sc, table, idx):
        self.sc = sc
        self.table = table
        self.idx = idx

    def get(self, col, default=None):
        v = self.sc.get(self.table, self.idx, col)
        return default if v is None else v

    def __repr__(self):
        return f"<Row {self.table}[{self.idx}]>"


@dataclass
class NodeContext:
    sc: object
    node: str
    ix: object
    today: str = TODAY
    dep_demand: list = field(default_factory=list)
    pidx: int = None

    # ---- filled by prepare ----
    sidx: int = None              # primary PartSource row, or None
    site_idx: int = None          # the node's Site row, or None
    lead: int = 0
    yld: float = 1.0
    min_q: float = 0.0
    mult_q: float = 0.0
    safety: float = 0.0           # Part.SafetyStock (FixedQuantity), 0 when switched off
    onhand: float = 0.0
    plan_node: bool = True        # PartType.ProcessingRule != Ignore
    may_explode: bool = True      # PartType.ExplodeRule != Never
    profile: dict = None          # normalised ProductGroup profile
    policy: dict = field(default_factory=dict)   # resolve() cache
    # section 62.2 order policy
    max_q: float = 0.0            # PartSource.MaximumQty when MaximumUsage = Use, else 0
    lot_last: bool = True         # OrderPolicy.LotSizeLastOrder
    days_supply: int = 0          # OrderPolicy.DaysSupply
    gen_rule: str = "AnyTime"     # OrderPolicy.OrderGenerationRule
    mps: bool = False             # PartType.ProcessingRule == MPS
    ptf_date: object = None       # date per OrderPolicy.PTFRule, or None
    fence: object = None          # earliest allowed receipt date (MPS / AfterPTF), or None
    # section 62.2 safety stock
    ss_off: bool = False          # a SafetyStockRule of Ignore (either table)
    ss_rule: str = "Always"
    ss_qty_rule: str = "FixedQuantity"
    ss_date_rule: str = "Always"
    ss_days: int = 0
    ss_pct: float = 0.0
    safety_lead: int = 0          # Part.SafetyLeadTime when PartType.UseSafetyLeadTime = Y
    # section 62.2 lead-time arithmetic
    calendar: object = None       # sorted working-day dates, or None (= calendar days)
    tp_lead: object = None        # sorted [(date, lead)] when UseTimePhasedLeadTime = Y
    tp_yield: object = None       # {item: sorted [(date, value)]} when UseTimePhasedYield = Y
    yield_ignore: bool = False    # OrderPolicy.YieldUsage == Ignore
    source_eff: bool = False      # GlobalSetting.SourceEffectivity == Y
    src_memo: dict = field(default_factory=dict)   # due date -> (sidx, lead, yield)
    # section 62.1 demand shaping
    commit_high: bool = False     # PartType.CommitLevel == High
    cons_order: str = "Normal"    # PartType.ForecastConsumptionOrder
    before: int = 0               # Part.BeforeForecastInterval (months)
    after: int = 0                # Part.AfterForecastInterval (months)
    dtf_rule: str = "Ignore"      # PartType.DTFRule
    dtf_days: int = 0             # Part.DemandTimeFence
    # section 63.4 expiry
    expiry: bool = False          # PartType.ExpiryRule == Use
    msl: int = 0                  # Part.MinimumShelfLife (days)
    layers: list = field(default_factory=list)   # on-hand lot layers [(expiry|None, qty)]
    # section 64.3 pools (PartType.PoolRule = Net): node#pool sub-netting
    pool_rule: bool = False       # PartType.PoolRule == Net
    pool_flow: bool = False       # PartType.PoolFlowToCommon == Net
    pool_default: str = ""        # Part.Pool: the pool of blank rows, dependent demand, safety stock
    onhand_pools: dict = field(default_factory=dict)   # pool -> opening balance (pool_rule only)
    layers_pools: dict = field(default_factory=dict)   # pool -> lot layers (pool_rule + expiry)
    # section 64.6 kanban (OrderPolicy.MaximumUsage = Kanban) and the days-supply rule
    kanban_qty: float = 0.0       # PartSource.KanbanBinQty (0 = no kanban)
    kanban_bins: int = 0          # PartSource.KanbanBins (0 = no cap)
    ds_rule: str = "FromDemand"   # OrderPolicy.DaysSupplyRule
    # section 64.5 multi-level search (MultiLevelSearchRule of the part)
    mls_use: bool = False         # MultiLevelSearchRule.ProcessingRule == Use
    mls_sync: bool = False        # ... and SynchronizationRule == PlanToAvailableDate
    mls_release_early: set = field(default_factory=set)   # demand refs whose late orders waive fence / deferral
    # section 74 attribute-based planning
    attr_rules: object = None     # engine.passes.attributes.Rules, or None (no usable AttributeMap row)
    attr_rule: bool = False       # PartType.AttributeRule == Net (eligibility is checked)
    attr_excess_use: bool = False # PartType.AttributeExcessRule == Use
    attr_flow: bool = False       # PartType.AttributeFlowToCommon == Forecast
    attr_fc: bool = False         # forecast consumption by attribute applies to this node

    # ---- filled by shape ----
    events: list = field(default_factory=list)   # sorted input events
    casd: list = field(default_factory=list)     # ceiling consumption rows
    raw_demand: dict = None       # (ref, date) -> qty before substitution decisions (section 63.2)
    unmet: float = 0.0            # section 64.2: demand the allocation pass left unmet (sum of unmet events)

    # ---- filled by net ----
    out: list = field(default_factory=list)      # events incl. planned receipts
    planned: list = field(default_factory=list)
    safety_series: dict = field(default_factory=dict)   # day -> safety target in force
    safety_pre: list = field(default_factory=list)      # [(from_iso, target)] before the first event day (section 63.2)
    scrap: float = 0.0            # section 63.4: total quantity scrapped on expiry
    attr_alloc: list = field(default_factory=list)      # section 74: AttributeAllotment rows
    resched: list = field(default_factory=list)         # section 79.1: reschedule recommendations

    # ---- filled by explode ----
    explode: dict = field(default_factory=dict)  # child node -> [demand events]

    # ---- row views for the resolver ----
    @property
    def part_row(self):
        return Row(self.sc, "Part", self.pidx) if self.pidx is not None else None

    @property
    def source_row(self):
        return Row(self.sc, "PartSource", self.sidx) if self.sidx is not None else None

    @property
    def site_row(self):
        return Row(self.sc, "Site", self.site_idx) if self.site_idx is not None else None

    def part(self, col):
        return self.sc.get("Part", self.pidx, col)

    def source(self, col):
        if self.sidx is None:
            return None
        return self.sc.get("PartSource", self.sidx, col)

    # ---- hooks (section 61.1 prepare; section 62.3 fills them in) ----
    def source_effective(self, idx, day=None):
        """Is PartSource row ``idx`` usable on ``day`` (default today)? Always
        when GlobalSetting.SourceEffectivity = N; otherwise EffectiveInDate <=
        day < EffectiveOutDate with a blank date meaning open."""
        if not self.source_eff:
            return True
        day = str(day or self.today)[:10]
        sc = self.sc
        d_in = sc.get("PartSource", idx, "EffectiveInDate")
        if d_in not in (None, "") and day < str(d_in)[:10]:
            return False
        d_out = sc.get("PartSource", idx, "EffectiveOutDate")
        if d_out not in (None, "") and day >= str(d_out)[:10]:
            return False
        return True

    def source_for(self, day=None):
        """The PartSource row supplying this node on ``day``: the lowest
        Priority (ties: first row) among the rows effective that day when
        GlobalSetting.SourceEffectivity = Y, else the single primary source
        whatever the date (v14). Section 64.5: an MlsDecision of action
        alt_source for this node names the PartSource row to use instead."""
        alt = self.mls_source_idx()
        if alt is not None:
            return alt
        if not self.source_eff:
            return self.ix.source.get(self.node)
        best, best_pr = None, None
        for i in self.ix.sources.get(self.node, ()):
            if not self.source_effective(i, day):
                continue
            pr = num(self.sc.get("PartSource", i, "Priority"), 1.0)
            if best is None or pr < best_pr:
                best, best_pr = i, pr
        return best

    def source_params(self, sidx):
        """(lead, yield) of PartSource row ``sidx`` as prepare resolves them:
        FixedLeadTime + DockToStockLeadTime and Yield (0 / blank = 1). A node
        with no source behaves as lead 0 / yield 1."""
        if sidx is None:
            return 0, 1.0
        from engine.policy import resolve      # lazy: policy imports this module

        row = Row(self.sc, "PartSource", sidx)
        lead = int(num(resolve("PartSource.FixedLeadTime", source_row=row, ctx=self), 0)
                   + num(resolve("PartSource.DockToStockLeadTime", source_row=row, ctx=self), 0))
        yld = num(resolve("PartSource.Yield", source_row=row, ctx=self), 1.0) or 1.0
        return lead, yld

    def source_on(self, iso):
        """(sidx, lead, yield) of the source supplying an order due on ``iso``
        (section 62.3). With GlobalSetting.SourceEffectivity = N this is the
        node's prepared primary source whatever the date; with Y it is the
        lowest-priority PartSource whose effectivity window contains the due
        date, so an order inside the horizon switches rows where the windows
        do. Memoised per due date; lot rules and the order policy keep coming
        from the source prepare resolved (effective today)."""
        if not self.source_eff:
            return self.sidx, self.lead, self.yld
        iso = str(iso)[:10]
        hit = self.src_memo.get(iso)
        if hit is None:
            sidx = self.source_for(iso)
            if sidx == self.sidx:
                hit = (sidx, self.lead, self.yld)
            else:
                hit = (sidx,) + tuple(self.source_params(sidx))
            self.src_memo[iso] = hit
        return hit

    def mls_source_idx(self):
        """Section 64.5: the PartSource row an MlsDecision (action alt_source)
        tells this node to use, or None. Memoised on the context."""
        hit = self.src_memo.get(("mls",))
        if hit is None:
            hit = (None,)
            rows = (getattr(self.ix, "mls", {}) or {}).get(self.node)
            if rows:
                for r in rows:
                    if r.get("action") == "alt_source" and r.get("param"):
                        idx = self.sc.idx_of("PartSource", r["param"])
                        if idx is not None and idx in self.ix.sources.get(self.node, ()):
                            hit = (idx,)
                            break
            self.src_memo[("mls",)] = hit
        return hit[0]

    def offset(self, iso, days):
        """``iso`` minus ``days``: calendar days, or working days of the node's
        calendar when GlobalSetting.LeadTimeCalendar / Site.Calendar names one."""
        d = to_date(iso)
        days = int(days)
        if days <= 0 or not self.calendar:
            return d - timedelta(days=days)
        return workdays_back(self.calendar, d, days)

    def advance(self, iso, days):
        """``iso`` plus ``days`` -- the inverse of ``offset`` (section 63.1: a
        deferred order's receipt is its new release plus the lead time)."""
        d = to_date(iso)
        days = int(days)
        if days <= 0 or not self.calendar:
            return d + timedelta(days=days)
        return workdays_fwd(self.calendar, d, days)

    def today_date(self):
        return to_date(self.today)
