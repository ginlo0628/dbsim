"""Load a *plain* data set: workbooks whose sheets are named after SCHEMA
tables and whose header row holds the schema column names (CONTRACTS.md
section 70.1).

This is the format Capacity.xlsx (section 69.13) already uses for its five
sheets, generalised to every input table: a folder with one or more .xlsx
files; each sheet called ``Part``, ``PartSource``, ``BillOfMaterial``,
``IndependentDemand``, ``ScheduledReceipt``, ``OnHand``, ``Constraint`` ...
is appended to the table of that name. Columns the sheet does not have stay
None; columns the schema does not know are ignored (reported under
``unknown_columns``); a blank ``id`` is generated (``Part`` -> ``Name@Site``,
the others ``<prefix><n>``). Date cells become ISO strings.

A folder is a plain data set when one of its workbooks has a ``Part`` sheet
whose header holds ``Name`` and ``Site``. It is meant for hand-made scenario
data (the section 70 simulation scenarios) and for small test worlds -- a
Maestro export still goes through ``import_xlsx``, a PDM folder through
``import_tm32``.
"""
from __future__ import annotations

import datetime as _dt
import time
from pathlib import Path

from data.schema import SCHEMA, create_tables

_ID_PREFIX = {"PartSource": "PS", "BillOfMaterial": "B", "IndependentDemand": "D",
              "ForecastDetail": "F", "ScheduledReceipt": "SUP", "OnHand": "OH",
              "Constraint": "C", "ConstraintAvailable": "CAV", "SourceConstraint": "SC",
              "Allotment": "AL", "SNPtoJDPtoCASDP": "MAP", "Site": None, "Customer": None}
# sheets whose rows define nodes must land before the ones that reference them
_ORDER = ("Site", "Customer", "Part", "PartSource", "BillOfMaterial")


def _cell(col, v):
    if v is None:
        return None
    if isinstance(v, _dt.datetime):
        return v.date().isoformat()
    if isinstance(v, _dt.date):
        return v.isoformat()
    if isinstance(v, str):
        s = v.strip()
        return s if s != "" else None
    return v


def _sheets(path):
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        out = {}
        for name in wb.sheetnames:
            if name not in SCHEMA:
                continue
            it = wb[name].iter_rows(values_only=True)
            header = [str(c).strip() if c is not None else "" for c in next(it, ())]
            rows = [dict(zip(header, r)) for r in it if r is not None and not all(v is None for v in r)]
            out[name] = (header, rows)
        return out
    finally:
        wb.close()


def is_plain_folder(folder) -> bool:
    folder = Path(folder)
    if not folder.is_dir():
        return False
    for p in sorted(folder.glob("*.xlsx")):
        if p.name.startswith("~$"):
            continue
        try:
            sh = _sheets(p)
        except Exception:                           # noqa: BLE001 - not a workbook we can read
            continue
        if "Part" in sh and {"Name", "Site"} <= set(sh["Part"][0]):
            return True
    return False


def load_folder(store, folder) -> dict:
    """Fill ``store`` from every schema-named sheet in the folder's workbooks;
    return generate()-shaped stats plus an ``import`` report."""
    t0 = time.perf_counter()
    folder = Path(folder)
    if not folder.is_dir():
        raise FileNotFoundError(f"dataset folder not found: {folder}")
    create_tables(store)
    T = store.table
    tables = {}
    unknown = {}
    counters = {}
    for p in sorted(folder.glob("*.xlsx")):
        if p.name.startswith("~$"):
            continue
        try:
            sh = _sheets(p)
        except Exception:                           # noqa: BLE001
            continue
        for name, (header, rows) in sh.items():
            tables.setdefault(name, []).extend(rows)
            extra = sorted(set(h for h in header if h) - set(SCHEMA[name]))
            if extra:
                unknown.setdefault(name, set()).update(extra)

    def next_id(table):
        pre = _ID_PREFIX.get(table) or table[:3].upper()
        counters[pre] = counters.get(pre, 0) + 1
        return f"{pre}{counters[pre]:05d}"

    sites, nodes = set(), set()
    report = {}
    order = [t for t in _ORDER if t in tables] + sorted(t for t in tables if t not in _ORDER)
    for name in order:
        t = T(name)
        cols = SCHEMA[name]
        loaded = skipped = 0
        for r in tables[name]:
            row = {c: _cell(c, r.get(c)) for c in cols}
            if name == "Part":
                if not row.get("Name") or not row.get("Site"):
                    skipped += 1
                    continue
                row["id"] = row.get("id") or f'{row["Name"]}@{row["Site"]}'
                if row.get("AdjustedGrossDiePerWafer") is None:
                    row["AdjustedGrossDiePerWafer"] = row.get("GrossDiePerWafer")
                sites.add(row["Site"])
                nodes.add((row["Name"], row["Site"]))
            elif name == "Site":
                row["id"] = row.get("id") or row.get("Value")
                if row.get("Value"):
                    sites.add(row["Value"])
            elif row.get("id") in (None, ""):
                row["id"] = next_id(name)
            t.append(row)
            loaded += 1
        report[name] = {"read": len(tables[name]), "loaded": loaded, "skipped": skipped}
    # sites the Part sheet names but no Site sheet declares
    ts = T("Site")
    have = {ts.get(i, "Value") for i in range(ts.n)}
    for s in sorted(sites - have):
        ts.append({"id": s, "Value": s, "Description": None, "Region": None, "Type": None, "Calendar": None})
    return {
        "parts": T("Part").n, "boms": T("BillOfMaterial").n, "sources": T("PartSource").n,
        "sites": ts.n, "demands": T("IndependentDemand").n, "forecast": T("ForecastDetail").n,
        "supplies": T("ScheduledReceipt").n, "onhand": T("OnHand").n, "customers": T("Customer").n,
        "ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "source": "plain", "folder": str(folder), "data_date": None,
        "import": {"tables": report, "unknown_columns": {k: sorted(v) for k, v in unknown.items()},
                   "no_target": []},
    }
