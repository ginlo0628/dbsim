# -*- coding: utf-8 -*-
"""v9 API acceptance (CONTRACTS.md §46–§47): the SQLite event log, restore
with original sids on /api/load, the startup autoload, and the admin queries.

Reuses the fixtures of tests/test_api_v7.py: per-module temp dir (users,
secret, workbooks, control, deltasim.db), a fresh engine State, logged-in
clients, the small preset, and DELTASIM_AUTOLOAD=0.
"""
import json
import os
import sys
from itertools import count

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ["DELTASIM_AUTOLOAD"] = "0"

import app as appmod  # noqa: E402
import core.scenario as scenario_mod  # noqa: E402
import persist  # noqa: E402
from tests.test_api_v7 import (  # noqa: E402,F401
    admin, anon, cell, env, first_key, loaded, login, planner)

CHANGE_KEYS = {"ts", "user", "table", "key", "col", "before", "after", "recomputed"}
BOM = b"\xef\xbb\xbf"


def branch(client, name, **extra):
    r = client.post("/api/scenario", json={"name": name, **extra})
    assert r.status_code == 200, r.text
    return r.json()["sid"]


def two_changes(client, sid):
    part_id, _ = first_key(client, "Part")
    src_id, _ = first_key(client, "PartSource")
    ss = float(cell(client, "Part", part_id, "SafetyStock") or 0)
    lt = float(cell(client, "PartSource", src_id, "FixedLeadTime") or 0)
    r = client.post(f"/api/scenario/{sid}/changes", json={"changes": [
        {"table": "Part", "key": part_id, "col": "SafetyStock", "value": ss + 500},
        {"table": "PartSource", "key": src_id, "col": "FixedLeadTime", "value": lt + 30}]})
    assert r.status_code == 200 and r.json()["applied"] == 2, r.text
    return part_id, src_id


def a_product(client):
    key, _ = first_key(client, "ProductToEDPart")
    return cell(client, "ProductToEDPart", key, "Product")


def build_world(planner, admin):
    """A: planner branch with 2 changes, a patch and a demand; B: admin branch
    with one change, committed; C: planner branch, discarded. Returns sids."""
    a = branch(planner, "規劃 A", description="第一版")
    two_changes(planner, a)
    assert planner.patch(f"/api/scenario/{a}", json={"name": "規劃 A2", "description": "改過"}).status_code == 200
    r = planner.post(f"/api/scenario/{a}/customer-demand",
                     json={"customer": "客戶甲", "product": a_product(planner), "month": "2026-12", "qty": 77.0})
    assert r.status_code == 200, r.text
    b = branch(admin, "管理 B")
    two_changes(admin, b)
    assert admin.post(f"/api/scenario/{b}/commit").status_code == 200
    c = branch(planner, "丟棄 C")
    two_changes(planner, c)
    assert planner.delete(f"/api/scenario/{c}").json() == {"ok": True}
    return a, b, c


def snapshot(client):
    st = client.get("/api/state").json()
    scen = {s["sid"]: (s["name"], s["owner"], s["parent"], s["status"], s["changes"], s["description"])
            for s in st["scenarios"]}
    kpis = {sid: client.get(f"/api/scenario/{sid}/kpis", params={"vs": "s0"}).json() for sid in scen}
    return scen, kpis


# ---------------------------------------------------------- §46 event log

def test_events_are_written_per_kind(loaded, planner, admin):
    lid = appmod.ST.load_id
    assert lid is not None and persist.last_load()["id"] == lid
    before = {e["id"] for e in persist.events_for_load(lid)}
    a, b, c = build_world(planner, admin)
    evs = [e for e in persist.events_for_load(lid) if e["id"] not in before]
    kinds = [(e["kind"], e["sid"]) for e in evs]
    assert kinds == [("branch", a), ("change", a), ("change", a), ("patch", a), ("demand", a),
                     ("branch", b), ("change", b), ("change", b), ("commit", b),
                     ("branch", c), ("change", c), ("change", c), ("discard", c)]
    by_kind = {}
    for e in evs:
        by_kind.setdefault(e["kind"], e)
    assert by_kind["branch"]["payload"] == {"name": "規劃 A", "owner": "planner", "parent": "s0",
                                           "description": "第一版", "base_ver": 0}      # base_ver: section 73
    assert set(by_kind["change"]["payload"]) == {"table", "key", "col", "before", "after", "recomputed"}
    assert by_kind["patch"]["payload"] == {"name": "規劃 A2", "description": "改過"}
    dem = by_kind["demand"]["payload"]
    assert {"customer", "product", "month", "qty", "row_id", "node"} <= set(dem)
    assert dem["customer"] == "客戶甲" and dem["qty"] == 77.0 and dem["month"] == "2026-12"
    assert set(by_kind["commit"]["payload"]) == {"cells", "rows", "touched_nodes"}
    assert by_kind["discard"]["payload"] == {}
    assert all(e["user"] in ("planner", "admin") and e["ts"] for e in evs)

    meta = persist.scenario_meta(lid)
    assert meta["s0"]["status"] == "active"
    assert meta[a]["status"] == "active" and meta[a]["changes"] == 3 and meta[a]["name"] == "規劃 A2"
    assert meta[a]["description"] == "改過" and meta[a]["owner"] == "planner" and meta[a]["parent"] == "s0"
    assert meta[b]["status"] == "committed" and meta[b]["committed_at"] and meta[b]["changes"] == 2
    assert meta[c]["status"] == "discarded" and meta[c]["discarded_at"]

    # the §36 change log keeps its shape and comes from the DB now
    log = planner.get(f"/api/scenario/{a}/changes").json()["changes"]
    assert len(log) == 3 and all(set(e) == CHANGE_KEYS for e in log)
    assert log[0]["table"] == "ForecastDetail" and log[0]["after"] == 77.0, "newest first"
    assert log[0]["key"] == dem["row_id"] and log[-1]["table"] == "Part"
    assert planner.get(f"/api/scenario/{a}/changes", params={"limit": 1}).json()["changes"] == log[:1]
    assert planner.get(f"/api/scenario/{a}").json()["changes"] == 3
    assert planner.get(f"/api/scenario/{c}").status_code == 404
    kinds = {x["kind"] for x in admin.get("/api/admin/audit").json()["events"]}
    assert {"login", "load", "branch", "change", "commit", "discard"} <= kinds


def test_failed_change_writes_no_event(loaded, planner, admin):
    lid = appmod.ST.load_id
    sid = branch(planner, "失敗")
    n0 = persist.stats()["counts"]["events"]
    did, _ = first_key(planner, "IndependentDemand")
    pid, _ = first_key(planner, "Part")
    ss = float(cell(planner, "Part", pid, "SafetyStock") or 0)
    r = planner.post(f"/api/scenario/{sid}/changes", json={"changes": [
        {"table": "IndependentDemand", "key": did, "col": "DueDate", "value": "2026/12/01"},
        {"table": "Part", "key": pid, "col": "SafetyStock", "value": ss + 1}]}).json()
    assert r["applied"] == 1 and len(r["failed"]) == 1
    assert persist.stats()["counts"]["events"] == n0 + 1, "only the successful item is an event"
    r = planner.post(f"/api/scenario/{sid}/change",
                     json={"table": "Part", "key": pid, "col": "SafetyStock", "value": "x"})
    assert r.status_code == 400
    assert persist.stats()["counts"]["events"] == n0 + 1
    assert persist.scenario_meta(lid)[sid]["changes"] == 1
    assert len(planner.get(f"/api/scenario/{sid}/changes").json()["changes"]) == 1
    aud = admin.get("/api/admin/audit", params={"sid": sid, "kind": "change"}).json()
    assert aud["total"] >= 1 and "1 failed" in aud["events"][0]["detail"]
    planner.delete(f"/api/scenario/{sid}")


# -------------------------------------------------------- §47 admin queries

def test_admin_queries_filters_paging_and_csv(loaded, planner, admin, env):
    a, b, c = build_world(planner, admin)
    for path in ("/api/admin/audit", "/api/admin/changes", "/api/admin/scenarios",
                 "/api/admin/persistence"):
        assert planner.get(path).status_code == 403, path

    # audit: shape, paging, filters, scope, clamp
    all_ = admin.get("/api/admin/audit").json()
    assert set(all_) == {"events", "total"} and all_["total"] >= len(all_["events"]) > 0
    assert all({"id", "ts", "user", "kind", "detail", "sid", "load_id"} == set(e) for e in all_["events"])
    assert all_["events"][0]["id"] > all_["events"][-1]["id"], "newest first"
    p1 = admin.get("/api/admin/audit", params={"limit": 2, "offset": 0}).json()
    p2 = admin.get("/api/admin/audit", params={"limit": 2, "offset": 2}).json()
    assert len(p1["events"]) == 2 and len(p2["events"]) == 2
    assert {e["id"] for e in p1["events"]}.isdisjoint({e["id"] for e in p2["events"]})
    assert p1["total"] == p2["total"] == all_["total"]
    assert all(e["user"] == "planner" for e in
               admin.get("/api/admin/audit", params={"user": "planner"}).json()["events"])
    logins = admin.get("/api/admin/audit", params={"kind": "login"}).json()
    assert logins["total"] >= 2 and all(e["kind"] == "login" for e in logins["events"])
    assert any(e["load_id"] is None for e in logins["events"]), \
        "a login before any load belongs to no generation and still shows under load=current"
    assert all(e["sid"] == a for e in admin.get("/api/admin/audit", params={"sid": a}).json()["events"])
    q = admin.get("/api/admin/audit", params={"q": "customer demand"}).json()
    assert q["total"] >= 1 and all("customer demand" in e["detail"] for e in q["events"])
    assert admin.get("/api/admin/audit", params={"until": "2000-01-01"}).json()["total"] == 0
    assert admin.get("/api/admin/audit", params={"since": "2000-01-01"}).json()["total"] == all_["total"]
    today = all_["events"][0]["ts"][:10]
    assert admin.get("/api/admin/audit", params={"since": today, "until": today}).json()["total"] == all_["total"]
    assert admin.get("/api/admin/audit", params={"load": "all"}).json()["total"] >= all_["total"]
    assert len(admin.get("/api/admin/audit", params={"limit": 999999}).json()["events"]) <= 1000

    # audit csv: BOM, header, every row, attachment
    r = admin.get("/api/admin/audit", params={"format": "csv"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    assert r.content.startswith(BOM)
    lines = r.content[len(BOM):].decode("utf-8").splitlines()
    assert lines[0] == "id,ts,user,kind,detail,sid,load_id"
    assert len(lines) == 1 + all_["total"]
    assert any("規劃 A" in ln for ln in lines), "Chinese (a scenario name) survives the export"

    # changes: discarded scenario rows still there, with its name and status
    ch = admin.get("/api/admin/changes", params={"sid": c}).json()
    assert set(ch) == {"changes", "total"} and ch["total"] == 2
    row = ch["changes"][0]
    assert set(row) == {"id", "ts", "user", "sid", "scenario", "scenario_status", "kind", "table",
                        "key", "col", "before", "after", "recomputed", "load_id"}
    assert row["scenario"] == "丟棄 C" and row["scenario_status"] == "discarded" and row["kind"] == "change"
    dem = admin.get("/api/admin/changes", params={"sid": a, "table": "ForecastDetail"}).json()
    assert dem["total"] == 1 and dem["changes"][0]["kind"] == "demand"
    assert dem["changes"][0]["after"] == 77.0 and dem["changes"][0]["scenario"] == "規劃 A2"
    part_id, src_id = first_key(admin, "Part")[0], first_key(admin, "PartSource")[0]
    by_key = admin.get("/api/admin/changes", params={"table": "Part", "key": part_id}).json()
    assert by_key["total"] >= 3 and all(r["key"] == part_id and r["table"] == "Part" for r in by_key["changes"])
    by_col = admin.get("/api/admin/changes", params={"col": "FixedLeadTime", "user": "admin"}).json()
    assert by_col["total"] >= 1 and all(r["col"] == "FixedLeadTime" and r["user"] == "admin"
                                        for r in by_col["changes"])
    assert admin.get("/api/admin/changes", params={"q": src_id}).json()["total"] >= 3
    pg = admin.get("/api/admin/changes", params={"limit": 1, "offset": 1}).json()
    assert len(pg["changes"]) == 1 and pg["total"] >= 6
    r = admin.get("/api/admin/changes", params={"format": "csv", "sid": a})
    assert r.content.startswith(BOM)
    lines = r.content[len(BOM):].decode("utf-8").splitlines()
    assert lines[0].startswith("id,ts,user,sid,scenario,scenario_status,kind,table,key,col,before,after")
    assert len(lines) == 1 + 3

    # scenarios: status filter, in_memory flag, preset
    sc_all = admin.get("/api/admin/scenarios").json()["scenarios"]
    by_sid = {s["sid"]: s for s in sc_all}
    assert {"s0", a, b, c} <= set(by_sid)
    assert all({"id", "load_id", "preset", "sid", "name", "owner", "parent", "description", "status",
                "created_at", "updated_at", "committed_at", "discarded_at", "changes",
                "in_memory"} <= set(s) for s in sc_all)
    assert by_sid[a]["in_memory"] is True and by_sid[c]["in_memory"] is False
    assert by_sid[b]["status"] == "committed" and by_sid[c]["status"] == "discarded"
    assert by_sid[a]["preset"] == "small"
    disc = admin.get("/api/admin/scenarios", params={"status": "discarded"}).json()["scenarios"]
    assert disc and all(s["status"] == "discarded" for s in disc)
    assert admin.get("/api/admin/scenarios", params={"status": "bogus"}).status_code == 400
    assert len(admin.get("/api/admin/scenarios", params={"load": "all"}).json()["scenarios"]) >= len(sc_all)

    # persistence: counts match the DB, file lives in the temp dir
    p = admin.get("/api/admin/persistence").json()
    assert {"path", "size_bytes", "journal_mode", "counts", "last_load", "autoload", "db_ok"} <= set(p)
    # DB edition: the store is MariaDB (journal_mode reports the engine, path the URL)
    assert p["db_ok"] is True and p["autoload"] is False
    assert p["journal_mode"] == "wal" or p["journal_mode"].startswith("InnoDB")
    import dbconn
    assert p["path"] in (str(env / "deltasim.db"), dbconn.url()) and p["size_bytes"] > 0
    assert p["counts"] == persist.stats()["counts"]
    assert p["counts"]["loads"] >= 1 and p["counts"]["events"] >= 13 and p["counts"]["audit"] > 0
    assert p["last_load"]["id"] == appmod.ST.load_id and p["last_load"]["preset"] == "small"
    assert p["last_load"]["by"] == "admin"
    eng = admin.get("/api/admin/engine").json()
    assert eng["persistence"]["counts"] == p["counts"]
    assert not os.path.exists(os.path.join(ROOT, "data", "deltasim.db-journal"))
    for s in (a, b):
        admin.delete(f"/api/scenario/{s}")


# ------------------------------------------------------ §46 restart / restore

def _simulate_process_restart():
    """Forget everything the engine holds and reset the sid counter, as a new
    process would; the DB is the only thing that survives."""
    appmod.ST = appmod.State()
    scenario_mod._sid_seq = count(1)


def test_restart_restores_scenarios_with_original_sids(loaded, planner, admin, monkeypatch):
    a, b, c = build_world(planner, admin)
    lid = appmod.ST.load_id
    scen_before, kpis_before = snapshot(admin)
    assert {"s0", a, b} <= set(scen_before) and c not in scen_before
    live = len(scen_before) - 1                             # every live branch, s0 aside
    events = persist.events_for_load(lid)
    discarded = {sid for sid, m in persist.scenario_meta(lid).items() if m["status"] == "discarded"}
    assert c in discarded
    # a discarded scenario's events and every discard event are skipped on replay
    expected_replayed = sum(1 for e in events if e["sid"] not in discarded and e["kind"] != "discard")
    n_events = len(events)

    # --- restart 1: the startup hook (DELTASIM_AUTOLOAD=1) ---
    _simulate_process_restart()
    assert admin.get("/api/state").json()["loaded"] is False
    monkeypatch.setenv("DELTASIM_AUTOLOAD", "0")
    assert appmod._autoload() is None and not appmod.ST.loaded, "autoload off -> nothing"
    monkeypatch.setenv("DELTASIM_AUTOLOAD", "1")
    restored = appmod._autoload()
    assert restored is not None and restored["scenarios"] == live and restored["failed"] == 0
    assert restored["events"] == expected_replayed
    assert appmod.ST.loaded and appmod.ST.load_id == lid, "same generation, not a new one"
    scen_after, kpis_after = snapshot(admin)
    assert scen_after == scen_before, "sids, names, owners, status, changes, descriptions"
    assert kpis_after == kpis_before, "identical plans after replay"
    assert admin.get(f"/api/scenario/{c}").status_code == 404, "discarded stays gone"
    log_a = admin.get(f"/api/scenario/{a}/changes").json()["changes"]
    assert len(log_a) == 3 and all(set(e) == CHANGE_KEYS for e in log_a)
    assert persist.scenario_meta(lid)[a]["changes"] == 3, "replay wrote nothing new"
    assert len(persist.events_for_load(lid)) == n_events
    aud = admin.get("/api/admin/audit", params={"kind": "restore"}).json()
    assert aud["total"] >= 1 and f"Restored {live} scenarios" in aud["events"][0]["detail"]
    # a fresh branch never collides with a restored sid
    new = branch(planner, "還原後新分支")
    assert new not in {a, b, c, "s0"}
    assert int(new[1:]) > max(int(s[1:]) for s in (a, b, c))
    planner.delete(f"/api/scenario/{new}")

    # --- restart 2: POST /api/load with restore omitted (same preset => restore) ---
    _simulate_process_restart()
    r = admin.post("/api/load", json={"preset": "small"})
    assert r.status_code == 200, r.text
    assert r.json()["restored"]["scenarios"] == live and r.json()["load_id"] == lid
    assert r.json()["restored"]["events"] == expected_replayed
    scen_again, kpis_again = snapshot(admin)
    assert scen_again == scen_before and kpis_again == kpis_before
    assert admin.get("/api/scenario/" + b).json()["status"] == "committed"

    # --- restore=false: new generation, the old one is archived (history kept) ---
    r = admin.post("/api/load", json={"preset": "small", "restore": False})
    assert r.status_code == 200 and r.json()["restored"] is None
    new_lid = r.json()["load_id"]
    assert new_lid != lid and appmod.ST.load_id == new_lid
    assert [s["sid"] for s in admin.get("/api/state").json()["scenarios"]] == ["s0"]
    rows = {(s["load_id"], s["sid"]): s for s in
            admin.get("/api/admin/scenarios", params={"load": "all"}).json()["scenarios"]}
    assert rows[(lid, a)]["status"] == "archived" and rows[(lid, b)]["status"] == "archived"
    assert rows[(lid, "s0")]["status"] == "archived" and rows[(lid, c)]["status"] == "discarded"
    assert rows[(new_lid, "s0")]["status"] == "active" and rows[(new_lid, "s0")]["in_memory"]
    assert rows[(lid, a)]["in_memory"] is False
    cur = admin.get("/api/admin/scenarios").json()["scenarios"]
    assert [s["sid"] for s in cur] == ["s0"], "load=current shows only this generation"
    assert admin.get("/api/admin/changes", params={"sid": a}).json()["total"] == 0, "current scope"
    assert admin.get("/api/admin/changes", params={"sid": a, "load": "all"}).json()["total"] == 3

    # --- a different preset: new generation, previous one archived, nothing restored ---
    r = admin.post("/api/load", json={"preset": "medium"})
    assert r.status_code == 200 and r.json()["restored"] is None
    assert appmod.ST.preset == "medium" and r.json()["load_id"] == new_lid + 1
    rows = {(s["load_id"], s["sid"]): s for s in
            admin.get("/api/admin/scenarios", params={"load": "all"}).json()["scenarios"]}
    assert rows[(new_lid, "s0")]["status"] == "archived"
    assert persist.last_load()["preset"] == "medium"
    # back to small with restore requested: nothing to replay in that generation
    r = admin.post("/api/load", json={"preset": "small", "restore": True})
    assert r.json()["restored"] is None, "restore only applies to the last generation's preset"
