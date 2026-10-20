# -*- coding: utf-8 -*-
"""§56.4: the Maestro CD -> JD converter rules on top of §56.1 (engine/cdjd.py).
Hand-computed numbers on the same world test_api_v12 uses."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ["DELTASIM_AUTOLOAD"] = "0"

from data import registry  # noqa: E402
from engine import cdjd, conversion  # noqa: E402
from engine.mrp import TODAY  # noqa: E402
from tests.test_api_v12 import _conv_store  # noqa: E402


def _policy(base, **over):
    pol = conversion.load_policy(base)
    pol.update(over)
    return pol


def _rows(out):
    return {r["id"]: r for r in out["rows"]}


def test_defaults_reproduce_section_56_1(H):
    store, base = _conv_store(H)
    pol = conversion.load_policy(base)
    for k in ("customer_filter", "lead_shift_rule", "tail_extend_rule", "actualize_rule", "day_split_rule"):
        assert pol[k] in ("All", "Off"), k
    assert pol["rhjd_category"] == "" and int(float(pol["tail_extend_months"])) == 0
    out = conversion.convert_demands(base, pol)
    rows = _rows(out)
    assert set(rows) == {"CD1|S1", "CD1|S2"}
    assert rows["CD1|S1"]["AllocatedQty"] == 6000.0 and rows["CD1|S1"]["AllocMonth"] == "2026-11"
    assert rows["CD1|S1"]["Note"] is None
    assert out["stats"]["rules"] == {"customer_out": 0, "lead_shifted": 0, "tail_rows": 0, "actualized": 0}


def test_customer_filter_drops_out_customers(H):
    store, base = _conv_store(H)
    store.table("Customer").append({"id": "KA-1", "Id": "KA-1", "Name": "Key account", "Site": "HQ",
                                    "Region": "TW", "Group": "KeyAccount", "InOut": "Out"})
    out = conversion.convert_demands(base, _policy(base, customer_filter="InOnly"))
    assert out["rows"] == [] and out["stats"]["rules"]["customer_out"] == 2
    assert {w["code"] for w in out["warnings"]} == {"customer_out"}
    # In (or blank) keeps the demand
    store.table("Customer").set(store.table("Customer").idx_of("KA-1"), "InOut", "In")
    assert len(conversion.convert_demands(base, _policy(base, customer_filter="InOnly"))["rows"]) == 2


def test_lead_shift_moves_the_allocation_month_by_the_jdp_lead_time(H):
    store, base = _conv_store(H)
    ps = store.table("PartSource")
    ps.append({"id": "PS-JDP-1", "PartName": "JDP-1", "Site": "TW", "SupplierId": "INTERNAL", "SourceId": "PS-JDP-1",
               "Type": "Make", "Priority": 1, "FixedLeadTime": 45, "Yield": 1.0, "OrderPolicy": "LotForLot"})
    out = conversion.convert_demands(base, _policy(base, lead_shift_rule="FixedLT"))
    rows = _rows(out)
    # 2026-11-01 - 45 days = 2026-09-17 -> 2026-09; Month (the customer's) is kept
    for k in ("CD1|S1", "CD1|S2"):
        assert rows[k]["AllocMonth"] == "2026-09" and rows[k]["Month"] == "2026-11"
        assert rows[k]["Note"] == "lead_shift -45d from 2026-11"
    assert out["stats"]["rules"]["lead_shifted"] == 2
    # a row the AM edited keeps its month
    base.insert("DemandAllocation", {"id": "CD1|S1", "CustomerDemandId": "CD1", "CustomerId": "KA-1",
                                            "Product": "P1", "JDP": "JDP-1", "CASDP": "CASDP-1", "SNP": "S1",
                                            "TM6": "T00001", "Month": "2026-11", "RequestedQty": 6000.0,
                                            "RequestedWafers": 15, "AllocatedQty": 5000.0, "AllocatedWafers": 13,
                                     "AllocMonth": "2026-12", "Note": "AM moved", "Status": "Draft",
                                     "UpdatedBy": "am"})
    out = conversion.convert_demands(base, _policy(base, lead_shift_rule="FixedLT"))
    rows = _rows(out)
    assert rows["CD1|S1"]["AllocMonth"] == "2026-12" and rows["CD1|S1"]["Note"] == "AM moved"
    assert rows["CD1|S2"]["AllocMonth"] == "2026-09"


def test_tail_extend_fixed_months_and_snp_lead_time(H):
    store, base = _conv_store(H)
    out = conversion.convert_demands(base, _policy(base, tail_extend_rule="LastMonth", tail_extend_months=2))
    rows = _rows(out)
    assert set(rows) == {"CD1|S1", "CD1|S2", "CD1|S1|+1", "CD1|S1|+2", "CD1|S2|+1", "CD1|S2|+2"}
    assert rows["CD1|S1|+1"]["AllocMonth"] == "2026-12" and rows["CD1|S1|+2"]["AllocMonth"] == "2027-01"
    assert rows["CD1|S1|+2"]["AllocatedQty"] == 6000.0 and rows["CD1|S2|+1"]["AllocatedQty"] == 4000.0
    assert rows["CD1|S1|+1"]["Note"] == "tail_extend +1 from 2026-11" and rows["CD1|S1|+1"]["Status"] == "Draft"
    assert out["stats"]["rules"]["tail_rows"] == 4
    # SNPLeadTime: S1 lead 70 days -> ceil(70/30) = 3 months; S2 has no lead -> nothing
    ps = store.table("PartSource")
    ps.set(ps.idx_of("AUTO-S1@F1"), "FixedLeadTime", 70)
    out = conversion.convert_demands(base, _policy(base, tail_extend_rule="SNPLeadTime"))
    rows = _rows(out)
    assert {k for k in rows if "+" in k} == {"CD1|S1|+1", "CD1|S1|+2", "CD1|S1|+3"}
    assert rows["CD1|S1|+3"]["AllocMonth"] == "2027-02"


def test_actualization_replaces_past_months_with_booked_orders(H):
    store, base = _conv_store(H)
    idm = store.table("IndependentDemand")
    for n, (q, due) in enumerate(((900.0, "2026-11-05"), (600.0, "2026-11-20"), (123.0, "2026-12-01"))):
        idm.append({"id": f"O{n}", "Id": f"O{n}", "Line": "1", "Site": "F1", "PartName": "S1", "Customer": "KA-1",
                    "OrderType": "Order", "OrderPriority": 1, "DueDate": due, "RequestDate": due,
                    "Quantity": q, "Status": "Open"})
    # cutoff after November: S1's 2026-11 allocation becomes the 1,500 booked; S2 has no orders -> 0
    out = conversion.convert_demands(base, _policy(base, actualize_rule="Cutoff", actualize_cutoff="2026-12-01"))
    rows = _rows(out)
    assert rows["CD1|S1"]["AllocatedQty"] == 1500.0 and rows["CD1|S1"]["RequestedQty"] == 6000.0
    assert rows["CD1|S1"]["AllocatedWafers"] == 4            # 1500 x 15 / 6000 = 3.75 -> Up 4
    assert rows["CD1|S2"]["AllocatedQty"] == 0.0 and rows["CD1|S2"]["AllocatedWafers"] == 0
    assert rows["CD1|S1"]["Note"].startswith("actualized 6000 -> 1500 (orders 1500, cutoff 2026-12-01)")
    assert out["stats"]["rules"]["actualized"] == 2
    # cutoff inside November: the month is not fully past, nothing changes
    out = conversion.convert_demands(base, _policy(base, actualize_rule="Cutoff", actualize_cutoff="2026-11-15"))
    assert _rows(out)["CD1|S1"]["AllocatedQty"] == 6000.0
    # blank cutoff = today (2026-10-08): November is in the future, nothing changes
    out = conversion.convert_demands(base, _policy(base, actualize_rule="Cutoff", actualize_cutoff=""))
    assert _rows(out)["CD1|S1"]["AllocatedQty"] == 6000.0 and TODAY < "2026-11-01"


def test_publish_expansions_day_split_and_rhjd_copy():
    rows = [{"id": "FD-s1-JD_Current-KA-1-JDP-1-2026-11", "Category": "JD_Current", "CustomerId": "KA-1",
             "CustomerSite": "DummyDC", "PartName": "JDP-1", "PartSite": "TW", "Date": "2026-11-01",
             "Quantity": 3000.0, "DemandType": "Forecast", "InputUoM": "EA", "UoMQuantity": 31}]
    pol = {"publish_category": "JD_Current", "day_split_rule": "Off", "rhjd_category": ""}
    same, st = cdjd.expand_publish_rows(rows, pol, "s1")
    assert same == rows and st == {"day_rows": 0, "rhjd_rows": 0}
    daily, st = cdjd.expand_publish_rows(rows, {**pol, "day_split_rule": "Daily"}, "s1")
    assert len(daily) == 30 and st["day_rows"] == 30
    assert daily[0]["Date"] == "2026-11-01" and daily[-1]["Date"] == "2026-11-30"
    assert daily[0]["id"] == "FD-s1-JD_Current-KA-1-JDP-1-2026-11-D01"
    assert round(sum(r["Quantity"] for r in daily), 6) == 3000.0 and sum(r["UoMQuantity"] for r in daily) == 31
    assert daily[0]["UoMQuantity"] == 1 and daily[-1]["UoMQuantity"] == 2
    both, st = cdjd.expand_publish_rows(rows, {**pol, "rhjd_category": "RHJD_Current"}, "s1")
    assert len(both) == 2 and st["rhjd_rows"] == 1
    assert both[1]["Category"] == "RHJD_Current" and both[1]["id"] == "FD-s1-RHJD_Current-KA-1-JDP-1-2026-11"
    assert both[1]["Quantity"] == 3000.0 and both[0] == rows[0]


def test_knobs_are_registered_with_off_defaults():
    from data.knobs import KNOBS
    names = {"ConversionPolicy.CustomerFilter": "All", "ConversionPolicy.LeadShiftRule": "Off",
             "ConversionPolicy.TailExtendRule": "Off", "ConversionPolicy.TailExtendMonths": 0,
             "ConversionPolicy.ActualizeRule": "Off", "ConversionPolicy.ActualizeCutoff": None,
             "ConversionPolicy.DaySplitRule": "Off", "ConversionPolicy.RhjdCategory": ""}
    for n, d in names.items():
        assert n in KNOBS and KNOBS[n].default == d and KNOBS[n].table == "ConversionPolicy", n
    assert set(registry.CONTROL_SCHEMA["ConversionPolicy"]) >= {"customer_filter", "lead_shift_rule",
                                                                "tail_extend_rule", "tail_extend_months",
                                                                "actualize_rule", "actualize_cutoff",
                                                                "day_split_rule", "rhjd_category"}


def test_reconcile_columns_adds_what_a_newer_schema_has(H):
    """A snapshot from an older build: ConversionPolicy without the §56.4
    columns, Customer without InOut -> both appear as None cells on load."""
    import dbstore
    store, base = _conv_store(H)
    registry.seed_control(store)                 # the control tables exist in a loaded store
    cp = store.table("ConversionPolicy")
    for col in ("customer_filter", "rhjd_category"):
        cp.colnames.remove(col)
        del cp.cols[col]
    cu = store.table("Customer")
    cu.colnames.remove("InOut")
    del cu.cols["InOut"]
    added = dbstore.reconcile_columns(store)
    assert added["ConversionPolicy"] == ["customer_filter", "rhjd_category"] and added["Customer"] == ["InOut"]
    assert cp.cols["customer_filter"] == [None] * cp.n and "InOut" in cu.cols
    assert dbstore.reconcile_columns(store) == {}
    # the policy still resolves to the Off defaults
    pol = conversion.load_policy(base)
    assert pol["customer_filter"] == "All" and pol["rhjd_category"] == ""
