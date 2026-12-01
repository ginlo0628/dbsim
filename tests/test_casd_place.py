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
    path = env / "casd_placement.json"
    if path.exists():
        path.unlink()                      # every test starts with no placement saved
    mp.setattr(casd_place, "PLACEMENT_FILE", path)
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


def test_structure_views_show_where_each_part_keeps_casd(loaded, admin, place_tmp, monkeypatch):
    """Section 84: a source part reads the CASD of its SCM Planning BOM item,
    the tree says where the root keeps CASD and every listed part carries its stages."""
    import app as appmod

    rows = admin.get("/api/scenario/s0/balance?level=PBOM&months=6").json()["rows"]
    g1 = [r["node"] for r in rows if r["pgroup"] == "CASDP-0001"]
    rw1, cow1 = g1[0], g1[1]
    _stage(admin, rw1, "RW/RDL")
    _stage(admin, cow1, "CoW")
    assert admin.put("/api/casd/placement", json={"rules": {"CASDP-0001": ["RW"]}}).status_code == 200

    def tree_of(node):
        return admin.get("/api/scenario/s0/bop/tree", params={"part": node.partition("@")[0], "site": node.partition("@")[2]}).json()

    # the root that is a CASD point names itself
    t = tree_of(rw1)
    assert (t["root"]["casd"], t["root"]["casd_via"]) == (["RW"], None)
    c = t["casd"]
    assert (c["configured"], c["by"], c["group"], c["group_label"], c["rule"]) == (True, "family", "CASDP-0001", "0001", ["RW"])
    assert c["stages"] == ["RW/RDL"] and c["points"][0] == {
        "id": rw1, "part": rw1.partition("@")[0], "stage": "RW/RDL", "codes": ["RW"], "via": None, "level": 0}

    # a part of the same group with no CASD stage on its chain says so (the rule is still reported)
    t = tree_of(cow1)
    assert t["casd"]["stages"] == [] and t["casd"]["points"] == [] and t["casd"]["rule"] == ["RW"]
    child = t["root"]["children"][0]
    assert child["casd"] == [] and child["id"] not in {r["node"] for r in rows}

    # make that child a source part of the RW item: it now shows the item's CASD
    orig = appmod._bop_tiers

    def tiers(sc):
        out = orig(sc)
        out.src_to_snp[child["part"]] = rw1.partition("@")[0]
        return out

    monkeypatch.setattr(appmod, "_bop_tiers", tiers)
    t = tree_of(cow1)
    kid = t["root"]["children"][0]
    assert (kid["casd"], kid["casd_via"]) == (["RW"], rw1.partition("@")[0])
    assert t["root"]["casd"] == [] and t["casd"]["stages"] == ["RW/RDL"]
    assert [(p["id"], p["stage"], p["via"], p["level"]) for p in t["casd"]["points"]] == [
        (child["id"], "RW/RDL", rw1.partition("@")[0], 1)]
    node = admin.get("/api/scenario/s0/bop/node", params={"node": child["id"]}).json()["node"]
    assert (node["casd"], node["casd_via"], node["pgroup"]) == (["RW"], rw1.partition("@")[0], "0001")
    flow = admin.get("/api/scenario/s0/bop/flow", params={"part": cow1.partition("@")[0], "site": cow1.partition("@")[2]}).json()
    marked = [b["id"] for ln in flow["lanes"] for b in ln["blocks"] if b["casd"]]
    assert marked == [child["id"]]

    # the candidate list says where each part keeps its CASD
    parts = {e["node"]: e for e in admin.get("/api/bop/endparts?kind=pbom&limit=2000").json()["endparts"]}
    assert parts[rw1]["casd"] == ["RW/RDL"] and parts[cow1]["casd"] == ["RW/RDL"]
    assert parts[rw1]["pgroup"] == "0001"
    assert sum(1 for e in parts.values() if e["casd"]) >= 2 and any(e["casd"] == [] for e in parts.values())
    # counts over every candidate, and the two filters
    st = admin.get("/api/bop/endparts?kind=pbom&limit=3&stats=true").json()
    cc = st["casd_counts"]
    assert cc["with"] + cc["without"] == 19 == st["total"] and len(st["endparts"]) == 3
    assert sum(c["parts"] for c in cc["combos"]) == 19 and {"stages": ["RW/RDL"], "parts": cc["with"]} in cc["combos"]
    w = admin.get("/api/bop/endparts?kind=pbom&limit=2000&casd=with").json()
    assert w["total"] == cc["with"] and all(e["casd"] for e in w["endparts"]) and "casd_counts" not in w
    wo = admin.get("/api/bop/endparts?kind=pbom&limit=2000&casd=without").json()
    assert wo["total"] == cc["without"] and not any(e["casd"] for e in wo["endparts"])


def test_item_view_leaves_the_site_out(loaded, admin, place_tmp):
    """Section 85: opened from the SCM Planning BOM, the tree and the flow show
    the items only and do not care which site a row sits at. SNP-00003 is made
    at F15 (2 BOM rows) and transferred to DC-US (no BOM rows of its own)."""
    plant, dc = "SNP-00003@F15", "SNP-00003@DC-US"

    def tree_of(node, **kw):
        part, _, site = node.partition("@")
        return admin.get("/api/scenario/s0/bop/tree", params={"part": part, "site": site, **kw}).json()

    def boms(n):
        return [c for c in n["children"] if not c["link"]]

    def walk(n):
        yield n
        for c in n["children"]:
            yield from walk(c)

    # as stored: the transferred row has nothing under it but what is mapped to it
    t = tree_of(dc)
    assert t["view"] == "parts" and boms(t["root"]) == []
    # the item view reads the BOM from the row the part is made at, and hangs no source parts
    ti, tp = tree_of(dc, view="items"), tree_of(plant, view="items")
    assert ti["view"] == "items" and ti["root"]["id"] == dc
    assert [c["id"] for c in ti["root"]["children"]] == [c["id"] for c in tp["root"]["children"]]
    assert len(ti["root"]["children"]) == 2 == ti["root"]["children_count"]
    assert not any(n["link"] for n in walk(ti["root"])) and not any(n["link"] for n in walk(tp["root"]))
    assert tree_of(dc, view="nonsense")["view"] == "parts"

    # the same part at another site is the same item: both rows carry its CASD and its stage
    _stage(admin, plant, "CoW")
    assert admin.put("/api/casd/placement", json={"default": ["CoW"]}).status_code == 200
    for node in (plant, dc):
        r = tree_of(node, view="items")["root"]
        assert (r["casd"], r["casd_via"], r["service_stage"]) == (["CoW"], None, "CoW"), node
    r = tree_of(dc)["root"]
    assert (r["casd"], r["casd_via"]) == (["CoW"], None) and not r["service_stage"]
    assert tree_of(dc, view="items")["casd"]["stages"] == ["CoW"]
    node = admin.get("/api/scenario/s0/bop/node", params={"node": dc}).json()["node"]
    assert node["casd"] == ["CoW"] and node["pgroup"] is not None

    # the list of the planning items walks the same way
    parts = {e["part"]: e for e in admin.get("/api/bop/endparts?kind=pbom&limit=2000").json()["endparts"]}
    assert parts["SNP-00003"]["casd"] == ["CoW"]

    # the flow of the item view: items only, a quantity on every step of a lane,
    # and the lanes feeding one lane come upstream block first
    f = admin.get("/api/scenario/s0/bop/flow", params={"part": "SNP-00003", "site": "DC-US", "view": "items"}).json()
    assert f["view"] == "items" and f["root"] == dc
    blocks = [b for ln in f["lanes"] for b in ln["blocks"]]
    assert blocks and not any(b["link"] for b in blocks)
    assert f["lanes"][0]["blocks"][-1]["id"] == dc and f["lanes"][0]["blocks"][-1]["casd"] == ["CoW"]
    assert (f["lanes"][0]["material"], f["lanes"][0]["label"]) == ("SNP", "SNP-00003")
    for ln in f["lanes"]:
        assert ln["blocks"][-1]["qty"] is None
        assert all(b["qty"] is not None for b in ln["blocks"][:-1])
    col = {b["id"]: b["col"] for b in blocks}
    for ln in f["lanes"]:
        mine = {b["id"] for b in ln["blocks"]}
        fed = [col[x["feeds"]] for x in f["lanes"] if x["feeds"] in mine]
        assert fed == sorted(fed), ln["id"]
    # the stored view is unchanged: nothing but the transferred row and what is mapped to it
    fp = admin.get("/api/scenario/s0/bop/flow", params={"part": "SNP-00003", "site": "DC-US"}).json()
    assert fp["view"] == "parts" and fp["lanes"][0]["label"] == "SNP-00003"


def test_a_test_cannot_open_the_configured_database():
    """The connection refuses the database the server is configured for while a
    test runs (a test file outside tests/ would otherwise load over live data)."""
    import dbconn

    if dbconn._CONFIGURED.endswith("_test"):
        pytest.skip("the process itself is configured for a test database")
    assert dbconn.DATABASE == "dbsim_test"                 # what tests/conftest.py set
    for name in (dbconn._CONFIGURED, dbconn._CONFIGURED + "_app"):
        with pytest.raises(RuntimeError, match="configured database"):
            dbconn.raw_connect(name)
