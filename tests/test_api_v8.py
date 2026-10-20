# -*- coding: utf-8 -*-
"""v8 API acceptance (CONTRACTS.md §41–§45): supply network, worksheet joins
and paging, crosstab, worksheet-kind validation and the seed upgrade.

Reuses the fixtures of tests/test_api_v7.py (temp-dir users/secret/workbooks
files, logged-in clients, the small preset); importing them into this module's
namespace is how pytest picks them up here.
"""
import json
import os
import re
import sys
from datetime import date

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app as appmod  # noqa: E402
from tests.test_api_v7 import (  # noqa: E402,F401
    admin, anon, cell, env, first_key, loaded, login, planner)

NODE_KEYS = {"node", "part", "site", "type", "family", "level", "onhand", "late_days",
             "planned_orders", "demand", "sched_receipt", "planned_receipt",
             "projected_min", "lead_time", "yield", "shortage"}
EDGE_KEYS = {"source", "target", "kind", "qty_per", "ratio"}


def tm32(client):
    t = client.get("/api/table/Part", params={"q": "TM32", "limit": 20}).json()
    ni, si = t["columns"].index("Name"), t["columns"].index("Site")
    for row in t["rows"]:
        if str(row[ni]).startswith("TM32"):
            return row[ni], row[si]
    pytest.skip("no TM32 part in this data set")


def run(client, sid, ws, offset=0):
    r = client.post("/api/worksheet/run", json={"sid": sid, "worksheet": ws, "offset": offset})
    assert r.status_code == 200, r.text
    return r.json()


def crosstab(client, ws, sid="s0"):
    return client.post("/api/worksheet/crosstab", json={"sid": sid, "worksheet": ws})


PART_SOURCE_JOIN = {"table": "PartSource", "on": [["Name", "PartName"], ["Site", "Site"]],
                    "columns": ["FixedLeadTime", "Yield", "Type"], "prefix": "PartSource."}


# ----------------------------------------------------------- §41 network

def test_network_shape_and_levels(loaded, planner):
    part, site = tm32(planner)
    r = planner.get("/api/scenario/s0/network", params={"part": part, "up": 2, "down": 2})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["root"] == f"{part}@{site}", "site omitted -> the part's first Part row"
    assert out["up"] == 2 and out["down"] == 2 and out["truncated"] is False
    assert isinstance(out["ms"], (int, float))
    nodes = {n["node"]: n for n in out["nodes"]}
    assert out["root"] in nodes and nodes[out["root"]]["level"] == 0
    assert len(nodes) > 1, "a TM32 wafer item has components and consumers"
    for n in out["nodes"]:
        assert set(n) == NODE_KEYS, n["node"]
        assert -2 <= n["level"] <= 2
        assert n["node"] == f"{n['part']}@{n['site']}"
        assert n["shortage"] == (n["late_days"] > 0 or n["projected_min"] < 0)
        for k in ("onhand", "demand", "sched_receipt", "planned_receipt", "projected_min"):
            assert isinstance(n[k], (int, float)), (n["node"], k)
        assert n["lead_time"] is None or isinstance(n["lead_time"], float)
    assert any(n["level"] < 0 for n in out["nodes"]), "upstream (components) present"
    assert any(n["level"] > 0 for n in out["nodes"]), "downstream (where-used) present"
    assert out["edges"], "edges between the returned nodes"
    for e in out["edges"]:
        assert set(e) == EDGE_KEYS
        assert e["source"] in nodes and e["target"] in nodes
        assert e["kind"] in ("bom", "transfer")
        if e["kind"] == "bom":
            assert isinstance(e["qty_per"], float)
        # material flows source -> target: an edge into the root comes from upstream,
        # an edge out of the root goes downstream
        if e["target"] == out["root"]:
            assert nodes[e["source"]]["level"] < 0
        if e["source"] == out["root"]:
            assert nodes[e["target"]]["level"] > 0
    # explicit site and the planner-visible branch both work
    sc = planner.post("/api/scenario", json={"name": "net"}).json()
    r2 = planner.get(f"/api/scenario/{sc['sid']}/network",
                     params={"part": part, "site": site, "up": 1, "down": 1})
    assert r2.status_code == 200 and r2.json()["root"] == out["root"]
    assert all(-1 <= n["level"] <= 1 for n in r2.json()["nodes"])
    planner.delete(f"/api/scenario/{sc['sid']}")


def test_network_depth_zero_clamping_and_404(loaded, planner):
    part, site = tm32(planner)
    out = planner.get("/api/scenario/s0/network", params={"part": part, "up": 0, "down": 0}).json()
    assert [n["node"] for n in out["nodes"]] == [f"{part}@{site}"] and out["edges"] == []
    out = planner.get("/api/scenario/s0/network", params={"part": part, "up": 99, "down": -3}).json()
    assert out["up"] == 6 and out["down"] == 0
    assert all(n["level"] <= 0 for n in out["nodes"])
    r = planner.get("/api/scenario/s0/network", params={"part": "NO-SUCH-PART"})
    assert r.status_code == 404 and "not found" in r.json()["detail"]
    r = planner.get("/api/scenario/s0/network", params={"part": part, "site": "NOWHERE"})
    assert r.status_code == 404
    assert planner.get("/api/scenario/s0/network").status_code == 400


def test_network_truncates_at_cap(loaded, planner, monkeypatch):
    part, _ = tm32(planner)
    monkeypatch.setattr(appmod, "_NET_CAP", 3)
    out = planner.get("/api/scenario/s0/network", params={"part": part, "up": 6, "down": 6}).json()
    assert out["truncated"] is True and len(out["nodes"]) == 3
    assert out["nodes"][0]["level"] == 0
    assert all(abs(n["level"]) <= 1 for n in out["nodes"]), "breadth-first: nearest first"
    nodes = {n["node"] for n in out["nodes"]}
    assert all(e["source"] in nodes and e["target"] in nodes for e in out["edges"])


# ------------------------------------------------------- §42 joins + paging

def test_join_widens_filters_sorts_and_pages(loaded, planner):
    base = run(planner, "s0", {"source": "Part", "limit": 10})
    assert {"columns", "rows", "total", "offset", "limit", "key", "editable_columns",
            "series", "ms"} <= set(base)
    assert base["offset"] == 0 and base["limit"] == 10 and base["key"] == "id"
    assert "PartSource.Yield" not in base["columns"]

    ws = {"source": "Part", "joins": [PART_SOURCE_JOIN], "limit": 10,
          "columns": ["id", "Name", "Site", "Type", "PartSource.FixedLeadTime",
                      "PartSource.Yield", "PartSource.Type"]}
    out = run(planner, "s0", ws)
    assert out["columns"] == ws["columns"], "joined columns are addressable by prefix+name"
    assert out["total"] == base["total"], "left join keeps every base row"
    pt, lt = out["columns"].index("PartSource.Type"), out["columns"].index("PartSource.FixedLeadTime")
    assert any(r[pt] is not None for r in out["rows"]), "right-side values arrive"
    # the joined values are those of a PartSource row with the same PartName/Site
    row = next(r for r in out["rows"] if r[pt] is not None)
    name, site = row[out["columns"].index("Name")], row[out["columns"].index("Site")]
    ps = planner.get("/api/table/PartSource", params={"q": name, "limit": 200}).json()
    ci = ps["columns"].index
    match = [(r[ci("Type")], r[ci("FixedLeadTime")]) for r in ps["rows"]
             if r[ci("PartName")] == name and r[ci("Site")] == site]
    assert match and (row[pt], row[lt]) in match
    # the prefix keeps Part.Type and PartSource.Type apart
    assert "Type" in out["columns"] and "PartSource.Type" in out["columns"]

    # default prefix is "<table>."; columns [] means every right column
    out2 = run(planner, "s0", {"source": "Part", "limit": 1,
                               "joins": [{"table": "PartSource", "on": [["Name", "PartName"], ["Site", "Site"]]}]})
    assert "PartSource.FixedLeadTime" in out2["columns"] and "PartSource.OrderPolicy" in out2["columns"]

    # where on a joined column (threshold = median of the yields actually present,
    # so the filter provably splits the set whatever the synthetic values are)
    all_y = run(planner, "s0", {"source": "Part", "joins": [PART_SOURCE_JOIN], "limit": 1000,
                                "columns": ["PartSource.Yield"]})
    ys = sorted({float(r[0]) for r in all_y["rows"] if r[0] is not None})
    assert len(ys) >= 2
    cut = ys[len(ys) // 2]
    flt = {"source": "Part", "joins": [PART_SOURCE_JOIN], "limit": 1000,
           "columns": ["id", "PartSource.Yield"],
           "filter": {"q": "", "where": [{"col": "PartSource.Yield", "op": "<", "value": cut}]}}
    out3 = run(planner, "s0", flt)
    assert 0 < out3["total"] < base["total"]
    yi = out3["columns"].index("PartSource.Yield")
    assert all(r[yi] is not None and float(r[yi]) < cut for r in out3["rows"])

    # sort on a joined column
    srt = {"source": "Part", "joins": [PART_SOURCE_JOIN], "limit": 50,
           "columns": ["id", "PartSource.FixedLeadTime"],
           "sort": {"col": "PartSource.FixedLeadTime", "desc": False}}
    out4 = run(planner, "s0", srt)
    lts = [r[1] for r in out4["rows"] if r[1] is not None]
    assert lts == sorted(lts) and len(lts) > 1

    # offset paging
    p0 = run(planner, "s0", {"source": "Part", "limit": 10, "columns": ["id"]}, offset=0)
    p1 = run(planner, "s0", {"source": "Part", "limit": 10, "columns": ["id"]}, offset=10)
    assert p1["offset"] == 10 and p1["total"] == p0["total"]
    assert p0["rows"] and p1["rows"] and p0["rows"][0] != p1["rows"][0]
    assert not set(map(tuple, p0["rows"])) & set(map(tuple, p1["rows"]))
    end = run(planner, "s0", {"source": "Part", "limit": 10}, offset=p0["total"] + 5)
    assert end["rows"] == [] and end["total"] == p0["total"]

    # a join with a bad pair is a 400, an unknown right table a 404
    r = planner.post("/api/worksheet/run", json={"sid": "s0", "worksheet": {
        "source": "Part", "joins": [{"table": "PartSource", "on": [["Nope", "PartName"]]}]}})
    assert r.status_code == 400
    r = planner.post("/api/worksheet/run", json={"sid": "s0", "worksheet": {
        "source": "Part", "joins": [{"table": "Nope", "on": [["Name", "PartName"]]}]}})
    assert r.status_code == 404


def test_editable_columns_rules(loaded, planner):
    assert run(planner, "s0", {"source": "Part", "limit": 1})["editable_columns"] == []
    sc = planner.post("/api/scenario", json={"name": "edit"}).json()
    out = run(planner, sc["sid"], {"source": "Part", "joins": [PART_SOURCE_JOIN], "limit": 1})
    part_cols = planner.get("/api/table/Part", params={"limit": 1}).json()["columns"]
    assert out["editable_columns"] == [c for c in part_cols if c != "id"]
    assert not any(c.startswith("PartSource.") for c in out["editable_columns"]), \
        "joined columns are never editable"
    calc = run(planner, sc["sid"], {"source": "Shortage", "limit": 1})
    assert calc["key"] == "node" and calc["editable_columns"] == []
    ctl = run(planner, sc["sid"], {"source": "PartType", "limit": 1})
    assert ctl["editable_columns"] == [], "control tables are not what-if cells"
    planner.delete(f"/api/scenario/{sc['sid']}")


def test_chart_series_can_use_joined_columns(loaded, planner):
    out = run(planner, "s0", {"source": "Part", "joins": [PART_SOURCE_JOIN], "limit": 1,
                              "viz": "bar", "group_by": "PartSource.Type", "agg": "count"})
    assert out["series"] and all(s["label"] for s in out["series"])
    assert sum(s["value"] for s in out["series"]) == out["total"]
    kpi = run(planner, "s0", {"source": "Part", "joins": [PART_SOURCE_JOIN], "limit": 1,
                              "viz": "kpi", "measure": "PartSource.FixedLeadTime", "agg": "max"})
    assert kpi["series"][0]["label"] == "PartSource.FixedLeadTime" and kpi["series"][0]["value"] > 0


# -------------------------------------------------------------- §43 crosstab

def test_crosstab_month_bucket_and_totals(loaded, planner):
    ws = {"source": "IndependentDemand", "filter": {"q": "", "where": []},
          "crosstab": {"rows": ["Site"], "cols": ["DueDate:month"],
                       "values": [{"col": "Quantity", "agg": "sum"}, {"col": "id", "agg": "count"}],
                       "totals": True, "limit": 500}}
    r = crosstab(planner, ws)
    assert r.status_code == 200, r.text
    out = r.json()
    assert {"rows", "cols", "values", "data", "col_totals", "grand_total", "total_rows",
            "truncated", "ms"} <= set(out)
    assert out["rows"] == ["Site"] and out["truncated"] is False
    assert out["cols"] and all(re.fullmatch(r"\d{4}-\d{2}", c) for c in out["cols"])
    assert out["cols"] == sorted(out["cols"])
    assert out["values"] == [{"col": "Quantity", "agg": "sum", "label": {"en": "Quantity sum", "zh": "Quantity 加總"}},
                             {"col": "id", "agg": "count", "label": {"en": "id count", "zh": "id 筆數"}}]
    assert out["total_rows"] == len(out["data"]) > 0
    for row in out["data"]:
        assert len(row["keys"]) == 1 and set(row["cells"]) <= set(out["cols"])
        assert len(row["total"]) == 2
        assert abs(sum(v[0] for v in row["cells"].values()) - row["total"][0]) < 1e-6
        assert sum(v[1] for v in row["cells"].values()) == row["total"][1]
        assert all(len(v) == 2 for v in row["cells"].values())
    assert set(out["col_totals"]) == set(out["cols"])
    assert abs(sum(r["total"][0] for r in out["data"]) - out["grand_total"][0]) < 1e-6
    whole = run(planner, "s0", {"source": "IndependentDemand", "limit": 1, "viz": "kpi",
                                "measure": "Quantity", "agg": "sum"})
    assert abs(whole["series"][0]["value"] - out["grand_total"][0]) < 1e-3
    assert out["grand_total"][1] == whole["total"]

    # week bucket -> Mondays; year -> YYYY; a bucket suffix on a non-date column is ignored
    wk = crosstab(planner, {**ws, "crosstab": {**ws["crosstab"], "cols": ["DueDate:week"]}}).json()
    assert all(date.fromisoformat(c).weekday() == 0 for c in wk["cols"])
    yr = crosstab(planner, {**ws, "crosstab": {**ws["crosstab"], "cols": ["DueDate:year"]}}).json()
    assert all(re.fullmatch(r"\d{4}", c) for c in yr["cols"])
    nd = crosstab(planner, {**ws, "crosstab": {**ws["crosstab"], "rows": ["Site:month"]}}).json()
    assert [r["keys"] for r in nd["data"]] == [r["keys"] for r in out["data"]]


def test_crosstab_distinct_limit_and_validation(loaded, planner):
    ws = {"source": "IndependentDemand",
          "crosstab": {"rows": ["Site"], "cols": [],
                       "values": [{"col": "PartName", "agg": "distinct"}], "totals": True}}
    out = crosstab(planner, ws).json()
    assert out["cols"] == ["(All)"]
    for row in out["data"]:
        assert row["cells"]["(All)"] == row["total"]
    distinct = run(planner, "s0", {"source": "IndependentDemand", "limit": 1, "viz": "kpi",
                                   "measure": "PartName", "agg": "distinct"})
    assert out["grand_total"] == [distinct["series"][0]["value"]]
    assert out["grand_total"][0] <= sum(r["total"][0] for r in out["data"])

    if out["total_rows"] >= 2:
        cut = crosstab(planner, {**ws, "crosstab": {**ws["crosstab"], "limit": 1}}).json()
        assert cut["truncated"] is True and len(cut["data"]) == 1
        assert cut["total_rows"] == out["total_rows"]
        assert cut["data"][0]["keys"] == out["data"][0]["keys"], "rows sorted by key before the cut"

    # two row dimensions, joined column as a value
    two = crosstab(planner, {"source": "IndependentDemand", "joins": [
        {"table": "Part", "on": [["PartName", "Name"], ["Site", "Site"]], "columns": ["Type"]}],
        "crosstab": {"rows": ["Site", "Part.Type"], "cols": ["DueDate:month"],
                     "values": [{"col": "Quantity", "agg": "avg"}, {"col": "Quantity", "agg": "max"}]}}).json()
    assert two["rows"] == ["Site", "Part.Type"] and all(len(r["keys"]) == 2 for r in two["data"])
    for row in two["data"]:
        for v in row["cells"].values():
            assert v[0] <= v[1] + 1e-9, "avg <= max"

    bad = [
        {"source": "IndependentDemand", "crosstab": {"rows": [], "values": [{"col": "Quantity"}]}},
        {"source": "IndependentDemand", "crosstab": {"rows": ["Site"], "values": []}},
        {"source": "IndependentDemand", "crosstab": {"rows": ["Nope"], "values": [{"col": "Quantity"}]}},
        {"source": "IndependentDemand", "crosstab": {"rows": ["Site"], "values": [{"col": "Nope"}]}},
        {"crosstab": {"rows": ["Site"], "values": [{"col": "Quantity"}]}},
    ]
    for ws_bad in bad:
        assert crosstab(planner, ws_bad).status_code == 400, ws_bad


# ------------------------------------------------- worksheet kind validation

def test_worksheet_kind_validation(loaded, planner):
    r = planner.post("/api/worksheets", json={"kind": "network", "name": "網",
                                               "network": {"part": "X", "up": 9, "down": -1}})
    assert r.status_code == 200
    assert r.json()["network"] == {"part": "X", "site": "", "up": 6, "down": 0}
    assert "source" not in r.json() and "joins" not in r.json()

    r = planner.post("/api/worksheets", json={"kind": "crosstab", "name": "樞", "source": "IndependentDemand",
                                               "crosstab": {"rows": ["Site", "PartName", "Customer", "Extra"],
                                                            "cols": ["DueDate:month", "Site"],
                                                            "values": [{"col": "Quantity", "agg": "bogus"}],
                                                            "limit": 99999}})
    assert r.status_code == 200
    ct = r.json()["crosstab"]
    assert ct["rows"] == ["Site", "PartName", "Customer"] and ct["cols"] == ["DueDate:month"]
    assert ct["values"] == [{"col": "Quantity", "agg": "sum"}]
    assert ct["totals"] is True and ct["limit"] == 5000
    assert r.json()["joins"] == [] and r.json()["filter"] == {"q": "", "where": []}

    r = planner.post("/api/worksheets", json={"kind": "table", "name": "表", "source": "Part",
                                               "joins": [{"table": "PartSource", "on": [["Name", "PartName"]]},
                                                         {"table": "OnHand"},
                                                         {"table": "Site", "on": [["Site", "Value"]],
                                                          "prefix": "廠."}]})
    assert r.status_code == 200
    assert r.json()["joins"] == [
        {"table": "PartSource", "on": [["Name", "PartName"]], "type": "left", "mode": "first",
         "order": None, "columns": [], "aggregates": [], "prefix": "PartSource."},
        {"table": "Site", "on": [["Site", "Value"]], "type": "left", "mode": "first",
         "order": None, "columns": [], "aggregates": [], "prefix": "廠."}]

    r = planner.post("/api/worksheets", json={"name": "推", "source": "IndependentDemand",
                                               "crosstab": {"rows": ["Site"], "values": [{"col": "Quantity"}]}})
    assert r.status_code == 200 and r.json()["kind"] == "crosstab", "kind inferred from the block"

    r = planner.post("/api/worksheets", json={"kind": "bogus", "name": "x"})
    assert r.status_code == 400 and "kind" in r.json()["detail"]
    ids = [w["id"] for w in planner.get("/api/workbooks").json()["worksheets"]]
    assert "x" not in [w["name"] for w in planner.get("/api/workbooks").json()["worksheets"]]
    for w in planner.get("/api/workbooks").json()["worksheets"]:
        if w["name"] in ("網", "樞", "表", "推"):
            planner.delete(f"/api/worksheets/{w['id']}")
    assert len(ids) >= 4


# ------------------------------------------------------------- §45 seeds

def test_fresh_seed_has_v8_sheets(loaded, planner):
    out = planner.get("/api/workbooks").json()
    sheets = {w["id"]: w for w in out["worksheets"]}
    books = {w["id"]: w for w in out["workbooks"]}
    net = sheets["ws_network"]
    assert net["kind"] == "network" and net["owner"] == "system"
    assert net["network"]["part"].startswith("TM32") and net["network"]["site"]
    assert net["network"]["up"] == 2 and net["network"]["down"] == 2
    r = planner.get("/api/scenario/s0/network", params=net["network"])
    assert r.status_code == 200 and r.json()["nodes"]
    ct = sheets["ws_site_month_demand"]
    assert ct["kind"] == "crosstab" and ct["source"] == "IndependentDemand"
    assert ct["crosstab"]["rows"] == ["Site"] and ct["crosstab"]["cols"] == ["DueDate:month"]
    assert crosstab(planner, ct).status_code == 200
    ps = sheets["ws_part_source"]
    assert ps["kind"] == "table" and ps["source"] == "Part"
    assert ps["joins"][0]["table"] == "PartSource" and ps["joins"][0]["on"] == [["Name", "PartName"], ["Site", "Site"]]
    got = run(planner, "s0", ps)
    assert got["columns"] == ps["columns"] and got["rows"]
    assert books["wb1"]["sheets"][-2:] == ["ws_network", "ws_site_month_demand"]
    assert books["wb2"]["sheets"][-2:] == ["ws_part_source", "ws_bom"]
    tiles = {t["worksheet"]: t for t in books["wb4"]["tiles"]}
    assert tiles["ws_network"]["w"] == 6 and tiles["ws_network"]["h"] == 3
    assert tiles["ws_site_month_demand"]["w"] == 6 and tiles["ws_site_month_demand"]["h"] == 3


def _v7_file(extra_sheet=None):
    sheets = [{"id": f"ws{i}", "name": f"表{i}", "kind": "table", "source": "Part", "owner": "system"}
              for i in range(1, 20)]
    sheets[0] = {"id": "ws1", "name": "時間分段表", "kind": "pivot", "owner": "system",
                 "pivot": {"measure": "projected", "bucket": "week"}}
    books = [
        {"id": "wb1", "kind": "workbook", "name": "供需總覽", "owner": "system", "shared": True,
         "sheets": ["ws1", "ws2", "ws3", "ws4"]},
        {"id": "wb2", "kind": "workbook", "name": "主檔維護", "owner": "system", "shared": True,
         "sheets": ["ws5", "ws6", "ws7", "ws8", "ws9"]},
        {"id": "wb3", "kind": "workbook", "name": "需求轉換", "owner": "system", "shared": True,
         "sheets": ["ws10", "ws11", "ws12"]},
        {"id": "wb4", "kind": "dashboard", "name": "規劃總覽", "owner": "system", "shared": True,
         "tiles": [{"worksheet": f"ws{i}", "w": 3, "h": 1} for i in range(13, 20)]},
        {"id": "wb5", "kind": "workbook", "name": "我的簿", "owner": "planner", "shared": False,
         "sheets": ["ws20"]},
    ]
    sheets.append({"id": "ws20", "name": "我的表", "kind": "table", "source": "Part", "owner": "planner"})
    if extra_sheet:
        sheets.append(extra_sheet)
        books[0]["sheets"].append(extra_sheet["id"])
    return {"saved_at": "2026-01-01T00:00:00+00:00", "workbooks": books, "worksheets": sheets}


def test_seed_upgrade_on_an_existing_file(env, loaded, admin):
    d = env / "v8up"
    d.mkdir()
    f = d / "workbooks.json"
    mp = pytest.MonkeyPatch()
    mp.setattr(appmod, "WORKBOOK_FILE", f)

    def fresh():
        mp.setattr(appmod, "WB", {"workbooks": {}, "worksheets": {}})
        mp.setattr(appmod, "_wb_seq", {"wb": 0, "ws": 0})
        mp.setattr(appmod, "_wb_state", {"ready": False})

    try:
        f.write_text(json.dumps(_v7_file(), ensure_ascii=False), encoding="utf-8")
        fresh()
        out = admin.get("/api/workbooks").json()
        sheets = {w["id"]: w for w in out["worksheets"]}
        books = {w["id"]: w for w in out["workbooks"]}
        assert len(sheets) == 36, "20 existing + 3 v8 + 1 v10 + 6 v12 + 6 v17 seeds"
        assert set(appmod.SEED_IDS) <= set(sheets)
        assert sheets["ws_network"]["network"]["part"].startswith("TM32")
        assert books["wb1"]["sheets"] == ["ws1", "ws2", "ws3", "ws4", "ws_network", "ws_site_month_demand"]
        assert books["wb2"]["sheets"] == ["ws5", "ws6", "ws7", "ws8", "ws9", "ws_part_source", "ws_bom"]
        assert books["wb3"]["sheets"] == ["ws10", "ws11", "ws12"], "untouched"
        assert books["wb5"]["sheets"] == ["ws20"] and sheets["ws20"]["owner"] == "planner", "user data kept"
        new_tiles = [t for t in books["wb4"]["tiles"] if t["worksheet"] in appmod.V8_SEED_IDS]
        assert [(t["worksheet"], t["w"], t["h"]) for t in new_tiles] == [
            ("ws_network", 6, 3), ("ws_site_month_demand", 6, 3)]
        assert len(books["wb4"]["tiles"]) == 11            # + the §64 overload KPI
        on_disk = json.loads(f.read_text(encoding="utf-8"))
        assert {w["id"] for w in on_disk["worksheets"]} >= set(appmod.V8_SEED_IDS), "upgrade is saved"

        # idempotent: a second cold start adds nothing
        fresh()
        again = admin.get("/api/workbooks").json()
        assert len(again["worksheets"]) == 36
        assert len({w["id"]: w for w in again["workbooks"]}["wb4"]["tiles"]) == 11

        # a sheet the user already named 供應網路 in that workbook is respected
        mine = {"id": "ws50", "name": "供應網路", "kind": "network", "owner": "planner",
                "network": {"part": "X", "site": "", "up": 1, "down": 1}}
        f.write_text(json.dumps(_v7_file(extra_sheet=mine), ensure_ascii=False), encoding="utf-8")
        fresh()
        out = admin.get("/api/workbooks").json()
        sheets = {w["id"]: w for w in out["worksheets"]}
        books = {w["id"]: w for w in out["workbooks"]}
        assert "ws_network" not in sheets and sheets["ws50"]["network"]["part"] == "X"
        assert {"ws_site_month_demand", "ws_part_source"} <= set(sheets)
        assert books["wb1"]["sheets"] == ["ws1", "ws2", "ws3", "ws4", "ws50", "ws_site_month_demand"]
        assert [t["worksheet"] for t in books["wb4"]["tiles"] if t["worksheet"] in appmod.V8_SEED_IDS] == \
            ["ws_site_month_demand"]
    finally:
        mp.undo()
