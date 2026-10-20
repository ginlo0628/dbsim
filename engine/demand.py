"""Customer demand -> EDPart ceiling -> forecast consumption.

Customer demand arrives at product/month granularity and is the *ceiling* for a
month, not an order. Real orders land on the same node and eat into that
ceiling; whatever the orders do not consume stays in the plan as remaining
forecast, and anything beyond the ceiling is reported as over-allocation
rather than blocked -- that is the business rule, not a simplification.

The arithmetic that matters is one line: a month's total demand is
max(ceiling, orders). Getting that wrong double-counts the same demand once as
a forecast and again as an order, which is the single most expensive mistake
this layer can make, so engine/mrp.py routes every forecast node through here.

Nothing in this module touches the dependency graph: consumption is entirely
within one (part, site) node, so incremental recompute and its pruning rules
are unaffected.
"""
import calendar

EPS = 1e-9
MONTH_DUE = "end"


def month_of(iso):
    """'2026-11-15' -> '2026-11'."""
    return str(iso)[:7]


def month_due_date(month, due=MONTH_DUE):
    y, m = int(month[:4]), int(month[5:7])
    if due == "start":
        return f"{month}-01"
    return f"{month}-{calendar.monthrange(y, m)[1]:02d}"


def _num(v, default=0.0):
    if v is None or v == "":
        return default
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------
# conversion: CustomerDemand -> ceiling per (node, month)
# --------------------------------------------------------------------------

def convert(sc, ix=None, ctl=None):
    """Land customer demand on EDPart nodes via ProductMap.

    Products with no mapping are collected in ``unmapped`` rather than dropped;
    silently losing demand is the kind of bug nobody notices until a shortage.

    §56: ``ctl["ForecastCategory"]`` routes every ForecastDetail row by its
    Category -- role ``ceiling`` builds the monthly ceiling (``forecast``),
    ``demand`` collects the row for the planner (``demand_rows``: node -> row
    idx list, planned as independent demand on its Date), ``ignore`` drops it.
    A category without a control row is a ceiling, exactly as before §55.

    §60.3: the role is resolved per node. When the node's product-group profile
    lists ``forecast_categories``, a demand-role row of another category is
    ignored; likewise ``ceiling_categories`` for ceiling-role rows. Empty lists
    (the default) keep every row, as in v12.
    """
    from engine.passes.context import Row
    from engine.policy import PolicyContext, resolve

    empty = {"forecast": {}, "product_of": {}, "customers": {},
             "unmapped": [], "rows": 0, "products": 0, "demand_rows": {}, "ignored": 0}
    if not sc.has_table("ForecastDetail"):
        return empty
    # section 61.2: the category's role comes from the resolver; with no control
    # rows handed in (ctl None) every category is a ceiling, as before section 55
    pctx = PolicyContext(sc, ix, ctl if ctl is not None else {})
    profile_of = getattr(ix, "profile_of", None)
    prof_cache = {}

    def node_role(node, cat, role):
        if profile_of is None or role == "ignore":
            return role
        prof = prof_cache.get(node)
        if prof is None:
            prof = prof_cache[node] = profile_of(node)
        allowed = prof["forecast_categories"] if role == "demand" else prof["ceiling_categories"]
        if allowed and str(cat or "").strip().lower() not in allowed:
            return "ignore"
        return role

    # ProductToEDPart only labels which customer-facing product a node belongs
    # to; the ceiling itself comes straight from ForecastDetail, which already
    # carries PartName/PartSite per the spec.
    product_of = {}
    node_of_product = {}
    if sc.has_table("ProductToEDPart"):
        for i in sc.rows("ProductToEDPart"):
            product = sc.get("ProductToEDPart", i, "Product")
            part = sc.get("ProductToEDPart", i, "EDPartName")
            site = sc.get("ProductToEDPart", i, "EDPartSite")
            if product is None or part is None or site is None:
                continue
            node = f"{part}@{site}"
            product_of[node] = product
            node_of_product[product] = node

    forecast = {}
    customers = {}
    unmapped = {}
    demand_rows = {}
    ignored = 0
    rows = 0
    for i in sc.rows("ForecastDetail"):
        part = sc.get("ForecastDetail", i, "PartName")
        site = sc.get("ForecastDetail", i, "PartSite")
        date = sc.get("ForecastDetail", i, "Date")
        if part is None or site is None or date is None:
            continue
        node = f"{part}@{site}"
        cat = sc.get("ForecastDetail", i, "Category")
        role = node_role(node, cat, resolve("ForecastCategory.Role",
                                            fc_row=Row(sc, "ForecastDetail", i), ctx=pctx))
        if role == "ignore":
            ignored += 1
            continue
        if role == "demand":
            demand_rows.setdefault(node, []).append(i)
            rows += 1
            continue
        qty = round(_num(sc.get("ForecastDetail", i, "Quantity")), 6)
        month = str(date)[:7]
        by_month = forecast.setdefault(node, {})
        by_month[month] = round(by_month.get(month, 0.0) + qty, 6)
        customers.setdefault(node, {}).setdefault(month, []).append({
            "customer": sc.get("ForecastDetail", i, "CustomerId"),
            "qty": qty, "id": sc.get("ForecastDetail", i, "id"),
        })
        rows += 1

    # a mapped product whose EDPart never appears in the forecast is a gap worth
    # surfacing, the same way an unmapped product used to be
    for product, node in node_of_product.items():
        if node not in forecast:
            unmapped[product] = 0.0

    return {
        "forecast": forecast,
        "product_of": product_of,
        "customers": customers,
        "unmapped": sorted(
            [{"product": p, "qty": q} for p, q in unmapped.items()],
            key=lambda r: -r["qty"]),
        "rows": rows,
        "products": len(node_of_product),
        "demand_rows": demand_rows,
        "ignored": ignored,
    }


# --------------------------------------------------------------------------
# consumption: orders eat the ceiling, the rest stays as forecast
# --------------------------------------------------------------------------

def month_add(month, k):
    """'2026-11' + k months -> 'YYYY-MM' (k may be negative)."""
    y, m = int(month[:4]), int(month[5:7])
    t = y * 12 + (m - 1) + k
    return f"{t // 12:04d}-{t % 12 + 1:02d}"


def consumption_window(month, before=0, after=0, order="Normal"):
    """The months an order dated in ``month`` may consume forecast in, nearest
    first, after its own month (section 62.1): Normal walks back then forward,
    Backward only back, Forward only forward. ``before`` / ``after`` are the
    Part's BeforeForecastInterval / AfterForecastInterval in months."""
    back = [month_add(month, -k) for k in range(1, int(before or 0) + 1)]
    fwd = [month_add(month, k) for k in range(1, int(after or 0) + 1)]
    if order == "Backward":
        return back
    if order == "Forward":
        return fwd
    return back + fwd


def consume(ceiling_by_month, order_events, node, due=MONTH_DUE, before=0, after=0,
            order="Normal"):
    """Net real orders against a monthly ceiling for one node.

    Order events pass through untouched so their dates and pegging survive;
    the only thing added is at most one remaining-forecast event per month.

    Section 62.1: with a consumption window (``before`` / ``after`` months,
    walked in ``order``) the orders of a month eat their own month's ceiling
    first and then, nearest month first, whatever the neighbouring months have
    left; months are processed in date order. Per month the row reports the
    ceiling, the month's own orders, how much of the ceiling was consumed (by
    any month's orders), what remains of it and how much of the month's own
    orders found no ceiling anywhere (``over``). The window defaults (0 / 0)
    reproduce the one-month arithmetic exactly.
    """
    by_month = {}
    for e in order_events:
        m = month_of(e["date"])
        by_month[m] = round(by_month.get(m, 0.0) + e["qty"], 6)

    months = sorted(set(ceiling_by_month) | set(by_month))
    remaining = {m: round(_num(ceiling_by_month.get(m)), 6) for m in months}
    over = {}
    windowed = (int(before or 0) > 0 or int(after or 0) > 0)
    for m in months:
        left = round(by_month.get(m, 0.0), 6)
        take = min(remaining[m], left)
        remaining[m] = round(remaining[m] - take, 6)
        left = round(left - take, 6)
        if windowed and left > EPS:
            for c in consumption_window(m, before, after, order):
                if left <= EPS:
                    break
                avail = remaining.get(c, 0.0)
                if avail <= EPS:
                    continue
                take = min(avail, left)
                remaining[c] = round(avail - take, 6)
                left = round(left - take, 6)
        over[m] = round(max(0.0, left), 6)

    events = list(order_events)
    rows = []
    for m in months:
        ceiling = round(_num(ceiling_by_month.get(m)), 6)
        orders = round(by_month.get(m, 0.0), 6)
        rem = remaining[m]
        consumed = round(ceiling - rem, 6)
        rows.append({"month": m, "ceiling": ceiling, "orders": orders,
                     "consumed": consumed, "remaining": rem, "over": over[m]})
        if rem > EPS:
            ref = f"FC:{node}:{m}"
            events.append({"date": month_due_date(m, due), "kind": "demand",
                           "qty": rem, "ref": ref, "peg": ref})
    return {"rows": rows, "events": events}


# --------------------------------------------------------------------------
# the CASD table (a calculated result you can query like a table)
# --------------------------------------------------------------------------

def casd(sc, ix=None):
    """The CASD table: per node and month, how the orders consumed the
    ceiling. Section 62.1: the classification of a node's orders (which rows
    count, which consume, which add to the ceiling) and the windowed
    arithmetic are the shape pass's own (``engine.passes.shape.demand_events``
    and ``consume``), so this table and NodeResult.casd always agree."""
    from engine.mrp import get_index

    from engine.passes.context import Row, num
    from engine.passes.shape import demand_events
    from engine.policy import PolicyContext, resolve

    ix = ix or get_index(sc)
    conv = getattr(ix, "conv", None) or convert(sc, ix)
    forecast = conv["forecast"]
    product_of = conv["product_of"]

    pctx = PolicyContext(sc, ix, getattr(ix, "ctl", None) or {})
    nodes = set(forecast) | set(ix.demands) | set(conv.get("demand_rows", {}))
    out = []
    for node in sorted(nodes):
        part, _, site = node.partition("@")
        pidx = ix.part.get(node)
        part_row = Row(sc, "Part", pidx) if pidx is not None else None
        ceil_m, orders, _plain = demand_events(sc, ix, node, pctx, part_row=part_row, meta=False)
        if not ceil_m and not orders:
            continue
        before = int(num(resolve("Part.BeforeForecastInterval", part_row=part_row, ctx=pctx), 0))
        after = int(num(resolve("Part.AfterForecastInterval", part_row=part_row, ctx=pctx), 0))
        order = resolve("PartType.ForecastConsumptionOrder", part_row=part_row, node=node, ctx=pctx)
        c = consume(ceil_m, orders, node, before=before, after=after, order=order)
        # A node with no ceiling anywhere is simply outside the CASD process --
        # its orders are not "over" anything. Calling them over-allocation would
        # bury the handful of genuine breaches under thousands of false ones.
        in_casd = bool(ceil_m)
        for r in c["rows"]:
            out.append({
                "node": node, "product": product_of.get(node),
                "ed_part": part, "site": site, "month": r["month"],
                "in_casd": in_casd,
                "ceiling": r["ceiling"], "orders": r["orders"], "consumed": r["consumed"],
                "remaining": r["remaining"],
                "over": r["over"] if in_casd else 0.0,
                "unforecast": 0.0 if in_casd else r["orders"],
            })
    return out


def totals(rows):
    keys = ("ceiling", "orders", "consumed", "remaining", "over", "unforecast")
    t = {k: 0.0 for k in keys}
    over_nodes, unf_nodes, casd_nodes = set(), set(), set()
    for r in rows:
        for k in keys:
            t[k] = round(t[k] + r.get(k, 0.0), 6)
        if r.get("in_casd"):
            casd_nodes.add(r["node"])
            if r["over"] > EPS:
                over_nodes.add(r["node"])
        elif r.get("unforecast", 0.0) > EPS:
            unf_nodes.add(r["node"])
    t["over_nodes"] = len(over_nodes)
    t["casd_nodes"] = len(casd_nodes)
    t["unforecast_nodes"] = len(unf_nodes)
    t["rows"] = len(rows)
    return t
