# -*- coding: utf-8 -*-
"""Build the MLS showcase (CONTRACTS.md section 76.2) on a running server.

Every row is a mockup (MD-* parts on site MD1); nothing touches the base:
the rows go into a scenario through POST /api/scenario/{sid}/rows and every
step is a child scenario that changes one setting, so the steps can be
compared side by side.

    .venv\\Scripts\\python tools\\mls_demo.py --url http://127.0.0.1:8030 --out demo.json

The login comes from DBSIM_USER / DBSIM_PASS (an admin: the steps edit
control tables). ``run(client, today)`` also takes a FastAPI TestClient.
"""
import argparse
import json
import os
import sys
from datetime import date, timedelta

SITE = "MD1"
PREFIX = "MLS展示"
NODES = ["MD-A", "MD-B", "MD-B1", "MD-B2", "MD-C", "MD-CALT", "MD-E", "MD-H"]


def _d(today, days):
    return (date.fromisoformat(today) + timedelta(days=days)).isoformat()


def _part(name, typ, mls="MDSearch"):
    return {"table": "Part", "row": {
        "id": f"{name}@{SITE}", "Name": name, "Site": SITE, "Description": f"MLS demo {name}", "Type": typ,
        "UnitOfMeasure": "EA", "ProductFamily": "MLSDEMO", "SafetyStock": 0.0, "SafetyStockPolicy": "Default",
        "MultiLevelSearchRule": mls, "ExcessFence": 0, "MinimumShelfLife": 0, "SupplyShareFence": 0}}


def _src(sid, name, prio, lead, sec=0, pre=0, eff_in=None, policy="LotForLot", fence=0):
    return {"table": "PartSource", "row": {
        "id": sid, "PartName": name, "Site": SITE, "SupplierId": sid, "SourceId": sid, "Type": "Buy",
        "Priority": prio, "FixedLeadTime": lead, "DockToStockLeadTime": 0, "MinimumQty": 0.0,
        "MultipleQty": 0.0, "Yield": 1.0, "OrderPolicy": policy, "MaximumQty": 0, "PlanningTimeFence": fence,
        "KanbanBinQty": 0, "KanbanBins": 0, "SecondaryPriority": sec, "MLSPreTargetSequence": pre,
        "EffectiveInDate": eff_in}}


def _dem(did, name, qty, due, otype="MDOrder"):
    return {"table": "IndependentDemand", "row": {
        "id": did, "Id": did, "Line": "1", "Site": SITE, "PartName": name, "Customer": "MDCUST",
        "OrderType": otype, "OrderPriority": 1, "DueDate": due, "RequestDate": due, "Quantity": float(qty),
        "Status": "Open"}}


def _bom(bid, asm, comp):
    return {"table": "BillOfMaterial", "row": {
        "id": bid, "AssemblyName": asm, "AssemblySiteValue": SITE, "ComponentName": comp,
        "ComponentSiteValue": SITE, "QuantityPer": 1.0, "Scrap": 0.0, "Type": "Normal", "OptionRatio": 100.0}}


def rows(today):
    """The demo network, dated from ``today``."""
    out = [
        # control rows of their own, so no real part is touched by a step
        {"table": "MultiLevelSearchRule", "row": {"id": "MDSearch", "value": "MDSearch",
                                                  "description": "MLS demo"}},
        {"table": "DemandType", "row": {"id": "MDOrder", "value": "MDOrder", "description": "MLS demo"}},
        {"table": "DemandType", "row": {"id": "MDPartial", "value": "MDPartial", "description": "MLS demo"}},
        {"table": "OrderPolicy", "row": {"id": "MDFrz", "value": "MDFrz", "order_generation_rule": "AfterPTF",
                                         "description": "MLS demo (frozen fence)"}},
    ]
    for name, typ in (("MD-A", "Buy"), ("MD-B", "Make"), ("MD-B1", "Make"), ("MD-B2", "Buy"),
                      ("MD-C", "Buy"), ("MD-CALT", "Buy"), ("MD-E", "Buy"), ("MD-H", "Buy")):
        out.append(_part(name, typ, mls="MDSearch" if name != "MD-CALT" else "Default"))
    out += [
        # A: one late demand, four alternate sources to rank
        _src("MD-A-S1", "MD-A", 1, 60),
        _src("MD-A-S2", "MD-A", 2, 50, sec=1),
        _src("MD-A-S3", "MD-A", 2, 10, sec=5),
        _src("MD-A-S4", "MD-A", 3, 2),
        _src("MD-A-S5", "MD-A", 2, 3, sec=0, eff_in=_d(today, 44)),
        _dem("MD-DA", "MD-A", 100, _d(today, 39)),
        # B: a three-level chain B <- B1 <- B2, each with a faster second source
        # (every level is late: B 10, B1 20, B2 35; each fix leaves the next worst)
        _src("MD-B-S1", "MD-B", 1, 50), _src("MD-B-S2", "MD-B", 2, 35),
        _src("MD-B1-S1", "MD-B1", 1, 20), _src("MD-B1-S2", "MD-B1", 2, 4),
        _src("MD-B2-S1", "MD-B2", 1, 35), _src("MD-B2-S2", "MD-B2", 2, 5),
        _bom("MD-BOM-B-B1", "MD-B", "MD-B1"), _bom("MD-BOM-B1-B2", "MD-B1", "MD-B2"),
        _dem("MD-DB", "MD-B", 100, _d(today, 40)),
        # C: no faster source, but an alternate part with 200 on hand
        _src("MD-C-S1", "MD-C", 1, 60), _src("MD-CALT-S1", "MD-CALT", 1, 0),
        {"table": "AlternatePart", "row": {"id": "MD-ALT-C", "PrimaryPartName": "MD-C", "PrimaryPartSite": SITE,
                                           "SubstitutePartName": "MD-CALT", "SubstitutePartSite": SITE,
                                           "Sequence": 1, "Type": "ALT"}},
        {"table": "OnHand", "row": {"id": "MD-OH-CALT", "PartName": "MD-CALT", "Site": SITE, "Type": "Available",
                                    "Location": "MAIN", "Quantity": 200.0}},
        _dem("MD-DC", "MD-C", 100, _d(today, 30)),
        # E: lead 1 but a 60-day frozen fence
        _src("MD-E-S1", "MD-E", 1, 1, policy="MDFrz", fence=60),
        _dem("MD-DE", "MD-E", 100, _d(today, 30)),
        # H: lead 90, nothing helps; its own demand type for partial planning
        _src("MD-H-S1", "MD-H", 1, 90),
        _dem("MD-DH", "MD-H", 100, _d(today, 30), otype="MDPartial"),
    ]
    return out


def rows_bop(today):
    """Section 76.2 step 10: one semiconductor-shaped chain where BOP stages
    (WF -> CP -> AS -> FT, one part per stage) and BOM components consumed at
    AS (substrate, memory) sit in the same pegged chain, each with one remedy."""
    def stage(name, typ, ss):
        r = _part(name, typ)
        r["row"]["ServiceStage"] = ss
        return r

    return [
        stage("MD-S-FT", "Make", "FT"), stage("MD-S-AS", "Make", "AS"), stage("MD-S-CP", "Make", "CP"),
        stage("MD-S-WF", "Make", "WF"), stage("MD-S-SUB", "Buy", ""), stage("MD-S-MEM", "Buy", ""),
        _part("MD-S-MEM2", "Buy", mls="Default"),
        # BOP chain FT <- AS <- CP <- WF (qty 1 per stage), components consumed at AS
        _bom("MD-BOM-S-FT", "MD-S-FT", "MD-S-AS"), _bom("MD-BOM-S-AS", "MD-S-AS", "MD-S-CP"),
        _bom("MD-BOM-S-CP", "MD-S-CP", "MD-S-WF"), _bom("MD-BOM-S-SUB", "MD-S-AS", "MD-S-SUB"),
        _bom("MD-BOM-S-MEM", "MD-S-AS", "MD-S-MEM"),
        _src("MD-S-FT-S1", "MD-S-FT", 1, 7),
        _src("MD-S-AS-S1", "MD-S-AS", 1, 20),
        # CP: short cycle time but a 60-day frozen fence -> release early
        _src("MD-S-CP-S1", "MD-S-CP", 1, 10, policy="MDFrz", fence=60),
        # WF: a second fab with a shorter cycle time -> alternate source
        _src("MD-S-WF-S1", "MD-S-WF", 1, 45), _src("MD-S-WF-S2", "MD-S-WF", 2, 28),
        # substrate: a second supplier -> alternate source
        _src("MD-S-SUB-S1", "MD-S-SUB", 1, 45), _src("MD-S-SUB-S2", "MD-S-SUB", 2, 20),
        # memory: no faster supplier, but a substitute part on hand -> substitute
        _src("MD-S-MEM-S1", "MD-S-MEM", 1, 40), _src("MD-S-MEM2-S1", "MD-S-MEM2", 1, 0),
        {"table": "AlternatePart", "row": {"id": "MD-ALT-S-MEM", "PrimaryPartName": "MD-S-MEM",
                                           "PrimaryPartSite": SITE, "SubstitutePartName": "MD-S-MEM2",
                                           "SubstitutePartSite": SITE, "Sequence": 1, "Type": "ALT"}},
        {"table": "OnHand", "row": {"id": "MD-OH-S-MEM2", "PartName": "MD-S-MEM2", "Site": SITE,
                                    "Type": "Available", "Location": "MAIN", "Quantity": 300.0}},
        _dem("MD-DS", "MD-S-FT", 100, _d(today, 60)),
    ]


EXTRA_ROWS = {"s10": rows_bop}
BOP_NODES = ["MD-S-FT", "MD-S-AS", "MD-S-CP", "MD-S-WF", "MD-S-SUB", "MD-S-MEM", "MD-S-MEM2"]

# (key, parent key, name, [(table, row key, column, value)])
STEPS = [
    ("s0", None, "0 資料（MLS 關）", []),
    ("s1", "s0", "1 開啟 MLS", [("MultiLevelSearchRule", "MDSearch", "processing_rule", "Use")]),
    ("s2", "s1", "2 來源上限 1", [("GlobalSetting", "default", "mls_part_source_limit", 1)]),
    ("s3", "s1", "3 有效日規則 AvailableDate",
     [("MultiLevelSearchRule", "MDSearch", "source_effectivity_rule", "AvailableDate")]),
    ("s4", "s1", "4 不看未來供給", [("MultiLevelSearchRule", "MDSearch", "future_availability", "Ignore")]),
    ("s5", "s1", "5 搜尋深度 3", [("GlobalSetting", "default", "mls_depth", 3)]),
    ("s6", "s1", "6 部分規劃", [("DemandType", "MDPartial", "planning_rule", "Partial")]),
    ("s7", "s6", "7 容忍 70 天", [("GlobalSetting", "default", "mls_lateness_tolerance", 70)]),
    ("s8", "s1", "8 記錄試算", [("MultiLevelSearchRule", "MDSearch", "logging_rule", "UnsatisfiedDemand")]),
    ("s9", "s1", "9 全域關閉", [("GlobalSetting", "default", "multi_level_search_rule", "Ignore")]),
    ("s10", "s1", "10 BOM×BOP 一條鏈", [("GlobalSetting", "default", "mls_depth", 5),
                                      ("MultiLevelSearchRule", "MDSearch", "logging_rule", "UnsatisfiedDemand")]),
]


def _ok(r):
    if r.status_code != 200:
        raise RuntimeError(f"{r.request.method} {r.request.url}: {r.status_code} {r.text[:300]}")
    return r.json()


def _table(c, name, sid, q="MD-"):
    t = _ok(c.get(f"/api/table/{name}", params={"sid": sid, "q": q, "limit": 500}))
    return [dict(zip(t["columns"], row)) for row in t["rows"]]


def snapshot(c, sid, nodes=None):
    """What a step changed: the MLS rows, every MD node's planned orders, unmet."""
    out = {"mls": _table(c, "MlsDecision", sid), "activity": _table(c, "MLSActivity", sid), "nodes": {}}
    for n in nodes or NODES:
        nd = _ok(c.get(f"/api/scenario/{sid}/node", params={"node": f"{n}@{SITE}"}))
        out["nodes"][n] = {
            "planned": [{k: p.get(k) for k in ("receipt_date", "release_date", "need_date", "qty", "late_days",
                                               "peg", "exception", "source")} for p in nd["planned"]],
            "unmet": nd.get("unmet", 0.0),
            "demands": [{k: e.get(k) for k in ("date", "kind", "qty", "ref")} for e in nd["events"]
                        if e.get("kind") in ("demand", "unmet")]}
    return out


def run_step(c, today, key, parent_sid, note="MLS 展示（mockup 資料，可刪）"):
    """One step of STEPS as a new child of ``parent_sid`` (e.g. to add step 10
    to a showcase built before it existed)."""
    _key, _parent, name, edits = next(s for s in STEPS if s[0] == key)
    sid = _ok(c.post("/api/scenario", json={"name": f"{PREFIX} {name}", "parent": parent_sid,
                                            "description": note}))["sid"]
    if key in EXTRA_ROWS:
        _ok(c.post(f"/api/scenario/{sid}/rows", json={"rows": EXTRA_ROWS[key](today)}))
    for table, rk, col, val in edits:
        _ok(c.post(f"/api/table/{table}/cell", json={"sid": sid, "key": rk, "col": col, "value": val}))
    nodes = NODES + (BOP_NODES if key in EXTRA_ROWS else [])
    return {"key": key, "sid": sid, "name": name, "parent": parent_sid, "edits": edits,
            "snap": snapshot(c, sid, nodes)}


def run(c, today, note="MLS 展示（mockup 資料，可刪）"):
    sids, result = {}, {"today": today, "steps": []}
    for key, parent, name, edits in STEPS:
        if key in EXTRA_ROWS:
            step = run_step(c, today, key, sids[parent], note)
            sids[key] = step["sid"]
            result["steps"].append(step)
            continue
        sc = _ok(c.post("/api/scenario", json={"name": f"{PREFIX} {name}", "parent": sids.get(parent, "s0"),
                                                "description": note}))
        sid = sc["sid"]
        sids[key] = sid
        if key == "s0":
            _ok(c.post(f"/api/scenario/{sid}/rows", json={"rows": rows(today)}))
        for table, rk, col, val in edits:
            _ok(c.post(f"/api/table/{table}/cell", json={"sid": sid, "key": rk, "col": col, "value": val}))
        result["steps"].append({"key": key, "sid": sid, "name": name, "parent": sids.get(parent),
                                "edits": edits, "snap": snapshot(c, sid)})
    return result


def main(argv=None):
    import httpx

    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8030")
    ap.add_argument("--out", default="mls_demo.json")
    a = ap.parse_args(argv)
    c = httpx.Client(base_url=a.url, timeout=600)
    _ok(c.post("/api/login", json={"username": os.environ.get("DBSIM_USER", "admin"),
                                   "password": os.environ["DBSIM_PASS"]}))
    today = _ok(c.get("/api/state")).get("today")
    res = run(c, today)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    for s in res["steps"]:
        print(s["sid"], s["name"], len(s["snap"]["mls"]), "MLS rows")


if __name__ == "__main__":
    sys.exit(main())
