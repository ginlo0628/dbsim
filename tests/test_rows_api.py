# -*- coding: utf-8 -*-
"""Section 76: whole-row inserts into a scenario, and the MLS showcase
(tools/mls_demo.py) built with them on the small preset."""
import json
import os
import sys
from itertools import count

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ["DELTASIM_AUTOLOAD"] = "0"

import app as appmod  # noqa: E402
import core.scenario as scenario_mod  # noqa: E402
from tests.test_api_v7 import admin, anon, env, loaded, login, planner  # noqa: E402,F401
from tools import mls_demo  # noqa: E402


def _branch(client, name="rows"):
    r = client.post("/api/scenario", json={"name": name, "parent": "s0"})
    assert r.status_code == 200, r.text
    return r.json()["sid"]


def test_rows_insert_validates_and_stays_in_the_scenario(loaded, admin, planner):
    sid = _branch(admin)
    body = {"rows": mls_demo.rows("2026-10-08")[4:6]}            # two Part rows
    assert admin.post("/api/scenario/s0/rows", json=body).status_code == 400, "the base is read-only"
    r = admin.post(f"/api/scenario/{sid}/rows", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["inserted"] == {"Part": 2}
    assert admin.post(f"/api/scenario/{sid}/rows", json=body).status_code == 409, "duplicate id"
    assert appmod.ST.sc(sid).idx_of("Part", "MD-A@MD1") is not None
    assert appmod.ST.base.idx_of("Part", "MD-A@MD1") is None
    bad = {"rows": [{"table": "Part", "row": {"id": "X@MD1", "Nope": 1}}]}
    assert admin.post(f"/api/scenario/{sid}/rows", json=bad).status_code == 400
    assert admin.post(f"/api/scenario/{sid}/rows", json={"rows": [{"table": "MlsDecision",
                                                                    "row": {"id": "x"}}]}).status_code == 400
    # a planner may add input rows to an own scenario, never control rows
    mine = _branch(planner, "mine")
    ctl = {"rows": [{"table": "DemandType", "row": {"id": "PX", "value": "PX"}}]}
    assert planner.post(f"/api/scenario/{mine}/rows", json=ctl).status_code == 403
    assert planner.post(f"/api/scenario/{sid}/rows", json={"rows": mls_demo.rows("2026-10-08")[6:7]}
                        ).status_code == 403, "not the owner"


def test_mls_showcase(loaded, admin):
    today = admin.get("/api/state").json()["today"]
    res = mls_demo.run(admin, today)
    out = os.environ.get("MLS_DEMO_DUMP")
    if out:
        with open(out, "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=1)
    steps = {s["key"]: s["snap"] for s in res["steps"]}

    def mls(key):
        return sorted((m["demand_ref"], m["level"], m["node"].split("@")[0], m["action"], m["param"],
                       m["before_late"], m["after_late"]) for m in steps[key]["mls"])

    def late(key, node):
        return [p["late_days"] for p in steps[key]["nodes"][node]["planned"]]

    assert steps["s0"]["mls"] == [] and late("s0", "MD-A") == [21] and late("s0", "MD-B2") == [35]
    assert mls("s1") == [("MD-DA", 1, "MD-A", "alt_source", "MD-A-S3", 21, 0),
                         ("MD-DB", 1, "MD-B2", "alt_source", "MD-B2-S2", 35, 20),
                         ("MD-DC", 1, "MD-C", "substitute", "MD-CALT@MD1", 30, 0),
                         ("MD-DE", 1, "MD-E", "release_early", "", 30, 0),
                         ("MD-DH", 1, "MD-H", "", "", 60, 60)]
    assert mls("s2")[0] == ("MD-DA", 1, "MD-A", "alt_source", "MD-A-S2", 21, 11), "source limit 1"
    assert mls("s3")[0] == ("MD-DA", 1, "MD-A", "alt_source", "MD-A-S5", 21, 0), "AvailableDate"
    assert mls("s4")[:2] == [("MD-DA", 1, "MD-A", "", "", 21, 21), ("MD-DB", 1, "MD-B2", "", "", 35, 35)]
    assert [m for m in mls("s5") if m[0] == "MD-DB"] == [
        ("MD-DB", 1, "MD-B2", "alt_source", "MD-B2-S2", 35, 20),
        ("MD-DB", 2, "MD-B1", "alt_source", "MD-B1-S2", 20, 10),
        ("MD-DB", 3, "MD-B", "alt_source", "MD-B-S2", 10, 4)], "worst bottleneck first: bottom up here"
    assert ("MD-DH", 2, "MD-H", "unsatisfied", "", 60, 60) in mls("s6")
    assert steps["s6"]["nodes"]["MD-H"]["planned"] == [] and steps["s6"]["nodes"]["MD-H"]["unmet"] == 100.0
    assert ("MD-DH", 1, "MD-H", "", "", 60, 60) in mls("s7"), "a 70-day tolerance keeps the demand"
    act = [(a["param"], a["late_days"], a["chosen"]) for a in steps["s8"]["activity"] if a["demand_ref"] == "MD-DA"]
    assert act == [("MD-A-S2", 11, "N"), ("MD-A-S3", 0, "Y"), ("MD-A-S4", 0, "N")]
    assert steps["s9"]["mls"] == [] and late("s9", "MD-A") == [21]
    # step 10: BOP stages and BOM components in one chain, worst first; fixing
    # CP (frozen) exposes WF, then the substrate, then the memory part
    assert [m for m in mls("s10") if m[0] == "MD-DS"] == [
        ("MD-DS", 1, "MD-S-CP", "release_early", "", 27, 22),
        ("MD-DS", 2, "MD-S-WF", "alt_source", "MD-S-WF-S2", 22, 12),
        ("MD-DS", 3, "MD-S-SUB", "alt_source", "MD-S-SUB-S2", 12, 7),
        ("MD-DS", 4, "MD-S-MEM", "substitute", "MD-S-MEM2@MD1", 7, 5)]
    assert late("s10", "MD-S-WF") == [5] and late("s10", "MD-S-CP") == [0]
    assert steps["s10"]["nodes"]["MD-S-MEM2"]["demands"][0]["ref"] == "SUB:MD-DS"
    assert appmod.ST.base.idx_of("Part", "MD-A@MD1") is None, "the base never sees the demo"


def test_rows_event_is_replayed(loaded, admin):
    sid = _branch(admin, "replay")
    rows = mls_demo.rows(admin.get("/api/state").json()["today"])
    assert admin.post(f"/api/scenario/{sid}/rows", json={"rows": rows}).status_code == 200
    want = appmod.ST.planner(sid).result().nodes["MD-A@MD1"].planned
    appmod.ST = appmod.State()
    scenario_mod._sid_seq = count(1)
    r = admin.post("/api/load", json={"preset": "small"})
    assert r.status_code == 200 and r.json()["restored"]["failed"] == 0, r.text
    assert appmod.ST.planner(sid).result().nodes["MD-A@MD1"].planned == want
