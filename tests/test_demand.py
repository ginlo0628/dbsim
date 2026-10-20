# -*- coding: utf-8 -*-
"""engine/demand.py -- conversion, the CASD ceiling and consumption arithmetic.

Contract: CONTRACTS.md sections 14-15 (追加契約 v3).

The business rules these tests encode:
- a forecast line carries customer / part@site / date / qty. No priority, no
  allotment, no competition between orders.
- ProductToEDPart only *labels* which customer-facing product a node belongs
  to; the ceiling itself lands straight on ForecastDetail's PartName@PartSite
  (追加契約 v5 §26), so no product lookup is involved any more.
- ForecastDetail is a *ceiling*, not an order. Real orders live in
  IndependentDemand.
- quantity above the ceiling is flagged ("over"), never blocked.
- the effective demand a month hands to MRP is max(ceiling, orders): real order
  events pass through untouched and only the *unconsumed remainder* of the
  forecast is added. Double counting is the one bug this mechanism exists to
  prevent, so every case below asserts that total explicitly.

Every expected number here is hand computed and written out in the test.
Nothing is derived by calling the code under test.
"""

import calendar
import inspect

import pytest

from engine import demand

NODE = "ED1@F1"

# 追加契約 v5 section 26 column lists for the two forecast tables. The spec
# shape replaces the old CustomerDemand / ProductMap one; a table that exists
# must still carry exactly these columns.
FD_COLS = ["id", "Category", "CustomerId", "CustomerSite", "PartName",
           "PartSite", "Date", "Quantity", "DemandType"]
PM_COLS = ["id", "Product", "EDPartName", "EDPartSite"]


# =============================================================================
# local builders for the two forecast tables (conftest speaks part/qty, and
# a ForecastDetail row has no compact spelling -- it is already the spec shape)
# =============================================================================
def ensure_v3_tables(store):
    """Check ForecastDetail / ProductToEDPart carry their section 26 columns."""
    for name, cols in (("ForecastDetail", FD_COLS), ("ProductToEDPart", PM_COLS)):
        tbl = store.tables.get(name)
        if tbl is None:
            tbl = store.add_table(name, list(cols))
        missing = [c for c in cols if c not in tbl.colnames]
        assert not missing, (
            "table %s is missing the contract columns %s (CONTRACTS.md 26)"
            % (name, missing))
    return store


def mk_fc(fid, customer, part, month, qty, site="F1"):
    """One monthly ForecastDetail row: the ceiling source, not an order.

    A month's ceiling is written as one row dated on the last day of that
    month, and it lands directly on PartName@PartSite -- there is no product
    column and no month column any more (section 26).
    """
    return {"id": fid, "Category": "CASD", "CustomerId": customer,
            "CustomerSite": "HQ", "PartName": part, "PartSite": site,
            "Date": month_end(month), "Quantity": float(qty),
            "DemandType": "CASD"}


def mk_pm(pid, product, ed_part, ed_site="F1"):
    return {"id": pid, "Product": product, "EDPartName": ed_part,
            "EDPartSite": ed_site}


def build_demand_scn(H, parts=(), boms=(), demands=(), supplies=(), cds=(),
                     pms=()):
    """(store, base scenario) with the two forecast tables populated."""
    store, base = H.build_scn(parts=parts, boms=boms, demands=demands,
                              supplies=supplies, forecast=cds, product_map=pms)
    ensure_v3_tables(store)
    return store, base


# =============================================================================
# calling conventions
# =============================================================================
_SIG = {}


def params_of(fn_name):
    """Parameter names of a demand.py function (empty set if unreadable)."""
    if fn_name not in _SIG:
        try:
            _SIG[fn_name] = set(
                inspect.signature(getattr(demand, fn_name)).parameters)
        except (TypeError, ValueError):
            _SIG[fn_name] = set()
    return _SIG[fn_name]


def run_consume(ceiling_by_month, order_events, node=NODE, due=None):
    """consume() with the node / due arguments it actually accepts.

    The contract pins consume(ceiling_by_month, order_events) but also pins the
    forecast peg as f"FC:{node}:{month}", so the node has to arrive somehow;
    accept it as a keyword, as a third positional, or not at all.
    """
    kw = {}
    if node is not None and "node" in params_of("consume"):
        kw["node"] = node
    if due is not None and "due" in params_of("consume"):
        kw["due"] = due
    ceiling = dict(ceiling_by_month)
    orders = [dict(e) for e in order_events]
    try:
        out = demand.consume(ceiling, orders, **kw)
    except TypeError:
        if kw or node is None:
            raise
        out = demand.consume(ceiling, orders, node)

    assert isinstance(out, dict), "consume() must return a dict, got %r" % (out,)
    assert set(out) >= {"rows", "events"}, (
        "consume() must return 'rows' and 'events' (CONTRACTS.md 15); got %s"
        % sorted(out))
    return out


def consume_takes_node():
    return "node" in params_of("consume")


def split_convert(out):
    """(forecast_by_node, unmapped) out of convert()'s return value.

    The contract describes the return as "(node) -> {month: ceiling}" plus an
    "unmapped" list, which admits either a flat dict with an extra key or a
    wrapper holding the mapping under "forecast".
    """
    assert isinstance(out, dict), (
        "convert() must return a dict, got %r" % type(out))
    unmapped = out.get("unmapped") or []
    inner = out.get("forecast")
    if not isinstance(inner, dict):
        inner = out.get("ceilings")
    if isinstance(inner, dict):
        fc = inner
    else:
        reserved = {"unmapped", "forecast", "ceilings", "months", "nodes",
                    "rows", "product_of", "ms"}
        fc = {k: v for k, v in out.items() if k not in reserved}
    for node, by_month in fc.items():
        assert isinstance(by_month, dict), (
            "convert()[%r] must be {month: qty}, got %r" % (node, by_month))
        assert "@" in str(node), (
            "convert() must key on ed_part@ed_site, got %r" % (node,))
    return fc, unmapped


def unmapped_products(unmapped):
    """Product codes out of the unmapped list, whatever its row shape is."""
    out = []
    for item in unmapped or ():
        if isinstance(item, dict):
            out.append(str(item.get("product", item)))
        elif isinstance(item, (list, tuple)) and item:
            out.append(str(item[0]))
        else:
            out.append(str(item))
    return out


# =============================================================================
# small arithmetic helpers (oracles -- never call the code under test)
# =============================================================================
def month_end(month):
    """"2026-11" -> "2026-11-30" (the contract's MONTH_DUE == "end")."""
    year, mon = (int(x) for x in str(month).split("-"))
    return "%s-%02d" % (month, calendar.monthrange(year, mon)[1])


def month_start(month):
    return "%s-01" % month


def fc_date(month):
    return month_end(month) if demand.MONTH_DUE == "end" else month_start(month)


def order(oid, date, qty):
    """An order event shaped exactly like the ones compute_node builds."""
    return {"date": date, "kind": "demand", "qty": float(qty), "ref": oid,
            "peg": oid}


def is_fc(ev):
    return str(ev.get("peg") or "").startswith("FC:")


def fc_events(out):
    return [e for e in out["events"] if is_fc(e)]


def real_events(out):
    return [e for e in out["events"] if not is_fc(e)]


def ev_key(ev):
    return (str(ev.get("date")), str(ev.get("kind")),
            round(float(ev.get("qty") or 0.0), 6), str(ev.get("ref")),
            str(ev.get("peg")))


def row_of(out, month):
    hits = [r for r in out["rows"] if str(r.get("month")) == month]
    assert len(hits) == 1, (
        "expected exactly one row for %s, got %d: %s"
        % (month, len(hits), out["rows"]))
    return hits[0]


def assert_row(row, ceiling, orders, consumed, remaining, over, label=""):
    """The five quantities of one CASD row, hand computed by the caller."""
    tag = ("[%s] " % label) if label else ""
    assert set(row) >= {"month", "ceiling", "orders", "consumed", "remaining",
                        "over"}, (
        "%srow is missing contract columns: %s" % (tag, sorted(row)))
    for name, want in (("ceiling", ceiling), ("orders", orders),
                       ("consumed", consumed), ("remaining", remaining),
                       ("over", over)):
        got = float(row[name] or 0.0)
        assert round(got, 6) == pytest.approx(want, abs=1e-6), (
            "%s%s: expected %s, got %s (row=%s)" % (tag, name, want, got, row))


def demand_total_in_month(events, month):
    total = 0.0
    for ev in events:
        if ev.get("kind") != "demand":
            continue
        if str(ev.get("date"))[:7] == month:
            total += float(ev.get("qty") or 0.0)
    return round(total, 6)


def assert_months_equal(got, want, label=""):
    tag = ("[%s] " % label) if label else ""
    assert set(got) == set(want), (
        "%smonths differ: got %s, want %s" % (tag, sorted(got), sorted(want)))
    for month in sorted(want):
        assert float(got[month]) == pytest.approx(want[month], abs=1e-6), (
            "%s%s: expected %s, got %s" % (tag, month, want[month], got[month]))


# =============================================================================
# convert() -- ForecastDetail -> ceiling per (node, month)
# =============================================================================
# ED1@F1 (labelled PX-100) : two customers in 2026-11 (500 + 300), one in
#                            2026-12 (250)
# ED2@F1 (labelled PX-200) : one customer in 2026-11 (120)
# ED3@F2 (labelled PX-300) : one customer in 2027-01 (60)   <- different site
# ED4@F1 (no label at all) : 70 in 2026-11 -- a forecast row names its own
#                            node, so it still gets a ceiling (see the unmapped
#                            test for why this number used to be dropped)
# PX-900 -> ED9@F1         : a labelled product whose node carries no forecast
#                            at all, which is what convert() now reports as
#                            unmapped
CONVERT_PARTS = ("ED1", "ED2", "ED3", "ED4")
CONVERT_EXPECT = {
    "ED1@F1": {"2026-11": 800.0, "2026-12": 250.0},
    "ED2@F1": {"2026-11": 120.0},
    "ED3@F2": {"2027-01": 60.0},
    "ED4@F1": {"2026-11": 70.0},
}
# 1300.0. Under the old model the unlabelled 70 had no ProductMap row and was
# excluded (total 1230); a ForecastDetail row carries PartName@PartSite itself,
# so the only honest total now includes it.
CONVERT_TOTAL = 800.0 + 250.0 + 120.0 + 60.0 + 70.0


def convert_scn(H):
    return build_demand_scn(
        H,
        parts=[
            H.mk_part("ED1", "F1", type="Config"),
            H.mk_part("ED2", "F1", type="Config"),
            H.mk_part("ED3", "F2", type="Config"),
            H.mk_part("ED4", "F1", type="Config"),
        ],
        pms=[
            mk_pm("PM-1", "PX-100", "ED1", "F1"),
            mk_pm("PM-2", "PX-200", "ED2", "F1"),
            mk_pm("PM-3", "PX-300", "ED3", "F2"),
            mk_pm("PM-9", "PX-900", "ED9", "F1"),
        ],
        cds=[
            mk_fc("CD-1", "C-ALPHA", "ED1", "2026-11", 500.0),
            mk_fc("CD-2", "C-BETA", "ED1", "2026-11", 300.0),
            mk_fc("CD-3", "C-ALPHA", "ED1", "2026-12", 250.0),
            mk_fc("CD-4", "C-GAMMA", "ED2", "2026-11", 120.0),
            mk_fc("CD-5", "C-DELTA", "ED3", "2027-01", 60.0, site="F2"),
            mk_fc("CD-6", "C-DELTA", "ED4", "2026-11", 70.0),
        ],
    )


def test_convert_lands_every_forecast_row_on_its_part_node(H):
    store, base = convert_scn(H)
    fc, _unmapped = split_convert(demand.convert(base))

    assert set(fc) == set(CONVERT_EXPECT), (
        "nodes differ: got %s, want %s" % (sorted(fc), sorted(CONVERT_EXPECT)))
    for node, want in CONVERT_EXPECT.items():
        assert_months_equal(fc[node], want, label=node)


def test_convert_sums_several_customers_into_one_ceiling(H):
    store, base = convert_scn(H)
    fc, _ = split_convert(demand.convert(base))

    # C-ALPHA 500 + C-BETA 300 buying PX-100 in 2026-11 is ONE ceiling of 800
    assert float(fc["ED1@F1"]["2026-11"]) == pytest.approx(800.0, abs=1e-6)
    assert len(fc["ED1@F1"]) == 2, (
        "ED1@F1 should carry exactly 2026-11 and 2026-12, got %s"
        % sorted(fc["ED1@F1"]))


def test_convert_keeps_different_months_separate(H):
    store, base = convert_scn(H)
    fc, _ = split_convert(demand.convert(base))

    assert float(fc["ED1@F1"]["2026-12"]) == pytest.approx(250.0, abs=1e-6)
    assert float(fc["ED1@F1"]["2026-11"]) != pytest.approx(1050.0, abs=1e-6), \
        "2026-11 and 2026-12 must not be merged"


def test_convert_honours_the_forecast_part_site(H):
    """Was test_convert_honours_ed_site: the site now comes from the forecast
    row's own PartSite instead of ProductMap.ed_site, but the risk is the same
    -- the same part number at two sites must stay two separate ceilings."""
    store, base = convert_scn(H)
    fc, _ = split_convert(demand.convert(base))

    assert "ED3@F2" in fc, (
        "ForecastDetail.PartSite must pick the node's site; got %s" % sorted(fc))
    assert "ED3@F1" not in fc


def test_convert_reports_products_with_no_forecast_instead_of_dropping_them(H):
    """Nothing is silently lost, re-expressed for the spec model.

    Old mechanism: a product with no ProductMap row had nowhere to land, so its
    quantity would have been dropped and convert() reported it as "unmapped".
    A ForecastDetail row now carries PartName@PartSite itself, so that loss is
    impossible by construction -- the gap worth surfacing is the other
    direction, a labelled product whose node never appears in the forecast, and
    that is what convert() puts in "unmapped" now. Both halves are asserted:
    the gap is reported, and the row that used to be dropped is not.
    """
    store, base = convert_scn(H)
    out = demand.convert(base)
    fc, unmapped = split_convert(out)

    assert "unmapped" in out, \
        "convert() must carry an 'unmapped' list (CONTRACTS.md 15)"
    assert unmapped, "PX-900's node carries no forecast and must be reported"
    assert "PX-900" in unmapped_products(unmapped), (
        "PX-900 missing from unmapped: %r" % (unmapped,))
    assert "PX-100" not in unmapped_products(unmapped), (
        "PX-100's node has a ceiling, so it is not a gap: %r" % (unmapped,))

    # nothing invented and nothing dropped: the 70 on the unlabelled ED4@F1 is
    # still in the ceiling, exactly once and only there
    total = sum(float(q) for by_month in fc.values() for q in by_month.values())
    assert total == pytest.approx(CONVERT_TOTAL, abs=1e-6), (
        "ceiling total should be %s, got %s" % (CONVERT_TOTAL, total))
    seventies = [(node, month)
                 for node, by_month in fc.items()
                 for month, qty in by_month.items()
                 if float(qty) == pytest.approx(70.0, abs=1e-6)]
    assert seventies == [("ED4@F1", "2026-11")], (
        "the unlabelled 70 must land on its own node and nowhere else; got %s"
        % seventies)
    assert "ED9@F1" not in fc, \
        "a label pointing at a node with no forecast must not invent a ceiling"


def test_convert_sees_scenario_deltas(H):
    store, base = convert_scn(H)
    sc = base.branch("加一張預測明細")
    sc.insert("ForecastDetail",
              mk_fc("CD-NEW", "C-EPSILON", "ED2", "2026-11", 380.0))

    fc_base, _ = split_convert(demand.convert(base))
    fc_sc, _ = split_convert(demand.convert(sc))

    assert float(fc_base["ED2@F1"]["2026-11"]) == pytest.approx(120.0, abs=1e-6)
    assert float(fc_sc["ED2@F1"]["2026-11"]) == pytest.approx(500.0, abs=1e-6), \
        "120 + 380 inserted in the child scenario"


# =============================================================================
# consume() -- the core arithmetic, case by case
# =============================================================================
# (id, ceiling or None, order qtys in 2026-11, consumed, remaining, over)
CONSUME_CASES = [
    ("below_ceiling", 1000.0, [400.0], 400.0, 600.0, 0.0),
    ("exactly_at_ceiling", 500.0, [500.0], 500.0, 0.0, 0.0),
    ("above_ceiling", 300.0, [450.0], 300.0, 0.0, 150.0),
    ("ceiling_without_orders", 200.0, [], 0.0, 200.0, 0.0),
    ("orders_without_any_forecast", None, [600.0], 0.0, 0.0, 600.0),
    ("several_orders_still_below", 1000.0, [250.0, 300.0], 550.0, 450.0, 0.0),
]

MONTH = "2026-11"
ORDER_DAYS = ["2026-11-10", "2026-11-25", "2026-11-28"]


@pytest.mark.parametrize(
    "label,ceiling,order_qtys,consumed,remaining,over",
    CONSUME_CASES, ids=[c[0] for c in CONSUME_CASES])
def test_consume_arithmetic(label, ceiling, order_qtys, consumed, remaining,
                            over):
    ceiling_by_month = {} if ceiling is None else {MONTH: ceiling}
    orders = [order("O-%d" % (i + 1), ORDER_DAYS[i], q)
              for i, q in enumerate(order_qtys)]
    order_total = round(sum(order_qtys), 6)

    out = run_consume(ceiling_by_month, orders)

    assert len(out["rows"]) == 1, (
        "one month in, one row out; got %s" % out["rows"])
    assert_row(row_of(out, MONTH), ceiling or 0.0, order_total, consumed,
               remaining, over, label=label)


@pytest.mark.parametrize(
    "label,ceiling,order_qtys,consumed,remaining,over",
    CONSUME_CASES, ids=[c[0] for c in CONSUME_CASES])
def test_consume_never_double_counts_a_month(label, ceiling, order_qtys,
                                             consumed, remaining, over):
    """Total demand handed to MRP must be max(ceiling, orders). Exactly that."""
    ceiling_by_month = {} if ceiling is None else {MONTH: ceiling}
    orders = [order("O-%d" % (i + 1), ORDER_DAYS[i], q)
              for i, q in enumerate(order_qtys)]
    order_total = round(sum(order_qtys), 6)
    want = round(max(ceiling or 0.0, order_total), 6)

    out = run_consume(ceiling_by_month, orders)

    got = demand_total_in_month(out["events"], MONTH)
    assert got == pytest.approx(want, abs=1e-6), (
        "[%s] month demand must be max(ceiling=%s, orders=%s) = %s, got %s"
        % (label, ceiling or 0.0, order_total, want, got))
    # the remainder event carries exactly what the row says is left over
    fc_qty = round(sum(float(e["qty"] or 0.0) for e in fc_events(out)), 6)
    assert fc_qty == pytest.approx(remaining, abs=1e-6), (
        "[%s] forecast remainder should be %s, got %s" % (label, remaining,
                                                          fc_qty))


def test_consume_leaves_real_orders_untouched():
    orders = [order("O-1", "2026-11-10", 400.0),
              order("O-2", "2026-11-25", 150.0)]
    out = run_consume({MONTH: 1000.0}, orders)

    kept = real_events(out)
    assert sorted(ev_key(e) for e in kept) == sorted(ev_key(e) for e in orders), \
        "real order events must come back with the same dates, qtys and pegs"
    assert len(kept) == len(orders), \
        "consume() must not merge, split or drop real orders"


def test_consume_emits_at_most_one_forecast_event_per_month():
    out = run_consume({"2026-11": 1000.0, "2026-12": 500.0},
                      [order("O-1", "2026-11-10", 100.0),
                       order("O-2", "2026-12-10", 100.0)])
    per_month = {}
    for ev in fc_events(out):
        month = str(ev["date"])[:7]
        per_month[month] = per_month.get(month, 0) + 1
    for month, count in per_month.items():
        assert count == 1, "%s got %d forecast events" % (month, count)
    assert set(per_month) == {"2026-11", "2026-12"}


def test_consume_forecast_event_has_the_mrp_event_shape():
    out = run_consume({MONTH: 1000.0}, [order("O-1", "2026-11-10", 400.0)])
    evs = fc_events(out)
    assert len(evs) == 1
    ev = evs[0]
    # engine/mrp.py sorts on e["date"], e["kind"] and e["ref"] -- all five keys
    # must exist or compute_node raises.
    assert set(ev) >= {"date", "kind", "qty", "ref", "peg"}, (
        "forecast event is missing keys: %s" % sorted(ev))
    assert ev["kind"] == "demand", \
        "the forecast remainder is independent demand, not a receipt"
    assert float(ev["qty"]) == pytest.approx(600.0, abs=1e-6)
    assert ev["date"] == fc_date(MONTH), (
        "forecast must be dated %s (MONTH_DUE=%r), got %s"
        % (fc_date(MONTH), demand.MONTH_DUE, ev["date"]))
    peg = str(ev["peg"])
    assert peg.startswith("FC:") and peg.endswith(":" + MONTH), (
        "peg must look like FC:<node>:<month>, got %r" % peg)
    if consume_takes_node():
        assert peg == "FC:%s:%s" % (NODE, MONTH)


def test_month_due_defaults_to_the_last_day_of_the_month():
    assert demand.MONTH_DUE == "end", \
        'CONTRACTS.md 15 pins MONTH_DUE = "end"'


@pytest.mark.parametrize("month,last_day", [
    ("2026-11", "2026-11-30"),
    ("2026-12", "2026-12-31"),
    ("2027-02", "2027-02-28"),
    ("2028-02", "2028-02-29"),      # leap year
])
def test_consume_dates_the_remainder_on_the_real_month_end(month, last_day):
    out = run_consume({month: 100.0}, [])
    evs = fc_events(out)
    assert len(evs) == 1
    assert evs[0]["date"] == last_day


def test_consume_due_start_moves_the_remainder_to_the_first_of_the_month():
    if "due" not in params_of("consume"):
        pytest.skip('consume() takes no "due" argument on this build')
    out = run_consume({MONTH: 100.0}, [], due="start")
    evs = fc_events(out)
    assert len(evs) == 1
    assert evs[0]["date"] == month_start(MONTH)


def test_consume_with_nothing_at_all_is_empty():
    out = run_consume({}, [])
    assert out["rows"] == []
    assert out["events"] == []


# ---- the multi-month table ---------------------------------------------------
# 2026-11 ceiling 1000, orders 400 + 150 = 550  -> consumed 550, left 450
# 2026-12 ceiling  500, orders 500              -> consumed 500, left   0
# 2027-01 ceiling  200, no orders               -> consumed   0, left 200
# 2027-02 no ceiling, orders 600                -> over 600
MULTI_CEILING = {"2026-11": 1000.0, "2026-12": 500.0, "2027-01": 200.0}
MULTI_ORDERS = [
    order("O-1", "2026-11-10", 400.0),
    order("O-2", "2026-11-25", 150.0),
    order("O-3", "2026-12-05", 500.0),
    order("O-4", "2027-02-18", 600.0),
]
MULTI_EXPECT = {
    # month: (ceiling, orders, consumed, remaining, over)
    "2026-11": (1000.0, 550.0, 550.0, 450.0, 0.0),
    "2026-12": (500.0, 500.0, 500.0, 0.0, 0.0),
    "2027-01": (200.0, 0.0, 0.0, 200.0, 0.0),
    "2027-02": (0.0, 600.0, 0.0, 0.0, 600.0),
}
MULTI_TOTALS = {"ceiling": 1700.0, "orders": 1650.0, "consumed": 1050.0,
                "remaining": 650.0, "over": 600.0}


def multi():
    return run_consume(MULTI_CEILING, MULTI_ORDERS)


def test_consume_multi_month_rows():
    out = multi()
    assert len(out["rows"]) == len(MULTI_EXPECT), (
        "expected one row per month in ceiling or orders (%s), got %s"
        % (sorted(MULTI_EXPECT), out["rows"]))
    for month, nums in MULTI_EXPECT.items():
        assert_row(row_of(out, month), *nums, label=month)


def test_consume_rows_are_sorted_by_month():
    months = [str(r["month"]) for r in multi()["rows"]]
    assert months == sorted(months), "rows must come back month-ordered"


def test_consume_multi_month_totals_reconcile():
    rows = multi()["rows"]

    def total(col):
        return round(sum(float(r[col] or 0.0) for r in rows), 6)

    for col, want in MULTI_TOTALS.items():
        assert total(col) == pytest.approx(want, abs=1e-6), (
            "%s total: expected %s, got %s" % (col, want, total(col)))
    assert total("consumed") + total("remaining") == pytest.approx(
        total("ceiling"), abs=1e-6), "consumed + remaining must be the ceiling"
    assert total("consumed") + total("over") == pytest.approx(
        total("orders"), abs=1e-6), "consumed + over must be the orders"


def test_consume_multi_month_events():
    out = multi()

    # every real order survives
    assert sorted(ev_key(e) for e in real_events(out)) == \
        sorted(ev_key(e) for e in MULTI_ORDERS)

    # one remainder event per month that has something left, and nowhere else
    remainder = {}
    for ev in fc_events(out):
        month = str(ev["date"])[:7]
        assert ev["date"] == fc_date(month)
        assert month not in remainder, "two forecast events for %s" % month
        remainder[month] = round(float(ev["qty"] or 0.0), 6)
    assert remainder == {"2026-11": 450.0, "2027-01": 200.0}, (
        "only 2026-11 (450) and 2027-01 (200) have an unconsumed ceiling; got %s"
        % remainder)

    # and the month totals are max(ceiling, orders), never the sum
    for month, (ceiling, orders, _c, _r, _o) in MULTI_EXPECT.items():
        want = round(max(ceiling, orders), 6)
        got = demand_total_in_month(out["events"], month)
        assert got == pytest.approx(want, abs=1e-6), (
            "%s: expected %s, got %s" % (month, want, got))


def test_consume_flags_over_quantity_but_keeps_the_order():
    """Over-ceiling quantity is reported, never trimmed and never blocked."""
    out = run_consume({MONTH: 300.0}, [order("O-BIG", "2026-11-12", 450.0)])
    row = row_of(out, MONTH)
    assert_row(row, 300.0, 450.0, 300.0, 0.0, 150.0, label="over")
    kept = real_events(out)
    assert len(kept) == 1
    assert float(kept[0]["qty"]) == pytest.approx(450.0, abs=1e-6), \
        "the order keeps its full 450; only the 150 excess is flagged"
    assert demand_total_in_month(out["events"], MONTH) == pytest.approx(
        450.0, abs=1e-6)


# =============================================================================
# casd() -- the whole queryable table
# =============================================================================
# ED1@F1 (PX-100)   ceiling 2026-11 = 400 + 200 = 600, 2026-12 = 300
#                    orders  2026-11 = 250 + 150 = 400, 2026-12 = 500
# ED2@F1 (PX-200)   ceiling 2026-11 = 100, orders 2026-11 = 80
# The product column is still reported, but it is now only the label
# ProductToEDPart puts on the node, not the route the ceiling travelled.
CASD_EXPECT = [
    # node, product, ed_part, site, month, ceiling, orders, consumed, rem, over
    ("ED1@F1", "PX-100", "ED1", "F1", "2026-11", 600.0, 400.0, 400.0, 200.0, 0.0),
    ("ED1@F1", "PX-100", "ED1", "F1", "2026-12", 300.0, 500.0, 300.0, 0.0, 200.0),
    ("ED2@F1", "PX-200", "ED2", "F1", "2026-11", 100.0, 80.0, 80.0, 20.0, 0.0),
]
CASD_TOTALS = {"ceiling": 1000.0, "orders": 980.0, "consumed": 780.0,
               "remaining": 220.0, "over": 200.0}


def casd_scn(H, extra_demands=()):
    return build_demand_scn(
        H,
        parts=[
            H.mk_part("ED1", "F1", type="Config"),
            H.mk_part("ED2", "F1", type="Config"),
        ],
        demands=[
            H.mk_demand("O-1", "ED1", 250.0, "2026-11-10", demand_type="Order",
                        customer="C-ALPHA"),
            H.mk_demand("O-2", "ED1", 150.0, "2026-11-25", demand_type="Order",
                        customer="C-BETA"),
            H.mk_demand("O-3", "ED1", 500.0, "2026-12-20", demand_type="Order",
                        customer="C-ALPHA"),
            H.mk_demand("O-4", "ED2", 80.0, "2026-11-05", demand_type="Order",
                        customer="C-GAMMA"),
        ] + list(extra_demands),
        pms=[
            mk_pm("PM-1", "PX-100", "ED1", "F1"),
            mk_pm("PM-2", "PX-200", "ED2", "F1"),
        ],
        cds=[
            mk_fc("CD-1", "C-ALPHA", "ED1", "2026-11", 400.0),
            mk_fc("CD-2", "C-BETA", "ED1", "2026-11", 200.0),
            mk_fc("CD-3", "C-ALPHA", "ED1", "2026-12", 300.0),
            mk_fc("CD-4", "C-GAMMA", "ED2", "2026-11", 100.0),
        ],
    )


def test_casd_has_one_row_per_node_and_month(H):
    store, base = casd_scn(H)
    rows = demand.casd(base)

    assert isinstance(rows, list)
    keys = [(str(r["node"]), str(r["month"])) for r in rows]
    assert len(keys) == len(set(keys)), "duplicate (node, month) rows: %s" % keys
    assert keys == [(e[0], e[4]) for e in CASD_EXPECT], (
        "expected exactly these (node, month) rows in this order: %s; got %s"
        % ([(e[0], e[4]) for e in CASD_EXPECT], keys))


def test_casd_rows_are_sorted_by_node_then_month(H):
    store, base = casd_scn(H)
    keys = [(str(r["node"]), str(r["month"])) for r in demand.casd(base)]
    assert keys == sorted(keys)


def test_casd_quantities_are_the_hand_computed_ones(H):
    store, base = casd_scn(H)
    rows = {(str(r["node"]), str(r["month"])): r for r in demand.casd(base)}

    for (node, product, ed_part, site, month, ceiling, orders, consumed,
         remaining, over) in CASD_EXPECT:
        row = rows[(node, month)]
        assert str(row["product"]) == product
        assert str(row["ed_part"]) == ed_part
        assert str(row["site"]) == site
        assert str(row["node"]) == "%s@%s" % (ed_part, site)
        assert_row(row, ceiling, orders, consumed, remaining, over,
                   label="%s/%s" % (node, month))


def test_casd_totals_reconcile(H):
    store, base = casd_scn(H)
    rows = demand.casd(base)

    def total(col):
        return round(sum(float(r[col] or 0.0) for r in rows), 6)

    for col, want in CASD_TOTALS.items():
        assert total(col) == pytest.approx(want, abs=1e-6), (
            "%s total: expected %s, got %s" % (col, want, total(col)))
    assert total("consumed") + total("remaining") == pytest.approx(
        total("ceiling"), abs=1e-6)
    assert total("consumed") + total("over") == pytest.approx(
        total("orders"), abs=1e-6)
    over_nodes = {str(r["node"]) for r in rows if float(r["over"] or 0.0) > 0}
    assert over_nodes == {"ED1@F1"}, \
        "only ED1@F1 oversells its ceiling (2026-12: 500 against 300)"


def test_casd_includes_a_month_that_has_orders_but_no_forecast(H):
    """"No forecast at all" is the over case, not a missing row."""
    store, base = casd_scn(
        H,
        extra_demands=[H.mk_demand("O-5", "ED1", 400.0, "2027-01-15",
                                   demand_type="Order", customer="C-ALPHA")],
    )
    rows = {(str(r["node"]), str(r["month"])): r for r in demand.casd(base)}

    assert ("ED1@F1", "2027-01") in rows, (
        "an order in a month with no ceiling must still be reported as over; "
        "got %s" % sorted(rows))
    assert_row(rows[("ED1@F1", "2027-01")], 0.0, 400.0, 0.0, 0.0, 400.0,
               label="orders only")


def test_casd_sees_scenario_deltas(H):
    store, base = casd_scn(H)
    sc = base.branch("提高天花板")
    idx = sc.idx_of("ForecastDetail", "CD-3")
    assert idx is not None
    sc.set("ForecastDetail", idx, "Quantity", 900.0)      # 2026-12 ceiling 300 -> 900

    row = {(str(r["node"]), str(r["month"])): r
           for r in demand.casd(sc)}[("ED1@F1", "2026-12")]
    # orders stay at 500, so the over 200 becomes a remaining 400
    assert_row(row, 900.0, 500.0, 500.0, 400.0, 0.0, label="raised ceiling")

    base_row = {(str(r["node"]), str(r["month"])): r
                for r in demand.casd(base)}[("ED1@F1", "2026-12")]
    assert_row(base_row, 300.0, 500.0, 300.0, 0.0, 200.0, label="base intact")
