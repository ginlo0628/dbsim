"""Standalone core smoke check (not pytest): hand-built network, full vs incremental.

Rows are written in the vendor Data Spec shape, so this file doubles as a
worked example of where each planning parameter now lives: lead time, yield and
lot sizing on PartSource, opening inventory in OnHand, orders in
IndependentDemand.
"""
import io
import os
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.graph import Graph
from core.scenario import Scenario
from core.store import Store
from data.schema import create_tables
from engine.ctp import ctp
from engine.incremental import IncrementalPlanner
from engine.mrp import TODAY, plan


def build():
    st = Store()
    create_tables(st)
    P, S = st.table("Part"), st.table("PartSource")
    for name, typ, lead, yld, onhand in (("FG", "Make", 5, 0.9, 0),
                                         ("SUB", "Make", 3, 1.0, 0),
                                         ("RAW", "Buy", 10, 1.0, 50)):
        node = f"{name}@F1"
        P.append({"id": node, "Name": name, "Site": "F1", "Description": name,
                  "Type": typ, "UnitOfMeasure": "EA", "ProductFamily": "X",
                  "ProductGroup1": None, "TM6": None, "StageSegmentL1": None,
                  "GrossDiePerWafer": None, "AdjustedGrossDiePerWafer": None,
                  "SafetyStock": 0})
        S.append({"id": f"PS-{node}", "PartName": name, "Site": "F1",
                  "SupplierId": "INTERNAL", "SourceId": f"PS-{node}", "Type": typ,
                  "TransferPartName": None, "TransferPartSite": None,
                  "Priority": 1, "FixedLeadTime": lead, "DockToStockLeadTime": 0,
                  "MinimumQty": 0, "MultipleQty": 0, "Yield": yld,
                  "OrderPolicy": "LotForLot",
                  "EffectiveInDate": None, "EffectiveOutDate": None})
        if onhand:
            st.table("OnHand").append({
                "id": f"OH-{node}", "PartName": name, "Site": "F1",
                "Type": "Available", "Location": "MAIN", "Quantity": onhand,
                "ExpiryDate": None})

    B = st.table("BillOfMaterial")
    for bid, par, comp, qp in (("b1", "FG", "SUB", 2), ("b2", "SUB", "RAW", 3)):
        B.append({"id": bid, "AssemblyName": par, "AssemblySiteValue": "F1",
                  "ComponentName": comp, "ComponentSiteValue": "F1",
                  "QuantityPer": qp, "Scrap": 0, "Type": "Normal",
                  "OptionRatio": None, "Alternate": "Primary",
                  "EffectiveInDate": None, "EffectiveOutDate": None})

    st.table("IndependentDemand").append({
        "id": "d1", "Id": "d1", "Line": "1", "Site": "F1", "PartName": "FG",
        "Customer": "C1", "OrderType": "Order", "OrderPriority": 1,
        "DueDate": "2026-12-01", "RequestDate": "2026-12-01",
        "Quantity": 100, "Status": "Open"})
    return st


def cmp_plans(a, b, label):
    assert set(a.nodes) == set(b.nodes), f"{label}: node set differs"
    for n in a.nodes:
        ea = sorted((e["date"], e["kind"], round(e["qty"], 6), e["ref"], e["peg"])
                    for e in a.nodes[n].events)
        eb = sorted((e["date"], e["kind"], round(e["qty"], 6), e["ref"], e["peg"])
                    for e in b.nodes[n].events)
        assert ea == eb, f"{label}: events differ at {n}\n  full={ea}\n  incr={eb}"
        pa = sorted((p["qty"], p["receipt_date"], p["release_date"], p["late_days"],
                     p["peg"]) for p in a.nodes[n].planned)
        pb = sorted((p["qty"], p["receipt_date"], p["release_date"], p["late_days"],
                     p["peg"]) for p in b.nodes[n].planned)
        assert pa == pb, f"{label}: planned differ at {n}\n  full={pa}\n  incr={pb}"


def main():
    st = build()
    base = Scenario(st, name="Enterprise Data")
    g = Graph.build(base)
    print("graph:", g.stats(), "topo:", g.topo)
    assert g.topo.index("FG@F1") < g.topo.index("SUB@F1") < g.topo.index("RAW@F1")

    res = plan(base, g)
    print("summary:", res.summary())
    fg = res.nodes["FG@F1"]
    assert len(fg.planned) == 1 and fg.planned[0]["qty"] == 100, fg.planned
    print("FG planned:", fg.planned)

    sub = res.nodes["SUB@F1"]
    want = round(100 / 0.9 * 2, 6)          # parent yield 0.9, QuantityPer 2
    assert any(abs(e["qty"] - want) < 1e-6 for e in sub.events), sub.events
    print("SUB 相依需求 OK:", want)

    raw = res.nodes["RAW@F1"]
    assert raw.planned and raw.planned[0]["peg"] == "d1", "pegging broken"
    assert abs(raw.planned[0]["qty"] - round(want * 3 - 50, 6)) < 1e-6, raw.planned
    print("RAW planned（已扣 OnHand 50）:", raw.planned)

    ip = IncrementalPlanner(base)
    ip.full()
    cmp_plans(res, ip.result(), "full-vs-full")

    sc = base.branch("what-if")
    wip = IncrementalPlanner(sc)
    wip.full()
    muts = [
        ("PartSource", "PS-FG@F1", "FixedLeadTime", 40),
        ("PartSource", "PS-FG@F1", "Yield", 0.5),
        ("IndependentDemand", "d1", "Quantity", 250),
        ("OnHand", "OH-RAW@F1", "Quantity", 5000),
        ("BillOfMaterial", "b1", "QuantityPer", 7),
        ("Part", "SUB@F1", "SafetyStock", 80),
    ]
    for table, key, col, val in muts:
        idx = sc.idx_of(table, key)
        assert idx is not None, f"{table}:{key} not found"
        stats = wip.apply_change(table, idx, col, val)
        cmp_plans(plan(sc), wip.result(), f"after {table}.{col}={val}")
        print(f"  OK {table}.{col}={val:<6} recomputed={stats['recomputed']}/"
              f"{stats['total_nodes']} in {stats['ms']}ms")

    nid = sc.insert("IndependentDemand", {
        "id": "d2", "Id": "d2", "Line": "1", "Site": "F1", "PartName": "FG",
        "Customer": "C2", "OrderType": "Order", "OrderPriority": 2,
        "DueDate": "2026-11-10", "RequestDate": "2026-11-10",
        "Quantity": 70, "Status": "Open"})
    wip.invalidate({"FG@F1"})
    wip.recompute()
    cmp_plans(plan(sc), wip.result(), "after insert")
    print("  OK 新增一張訂單")

    sc.delete("IndependentDemand", nid)
    wip.invalidate({"FG@F1"})
    wip.recompute()
    cmp_plans(plan(sc), wip.result(), "after delete")
    print("  OK 刪除一張訂單")

    cmp_plans(res, plan(base), "base-isolation")
    print("  OK base 未受子情境影響")

    q = ctp(base, "FG", "F1", 500, "2026-11-15", base_planner=ip)
    print("ctp:", {k: q[k] for k in ("promise_date", "late_days", "feasible",
                                     "nodes_recomputed", "ms")})
    cmp_plans(res, plan(base), "base-after-ctp")
    print("  OK ctp 未動到 base")

    print("\nALL CORE SMOKE CHECKS PASSED")


main()
