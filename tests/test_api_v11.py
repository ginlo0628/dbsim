# -*- coding: utf-8 -*-
"""v11 API acceptance (CONTRACTS.md §53): English by default, Traditional
Chinese with Accept-Language: zh-TW; bilingual labels; English seeds and the
one-time rename of pre-v11 Chinese seed names; English audit details.

Reuses the fixtures of tests/test_api_v7.py.
"""
import json
import os
import re
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ["DELTASIM_AUTOLOAD"] = "0"

import app as appmod  # noqa: E402
import auth  # noqa: E402
import i18n  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from tests.test_api_v7 import (  # noqa: E402,F401
    admin, anon, cell, env, first_key, loaded, login, planner)
from tests.test_api_v8 import _v7_file  # noqa: E402

ZH = {"Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8"}
CJK = re.compile(r"[　-〿一-鿿＀-￯]")


def has_cjk(obj, skip=()):
    """True when any string value (outside `skip` keys) contains CJK text."""
    if isinstance(obj, dict):
        return any(has_cjk(v, skip) for k, v in obj.items() if k not in skip)
    if isinstance(obj, list):
        return any(has_cjk(v, skip) for v in obj)
    return isinstance(obj, str) and bool(CJK.search(obj))


# ------------------------------------------------------------ language switch

def test_catalogue_is_complete_and_bilingual():
    assert len(i18n.MSG) >= 90
    for key, entry in i18n.MSG.items():
        assert set(entry) == {"en", "zh"} and entry["en"] and entry["zh"], key
        assert not CJK.search(entry["en"]), key
    assert i18n.msg("auth.not_logged_in") == "Not signed in"
    assert i18n.msg("auth.not_logged_in", _lang="zh") == "未登入"
    assert i18n.msg("zh-TW", "auth.admin_required") == "需要管理員權限"
    assert i18n.msg("data.no_column", table="Part", col="X") == "Part has no column X"
    assert i18n.msg("no.such.key") == "no.such.key"
    assert i18n.lang_from_header("zh-TW,zh;q=0.9") == "zh" and i18n.lang_from_header("en-US") == "en"
    assert i18n.lang_from_header("") == "en" and i18n.lang_from_header(None) == "en"


def test_default_is_english_and_zh_tw_switches(loaded, anon, planner, admin):
    assert anon.get("/api/state").json() == {"detail": "Not signed in"}
    assert anon.get("/api/state", headers=ZH).json() == {"detail": "未登入"}
    assert anon.post("/api/login", json={"username": "admin", "password": "x"}).json() == \
        {"detail": "Incorrect username or password"}
    assert anon.post("/api/login", json={"username": "admin", "password": "x"}, headers=ZH).json() == \
        {"detail": "帳號或密碼錯誤"}
    assert planner.post("/api/load", json={"preset": "small"}).json() == \
        {"detail": "Administrator permission required"}
    assert planner.post("/api/load", json={"preset": "small"}, headers=ZH).json() == \
        {"detail": "需要管理員權限"}

    pid, _ = first_key(planner, "Part")
    one = {"table": "Part", "key": pid, "col": "SafetyStock", "value": 1}
    assert planner.post("/api/scenario/s0/change", json=one).json() == \
        {"detail": "Base data cannot be edited directly; branch a scenario first"}
    assert planner.post("/api/scenario/s0/change", json=one, headers=ZH).json() == \
        {"detail": "基準資料不可直接修改，請先開分支"}
    sid = planner.post("/api/scenario", json={"name": "lang"}).json()["sid"]
    bad = planner.post(f"/api/scenario/{sid}/changes", json={"changes": [
        {"table": "Part", "key": pid, "col": "SafetyStock", "value": "abc"},
        {"table": "IndependentDemand", "key": first_key(planner, "IndependentDemand")[0],
         "col": "DueDate", "value": "2026/12/01"}]}).json()["failed"]
    assert bad[0]["error"] == "SafetyStock must be a number (got 'abc')"
    assert bad[1]["error"] == "DueDate must be a date in YYYY-MM-DD format (got '2026/12/01')"
    bad_zh = planner.post(f"/api/scenario/{sid}/changes", json={"changes": [
        {"table": "Part", "key": pid, "col": "SafetyStock", "value": "abc"}]}, headers=ZH).json()["failed"]
    assert bad_zh[0]["error"] == "SafetyStock 必須是數字，收到 'abc'"
    # validation inside helpers that have no request still answers in the caller's language
    j = {"source": "Part", "limit": 1, "joins": [{"table": "PartSource", "on": [["Name", "Nope"]]}]}
    assert planner.post("/api/worksheet/run", json={"sid": "s0", "worksheet": j}).json()["detail"] == \
        '"PartSource" has no column Nope'
    assert planner.post("/api/worksheet/run", json={"sid": "s0", "worksheet": j}, headers=ZH).json()["detail"] == \
        "「PartSource」沒有欄位 Nope"
    assert planner.get("/api/scenario/s0/network", params={"part": "NOPE"}).json()["detail"] == "Part NOPE not found"
    assert planner.get("/api/scenario/s0/bom", params={"part": "NOPE"}, headers=ZH).json()["detail"] == "料號 NOPE 不存在"
    r = admin.delete("/api/users/admin")
    assert r.json() == {"detail": "You cannot delete your own account"}
    assert admin.delete("/api/users/admin", headers=ZH).json() == {"detail": "不可刪除自己"}
    # the base scenario's seeded description is English
    s0 = admin.get("/api/scenario/s0").json()
    assert s0["description"] == "Enterprise data (baseline)" and s0["name"] == "Enterprise Data"
    planner.delete(f"/api/scenario/{sid}")


def test_crosstab_all_key_follows_language(loaded, planner):
    ws = {"source": "IndependentDemand",
          "crosstab": {"rows": ["Site"], "cols": [], "values": [{"col": "Quantity", "agg": "sum"}]}}
    en = planner.post("/api/worksheet/crosstab", json={"sid": "s0", "worksheet": ws}).json()
    zh = planner.post("/api/worksheet/crosstab", json={"sid": "s0", "worksheet": ws}, headers=ZH).json()
    assert en["cols"] == ["(All)"] and zh["cols"] == ["（全部）"]
    assert en["values"] == [{"col": "Quantity", "agg": "sum", "label": {"en": "Quantity sum", "zh": "Quantity 加總"}}]
    assert zh["values"] == en["values"], "labels are bilingual objects whatever the header"


# --------------------------------------------------------------- labels

def test_tables_labels_are_bilingual(loaded, planner):
    t = planner.get("/api/tables").json()
    by = {x["name"]: x for x in t["tables"]}
    expected = {"Part": "Parts", "PartSource": "Part Sources", "BillOfMaterial": "Bill of Materials",
                "IndependentDemand": "Independent Demand (Orders)", "ForecastDetail": "Forecast Detail",
                "ScheduledReceipt": "Scheduled Receipts", "OnHand": "On Hand",
                "ProductToEDPart": "Product to ED Part", "Site": "Sites", "Calendar": "Calendars",
                "Customer": "Customers", "PartType": "Part Types", "DemandType": "Demand Types",
                "BOMType": "BOM Types", "PlannedOrder": "Planned Orders", "NodePlan": "Node Plan",
                "CASD": "CASD Ceiling", "Shortage": "Shortages", "DependentDemand": "Dependent Demand"}
    assert set(expected) <= set(by)
    for name, en in expected.items():
        x = by[name]
        assert x["label"] == {"en": en, "zh": x["zh"]}, name
        assert set(x["desc"]) == {"en", "zh"} and x["desc"]["en"] and x["desc"]["zh"], name
        assert not CJK.search(x["desc"]["en"]) and not CJK.search(x["label"]["en"]), name
        assert isinstance(x["zh"], str) and x["desc_zh"] == x["desc"]["zh"], "legacy strings kept"
        assert x["source_en"] and not CJK.search(x["source_en"])
    for k, layer in t["layers"].items():
        assert layer["label"] == {"en": layer["en"], "zh": layer["zh"]}, k
        assert set(layer["desc"]) == {"en", "zh"} and layer["desc_zh"] == layer["desc"]["zh"]
        assert set(layer["persist"]) == {"en", "zh"} and isinstance(layer["persist_zh"], str)
        assert not CJK.search(layer["label"]["en"]) and not CJK.search(layer["desc"]["en"])
    assert t["layers"]["input"]["label"]["en"] == "Input"


def test_column_groups_labels_are_objects(loaded, planner):
    out = planner.post("/api/worksheet/run", json={"sid": "s0", "worksheet": {
        "source": "Part", "limit": 1,
        "joins": [{"table": "PartSource", "on": [["Name", "PartName"], ["Site", "Site"]]}]}}).json()
    assert [g["label"] for g in out["column_groups"]] == [
        {"en": "Parts", "zh": "料號主檔"}, {"en": "Part Sources", "zh": "供應來源"}]


def test_user_facing_payloads_have_no_chinese_in_english_mode(loaded, admin, planner):
    wb = planner.get("/api/workbooks").json()
    assert not has_cjk(wb), "seeded workbooks/worksheets are English"
    part = next(w for w in wb["worksheets"] if w["id"] == "ws_network")["network"]
    assert not has_cjk(planner.get("/api/scenario/s0/network", params=part).json())
    assert not has_cjk(planner.get("/api/scenario/s0/bom", params=part).json())
    assert not has_cjk(planner.get("/api/state").json(), skip=("name",))
    assert not has_cjk(planner.get("/api/scenario/s0/kpis").json())
    assert not has_cjk(admin.get("/api/admin/persistence").json())
    eng = admin.get("/api/admin/engine").json()
    assert not has_cjk(eng, skip=("scenarios",))
    assert not has_cjk(planner.get("/api/tables").json(),
                       skip=("zh", "desc", "desc_zh", "persist", "persist_zh", "source", "note", "label"))


# ---------------------------------------------------------------- seeds

def test_seed_names_are_english(loaded, planner):
    out = planner.get("/api/workbooks").json()
    books = {w["id"]: w for w in out["workbooks"]}
    sheets = {w["id"]: w for w in out["worksheets"]}
    assert [books[i]["name"] for i in ("wb1", "wb2", "wb3", "wb4")] == [
        "Supply & Demand Overview", "Master Data", "Demand Conversion", "Planning Overview"]
    assert books["wb1"]["description"] == "Time-phased plan, actual orders, planned orders and late nodes."
    assert [sheets[f"ws{i}"]["name"] for i in range(1, 20)] == [
        "Time-Phased Plan", "Independent Demand", "Planned Orders", "Shortages", "Parts", "Part Sources",
        "Bill of Materials", "On Hand", "Scheduled Receipts", "Forecast Detail", "CASD Ceiling", "Product Map",
        "Late Orders", "Late Nodes", "Short Nodes", "Over-Ceiling Qty", "Late Nodes by Site",
        "Worst Lateness", "Over-Ceiling by Month"]
    assert [sheets[i]["name"] for i in ("ws_network", "ws_site_month_demand", "ws_part_source", "ws_bom")] == [
        "Supply Network", "Demand by Site and Month", "Parts with Sources", "BOM Viewer"]
    assert [t["title"] for t in books["wb4"]["tiles"]] == [
        "Late Orders", "Late Nodes", "Short Nodes", "Over-Ceiling Qty", "Late Nodes by Site",
        "Worst Lateness", "Over-Ceiling by Month", "Supply Network", "Demand by Site and Month",
        "Balance (CASDP)", "Overloaded constraints"]           # section 64: the overload KPI tile


def test_legacy_chinese_seeds_are_renamed_once(env, loaded, admin):
    d = env / "v11up"
    d.mkdir()
    f = d / "workbooks.json"
    blob = _v7_file()                                   # pre-v11 file: Chinese seed names
    blob["workbooks"][0]["description"] = "時間分段計畫、實際訂單、建議計畫單與遲交節點。"
    blob["workbooks"][3]["tiles"][0]["title"] = "遲交計畫單"
    blob["workbooks"][3]["tiles"][3]["title"] = "超額數量"
    blob["workbooks"][3]["tiles"][4]["title"] = "我自己改的標題"       # user-edited title on a system board
    blob["worksheets"].append({"id": "ws_network", "name": "供應網路", "kind": "network", "owner": "system",
                               "network": {"part": "TM32-X", "site": "F1", "up": 2, "down": 2}})
    blob["workbooks"][0]["sheets"].append("ws_network")
    blob["workbooks"].append({"id": "wb7", "kind": "workbook", "name": "供需總覽", "owner": "planner",
                              "shared": False, "sheets": []})     # a user's own copy keeps its name
    blob["worksheets"][4]["name"] = "我的料號表"                     # system sheet the admin renamed: kept
    f.write_text(json.dumps(blob, ensure_ascii=False), encoding="utf-8")
    mp = pytest.MonkeyPatch()
    mp.setattr(appmod, "WORKBOOK_FILE", f)

    def fresh():
        mp.setattr(appmod, "WB", {"workbooks": {}, "worksheets": {}})
        mp.setattr(appmod, "_wb_seq", {"wb": 0, "ws": 0})
        mp.setattr(appmod, "_wb_state", {"ready": False})

    try:
        fresh()
        out = admin.get("/api/workbooks").json()
        books = {w["id"]: w for w in out["workbooks"]}
        sheets = {w["id"]: w for w in out["worksheets"]}
        assert books["wb1"]["name"] == "Supply & Demand Overview"
        assert books["wb1"]["description"] == "Time-phased plan, actual orders, planned orders and late nodes."
        assert books["wb2"]["name"] == "Master Data" and books["wb4"]["name"] == "Planning Overview"
        assert books["wb7"]["name"] == "供需總覽", "a user's workbook is never renamed"
        assert sheets["ws1"]["name"] == "Time-Phased Plan"
        assert sheets["ws5"]["name"] == "我的料號表", "a seed the admin renamed is left alone"
        assert sheets["ws2"]["name"] == "表2", "non-seed names are not touched"
        assert sheets["ws_network"]["name"] == "Supply Network"
        assert sheets["ws_network"]["network"]["part"] == "TM32-X"
        titles = {t["worksheet"]: t.get("title") for t in books["wb4"]["tiles"]}
        assert titles["ws13"] == "Late Orders" and titles["ws16"] == "Over-Ceiling Qty"
        assert titles["ws17"] == "我自己改的標題"
        assert {"ws_site_month_demand", "ws_part_source", "ws_bom"} <= set(sheets), "v8/v10 seeds still added"
        assert sheets["ws_part_source"]["name"] == "Parts with Sources"
        saved = json.loads(f.read_text(encoding="utf-8"))
        assert {w["id"]: w["name"] for w in saved["workbooks"]}["wb1"] == "Supply & Demand Overview"
        # idempotent
        fresh()
        again = admin.get("/api/workbooks").json()
        assert again["workbooks"] == out["workbooks"] and again["worksheets"] == out["worksheets"]
    finally:
        mp.undo()


def test_user_seed_names(env, admin):
    users = {u["username"]: u for u in admin.get("/api/users").json()["users"]}
    assert users["admin"]["name"] == "Administrator" and users["planner"]["name"] == "Planner"
    # a pre-v11 users.json gets the English names once; a renamed account is kept
    legacy = env / "users_legacy.json"
    rows = json.loads((env / "users.json").read_text(encoding="utf-8"))["users"]
    rows = [dict(u) for u in rows if u["username"] in ("admin", "planner")]
    rows[0]["name"], rows[1]["name"] = "管理員", "規劃人員"
    rows.append({**rows[1], "username": "ann", "name": "規劃人員", "role": "planner"})
    legacy.write_text(json.dumps({"users": rows}, ensure_ascii=False), encoding="utf-8")
    mp = pytest.MonkeyPatch()
    mp.setattr(auth, "USERS_FILE", legacy)
    try:
        loaded_users = {u["username"]: u["name"] for u in auth.load_users()}
        assert loaded_users["admin"] == "Administrator" and loaded_users["planner"] == "Planner"
        assert loaded_users["ann"] == "規劃人員", "only the seeded accounts are renamed"
        on_disk = {u["username"]: u["name"] for u in
                   json.loads(legacy.read_text(encoding="utf-8"))["users"]}
        assert on_disk["admin"] == "Administrator"
    finally:
        mp.undo()


def test_audit_details_are_english(loaded, planner, admin):
    sid = planner.post("/api/scenario", json={"name": "審計"}).json()["sid"]
    pid, _ = first_key(planner, "Part")
    ss = float(cell(planner, "Part", pid, "SafetyStock") or 0)
    planner.post(f"/api/scenario/{sid}/changes", json={"changes": [
        {"table": "Part", "key": pid, "col": "SafetyStock", "value": ss + 1},
        {"table": "Part", "key": pid, "col": "SafetyStock", "value": "x"}]}, headers=ZH)
    planner.post(f"/api/scenario/{sid}/commit", headers=ZH)
    ev = admin.get("/api/admin/audit", params={"sid": sid}).json()["events"]
    details = {e["kind"]: e["detail"] for e in ev}
    assert details["branch"] == f'Branched {sid} "審計" from s0'
    assert details["change"] == "Simulation: 1 applied, 1 failed"
    assert details["commit"].startswith(f'Committed {sid} "審計" into s0: 1 cells')
    assert not any(CJK.search(e["detail"].replace("審計", "")) for e in ev), \
        "audit summaries are stored in English even for a zh-TW client"
    planner.delete(f"/api/scenario/{sid}")
