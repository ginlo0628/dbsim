"""data/import_xlsx: a Maestro worksheet export becomes a planable Store.

The fixture writes a tiny export in the real layout (namespaced headers, a
``Settings_Variables`` sheet with the data date in A1, one ``_TableMap``
workbook) so the loader is exercised on the same shapes the real folder has.
"""
import datetime as dt

import pytest

openpyxl = pytest.importorskip("openpyxl")

from core.scenario import Scenario  # noqa: E402
from core.store import Store  # noqa: E402
from data import import_xlsx as ix  # noqa: E402

SETTINGS = [("7/23/2026", None), ("4:46 PM", None), (None, None)]


def _book(path, title, header, rows, tablemap=None):
    wb = openpyxl.Workbook()
    ws = wb.active
    if tablemap:
        ws.title = "_TableMap"
        ws.append([tablemap[0], tablemap[1]])
        ws = wb.create_sheet(title)
    else:
        ws.title = title
    ws.append(header)
    for r in rows:
        ws.append(r)
    sv = wb.create_sheet("Settings_Variables")
    for r in SETTINGS:
        sv.append(list(r))
    wb.save(path)


@pytest.fixture
def export(tmp_path):
    d = dt.datetime(2026, 8, 28)
    _book(tmp_path / "Part_0723.xlsx", "Part (Mfg)",
          ["Name", "Mfg::Site.Core::Value", "Description", "Type.Value", "UnitOfMeasure.Value",
           "Tsmc::GrossDiePerWafer", "ProductGroup1", "Tsmc::TM6", "Tsmc::StageSegmentL1",
           "ReferencePart.Value"],
          [["P-A", "S1", "top", "T_MPS", "EA", 500, "G1", "TM6A", "AS", "REF"],
           ["P-B", "S1", "comp", "T_Buy", "WF", 500, "G1", "TM6A", "WF", "REF"],
           ["P-C", "S2", "cfg", "T_Config", "EA", 500, "G2", "TM6B", None, "REF"],
           ["P-D", "S1", "dead", "T_Inactive", "EA", 500, "G1", "TM6A", "AS", "REF"],
           ["P-A", "S1", "dup", "T_MPS", "EA", 500, "G1", "TM6A", "AS", "REF"]])
    _book(tmp_path / "PartSource_0723.xlsx", "PartSource (Mfg)",
          ["Part.Name", "Mfg::Part.Mfg::Site.Core::Value", "Source.Supplier.Id", "Source.ID",
           "Type.Value", "TransferPart.Name", "Mfg::TransferPart.Mfg::Site.Core::Value",
           "Priority", "FixedLeadTime", "Yield", "OrderPolicy.Value", "EffectiveInDate"],
          [["P-A", "S1", "SUP1", "SRC1", "Make", None, None, 1, 10, 0.95, "AfterPTF", d],
           ["P-B", "S1", "SUP1", "SRC1", "Buy", None, None, 1, 5, 1.0, "AfterPTF", None],
           ["P-A", "S1", "SUP9", "SRC9", "Disable", None, None, 2, 10, 1.0, "Disable", None],
           ["P-X", "S1", "SUP1", "SRC1", "Make", None, None, 1, 10, 1.0, "AfterPTF", None]])
    _book(tmp_path / "Bill Of Material.xlsx", "BillOfMaterial (Mfg)",
          ["Assembly.Name", "Mfg::Assembly.Mfg::Site.Core::Value", "Component.Name",
           "Mfg::Component.Mfg::Site.Core::Value", "QuantityPer", "Scrap", "Type.Value",
           "OptionRatio", "Alternate.Value"],
          [["P-A", "S1", "P-B", "S1", 2, 0, "Normal", None, "Primary"],
           ["P-A", "S1", "P-Z", "S1", 1, 0, "Normal", None, "Primary"],
           ["P-A", "S1", "P-A", "S1", 1, 0, "Normal", None, "Primary"]])
    _book(tmp_path / "IndependentDemand.xlsx", "IndependentDemand (Mfg)",
          ["Line", "Order.Id", "Mfg::Part.Mfg::Site.Core::Value", "Mfg::Order.Mfg::Site.Core::Value",
           "Order.Type.Value", "Order.Customer.Id", "Part.Name", "OrderPriority.Value", "DueDate",
           "RequestDate", "Quantity", "ShippedQty", "Status.Value", "Tsmc::TotalBookedQty"],
          [[1, "O1", "S1", "S1", "CASD_Booked", "C1", "P-A", "High", d, None, 0, 100, "Current", 100],
           [1, "O2", "S1", "S1", "CASD_Booked", "C1", "P-A", "High", d, None, 0, 30, "Current", 50],
           [1, "O3", "S1", "S1", "CASD_Booked", "C1", "P-A", "High", d, None, 7, 0, "Current", 7]])
    _book(tmp_path / "Forecast Detail.xlsx", "ForecastDetail (Mfg)",
          ["Header.Category.Value", "Header.PartCustomer.Customer.Id", "Header.PartCustomer.Part.Name",
           "Mfg::Header.Mfg::PartCustomer.Mfg::Part.Mfg::Site.Core::Value",
           "Mfg::Header.Mfg::PartCustomer.Mfg::Customer.Mfg::Site.Core::Value", "Id", "Date",
           "Quantity", "Tsmc::InputUoM.Mfg::Value"],
          [["JD_Current", "C1", "P-A", "S1", "DC", 1, dt.datetime(2026, 9, 1), 40, "EA"]])
    _book(tmp_path / "Sched Receipt.xlsx", "ScheduledReceipt (Mfg)",
          ["Order.Id", "Mfg::Order.Mfg::Site.Core::Value", "Order.Type.Value",
           "PartSource.Source.Supplier.Id", "Line", "Status.Value", "Part.Name", "StartDate",
           "DueDate", "Quantity", "ExpiryDate"],
          [["R1", "S1", "FECASD", "SUP1", 1, "Remained", "P-B", None, d, 12, None]])
    _book(tmp_path / "On Hand.xlsx", "OnHand (Mfg)",
          ["Part.Name", "Mfg::Part.Mfg::Site.Core::Value", "Type.Value", "Location.Id", "Quantity",
           "ExpiryDate"],
          [["P-B", "S1", "Non-Resv", "L1", 3, "Future"]])
    _book(tmp_path / "Customer.xlsx", "Customer (Mfg)",
          ["Id", "Name", "Mfg::Site.Core::Value", "Region.Id", "CustomerGroup.Id"],
          [["C1", "Cust", "DC", "APAC", "KEY"]])
    _book(tmp_path / "SNPtoJDPtoCASDP.xlsx", "SNPtoJDPtoCASDP (Tsmc)",
          ["Tsmc::TM6.Mfg::Value", "Tsmc::SNP.Mfg::Value", "Tsmc::JDP.Mfg::Value", "Tsmc::CASDP.Mfg::Value"],
          [["TM6A", "P-A", "J1", "P-C"]])
    _book(tmp_path / "SNPTimePhasedYieldValue.xlsx", "SNPTimePhasedYieldValue (Tsmc)",
          ["Tsmc::PartSource.Mfg::Part.Mfg::Name", "Tsmc::PartSource.Mfg::BaseKey",
           "Tsmc::PartSource.Mfg::Part.Mfg::Site.Core::Value", "YieldItem", "Yield", "EffectiveInDate"],
          [["P-A", "k", "S1", "AS_Test", 0.97, dt.datetime(2026, 7, 1)]])
    _book(tmp_path / "SNPTimePhasedLeadTimeValue.xlsx", "SNPTimePhasedLeadTimeValue",
          ["Tsmc::PartSource.Mfg::Part.Mfg::Name", "Tsmc::PartSource.Mfg::BaseKey",
           "Tsmc::PartSource.Mfg::Part.Mfg::Site.Core::Value", "CycleTimeElement", "CycleTime",
           "EffectiveInDate"],
          [["P-A", "k", "S1", "Normal_Manuf_CT", 12, dt.datetime(2026, 7, 1)],
           ["P-A", "k", "S1", "ConsignedLeadTime", 3, dt.datetime(2026, 7, 1)]],
          tablemap=("SNPTimePhasedLeadTimeValue", "SNPTimePhasedLeadTimeValue (Tsmc)"))
    _book(tmp_path / "Calendar Date_0723.xlsx", "CalendarDate (Core)",
          ["Calendar.Value", "DisplayValue", "Value"],
          [["28DaysPlanningCalendar", "P1", dt.datetime(2026, 7, 28)]])
    _book(tmp_path / "Supplier.xlsx", "Supplier (Mfg)", ["Id", "Name"], [["SUP1", "x"]])
    return tmp_path


def test_header_normalisation_strips_namespaces_and_value_suffix():
    assert ix.norm_header("Mfg::Part.Mfg::Site.Core::Value") == "Part.Site"
    assert ix.norm_header("Type.Value") == "Type"
    assert ix.norm_header("Tsmc::TotalBookedQty") == "TotalBookedQty"
    assert ix.norm_header("Tsmc::TM6.Mfg::Value") == "TM6"
    assert ix.norm_header("Mfg::Header.Mfg::PartCustomer.Mfg::Part.Mfg::Site.Core::Value") \
        == "Header.PartCustomer.Part.Site"


def test_iso_handles_datetime_strings_and_future():
    assert ix.iso(dt.datetime(2026, 8, 28, 13, 5)) == "2026-08-28"
    assert ix.iso("2026-08-28 00:00:00") == "2026-08-28"
    assert ix.iso("7/23/2026") == "2026-07-23"
    assert ix.iso("Future") is None and ix.iso(None) is None


def test_scan_finds_tables_by_sheet_title_and_tablemap(export):
    found = ix.scan_folder(export)
    assert {"Part", "PartSource", "BillOfMaterial", "IndependentDemand", "ForecastDetail",
            "ScheduledReceipt", "OnHand", "Customer", "SNPtoJDPtoCASDP", "SNPTimePhasedYieldValue",
            "SNPTimePhasedLeadTimeValue", "CalendarDate", "Supplier"} <= set(found)


def test_load_folder_maps_types_skips_with_reasons_and_reports(export):
    store = Store()
    gen = ix.load_folder(store, export)
    rep = gen["import"]
    assert gen["data_date"] == "2026-07-23"

    part = store.table("Part")
    assert part.n == 4 and rep["tables"]["Part"]["skipped"] == {"duplicate_name_site": 1}
    types = {part.get(i, "Name"): part.get(i, "Type") for i in range(part.n)}
    assert types == {"P-A": "Make", "P-B": "Buy", "P-C": "Config", "P-D": "Inactive"}
    assert part.idx_of("P-A@S1") is not None
    assert part.get(part.idx_of("P-A@S1"), "AdjustedGrossDiePerWafer") == 500

    assert store.table("Site").n == 2
    ps = rep["tables"]["PartSource"]
    assert ps["loaded"] == 2 and ps["skipped"] == {"type_Disable": 1, "part_not_in_Part": 1}
    bom = rep["tables"]["BillOfMaterial"]
    assert bom["loaded"] == 1 and bom["skipped"] == {"component_not_in_Part": 1, "self_loop": 1}

    dem = rep["tables"]["IndependentDemand"]
    assert dem["loaded"] == 2 and dem["skipped"] == {"open_qty_zero": 1}
    td = store.table("IndependentDemand")
    qtys = sorted(td.get(i, "Quantity") for i in range(td.n))
    assert qtys == [7.0, 20.0]                      # 50 booked - 30 shipped, and an explicit 7
    assert all(td.get(i, "DueDate") == "2026-08-28" for i in range(td.n))

    oh = store.table("OnHand")
    assert oh.n == 1 and oh.get(0, "ExpiryDate") is None and oh.get(0, "Quantity") == 3.0
    assert store.table("ScheduledReceipt").get(0, "Type") == "FECASD"
    assert store.table("YieldValue").n == 1
    lt = rep["tables"]["SNPTimePhasedLeadTimeValue"]
    assert lt["loaded"] == 1 and lt["skipped"] == {"element_not_Normal_Manuf_CT": 1}
    assert store.table("Calendar").get(0, "Date") == "2026-07-28"
    assert "Supplier" in rep["no_target"]
    for k in ("parts", "boms", "demands", "forecast", "supplies", "sources", "onhand", "sites",
              "customers", "product_groups", "ms"):
        assert k in gen


def test_loaded_store_plans_end_to_end(export):
    from data.registry import seed_control
    from engine.incremental import IncrementalPlanner
    store = Store()
    ix.load_folder(store, export)
    seed_control(store)
    sc = Scenario(store)
    ip = IncrementalPlanner(sc, "2026-07-23")
    res = ip.full()
    assert set(res.nodes) >= {"P-A@S1", "P-B@S1"}
    assert res.summary()["planned"] >= 1              # demand on P-A drives orders
    pt = store.table("PartType")
    assert {pt.get(i, "value") for i in range(pt.n)} == {"Make", "Buy", "Config", "Inactive"}
