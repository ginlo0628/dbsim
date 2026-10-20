"""Load a Maestro worksheet export (one .xlsx per table) into the DeltaSim Store.

The export is what the Maestro web client writes from a worksheet: one workbook
per table, the data on the first sheet (title ``"Part (Mfg)"``,
``"SNPBOMTree (Tsmc)"`` ...), a ``Settings_Variables`` sheet with the export
date in A1, sometimes a ``_TableMap`` sheet. Column headers carry namespaces
and property paths (``Mfg::Part.Mfg::Site.Core::Value`` == Part.Site).

``load_folder(store, folder)`` fills the SCHEMA tables the engine reads and
returns the same stats dict ``data.synth.generate`` returns, plus an
``import`` report: per table, rows read / loaded / skipped (by reason), the
export's data date, and referential checks against Part. Nothing is printed;
callers decide what to show. Rows are never silently dropped -- every skip is
counted under a reason.

Rules that are judgment calls (confirm with the data owner):
  * Part.Type ``T_MPS`` -> Make, ``T_Buy`` -> Buy, ``T_Config`` -> Config,
    ``T_Inactive`` -> Inactive (the engine's processing-rule seeds are keyed on
    these names, data/registry.py ``_PROCESSING``).
  * PartSource rows of Type ``Disable`` are not loaded (the engine has no such
    source type; they are inactive sources).
  * IndependentDemand.Quantity is the OPEN quantity: when the export's
    Quantity is 0/blank it is derived as TotalBookedQty - ShippedQty. Rows whose
    open quantity is 0 are skipped (``skip_zero_demand``), because a zero
    order plans nothing and only costs memory.
  * OnHand.ExpiryDate ``"Future"`` means no expiry -> None.
  * SNPTimePhasedLeadTimeValue keeps only CycleTimeElement ``Normal_Manuf_CT``.
  * Tables with no DeltaSim target (Supplier, Source, SNPBOMTree, ShiftMonth,
    ...) are reported under ``no_target`` and left for later waves.
"""
from __future__ import annotations

import datetime as _dt
import re
import time
from pathlib import Path

META_SHEETS = {"Settings_Variables", "_TableMap"}
_NS = re.compile(r"\b[A-Za-z]+::")
_PART_TYPE = {"T_MPS": "Make", "T_Buy": "Buy", "T_Config": "Config", "T_Inactive": "Inactive"}

# export table name -> loader name (None: known, intentionally not loaded)
NO_TARGET = {
    "Supplier", "Source", "PartCustomer", "HistoricalDemandCategory",
    "HistoricalDemandHeader", "DemandType", "OrderPolicy", "PlanningCalendars",
    "SNPBOMTree", "ShiftMonth", "TimePhasedYield",
    "TimePhasedPartSourceLeadTime", "Calendar",
}


# --------------------------------------------------------------------------
# cell helpers
# --------------------------------------------------------------------------
def norm_header(h) -> str:
    """``Mfg::Part.Mfg::Site.Core::Value`` -> ``Part.Site``; ``Type.Value`` -> ``Type``."""
    s = _NS.sub("", str(h or "")).strip()
    if s.endswith(".Value"):
        s = s[: -len(".Value")]
    return s


def iso(v):
    """Excel cell -> 'YYYY-MM-DD' or None. 'Future' (no expiry) -> None."""
    if v is None or v == "":
        return None
    if isinstance(v, _dt.datetime):
        return v.date().isoformat()
    if isinstance(v, _dt.date):
        return v.isoformat()
    s = str(v).strip()
    if not s or s.lower() in ("future", "none", "null"):
        return None
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return s[:10]
    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})", s)         # M/D/YYYY (Settings sheet)
    if m:
        return f"{int(m.group(3)):04d}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
    return s[:10]


def num(v, default=None):
    if v is None or v == "":
        return default
    if isinstance(v, bool):
        return float(v)
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def text(v):
    if v is None:
        return None
    s = str(v).strip()
    return s or None


# --------------------------------------------------------------------------
# workbook access
# --------------------------------------------------------------------------
def _table_name_of(wb) -> str:
    """The export table a workbook holds, from ``_TableMap`` or the data sheet title."""
    if "_TableMap" in wb.sheetnames:
        ws = wb["_TableMap"]
        first = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())
        if len(first) >= 2 and first[1]:
            return str(first[1]).split(" (")[0].replace(" ", "")
    for ws in wb.worksheets:
        if ws.title not in META_SHEETS:
            return ws.title.split(" (")[0].replace(" ", "")
    return ""


def _data_sheet(wb):
    for ws in wb.worksheets:
        if ws.title not in META_SHEETS:
            return ws
    return None


def _data_date(wb):
    if "Settings_Variables" not in wb.sheetnames:
        return None
    ws = wb["Settings_Variables"]
    first = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())
    return iso(first[0]) if first else None


def scan_folder(folder) -> dict:
    """{export table name: Path} for every .xlsx in ``folder`` (non-recursive)."""
    from openpyxl import load_workbook
    out = {}
    for p in sorted(Path(folder).glob("*.xlsx")):
        if p.name.startswith("~$"):
            continue
        wb = load_workbook(p, read_only=True, data_only=True)
        try:
            name = _table_name_of(wb)
        finally:
            wb.close()
        if name:
            out[name] = p
    return out


def read_rows(path):
    """Yield dict rows (normalised header -> cell) from the data sheet of ``path``.
    Also returns the export date through the generator's return value."""
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        ws = _data_sheet(wb)
        if ws is None:
            return
        it = ws.iter_rows(values_only=True)
        hdr = [norm_header(h) for h in next(it, ())]
        for raw in it:
            if raw is None or all(v is None or v == "" for v in raw):
                continue
            yield {h: v for h, v in zip(hdr, raw) if h}
    finally:
        wb.close()


# --------------------------------------------------------------------------
# the load
# --------------------------------------------------------------------------
class _Report:
    def __init__(self):
        self.tables = {}
        self.no_target = []
        self.missing = []
        self.data_date = None

    def table(self, name):
        return self.tables.setdefault(name, {"read": 0, "loaded": 0, "skipped": {}})

    def skip(self, name, reason, n=1):
        t = self.table(name)
        t["skipped"][reason] = t["skipped"].get(reason, 0) + n

    def as_dict(self):
        return {"tables": self.tables, "no_target": sorted(self.no_target),
                "missing": sorted(self.missing), "data_date": self.data_date}


def load_folder(store, folder, *, skip_zero_demand=True, skip_disabled_sources=True,
                demand_rule="open") -> dict:
    """Fill ``store`` from the export in ``folder``; return generate()-shaped stats.

    ``demand_rule`` (section 69.11): ``open`` loads IndependentDemand with the
    open quantity (Quantity, else TotalBookedQty - ShippedQty; zero rows are
    skipped); ``booked_future`` loads TotalBookedQty for every order due on or
    after the data date and skips earlier ones as shipped history -- for an
    export whose ShippedQty always equals TotalBookedQty (Sample 0723)."""
    from data.schema import create_tables
    t0 = time.perf_counter()
    folder = Path(folder)
    if not folder.is_dir():
        raise FileNotFoundError(f"dataset folder not found: {folder}")
    create_tables(store)
    rep = _Report()
    found = scan_folder(folder)

    # the data date comes from any workbook's Settings sheet (they share it)
    from openpyxl import load_workbook
    for p in found.values():
        wb = load_workbook(p, read_only=True, data_only=True)
        try:
            rep.data_date = _data_date(wb)
        finally:
            wb.close()
        if rep.data_date:
            break

    T = store.table
    counters = {}

    def next_id(prefix, width):
        counters[prefix] = counters.get(prefix, 0) + 1
        return f"{prefix}{counters[prefix]:0{width}d}"

    # ---- Part (nodes) ------------------------------------------------------
    nodes = set()
    sites = {}
    if "Part" not in found:
        raise FileNotFoundError("the export has no Part workbook; nothing can be loaded")
    tp = T("Part")
    for r in read_rows(found["Part"]):
        rep.table("Part")["read"] += 1
        name, site = text(r.get("Name")), text(r.get("Site"))
        if not name or not site:
            rep.skip("Part", "missing_name_or_site")
            continue
        key = (name, site)
        if key in nodes:
            rep.skip("Part", "duplicate_name_site")
            continue
        nodes.add(key)
        sites.setdefault(site, 0)
        sites[site] += 1
        raw_type = text(r.get("Type")) or ""
        ptype = _PART_TYPE.get(raw_type, raw_type[2:] if raw_type.startswith("T_") else raw_type)
        gdpw = num(r.get("GrossDiePerWafer"))
        tp.append({
            "id": f"{name}@{site}", "Name": name, "Site": site,
            "Description": text(r.get("Description")), "Type": ptype,
            "UnitOfMeasure": text(r.get("UnitOfMeasure")),
            "ProductFamily": text(r.get("ProductFamily")),
            "ProductGroup1": text(r.get("ProductGroup1")),
            "TM6": text(r.get("TM6")), "StageSegmentL1": text(r.get("StageSegmentL1")),
            "GrossDiePerWafer": gdpw, "AdjustedGrossDiePerWafer": gdpw,
            "ReferencePart": text(r.get("ReferencePart")),
            "BeforeForecastInterval": num(r.get("BeforeForecastInterval")),
            "AfterForecastInterval": num(r.get("AfterForecastInterval")),
            "IncrementalRule": text(r.get("IncrementalRule")),
            "SafetyStockPolicy": text(r.get("SafetyStockPolicy")),
        })
        rep.table("Part")["loaded"] += 1

    def has_node(name, site):
        return (name, site) in nodes

    # ---- Site (derived: the export has no Site workbook) ------------------
    ts = T("Site")
    for s in sorted(sites):
        ts.append({"id": s, "Value": s, "Description": None, "Region": None,
                   "Type": None, "Calendar": None})
    rep.table("Site")["read"] = rep.table("Site")["loaded"] = ts.n
    rep.skip("Site", "derived_from_Part", 0)

    # ---- Customer ----------------------------------------------------------
    if "Customer" in found:
        tc = T("Customer")
        for r in read_rows(found["Customer"]):
            rep.table("Customer")["read"] += 1
            cid = text(r.get("Id"))
            if not cid:
                rep.skip("Customer", "missing_id")
                continue
            tc.append({"id": cid, "Id": cid, "Name": text(r.get("Name")),
                       "Site": text(r.get("Site")), "Region": text(r.get("Region.Id")),
                       "Group": text(r.get("CustomerGroup.Id"))})
            rep.table("Customer")["loaded"] += 1

    # ---- PartSource ----------------------------------------------------------
    if "PartSource" in found:
        tps = T("PartSource")
        for r in read_rows(found["PartSource"]):
            rep.table("PartSource")["read"] += 1
            name, site = text(r.get("Part.Name")), text(r.get("Part.Site"))
            if not has_node(name, site):
                rep.skip("PartSource", "part_not_in_Part")
                continue
            typ = text(r.get("Type"))
            if skip_disabled_sources and typ == "Disable":
                rep.skip("PartSource", "type_Disable")
                continue
            tps.append({
                "id": next_id("PS", 7), "PartName": name, "Site": site,
                "SupplierId": text(r.get("Source.Supplier.Id")),
                "SourceId": text(r.get("Source.ID")), "Type": typ,
                "TransferPartName": text(r.get("TransferPart.Name")),
                "TransferPartSite": text(r.get("TransferPart.Site")),
                "Priority": num(r.get("Priority")),
                "FixedLeadTime": num(r.get("FixedLeadTime")),
                "DockToStockLeadTime": num(r.get("DockToStockLeadTime")),
                "MinimumQty": num(r.get("MinimumQty")), "MultipleQty": num(r.get("MultipleQty")),
                "MaximumQty": num(r.get("MaximumQty")), "Yield": num(r.get("Yield")),
                "OrderPolicy": text(r.get("OrderPolicy")),
                "EffectiveInDate": iso(r.get("EffectiveInDate")),
                "EffectiveOutDate": iso(r.get("EffectiveOutDate")),
                "PlanningTimeFence": num(r.get("PlanningTimeFence")),
            })
            rep.table("PartSource")["loaded"] += 1

    # ---- BillOfMaterial -------------------------------------------------------
    if "BillOfMaterial" in found:
        tb = T("BillOfMaterial")
        for r in read_rows(found["BillOfMaterial"]):
            rep.table("BillOfMaterial")["read"] += 1
            a, asite = text(r.get("Assembly.Name")), text(r.get("Assembly.Site"))
            c, csite = text(r.get("Component.Name")), text(r.get("Component.Site"))
            if not has_node(a, asite):
                rep.skip("BillOfMaterial", "assembly_not_in_Part")
                continue
            if not has_node(c, csite):
                rep.skip("BillOfMaterial", "component_not_in_Part")
                continue
            if (a, asite) == (c, csite):
                rep.skip("BillOfMaterial", "self_loop")
                continue
            tb.append({
                "id": next_id("B", 8), "AssemblyName": a, "AssemblySiteValue": asite,
                "ComponentName": c, "ComponentSiteValue": csite,
                "QuantityPer": num(r.get("QuantityPer"), 1.0), "Scrap": num(r.get("Scrap")),
                "Type": text(r.get("Type")), "OptionRatio": num(r.get("OptionRatio")),
                "Alternate": text(r.get("Alternate")),
                "EffectiveInDate": iso(r.get("EffectiveInDate")),
                "EffectiveOutDate": iso(r.get("EffectiveOutDate")),
                "SubstituteGroup": text(r.get("SubstituteGroup")),
                "SubstitutionSequence": num(r.get("SubstitutionSequence")),
            })
            rep.table("BillOfMaterial")["loaded"] += 1

    # ---- IndependentDemand ----------------------------------------------------
    if "IndependentDemand" in found:
        td = T("IndependentDemand")
        for r in read_rows(found["IndependentDemand"]):
            rep.table("IndependentDemand")["read"] += 1
            name, site = text(r.get("Part.Name")), text(r.get("Part.Site"))
            if not has_node(name, site):
                rep.skip("IndependentDemand", "part_not_in_Part")
                continue
            qty = num(r.get("Quantity"), 0.0) or 0.0
            if demand_rule == "booked_future":
                due = iso(r.get("DueDate"))
                if rep.data_date and due and due < rep.data_date:
                    rep.skip("IndependentDemand", "shipped_history")
                    continue
                qty = num(r.get("TotalBookedQty"), 0.0) or qty
            elif qty == 0:
                booked, shipped = num(r.get("TotalBookedQty"), 0.0), num(r.get("ShippedQty"), 0.0)
                qty = max(0.0, (booked or 0.0) - (shipped or 0.0))
            if skip_zero_demand and qty <= 0:
                rep.skip("IndependentDemand", "open_qty_zero")
                continue
            td.append({
                "id": next_id("D", 7), "Id": text(r.get("Order.Id")), "Line": text(r.get("Line")) or "1",
                "Site": site, "PartName": name, "Customer": text(r.get("Order.Customer.Id")),
                "OrderType": text(r.get("Order.Type")), "OrderPriority": text(r.get("OrderPriority")),
                "DueDate": iso(r.get("DueDate")), "RequestDate": iso(r.get("RequestDate")),
                "Quantity": qty, "Status": text(r.get("Status")), "Pool": None,
            })
            rep.table("IndependentDemand")["loaded"] += 1

    # ---- ForecastDetail --------------------------------------------------------
    if "ForecastDetail" in found:
        tf = T("ForecastDetail")
        for r in read_rows(found["ForecastDetail"]):
            rep.table("ForecastDetail")["read"] += 1
            name = text(r.get("Header.PartCustomer.Part.Name"))
            site = text(r.get("Header.PartCustomer.Part.Site"))
            if not has_node(name, site):
                rep.skip("ForecastDetail", "part_not_in_Part")
                continue
            qty = num(r.get("Quantity"), 0.0) or 0.0
            if demand_rule == "booked_future":
                fdate = iso(r.get("Date"))
                if rep.data_date and fdate and fdate < rep.data_date:
                    rep.skip("ForecastDetail", "forecast_history")
                    continue
            tf.append({
                "id": next_id("F", 7), "Category": text(r.get("Header.Category")),
                "CustomerId": text(r.get("Header.PartCustomer.Customer.Id")),
                "CustomerSite": text(r.get("Header.PartCustomer.Customer.Site")),
                "PartName": name, "PartSite": site, "Date": iso(r.get("Date")),
                "Quantity": qty, "DemandType": None,
                "InputUoM": text(r.get("InputUoM")), "UoMQuantity": qty,
            })
            rep.table("ForecastDetail")["loaded"] += 1

    # ---- ScheduledReceipt --------------------------------------------------------
    if "ScheduledReceipt" in found:
        tsr = T("ScheduledReceipt")
        for r in read_rows(found["ScheduledReceipt"]):
            rep.table("ScheduledReceipt")["read"] += 1
            name, site = text(r.get("Part.Name")), text(r.get("Order.Site"))
            if not has_node(name, site):
                rep.skip("ScheduledReceipt", "part_not_in_Part")
                continue
            tsr.append({
                "id": next_id("SUP", 7), "Id": text(r.get("Order.Id")), "Line": text(r.get("Line")) or "1",
                "Site": site, "Type": text(r.get("Order.Type")), "PartName": name,
                "Status": text(r.get("Status")),
                "Supplier": text(r.get("PartSource.Source.Supplier.Id")),
                "StartDate": iso(r.get("StartDate")), "DueDate": iso(r.get("DueDate")),
                "Quantity": num(r.get("Quantity"), 0.0), "ExpiryDate": iso(r.get("ExpiryDate")),
                "Pool": None,
            })
            rep.table("ScheduledReceipt")["loaded"] += 1

    # ---- OnHand ------------------------------------------------------------------
    if "OnHand" in found:
        toh = T("OnHand")
        for r in read_rows(found["OnHand"]):
            rep.table("OnHand")["read"] += 1
            name, site = text(r.get("Part.Name")), text(r.get("Part.Site"))
            if not has_node(name, site):
                rep.skip("OnHand", "part_not_in_Part")
                continue
            toh.append({
                "id": next_id("OH", 7), "PartName": name, "Site": site,
                "Type": text(r.get("Type")), "Location": text(r.get("Location.Id")),
                "Quantity": num(r.get("Quantity"), 0.0), "ExpiryDate": iso(r.get("ExpiryDate")),
                "Pool": None,
            })
            rep.table("OnHand")["loaded"] += 1

    # ---- Calendar (the export's CalendarDate is a 28-day PERIOD calendar) ----------
    if "CalendarDate" in found:
        tcal = T("Calendar")
        for r in read_rows(found["CalendarDate"]):
            rep.table("CalendarDate")["read"] += 1
            name, ds = text(r.get("Calendar")), iso(r.get("Value"))
            if not name or not ds:
                rep.skip("CalendarDate", "missing_name_or_date")
                continue
            tcal.append({"id": f"{name}:{ds}", "Name": name, "Date": ds, "Workday": 1})
            rep.table("CalendarDate")["loaded"] += 1
        rep.skip("CalendarDate", "note_period_calendar_not_workdays", 0)

    # ---- SNPtoJDPtoCASDP -------------------------------------------------------------
    if "SNPtoJDPtoCASDP" in found:
        tm = T("SNPtoJDPtoCASDP")
        for r in read_rows(found["SNPtoJDPtoCASDP"]):
            rep.table("SNPtoJDPtoCASDP")["read"] += 1
            tm.append({"id": next_id("MAP", 6), "TM6": text(r.get("TM6")), "SNP": text(r.get("SNP")),
                       "JDP": text(r.get("JDP")), "CASDP": text(r.get("CASDP"))})
            rep.table("SNPtoJDPtoCASDP")["loaded"] += 1

    # ---- SrcPartMappingToSNP (section 69.8) ------------------------------------------
    if "SrcPartMappingToSNP" in found:
        tsm = T("SrcPartMappingToSNP")
        for r in read_rows(found["SrcPartMappingToSNP"]):
            rep.table("SrcPartMappingToSNP")["read"] += 1
            src, snp = text(r.get("SrcPartID")), text(r.get("SNPName"))
            if not src or not snp:
                rep.skip("SrcPartMappingToSNP", "missing_src_or_snp")
                continue
            if tsm.idx_of(src) is not None:
                rep.skip("SrcPartMappingToSNP", "duplicate_src")
                continue
            tsm.append({"id": src, "SrcPartID": src, "SNPName": snp})
            rep.table("SrcPartMappingToSNP")["loaded"] += 1

    # ---- YieldValue <- SNPTimePhasedYieldValue ---------------------------------------
    if "SNPTimePhasedYieldValue" in found:
        ty = T("YieldValue")
        for r in read_rows(found["SNPTimePhasedYieldValue"]):
            rep.table("SNPTimePhasedYieldValue")["read"] += 1
            name, site = text(r.get("PartSource.Part.Name")), text(r.get("PartSource.Part.Site"))
            if not has_node(name, site):
                rep.skip("SNPTimePhasedYieldValue", "part_not_in_Part")
                continue
            yv, ds = num(r.get("Yield")), iso(r.get("EffectiveInDate"))
            if yv is None or not ds:
                rep.skip("SNPTimePhasedYieldValue", "missing_yield_or_date")
                continue
            ty.append({"id": next_id("YV", 7), "PartName": name, "Site": site,
                       "YieldItem": text(r.get("YieldItem")), "EffectiveDate": ds, "YieldValue": yv})
            rep.table("SNPTimePhasedYieldValue")["loaded"] += 1

    # ---- SNPTimePhasedLeadTimeValue ---------------------------------------------------
    if "SNPTimePhasedLeadTimeValue" in found:
        tl = T("SNPTimePhasedLeadTimeValue")
        for r in read_rows(found["SNPTimePhasedLeadTimeValue"]):
            rep.table("SNPTimePhasedLeadTimeValue")["read"] += 1
            if text(r.get("CycleTimeElement")) != "Normal_Manuf_CT":
                rep.skip("SNPTimePhasedLeadTimeValue", "element_not_Normal_Manuf_CT")
                continue
            name, site = text(r.get("PartSource.Part.Name")), text(r.get("PartSource.Part.Site"))
            if not has_node(name, site):
                rep.skip("SNPTimePhasedLeadTimeValue", "part_not_in_Part")
                continue
            lt, ds = num(r.get("CycleTime")), iso(r.get("EffectiveInDate"))
            if lt is None or not ds:
                rep.skip("SNPTimePhasedLeadTimeValue", "missing_ct_or_date")
                continue
            tl.append({"id": next_id("LT", 7), "PartName": name, "Site": site,
                       "EffectiveDate": ds, "LeadTime": lt})
            rep.table("SNPTimePhasedLeadTimeValue")["loaded"] += 1

    # ---- bookkeeping -------------------------------------------------------------------
    for name in found:
        if name in NO_TARGET:
            rep.no_target.append(name)
    for name in ("PartSource", "BillOfMaterial", "IndependentDemand", "ScheduledReceipt", "OnHand"):
        if name not in found:
            rep.missing.append(name)

    groups = {store.table("Part").cols["ProductGroup1"][i] for i in range(store.table("Part").n)}
    groups.discard(None)
    return {
        "parts": T("Part").n, "boms": T("BillOfMaterial").n, "demands": T("IndependentDemand").n,
        "forecast": T("ForecastDetail").n, "supplies": T("ScheduledReceipt").n,
        "sources": T("PartSource").n, "onhand": T("OnHand").n, "sites": T("Site").n,
        "customers": T("Customer").n, "product_maps": T("ProductToEDPart").n,
        "customer_demands": T("CustomerDemand").n, "snp_map": T("SNPtoJDPtoCASDP").n,
        "yield_values": T("YieldValue").n, "product_groups": len(groups),
        "constraints": T("Constraint").n, "source_constraints": T("SourceConstraint").n,
        "alternate_parts": T("AlternatePart").n,
        "ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "source": "xlsx", "folder": str(folder), "data_date": rep.data_date,
        "import": rep.as_dict(),
    }
