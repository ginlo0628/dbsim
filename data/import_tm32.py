"""Load a PDM TM32 BOM export (.xlsx) plus its BOP rules (.csv) into the Store
(CONTRACTS.md section 69.3).

Folder contract: one ``*.xlsx`` whose first sheet has an ``end_part_id``
column (the TM32 BOM, 47 columns as delivered) and one ``*.csv`` with a
``bop_rule`` column (the BOP segments). ``is_tm32_folder()`` is how the app
tells this kind of data set from a Maestro worksheet export.

What becomes what:

  * every ``new_src_part_id`` -> one ``Part`` per site it is used at; the
    service stage, the L1 segment code, the rule and the material category
    land on the new section-69 columns, and the whole row is kept in
    ``TM32Bom`` for derived tables
  * every (child, parent) row -> one ``BillOfMaterial`` edge (Type = comp_type);
    rows whose parent is ``finished goods`` mark the child ``EndPart = Y``
  * Make nodes get a PartSource Make, buy parts (Non-TSMC Made) a PartSource Buy
    with ``SupplierId = vendor_name``; ``sum_src_qty = 0`` INT rows (dummy
    dies) are ``Inactive``: shown in the tree, never planned
  * parent EA <- child WF edges divide the quantity by the row's ``gross_die``

Sites come from ``site_map`` (section 69.2 ``SiteMap`` control rows, read by
the app from the saved control file before import): WF stages at their
``wf_fab_code`` fab, segment nodes at the site type of their primary route,
other TSMC-made nodes at ``All``, buy parts at the consuming parent's site.
Every skipped row is counted by reason; nothing is dropped silently.
"""
from __future__ import annotations

import csv
import time
from pathlib import Path

from data.import_xlsx import _Report, num, text
from data.schema import TM32_RAW_COLUMNS
from engine import bop

FINISHED_GOODS = "finished goods"
BUY_CATEGORY = "Non-TSMC Made"
WAFER_STAGES = {"WF", "WF Bank"}


# --------------------------------------------------------------------------
# folder detection
# --------------------------------------------------------------------------
def _xlsx_header(path):
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb.worksheets[0]
        first = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())
        return [str(c).strip() if c is not None else "" for c in first]
    finally:
        wb.close()


def _has_sheet(path, name):
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True)
    try:
        return name in wb.sheetnames
    finally:
        wb.close()


CAPACITY_SHEETS = ("Constraint", "ConstraintAvailable", "SourceConstraint", "IndependentDemand", "PartSource")
_SOURCE_COLS = ("FixedLeadTime", "Yield", "MinimumQty", "MultipleQty", "MaximumQty", "DockToStockLeadTime",
                "OrderPolicy", "PlanningTimeFence")


def read_sheet_rows(path, sheet):
    """Dict rows of one named sheet whose header row holds schema column names."""
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        if sheet not in wb.sheetnames:
            return []
        it = wb[sheet].iter_rows(values_only=True)
        header = [str(c).strip() if c is not None else "" for c in next(it, ())]
        return [dict(zip(header, r)) for r in it if r is not None and not all(v is None for v in r)]
    finally:
        wb.close()


def scan_folder(folder):
    """{"bom": Path | None, "bop": Path | None} for the folder."""
    folder = Path(folder)
    out = {"bom": None, "bop": None, "capacity": None}
    if not folder.is_dir():
        return out
    for p in sorted(folder.glob("*.xlsx")):
        if p.name.startswith("~$"):
            continue
        try:
            if out["bom"] is None and "end_part_id" in _xlsx_header(p):
                out["bom"] = p
                continue
            if out["capacity"] is None and _has_sheet(p, "Constraint"):
                out["capacity"] = p
        except Exception:                           # noqa: BLE001 - not an xlsx we can read
            continue
    for p in sorted(folder.glob("*.csv")):
        with open(p, encoding="utf-8-sig", newline="") as fh:
            first = fh.readline()
        if "bop_rule" in first:
            out["bop"] = p
            break
    return out


def is_tm32_folder(folder) -> bool:
    try:
        return scan_folder(folder)["bom"] is not None
    except Exception:                               # noqa: BLE001
        return False


# --------------------------------------------------------------------------
# readers
# --------------------------------------------------------------------------
def read_bom_rows(path):
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb.worksheets[0]
        it = ws.iter_rows(values_only=True)
        header = [str(c).strip() if c is not None else "" for c in next(it, ())]
        for r in it:
            if r is None or all(v is None for v in r):
                continue
            yield dict(zip(header, r))
    finally:
        wb.close()


def read_bop_rows(path):
    with open(path, encoding="utf-8-sig", newline="") as fh:
        for r in csv.DictReader(fh):
            if any((v or "").strip() for v in r.values()):
                yield {k.strip(): (v.strip() if isinstance(v, str) else v) for k, v in r.items()}


def _site_for_type(site_map, site_type):
    from data.registry import site_map_default
    st = str(site_type or "All").strip() or "All"
    v = (site_map or {}).get(st) or (site_map or {}).get(st.lower())
    return str(v).strip() if v else site_map_default(st)


# --------------------------------------------------------------------------
# loader
# --------------------------------------------------------------------------
def load_folder(store, folder, *, site_map=None, policy=None) -> dict:
    """Fill ``store`` from the TM32 + BOP folder; return generate()-shaped stats.
    ``site_map``: {SiteType: Site}; ``policy``: {rule id: {"split_level",
    "alt_default"}} (both optional, from the saved control tables).

    Merge mode (section 69.8): when the store already holds Part rows (a
    Maestro export was loaded first), a part the export already has keeps its
    site and only gains the section-69 attributes, an edge the export already
    has is not added again, and parts the export does not know land on the
    site the export keeps its TM32 parts at (``Temp`` in the 0723 export)."""
    from data.schema import create_tables
    t0 = time.perf_counter()
    folder = Path(folder)
    found = scan_folder(folder)
    if found["bom"] is None:
        raise FileNotFoundError(f"no TM32 BOM workbook (end_part_id column) in {folder}")
    create_tables(store)
    rep = _Report()
    T = store.table
    site_map = dict(site_map or {})
    policy = dict(policy or {})
    merge = T("Part").n > 0
    existing = {}                     # name -> [(site, idx)] of the parts already loaded
    existing_edges = set()
    if merge:
        _tp = T("Part")
        for i in range(_tp.n):
            existing.setdefault(_tp.get(i, "Name"), []).append((_tp.get(i, "Site"), i))
        _tb = T("BillOfMaterial")
        for i in range(_tb.n):
            existing_edges.add((f'{_tb.get(i, "AssemblyName")}@{_tb.get(i, "AssemblySiteValue")}',
                                f'{_tb.get(i, "ComponentName")}@{_tb.get(i, "ComponentSiteValue")}'))

    # ---- BOP rules and segments ------------------------------------------------------
    rules, segs_by_rule = {}, {}
    if found["bop"] is not None:
        tr, tseg = T("BopRule"), T("BopSegment")
        for r in read_bop_rows(found["bop"]):
            rep.table("BopSegment")["read"] += 1
            rid = text(r.get("bop_rule"))
            if not rid:
                rep.skip("BopSegment", "missing_rule")
                continue
            if rid not in rules:
                rules[rid] = {
                    "id": rid, "Technology": text(r.get("technology_alias_name")),
                    "ServiceStage": text(r.get("bop_service_stage")),
                    "BsmIncluded": text(r.get("bsm_included")),
                    "Resolution": text(r.get("bop_stage_resolution")),
                    "Value": text(r.get("bop_stage_value")), "Status": text(r.get("status")),
                }
                tr.append(rules[rid])
                rep.table("BopRule")["read"] += 1
                rep.table("BopRule")["loaded"] += 1
            seq = text(r.get("segment_seq")) or "0"
            route = text(r.get("route_description")) or "All"
            seg = {
                "id": f"{rid}#{seq}#{route}", "Rule": rid, "Seq": num(seq, 0.0),
                "L1": text(r.get("process_segment_l1")), "L2": text(r.get("process_segment_l2")),
                "L3": text(r.get("process_segment_l3")),
                "Code1": bop.code(r.get("process_segment_l1")),
                "Code2": bop.code(r.get("process_segment_l2")),
                "Code3": bop.code(r.get("process_segment_l3")),
                "SiteType": text(r.get("site_type")) or "All",
                "SiteValue": text(r.get("site_value")), "Route": route,
            }
            if tseg.idx_of(seg["id"]) is not None:
                rep.skip("BopSegment", "duplicate")
                continue
            tseg.append(seg)
            segs_by_rule.setdefault(rid, []).append(seg)
            rep.table("BopSegment")["loaded"] += 1
    else:
        rep.missing.append("BOP")

    # ---- TM32 BOM: raw table + node attributes --------------------------------------
    rows = []
    traw = T("TM32Bom")
    for r in read_bom_rows(found["bom"]):
        rep.table("TM32Bom")["read"] += 1
        child, parent = text(r.get("new_src_part_id")), text(r.get("new_src_upper_level_part_id"))
        end = text(r.get("end_part_id"))
        if not child or not parent:
            rep.skip("TM32Bom", "missing_child_or_parent")
            continue
        rid = f"{end}#{child}#{parent}"
        if traw.idx_of(rid) is not None:
            rep.skip("TM32Bom", "duplicate")
            continue
        raw = {"id": rid}
        for c in TM32_RAW_COLUMNS:
            v = r.get(c)
            raw[c] = v.strip() if isinstance(v, str) else v
        traw.append(raw)
        rep.table("TM32Bom")["loaded"] += 1
        rows.append(r)

    # merge mode (section 69.8): the export may spell a segment node with a
    # compound label (`_RW/RDL`) where the PDM says `_RW`; map the PDM name
    # onto the export's so the chain is not doubled
    alias = {}
    if merge:
        by_base = {}
        for name in existing:
            base, suf = bop.split_name(name)
            if suf:
                by_base.setdefault(base, []).append((suf, name))
        pdm_names = {text(r.get("new_src_part_id")) for r in rows} | {text(r.get("new_src_upper_level_part_id")) for r in rows}
        for name in pdm_names:
            if not name or name in existing:
                continue
            base, suf = bop.split_name(name)
            if not suf:
                continue
            for esuf, ename in by_base.get(base, ()):
                parts = [bop.code(x) for x in esuf.replace("\\", "/").split("/")]
                if bop.code(suf) in parts:
                    alias[name] = ename
                    break
        if alias:
            rep.table("Part")["aliased"] = len(alias)
            for r in rows:
                for col in ("new_src_part_id", "new_src_upper_level_part_id"):
                    v = text(r.get(col))
                    if v in alias:
                        r[col] = alias[v]

    # first row per child id carries its attributes
    attrs, end_parts, parents_of = {}, set(), {}
    for r in rows:
        child, parent = text(r.get("new_src_part_id")), text(r.get("new_src_upper_level_part_id"))
        if attrs.get(child) is None:              # a parent seen first holds None until its own row
            attrs[child] = r
        if parent.lower() == FINISHED_GOODS:
            end_parts.add(child)
        else:
            parents_of.setdefault(child, []).append(parent)
            attrs.setdefault(parent, None)      # a parent never seen as a child (none in the sample)

    def is_buy(a):
        return a is not None and text(a.get("material_category_1")) == BUY_CATEGORY

    def is_inactive(a):
        return (a is not None and text(a.get("comp_type")) == "INT"
                and (num(a.get("sum_src_qty"), 0.0) or 0.0) == 0)

    def rule_of(a):
        return text(a.get("bop_rule")) if a is not None else None

    def seg_site_type(a):
        """Site type of the primary-route segment a `{part}_{L1}` node stands for."""
        rid, l1 = rule_of(a), bop.code(a.get("p_seq1")) if a is not None else ""
        pol = policy.get(rid or "", {})
        for n in bop.chain(segs_by_rule.get(rid, ()), 1, pol.get("alt_default")):
            if n["l1"] == l1:
                return n["site_type"]
        return "All"

    # ---- sites: TSMC-made nodes first, buy parts follow their parent ----------------
    # merge mode: the site the export keeps its TM32 parts at becomes the
    # default for every part the export does not know (unless SiteMap says)
    if merge and existing:
        home = {}
        for name in attrs:
            for site, _ in existing.get(name, ()):
                home[site] = home.get(site, 0) + 1
        if home and not site_map.get("All"):
            site_map["All"] = max(home.items(), key=lambda kv: kv[1])[0]
            site_map.setdefault("Inhouse", site_map["All"])
    site_of = {}
    for name, a in attrs.items():
        if is_buy(a):
            continue
        stage = text(a.get("serv_stage")) if a is not None else None
        fab = text(a.get("wf_fab_code")) if a is not None else None
        if name in existing:
            site_of[name] = existing[name][0][0]
        elif stage in WAFER_STAGES and fab:
            site_of[name] = fab
        elif a is not None and rule_of(a) and text(a.get("p_seq1")):
            site_of[name] = _site_for_type(site_map, seg_site_type(a))
        else:
            site_of[name] = _site_for_type(site_map, "All")
    missing_rules = set()

    # ---- Part rows ---------------------------------------------------------------
    tp, tsrc = T("Part"), T("PartSource")
    nodes = set()

    def add_part(name, site, a):
        key = f"{name}@{site}"
        if key in nodes:
            return
        nodes.add(key)
        rid = rule_of(a)
        if rid and rid not in rules and rid not in missing_rules:
            missing_rules.add(rid)
            rep.skip("Part", "rule_missing")
        idx = tp.idx_of(key)
        if idx is not None:
            # merge: the export's row stays (site, type, planning columns);
            # it gains the section-69 attributes and the blanks the PDM fills
            tech = rules.get(rid, {}).get("Technology") if rid else None
            fill = {"ServiceStage": text(a.get("serv_stage")) if a else None,
                    "BopSegment": bop.split_name(name)[1] or None, "BopRule": rid,
                    "Technology": tech or (text(a.get("material_category_3")) if a and rid else None),
                    "MaterialCategory": text(a.get("material_category_1")) if a else None,
                    "CompType": text(a.get("comp_type")) if a else None,
                    "EndPart": "Y" if name in end_parts else None}
            blanks = {"UnitOfMeasure": text(a.get("uom")) if a else None,
                      "TM6": text(a.get("prod_body")) if a else None,
                      "GrossDiePerWafer": num(a.get("gross_die")) if a else None,
                      "AdjustedGrossDiePerWafer": num(a.get("gross_die")) if a else None}
            for c, v in fill.items():
                if v is not None:
                    tp.set(idx, c, v)
            for c, v in blanks.items():
                if v is not None and tp.get(idx, c) in (None, ""):
                    tp.set(idx, c, v)
            rep.table("Part")["updated"] = rep.table("Part").get("updated", 0) + 1
            return
        if is_buy(a):
            ptype = "Buy"
        elif is_inactive(a):
            ptype = "Inactive"
        else:
            ptype = "Make"
        gd = num(a.get("gross_die")) if a is not None else None
        tech = rules.get(rid, {}).get("Technology") if rid else None
        if not tech and rid:
            tech = text(a.get("material_category_3"))
        tp.append({
            "id": key, "Name": name, "Site": site,
            "Description": " / ".join(x for x in (text(a.get("material_category_2")) if a else None,
                                                 text(a.get("material_category_3")) if a else None) if x),
            "Type": ptype, "UnitOfMeasure": text(a.get("uom")) if a else None,
            "ProductFamily": text(a.get("material_category_3")) if a else None,
            "ProductGroup1": text(a.get("material_category_1")) if a else None,
            "TM6": text(a.get("prod_body")) if a else None,
            "StageSegmentL1": text(a.get("serv_stage")) if a else None,
            "GrossDiePerWafer": gd, "AdjustedGrossDiePerWafer": gd,
            "ReferencePart": text(a.get("cust_pn")) if a else None,
            "ServiceStage": text(a.get("serv_stage")) if a else None,
            # the L1 code only for a `{stage}_{L1}` node; an end part that
            # follows a single-segment rule keeps the rule but has no suffix
            "BopSegment": bop.split_name(name)[1] or None,
            "BopRule": rid, "Technology": tech,
            "MaterialCategory": text(a.get("material_category_1")) if a else None,
            "CompType": text(a.get("comp_type")) if a else None,
            "EndPart": "Y" if name in end_parts else None,
        })
        rep.table("Part")["loaded"] += 1
        if ptype == "Make":
            tsrc.append({"id": f"S:{key}", "PartName": name, "Site": site, "Type": "Make",
                         "Priority": 1, "SupplierId": None, "SourceId": None,
                         "TransferPartName": None, "TransferPartSite": None,
                         "FixedLeadTime": None, "Yield": None, "OrderPolicy": None})
            rep.table("PartSource")["loaded"] += 1
        elif ptype == "Buy":
            tsrc.append({"id": f"S:{key}", "PartName": name, "Site": site, "Type": "Buy",
                         "Priority": 1, "SupplierId": text(a.get("vendor_name")), "SourceId": None,
                         "TransferPartName": None, "TransferPartSite": None,
                         "FixedLeadTime": None, "Yield": None, "OrderPolicy": None})
            rep.table("PartSource")["loaded"] += 1

    rep.table("Part")["read"] = len(attrs)
    for name, a in attrs.items():
        if not is_buy(a):
            add_part(name, site_of[name], a)

    # ---- BOM edges (buy parts are created at the parent's site here) ---------------
    tb = T("BillOfMaterial")
    seen_edges = set()
    for r in rows:
        rep.table("BillOfMaterial")["read"] += 1
        child, parent = text(r.get("new_src_part_id")), text(r.get("new_src_upper_level_part_id"))
        if parent.lower() == FINISHED_GOODS:
            rep.skip("BillOfMaterial", "finished_goods_marker")
            continue
        pa, ca = attrs.get(parent), attrs.get(child)
        psite = site_of.get(parent)
        if psite is None:                            # parent is itself a buy part: unexpected
            rep.skip("BillOfMaterial", "parent_is_buy")
            continue
        csite = psite if is_buy(ca) else site_of[child]
        if is_buy(ca):
            add_part(child, csite, ca)
        edge = (f"{parent}@{psite}", f"{child}@{csite}")
        if edge in seen_edges:
            rep.skip("BillOfMaterial", "duplicate_edge")
            continue
        if edge in existing_edges:
            seen_edges.add(edge)
            rep.skip("BillOfMaterial", "already_in_export")
            continue
        seen_edges.add(edge)
        qty = num(r.get("sum_src_qty"), 0.0) or 0.0
        puom = text(pa.get("uom")) if pa is not None else None
        cuom = text(r.get("uom"))
        if puom == "EA" and cuom == "WF":
            gd = num(r.get("gross_die"))
            if gd and gd > 0:
                qty = qty / gd
            else:
                rep.skip("BillOfMaterial", "gross_die_missing")
        tb.append({
            "id": f"B:{parent}<{child}@{psite}", "AssemblyName": parent, "AssemblySiteValue": psite,
            "ComponentName": child, "ComponentSiteValue": csite, "QuantityPer": qty,
            "Scrap": None, "Type": text(r.get("comp_type")) or "Normal", "OptionRatio": None,
            "Alternate": None, "EffectiveInDate": None, "EffectiveOutDate": None,
        })
        rep.table("BillOfMaterial")["loaded"] += 1

    # ---- Site rows -------------------------------------------------------------------
    ts = T("Site")
    for s in sorted({tp.cols["Site"][i] for i in range(tp.n)}):
        if s and ts.idx_of(s) is None:
            ts.append({"id": s, "Value": s, "Description": s, "Region": None,
                       "Type": "Fab" if len(s) == 2 else "Site", "Calendar": None})
    rep.table("Site")["read"] = rep.table("Site")["loaded"] = ts.n

    # ---- Capacity.xlsx (section 69.13): key tools, rates, loads and demand on the
    #      TM32 chain, with schema column names; a blank Site is the part's site
    cap = {}
    if found["capacity"] is not None:
        from data.import_xlsx import iso as _iso
        site_by_name = {}
        for i in range(tp.n):
            site_by_name.setdefault(tp.get(i, "Name"), tp.get(i, "Site"))

        def site_for(name, given):
            return text(given) or site_by_name.get(name)

        con_site = {}
        for sheet in CAPACITY_SHEETS:
            rows_ = read_sheet_rows(found["capacity"], sheet)
            if not rows_:
                continue
            t = T(sheet)
            for r in rows_:
                rep.table(sheet)["read"] += 1
                if sheet == "Constraint":
                    name = text(r.get("Name"))
                    site = text(r.get("Site"))
                    if not name:
                        rep.skip(sheet, "missing_name")
                        continue
                    con_site[name] = site        # may stay None until a SourceConstraint names a part
                    t.append({"id": f"CON:{name}", "Name": name, "Site": site,
                              "Type": text(r.get("Type")) or "LoadOnly", "Calendar": text(r.get("Calendar"))})
                elif sheet == "SourceConstraint":
                    part, cname = alias.get(text(r.get("PartName")), text(r.get("PartName"))), text(r.get("ConstraintName"))
                    psite = site_for(part, r.get("Site"))
                    if not part or not cname or psite is None:
                        rep.skip(sheet, "part_or_constraint_unknown")
                        continue
                    csite = text(r.get("ConstraintSite")) or con_site.get(cname) or psite
                    if con_site.get(cname) is None:
                        con_site[cname] = csite
                        ci = T("Constraint").idx_of(f"CON:{cname}")
                        if ci is not None:
                            T("Constraint").set(ci, "Site", csite)
                    t.append({"id": f"SCN:{part}@{psite}>{cname}", "PartName": part, "Site": psite,
                              "ConstraintName": cname, "ConstraintSite": csite,
                              "ConstraintFactor": num(r.get("ConstraintFactor"), 1.0),
                              "FixedConstraintFactor": num(r.get("FixedConstraintFactor"), 0.0)})
                elif sheet == "ConstraintAvailable":
                    cname = text(r.get("ConstraintName"))
                    if not cname:
                        rep.skip(sheet, "missing_constraint")
                        continue
                    day = _iso(r.get("Date"))
                    t.append({"id": f"CAV:{cname}:{day}", "ConstraintName": cname,
                              "Site": text(r.get("Site")) or con_site.get(cname),
                              "Date": day, "Rate": num(r.get("Rate"), 0.0)})
                elif sheet == "PartSource":
                    # master data on the chain nodes: update the Make source
                    # the BOM import created (never a new row)
                    part = alias.get(text(r.get("PartName")), text(r.get("PartName")))
                    psite = site_for(part, r.get("Site"))
                    srow = next((i for i in range(t.n) if t.get(i, "PartName") == part
                                 and t.get(i, "Site") == psite), None)
                    if srow is None:
                        rep.skip(sheet, "source_not_found")
                        continue
                    for c in _SOURCE_COLS:
                        if c in r and r.get(c) not in (None, ""):
                            t.set(srow, c, num(r.get(c)) if c != "OrderPolicy" else text(r.get(c)))
                    rep.table(sheet)["loaded"] += 1
                    continue
                elif sheet == "IndependentDemand":
                    part = alias.get(text(r.get("PartName")), text(r.get("PartName")))
                    psite = site_for(part, r.get("Site"))
                    if not part or psite is None:
                        rep.skip(sheet, "part_unknown")
                        continue
                    oid = text(r.get("Id")) or f"D{t.n + 1:05d}"
                    t.append({"id": f"DEM:{oid}", "Id": oid, "Line": text(r.get("Line")) or "1",
                              "Site": psite, "PartName": part, "Customer": text(r.get("Customer")),
                              "OrderType": text(r.get("OrderType")) or "CASD_Booked",
                              "OrderPriority": text(r.get("OrderPriority")), "DueDate": _iso(r.get("DueDate")),
                              "RequestDate": _iso(r.get("RequestDate")), "Quantity": num(r.get("Quantity"), 0.0),
                              "Status": text(r.get("Status")) or "Current", "Pool": None})
                rep.table(sheet)["loaded"] += 1
            cap[sheet] = rep.table(sheet)["loaded"]
        ta = T("ConstraintAvailable")
        for i in range(ta.n):
            if not ta.get(i, "Site"):
                ta.set(i, "Site", con_site.get(ta.get(i, "ConstraintName")))

    # ---- BopPolicy split levels ---------------------------------------------------------
    expanded = 0
    for rid, pol in policy.items():
        lvl = int(num(pol.get("split_level"), 1) or 1)
        if lvl > 1 and rid in rules:
            expanded += bop.expand(store, rid, lvl, pol.get("alt_default"), report=rep)

    return {
        "parts": tp.n, "boms": tb.n, "sources": tsrc.n, "sites": ts.n,
        "end_parts": len(end_parts), "bop_rules": T("BopRule").n, "bop_segments": T("BopSegment").n,
        "raw_rows": traw.n, "expanded_nodes": expanded, "rules_missing": sorted(missing_rules),
        "merged": merge, "parts_updated": rep.table("Part").get("updated", 0), "capacity": cap,
        "aliased": alias,
        "demands": 0, "forecast": 0, "supplies": 0, "onhand": 0, "customers": 0,
        "ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "source": "tm32", "folder": str(folder), "data_date": None,
        "import": rep.as_dict(),
    }
