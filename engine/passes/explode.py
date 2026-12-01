"""explode: BOM and Transfer explosion (section 61.1, section 62.3).

Fills ``explode`` on the NodeContext: child node -> demand events dated on the
planned orders' release dates. Any node carrying BOM rows explodes (Make and
the Config planning layers alike); ``BOMType.RatioRule`` decides whether the
row's OptionRatio divides the quantity (a Planning BOM by default);
``BOMType.EffectivityRule = Always`` skips a row for the orders whose compared
date (release per DateRule StartDate, receipt per DueDate) falls outside
EffectiveInDate <= date < EffectiveOutDate. Component demand is inflated by
1 / yield -- the source yield (of the source effective on the order's due
date when GlobalSetting.SourceEffectivity = Y), the time-phased YieldValue
product when OrderPolicy.UseTimePhasedYield = Y, or nothing when YieldUsage =
Ignore. Transfer sources push the planned quantity to the supplying site; with
SourceEffectivity = Y a Transfer row only carries the orders whose due date
falls inside its effectivity window. ``PartType.ExplodeRule = Never``
switches both off, and rows with exception "no_orders" are not supply, so
they explode nothing.
"""
from engine.passes.context import EPS, GAP_EXCEPTIONS, Row, latest_at, num, to_date
from engine.policy import resolve


def _dep(p, date, qty, kind="demand"):
    """One dependent-demand (or co-product receipt) event of planned order
    ``p``; section 64.3: the order's pool rides along so a pooled child nets
    it in the same pool."""
    ev = {"date": date, "kind": kind, "qty": qty, "ref": p["ref"] if kind == "demand" else f"CO:{p['ref']}",
          "peg": p.get("peg") if kind == "demand" else None}
    if p.get("pool"):
        ev["pool"] = p["pool"]
    if p.get("attr") and kind == "demand":
        ev["attr"] = p["attr"]       # section 74: attributes travel down the structure
    return ev


def _effective(sc, b, when):
    d_in = sc.get("BillOfMaterial", b, "EffectiveInDate")
    if d_in not in (None, "") and when < str(d_in)[:10]:
        return False
    d_out = sc.get("BillOfMaterial", b, "EffectiveOutDate")
    if d_out not in (None, "") and when >= str(d_out)[:10]:
        return False
    return True


def _source_yield(ctx, p):
    """The yield of the source supplying planned order ``p``: the prepared
    source's, or the yield of the row effective on the order's due date when
    SourceEffectivity = Y (section 62.3); section 74: an order the attribute
    path raised from another source carries that source's yield."""
    if p.get("yield") is not None:
        return p["yield"]
    return ctx.source_on(p["receipt_date"])[2] if ctx.source_eff else ctx.yld


def _yield_at(ctx, p, memo):
    """1 / yield divisor for planned order ``p`` (time-phased rows are picked
    by its release date)."""
    if ctx.yield_ignore:
        return 1.0
    if not ctx.tp_yield:
        return _source_yield(ctx, p)
    release_iso = p["release_date"]
    y = memo.get(release_iso)
    if y is None:
        d = to_date(release_iso)
        y = 1.0
        found = False
        for series in ctx.tp_yield.values():
            v = latest_at(series, d)
            if v is not None:
                y *= v
                found = True
        y = y if found and y > EPS else None
        memo[release_iso] = y
    return y if y is not None else _source_yield(ctx, p)


def _group_shares(ctx, bom_rows):
    """Section 63.2: {BOM row idx: share} for rows that belong to a
    SubstituteGroup whose type rule is not Ignore. OptionRatio splits the
    group's demand by Target % (all blank: everything to the lowest
    SubstitutionSequence); Substitute hands everything to the lowest sequence
    (the other components are its substitutes for the global pass). Rows
    outside any such group keep the implicit share 1."""
    sc, ix = ctx.sc, ctx.ix
    groups = {}
    for b in bom_rows:
        g = sc.get("BillOfMaterial", b, "SubstituteGroup")
        if g not in (None, ""):
            groups.setdefault(str(g), []).append(b)
    if not groups:
        return {}
    site = ctx.node.partition("@")[2]
    shares = {}
    for g, rows in groups.items():
        meta = ix.sub_groups.get((g, site)) or ix.sub_groups.get((g, None))
        sg_row = Row(sc, "SubstituteGroup", meta["idx"]) if meta else None
        rule = resolve("SubstituteGroupType.ProcessingRule", sg_row=sg_row, ctx=ctx)
        if rule not in ("OptionRatio", "Substitute"):
            continue
        ranked = sorted((num(sc.get("BillOfMaterial", b, "SubstitutionSequence"), 0.0), k, b)
                        for k, b in enumerate(rows))
        first = ranked[0][2]
        targets = {}
        if rule == "OptionRatio":
            for b in rows:
                targets[b] = num(resolve("BillOfMaterial.Target",
                                         bom_row=Row(sc, "BillOfMaterial", b), ctx=ctx), 0.0)
        if rule == "Substitute" or all(t <= 0.0 for t in targets.values()):
            for b in rows:
                shares[b] = 1.0 if b == first else 0.0
        else:
            for b in rows:
                shares[b] = max(0.0, targets[b]) / 100.0
    return shares


def run(ctx):
    sc, ix, node = ctx.sc, ctx.ix, ctx.node
    planned = [p for p in ctx.planned if p.get("exception") not in GAP_EXCEPTIONS]
    explode = ctx.explode
    bom_rows = ix.boms.get(node) if ctx.may_explode else None
    # section 74: an order raised from a Transfer source explodes no BOM
    bom_planned = [p for p in planned if p.get("source_type") != "Transfer"]
    if bom_rows and bom_planned:
        planned_all, planned = planned, bom_planned
        memo = {}
        shares = _group_shares(ctx, bom_rows)
        for b in bom_rows:
            row = Row(sc, "BillOfMaterial", b)
            comp = (f'{sc.get("BillOfMaterial", b, "ComponentName")}@'
                    f'{sc.get("BillOfMaterial", b, "ComponentSiteValue")}')
            qty_per = num(sc.get("BillOfMaterial", b, "QuantityPer"), 0.0)
            scrap = num(resolve("BillOfMaterial.Scrap", bom_row=row, ctx=ctx), 0.0)
            use_ratio = resolve("BOMType.RatioRule", bom_row=row, ctx=ctx) == "OptionRatio"
            ratio = 1.0
            if use_ratio:
                ratio = num(resolve("BillOfMaterial.OptionRatio", bom_row=row, ctx=ctx), 100.0) / 100.0
            if qty_per == 0.0 or ratio == 0.0:
                continue
            share = shares.get(b, 1.0)
            if share == 0.0:
                continue
            check_eff = resolve("BOMType.EffectivityRule", bom_row=row, ctx=ctx) == "Always"
            by_due = check_eff and resolve("BOMType.DateRule", bom_row=row, ctx=ctx) == "DueDate"
            if qty_per < 0.0:
                # section 63.3: a negative row of a CoProduct / ByProduct type
                # yields a receipt at the component with ExplodeNegatives = Y;
                # every other negative row is skipped as before
                if (resolve("BOMType.ProductType", bom_row=row, ctx=ctx) not in ("CoProduct", "ByProduct")
                        or resolve("BOMType.ExplodeNegatives", bom_row=row, ctx=ctx) != "Y"):
                    continue
                bucket = explode.setdefault(comp, [])
                for p in planned:
                    if check_eff and not _effective(
                            sc, b, p["receipt_date"] if by_due else p["release_date"]):
                        continue
                    q = round(p["qty"] * -qty_per * ratio * share, 6)
                    if q <= 0:
                        continue
                    bucket.append(_dep(p, p["receipt_date"], q, "receipt"))
                continue
            bucket = explode.setdefault(comp, [])
            for p in planned:
                if check_eff and not _effective(
                        sc, b, p["receipt_date"] if by_due else p["release_date"]):
                    continue
                yld = _yield_at(ctx, p, memo)
                q = round(p["qty"] / max(yld, EPS) * qty_per * (1.0 + scrap) * ratio * share, 6)
                if q <= 0:
                    continue
                bucket.append(_dep(p, p["release_date"], q))

        planned = planned_all
    tr_rows = ix.transfers.get(node) if ctx.may_explode else None
    if tr_rows and planned:
        part = ctx.part("Name")
        # section 78.1: Primary hands an order only to the source supplying it
        primary_only = resolve("GlobalSetting.TransferSourceRule", ctx=ctx) == "Primary"
        for t in tr_rows:
            tid = str(sc.get("PartSource", t, "id"))
            tp = sc.get("PartSource", t, "TransferPartName") or part
            src = f'{tp}@{sc.get("PartSource", t, "TransferPartSite")}'
            bucket = None
            for p in planned:
                # section 62.3: with SourceEffectivity = Y the row carries only
                # the orders due inside its effectivity window; a row that
                # carries none feeds the supplying site nothing at all
                if ctx.source_eff and not ctx.source_effective(t, p["receipt_date"]):
                    continue
                # section 74: an order from a named source feeds only that source
                if p.get("source") and p["source"] != tid:
                    continue
                if primary_only and not p.get("source"):
                    sidx = ctx.source_on(p["receipt_date"])[0] if ctx.source_eff else ctx.sidx
                    if sidx != t:
                        continue
                if bucket is None:
                    bucket = explode.setdefault(src, [])
                bucket.append(_dep(p, p["release_date"], p["qty"]))
    return ctx
