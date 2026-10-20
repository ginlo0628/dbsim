# -*- coding: utf-8 -*-
"""v10 API acceptance (CONTRACTS.md §49–§51): advanced joins (first / expand /
aggregate, left / inner, order, default columns, stats, column groups, exact
400 texts), /api/join/suggest, the BOM view (hand-built store + API) and the
`bom` worksheet kind / seeds.

Reuses the fixtures of tests/test_api_v7.py and the H fixture of conftest.
"""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ["DELTASIM_AUTOLOAD"] = "0"

import app as appmod  # noqa: E402
from engine.incremental import IncrementalPlanner  # noqa: E402
from engine.mrp import TODAY  # noqa: E402
from tests.test_api_v7 import (  # noqa: E402,F401
    admin, anon, cell, env, first_key, loaded, login, planner)
from tests.test_api_v8 import _v7_file  # noqa: E402

PS_ON = [["Name", "PartName"], ["Site", "Site"]]


def run(client, ws, sid="s0", offset=0, status=200):
    r = client.post("/api/worksheet/run", json={"sid": sid, "worksheet": ws, "offset": offset})
    assert r.status_code == status, r.text
    return r.json()


def table_rows(client, name, limit=1000):
    t = client.get(f"/api/table/{name}", params={"limit": limit}).json()
    assert t["total"] <= limit
    cols = t["columns"]
    return [dict(zip(cols, r)) for r in t["rows"]], cols


def part_sources(client):
    rows, cols = table_rows(client, "PartSource")
    by = {}
    for r in rows:
        by.setdefault((r["PartName"], r["Site"]), []).append(r)
    return by, cols


# ------------------------------------------------------------ §49 first mode

def test_first_mode_defaults_order_stats_and_groups(loaded, planner):
    base = run(planner, {"source": "Part", "limit": 5})
    assert base["joins"] == [] and base["column_groups"] == [
        {"name": "Part", "label": {"en": "Parts", "zh": "料號主檔"}, "columns": base["columns"]}]

    out = run(planner, {"source": "Part", "limit": 1000,
                        "joins": [{"table": "PartSource", "on": PS_ON}]})
    _, ps_cols = part_sources(planner)
    expected = [f"PartSource.{c}" for c in ps_cols if c not in ("id", "PartName", "Site")]
    assert out["columns"] == base["columns"] + expected, \
        "default columns = right columns minus the pair columns minus id, right after the base"
    st = out["joins"]
    assert len(st) == 1 and set(st[0]) == {"table", "mode", "type", "prefix", "matched",
                                           "unmatched", "rows_out"}
    assert st[0]["table"] == "PartSource" and st[0]["mode"] == "first" and st[0]["type"] == "left"
    assert st[0]["prefix"] == "PartSource." and st[0]["matched"] + st[0]["unmatched"] == base["total"]
    assert st[0]["rows_out"] == out["total"] == base["total"], "first keeps one row per base row"
    assert st[0]["matched"] > 0
    assert out["column_groups"] == [
        {"name": "Part", "label": {"en": "Parts", "zh": "料號主檔"}, "columns": base["columns"]},
        {"name": "PartSource", "label": {"en": "Part Sources", "zh": "供應來源"}, "columns": expected}]
    assert out["editable_columns"] == [] and out["key"] == "id"

    # groups follow the selected output order
    sel = run(planner, {"source": "Part", "limit": 3, "joins": [{"table": "PartSource", "on": PS_ON}],
                        "columns": ["PartSource.Yield", "Name", "PartSource.FixedLeadTime"]})
    assert sel["columns"] == ["PartSource.Yield", "Name", "PartSource.FixedLeadTime"]
    assert sel["column_groups"] == [
        {"name": "Part", "label": {"en": "Parts", "zh": "料號主檔"}, "columns": ["Name"]},
        {"name": "PartSource", "label": {"en": "Part Sources", "zh": "供應來源"}, "columns": ["PartSource.Yield", "PartSource.FixedLeadTime"]}]

    # order decides which row "first" is
    by, _ = part_sources(planner)
    multi = [k for k, v in by.items() if len(v) >= 2 and len({r["Priority"] for r in v}) >= 2]
    if not multi:
        pytest.skip("no part with two differently prioritised sources in this data set")
    name, site = multi[0]
    pri = sorted(float(r["Priority"]) for r in by[(name, site)])
    for desc, want in ((False, pri[0]), (True, pri[-1])):
        got = run(planner, {"source": "Part", "limit": 5,
                            "filter": {"q": "", "where": [{"col": "Name", "op": "=", "value": name},
                                                          {"col": "Site", "op": "=", "value": site}]},
                            "columns": ["Name", "PartSource.Priority"],
                            "joins": [{"table": "PartSource", "on": PS_ON, "columns": ["Priority"],
                                       "order": {"col": "Priority", "desc": desc}}]})
        assert got["total"] == 1 and float(got["rows"][0][1]) == want, (desc, got["rows"])


# ------------------------------------------------- §49 inner / expand / aggregate

def test_inner_and_expand(loaded, planner):
    base = run(planner, {"source": "IndependentDemand", "limit": 1})
    inner = run(planner, {"source": "IndependentDemand", "limit": 1000,
                          "joins": [{"table": "Part", "on": [["PartName", "Name"], ["Site", "Site"]],
                                     "type": "inner", "columns": ["Type", "ProductFamily"]}]})
    st = inner["joins"][0]
    assert st["type"] == "inner" and st["rows_out"] == st["matched"] == inner["total"] <= base["total"]
    ti = inner["columns"].index("Part.Type")
    assert inner["rows"] and all(r[ti] is not None for r in inner["rows"]), "inner drops unmatched rows"
    assert inner["column_groups"][1] == {"name": "Part", "label": {"en": "Parts", "zh": "料號主檔"},
                                         "columns": ["Part.Type", "Part.ProductFamily"]}

    by, _ = part_sources(planner)
    parts = run(planner, {"source": "Part", "limit": 1})
    exp = run(planner, {"source": "Part", "limit": 1000, "columns": ["id", "Name", "Site", "PartSource.id", "PartSource.Priority"],
                        "joins": [{"table": "PartSource", "on": PS_ON, "mode": "expand",
                                   "columns": ["id", "Priority"]}]})
    st = exp["joins"][0]
    n_match_rows = sum(len(by.get((r["Name"], r["Site"]), [])) for r in table_rows(planner, "Part")[0])
    assert st["mode"] == "expand" and st["matched"] + st["unmatched"] == parts["total"]
    assert st["rows_out"] == exp["total"] == n_match_rows + st["unmatched"], \
        "one row per (base row x matching right row); unmatched left rows stay once"
    ki, ri = exp["columns"].index("id"), exp["columns"].index("PartSource.id")
    keys = [r[ki] for r in exp["rows"]]
    assert len(set(keys)) == len(keys), "expanded rows have unique keys"
    matched_rows = [r for r in exp["rows"] if r[ri] is not None]
    assert matched_rows and all("|" in r[ki] and r[ki].endswith("|" + str(r[ri])) for r in matched_rows), \
        "key becomes <base key>|<right id>"
    assert exp["editable_columns"] == [] and exp["key"] == "id"
    sc = planner.post("/api/scenario", json={"name": "expand"}).json()["sid"]
    on_branch = run(planner, {"source": "Part", "limit": 1,
                              "joins": [{"table": "PartSource", "on": PS_ON, "mode": "expand"}]}, sid=sc)
    assert on_branch["editable_columns"] == [], "expand is read-only even where cells are normally editable"
    plain = run(planner, {"source": "Part", "limit": 1,
                          "joins": [{"table": "PartSource", "on": PS_ON}]}, sid=sc)
    assert plain["editable_columns"], "first mode keeps the base table editable on a branch"
    planner.delete(f"/api/scenario/{sc}")

    exp_inner = run(planner, {"source": "Part", "limit": 1000,
                              "joins": [{"table": "PartSource", "on": PS_ON, "mode": "expand",
                                         "type": "inner", "columns": ["id"]}]})
    assert exp_inner["total"] == n_match_rows


def test_aggregate_mode(loaded, planner):
    by, _ = part_sources(planner)
    out = run(planner, {"source": "Part", "limit": 1000,
                        "columns": ["Name", "Site", "PartSource.n_src", "PartSource.sum_min",
                                    "PartSource.max_Priority", "PartSource.distinct_Type",
                                    "PartSource.first_FixedLeadTime", "PartSource.avg_Yield"],
                        "joins": [{"table": "PartSource", "on": PS_ON, "mode": "aggregate",
                                   "order": {"col": "Priority", "desc": False},
                                   "aggregates": [
                                       {"agg": "count", "as": "n_src"},
                                       {"col": "MinimumQty", "agg": "sum", "as": "sum_min"},
                                       {"col": "Priority", "agg": "max"},
                                       {"col": "Type", "agg": "distinct"},
                                       {"col": "FixedLeadTime", "agg": "first"},
                                       {"col": "Yield", "agg": "avg"}]}]})
    st = out["joins"][0]
    assert st["mode"] == "aggregate" and st["rows_out"] == out["total"]
    assert out["column_groups"][1]["columns"] == [
        "PartSource.n_src", "PartSource.sum_min", "PartSource.max_Priority",
        "PartSource.distinct_Type", "PartSource.first_FixedLeadTime", "PartSource.avg_Yield"]
    c = {name: i for i, name in enumerate(out["columns"])}
    total_n = 0
    for r in out["rows"]:
        srcs = by.get((r[c["Name"]], r[c["Site"]]), [])
        n = r[c["PartSource.n_src"]]
        assert n == len(srcs)
        total_n += n
        if not srcs:
            assert r[c["PartSource.sum_min"]] is None and r[c["PartSource.max_Priority"]] is None
            continue
        assert abs(r[c["PartSource.sum_min"]] - sum(float(s["MinimumQty"] or 0) for s in srcs)) < 1e-6
        assert r[c["PartSource.max_Priority"]] == max(float(s["Priority"]) for s in srcs)
        assert r[c["PartSource.distinct_Type"]] == len({s["Type"] for s in srcs})
        lowest = min(srcs, key=lambda s: float(s["Priority"]))
        assert r[c["PartSource.first_FixedLeadTime"]] == lowest["FixedLeadTime"], "first follows order"
        assert abs(r[c["PartSource.avg_Yield"]] - sum(float(s["Yield"]) for s in srcs) / len(srcs)) < 1e-6
    parts, _ = table_rows(planner, "Part")
    assert total_n == sum(len(by.get((p["Name"], p["Site"]), [])) for p in parts) > 0
    assert st["matched"] == sum(1 for p in parts if by.get((p["Name"], p["Site"])))


def test_chained_join_uses_an_earlier_joins_column(loaded, planner):
    direct = run(planner, {"source": "IndependentDemand", "limit": 50,
                           "columns": ["id", "PartName", "Site", "PartSource.FixedLeadTime"],
                           "joins": [{"table": "PartSource", "on": [["PartName", "PartName"], ["Site", "Site"]],
                                      "columns": ["FixedLeadTime"]}]})
    chained = run(planner, {"source": "IndependentDemand", "limit": 50,
                            "columns": ["id", "PartName", "Site", "Part.Name", "PartSource.FixedLeadTime"],
                            "joins": [
                                {"table": "Part", "on": [["PartName", "Name"], ["Site", "Site"]],
                                 "columns": ["Name", "Type"]},
                                {"table": "PartSource", "on": [["Part.Name", "PartName"], ["Part.Site", "Site"]],
                                 "columns": ["FixedLeadTime"]}]}, status=400)
    assert 'Join column "Part.Site" is not in the base table or an earlier join' == chained["detail"], \
        "Site was a pair column, so it is not among the defaulted/selected Part columns"
    chained = run(planner, {"source": "IndependentDemand", "limit": 50,
                            "columns": ["id", "PartName", "Site", "Part.Name", "PartSource.FixedLeadTime"],
                            "joins": [
                                {"table": "Part", "on": [["PartName", "Name"], ["Site", "Site"]],
                                 "columns": ["Name", "Site", "Type"]},
                                {"table": "PartSource", "on": [["Part.Name", "PartName"], ["Part.Site", "Site"]],
                                 "columns": ["FixedLeadTime"]}]})
    assert len(chained["joins"]) == 2 and [g["name"] for g in chained["column_groups"]] == \
        ["IndependentDemand", "Part", "PartSource"]
    di, ci = direct["columns"].index("PartSource.FixedLeadTime"), chained["columns"].index("PartSource.FixedLeadTime")
    assert [r[di] for r in direct["rows"]] == [r[ci] for r in chained["rows"]]
    assert chained["column_groups"][2]["columns"] == ["PartSource.FixedLeadTime"]


def test_join_validation_messages(loaded, planner):
    cases = [
        ({"table": "PartSource", "on": [["Name", "Nope"]]}, '"PartSource" has no column Nope'),
        ({"table": "PartSource", "on": [["Nope", "PartName"]]}, 'Join column "Nope" is not in the base table or an earlier join'),
        ({"table": "PartSource", "on": PS_ON, "columns": ["Yield", "Bogus"]}, '"PartSource" has no column Bogus'),
        ({"table": "PartSource", "on": PS_ON, "order": {"col": "Bogus"}}, '"PartSource" has no column Bogus'),
        ({"table": "PartSource", "on": PS_ON, "mode": "aggregate"}, "mode=aggregate needs at least one aggregates entry"),
        ({"table": "PartSource", "on": PS_ON, "mode": "aggregate",
          "aggregates": [{"col": "Bogus", "agg": "sum"}]}, '"PartSource" has no column Bogus'),
    ]
    for j, msg in cases:
        out = run(planner, {"source": "Part", "limit": 1, "joins": [j]}, status=400)
        assert out["detail"] == msg, (j, out)
    out = run(planner, {"source": "Part", "limit": 1, "joins": [{"table": "Nope", "on": PS_ON}]}, status=404)
    assert "Unknown table" in out["detail"]
    # an aggregate without a column is only legal for count
    ws = planner.post("/api/worksheets", json={
        "name": "agg", "source": "Part",
        "joins": [{"table": "PartSource", "on": PS_ON, "mode": "aggregate", "type": "inner",
                   "order": {"col": "Priority", "desc": True},
                   "aggregates": [{"agg": "sum"}, {"agg": "count"}, {"col": "Yield", "agg": "bogus", "as": "y"}]}]}).json()
    assert ws["joins"] == [{"table": "PartSource", "on": PS_ON, "type": "inner", "mode": "aggregate",
                            "order": {"col": "Priority", "desc": True}, "columns": [],
                            "aggregates": [{"col": None, "agg": "count", "as": None},
                                           {"col": "Yield", "agg": "sum", "as": "y"}],
                            "prefix": "PartSource."}]
    planner.delete(f"/api/worksheets/{ws['id']}")


# ------------------------------------------------------------- §49 suggest

def test_join_suggest_heuristics(loaded, planner):
    part_cols = planner.get("/api/table/Part", params={"limit": 1}).json()["columns"]
    r = planner.get("/api/join/suggest", params={"right": "PartSource", "left_cols": ",".join(part_cols)})
    assert r.status_code == 200
    assert r.json() == {"pairs": [["Name", "PartName"], ["Site", "Site"]], "reason": "Matched by column name"}
    assert planner.get("/api/join/suggest", params={"right": "PartSource", "left": "Part"}).json()["pairs"] == \
        [["Name", "PartName"], ["Site", "Site"]]
    r = planner.get("/api/join/suggest", params={"right": "Part", "left": "IndependentDemand"}).json()
    assert r["pairs"] == [["PartName", "Name"], ["Site", "Site"]]
    r = planner.get("/api/join/suggest", params={"right": "Part", "left": "BillOfMaterial"}).json()
    assert r["pairs"] == [["AssemblyName", "Name"], ["AssemblySiteValue", "Site"]]
    r = planner.get("/api/join/suggest", params={"right": "PartSource", "left": "ForecastDetail"}).json()
    assert r["pairs"] == [["PartName", "PartName"], ["PartSite", "Site"]]
    r = planner.get("/api/join/suggest", params={"right": "Site", "left": "Part"}).json()
    assert r["pairs"] == [["Site", "Value"]] or r["pairs"] == [], r
    # generic columns are never suggested
    r = planner.get("/api/join/suggest", params={"right": "IndependentDemand",
                                                 "left_cols": "id,Type,Description,DueDate,RequestDate"}).json()
    assert r["pairs"] == [] and r["reason"] and r["reason"] != "Matched by column name"
    r = planner.get("/api/join/suggest", params={"right": "Part", "left_cols": "Type,Description"}).json()
    assert r["pairs"] == []
    assert planner.get("/api/join/suggest", params={"right": "Nope", "left": "Part"}).status_code == 404
    assert planner.get("/api/join/suggest", params={"left": "Part"}).status_code == 400
    assert planner.get("/api/join/suggest", params={"right": "Part"}).status_code == 400
    # calculated tables work too (their lower-case columns simply find no partner)
    r = planner.get("/api/join/suggest", params={"right": "Shortage", "left": "Part"}).json()
    assert isinstance(r["pairs"], list) and r["reason"]
    # two site-like columns on the left still yield a single site pair
    r = planner.get("/api/join/suggest", params={"right": "Part",
                                                 "left_cols": "CustomerId,CustomerSite,PartName,PartSite"}).json()
    assert r["pairs"] == [["PartName", "Name"], ["PartSite", "Site"]]


# ------------------------------------------------------------ §50 BOM view

def _bom_net(H):
    """FG -> SUB (x2, scrap 10%) -> RAW (x3); FG -> ALT via a Planning row at 50%;
    FG -> OLD expired in 2020; RAW -> FG closes a cycle."""
    return H.build_scn(
        parts=[
            H.mk_part("FG", "F1", type="Make", lead_time=7, yld=0.8),
            H.mk_part("SUB", "F1", type="Make", lead_time=5, yld=0.9),
            H.mk_part("RAW", "F1", type="Buy", lead_time=14, onhand=50.0),
            H.mk_part("ALT", "F1", type="Buy", lead_time=3),
            H.mk_part("OLD", "F1", type="Buy", lead_time=3),
        ],
        boms=[
            H.mk_bom("B1", "FG", "SUB", qty_per=2.0, scrap=0.1),
            H.mk_bom("B2", "SUB", "RAW", qty_per=3.0),
            H.mk_bom("B3", "FG", "ALT", qty_per=1.0, bom_type="Planning", option_ratio=50.0),
            H.mk_bom("B4", "FG", "OLD", qty_per=4.0),
            H.mk_bom("B5", "RAW", "FG", qty_per=1.0),
        ],
        demands=[H.mk_demand("D1", "FG", 100.0, "2026-12-01")],
    )


def test_bom_tree_hand_built(H):
    store, base = _bom_net(H)
    base.set("BillOfMaterial", store.table("BillOfMaterial").idx_of("B4"), "EffectiveOutDate", "2020-01-01")
    ip = IncrementalPlanner(base, today=TODAY)
    ip.full()

    rows, truncated = appmod._bom_tree(base, ip, "FG@F1", "down", 8, TODAY, True)
    assert truncated is False
    by_node = {}
    for r in rows:
        by_node.setdefault(r["node"], []).append(r)
    ids = {r["id"]: r for r in rows}
    assert [r["id"] for r in rows] == [f"r{i}" for i in range(1, len(rows) + 1)], "ids in DFS order"
    sub = by_node["SUB@F1"][0]
    assert sub["parent_id"] is None and sub["level"] == 1 and sub["qty_per"] == 2.0 and sub["scrap"] == 0.1
    assert abs(sub["cum_qty"] - 2.0 * 1.1 / 0.8) < 1e-6, "qty_per x (1+scrap) / yield(assembly FG)"
    assert sub["children"] == 1 and sub["effective"] is True and sub["cycle"] is False
    assert sub["type"] == "Make" and sub["lead_time"] == 5.0 and sub["yield"] == 0.9
    raw = by_node["RAW@F1"][0]
    assert raw["parent_id"] == sub["id"] and raw["level"] == 2
    assert abs(raw["cum_qty"] - 2.0 * 1.1 / 0.8 * 3.0 / 0.9) < 1e-6, "chained through SUB's yield"
    assert raw["onhand"] == 50.0 and raw["children"] == 1
    assert rows.index(raw) == rows.index(sub) + 1, "depth first: RAW right after SUB"
    fg_cycle = by_node["FG@F1"][0]
    assert fg_cycle["parent_id"] == raw["id"] and fg_cycle["cycle"] is True and fg_cycle["level"] == 3
    assert ids[fg_cycle["parent_id"]]["node"] == "RAW@F1"
    assert not any(r["parent_id"] == fg_cycle["id"] for r in rows), "a cycle row is not expanded"
    alt = by_node["ALT@F1"][0]
    assert alt["bom_type"] == "Planning" and alt["option_ratio"] == 50.0
    assert abs(alt["cum_qty"] - 1.0 / 0.8 * 0.5) < 1e-6, "Planning rows multiply by ratio/100"
    old = by_node["OLD@F1"][0]
    assert old["effective"] is False and old["effective_out"] == "2020-01-01" and old["effective_in"] is None
    assert old["cum_qty"] == pytest.approx(4.0 / 0.8)
    assert {r["node"] for r in rows} == {"SUB@F1", "RAW@F1", "FG@F1", "ALT@F1", "OLD@F1"}
    for r in rows:
        assert set(r) == {"id", "parent_id", "level", "node", "part", "site", "type", "family",
                          "qty_per", "scrap", "bom_type", "option_ratio", "alternate",
                          "effective_in", "effective_out", "effective", "cum_qty", "lead_time",
                          "yield", "onhand", "late_days", "shortage", "children", "cycle"}
        assert r["shortage"] == (r["late_days"] > 0) or r["shortage"] is True

    # include_expired=false drops OLD; levels limits depth; cap truncates
    rows2, _ = appmod._bom_tree(base, ip, "FG@F1", "down", 8, TODAY, False)
    assert "OLD@F1" not in {r["node"] for r in rows2} and len(rows2) == len(rows) - 1
    rows1, _ = appmod._bom_tree(base, ip, "FG@F1", "down", 1, TODAY, True)
    assert all(r["level"] == 1 for r in rows1) and len(rows1) == 3
    rows_c, trunc = appmod._bom_tree(base, ip, "FG@F1", "down", 8, TODAY, True, cap=2)
    assert trunc is True and len(rows_c) == 2
    # as_of inside the OLD window makes it effective
    rows3, _ = appmod._bom_tree(base, ip, "FG@F1", "down", 8, "2019-06-01", False)
    assert "OLD@F1" in {r["node"] for r in rows3}

    # up: where-used from RAW, qty_per = RAW's usage in each parent, cum chained the same way
    up, _ = appmod._bom_tree(base, ip, "RAW@F1", "up", 8, TODAY, True)
    sub_u = next(r for r in up if r["node"] == "SUB@F1")
    assert sub_u["level"] == 1 and sub_u["qty_per"] == 3.0
    assert abs(sub_u["cum_qty"] - 3.0 / 0.9) < 1e-6
    fg_u = next(r for r in up if r["node"] == "FG@F1" and r["parent_id"] == sub_u["id"])
    assert fg_u["level"] == 2 and fg_u["qty_per"] == 2.0
    assert abs(fg_u["cum_qty"] - 3.0 / 0.9 * 2.0 * 1.1 / 0.8) < 1e-6, "same number as the down path"
    raw_u = next(r for r in up if r["node"] == "RAW@F1")
    assert raw_u["cycle"] is True and raw_u["parent_id"] == fg_u["id"]


def test_bom_api_shape_and_errors(loaded, planner):
    t = planner.get("/api/table/BillOfMaterial", params={"limit": 5}).json()
    asm = dict(zip(t["columns"], t["rows"][0]))
    name, site = asm["AssemblyName"], asm["AssemblySiteValue"]
    r = planner.get("/api/scenario/s0/bom", params={"part": name, "site": site})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["root"] == {"node": f"{name}@{site}", "part": name, "site": site,
                           "type": out["root"]["type"], "family": out["root"]["family"]}
    assert out["direction"] == "down" and out["levels"] == 8 and out["as_of"] == TODAY
    assert out["total"] == len(out["rows"]) > 0 and out["truncated"] is False
    ids = {r["id"] for r in out["rows"]}
    seen = set()
    for row in out["rows"]:
        assert row["parent_id"] is None or row["parent_id"] in seen, "parents precede children (DFS)"
        seen.add(row["id"])
        assert row["cum_qty"] > 0 and row["level"] >= 1
        assert (row["parent_id"] is None) == (row["level"] == 1)
    assert planner.get("/api/scenario/s0/bom", params={"part": name}).json()["root"]["site"]
    up = planner.get("/api/scenario/s0/bom", params={"part": asm["ComponentName"],
                                                     "site": asm["ComponentSiteValue"], "direction": "up"}).json()
    assert up["direction"] == "up" and any(r["node"] == f"{name}@{site}" for r in up["rows"])
    one = planner.get("/api/scenario/s0/bom", params={"part": name, "site": site, "levels": 1}).json()
    assert one["levels"] == 1 and all(r["level"] == 1 for r in one["rows"])
    assert planner.get("/api/scenario/s0/bom", params={"part": "NO-SUCH"}).status_code == 404
    assert planner.get("/api/scenario/s0/bom", params={"part": name, "site": "NOWHERE"}).status_code == 404
    assert planner.get("/api/scenario/s0/bom").status_code == 400
    assert planner.get("/api/scenario/s0/bom", params={"part": name, "direction": "side"}).status_code == 400
    assert planner.get("/api/scenario/s0/bom", params={"part": name, "as_of": "2026/01/01"}).status_code == 400
    assert planner.get("/api/scenario/s0/bom", params={"part": name, "as_of": "2027-03-04"}).json()["as_of"] == "2027-03-04"


# ------------------------------------------------------ bom kind and seeds

def test_bom_kind_and_seeds(loaded, planner, admin, env):
    r = planner.post("/api/worksheets", json={"kind": "bom", "name": "B",
                                               "bom": {"part": "X", "direction": "side", "levels": 99,
                                                       "include_expired": False}})
    assert r.status_code == 200
    assert r.json()["bom"] == {"part": "X", "site": "", "direction": "down", "levels": 20,
                               "include_expired": False}
    assert "source" not in r.json()
    inferred = planner.post("/api/worksheets", json={"name": "B2", "bom": {"part": "Y"}}).json()
    assert inferred["kind"] == "bom" and inferred["bom"]["levels"] == 8 and inferred["bom"]["include_expired"] is True
    for w in (r.json(), inferred):
        planner.delete(f"/api/worksheets/{w['id']}")

    out = planner.get("/api/workbooks").json()
    sheets = {w["id"]: w for w in out["worksheets"]}
    books = {w["id"]: w for w in out["workbooks"]}
    bom = sheets["ws_bom"]
    assert bom["kind"] == "bom" and bom["name"] == "BOM Viewer" and bom["owner"] == "system"
    assert bom["bom"]["part"] == sheets["ws_network"]["network"]["part"] and bom["bom"]["part"].startswith("TM32")
    assert bom["bom"]["site"] == sheets["ws_network"]["network"]["site"]
    assert bom["bom"] == {**bom["bom"], "direction": "down", "levels": 8, "include_expired": True}
    assert books["wb2"]["sheets"][-2:] == ["ws_part_source", "ws_bom"]
    assert planner.get("/api/scenario/s0/bom", params=bom["bom"]).status_code == 200
    ps = sheets["ws_part_source"]["joins"][0]
    assert ps["mode"] == "first" and ps["type"] == "left" and ps["order"] == {"col": "Priority", "desc": False}
    got = run(planner, sheets["ws_part_source"])
    assert got["joins"][0]["mode"] == "first" and got["column_groups"][1]["name"] == "PartSource"

    # upgrading an existing file adds ws_bom and gives the old ws_part_source its order
    d = env / "v10up"
    d.mkdir()
    f = d / "workbooks.json"
    blob = _v7_file()
    blob["worksheets"] += [
        {"id": "ws_network", "name": "供應網路", "kind": "network", "owner": "system",
         "network": {"part": "TM32-X", "site": "F1", "up": 2, "down": 2}},
        {"id": "ws_part_source", "name": "料號與供應來源", "kind": "table", "owner": "system", "source": "Part",
         "joins": [{"table": "PartSource", "on": PS_ON, "columns": ["FixedLeadTime"], "prefix": "PartSource."}],
         "columns": ["Name", "PartSource.FixedLeadTime"]},
    ]
    blob["workbooks"][0]["sheets"].append("ws_network")
    blob["workbooks"][1]["sheets"].append("ws_part_source")
    f.write_text(json.dumps(blob, ensure_ascii=False), encoding="utf-8")
    mp = pytest.MonkeyPatch()
    mp.setattr(appmod, "WORKBOOK_FILE", f)
    mp.setattr(appmod, "WB", {"workbooks": {}, "worksheets": {}})
    mp.setattr(appmod, "_wb_seq", {"wb": 0, "ws": 0})
    mp.setattr(appmod, "_wb_state", {"ready": False})
    try:
        out = admin.get("/api/workbooks").json()
        sheets = {w["id"]: w for w in out["worksheets"]}
        books = {w["id"]: w for w in out["workbooks"]}
        assert "ws_bom" in sheets and books["wb2"]["sheets"][-1] == "ws_bom"
        assert sheets["ws_bom"]["bom"]["part"].startswith("TM32") and sheets["ws_bom"]["bom"]["direction"] == "down"
        j = sheets["ws_part_source"]["joins"][0]
        assert j["mode"] == "first" and j["order"] == {"col": "Priority", "desc": False}
        assert j["columns"] == ["FixedLeadTime"], "the user's column choice is kept"
        assert sheets["ws_network"]["network"]["part"] == "TM32-X", "existing seeds are not re-targeted"
        on_disk = json.loads(f.read_text(encoding="utf-8"))
        assert {w["id"] for w in on_disk["worksheets"]} >= {"ws_bom", "ws_site_month_demand"}
    finally:
        mp.undo()
