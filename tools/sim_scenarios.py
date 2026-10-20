"""Section 70: three simulation worlds (shared component, shared resource, WIP
cycle time by expedite class) -- make the plain data sets, seed their what-if
scenarios, and report the numbers the deck quotes.

    python tools/sim_scenarios.py make  [<out root>]        write the 3 folders + control files
    python tools/sim_scenarios.py seed  <preset> [owner]    new generation + what-if scenarios
    python tools/sim_scenarios.py report <preset> [out.json]  KPIs / decisions per scenario

``make`` writes ``<out root>/<name>/tables.xlsx`` (schema-named sheets, read
by data/import_plain.py) and ``data/control.<name>.json`` (the base control
rows the world starts from), and registers the three presets in
data/datasets.local.json. The planning date of every world is 2026-07-23 (the
live server's DELTASIM_TODAY) so the same folders plan identically there.

``seed`` runs against the repo named by DS_ROOT (default: this one) and opens
a NEW persisted generation through app.load_dataset(restore=False); the what-if
scenarios come from data/scenario_seeds.py (section 70.6), which the server
also applies by itself whenever an admin switches to one of these data sets.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from data.scenario_seeds import SEEDS  # noqa: E402
TODAY = "2026-07-23"
SITE = "AP1"
OUT_DEFAULT = Path(r"C:\Users\ginlo\Downloads\SimScenarios")

PRESETS = {
    "sim_share_component": {
        "label": "Sim 1: shared component (two products, one substrate)",
        "label_zh": "模擬 1：共用料（兩個產品共用一顆基板）",
    },
    "sim_share_resource": {
        "label": "Sim 2: shared resource (three products on one CP tester)",
        "label_zh": "模擬 2：共用機台（三個產品共用一台 CP tester）",
    },
    "sim_wip_leadtime": {
        "label": "Sim 3: WIP cycle time by expedite class (normal 10 / hot 7 / super hot 5)",
        "label_zh": "模擬 3：WIP 依急件等級的 cycle time（一般 10／hot 7／super hot 5 天）",
    },
}


def _d(s):
    return _dt.date.fromisoformat(s)


def _plus(s, days):
    return (_d(s) + _dt.timedelta(days=days)).isoformat()


def _mondays(first, n):
    d = _d(first)
    return [(d + _dt.timedelta(days=7 * i)).isoformat() for i in range(n)]


# --------------------------------------------------------------------------- rows
def part(name, typ, uom, desc, **cols):
    row = {"Name": name, "Site": SITE, "Description": desc, "Type": typ, "UnitOfMeasure": uom,
           "ProductFamily": "SIM", "SafetyStock": 0}
    row.update(cols)
    return row


def source(name, typ, lead, supplier=None, **cols):
    row = {"PartName": name, "Site": SITE, "Type": typ, "Priority": 1, "FixedLeadTime": lead,
           "DockToStockLeadTime": 0, "SupplierId": supplier, "Yield": 1.0, "MinimumQty": 0, "MultipleQty": 0}
    row.update(cols)
    return row


def bom(parent, child, qty=1, typ="Normal", ratio=None):
    return {"AssemblyName": parent, "AssemblySiteValue": SITE, "ComponentName": child,
            "ComponentSiteValue": SITE, "QuantityPer": qty, "Scrap": 0, "Type": typ, "OptionRatio": ratio}


def spine(code):
    """CASDP-<code> -> JDP-<code> -> PROD-<code> (Planning rows + the mapping row) so the
    Balance / hierarchical pages have their three tiers."""
    parts = [part(f"CASDP-{code}", "Config", "EA", f"corporate demand plan {code}"),
             part(f"JDP-{code}", "Config", "EA", f"joint demand plan {code}")]
    boms = [bom(f"CASDP-{code}", f"JDP-{code}", 1, "Planning", 100),
            bom(f"JDP-{code}", f"PROD-{code}", 1, "Planning", 100)]
    mapping = [{"TM6": "SIM", "SNP": f"PROD-{code}", "JDP": f"JDP-{code}", "CASDP": f"CASDP-{code}"}]
    return parts, boms, mapping


def order(oid, name, qty, due, customer, prio, otype="Order"):
    return {"Id": oid, "Line": "1", "Site": SITE, "PartName": name, "Customer": customer, "OrderType": otype,
            "OrderPriority": prio, "DueDate": due, "RequestDate": due, "Quantity": qty, "Status": "Open"}


def receipt(rid, name, qty, due, typ="PO", status="Open", start=None, supplier=None):
    return {"Id": rid, "Line": "1", "Site": SITE, "Type": typ, "PartName": name, "Status": status,
            "Supplier": supplier, "StartDate": start or due, "DueDate": due, "Quantity": qty}


def onhand(name, qty):
    return {"PartName": name, "Site": SITE, "Type": "Nettable", "Location": "MAIN", "Quantity": qty}


# --------------------------------------------------------------------------- worlds
def world_share_component():
    """Two end products consume the same substrate; the substrate's supply
    (stock + one PO) covers half of August's demand and a new buy takes 60 days."""
    sheets = {k: [] for k in ("Part", "PartSource", "BillOfMaterial", "SNPtoJDPtoCASDP", "IndependentDemand",
                              "ScheduledReceipt", "OnHand", "Allotment")}
    for code in ("A", "B"):
        p, b, m = spine(code)
        sheets["Part"] += p
        sheets["BillOfMaterial"] += b
        sheets["SNPtoJDPtoCASDP"] += m
        sheets["Part"].append(part(f"PROD-{code}", "Make", "EA", f"end product {code} (AS stage)",
                                   ServiceStage="AS", EndPart="Y"))
        sheets["PartSource"].append(source(f"PROD-{code}", "Make", 10))
        sheets["BillOfMaterial"].append(bom(f"PROD-{code}", "SUBSTRATE-X", 1))
    sheets["Part"].append(part("SUBSTRATE-X", "Buy", "EA", "shared substrate (both products use it 1:1)",
                               MaterialCategory="2"))
    # 60-day buy inside a 60-day planning time fence: no new substrate can land
    # before 2026-09-21, so August can only share what is on hand / on order
    sheets["PartSource"].append(source("SUBSTRATE-X", "Buy", 60, supplier="SUB-VENDOR", OrderPolicy="PTF60",
                                       PlanningTimeFence=60))
    sheets["OnHand"].append(onhand("SUBSTRATE-X", 300))
    sheets["ScheduledReceipt"].append(receipt("PO-SUB-001", "SUBSTRATE-X", 200, "2026-08-05", supplier="SUB-VENDOR"))
    weeks = _mondays("2026-08-03", 4)
    for i, wk in enumerate(weeks, 1):
        sheets["IndependentDemand"].append(order(f"SO-A-{i:02d}", "PROD-A", 150, wk, "CUST-A", "P2"))
        sheets["IndependentDemand"].append(order(f"SO-B-{i:02d}", "PROD-B", 100, wk, "CUST-B", "P1"))
    # allotments are inert until PartType.AllotmentRule = Cap / Reserve: CUST-A is
    # guaranteed 100 substrates a month before the rest is shared
    sheets["Allotment"] += [{"PartName": "SUBSTRATE-X", "Site": SITE, "CustomerId": "CUST-A", "Bucket": "2026-07",
                             "Quantity": 100},
                            {"PartName": "SUBSTRATE-X", "Site": SITE, "CustomerId": "CUST-A", "Bucket": "2026-08",
                             "Quantity": 100}]
    control = {"OrderPolicy": {"PTF60": {"order_generation_rule": "AfterPTF", "ptf_rule": "Fence"}}}
    return sheets, control


def world_share_resource():
    """Three CP-stage products load one tester (hours). August is 110 % of the
    weekly capacity, September 62 %, October 36 %."""
    sheets = {k: [] for k in ("Part", "PartSource", "BillOfMaterial", "SNPtoJDPtoCASDP", "IndependentDemand",
                              "OnHand", "Constraint", "ConstraintAvailable", "SourceConstraint")}
    factor = {"A": 1.0, "B": 1.2, "C": 0.8}
    prio = {"A": "P1", "B": "P2", "C": "P3"}
    for code in ("A", "B", "C"):
        p, b, m = spine(code)
        sheets["Part"] += p
        sheets["BillOfMaterial"] += b
        sheets["SNPtoJDPtoCASDP"] += m
        sheets["Part"].append(part(f"PROD-{code}", "Make", "WF", f"product {code} at CP stage", ServiceStage="CP",
                                   BopSegment="CP"))
        sheets["PartSource"].append(source(f"PROD-{code}", "Make", 7))
        sheets["Part"].append(part(f"WAFER-{code}", "Buy", "WF", f"incoming wafers for {code}"))
        sheets["PartSource"].append(source(f"WAFER-{code}", "Buy", 30, supplier="FAB"))
        sheets["BillOfMaterial"].append(bom(f"PROD-{code}", f"WAFER-{code}", 1))
        sheets["OnHand"].append(onhand(f"WAFER-{code}", 5000))
        sheets["SourceConstraint"].append({"PartName": f"PROD-{code}", "Site": SITE, "ConstraintName": "CP-TESTER-01",
                                           "ConstraintSite": SITE, "ConstraintFactor": factor[code],
                                           "FixedConstraintFactor": 0})
    sheets["Constraint"].append({"Name": "CP-TESTER-01", "Site": SITE, "Type": "KeyTool", "Calendar": None})
    sheets["ConstraintAvailable"].append({"ConstraintName": "CP-TESTER-01", "Site": SITE, "Date": "2026-07-01",
                                          "Rate": 60})                       # hours per day -> 420 h / week
    lots = {"aug": {"A": 4, "B": 3, "C": 2}, "sep": {"A": 2, "B": 2, "C": 1}, "oct": {"A": 1, "B": 1, "C": 1}}
    n = {"A": 0, "B": 0, "C": 0}
    for month, first, weeks in (("aug", "2026-08-03", 5), ("sep", "2026-09-07", 4), ("oct", "2026-10-05", 4)):
        for wk in _mondays(first, weeks):
            for code in ("A", "B", "C"):
                for _ in range(lots[month][code]):
                    n[code] += 1
                    sheets["IndependentDemand"].append(order(f"SO-{code}-{n[code]:03d}", f"PROD-{code}", 50, wk,
                                                             f"CUST-{code}", prio[code]))
    control = {"ConstraintType": {"KeyTool": {"processing_rule": "LoadOnly", "bucket": "week"}},
               "OrderPriority": {"P1": {"planning_priority": 1}, "P2": {"planning_priority": 2},
                                 "P3": {"planning_priority": 3}}}
    return sheets, control


def world_wip_leadtime():
    """One CP-stage product with eight WIP lots on the line. The feed system
    dates every lot StartDate + 10; hot lots really take 7 days, super hot 5."""
    sheets = {k: [] for k in ("Part", "PartSource", "BillOfMaterial", "SNPtoJDPtoCASDP", "IndependentDemand",
                              "ScheduledReceipt", "OnHand")}
    p, b, m = spine("X")
    sheets["Part"] += p
    sheets["BillOfMaterial"] += b
    sheets["SNPtoJDPtoCASDP"] += m
    sheets["Part"].append(part("PROD-X", "Make", "WF", "product X at CP stage (normal cycle time 10 days)",
                               ServiceStage="CP", BopSegment="CP"))
    sheets["PartSource"].append(source("PROD-X", "Make", 10))
    sheets["Part"].append(part("WAFER-X", "Buy", "WF", "incoming wafers for X"))
    sheets["PartSource"].append(source("WAFER-X", "Buy", 45, supplier="FAB"))
    sheets["BillOfMaterial"].append(bom("PROD-X", "WAFER-X", 1))
    sheets["OnHand"].append(onhand("WAFER-X", 2000))
    lots = [("L01", "Normal", "2026-07-14"), ("L02", "Normal", "2026-07-16"), ("L03", "Hot", "2026-07-18"),
            ("L04", "Normal", "2026-07-20"), ("L05", "SuperHot", "2026-07-21"), ("L06", "Normal", "2026-07-22"),
            ("L07", "Hot", "2026-07-23"), ("L08", "Normal", "2026-07-23")]
    for lid, status, start in lots:
        sheets["ScheduledReceipt"].append(receipt(f"WIP-{lid}", "PROD-X", 25, _plus(start, 10), typ="WIP",
                                                  status=status, start=start, supplier="CP-LINE"))
    for i, (due, qty) in enumerate((("2026-07-27", 75), ("2026-07-31", 100), ("2026-08-05", 50),
                                    ("2026-08-12", 50), ("2026-08-19", 50), ("2026-08-26", 50)), 1):
        sheets["IndependentDemand"].append(order(f"SO-X-{i:02d}", "PROD-X", qty, due, "CUST-X", "P1"))
    control = {}
    return sheets, control


WORLDS = {"sim_share_component": world_share_component, "sim_share_resource": world_share_resource,
          "sim_wip_leadtime": world_wip_leadtime}

# what-if scenarios live in data/scenario_seeds.py (section 70.6) so the
# server recreates them on every load; kept under the old name for callers
SCENARIOS = {k: v for k, v in SEEDS.items() if k in PRESETS}


# --------------------------------------------------------------------------- make
def write_world(name, out_root, control_dir=None):
    from openpyxl import Workbook
    sys.path.insert(0, str(ROOT))
    from data import registry
    from data.schema import SCHEMA

    sheets, control = WORLDS[name]()
    folder = Path(out_root) / name
    folder.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    wb.remove(wb.active)
    for table, rows in sheets.items():
        cols = [c for c in SCHEMA[table] if c != "id"]
        ws = wb.create_sheet(table)
        ws.append(cols)
        for r in rows:
            ws.append([r.get(c) for c in cols])
    wb.save(folder / "tables.xlsx")
    (folder / "README.md").write_text(WORLDS[name].__doc__.strip() + "\n", encoding="utf-8")
    # the base control rows (complete policy rows so the file stands alone)
    tables = {}
    for table, rows in control.items():
        tables[table] = []
        for value, cols in rows.items():
            row = registry.policy_row(table, value)
            row.update(cols)
            tables[table].append(row)
    cfile = Path(control_dir or (ROOT / "data")) / f"control.{name}.json"
    if tables:
        cfile.write_text(json.dumps({"saved_at": f"{TODAY}T00:00:00+00:00", "tables": tables},
                                    ensure_ascii=False, indent=1), encoding="utf-8")
    elif cfile.exists():
        cfile.unlink()
    return folder, {t: len(r) for t, r in sheets.items()}


def register(out_root):
    p = ROOT / "data" / "datasets.local.json"
    blob = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    for name, meta in PRESETS.items():
        blob[name] = {"path": str(Path(out_root) / name).replace("\\", "/"), "label": meta["label"],
                      "label_zh": meta["label_zh"], "today": TODAY}
    p.write_text(json.dumps(blob, ensure_ascii=False, indent=2), encoding="utf-8")


def make(out_root=OUT_DEFAULT):
    for name in WORLDS:
        folder, counts = write_world(name, out_root)
        print(name, "->", folder, counts)
    register(out_root)
    print("registered in", ROOT / "data" / "datasets.local.json")


# --------------------------------------------------------------------------- seed
def _boot(preset):
    root = os.environ.get("DS_ROOT") or str(ROOT)
    os.environ["DELTASIM_AUTOLOAD"] = "0"
    os.environ.setdefault("DELTASIM_TODAY", TODAY)
    os.chdir(root)
    sys.path.insert(0, root)
    import app as A          # noqa: E402
    import persist           # noqa: E402
    return A, persist, root


def _key(A, sc, table, key):
    """Business keys of a seed (SR:/D:/PS:, section 70.8) -> row id."""
    return A._seed_key(sc, table, key)


def seed(preset, owner="admin"):
    """Open a NEW generation of the preset; load_dataset() seeds its what-if
    scenarios from data/scenario_seeds.py (section 70.6)."""
    A, persist, root = _boot(preset)
    gen, _restored = A.load_dataset(preset, restore=False, by="system")
    print("generation", A.ST.load_id, "preset", preset, "root", root)
    made = [(s["sid"], s["name"]) for s in gen.get("seeded", [])]
    for s in gen.get("seeded", []):
        print(f"  {s['sid']} {s['name']}: {s['changes']} changes")
    print("scenarios", made)
    return made


# --------------------------------------------------------------------------- report
def _run(A, sid, source, where=None, limit=500):
    ws = {"kind": "table", "source": source, "limit": limit, "filter": {"q": "", "where": where or []}}
    return A.worksheet_run(A.WsRunIn(sid=sid, worksheet=ws))


def report(preset, out=None):
    A, persist, root = _boot(preset)
    A.ST.load(preset)
    base = A.ST.base
    sids = {"base": base.sid}
    for name, desc, changes in SCENARIOS[preset]:
        child = base.branch(name, owner="admin")
        A.ST.scenarios[child.sid] = child
        sc, ip = A.ST.sc(child.sid), A.ST.planner(child.sid)
        for table, key, col, value in changes:
            A._replay_change(sc, ip, table, _key(A, sc, table, key), col, value)
        sids[name] = child.sid
    rep = {"preset": preset, "today": A.TODAY, "scenarios": {}}
    for label, sid in sids.items():
        k = A._kpis(sid)
        entry = {"sid": sid, "kpis": {x: k.get(x) for x in ("late_orders", "max_late_days", "shortage_nodes", "planned_orders",
                                                             "late_nodes", "total_nodes")},
                 "top_late": k.get("top_late")}
        for src in ("PlannedOrder", "Shortage", "Allocation", "CapacityLoad", "ConstraintDeferral"):
            try:
                r = _run(A, sid, src)
            except Exception as e:                       # noqa: BLE001
                entry[src] = {"error": str(e)}
                continue
            entry[src] = {"total": r.get("total"), "columns": r.get("columns"), "rows": r.get("rows", [])[:80]}
        rep["scenarios"][label] = entry
    text = json.dumps(rep, ensure_ascii=False, indent=1, default=str)
    if out:
        Path(out).write_text(text, encoding="utf-8")
        print("written", out)
    else:
        print(text)
    return rep


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "make"
    if cmd == "make":
        make(Path(sys.argv[2]) if len(sys.argv) > 2 else OUT_DEFAULT)
    elif cmd == "seed":
        seed(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "admin")
    elif cmd == "report":
        report(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
    else:
        raise SystemExit(__doc__)
