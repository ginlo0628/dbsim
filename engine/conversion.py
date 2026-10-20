"""Demand Conversion (CONTRACTS.md §56.1): customer demand -> SNP allocations.

Pure functions over a Scenario (or anything with the same get/rows API). No
HTTP, no i18n: every warning or error carries a machine ``code`` plus the
parameters the API layer needs to phrase it.

For each CustomerDemand row (Status != Published unless ``force``):
  1. CPN -> EDPart via ProductToEDPart (fallback: a Part whose ReferencePart is
     the product). Nothing found -> error ``no_jdp_mapping``.
  2. EDPart -> SNPs via SNPtoJDPtoCASDP. When the EDPart is a JDP of the map the
     SNPs are its rows; when it is a CASDP (the synthetic data maps products to
     the CASDP tier) the SNPs are those of every JDP under it, and the ratios
     chain CASDP->JDP->SNP. Ratios come from Planning BOM OptionRatio (summed
     over sites, normalised to 100); without a BOM the policy's split_rule
     decides (``Equal``), with a ``equal_split`` warning.
  3. Units: EA (die) is the working unit; MEA x 1e6; WF is wafers and converts
     back with GDPW x yield. wafers = EA / (GDPW(TM6 of the SNP) x prod yield of
     the policy's yield_items effective in that month), rounded per policy.
     Missing GDPW -> wafers None + ``no_gdpw`` warning.
  4. One DemandAllocation row per (demand, SNP), id "<CustomerDemandId>|<SNP>";
     AllocatedQty defaults to RequestedQty and AllocMonth to Month, but an
     existing row the AM touched (UpdatedBy non-empty) keeps its AllocatedQty /
     AllocMonth / Note.
"""
import calendar
import math

EPS = 1e-9
ROUNDINGS = ("Up", "Down", "Nearest")
UOMS = ("EA", "WF", "MEA")

POLICY_DEFAULTS = {
    "rounding": "Up", "use_yield": "Y", "yield_items": "AS_Test,SortM",
    "gdpw_field": "AdjustedGrossDiePerWafer", "split_rule": "PlanningBOM",
    "publish_category": "JD_Current", "publish_site": "DummyDC", "month_anchor": "first",
    # §56.4 converter rules, all Off
    "customer_filter": "All", "lead_shift_rule": "Off", "tail_extend_rule": "Off", "tail_extend_months": 0,
    "actualize_rule": "Off", "actualize_cutoff": None, "day_split_rule": "Off", "rhjd_category": "",
}


def _num(v, default=None):
    if v is None or v == "":
        return default
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def round_wafers(x, mode):
    """Whole wafers from a fractional count, per the policy's rounding."""
    if x is None:
        return None
    if mode == "Down":
        return int(math.floor(x + EPS))
    if mode == "Nearest":
        return int(math.floor(x + 0.5))
    return int(math.ceil(x - EPS))                  # Up (default)


def month_end(month):
    y, m = int(month[:4]), int(month[5:7])
    return f"{month}-{calendar.monthrange(y, m)[1]:02d}"


def load_policy(sc):
    """The ConversionPolicy row "default" (first row otherwise) over the §55
    defaults, read through the policy resolver (section 61.2)."""
    from data.knobs import knobs_for_table
    from engine.policy import PolicyContext, resolve

    pol = dict(POLICY_DEFAULTS)
    for spec in knobs_for_table("ConversionPolicy"):
        pol.setdefault(spec.column, spec.default)      # knobs newer than the §55 literal (§56.4)
    if sc.has_table("ConversionPolicy"):
        pctx = PolicyContext(sc)
        for spec in knobs_for_table("ConversionPolicy"):
            v = resolve(spec.name, ctx=pctx)
            if v not in (None, ""):
                pol[spec.column] = str(v)
    if pol["rounding"] not in ROUNDINGS:
        pol["rounding"] = "Up"
    pol["items"] = [s.strip() for s in str(pol["yield_items"]).split(",") if s.strip()]
    return pol


# ------------------------------------------------------------------ lookups

def build_maps(sc, policy):
    """Everything the conversion needs, read once."""
    product_node = {}                             # product -> (part, site)
    if sc.has_table("ProductToEDPart"):
        for i in sc.rows("ProductToEDPart"):
            p = sc.get("ProductToEDPart", i, "Product")
            part, site = sc.get("ProductToEDPart", i, "EDPartName"), sc.get("ProductToEDPart", i, "EDPartSite")
            if p is not None and part is not None:
                product_node.setdefault(p, (part, site))

    part_sites = {}                               # name -> [(site, type)]
    part_tm6 = {}
    tm6_gdpw = {}
    gdpw_field = policy.get("gdpw_field") or "AdjustedGrossDiePerWafer"
    other_field = "GrossDiePerWafer" if gdpw_field == "AdjustedGrossDiePerWafer" else "AdjustedGrossDiePerWafer"
    for i in sc.rows("Part"):
        name = sc.get("Part", i, "Name")
        if name is None:
            continue
        part_sites.setdefault(name, []).append((sc.get("Part", i, "Site"), sc.get("Part", i, "Type")))
        tm6 = sc.get("Part", i, "TM6")
        if tm6:
            part_tm6.setdefault(name, tm6)
            g = _num(sc.get("Part", i, gdpw_field)) or _num(sc.get("Part", i, other_field))
            if g and g > 0 and tm6 not in tm6_gdpw:
                tm6_gdpw[tm6] = g
        ref = sc.get("Part", i, "ReferencePart")
        if ref and ref not in product_node:        # spec: Part.ReferencePart = CPN
            product_node[ref] = (name, sc.get("Part", i, "Site"))

    snps_of_jdp, casdp_of_jdp, jdps_of_casdp, tm6_of_snp = {}, {}, {}, {}
    if sc.has_table("SNPtoJDPtoCASDP"):
        for i in sc.rows("SNPtoJDPtoCASDP"):
            snp, jdp, casdp = (sc.get("SNPtoJDPtoCASDP", i, k) for k in ("SNP", "JDP", "CASDP"))
            if not snp or not jdp:
                continue
            lst = snps_of_jdp.setdefault(jdp, [])
            if snp not in lst:
                lst.append(snp)
            if casdp:
                casdp_of_jdp.setdefault(jdp, casdp)
                js = jdps_of_casdp.setdefault(casdp, [])
                if jdp not in js:
                    js.append(jdp)
            tm6 = sc.get("SNPtoJDPtoCASDP", i, "TM6")
            if tm6:
                tm6_of_snp.setdefault(snp, tm6)

    ratio = {}                                    # (assembly name, component name) -> option ratio
    if sc.has_table("BillOfMaterial"):
        for i in sc.rows("BillOfMaterial"):
            if sc.get("BillOfMaterial", i, "Type") != "Planning":
                continue
            r = _num(sc.get("BillOfMaterial", i, "OptionRatio"))
            if r is None:
                continue
            k = (sc.get("BillOfMaterial", i, "AssemblyName"), sc.get("BillOfMaterial", i, "ComponentName"))
            ratio[k] = ratio.get(k, 0.0) + r

    yields = {}                                   # (part, site, item) -> [(date, value)]
    if sc.has_table("YieldValue"):
        for i in sc.rows("YieldValue"):
            v = _num(sc.get("YieldValue", i, "YieldValue"))
            if v is None or v <= 0:
                continue
            k = (sc.get("YieldValue", i, "PartName"), sc.get("YieldValue", i, "Site"),
                 sc.get("YieldValue", i, "YieldItem"))
            yields.setdefault(k, []).append((str(sc.get("YieldValue", i, "EffectiveDate") or ""), v))
        for lst in yields.values():
            lst.sort()

    return {"product_node": product_node, "part_sites": part_sites, "part_tm6": part_tm6,
            "tm6_gdpw": tm6_gdpw, "snps_of_jdp": snps_of_jdp, "casdp_of_jdp": casdp_of_jdp,
            "jdps_of_casdp": jdps_of_casdp, "tm6_of_snp": tm6_of_snp, "ratio": ratio,
            "yields": yields}


def primary_site(maps, name):
    """The plant node of a part name: a non-Transfer row wins over a DC mirror."""
    rows = maps["part_sites"].get(name) or []
    for site, typ in rows:
        if typ != "Transfer":
            return site
    return rows[0][0] if rows else None


def yield_factor(maps, snp, site, month, policy):
    """Product of the policy's yield items effective by the end of `month`; a
    missing item counts as 1.0. Returns (factor, missing items)."""
    if policy.get("use_yield", "Y") != "Y":
        return 1.0, []
    cutoff = month_end(month) if month else "9999-12-31"
    factor, missing = 1.0, []
    for item in policy.get("items") or []:
        hist = maps["yields"].get((snp, site, item)) or []
        val = None
        for eff, v in hist:
            if eff <= cutoff:
                val = v
        if val is None:
            missing.append(item)
        else:
            factor *= val
    return factor, missing


def _split(maps, policy, assembly, children, warnings, cd_id):
    """{child: share} summing to 1.0 from the Planning BOM, else an equal split."""
    shares = {c: maps["ratio"].get((assembly, c), 0.0) for c in children}
    total = sum(shares.values())
    if total <= EPS or policy.get("split_rule") == "Equal":
        if total <= EPS and policy.get("split_rule") != "Equal":
            warnings.append({"id": cd_id, "code": "equal_split", "jdp": assembly})
        return {c: 1.0 / len(children) for c in children}
    return {c: s / total for c, s in shares.items()}


def resolve_snps(maps, policy, edpart, warnings, cd_id):
    """[(snp, jdp, casdp, share)] for an EDPart that is a JDP or a CASDP of the map."""
    out = []
    if edpart in maps["snps_of_jdp"]:
        for snp, share in _split(maps, policy, edpart, maps["snps_of_jdp"][edpart], warnings, cd_id).items():
            out.append((snp, edpart, maps["casdp_of_jdp"].get(edpart), share))
        return out
    if edpart in maps["jdps_of_casdp"]:
        jdps = maps["jdps_of_casdp"][edpart]
        for jdp, jshare in _split(maps, policy, edpart, jdps, warnings, cd_id).items():
            snps = maps["snps_of_jdp"].get(jdp) or []
            if not snps:
                continue
            for snp, share in _split(maps, policy, jdp, snps, warnings, cd_id).items():
                out.append((snp, jdp, edpart, jshare * share))
    return out


# --------------------------------------------------------------- conversion

def convert_demands(sc, policy=None, force=False, version=None, user=""):
    """Run §56.1 over the CustomerDemand table.

    Returns {"rows": [DemandAllocation row dicts], "warnings": [...],
             "errors": [...], "stats": {demands, allocations, wafers_total,
             kept_edits, skipped}}. Warnings/errors are {"id", "code", ...params}.
    """
    policy = policy or load_policy(sc)
    maps = build_maps(sc, policy)
    rounding = policy.get("rounding", "Up")

    existing = {}
    if sc.has_table("DemandAllocation"):
        for i in sc.rows("DemandAllocation"):
            if sc.get("DemandAllocation", i, "UpdatedBy"):
                existing[sc.get("DemandAllocation", i, "id")] = {
                    "AllocatedQty": sc.get("DemandAllocation", i, "AllocatedQty"),
                    "AllocMonth": sc.get("DemandAllocation", i, "AllocMonth"),
                    "Note": sc.get("DemandAllocation", i, "Note"),
                    "UpdatedBy": sc.get("DemandAllocation", i, "UpdatedBy"),
                }

    rows, warnings, errors = [], [], []
    demands = kept = skipped = 0
    wafers_total = 0.0
    no_yield_warned = set()
    if not sc.has_table("CustomerDemand"):
        return {"rows": rows, "warnings": warnings, "errors": errors,
                "stats": {"demands": 0, "allocations": 0, "wafers_total": 0.0,
                          "kept_edits": 0, "skipped": 0}}

    for i in sc.rows("CustomerDemand"):
        cd_id = sc.get("CustomerDemand", i, "id")
        if version and str(sc.get("CustomerDemand", i, "Version") or "") != str(version):
            continue
        if not force and sc.get("CustomerDemand", i, "Status") == "Published":
            skipped += 1
            continue
        product = sc.get("CustomerDemand", i, "Product")
        month = str(sc.get("CustomerDemand", i, "Month") or "")[:7]
        uom = (sc.get("CustomerDemand", i, "InputUoM") or "EA").upper()
        qty = _num(sc.get("CustomerDemand", i, "Quantity"), 0.0)
        customer = sc.get("CustomerDemand", i, "CustomerId")

        target = maps["product_node"].get(product)
        if target is None:
            errors.append({"id": cd_id, "code": "no_jdp_mapping", "product": product})
            continue
        edpart = target[0]
        splits = resolve_snps(maps, policy, edpart, warnings, cd_id)
        if not splits:
            errors.append({"id": cd_id, "code": "no_snp_mapping", "jdp": edpart})
            continue
        demands += 1
        # key = CustomerDemandId|SNP (§56.1); when the same SNP sits under several
        # JDPs of one CASDP the JDP is added so every row keeps a unique id
        seen_snp = {}
        for s, _j, _c, _s in splits:
            seen_snp[s] = seen_snp.get(s, 0) + 1

        for snp, jdp, casdp, share in splits:
            site = primary_site(maps, snp)
            tm6 = maps["tm6_of_snp"].get(snp) or maps["part_tm6"].get(snp)
            gdpw = maps["tm6_gdpw"].get(tm6) if tm6 else None
            yf, missing = yield_factor(maps, snp, site, month, policy)
            if missing and policy.get("use_yield", "Y") == "Y" and len(missing) == len(policy["items"]) \
                    and snp not in no_yield_warned:
                warnings.append({"id": cd_id, "code": "no_yield", "snp": snp})
                no_yield_warned.add(snp)
            factor = (gdpw * yf) if gdpw else None          # die per wafer after yield

            if uom == "WF":
                req_wafers = qty * share
                req_qty = round(req_wafers * factor, 6) if factor else None
                req_wafers = round_wafers(req_wafers, rounding)
                if req_qty is None:
                    warnings.append({"id": cd_id, "code": "no_gdpw", "tm6": tm6 or "-", "snp": snp})
                    req_qty = 0.0
            else:
                ea = qty * (1e6 if uom == "MEA" else 1.0)
                req_qty = round(ea * share, 6)
                if factor:
                    req_wafers = round_wafers(req_qty / factor, rounding)
                else:
                    req_wafers = None
                    warnings.append({"id": cd_id, "code": "no_gdpw", "tm6": tm6 or "-", "snp": snp})

            key = f"{cd_id}|{snp}" if seen_snp[snp] == 1 else f"{cd_id}|{jdp}|{snp}"
            prev = existing.get(key)
            alloc_qty, alloc_month, note, updated_by = req_qty, month, None, ""
            if prev is not None:
                kept += 1
                alloc_qty = _num(prev["AllocatedQty"], req_qty)
                alloc_month = prev["AllocMonth"] or month
                note = prev["Note"]
                updated_by = prev["UpdatedBy"]
            alloc_wafers = round_wafers(alloc_qty / factor, rounding) if factor else None
            if req_wafers:
                wafers_total += req_wafers
            rows.append({
                "id": key, "CustomerDemandId": cd_id, "CustomerId": customer,
                "Product": product, "JDP": jdp, "CASDP": casdp, "SNP": snp, "TM6": tm6,
                "Month": month, "RequestedQty": req_qty, "RequestedWafers": req_wafers,
                "AllocatedQty": alloc_qty, "AllocatedWafers": alloc_wafers,
                "AllocMonth": alloc_month, "Note": note, "Status": "Draft",
                "UpdatedBy": updated_by,
            })

    # §56.4: the converter rules (all Off unless the policy says otherwise)
    from engine.cdjd import apply_rules
    from engine.mrp import TODAY
    rows, rule_stats = apply_rules(sc, policy, rows, warnings, TODAY, existing=existing, rounding=rounding)

    return {"rows": rows, "warnings": warnings, "errors": errors,
            "stats": {"demands": demands, "allocations": len(rows),
                      "wafers_total": wafers_total, "kept_edits": kept, "skipped": skipped,
                      "rules": rule_stats}}
