"""prepare: the node's own parameters (section 61.1, section 62).

Fills the prepare block of the NodeContext: the primary source (``sidx``; with
GlobalSetting.SourceEffectivity = Y the lowest-priority row effective today,
while each planned order's lead time, yield and Transfer targets follow the
row effective on its due date through ``ctx.source_on``), lead / yield /
lot rules, the order-policy switches (MaximumQty, LotSizeLastOrder,
DaysSupply, OrderGenerationRule, the PTF date and the resulting fence), the
safety stock rules and safety lead time, the working-day calendar and the
time-phased lookups, the forecast-consumption window and the demand time
fence, the part-type switches and the product-group profile.

Lead time, yield and lot sizing are properties of how the part is obtained,
so they come from the primary PartSource; a node with no source behaves as
lead 0 / yield 1 / no lot rules. Every control read goes through
``engine.policy.resolve`` and every default reproduces the behaviour the
engine had before the switch existed, so an unconfigured value changes nothing.
"""
from datetime import timedelta

from engine.passes.context import num
from engine.policy import resolve


def _int(v, default=0):
    try:
        return int(num(v, default))
    except (TypeError, ValueError, OverflowError):
        return default


def run(ctx):
    ix = ctx.ix
    ctx.site_idx = ix.sites.get(ctx.part("Site"))
    ctx.source_eff = resolve("GlobalSetting.SourceEffectivity", ctx=ctx) == "Y"
    # the node's prepared source: the lot rules, the OrderPolicy switches and
    # the fence come from it; per order, net / explode re-read the source
    # effective on the due date through ctx.source_on (section 62.3)
    ctx.sidx = ctx.source_for(ctx.today if ctx.source_eff else None)
    src = ctx.source_row
    ctx.lead, ctx.yld = ctx.source_params(ctx.sidx)
    if ctx.sidx is None:
        ctx.min_q, ctx.mult_q = 0.0, 0.0
    else:
        ctx.min_q = num(resolve("PartSource.MinimumQty", source_row=src, ctx=ctx), 0.0)
        ctx.mult_q = num(resolve("PartSource.MultipleQty", source_row=src, ctx=ctx), 0.0)
    ctx.safety = num(resolve("Part.SafetyStock", part_row=ctx.part_row, ctx=ctx), 0.0)
    ctx.onhand = ix.onhand.get(ctx.node, 0.0)

    # ---- section 62.2 order policy (resolved through PartSource.OrderPolicy)
    if resolve("OrderPolicy.MinimumUsage", source_row=src, ctx=ctx) == "Ignore":
        ctx.min_q = 0.0
    if resolve("OrderPolicy.MultipleUsage", source_row=src, ctx=ctx) == "Ignore":
        ctx.mult_q = 0.0
    ctx.max_q = 0.0
    if resolve("OrderPolicy.MaximumUsage", source_row=src, ctx=ctx) == "Use":
        ctx.max_q = max(0.0, num(resolve("PartSource.MaximumQty", source_row=src, ctx=ctx), 0.0))
    ctx.lot_last = resolve("OrderPolicy.LotSizeLastOrder", source_row=src, ctx=ctx) != "N"
    ctx.days_supply = max(0, _int(resolve("OrderPolicy.DaysSupply", source_row=src, ctx=ctx)))
    ctx.gen_rule = resolve("OrderPolicy.OrderGenerationRule", source_row=src, ctx=ctx)
    ctx.yield_ignore = resolve("OrderPolicy.YieldUsage", source_row=src, ctx=ctx) == "Ignore"
    if resolve("OrderPolicy.UseTimePhasedYield", source_row=src, ctx=ctx) == "Y":
        ctx.tp_yield = ix.yields.get(ctx.node) or None

    # ---- PartType switches: Ignore raises no planned orders, MPS freezes the
    # fence, Never hands nothing down, safety_stock_rule Ignore reads the
    # safety stock as zero
    proc = resolve("PartType.ProcessingRule", ctx=ctx)
    ctx.plan_node = proc != "Ignore"
    ctx.mps = proc == "MPS"
    ctx.may_explode = resolve("PartType.ExplodeRule", ctx=ctx) != "Never"
    ctx.ss_off = resolve("PartType.SafetyStockRule", ctx=ctx) == "Ignore"
    ctx.commit_high = resolve("PartType.CommitLevel", ctx=ctx) == "High"
    ctx.cons_order = resolve("PartType.ForecastConsumptionOrder", ctx=ctx)
    ctx.before = max(0, _int(resolve("Part.BeforeForecastInterval", ctx=ctx)))
    ctx.after = max(0, _int(resolve("Part.AfterForecastInterval", ctx=ctx)))
    ctx.dtf_rule = resolve("PartType.DTFRule", ctx=ctx)
    ctx.dtf_days = max(0, _int(resolve("Part.DemandTimeFence", ctx=ctx)))
    ctx.safety_lead = 0
    if resolve("PartType.UseSafetyLeadTime", ctx=ctx) == "Y":
        ctx.safety_lead = max(0, _int(resolve("Part.SafetyLeadTime", ctx=ctx)))

    # ---- section 62.2 safety stock policy (resolved through Part.SafetyStockPolicy)
    ctx.ss_rule = resolve("SafetyStockPolicy.SafetyStockRule", ctx=ctx)
    if ctx.ss_rule == "Ignore":
        ctx.ss_off = True
    ctx.ss_qty_rule = resolve("SafetyStockPolicy.SafetyStockQuantityRule", ctx=ctx)
    ctx.ss_date_rule = resolve("SafetyStockPolicy.SafetyStockDateRule", ctx=ctx)
    ctx.ss_days = max(0, _int(resolve("Part.SafetyStockDays", ctx=ctx)))
    ctx.ss_pct = num(resolve("Part.SafetyStockPercent", ctx=ctx), 0.0)
    if ctx.ss_off:
        ctx.safety = 0.0

    # ---- section 62.2 planning time fence: Fence = today + PlanningTimeFence
    # (0 = no fence), Lead = today + lead time; it binds planned orders of MPS
    # parts and of sources with OrderGenerationRule = AfterPTF
    today_d = ctx.today_date()
    ptf_rule = resolve("OrderPolicy.PTFRule", source_row=src, ctx=ctx)
    ptf_days = max(0, _int(resolve("PartSource.PlanningTimeFence", source_row=src, ctx=ctx)))
    if ptf_rule == "Lead":
        ctx.ptf_date = today_d + timedelta(days=ctx.lead)
    elif ptf_days > 0:
        ctx.ptf_date = today_d + timedelta(days=ptf_days)
    else:
        ctx.ptf_date = None
    ctx.fence = ctx.ptf_date if (ctx.mps or ctx.gen_rule == "AfterPTF") else None

    # ---- section 62.2 lead-time arithmetic: the site's calendar, else the
    # global one, else calendar days; time-phased lead times on request
    cal_name = ""
    if ctx.site_idx is not None:
        cal_name = str(resolve("Site.Calendar", ctx=ctx) or "").strip()
    if not cal_name:
        cal_name = str(resolve("GlobalSetting.LeadTimeCalendar", ctx=ctx) or "").strip()
    ctx.calendar = (ix.calendars.get(cal_name) or None) if cal_name else None
    if resolve("GlobalSetting.UseTimePhasedLeadTime", ctx=ctx) == "Y":
        ctx.tp_lead = ix.tp_lead.get(ctx.node) or None

    # ---- section 63.4 expiry: FEFO lot layers, minimum shelf life
    ctx.expiry = resolve("PartType.ExpiryRule", ctx=ctx) == "Use"
    if ctx.expiry:
        ctx.msl = max(0, _int(resolve("Part.MinimumShelfLife", ctx=ctx)))
        ctx.layers = ix.onhand.layers(ctx.node)

    # ---- section 64.3 pools: PartType.PoolRule = Net splits the node into
    # node#pool sub-nettings; blank pools fold into Part.Pool (the default)
    ctx.pool_rule = resolve("PartType.PoolRule", ctx=ctx) == "Net"
    if ctx.pool_rule:
        ctx.pool_flow = resolve("PartType.PoolFlowToCommon", ctx=ctx) == "Net"
        ctx.pool_default = str(resolve("Part.Pool", ctx=ctx) or "").strip()
        pools = {}
        for p, q in ix.onhand.by_pool(ctx.node).items():
            key = p or ctx.pool_default
            pools[key] = round(pools.get(key, 0.0) + q, 6)
        ctx.onhand_pools = pools
        if ctx.expiry:
            lp = {}
            for p in {p for p in ix.onhand.by_pool(ctx.node)}:
                key = p or ctx.pool_default
                lp.setdefault(key, []).extend(ix.onhand.layers(ctx.node, pool=p))
            for lst in lp.values():
                lst.sort(key=lambda t: (t[0] is None, t[0] or ""))
            ctx.layers_pools = lp

    # ---- section 64.6 kanban (MaximumUsage = Kanban) and the days-supply rule
    if resolve("OrderPolicy.MaximumUsage", source_row=src, ctx=ctx) == "Kanban" and ctx.sidx is not None:
        ctx.kanban_qty = max(0.0, num(resolve("PartSource.KanbanBinQty", source_row=src, ctx=ctx), 0.0))
        ctx.kanban_bins = max(0, _int(resolve("PartSource.KanbanBins", source_row=src, ctx=ctx)))
    ctx.ds_rule = resolve("OrderPolicy.DaysSupplyRule", source_row=src, ctx=ctx)

    # ---- section 64.5 multi-level search: the part's rule and its decisions
    ctx.mls_use = resolve("MultiLevelSearchRule.ProcessingRule", ctx=ctx) == "Use"
    if ctx.mls_use:
        ctx.mls_sync = resolve("MultiLevelSearchRule.SynchronizationRule", ctx=ctx) == "PlanToAvailableDate"
    rows = (getattr(ix, "mls", None) or {}).get(ctx.node)
    if rows:
        ctx.mls_release_early = {r.get("demand_ref") for r in rows
                                 if r.get("action") == "release_early" and r.get("demand_ref")}

    # ---- section 74 attribute-based planning: only when a usable AttributeMap
    # rule exists does any of this matter (rules None = the pre-74 engine)
    ctx.attr_rules = getattr(ix, "attr_rules", None)
    if ctx.attr_rules is not None:
        ctx.attr_rule = resolve("PartType.AttributeRule", ctx=ctx) == "Net"
        ctx.attr_excess_use = resolve("PartType.AttributeExcessRule", ctx=ctx) == "Use"
        ctx.attr_flow = resolve("PartType.AttributeFlowToCommon", ctx=ctx) == "Forecast"
        ctx.attr_fc = ctx.attr_rule and bool(ctx.attr_rules.fc_rules)

    # section 60.3: the product group's profile decides which demand and supply
    # elements this node counts (all-defaults == the v12 netting)
    ctx.profile = ix.profile_of(ctx.node)
    return ctx
