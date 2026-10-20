# -*- coding: utf-8 -*-
"""§68 wiring: /api/worksheet/run returns the chart payload built by
engine/charts.py, while the legacy `series` field stays what old tiles expect.
Reuses the v7 API fixtures (small preset)."""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ["DELTASIM_AUTOLOAD"] = "0"

from tests.test_api_v7 import admin, anon, env, loaded, login, planner  # noqa: E402,F401


def _run(client, ws):
    r = client.post("/api/worksheet/run", json={"sid": "s0", "worksheet": ws})
    assert r.status_code == 200, r.text
    return r.json()


def test_table_viz_has_no_chart(loaded, planner):
    out = _run(planner, {"id": "x", "kind": "table", "source": "Part", "viz": "table", "limit": 5})
    assert out.get("chart") in (None, {}) and out["series"] == []


def test_legacy_bar_keeps_series_and_gains_chart(loaded, planner):
    ws = {"id": "x", "kind": "table", "source": "Part", "viz": "bar", "group_by": "Site",
          "measure": "SafetyStock", "agg": "sum", "limit": 5}
    out = _run(planner, ws)
    assert out["series"] and all(set(s) >= {"label", "value"} for s in out["series"])
    ch = out["chart"]
    assert ch["type"] == "bar" and ch["categories"] and len(ch["series"]) == 1
    assert [s["label"] for s in out["series"]] == ch["categories"][:len(out["series"])]
    assert ch["series"][0]["values"][:len(out["series"])] == [s["value"] for s in out["series"]]


def test_long_format_multi_series(loaded, planner):
    ws = {"id": "x", "kind": "table", "source": "Part", "viz": "bar", "limit": 5,
          "chart": {"category": "Site", "series_by": "Type", "measures": [], "stacked": "stack"}}
    ch = _run(planner, ws)["chart"]
    assert 1 < len(ch["series"]) <= 12
    assert all(len(s["values"]) == len(ch["categories"]) for s in ch["series"])
    assert all(s["kind"] == "bar" for s in ch["series"])


def test_percent_stack_sums_to_100(loaded, planner):
    ws = {"id": "x", "kind": "table", "source": "Part", "viz": "bar", "limit": 5,
          "chart": {"category": "Site", "series_by": "Type", "measures": [], "stacked": "percent"}}
    ch = _run(planner, ws)["chart"]
    for i in range(len(ch["categories"])):
        tot = sum(s["values"][i] or 0 for s in ch["series"])
        assert tot == 0 or abs(tot - 100) < 1e-6


def test_wide_format_two_measures_and_combo(loaded, planner):
    ws = {"id": "x", "kind": "table", "source": "PlannedOrder", "viz": "combo", "limit": 5,
          "chart": {"category": "site",
                    "measures": [{"col": "qty", "agg": "sum", "as": "qty"},
                                 {"col": "late_days", "agg": "max", "as": "late"}],
                    "line_series": ["late"], "secondary": ["late"]}}
    ch = _run(planner, ws)["chart"]
    names = [s["name"] for s in ch["series"]]
    assert names == ["qty", "late"]
    late = ch["series"][1]
    assert late["kind"] == "line" and late["axis"] == "secondary"


def test_scatter_points_and_histogram_bins(loaded, planner):
    sc = _run(planner, {"id": "x", "kind": "table", "source": "PlannedOrder", "viz": "scatter", "limit": 5,
                        "chart": {"x": "qty", "y": "late_days", "category": "node"}})["chart"]
    assert sc["points"] and all(set(p) >= {"x", "y"} for p in sc["points"]) and len(sc["points"]) <= 2000
    hi = _run(planner, {"id": "x", "kind": "table", "source": "PlannedOrder", "viz": "histogram", "limit": 5,
                        "chart": {"measures": [{"col": "qty", "agg": "sum"}], "bins": 6}})["chart"]
    assert 1 <= len(hi["bins"]) <= 6 and sum(b["count"] for b in hi["bins"]) > 0


def test_heatmap_matrix_and_treemap_tree(loaded, planner):
    hm = _run(planner, {"id": "x", "kind": "table", "source": "Part", "viz": "heatmap", "limit": 5,
                        "chart": {"category": "Site", "series_by": "Type", "measures": []}})["chart"]
    m = hm["matrix"]
    assert len(m["values"]) == len(m["rows"]) and all(len(r) == len(m["cols"]) for r in m["values"])
    tm = _run(planner, {"id": "x", "kind": "table", "source": "Part", "viz": "treemap", "limit": 5,
                        "chart": {"category": "Site", "series_by": "Type", "measures": []}})["chart"]
    assert tm["tree"] and all(set(n) >= {"name", "parent", "value"} for n in tm["tree"])


def test_kpi_total_and_target(loaded, planner):
    out = _run(planner, {"id": "x", "kind": "table", "source": "PlannedOrder", "viz": "kpi", "limit": 5,
                         "measure": "qty", "agg": "sum", "chart": {"measures": [{"col": "qty", "agg": "sum"}], "target": 10}})
    ch = out["chart"]
    assert ch["total"] is not None and ch["target"] == 10
    assert out["series"] and abs(out["series"][0]["value"] - ch["total"]) < 1e-6


def test_saved_worksheet_round_trips_chart(loaded, planner):
    ws = {"name": "chart rt", "kind": "table", "source": "Part", "viz": "donut",
          "chart": {"category": "Site", "measures": [], "top_n": 5}}
    saved = planner.post("/api/worksheets", json=ws).json()
    assert saved["viz"] == "donut" and saved["chart"]["category"] == "Site" and saved["chart"]["top_n"] == 5
    planner.delete(f"/api/worksheets/{saved['id']}")
