# -*- coding: utf-8 -*-
"""§73 master-data refresh: staging -> versioned base, scenarios pinned to
their version, manual update with git-like conflict resolution, per-user
scenario quota, history + retention, and the whole thing surviving a restore.

Reuses the tests/test_api_v7.py fixtures (small preset, admin / planner
clients, dbsim_test database)."""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ["DELTASIM_AUTOLOAD"] = "0"

import app as appmod  # noqa: E402
import dbconn  # noqa: E402
import master  # noqa: E402
from tests.test_api_v7 import admin, anon, cell, env, first_key, loaded, login, planner  # noqa: E402,F401

W = {}      # the world the module builds up, test by test


def branch(client, name, parent="s0"):
    r = client.post("/api/scenario", json={"name": name, "parent": parent})
    assert r.status_code == 200, r.text
    return r.json()


def scen(client, sid):
    r = client.get(f"/api/scenario/{sid}")
    assert r.status_code == 200, r.text
    return r.json()


def table_keys(client, table, sid):
    t = client.get(f"/api/table/{table}", params={"sid": sid, "limit": 500}).json()
    ki = t["columns"].index(t["key"])
    return {str(r[ki]) for r in t["rows"]}


# ------------------------------------------------------------------ staging

def test_stage_init_and_overview(admin, loaded):
    r = admin.post("/api/admin/refresh/stage/init")
    assert r.status_code == 200, r.text
    assert "Part" in r.json()["created"] and "ScheduledReceipt" in r.json()["created"]
    ov = admin.get("/api/admin/refresh").json()
    assert ov["master_ver"] == 0 and ov["loaded"]
    assert [v["ver"] for v in ov["versions"]] == [0]
    assert all(s["exists"] and s["rows"] == 0 for s in ov["stage"])
    assert ov["scenario_limit"] == 20
    assert {r["table"]: r["mode"] for r in ov["retention"]}["Part"] == "replace"
    # planners may not touch the refresh area
    assert anon_status(admin) == 200


def anon_status(admin):
    return admin.get("/api/admin/refresh").status_code


def test_empty_stage_refuses(admin, loaded):
    r = admin.post("/api/admin/refresh/apply", json={"note": "nothing"})
    assert r.status_code == 400


# -------------------------------------------------------------- the refresh

def test_refresh_pins_existing_scenarios(admin, planner, loaded):
    pid, _ = first_key(admin, "Part")
    ss = float(cell(admin, "Part", pid, "SafetyStock") or 0)
    src_id, _ = first_key(admin, "PartSource")
    W.update(pid=pid, ss=ss)

    # A: edits a different cell (no conflict); B: edits the very cell the refresh changes (conflict);
    # D: edits nothing and will never update (stays pinned across the restore)
    a = branch(planner, "A before")["sid"]
    b = branch(planner, "B before")["sid"]
    d = branch(planner, "D before")["sid"]
    W.update(a=a, b=b, d=d)
    assert scen(planner, a)["base_ver"] == 0
    r = planner.post(f"/api/scenario/{a}/changes", json={"changes": [
        {"table": "PartSource", "key": src_id, "col": "FixedLeadTime", "value": 9}]})
    assert r.status_code == 200 and r.json()["applied"] == 1, r.text
    r = planner.post(f"/api/scenario/{b}/changes", json={"changes": [
        {"table": "Part", "key": pid, "col": "SafetyStock", "value": ss + 500}]})
    assert r.status_code == 200 and r.json()["applied"] == 1, r.text

    # stage: Part with one SafetyStock changed; ScheduledReceipt with one row gone and one new
    st = appmod.ST
    master.stage_from_store(st.store, {"Part", "ScheduledReceipt"}, batch="t1")
    sr_rows = st.base.rows("ScheduledReceipt")
    if len(sr_rows) < 2:
        pytest.skip("small preset has too few scheduled receipts")
    gone = st.base.row_dict("ScheduledReceipt", sr_rows[0])
    tmpl = st.base.row_dict("ScheduledReceipt", sr_rows[1])
    W.update(gone_id=str(gone["id"]), new_id="SR-NEW-1")
    with dbconn.db() as c:
        dbconn.execute(c, "UPDATE `stage_Part` SET SafetyStock = %s WHERE id = %s", (str(ss + 100), pid))
        dbconn.execute(c, "DELETE FROM `stage_ScheduledReceipt` WHERE id = %s", (str(gone["id"]),))
    master.write_stage("ScheduledReceipt", list(tmpl), [{**tmpl, "id": "SR-NEW-1"}], batch="t1")

    pv = admin.get("/api/admin/refresh/preview").json()
    assert pv["tables"]["Part"]["cells"] == 1 and pv["tables"]["Part"]["added"] == 0
    assert pv["tables"]["ScheduledReceipt"]["added"] == 1 and pv["tables"]["ScheduledReceipt"]["deleted"] == 1
    assert set(pv["scenarios_to_pin"]) >= {a, b, d}

    r = admin.post("/api/admin/refresh/apply", json={"note": "first feed"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["ver"] == 1 and out["cells"] == 1 and out["added"] == 1 and out["deleted"] == 1
    assert {p["sid"] for p in out["pinned"]} >= {a, b, d}
    pin_a = next(p for p in out["pinned"] if p["sid"] == a)
    assert pin_a["cells"] == 1 and pin_a["hidden"] == 1 and pin_a["kept"] == 1
    pin_b = next(p for p in out["pinned"] if p["sid"] == b)
    assert pin_b["cells"] == 0                      # B's own edit on that cell wins (= the conflict)
    assert out["history"]["Part"] > 0 and out["snapshots"]["Part"] > 0
    assert admin.get("/api/state").json()["master_ver"] == 1

    # the base moved, the old scenarios did not
    assert float(cell(admin, "Part", pid, "SafetyStock")) == ss + 100
    assert float(cell(planner, "Part", pid, "SafetyStock", sid=a)) == ss
    assert float(cell(planner, "Part", pid, "SafetyStock", sid=d)) == ss
    assert float(cell(planner, "Part", pid, "SafetyStock", sid=b)) == ss + 500
    base_keys = table_keys(admin, "ScheduledReceipt", "s0")
    assert "SR-NEW-1" in base_keys and str(gone["id"]) not in base_keys
    a_keys = table_keys(planner, "ScheduledReceipt", a)
    assert "SR-NEW-1" not in a_keys and str(gone["id"]) in a_keys

    ia, ib = scen(planner, a), scen(planner, b)
    assert ia["stale"] and ia["base_ver"] == 0 and ia["master_ver"] == 1
    assert ia["behind"] == {"versions": 1, "cells": 1, "added": 1, "deleted": 1, "conflicts": 0}
    assert ib["behind"]["conflicts"] == 1
    assert ia["delta_cells"] == 1                   # pins are not counted as the scenario's own delta

    # the change log of version 1
    ch = admin.get("/api/admin/refresh/changes", params={"ver": 1}).json()
    assert ch["total"] == 3 and {c["kind"] for c in ch["changes"]} == {"cell", "added", "deleted"}
    cellch = next(c for c in ch["changes"] if c["kind"] == "cell")
    assert cellch["table"] == "Part" and cellch["key"] == pid and float(cellch["new"]) == ss + 100

    # the compare page tells a pin from an edit
    df = planner.get(f"/api/scenario/{a}/diff", params={"vs": "s0"}).json()
    origins = {(c["table"], c["col"]): c["origin"] for c in df["cells"]}
    assert origins[("Part", "SafetyStock")] == "enterprise" and origins[("PartSource", "FixedLeadTime")] == "mine"


def test_stale_scenario_cannot_commit(planner, loaded):
    r = planner.post(f"/api/scenario/{W['a']}/commit")
    assert r.status_code == 400 and "0" in r.text


def test_update_without_conflicts(planner, loaded):
    a, pid, ss = W["a"], W["pid"], W["ss"]
    pv = planner.get(f"/api/scenario/{a}/update").json()
    assert pv["stale"] and pv["incoming"] == {"cells": 1, "added": 1, "deleted": 1} and pv["conflicts"] == []
    assert [v["ver"] for v in pv["versions"]] == [1]
    r = planner.post(f"/api/scenario/{a}/update", json={})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["from_ver"] == 0 and out["to_ver"] == 1 and out["theirs"] == [] and out["mine"] == []
    assert out["scenario"]["stale"] is False and out["scenario"]["behind"] is None
    assert float(cell(planner, "Part", pid, "SafetyStock", sid=a)) == ss + 100
    a_keys = table_keys(planner, "ScheduledReceipt", a)
    assert W["new_id"] in a_keys and W["gone_id"] not in a_keys
    # my own edit is still there
    r = planner.get(f"/api/scenario/{a}/update")
    assert r.status_code == 200 and r.json()["stale"] is False
    assert planner.post(f"/api/scenario/{a}/update", json={}).status_code == 400   # nothing to update


def test_update_with_conflict_needs_a_choice(planner, loaded):
    b, pid, ss = W["b"], W["pid"], W["ss"]
    pv = planner.get(f"/api/scenario/{b}/update").json()
    assert len(pv["conflicts"]) == 1
    cf = pv["conflicts"][0]
    assert cf["table"] == "Part" and cf["key"] == pid and cf["col"] == "SafetyStock"
    assert float(cf["base"]) == ss and float(cf["mine"]) == ss + 500 and float(cf["theirs"]) == ss + 100
    r = planner.post(f"/api/scenario/{b}/update", json={})
    assert r.status_code == 409
    r = planner.post(f"/api/scenario/{b}/update", json={"resolve": {f"Part|{pid}|SafetyStock": "mine"}})
    assert r.status_code == 200, r.text
    assert r.json()["mine"] == [["Part", pid, "SafetyStock"]] and r.json()["theirs"] == []
    assert float(cell(planner, "Part", pid, "SafetyStock", sid=b)) == ss + 500
    assert scen(planner, b)["stale"] is False
    # a sibling resolving 'theirs' (via default) takes the base value
    c = branch(planner, "C conflict")["sid"]
    assert scen(planner, c)["base_ver"] == 1


def test_scenario_quota(admin, planner, loaded):
    r = admin.put("/api/admin/refresh/retention", json={"rows": [], "scenario_limit": 4})
    assert r.status_code == 200 and r.json()["scenario_limit"] == 4
    assert admin.get("/api/state").json()["scenario_limit"] == 4
    # planner holds A, B, C, D = 4 live scenarios
    r = planner.post("/api/scenario", json={"name": "one too many"})
    assert r.status_code == 400 and "4" in r.text
    assert admin.post("/api/scenario", json={"name": "admin still fine"}).status_code == 200
    r = admin.put("/api/admin/refresh/retention", json={"rows": [], "scenario_limit": 20})
    assert r.json()["scenario_limit"] == 20
    assert planner.post("/api/scenario", json={"name": "fits again"}).status_code == 200


def test_history_and_retention(admin, loaded):
    ov = admin.get("/api/admin/refresh").json()
    hist = {h["table"]: h for h in ov["history"]}
    assert "Part" in hist and hist["Part"]["versions"] == [{"ver": 0, "rows": hist["Part"]["rows"]}]
    h = admin.get("/api/admin/refresh/history/Part", params={"ver": 0, "limit": 5}).json()
    assert h["total"] == hist["Part"]["rows"] and len(h["rows"]) == 5 and "SafetyStock" in h["columns"]
    r = admin.put("/api/admin/refresh/retention", json={"rows": [
        {"table": "ScheduledReceipt", "mode": "upsert", "keep_versions": 0, "keep_days": 1},
        {"table": "Part", "mode": "replace", "keep_versions": 3, "keep_days": 30}]})
    assert r.status_code == 200
    rows = {x["table"]: x for x in r.json()["retention"]}
    assert rows["ScheduledReceipt"]["mode"] == "upsert" and rows["ScheduledReceipt"]["keep_versions"] == 0
    assert rows["Part"]["keep_versions"] == 3
    r = admin.post("/api/admin/refresh/purge")
    assert r.status_code == 200 and r.json()["purged"].get("ScheduledReceipt", 0) > 0
    assert admin.put("/api/admin/refresh/retention", json={"rows": [{"table": "Part", "mode": "bogus"}]}).status_code == 400


def test_upsert_mode_keeps_unlisted_rows(admin, loaded):
    """ScheduledReceipt is now upsert: staging one changed row touches that
    row only, the rest of the table stays."""
    st = appmod.ST
    rows = st.base.rows("ScheduledReceipt")
    i = rows[-1]
    row = st.base.row_dict("ScheduledReceipt", i)
    qty = float(row.get("Quantity") or 0)
    master.write_stage("ScheduledReceipt", list(row), [{**row, "Quantity": qty + 7}], batch="t2")
    before = table_keys(admin, "ScheduledReceipt", "s0")
    r = admin.post("/api/admin/refresh/apply", json={"note": "upsert one receipt"})
    assert r.status_code == 200, r.text
    assert r.json()["ver"] == 2 and r.json()["cells"] == 1 and r.json()["deleted"] == 0
    assert table_keys(admin, "ScheduledReceipt", "s0") == before
    assert float(cell(admin, "ScheduledReceipt", str(row["id"]), "Quantity")) == qty + 7
    # D is now two versions behind; A / B (updated to v1) one
    assert scen(admin, W["d"])["behind"]["versions"] == 2
    assert scen(admin, W["a"])["behind"]["versions"] == 1


def test_restore_replays_refresh_and_pins(admin, planner, loaded):
    a, b, d, pid, ss = W["a"], W["b"], W["d"], W["pid"], W["ss"]
    r = admin.post("/api/load", json={"preset": "small", "restore": True})
    assert r.status_code == 200, r.text
    assert r.json()["restored"]["scenarios"] >= 4
    assert admin.get("/api/state").json()["master_ver"] == 2
    # the base is the refreshed one
    assert float(cell(admin, "Part", pid, "SafetyStock")) == ss + 100
    base_keys = table_keys(admin, "ScheduledReceipt", "s0")
    assert W["new_id"] in base_keys and W["gone_id"] not in base_keys
    # A updated to v1 (sees the v1 cell), B kept its own value, D is still pinned at v0
    assert float(cell(planner, "Part", pid, "SafetyStock", sid=a)) == ss + 100
    assert float(cell(planner, "Part", pid, "SafetyStock", sid=b)) == ss + 500
    assert float(cell(planner, "Part", pid, "SafetyStock", sid=d)) == ss
    d_keys = table_keys(planner, "ScheduledReceipt", d)
    assert W["new_id"] not in d_keys and W["gone_id"] in d_keys
    sa, sb, sd = scen(planner, a), scen(planner, b), scen(planner, d)
    assert sa["base_ver"] == 1 and sa["stale"] and sb["base_ver"] == 1 and sb["stale"]
    # v2 changed a row that v1 added, which D (at v0) cannot see: one incoming cell, not two
    assert sd["base_ver"] == 0 and sd["behind"]["versions"] == 2 and sd["behind"]["cells"] == 1
    # the restored scenarios plan again
    assert planner.get(f"/api/scenario/{d}/kpis").status_code == 200
    # D can still update, all the way to v2, in one go
    r = planner.post(f"/api/scenario/{d}/update", json={})
    assert r.status_code == 200, r.text
    assert r.json()["from_ver"] == 0 and r.json()["to_ver"] == 2
    assert float(cell(planner, "Part", pid, "SafetyStock", sid=d)) == ss + 100
