# -*- coding: utf-8 -*-
"""CONTRACTS.md §68 chart shapes — pure-function tests for engine/charts.py.

Covers §68.4: long-format multi-series, wide-format multi-measure, percent
stacking sums to 100, waterfall running totals, histogram bin count and total,
scatter cap + truncated, treemap parent/child, heatmap matrix, legacy
``series`` unchanged, category and series caps; plus normalise defaults,
enum coercion and the legacy group_by/measure/agg fallback.
"""

import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from engine.charts import (build_chart, legacy_series, normalize_chart,  # noqa: E402
                           MAX_CATEGORIES, MAX_POINTS, MAX_SERIES)

COLS = ["id", "site", "type", "qty", "month"]
ROWS = [
    ["1", "TPE", "buy",  10,   "2026-01"],
    ["2", "TPE", "make", 5,    "2026-01"],
    ["3", "HKG", "buy",  20,   "2026-02"],
    ["4", "HKG", "buy",  None, "2026-02"],
    ["5", "SHA", "make", "7",  "2026-03"],
    ["6", "SHA", "buy",  "n/a", "2026-03"],
]


def cfg(**kw):
    """A §68.1 block through normalize_chart so defaults are filled."""
    return normalize_chart({"viz": kw.pop("viz", "bar"), "chart": kw})


def by_name(chart):
    return {s["name"]: s["values"] for s in chart["series"]}


# ------------------------------------------------------------ normalise

def test_normalize_table_is_none_and_unknown_viz_is_table():
    assert normalize_chart({"viz": "table", "chart": {"category": "site"}}) is None
    assert normalize_chart({"viz": "nope", "group_by": "site"}) is None
    assert normalize_chart({}) is None


def test_normalize_fills_defaults():
    c = normalize_chart({"viz": "bar", "chart": {"category": "site"}})
    assert c == {"category": "site", "series_by": None, "measures": [],
                 "x": None, "y": None, "size": None, "bins": 10, "top_n": 30,
                 "sort": "value", "stacked": "none", "cumulative": False,
                 "target": None, "secondary": [], "line_series": []}


def test_normalize_coerces_bad_enums_and_numbers():
    c = normalize_chart({"viz": "bar", "chart": {
        "category": "site", "measures": [{"col": "qty", "agg": "median", "as": ""},
                                         {"agg": "sum"}, "junk", {"agg": "count"}],
        "sort": "weird", "stacked": "sideways", "bins": "abc", "top_n": 99999,
        "target": "x", "secondary": "qty", "line_series": ["a", None, 3],
        "cumulative": "yes"}})
    assert c["measures"] == [{"col": "qty", "agg": "sum", "as": None},
                             {"col": None, "agg": "count", "as": None}]
    assert c["sort"] == "value" and c["stacked"] == "none"
    assert c["bins"] == 10 and c["top_n"] == MAX_CATEGORIES
    assert c["target"] is None and c["secondary"] == []
    assert c["line_series"] == ["a", "3"] and c["cumulative"] is True


def test_normalize_legacy_fallback_from_group_by_measure_agg():
    c = normalize_chart({"viz": "pie", "group_by": "site", "measure": "qty", "agg": "avg"})
    assert c["category"] == "site"
    assert c["measures"] == [{"col": "qty", "agg": "avg", "as": None}]
    # no measure → count; no agg → sum
    c = normalize_chart({"viz": "bar", "group_by": "site"})
    assert c["measures"] == []
    c = normalize_chart({"viz": "bar", "group_by": "site", "measure": "qty"})
    assert c["measures"][0]["agg"] == "sum"


def test_normalize_waterfall_defaults_to_label_sort():
    assert normalize_chart({"viz": "waterfall", "chart": {}})["sort"] == "label"
    assert normalize_chart({"viz": "waterfall", "chart": {"sort": "value"}})["sort"] == "value"
    assert normalize_chart({"viz": "line", "chart": {}})["sort"] == "value"


# ------------------------------------------------------- aggregation core

def test_agg_semantics_match_reduce_values():
    rows = [["a", 1], ["a", None], ["a", "x"], ["a", "2.5"], ["a", 1]]
    cols = ["k", "v"]

    def one(agg):
        ch = build_chart(cols, rows, cfg(category="k", measures=[{"col": "v", "agg": agg}]), "bar")
        return ch["series"][0]["values"][0]
    assert one("count") == 4            # None ignored, strings counted
    assert one("distinct") == 3         # {1, "x", "2.5"}
    assert one("sum") == 4.5            # 1 + 2.5 + 1, non-numbers skipped
    assert one("avg") == 1.5
    assert one("max") == 2.5 and one("min") == 1.0
    assert one("first") == 1
    ch = build_chart(cols, rows, cfg(category="k"), "bar")   # no measure = row count
    assert ch["series"][0]["name"] == "count" and ch["series"][0]["values"] == [5]


def test_shape_always_has_required_keys():
    ch = build_chart(COLS, ROWS, cfg(category="site"), "bar")
    assert set(ch) >= {"type", "categories", "series", "total", "target", "truncated"}
    assert ch["type"] == "bar" and ch["truncated"] is False and ch["target"] is None
    assert ch["series"][0]["axis"] == "primary" and ch["series"][0]["kind"] == "bar"
    assert ch["total"] == 6


def test_default_sort_is_value_desc_label_sort_keeps_largest():
    ch = build_chart(COLS, ROWS, cfg(category="site", measures=[{"col": "qty"}]), "bar")
    assert ch["categories"] == ["HKG", "TPE", "SHA"]
    assert ch["series"][0]["values"] == [20.0, 15.0, 7.0]
    ch = build_chart(COLS, ROWS, cfg(category="site", measures=[{"col": "qty"}],
                                     sort="label", top_n=2), "bar")
    assert ch["categories"] == ["HKG", "TPE"] and ch["truncated"] is True


def test_no_category_is_single_bucket_labelled_by_measure():
    ch = build_chart(COLS, ROWS, cfg(measures=[{"col": "qty"}], viz="kpi"), "kpi")
    assert ch["categories"] == ["qty"] and ch["total"] == 42.0
    ch = build_chart(COLS, ROWS, cfg(viz="kpi"), "kpi", default_label="My sheet")
    assert ch["categories"] == ["My sheet"] and ch["total"] == 6
    assert build_chart(COLS, [], cfg(viz="kpi"), "kpi")["series"][0]["values"] == []


# --------------------------------------------------------- §68.4 bullets

def test_long_format_multi_series():
    ch = build_chart(COLS, ROWS, cfg(category="site", series_by="type",
                                     measures=[{"col": "qty"}]), "bar")
    assert ch["categories"] == ["HKG", "TPE", "SHA"]
    assert [s["name"] for s in ch["series"]] == ["buy", "make"]     # largest first
    assert by_name(ch) == {"buy": [20.0, 10.0, 0.0], "make": [0.0, 5.0, 7.0]}
    assert ch["total"] == 30.0


def test_wide_format_multi_measure():
    ch = build_chart(COLS, ROWS, cfg(category="site", measures=[
        {"col": "qty", "agg": "sum", "as": "Total"}, {"col": "qty", "agg": "count"},
        {"col": "qty", "agg": "avg"}, {"agg": "count"}]), "bar")
    assert [s["name"] for s in ch["series"]] == ["Total", "qty", "avg(qty)", "count"]
    v = by_name(ch)
    assert v["Total"] == [20.0, 15.0, 7.0]
    assert v["qty"] == [1, 2, 2]            # count ignores None but counts "n/a"
    assert v["avg(qty)"] == [20.0, 7.5, 7.0]
    assert v["count"] == [2, 2, 2]


def test_percent_stack_sums_to_100_and_empty_category_is_zero():
    cols, rows = ["k", "s", "v"], [["a", "x", 1], ["a", "y", 3], ["b", "x", 0], ["b", "y", 0],
                                    ["c", "x", 2]]
    ch = build_chart(cols, rows, cfg(category="k", series_by="s", measures=[{"col": "v"}],
                                     stacked="percent", sort="label"), "bar")
    assert ch["categories"] == ["a", "b", "c"]
    for i, c in enumerate(ch["categories"]):
        tot = sum(s["values"][i] for s in ch["series"])
        assert tot == (0 if c == "b" else pytest.approx(100))
    assert by_name(ch)["x"] == [25.0, 0.0, 100.0]


def test_cumulative_running_sum_per_series():
    ch = build_chart(COLS, ROWS, cfg(category="month", series_by="type",
                                     measures=[{"col": "qty"}], cumulative=True), "line")
    assert ch["categories"] == ["2026-01", "2026-02", "2026-03"]
    assert by_name(ch)["buy"] == [10.0, 30.0, 30.0]
    assert by_name(ch)["make"] == [5.0, 5.0, 12.0]
    assert ch["series"][0]["kind"] == "line"


def test_waterfall_running_totals():
    cols, rows = ["step", "v"], [["c-end", -5], ["a-start", 100], ["b-mid", -30]]
    ch = build_chart(cols, rows, cfg(category="step", measures=[{"col": "v"}],
                                     viz="waterfall"), "waterfall")
    assert ch["categories"] == ["a-start", "b-mid", "c-end"]      # label order by default
    assert ch["steps"] == [
        {"label": "a-start", "delta": 100.0, "start": 0.0, "end": 100.0},
        {"label": "b-mid", "delta": -30.0, "start": 100.0, "end": 70.0},
        {"label": "c-end", "delta": -5.0, "start": 70.0, "end": 65.0}]
    assert ch["total"] == 65.0


def test_histogram_bins_and_total():
    cols = ["v"]
    rows = [[x] for x in [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, "x", None]]
    ch = build_chart(cols, rows, cfg(measures=[{"col": "v"}], bins=5, viz="histogram"), "histogram")
    assert len(ch["bins"]) == 5
    assert ch["bins"][0] == {"from": 0.0, "to": 2.0, "count": 2}
    assert ch["bins"][-1] == {"from": 8.0, "to": 10.0, "count": 3}   # max lands in last bin
    assert sum(b["count"] for b in ch["bins"]) == 11 == ch["total"]
    assert ch["categories"][0] == "0 – 2" and ch["series"][0]["values"][0] == 2
    one = build_chart(cols, [[4], [4], [4]], cfg(measures=[{"col": "v"}], viz="histogram"), "histogram")
    assert one["bins"] == [{"from": 4.0, "to": 4.0, "count": 3}]
    empty = build_chart(cols, [], cfg(measures=[{"col": "v"}], viz="histogram"), "histogram")
    assert empty["bins"] == [] and empty["total"] == 0


def test_scatter_cap_and_truncated():
    cols = ["lbl", "x", "y", "z"]
    rows = [["p%d" % i, i, i * 2, i % 3] for i in range(MAX_POINTS + 5)]
    rows.insert(0, ["bad", "nan?", 1, 1])
    ch = build_chart(cols, rows, cfg(x="x", y="y", size="z", category="lbl", viz="bubble"), "bubble")
    assert ch["type"] == "bubble" and ch["truncated"] is True
    assert len(ch["points"]) == MAX_POINTS
    assert ch["points"][0] == {"x": 0.0, "y": 0.0, "size": 0.0, "label": "p0"}
    assert ch["categories"] == [] and ch["series"] == [] and ch["total"] is None
    small = build_chart(cols, rows[:10], cfg(x="x", y="y", viz="scatter"), "scatter")
    assert small["truncated"] is False and len(small["points"]) == 9
    assert small["points"][0]["size"] is None and small["points"][0]["label"] is None


def test_treemap_parent_child():
    ch = build_chart(COLS, ROWS, cfg(category="site", series_by="type",
                                     measures=[{"col": "qty"}], viz="treemap"), "treemap")
    parents = [t for t in ch["tree"] if t["parent"] is None]
    leaves = [t for t in ch["tree"] if t["parent"] is not None]
    assert {p["name"]: p["value"] for p in parents} == {"buy": 30.0, "make": 12.0}
    assert {(l["parent"], l["name"]): l["value"] for l in leaves} == {
        ("buy", "HKG"): 20.0, ("buy", "TPE"): 10.0, ("buy", "SHA"): 0.0,
        ("make", "TPE"): 5.0, ("make", "SHA"): 7.0}
    flat = build_chart(COLS, ROWS, cfg(category="site", measures=[{"col": "qty"}],
                                       viz="treemap"), "treemap")
    assert flat["tree"] == [{"name": "HKG", "parent": None, "value": 20.0},
                            {"name": "TPE", "parent": None, "value": 15.0},
                            {"name": "SHA", "parent": None, "value": 7.0}]


def test_heatmap_matrix_with_none_for_empty_cells():
    ch = build_chart(COLS, ROWS, cfg(category="site", series_by="type",
                                     measures=[{"col": "qty"}], sort="label", viz="heatmap"),
                     "heatmap")
    m = ch["matrix"]
    assert m["rows"] == ["HKG", "SHA", "TPE"] and m["cols"] == ["buy", "make"]
    assert m["values"] == [[20.0, None], [0.0, 7.0], [10.0, 5.0]]


def test_legacy_series_unchanged():
    # exactly what worksheet_run did: str(label), -value sort, top 30
    ch = build_chart(COLS, ROWS, normalize_chart({"viz": "bar", "group_by": "site",
                                                  "measure": "qty", "agg": "sum"}), "bar")
    assert legacy_series(ch) == [{"label": "HKG", "value": 20.0},
                                 {"label": "TPE", "value": 15.0},
                                 {"label": "SHA", "value": 7.0}]
    # measure without group_by → one entry labelled by the measure column
    ch = build_chart(COLS, ROWS, normalize_chart({"viz": "kpi", "measure": "qty"}), "kpi")
    assert legacy_series(ch) == [{"label": "qty", "value": 42.0}]
    # neither → the default label and the row count
    ch = build_chart(COLS, ROWS, normalize_chart({"viz": "kpi"}), "kpi", default_label="Sheet")
    assert legacy_series(ch) == [{"label": "Sheet", "value": 6}]
    # distinct without group_by
    ch = build_chart(COLS, ROWS, normalize_chart({"viz": "kpi", "measure": "site",
                                                  "agg": "distinct"}), "kpi")
    assert legacy_series(ch) == [{"label": "site", "value": 3}]
    # top 30 and value order even when the chart itself is label-sorted
    cols, rows = ["k", "v"], [["k%03d" % i, i] for i in range(40)]
    ch = build_chart(cols, rows, cfg(category="k", measures=[{"col": "v"}], sort="label",
                                     top_n=200), "bar")
    ls = legacy_series(ch)
    assert len(ls) == 30 and ls[0] == {"label": "k039", "value": 39.0}
    assert legacy_series(None) == [] and legacy_series({"series": []}) == []


def test_legacy_series_time_like_sorted_by_label():
    cols, rows = ["m", "v"], [["2026-%02d" % m, 50 - m] for m in range(12, 0, -1)]
    ch = build_chart(cols, rows, cfg(category="m", measures=[{"col": "v"}]), "line")
    assert ch["categories"][:3] == ["2026-01", "2026-02", "2026-03"]
    ls = legacy_series(ch)
    assert [s["label"] for s in ls] == sorted(s["label"] for s in ls)


def test_category_cap_and_top_n():
    cols = ["k", "v"]
    rows = [["k%03d" % i, i] for i in range(250)]
    ch = build_chart(cols, rows, cfg(category="k", measures=[{"col": "v"}], top_n=999), "bar")
    assert len(ch["categories"]) == MAX_CATEGORIES and ch["truncated"] is True
    assert ch["categories"][0] == "k249"
    ch = build_chart(cols, rows, cfg(category="k", measures=[{"col": "v"}]), "bar")
    assert len(ch["categories"]) == 30 and ch["truncated"] is True
    # time-like labels: label order, not cut at top_n, capped at 200
    trows = [["%04d-%02d" % (2000 + i // 12, i % 12 + 1), i] for i in range(40)]
    ch = build_chart(cols, trows, cfg(category="k", measures=[{"col": "v"}]), "line")
    assert len(ch["categories"]) == 40 and ch["truncated"] is False
    assert ch["categories"][0] == "2000-01" and ch["categories"][-1] == "2003-04"
    trows = [["%04d-%02d" % (2000 + i // 12, i % 12 + 1), i] for i in range(260)]
    ch = build_chart(cols, trows, cfg(category="k", measures=[{"col": "v"}]), "line")
    assert len(ch["categories"]) == MAX_CATEGORIES and ch["truncated"] is True


def test_series_cap_keeps_largest_twelve():
    cols = ["k", "s", "v"]
    rows = [["a", "s%02d" % i, i] for i in range(20)]
    ch = build_chart(cols, rows, cfg(category="k", series_by="s", measures=[{"col": "v"}]), "bar")
    assert len(ch["series"]) == MAX_SERIES and ch["truncated"] is True
    assert [s["name"] for s in ch["series"]][:2] == ["s19", "s18"]
    wide = build_chart(cols, rows, cfg(category="k", measures=[
        {"col": "v", "as": "m%02d" % i} for i in range(15)]), "bar")
    assert len(wide["series"]) == MAX_SERIES and wide["truncated"] is True
    assert wide["series"][0]["name"] == "m00"


def test_combo_kinds_secondary_axis_and_area():
    ch = build_chart(COLS, ROWS, cfg(category="site", measures=[
        {"col": "qty", "as": "Sum"}, {"col": "qty", "agg": "count", "as": "N"}],
        secondary=["N"], line_series=["N"], viz="combo"), "combo")
    s = {x["name"]: x for x in ch["series"]}
    assert s["Sum"]["kind"] == "bar" and s["Sum"]["axis"] == "primary"
    assert s["N"]["kind"] == "line" and s["N"]["axis"] == "secondary"
    area = build_chart(COLS, ROWS, cfg(category="month", measures=[{"col": "qty"}], viz="area"), "area")
    assert area["series"][0]["kind"] == "area"
    assert build_chart(COLS, ROWS, cfg(category="site", viz="barh"), "barh")["series"][0]["kind"] == "bar"


def test_kpi_gauge_total_and_target():
    ch = build_chart(COLS, ROWS, cfg(measures=[{"col": "qty"}], target=50, viz="gauge"), "gauge")
    assert ch["type"] == "gauge" and ch["total"] == 42.0 and ch["target"] == 50.0
    assert ch["categories"] == ["qty"] and ch["series"][0]["values"] == [42.0]
