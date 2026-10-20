# -*- coding: utf-8 -*-
"""Worked examples for docs/ALGORITHMS.html: tiny hand-made stores run through
the real engine, results printed as JSON. Every number in the document comes
from here, so the page can be regenerated after an engine change.
Usage: python tools/algo_examples.py > docs/algo_examples.json"""
import io
import json
import os
import sys
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
os.environ["DELTASIM_TODAY"] = "2026-10-08"
os.environ["DELTASIM_AUTOLOAD"] = "0"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from tests import conftest as C  # noqa: E402
from data import registry  # noqa: E402
from engine.mrp import TODAY, plan  # noqa: E402
from engine.incremental import IncrementalPlanner  # noqa: E402
from engine.passes.promise import atp, ctp  # noqa: E402

F1 = "F1"
OUT = {"today": TODAY}


def planned(res, node):
    return [{"receipt": p["receipt_date"], "release": p.get("release_date"), "qty": p["qty"],
             "late_days": p.get("late_days", 0), "exception": p.get("exception") or "", "peg": p.get("peg")}
            for p in res.nodes[node].planned]


def events(res, node, kinds=None):
    return [{"date": e["date"], "kind": e["kind"], "qty": round(e["qty"], 4), "ref": str(e.get("ref"))}
            for e in res.nodes[node].events if kinds is None or e["kind"] in kinds]


def ctl(sc, table, value, col, v):
    idx = sc.idx_of(table, str(value))
    if idx is None:
        idx = sc.insert(table, registry.policy_row(table, value))
    sc.set(table, idx, col, v)


def decisions(sc, table):
    return [sc.row_dict(table, i) for i in sc.rows(table)]


# ---------------------------------------------------------------- 1 netting
store, base = C.build_scn(
    parts=[C.mk_part("P", F1, type="Buy", lead_time=3, yld=0.9, min_qty=60, multiple_qty=20,
                     safety_stock=20, onhand=100)],
    demands=[C.mk_demand("D1", "P", 80, "2026-10-13"), C.mk_demand("D2", "P", 70, "2026-10-20"),
             C.mk_demand("D3", "P", 150, "2026-10-25")],
    supplies=[C.mk_supply("S1", "P", 50, "2026-10-16")])
registry.seed_control(store)
res = plan(base, today=TODAY)
nr = res.nodes["P@F1"]
OUT["net"] = {"events": events(res, "P@F1"), "planned": planned(res, "P@F1"),
              "table": res.node_table("P@F1", "day") if hasattr(res, "node_table") else None}

# ---------------------------------------------------------------- 2 late
store, base = C.build_scn(
    parts=[C.mk_part("L", F1, type="Buy", lead_time=5)],
    demands=[C.mk_demand("D1", "L", 500, "2026-10-10")])
registry.seed_control(store)
res = plan(base, today=TODAY)
OUT["late"] = {"planned": planned(res, "L@F1"), "summary": res.summary()}

# ---------------------------------------------------------------- 3 explode
store, base = C.build_scn(
    parts=[C.mk_part("A", F1, type="Make", lead_time=2),
           C.mk_part("B", F1, type="Buy", lead_time=4),
           C.mk_part("C", F1, type="Buy", lead_time=1, onhand=30)],
    boms=[C.mk_bom("BOM1", "A", "B", qty_per=2, scrap=0.05), C.mk_bom("BOM2", "A", "C", qty_per=1)],
    demands=[C.mk_demand("D1", "A", 100, "2026-10-20")])
registry.seed_control(store)
res = plan(base, today=TODAY)
OUT["explode"] = {n: {"planned": planned(res, n), "demand": events(res, n, ("demand",))}
                  for n in ("A@F1", "B@F1", "C@F1")}
OUT["explode"]["topo"] = list(C.graph_of(base).topo)
OUT["explode"]["pegging"] = res.pegging(depth=3) if hasattr(res, "pegging") else None

# ---------------------------------------------------------------- 3b yield inflates component demand
store, base = C.build_scn(
    parts=[C.mk_part("A", F1, type="Make", lead_time=0, yld=0.8), C.mk_part("B", F1, type="Buy", lead_time=0)],
    boms=[C.mk_bom("BOM1", "A", "B", qty_per=1)],
    demands=[C.mk_demand("D1", "A", 100, "2026-10-20")])
registry.seed_control(store)
res = plan(base, today=TODAY)
OUT["yield"] = {"A": planned(res, "A@F1"), "B_demand": events(res, "B@F1", ("demand",)), "B": planned(res, "B@F1")}

# ---------------------------------------------------------------- 4 planning BOM option ratio
store, base = C.build_scn(
    parts=[C.mk_part("CASDP1", F1, type="Config", lead_time=0),
           C.mk_part("J1", F1, type="Make", lead_time=0), C.mk_part("J2", F1, type="Make", lead_time=0)],
    boms=[C.mk_bom("PB1", "CASDP1", "J1", qty_per=1, bom_type="Planning", option_ratio=60),
          C.mk_bom("PB2", "CASDP1", "J2", qty_per=1, bom_type="Planning", option_ratio=40)],
    demands=[C.mk_demand("D1", "CASDP1", 1000, "2026-11-10")])
registry.seed_control(store)
res = plan(base, today=TODAY)
OUT["planning_bom"] = {n: events(res, n, ("demand",)) for n in ("J1@F1", "J2@F1")}

# ---------------------------------------------------------------- 5 transfer
store, base = C.build_scn(
    parts=[C.mk_part("T", F1, type="Transfer", lead_time=2), C.mk_part("T", "F2", type="Buy", lead_time=3)],
    sources=[C.mk_source("PS-T-F1", "T", "Transfer", site=F1, source_site="F2", lead_time=2),
             C.mk_source("PS-T-F2", "T", "Buy", site="F2", lead_time=3)],
    demands=[C.mk_demand("D1", "T", 40, "2026-10-20", site=F1)])
registry.seed_control(store)
res = plan(base, today=TODAY)
OUT["transfer"] = {"T@F1": planned(res, "T@F1"), "T@F2_demand": events(res, "T@F2", ("demand",)),
                   "T@F2": planned(res, "T@F2")}

# ---------------------------------------------------------------- 6 forecast consumption
def fc_store(order_qty):
    store, base = C.build_scn(
        parts=[C.mk_part("F", F1, type="Buy", lead_time=0)],
        demands=[C.mk_demand("D1", "F", order_qty, "2026-11-05")],
        forecast=[{"id": "FC1", "Category": "Forecast", "CustomerId": "C1", "CustomerSite": "HQ",
                   "PartName": "F", "PartSite": F1, "Date": "2026-11-01", "Quantity": 1000,
                   "DemandType": "Forecast", "InputUoM": "EA", "UoMQuantity": 1000}])
    registry.seed_control(store)
    return store, base


OUT["forecast"] = {}
for q in (600, 1200):
    store, base = fc_store(q)
    res = plan(base, today=TODAY)
    OUT["forecast"][str(q)] = {"demand_events": events(res, "F@F1", ("demand",)), "planned": planned(res, "F@F1"),
                               "casd": getattr(res.nodes["F@F1"], "casd", None)}

# ---------------------------------------------------------------- 7 incremental on the small synthetic network
store = C.synth_store("small")
base = C.base_scenario(store)
ip = IncrementalPlanner(base, TODAY)
ip.full()
full = dict(ip.last)
# a leaf demand change
dem_idx = next(i for i in base.rows("IndependentDemand"))
node = base.node_key_for("IndependentDemand", dem_idx)
q = base.get("IndependentDemand", dem_idx, "Quantity")
st1 = ip.apply_change("IndependentDemand", dem_idx, "Quantity", float(q) + 500)
# a BOM quantity change on a mid-level part
bom_idx = next(i for i in base.rows("BillOfMaterial"))
st2 = ip.apply_change("BillOfMaterial", bom_idx, "QuantityPer",
                      float(base.get("BillOfMaterial", bom_idx, "QuantityPer") or 1) + 1)
# a change that reaches nothing: a description
part_idx = next(i for i in base.rows("Part"))
st3 = ip.apply_change("Part", part_idx, "Description", "renamed")
OUT["incremental"] = {"total_nodes": full["total_nodes"], "full_ms": full["ms"],
                      "demand_change": {"node": node, "recomputed": st1["recomputed"], "ms": st1["ms"],
                                        "nodes": st1.get("nodes", [])[:12]},
                      "bom_change": {"recomputed": st2["recomputed"], "ms": st2["ms"], "nodes": st2.get("nodes", [])[:12]},
                      "description_change": {"recomputed": st3["recomputed"], "ms": st3["ms"]}}
# equivalence: incremental == cold plan
cold = plan(base, today=TODAY)
try:
    C.assert_plans_equal(ip.result(), cold, label="incremental == cold")
    OUT["incremental"]["equals_cold_plan"] = True
except AssertionError as e:
    OUT["incremental"]["equals_cold_plan"] = str(e)[:200]

# ---------------------------------------------------------------- 8 capacity
def constraint(store, name, typ, rate, factors, site=F1, date="2026-10-01"):
    store.table("Constraint").append({"id": f"C-{name}", "Name": name, "Site": site, "Type": typ, "Calendar": ""})
    store.table("ConstraintAvailable").append({"id": f"CA-{name}", "ConstraintName": name, "Site": site,
                                               "Date": date, "Rate": rate})
    for n, (f, fx) in factors.items():
        store.table("SourceConstraint").append({"id": f"SC-{name}-{n}", "PartName": n, "Site": site,
                                                "ConstraintName": name, "ConstraintSite": site,
                                                "ConstraintFactor": f, "FixedConstraintFactor": fx})
    registry.seed_control(store)


OUT["capacity"] = {}
for typ, rate in (("LoadOnly", 20.0), ("Constrained", 20.0), ("Constrained_tight", 10.0)):
    store, base = C.build_scn(
        parts=[C.mk_part("A", F1, type="Buy", lead_time=2), C.mk_part("B", F1, type="Buy", lead_time=2)],
        demands=[C.mk_demand("D1", "A", 100, "2026-11-10", priority=1), C.mk_demand("D2", "B", 100, "2026-11-11", priority=2),
                 C.mk_demand("D3", "A", 50, "2026-11-12", priority=1)])
    constraint(store, "K", typ.split("_")[0], rate, {"A": (1.0, 0.0), "B": (0.5, 10.0)})
    ctl(base, "OrderPriority", "2", "planning_priority", 200)
    res = plan(base, today=TODAY)
    OUT["capacity"][typ] = {"rate": rate, "capacity": res.capacity, "A": planned(res, "A@F1"), "B": planned(res, "B@F1"),
                            "deferrals": decisions(base, "ConstraintDeferral"),
                            "overloaded": res.overloaded() if hasattr(res, "overloaded") else None}

# ---------------------------------------------------------------- 9 substitution
store, base = C.build_scn(
    parts=[C.mk_part("PRI", F1, type="Buy", lead_time=1), C.mk_part("SUB", F1, type="Buy", lead_time=1, onhand=80)],
    demands=[C.mk_demand("D1", "PRI", 100, "2026-11-10"), C.mk_demand("D2", "SUB", 30, "2026-11-20")],
    supplies=[C.mk_supply("R1", "SUB", 40, "2026-11-15")])
store.table("AlternatePart").append({"id": "AP-PRI-SUB", "PrimaryPartName": "PRI", "PrimaryPartSite": F1,
                                     "SubstitutePartName": "SUB", "SubstitutePartSite": F1, "Sequence": 1,
                                     "Type": "ALT", "EffectiveInDate": None, "EffectiveOutDate": None})
registry.seed_control(store)
res0 = plan(base, today=TODAY)
OUT["substitution_off"] = {"PRI": planned(res0, "PRI@F1")}
ctl(base, "AlternatePartType", "ALT", "processing_rule", "Substitute")
res = plan(base, today=TODAY)
OUT["substitution"] = {"decisions": decisions(base, "SubstitutionDecision"),
                       "PRI_demand": events(res, "PRI@F1", ("demand",)), "PRI": planned(res, "PRI@F1"),
                       "SUB_demand": events(res, "SUB@F1", ("demand",)), "SUB": planned(res, "SUB@F1")}

# ---------------------------------------------------------------- 10 allocation
def alloc_world(rule):
    store, base = C.build_scn(parts=[C.mk_part("ALC", F1, type="Alloc", lead_time=0, onhand=100)],
                              demands=[C.mk_demand("D1", "ALC", 60, "2026-11-10", customer="CA"),
                                       C.mk_demand("D2", "ALC", 90, "2026-11-12", customer="CB")])
    src = store.table("PartSource")
    src.set(src.idx_of("AUTO-ALC@F1"), "OrderPolicy", "Frz")
    src.set(src.idx_of("AUTO-ALC@F1"), "PlanningTimeFence", 60)
    registry.seed_control(store)
    ctl(base, "OrderPolicy", "Frz", "order_generation_rule", "AfterPTF")
    ctl(base, "PartType", "Alloc", "supply_share_rule", "Use")
    ctl(base, "OrderPriority", "1", "allocation_type", rule)
    res = plan(base, today=TODAY)
    return {"decisions": [{k: r[k] for k in ("demand_ref", "bucket", "allocated_qty", "short_qty")}
                          for r in decisions(base, "AllocationDecision")],
            "demand": events(res, "ALC@F1", ("demand",)), "unmet": events(res, "ALC@F1", ("unmet",))}


OUT["allocation"] = {rule: alloc_world(rule) for rule in ("FirstComeFirstServed", "FairShare", "EqualShare")}

# ---------------------------------------------------------------- 11 ATP / CTP
store, sc = C.build_scn(
    parts=[C.mk_part("FG", F1, type="Make", lead_time=7, onhand=200), C.mk_part("SUB", F1, type="Buy", lead_time=5, onhand=150)],
    boms=[C.mk_bom("B1", "FG", "SUB", qty_per=1)],
    demands=[C.mk_demand("D1", "FG", 120, "2026-10-25")])
registry.seed_control(store)
r1 = ctp(sc, "FG", F1, 60, "2026-10-28", today=TODAY)
r2 = ctp(sc, "FG", F1, 300, "2026-10-12", today=TODAY)
keep = ("feasible", "late_days", "promise_date", "bottlenecks", "segments", "request_late_days", "recomputed", "planned")
OUT["ctp"] = {"feasible_60": {k: r1.get(k) for k in keep if k in r1}, "late_300": {k: r2.get(k) for k in keep if k in r2}}
try:
    OUT["atp"] = atp(sc, "FG@F1", 0, "2026-10-28", today=TODAY)
except Exception as e:  # noqa: BLE001
    OUT["atp"] = {"error": str(e)[:200]}

print(json.dumps(OUT, ensure_ascii=False, indent=1, default=str))
