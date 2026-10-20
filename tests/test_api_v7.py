# -*- coding: utf-8 -*-
"""v7 API acceptance (CONTRACTS.md §35–§39) through FastAPI's TestClient.

Every file the server persists (users.json, .secret, workbooks.json,
control.json) is pointed at a temp directory for the whole module, so this
suite never reads or writes anything under data/. The engine state (ST) is the
module-level singleton of app.py; tests that need data depend on ``loaded``,
which loads the smallest preset once.
"""
import json
import os
import sys
from datetime import date, timedelta

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ["DELTASIM_AUTOLOAD"] = "0"      # pytest must never trigger the §46 autoload

from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
import auth  # noqa: E402
import persist  # noqa: E402

KPI_KEYS = {"late_orders", "late_nodes", "max_late_days", "shortage_nodes",
            "planned_orders", "over_ceiling_rows", "over_ceiling_qty",
            "unforecast_nodes", "total_nodes"}
SCEN_KEYS = {"sid", "name", "owner", "parent", "children", "description", "status",
             "created_at", "updated_at", "changes", "delta_cells", "mem_kb",
             "last_recompute"}


# ------------------------------------------------------------------ fixtures

@pytest.fixture(scope="module")
def env(tmp_path_factory):
    d = tmp_path_factory.mktemp("v7")
    mp = pytest.MonkeyPatch()
    mp.setattr(auth, "USERS_FILE", d / "users.json")
    mp.setattr(auth, "SECRET_FILE", d / ".secret")
    mp.setattr(appmod, "WORKBOOK_FILE", d / "workbooks.json")
    mp.setattr(appmod, "CONTROL_FILE", d / "control.json")
    mp.setattr(appmod, "WB", {"workbooks": {}, "worksheets": {}})
    mp.setattr(appmod, "_wb_seq", {"wb": 0, "ws": 0})
    mp.setattr(appmod, "_wb_state", {"ready": False})
    mp.setattr(persist, "DB_PATH", d / "deltasim.db")
    mp.setattr(appmod, "ST", appmod.State())        # a fresh engine per test module
    mp.setenv("DELTASIM_AUTOLOAD", "0")
    auth._cache.clear()
    auth._secret_cache.clear()
    yield d
    mp.undo()


def login(client, username, password):
    r = client.post("/api/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture(scope="module")
def anon(env):
    return TestClient(appmod.app)


@pytest.fixture(scope="module")
def admin(env):
    c = TestClient(appmod.app)
    c.login = login(c, "admin", "admin123")
    return c


@pytest.fixture(scope="module")
def planner(env):
    c = TestClient(appmod.app)
    c.login = login(c, "planner", "planner123")
    return c


@pytest.fixture(scope="module")
def loaded(admin):
    r = admin.post("/api/load", json={"preset": "small"})
    assert r.status_code == 200, r.text
    return r.json()


def first_key(client, table, sid="s0"):
    t = client.get(f"/api/table/{table}", params={"sid": sid, "limit": 1}).json()
    key_col = t["key"]
    return str(t["rows"][0][t["columns"].index(key_col)]), t


def cell(client, table, key, col, sid="s0"):
    t = client.get(f"/api/table/{table}", params={"sid": sid, "q": key, "limit": 50}).json()
    ki, ci = t["columns"].index(t["key"]), t["columns"].index(col)
    for row in t["rows"]:
        if str(row[ki]) == key:
            return row[ci]
    raise AssertionError(f"{table} row {key} not found")


# ------------------------------------------------------------------ §35 auth

def test_health_is_open(anon):
    r = anon.get("/api/health")
    assert r.status_code == 200 and r.json()["ok"] is True


def test_api_requires_login(anon):
    for method, path in (("get", "/api/state"), ("post", "/api/scenario"),
                         ("get", "/api/workbooks"), ("get", "/api/me")):
        r = anon.post(path, json={}) if method == "post" else anon.get(path)
        assert r.status_code == 401, (path, r.text)
        assert r.json() == {"detail": "Not signed in"}


def test_bad_password(anon):
    r = anon.post("/api/login", json={"username": "admin", "password": "nope"})
    assert r.status_code == 401
    assert r.json() == {"detail": "Incorrect username or password"}


def test_login_cookie_bearer_and_me(admin, env):
    assert admin.cookies.get(auth.COOKIE), "login must set the ds_session cookie"
    me = admin.get("/api/me").json()
    assert me["username"] == "admin" and me["role"] == "admin" and me["name"]
    assert "hash" not in me and "salt" not in me
    # the same token works as a Bearer header in a client with no cookie jar state
    fresh = TestClient(appmod.app)
    tok = admin.login["token"]
    r = fresh.get("/api/me", headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 200 and r.json()["username"] == "admin"
    # tampering with the signature is rejected
    r = fresh.get("/api/me", headers={"Authorization": f"Bearer {tok[:-2]}zz"})
    assert r.status_code == 401
    # files landed in the temp dir, seeded with the two accounts
    users = json.loads((env / "users.json").read_text(encoding="utf-8"))["users"]
    assert {u["username"] for u in users} == {"admin", "planner", "am", "buod"}
    assert all(u["salt"] and u["hash"] for u in users)
    assert (env / ".secret").exists()


def test_logout_clears_cookie(env):
    c = TestClient(appmod.app)
    login(c, "planner", "planner123")
    assert c.get("/api/me").status_code == 200
    assert c.post("/api/logout").json() == {"ok": True}
    assert c.get("/api/me").status_code == 401


def test_change_own_password(env):
    c = TestClient(appmod.app)
    login(c, "planner", "planner123")
    r = c.post("/api/me/password", json={"old": "wrong", "new": "pl4nner"})
    assert r.status_code == 400
    assert c.post("/api/me/password", json={"old": "planner123", "new": "pl4nner"}).json() == {"ok": True}
    c2 = TestClient(appmod.app)
    assert c2.post("/api/login", json={"username": "planner", "password": "planner123"}).status_code == 401
    login(c2, "planner", "pl4nner")
    # put it back so the shared planner fixture keeps working on re-login
    assert c2.post("/api/me/password", json={"old": "pl4nner", "new": "planner123"}).json() == {"ok": True}


def test_root_redirects_to_app(anon):
    r = anon.get("/", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/app/"
    r = anon.get("/overview")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]


def test_planner_cannot_load_or_admin(planner):
    r = planner.post("/api/load", json={"preset": "small"})
    assert r.status_code == 403 and r.json() == {"detail": "Administrator permission required"}
    for path in ("/api/admin/engine", "/api/admin/audit", "/api/users"):
        assert planner.get(path).status_code == 403, path
    assert planner.post("/api/benchmark", json={"preset": "small"}).status_code == 403
    assert planner.post("/api/concurrent/demo", json={}).status_code == 403
    assert planner.post("/api/control/save").status_code == 403


# ------------------------------------------------------------- §36 scenarios

def test_admin_loads_small_and_state_has_v7_scenario_fields(loaded, admin):
    assert loaded["nodes"] > 0 and loaded["counts"]["Part"] > 0
    st = admin.get("/api/state").json()
    assert st["loaded"] and st["preset"] == "small"
    s0 = next(s for s in st["scenarios"] if s["sid"] == "s0")
    assert SCEN_KEYS <= set(s0)
    assert s0["owner"] == "" and s0["status"] == "active" and s0["changes"] == 0
    assert s0["parent"] is None and s0["description"]


def test_branch_owner_is_the_login(loaded, planner):
    r = planner.post("/api/scenario",
                     json={"name": "規劃員的分支", "parent": "s0",
                           "description": "測試用", "owner": "someone-else"})
    assert r.status_code == 200, r.text
    sc = r.json()
    assert SCEN_KEYS <= set(sc)
    assert sc["owner"] == "planner", "body.owner is ignored for a planner"
    assert sc["parent"] == "s0" and sc["status"] == "active"
    assert sc["description"] == "測試用" and sc["changes"] == 0
    assert sc["created_at"] == sc["updated_at"]
    got = planner.get(f"/api/scenario/{sc['sid']}").json()
    assert got["sid"] == sc["sid"] and got["owner"] == "planner"
    assert planner.get("/api/scenario/nope").status_code == 404


def test_admin_may_hand_a_branch_to_someone(loaded, admin):
    sc = admin.post("/api/scenario", json={"name": "代開", "owner": "alice"}).json()
    assert sc["owner"] == "alice"
    assert admin.delete(f"/api/scenario/{sc['sid']}").json() == {"ok": True}


def test_patch_scenario_owner_or_admin(loaded, planner, admin):
    mine = planner.post("/api/scenario", json={"name": "改名前"}).json()
    r = planner.patch(f"/api/scenario/{mine['sid']}", json={"name": "改名後", "description": "說明"})
    assert r.status_code == 200
    assert r.json()["name"] == "改名後" and r.json()["description"] == "說明"
    assert r.json()["updated_at"] >= mine["updated_at"]
    theirs = admin.post("/api/scenario", json={"name": "管理員的"}).json()
    r = planner.patch(f"/api/scenario/{theirs['sid']}", json={"name": "偷改"})
    assert r.status_code == 403 and r.json() == {"detail": "Only the scenario owner or an administrator can change this scenario; branch your own copy"}
    assert admin.patch(f"/api/scenario/{mine['sid']}", json={"description": "admin 改"}).status_code == 200
    planner.delete(f"/api/scenario/{mine['sid']}")
    admin.delete(f"/api/scenario/{theirs['sid']}")


def test_s0_batch_is_refused(loaded, planner, admin):
    for c in (planner, admin):
        r = c.post("/api/scenario/s0/changes", json={"changes": []})
        assert r.status_code == 400
        assert r.json() == {"detail": "Base data cannot be edited directly; branch a scenario first"}


def test_batch_changes_log_and_kpis(loaded, planner):
    sc = planner.post("/api/scenario", json={"name": "批次"}).json()
    sid = sc["sid"]
    part_id, _ = first_key(planner, "Part")
    src_id, _ = first_key(planner, "PartSource")
    ss = float(cell(planner, "Part", part_id, "SafetyStock") or 0)
    lt = float(cell(planner, "PartSource", src_id, "FixedLeadTime") or 0)
    body = {"changes": [
        {"table": "Part", "key": part_id, "col": "SafetyStock", "value": ss + 500},
        {"table": "PartSource", "key": src_id, "col": "FixedLeadTime", "value": str(lt + 30)},
        {"table": "Nope", "key": "x", "col": "y", "value": 1},
        {"table": "Part", "key": "no-such-part", "col": "SafetyStock", "value": 1},
        {"table": "Part", "key": part_id, "col": "NoSuchCol", "value": 1},
    ]}
    r = planner.post(f"/api/scenario/{sid}/changes", json=body)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["applied"] == 2
    assert [f["i"] for f in out["failed"]] == [2, 3, 4]
    assert all(f["error"] for f in out["failed"])
    assert set(out["failed"][0]) == {"i", "table", "key", "col", "error"}
    assert KPI_KEYS <= set(out["kpis"]) and "top_late" in out["kpis"] and "vs" in out["kpis"]
    assert isinstance(out["ms"], (int, float))

    # the string lead time was coerced to a number and applied
    assert float(cell(planner, "PartSource", src_id, "FixedLeadTime", sid=sid)) == lt + 30
    assert float(cell(planner, "Part", part_id, "SafetyStock", sid=sid)) == ss + 500

    log = planner.get(f"/api/scenario/{sid}/changes", params={"limit": 200}).json()["changes"]
    assert len(log) == 2
    assert log[0]["table"] == "PartSource" and log[1]["table"] == "Part", "newest first"
    e = log[0]
    assert set(e) == {"ts", "user", "table", "key", "col", "before", "after", "recomputed"}
    assert e["user"] == "planner" and e["key"] == src_id and e["col"] == "FixedLeadTime"
    assert float(e["before"]) == lt and float(e["after"]) == lt + 30
    assert planner.get(f"/api/scenario/{sid}/changes", params={"limit": 1}).json()["changes"] == [e]

    rec = planner.get(f"/api/scenario/{sid}").json()
    assert rec["changes"] == 2 and rec["delta_cells"] == 2
    assert rec["updated_at"] >= rec["created_at"]

    k = planner.get(f"/api/scenario/{sid}/kpis", params={"vs": "s0"}).json()
    assert KPI_KEYS <= set(k) and k["vs"] is not None and KPI_KEYS <= set(k["vs"])
    assert k["total_nodes"] == k["vs"]["total_nodes"] > 0
    assert len(k["top_late"]) <= 10
    for t in k["top_late"]:
        assert set(t) == {"node", "part", "site", "late_days", "orders"}
        assert t["node"] == f"{t['part']}@{t['site']}" and t["late_days"] > 0
    assert k["late_nodes"] >= len(k["top_late"])
    assert planner.get("/api/scenario/s0/kpis").json()["vs"] is None

    # the single-cell endpoint also logs
    r = planner.post(f"/api/scenario/{sid}/change",
                     json={"table": "Part", "key": part_id, "col": "SafetyStock", "value": ss + 600})
    assert r.status_code == 200 and r.json()["after"] == ss + 600
    assert len(planner.get(f"/api/scenario/{sid}/changes").json()["changes"]) == 3
    assert planner.get(f"/api/scenario/{sid}").json()["changes"] == 3
    planner.delete(f"/api/scenario/{sid}")


def test_single_change_on_s0_stays_permissive_for_poc_pages(loaded, admin):
    part_id, _ = first_key(admin, "Part")
    ss = cell(admin, "Part", part_id, "SafetyStock")
    r = admin.post("/api/scenario/s0/change",
                   json={"table": "Part", "key": part_id, "col": "SafetyStock", "value": ss})
    assert r.status_code == 200
    assert admin.get("/api/scenario/s0/changes").json()["changes"][0]["key"] == part_id


def test_commit_and_delete_follow_owner_rule(loaded, planner, admin):
    theirs = admin.post("/api/scenario", json={"name": "admin 的"}).json()
    sid = theirs["sid"]
    assert planner.post(f"/api/scenario/{sid}/commit").status_code == 403
    assert planner.delete(f"/api/scenario/{sid}").status_code == 403
    assert admin.get(f"/api/scenario/{sid}").json()["status"] == "active"
    r = admin.post(f"/api/scenario/{sid}/commit")
    assert r.status_code == 200 and {"cells", "rows", "touched_nodes", "propagated"} <= set(r.json())
    assert admin.get(f"/api/scenario/{sid}").json()["status"] == "committed"
    assert admin.delete(f"/api/scenario/{sid}").json() == {"ok": True}
    assert admin.get(f"/api/scenario/{sid}").status_code == 404

    mine = planner.post("/api/scenario", json={"name": "我的"}).json()
    assert planner.post(f"/api/scenario/{mine['sid']}/commit").status_code == 200
    assert planner.delete(f"/api/scenario/{mine['sid']}").json() == {"ok": True}
    for c in (planner, admin):
        assert c.post("/api/scenario/s0/commit").status_code == 400
        assert c.delete("/api/scenario/s0").status_code == 400


# --------------------------------------------------------- tables / control

def test_tables_carry_whatif_flag(loaded, planner):
    t = planner.get("/api/tables").json()
    by = {x["name"]: x for x in t["tables"]}
    assert all(x["whatif"] == (x["layer"] == "input") for x in t["tables"])
    assert by["Part"]["whatif"] is True
    assert by["PartType"]["whatif"] is False and by["Shortage"]["whatif"] is False
    assert by["Shortage"]["columns"] == ["node", "part", "site", "late_days", "orders", "scrap"]
    assert by["CASD"]["columns"][:5] == ["node", "product", "ed_part", "site", "month"]


def test_control_cell_and_save_are_admin_only(loaded, planner, admin, env):
    key, t = first_key(admin, "PartType")
    cur = cell(admin, "PartType", key, "processing_rule")
    body = {"sid": "s0", "key": key, "col": "processing_rule", "value": cur}
    r = planner.post("/api/table/PartType/cell", json=body)
    assert r.status_code == 403 and r.json() == {"detail": "Administrator permission required"}
    r = admin.post("/api/table/PartType/cell", json=body)
    assert r.status_code == 200 and r.json()["after"] == cur
    assert planner.post("/api/table/Part/cell",
                        json={"sid": "s0", "key": "x", "col": "SafetyStock", "value": 1}).status_code == 403
    r = admin.post("/api/control/save")
    assert r.status_code == 200 and r.json()["saved"] > 0
    assert (env / "control.json").exists(), "control.json must land in the temp dir"
    kinds = [e["kind"] for e in admin.get("/api/admin/audit").json()["events"]]
    assert kinds.count("control") >= 2


# ------------------------------------------------------------ §38 workbooks

def test_workbook_seed(loaded, planner, env):
    out = planner.get("/api/workbooks").json()
    books = {w["id"]: w for w in out["workbooks"]}
    sheets = {w["id"]: w for w in out["worksheets"]}
    # section 64: + the Capacity and Promising workbooks
    assert set(books) == {"wb1", "wb2", "wb3", "wb4", "wb_demand", "wb_balance", "wb_capacity", "wb_promising"}
    assert [books[i]["kind"] for i in ("wb1", "wb2", "wb3", "wb4")] == \
        ["workbook", "workbook", "workbook", "dashboard"]
    assert books["wb1"]["name"] == "Supply & Demand Overview"
    assert books["wb1"]["sheets"] == ["ws1", "ws2", "ws3", "ws4", "ws_network", "ws_site_month_demand"]
    assert books["wb2"]["sheets"] == ["ws5", "ws6", "ws7", "ws8", "ws9", "ws_part_source", "ws_bom"]
    assert books["wb3"]["sheets"] == ["ws10", "ws11", "ws12"]
    assert len(books["wb4"]["tiles"]) == 11                  # 10 + the §64 overload KPI
    for w in books.values():
        assert w["owner"] == "system" and w["shared"] is True
        assert w["created_at"] and w["updated_at"] and "description" in w
    assert len(sheets) == 35                      # 19 (§38) + 3 (§45) + 1 (§50) + 6 (§59) + 6 (§64)
    assert sheets["ws1"]["kind"] == "pivot"
    assert sheets["ws1"]["pivot"] == {"measure": "projected", "bucket": "week", "q": "",
                                      "type": "", "site": "", "only_late": False}
    tables = {x["name"]: x for x in planner.get("/api/tables").json()["tables"]}
    for ws in sheets.values():
        if ws["kind"] != "table":
            continue
        assert ws["source"] in tables, ws["id"]
        own = [c for c in ws["columns"]
               if not any(c.startswith(j["prefix"]) for j in ws.get("joins", []))]
        assert set(own) <= set(tables[ws["source"]]["columns"]), ws["id"]
        for cond in ws["filter"]["where"]:
            assert cond["col"] in tables[ws["source"]]["columns"], ws["id"]
        if ws["sort"]["col"]:
            assert ws["sort"]["col"] in tables[ws["source"]]["columns"], ws["id"]
    for tile in books["wb4"]["tiles"]:
        assert tile["worksheet"] in sheets and 1 <= tile["w"] <= 12 and 1 <= tile["h"] <= 6
    blob = json.loads((env / "workbooks.json").read_text(encoding="utf-8"))
    assert blob["saved_at"] and len(blob["workbooks"]) == 8 and len(blob["worksheets"]) == 35


def test_dashboard_tiles_agree_with_kpis(loaded, planner):
    sheets = {w["id"]: w for w in planner.get("/api/workbooks").json()["worksheets"]}
    k = planner.get("/api/scenario/s0/kpis").json()

    def run(wid):
        r = planner.post("/api/worksheet/run", json={"sid": "s0", "worksheet": sheets[wid]})
        assert r.status_code == 200, r.text
        return r.json()

    assert run("ws13")["series"][0]["value"] == k["late_orders"]
    assert run("ws14")["series"][0]["value"] == k["late_nodes"]
    assert run("ws15")["series"][0]["value"] == k["shortage_nodes"]
    assert abs(run("ws16")["series"][0]["value"] - k["over_ceiling_qty"]) < 1e-3
    by_site = run("ws17")
    assert sum(s["value"] for s in by_site["series"]) == k["late_nodes"]
    worst = run("ws18")
    assert worst["columns"] == ["node", "part", "site", "late_days", "orders"]
    assert len(worst["rows"]) <= 20
    if worst["rows"]:
        assert worst["rows"][0][3] == k["max_late_days"]
    assert run("ws19")["columns"] == ["node", "month", "ceiling", "orders", "over"]


def test_worksheet_and_workbook_upsert_autosave(loaded, planner, admin, env):
    r = planner.post("/api/worksheets", json={"name": "我的表", "source": "Part",
                                               "columns": ["id", "Name", "Site"],
                                               "owner": "forged"})
    assert r.status_code == 200, r.text
    ws = r.json()
    assert ws["id"] == "ws20" and ws["kind"] == "table" and ws["owner"] == "planner"
    assert ws["filter"] == {"q": "", "where": []} and ws["sort"] == {"col": "", "desc": False}
    assert ws["limit"] == 200 and ws["viz"] == "table" and ws["updated_at"]
    on_disk = json.loads((env / "workbooks.json").read_text(encoding="utf-8"))
    assert any(w["id"] == "ws20" for w in on_disk["worksheets"]), "upsert must auto-save"

    r = planner.post("/api/worksheets", json={"id": "ws20", "name": "改名"})
    assert r.json()["name"] == "改名" and r.json()["source"] == "Part"
    assert r.json()["columns"] == ["id", "Name", "Site"], "fields left out keep their value"

    pv = planner.post("/api/worksheets", json={"name": "我的樞紐", "kind": "pivot",
                                                "pivot": {"measure": "demand", "bucket": "month"}}).json()
    assert pv["kind"] == "pivot" and pv["pivot"]["measure"] == "demand"
    assert pv["pivot"]["only_late"] is False and pv["pivot"]["q"] == ""

    wb = planner.post("/api/workbooks", json={"name": "我的簿", "sheets": ["ws20", pv["id"]]}).json()
    assert wb["kind"] == "workbook" and wb["owner"] == "planner" and wb["shared"] is True
    assert wb["sheets"] == ["ws20", pv["id"]] and wb["created_at"] and wb["updated_at"]
    db = planner.post("/api/workbooks", json={"name": "我的板", "kind": "dashboard",
                                               "tiles": [{"worksheet": "ws20", "w": 99, "h": 0}]}).json()
    assert db["kind"] == "dashboard" and db["tiles"] == [{"worksheet": "ws20", "w": 12, "h": 1}]

    assert planner.delete(f"/api/worksheets/{ws['id']}").json() == {"ok": True}
    out = planner.get("/api/workbooks").json()
    books = {w["id"]: w for w in out["workbooks"]}
    assert books[wb["id"]]["sheets"] == [pv["id"]], "deleting a sheet removes it from workbooks"
    assert books[db["id"]]["tiles"] == [], "...and from dashboard tiles"
    assert "ws20" not in {w["id"] for w in out["worksheets"]}

    assert planner.delete("/api/workbooks/wb1").status_code == 403, "system seed is not the planner's"
    assert planner.delete("/api/workbooks/nope").status_code == 404
    assert admin.delete(f"/api/workbooks/{db['id']}").json() == {"ok": True}
    assert planner.delete(f"/api/workbooks/{wb['id']}").json() == {"ok": True}
    assert planner.delete(f"/api/worksheets/{pv['id']}").json() == {"ok": True}
    r = admin.post("/api/workbooks/save")
    assert r.status_code == 200 and r.json()["saved"] == 43      # 8 books + 35 sheets (§64)


# ------------------------------------------------- hardening (review fixes)

def test_bad_values_are_rejected_before_they_poison_the_scenario(loaded, planner, admin):
    sid = planner.post("/api/scenario", json={"name": "壞值"}).json()["sid"]
    did, _ = first_key(planner, "IndependentDemand")
    pid, _ = first_key(planner, "Part")
    due = cell(planner, "IndependentDemand", did, "DueDate")
    r = planner.post(f"/api/scenario/{sid}/changes", json={"changes": [
        {"table": "IndependentDemand", "key": did, "col": "DueDate", "value": "2026/12/01"},
        {"table": "Part", "key": pid, "col": "SafetyStock", "value": "abc"},
        {"table": "IndependentDemand", "key": did, "col": "Quantity", "value": None},
    ]}).json()
    assert r["applied"] == 0 and [f["i"] for f in r["failed"]] == [0, 1, 2]
    assert "date" in r["failed"][0]["error"] and "number" in r["failed"][1]["error"]
    rec = planner.get(f"/api/scenario/{sid}").json()
    assert rec["delta_cells"] == 0 and rec["changes"] == 0, "nothing may reach the overlay"
    assert cell(planner, "IndependentDemand", did, "DueDate", sid=sid) == due
    r = planner.post(f"/api/scenario/{sid}/change",
                     json={"table": "IndependentDemand", "key": did, "col": "DueDate",
                           "value": "not a date"})
    assert r.status_code == 400 and "date" in r.json()["detail"]

    # the same row still takes a valid change afterwards, and commit works
    new_due = (date.fromisoformat(due) + timedelta(days=7)).isoformat()
    r = planner.post(f"/api/scenario/{sid}/changes", json={"changes": [
        {"table": "IndependentDemand", "key": did, "col": "DueDate", "value": new_due}]}).json()
    assert r["applied"] == 1 and r["failed"] == []
    assert cell(planner, "IndependentDemand", did, "DueDate", sid=sid) == new_due
    assert planner.post(f"/api/scenario/{sid}/commit").status_code == 200
    assert cell(admin, "IndependentDemand", did, "DueDate") == new_due
    # put the base back for the tests that follow (admin may edit s0)
    r = admin.post("/api/scenario/s0/change",
                   json={"table": "IndependentDemand", "key": did, "col": "DueDate", "value": due})
    assert r.status_code == 200 and r.json()["after"] == due
    planner.delete(f"/api/scenario/{sid}")


def test_cell_edits_follow_the_owner_rule(loaded, planner, admin):
    pid, _ = first_key(planner, "Part")
    ss = cell(planner, "Part", pid, "SafetyStock")
    one = {"table": "Part", "key": pid, "col": "SafetyStock", "value": ss}
    r = planner.post("/api/scenario/s0/change", json=one)
    assert r.status_code == 400 and r.json() == {"detail": "Base data cannot be edited directly; branch a scenario first"}
    theirs = admin.post("/api/scenario", json={"name": "admin 的"}).json()["sid"]
    r = planner.post(f"/api/scenario/{theirs}/change", json=one)
    assert r.status_code == 403 and r.json() == {"detail": "Only the scenario owner or an administrator can change this scenario; branch your own copy"}
    r = planner.post(f"/api/scenario/{theirs}/changes", json={"changes": [one]})
    assert r.status_code == 403 and r.json() == {"detail": "Only the scenario owner or an administrator can change this scenario; branch your own copy"}
    assert admin.get(f"/api/scenario/{theirs}").json()["changes"] == 0
    assert admin.post(f"/api/scenario/{theirs}/change", json=one).status_code == 200
    assert admin.post("/api/scenario/s0/change", json=one).status_code == 200, "admin keeps s0 (PoC)"
    admin.delete(f"/api/scenario/{theirs}")


def test_customer_demand_is_gated_logged_and_audited(loaded, planner, admin):
    key, _ = first_key(planner, "ProductToEDPart")
    product = cell(planner, "ProductToEDPart", key, "Product")
    body = {"customer": "測試客戶", "product": product, "month": "2026-12", "qty": 123.0}
    r = planner.post("/api/scenario/s0/customer-demand", json=body)
    assert r.status_code == 400 and r.json()["detail"] == "Base data cannot be edited directly; branch a scenario first"
    theirs = admin.post("/api/scenario", json={"name": "admin 的"}).json()["sid"]
    assert planner.post(f"/api/scenario/{theirs}/customer-demand", json=body).status_code == 403
    mine = planner.post("/api/scenario", json={"name": "我的"}).json()["sid"]
    r = planner.post(f"/api/scenario/{mine}/customer-demand", json=body)
    assert r.status_code == 200, r.text
    added = r.json()["added"]
    log = planner.get(f"/api/scenario/{mine}/changes").json()["changes"]
    assert log and log[0]["table"] == "ForecastDetail" and log[0]["key"] == added["id"]
    assert log[0]["user"] == "planner" and log[0]["after"] == 123.0
    assert planner.get(f"/api/scenario/{mine}").json()["changes"] == 1
    ev = admin.get("/api/admin/audit", params={"limit": 5}).json()["events"]
    assert any(e["kind"] == "change" and e.get("sid") == mine and "customer demand" in e["detail"] for e in ev)
    planner.delete(f"/api/scenario/{mine}")
    admin.delete(f"/api/scenario/{theirs}")


def test_workbook_and_worksheet_updates_need_owner_or_admin(loaded, planner, admin):
    r = planner.post("/api/workbooks", json={"id": "wb1", "name": "改掉種子"})
    assert r.status_code == 403 and r.json() == {"detail": "Only the owner or an administrator can change this item; save a copy of your own"}
    r = planner.post("/api/worksheets", json={"id": "ws1", "name": "改掉種子"})
    assert r.status_code == 403
    books = {w["id"]: w for w in planner.get("/api/workbooks").json()["workbooks"]}
    assert books["wb1"]["name"] == "Supply & Demand Overview" and books["wb1"]["owner"] == "system"
    r = admin.post("/api/workbooks", json={"id": "wb1", "description": "admin 可以改"})
    assert r.status_code == 200 and r.json()["description"] == "admin 可以改"
    assert r.json()["owner"] == "system" and r.json()["name"] == "Supply & Demand Overview"
    assert admin.post("/api/worksheets", json={"id": "ws1", "name": "Time-Phased Plan"}).status_code == 200

    theirs = admin.post("/api/worksheets", json={"name": "admin 的表", "source": "Part"}).json()
    assert planner.post("/api/worksheets", json={"id": theirs["id"], "name": "偷改"}).status_code == 403
    mine = planner.post("/api/worksheets", json={"name": "我的表", "source": "Part",
                                                  "evil": "dropped", "created_at": "nope"}).json()
    assert "evil" not in mine and "created_at" not in mine, "worksheet fields are whitelisted"
    assert set(mine) == {"id", "kind", "name", "owner", "updated_at", "source", "viz",
                         "columns", "filter", "sort", "limit", "joins"}
    assert planner.post("/api/worksheets", json={"id": mine["id"], "name": "自己改"}).status_code == 200
    assert admin.post("/api/worksheets", json={"id": mine["id"], "viz": "bar"}).json()["viz"] == "bar"
    planner.delete(f"/api/worksheets/{mine['id']}")
    admin.delete(f"/api/worksheets/{theirs['id']}")


def test_unreadable_workbooks_file_is_never_overwritten(env, admin):
    d = env / "wb6"
    d.mkdir()
    f = d / "workbooks.json"
    mp = pytest.MonkeyPatch()
    mp.setattr(appmod, "WORKBOOK_FILE", f)

    def fresh():
        mp.setattr(appmod, "WB", {"workbooks": {}, "worksheets": {}})
        mp.setattr(appmod, "_wb_seq", {"wb": 0, "ws": 0})
        mp.setattr(appmod, "_wb_state", {"ready": False})

    try:
        # a BOM-prefixed (Notepad) file with a user's workbook loads, no seeding
        user = {"saved_at": "x", "workbooks": [{"id": "wb9", "kind": "workbook", "name": "我的",
                                                 "owner": "planner", "sheets": []}],
                "worksheets": []}
        f.write_bytes(b"\xef\xbb\xbf" + json.dumps(user, ensure_ascii=False).encode("utf-8"))
        fresh()
        out = admin.get("/api/workbooks").json()
        assert [w["id"] for w in out["workbooks"]] == ["wb9"] and out["worksheets"] == []
        assert out["workbooks"][0]["name"] == "我的"

        # a truncated file is served as an empty set and left exactly as it was
        bad = b'{"saved_at": "x", "workbooks": [{"id": "wb9", "name": "half'
        f.write_bytes(bad)
        fresh()
        assert admin.get("/api/workbooks").json() == {"workbooks": [], "worksheets": []}
        assert f.read_bytes() == bad
        assert admin.get("/api/admin/engine").json()["workbooks_file"].get("error")

        # the first save moves the unreadable file aside instead of clobbering it
        r = admin.post("/api/worksheets", json={"name": "新表", "source": "Part"})
        assert r.status_code == 200
        saved = json.loads(f.read_text(encoding="utf-8"))
        assert [w["name"] for w in saved["worksheets"]] == ["新表"]
        backups = list(d.glob("workbooks.json.bad-*"))
        assert len(backups) == 1 and backups[0].read_bytes() == bad
        assert not list(d.glob("*.tmp"))
    finally:
        mp.undo()


# ---------------------------------------------------------------- §39 admin

def test_admin_engine_and_audit(loaded, admin):
    e = admin.get("/api/admin/engine").json()
    assert {"loaded", "preset", "presets", "counts", "today", "nodes", "base_mem_mb",
            "load_ms", "full_ms", "graph", "scenarios", "control", "workbooks_file"} <= set(e)
    assert e["loaded"] and e["preset"] == "small" and e["nodes"] > 0
    assert all(SCEN_KEYS <= set(s) for s in e["scenarios"])
    assert e["control"]["exists"] is True and e["workbooks_file"]["exists"] is True
    assert e["workbooks_file"]["saved_at"]

    ev = admin.get("/api/admin/audit").json()["events"]
    assert ev and ev[0]["ts"] >= ev[-1]["ts"], "newest first"
    kinds = {x["kind"] for x in ev}
    assert {"login", "load", "branch", "change", "commit", "discard", "control"} <= kinds
    assert all({"ts", "user", "kind", "detail"} <= set(x) for x in ev)
    assert any(x.get("sid") for x in ev if x["kind"] == "branch")
    assert len(admin.get("/api/admin/audit", params={"limit": 3}).json()["events"]) == 3


def test_users_crud(admin, env):
    us = admin.get("/api/users").json()["users"]
    assert {u["username"] for u in us} == {"admin", "planner", "am", "buod"}
    assert all(set(u) == {"username", "name", "role", "created_at"} for u in us)

    r = admin.post("/api/users", json={"username": "bob", "name": "Bob", "role": "planner",
                                       "password": "bob123"})
    assert r.status_code == 200 and r.json()["username"] == "bob" and r.json()["role"] == "planner"
    assert admin.post("/api/users", json={"username": "bob", "name": "Bob", "role": "planner",
                                          "password": "x"}).status_code == 400
    assert admin.post("/api/users", json={"username": "eve", "role": "root",
                                          "password": "x"}).status_code == 400
    assert admin.post("/api/users", json={"username": "eve", "role": "planner",
                                          "password": ""}).status_code == 400

    bob = TestClient(appmod.app)
    login(bob, "bob", "bob123")
    assert bob.get("/api/users").status_code == 403
    assert admin.post("/api/users/bob/password", json={"new": "bob456"}).json() == {"ok": True}
    assert admin.post("/api/users/ghost/password", json={"new": "x"}).status_code == 404
    assert TestClient(appmod.app).post("/api/login", json={"username": "bob", "password": "bob123"}).status_code == 401
    login(TestClient(appmod.app), "bob", "bob456")

    r = admin.delete("/api/users/admin")
    assert r.status_code == 400 and r.json()["detail"] == "You cannot delete your own account"
    assert admin.delete("/api/users/ghost").status_code == 404

    # a second admin may remove the first (two → one); the survivor cannot remove itself
    admin.post("/api/users", json={"username": "admin2", "name": "A2", "role": "admin",
                                   "password": "a2"})
    a2 = TestClient(appmod.app)
    login(a2, "admin2", "a2")
    assert a2.delete("/api/users/admin").json() == {"ok": True}
    assert admin.get("/api/me").status_code == 401, "a deleted user's token stops working"
    assert len(auth.admins()) == 1
    assert a2.delete("/api/users/admin2").json()["detail"] == "You cannot delete your own account"
    assert a2.delete("/api/users/bob").json() == {"ok": True}
    assert bob.get("/api/me").status_code == 401
    kinds = [x["kind"] for x in a2.get("/api/admin/audit").json()["events"]]
    assert kinds.count("user") >= 5
    # everything this module persisted went to the temp dir, never to data/
    for p in (auth.USERS_FILE, auth.SECRET_FILE, appmod.WORKBOOK_FILE, appmod.CONTROL_FILE):
        assert str(p).startswith(str(env)), p


# ------------------------------------------------- §63.6 review: wave-2 numeric columns

def test_wave_2_numeric_columns_are_rejected_like_the_wave_1_ones(loaded, planner):
    """The §62.7 finite-number rule extended to the wave-2 input columns:
    ConstraintAvailable.Rate, SourceConstraint.ConstraintFactor /
    FixedConstraintFactor, AlternatePart.Sequence (a whole number 0..999) and
    BillOfMaterial.Target (a number knob) reject junk with 400 before it
    reaches the overlay or the change log, and still take a valid value."""
    sid = planner.post("/api/scenario", json={"name": "wave-2 junk"}).json()["sid"]
    ca, _ = first_key(planner, "ConstraintAvailable")
    scn, _ = first_key(planner, "SourceConstraint")
    ap, _ = first_key(planner, "AlternatePart")
    bom, _ = first_key(planner, "BillOfMaterial")
    bad = [("ConstraintAvailable", ca, "Rate", "abc"), ("ConstraintAvailable", ca, "Rate", True),
           ("SourceConstraint", scn, "ConstraintFactor", "abc"),
           ("SourceConstraint", scn, "FixedConstraintFactor", "abc"),
           ("AlternatePart", ap, "Sequence", "abc"), ("AlternatePart", ap, "Sequence", 2.5),
           ("BillOfMaterial", bom, "Target", "x")]
    before = {(t, k, c): cell(planner, t, k, c, sid=sid) for t, k, c, _v in bad}
    r = planner.post(f"/api/scenario/{sid}/changes", json={"changes": [
        {"table": t, "key": k, "col": c, "value": v} for t, k, c, v in bad]}).json()
    assert r["applied"] == 0 and [f["i"] for f in r["failed"]] == list(range(len(bad)))
    assert all("number" in f["error"] for f in r["failed"]), [f["error"] for f in r["failed"]]
    rec = planner.get(f"/api/scenario/{sid}").json()
    assert rec["delta_cells"] == 0 and rec["changes"] == 0, "nothing may reach the overlay"
    for (t, k, c), v in before.items():
        assert cell(planner, t, k, c, sid=sid) == v, (t, k, c)
    r = planner.post(f"/api/scenario/{sid}/change",
                     json={"table": "AlternatePart", "key": ap, "col": "Sequence", "value": "abc"})
    assert r.status_code == 400 and "number" in r.json()["detail"]
    r = planner.post(f"/api/scenario/{sid}/changes", json={"changes": [
        {"table": "ConstraintAvailable", "key": ca, "col": "Rate", "value": "80"},
        {"table": "SourceConstraint", "key": scn, "col": "ConstraintFactor", "value": 1.5},
        {"table": "AlternatePart", "key": ap, "col": "Sequence", "value": 3.0},
        {"table": "BillOfMaterial", "key": bom, "col": "Target", "value": "25"}]}).json()
    assert r["applied"] == 4 and r["failed"] == []
    assert cell(planner, "ConstraintAvailable", ca, "Rate", sid=sid) == 80.0
    assert cell(planner, "SourceConstraint", scn, "ConstraintFactor", sid=sid) == 1.5
    assert cell(planner, "AlternatePart", ap, "Sequence", sid=sid) == 3
    assert cell(planner, "BillOfMaterial", bom, "Target", sid=sid) == 25.0
    assert planner.get(f"/api/scenario/{sid}").json()["changes"] == 4
    planner.delete(f"/api/scenario/{sid}")
