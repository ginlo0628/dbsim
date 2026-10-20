# -*- coding: utf-8 -*-
"""v19.10 acceptance (CONTRACTS.md §71): the memory distribution report.

A fresh engine on the small preset, one branch with one cell change. The
report must show the base data once, the branch as a sliver of it (data delta
plus only the nodes it replanned), and the full-copy counterfactual above the
actual total. Pure read: a second call returns the same numbers.
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ["DELTASIM_AUTOLOAD"] = "0"

from core import memstat  # noqa: E402
from tests.test_api_v7 import admin, anon, env, first_key, loaded, login, planner  # noqa: E402,F401

URL = "/api/admin/memory"


def test_approx_size_counts_shared_once():
    shared = {"a": 1, "b": [1, 2, 3]}
    one = memstat.approx_size([shared])
    two = memstat.approx_size([shared, shared])
    assert two - one == 8          # one more list slot, the dict is not counted twice


def test_approx_size_samples_big_containers():
    big = {i: str(i) for i in range(20000)}
    est = memstat.approx_size(big)
    exact = sys.getsizeof(big) + sum(sys.getsizeof(k) + sys.getsizeof(v) for k, v in big.items())
    assert abs(est - exact) / exact < 0.15


def test_memory_requires_admin(anon, planner, loaded):
    assert anon.get(URL).status_code == 401
    assert planner.get(URL).status_code == 403


def test_memory_report_shape_and_delta(admin, planner, loaded):
    r = admin.get(URL)
    assert r.status_code == 200, r.text
    m = r.json()
    base = m["base"]
    assert base["store_bytes"] > 0 and base["tables"][0]["bytes"] >= base["tables"][-1]["bytes"]
    assert base["nodes"] > 0 and base["result_bytes"] > 0
    rows = {s["sid"]: s for s in m["scenarios"]}
    assert rows["s0"]["is_base"] and rows["s0"]["pct_of_base"] == 100
    assert m["process"]["rss_bytes"] is None or m["process"]["rss_bytes"] > base["bytes"]

    # a branch that raises the safety stock of a LEAF part (no components below
    # it): only that node is replanned, so the branch is a sliver of the base
    sid = planner.post("/api/scenario", json={"name": "mem test", "parent": "s0"}).json()["sid"]
    bom = planner.get("/api/table/BillOfMaterial", params={"sid": "s0", "limit": 1000}).json()
    assemblies = {str(r[bom["columns"].index("AssemblyName")]) for r in bom["rows"]}
    parts = planner.get("/api/table/Part", params={"sid": "s0", "limit": 1000}).json()
    ci, cn = parts["columns"].index(parts["key"]), parts["columns"].index("Name")
    leaf = next(str(r[ci]) for r in parts["rows"] if str(r[cn]) not in assemblies)
    r = planner.post(f"/api/scenario/{sid}/change",
                     json={"table": "Part", "key": leaf, "col": "SafetyStock", "value": 5})
    assert r.status_code == 200, r.text
    m = admin.get(URL).json()
    rows = {s["sid"]: s for s in m["scenarios"]}
    b = rows[sid]
    assert not b["is_base"] and b["parent"] == "s0"
    assert b["delta_cells"] == 1 and 0 < b["delta_bytes"] < 4096
    assert b["total_nodes"] == rows["s0"]["total_nodes"]
    # the leaf plus the global-pass cone; never the whole network
    assert 1 <= b["own_nodes"] < b["total_nodes"]
    assert b["result_bytes"] > 0 and b["pointer_bytes"] > 0
    assert b["graph_shared"] is True and b["graph_bytes"] == 0
    assert b["bytes"] < rows["s0"]["bytes"]
    assert 0 < b["pct_of_base"] < 100
    t = m["totals"]
    assert t["branches"] == 1 and t["branch_bytes"] == b["bytes"]
    assert t["full_copy_bytes"] == rows["s0"]["bytes"] and t["saving_x"] > 1
    assert m["ms"] < 5000

    # the first answer is a sampled estimate; the worker then replaces it with
    # an exact walk, after which the numbers are stable call to call
    memstat.wait_exact(60)
    again = admin.get(URL).json()
    assert again["totals"]["exact"] is True and again["totals"]["pending"] == 0
    assert all(s["exact"] for s in again["scenarios"])
    once_more = admin.get(URL).json()
    assert {s["sid"]: s["bytes"] for s in once_more["scenarios"]} == {s["sid"]: s["bytes"] for s in again["scenarios"]}
    ex = {s["sid"]: s for s in again["scenarios"]}
    assert ex[sid]["bytes"] < ex["s0"]["bytes"] and ex[sid]["delta_cells"] == 1
    planner.delete(f"/api/scenario/{sid}")
