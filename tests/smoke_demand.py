"""Standalone demand-layer smoke check (not pytest).

Hand-built numbers, so every expectation below is arithmetic you can verify by
eye. Covers the three cases that matter: orders under the ceiling, orders over
the ceiling, and a month with a ceiling but no orders at all.
"""
import io
import os
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.scenario import Scenario
from core.store import Store
from engine.demand import casd, consume, convert, totals
from engine.incremental import IncrementalPlanner
from engine.mrp import TODAY, plan

from data.schema import create_tables


def build():
    """Spec-shaped network: EDP-A splits 60/40 into two SNPs, one of which
    consumes RAW. The ceiling lives in ForecastDetail, the orders in
    IndependentDemand -- exactly as the vendor spec lays it out."""
    st = Store()
    create_tables(st)
    P, S = st.table("Part"), st.table("PartSource")
    for name, site, typ, lead in (("EDP-A", "CORP", "Config", 0),
                                  ("SNP-A", "F1", "Make", 5),
                                  ("SNP-B", "F1", "Make", 5),
                                  ("RAW", "F1", "Buy", 10)):
        node = f"{name}@{site}"
        P.append({"id": node, "Name": name, "Site": site, "Description": name,
                  "Type": typ, "UnitOfMeasure": "EA", "ProductFamily": "X",
                  "ProductGroup1": None, "TM6": None, "StageSegmentL1": None,
                  "GrossDiePerWafer": None, "AdjustedGrossDiePerWafer": None,
                  "SafetyStock": 0})
        S.append({"id": f"PS-{node}", "PartName": name, "Site": site,
                  "SupplierId": "INTERNAL", "SourceId": f"PS-{node}", "Type": typ,
                  "TransferPartName": None, "TransferPartSite": None,
                  "Priority": 1, "FixedLeadTime": lead, "DockToStockLeadTime": 0,
                  "MinimumQty": 0, "MultipleQty": 0, "Yield": 1.0,
                  "OrderPolicy": "LotForLot",
                  "EffectiveInDate": None, "EffectiveOutDate": None})

    B = st.table("BillOfMaterial")
    for bid, par, psite, comp, csite, qp, btype, ratio in (
            ("pb1", "EDP-A", "CORP", "SNP-A", "F1", 1, "Planning", 60),
            ("pb2", "EDP-A", "CORP", "SNP-B", "F1", 1, "Planning", 40),
            ("nb1", "SNP-A", "F1", "RAW", "F1", 2, "Normal", None)):
        B.append({"id": bid, "AssemblyName": par, "AssemblySiteValue": psite,
                  "ComponentName": comp, "ComponentSiteValue": csite,
                  "QuantityPer": qp, "Scrap": 0, "Type": btype,
                  "OptionRatio": ratio, "Alternate": "Primary",
                  "EffectiveInDate": None, "EffectiveOutDate": None})

    PM = st.table("ProductToEDPart")
    PM.append({"id": "pm1", "Product": "PROD-A", "EDPartName": "EDP-A",
               "EDPartSite": "CORP"})
    # a labelled product whose EDPart never appears in the forecast: under the
    # spec model this, not an unresolvable product code, is the way demand can
    # go missing — convert() has to surface it rather than stay silent
    PM.append({"id": "pm2", "Product": "PROD-GHOST", "EDPartName": "SNP-B",
               "EDPartSite": "F1"})

    FC = st.table("ForecastDetail")
    for fid, cust, date, qty in (("cd1", "C1", "2026-11-30", 1000),
                                 ("cd2", "C2", "2026-11-30", 500),
                                 ("cd3", "C1", "2026-12-31", 800),
                                 ("cd4", "C1", "2027-01-31", 300)):
        FC.append({"id": fid, "Category": "CASD", "CustomerId": cust,
                   "CustomerSite": "HQ", "PartName": "EDP-A", "PartSite": "CORP",
                   "Date": date, "Quantity": qty, "DemandType": "CASD"})

    D = st.table("IndependentDemand")
    for oid, qty, due in (("o1", 600, "2026-11-10"), ("o2", 1000, "2026-12-05")):
        D.append({"id": oid, "Id": oid, "Line": "1", "Site": "CORP",
                  "PartName": "EDP-A", "Customer": "C1", "OrderType": "Order",
                  "OrderPriority": 1, "DueDate": due, "RequestDate": due,
                  "Quantity": qty, "Status": "Open"})
    return st


def cmp_plans(a, b, label):
    assert set(a.nodes) == set(b.nodes), f"{label}: node set differs"
    for n in a.nodes:
        ea = sorted((e["date"], e["kind"], round(e["qty"], 6), e["peg"])
                    for e in a.nodes[n].events)
        eb = sorted((e["date"], e["kind"], round(e["qty"], 6), e["peg"])
                    for e in b.nodes[n].events)
        assert ea == eb, f"{label}: events differ at {n}\n full={ea}\n incr={eb}"
        pa = sorted((p["qty"], p["receipt_date"], p["late_days"]) for p in a.nodes[n].planned)
        pb = sorted((p["qty"], p["receipt_date"], p["late_days"]) for p in b.nodes[n].planned)
        assert pa == pb, f"{label}: planned differ at {n}"


def main():
    st = build()
    base = Scenario(st, name="Enterprise Data")

    # ---- conversion ----
    conv = convert(base)
    node = "EDP-A@CORP"
    assert conv["forecast"][node] == {"2026-11": 1500.0, "2026-12": 800.0,
                                      "2027-01": 300.0}, conv["forecast"]
    assert conv["unmapped"] == [{"product": "PROD-GHOST", "qty": 0.0}], conv["unmapped"]
    print("convert OK:", conv["forecast"][node], "| 沒有預測的產品:", conv["unmapped"])

    # ---- consumption arithmetic ----
    rows = {r["month"]: r for r in casd(base)}
    nov, dec, jan = rows["2026-11"], rows["2026-12"], rows["2027-01"]
    assert (nov["ceiling"], nov["orders"], nov["consumed"], nov["remaining"], nov["over"]) \
        == (1500.0, 600.0, 600.0, 900.0, 0.0), nov
    assert (dec["ceiling"], dec["orders"], dec["consumed"], dec["remaining"], dec["over"]) \
        == (800.0, 1000.0, 800.0, 0.0, 200.0), dec
    assert jan["in_casd"] is True
    assert (jan["ceiling"], jan["orders"], jan["consumed"], jan["remaining"], jan["over"]) \
        == (300.0, 0.0, 0.0, 300.0, 0.0), jan
    print("casd OK: 11月 剩餘900 / 12月 超額200 / 1月 全剩")
    t = totals(list(rows.values()))
    assert t["over"] == 200.0 and t["over_nodes"] == 1, t

    # ---- the anti-double-count property ----
    res = plan(base)
    nr = res.nodes[node]
    per_month = {}
    for e in nr.events:
        if e["kind"] == "demand":
            per_month[e["date"][:7]] = round(per_month.get(e["date"][:7], 0.0) + e["qty"], 6)
    assert per_month["2026-11"] == 1500.0, per_month      # max(1500, 600)
    assert per_month["2026-12"] == 1000.0, per_month      # max(800, 1000)
    assert per_month["2027-01"] == 300.0, per_month
    print("月總需求 = max(天花板, 實單):", per_month)

    # order events survived untouched; exactly one FC event per month with leftover
    refs = sorted(e["ref"] for e in nr.events if e["kind"] == "demand")
    assert "o1" in refs and "o2" in refs, refs
    assert refs.count(f"FC:{node}:2026-11") == 1
    assert f"FC:{node}:2026-12" not in refs, "12 月沒有剩餘，不該產生預測事件"
    print("事件:", refs)

    # ---- explosion still carries the 60/40 planning split ----
    snp_a = res.nodes["SNP-A@F1"]
    snp_b = res.nodes["SNP-B@F1"]
    qa = round(sum(e["qty"] for e in snp_a.events if e["kind"] == "demand"), 6)
    qb = round(sum(e["qty"] for e in snp_b.events if e["kind"] == "demand"), 6)
    assert abs(qa / (qa + qb) - 0.6) < 1e-6, (qa, qb)
    print(f"Planning BOM 60/40 展開 OK: SNP-A={qa} SNP-B={qb}")

    # ---- incremental equivalence across forecast-layer mutations ----
    sc = base.branch("what-if")
    ip = IncrementalPlanner(sc)
    ip.full()
    cmp_plans(res, ip.result(), "baseline")

    muts = [
        ("ForecastDetail", "cd1", "Quantity", 2500, "改客戶需求數量"),
        ("ForecastDetail", "cd3", "Date", "2027-01", "改客戶需求月份"),
        ("IndependentDemand", "o1", "Quantity", 4000, "實單超過天花板"),
        ("BillOfMaterial", "pb1", "OptionRatio", 90, "改配比 90/40"),
        ("ProductToEDPart", "pm1", "EDPartName", "SNP-A", "改 ProductMap 指向"),
    ]
    for table, key, col, val, label in muts:
        idx = sc.idx_of(table, key)
        assert idx is not None, f"{table}:{key} not found"
        stats = ip.apply_change(table, idx, col, val)
        cmp_plans(plan(sc), ip.result(), f"after {label}")
        print(f"  OK {label:<18} recomputed={stats['recomputed']}/{stats['total_nodes']}"
              f" in {stats['ms']}ms")

    nid = sc.insert("ForecastDetail", dict(id="cd9", customer="C7", product="PROD-A",
                                           month="2026-11", qty=5000))
    ip.invalidate({sc.node_key_for("ForecastDetail", nid)})
    ip.recompute()
    cmp_plans(plan(sc), ip.result(), "after insert customer demand")
    print("  OK 新增一列客戶需求")

    sc.delete("ForecastDetail", nid)
    ip.invalidate({node})
    ip.recompute()
    cmp_plans(plan(sc), ip.result(), "after delete customer demand")
    print("  OK 刪除一列客戶需求")

    cmp_plans(res, plan(base), "base isolation")
    print("  OK base 未受影響")

    print("\nALL DEMAND SMOKE CHECKS PASSED")


main()
