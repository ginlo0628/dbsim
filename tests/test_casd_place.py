# -*- coding: utf-8 -*-
"""Section 83 acceptance: CASD placement on the SCM Planning BOM.

The synthetic `small` data set has 19 SNP items in two planning groups
(CASDP-0001 with 14 items, CASDP-0002 with 5) and no stage codes, so the test
writes the stage of four items itself and checks every number by hand.
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ["DELTASIM_AUTOLOAD"] = "0"

from tests.test_api_v7 import admin, anon, env, loaded, login, planner  # noqa: E402,F401

from data import casd_place  # noqa: E402


@pytest.fixture
def place_tmp(env):
    mp = pytest.MonkeyPatch()
    mp.setattr(casd_place, "PLACEMENT_FILE", env / "casd_placement.json")
    casd_place.reset()
    yield
    mp.undo()
    casd_place.reset()


def _stage(client, node, code):
    """Part is input data (no cell API on the base scenario): write the stage straight into it."""
    import app as appmod

    sc = appmod.ST.sc("s0")
    sc.set("Part", sc.idx_of("Part", node), "StageSegmentL1", code)


def test_casd_placement_per_group_and_multi_stage(loaded, admin, planner, anon, place_tmp):
    # nothing configured, no stage codes: no choices, no CASD point
    j = admin.get("/api/casd/placement").json()
    assert (j["by"], j["item_tier"], j["items"], j["points"], j["choices"]) == ("family", "SNP", 19, 0, [])
    assert [(g["id"], g["label"], g["items"]) for g in j["groups"]] == [("CASDP-0001", "0001", 14), ("CASDP-0002", "0002", 5)]
    assert admin.get("/api/scenario/s0/balance?level=CASD&months=6").json()["rows"] == []

    rows = admin.get("/api/scenario/s0/balance?level=PBOM&months=6").json()["rows"]
    assert len(rows) == 19 and all(r["casd_at"] == [] for r in rows)
    g1 = [r["node"] for r in rows if r["pgroup"] == "CASDP-0001"]
    g2 = [r["node"] for r in rows if r["pgroup"] == "CASDP-0002"]
    assert (len(g1), len(g2)) == (14, 5)
    rw1, cow1, rw2, as2 = g1[0], g1[1], g2[0], g2[1]
    _stage(admin, rw1, "RW/RDL")
    _stage(admin, cow1, "CoW")
    _stage(admin, rw2, "RW/RDL")
    _stage(admin, as2, "AS")

    # the choices come from the data; RW/RDL also answers to RW and to RDL
    j = admin.get("/api/casd/placement").json()
    assert [(c["code"], c["nodes"], c["within"]) for c in j["choices"]] == [
        ("RW", 2, ["RW/RDL"]), ("RDL", 2, ["RW/RDL"]), ("RW/RDL", 2, []), ("CoW", 1, []), ("AS", 1, [])]

    # one group keeps CASD on RW, the other on RDL and on AS (two stages)
    assert anon.put("/api/casd/placement", json={"rules": {}}).status_code == 401
    assert planner.put("/api/casd/placement", json={"by": "nope"}).status_code == 400
    r = planner.put("/api/casd/placement", json={"rules": {"CASDP-0001": ["RW"], "CASDP-0002": ["RDL", "AS"]}})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["points"] == 3
    assert [(g["id"], g["own"], g["points"], g["matched"]) for g in j["groups"]] == [
        ("CASDP-0001", True, ["RW"], 1), ("CASDP-0002", True, ["RDL", "AS"], 2)]

    b = admin.get("/api/scenario/s0/balance?level=CASD&months=6").json()
    assert {r["node"]: (r["stage"], r["casd_at"], r["pgroup_label"]) for r in b["rows"]} == {
        rw1: ("RW/RDL", ["RW"], "0001"), rw2: ("RW/RDL", ["RDL"], "0002"), as2: ("AS", ["AS"], "0002")}
    assert b["placement"] == {"by": "family", "item_tier": "SNP", "configured": True}
    assert [(g["id"], g["nodes"]) for g in b["pgroups"]] == [("CASDP-0001", 1), ("CASDP-0002", 2)]
    only2 = admin.get("/api/scenario/s0/balance?level=CASD&months=6&pgroup=CASDP-0002").json()["rows"]
    assert sorted(r["node"] for r in only2) == sorted([rw2, as2])
    marked = {r["node"]: r["casd_at"] for r in admin.get("/api/scenario/s0/balance?level=PBOM&months=6").json()["rows"]}
    assert len(marked) == 19 and {n for n, a in marked.items() if a} == {rw1, rw2, as2}

    # a CASD typed on a CASD point is the ceiling of that node
    month = b["months"][1]
    r = admin.post("/api/scenario/s0/balance/casd", json={"rows": [{"node": rw1, "month": month, "qty": 321}]})
    assert r.status_code == 200, r.text
    b = admin.get("/api/scenario/s0/balance?level=CASD&months=6").json()
    assert {r["node"]: r["cells"][month]["casd"] for r in b["rows"]}[rw1] == 321

    # the structure views carry the same mark
    tree = admin.get("/api/scenario/s0/bop/tree", params={"part": rw1.partition("@")[0], "site": rw1.partition("@")[2]}).json()
    assert tree["root"]["casd"] == ["RW"]
    tree = admin.get("/api/scenario/s0/bop/tree", params={"part": cow1.partition("@")[0], "site": cow1.partition("@")[2]}).json()
    assert tree["root"]["casd"] == []
    node = admin.get("/api/scenario/s0/bop/node", params={"node": as2}).json()["node"]
    assert (node["casd"], node["pgroup"]) == (["AS"], "0002")
    assert admin.get("/api/bop/endparts?kind=pbom&limit=2000").json()["total"] == 19

    h = admin.get("/api/scenario/s0/hbalance?kind=pbom&months=6").json()
    assert h["truncated"] is False and h["total"] >= 3

    def walk(n):
        yield n
        for c in n["children"]:
            yield from walk(c)

    seen = {n["node"]: n for t in h["tree"] for n in walk(t)}
    assert all(n["tier"] == "PBOM" for n in seen.values())
    assert {k for k, n in seen.items() if n["casd_at"]} == {rw1, rw2, as2}
    assert seen[rw1]["cells"][month]["casd"] == 321
    one = admin.get("/api/scenario/s0/hbalance", params={"kind": "pbom", "months": 6, "root": as2}).json()
    assert [t["node"] for t in one["tree"]] == [as2]

    # a default for every group, and a group that keeps no CASD at all (an empty rule)
    r = admin.put("/api/casd/placement", json={"default": ["CoW"], "rules": {"CASDP-0002": []}})
    j = r.json()
    assert [(g["id"], g["own"], g["points"], g["matched"]) for g in j["groups"]] == [
        ("CASDP-0001", False, ["CoW"], 1), ("CASDP-0002", True, [], 0)]
    assert [x["node"] for x in admin.get("/api/scenario/s0/balance?level=CASD&months=6").json()["rows"]] == [cow1]

    # grouping by TM6 instead: the rules are keyed by the new group ids
    j = admin.put("/api/casd/placement", json={"by": "tm6", "default": ["RW/RDL"]}).json()
    assert j["by"] == "tm6" and j["points"] == 2 and all(g["id"] != "CASDP-0001" for g in j["groups"])

    # worksheets may save the two levels; idle rows can be left out of the item list
    b = admin.get("/api/scenario/s0/balance?level=PBOM&months=6&idle=false").json()
    assert isinstance(b["idle_hidden"], int) and len(b["rows"]) + b["idle_hidden"] == 19
    assert admin.get("/api/scenario/s0/balance?level=NOPE").status_code == 400
