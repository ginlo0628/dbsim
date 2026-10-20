"""Synthetic TSMC-shaped supply network generator (CONTRACTS.md section 7).

Network shape. Every part gets one integer level and edges are emitted ONLY from
a lower level to a strictly higher one, so the generated network is acyclic by
construction (the planner topologically sorts it):

    L0   CASDP-*             Config    corporate aggregated demand plan  (CORP)
                                       == the EDPart tier: the one node a
                                       customer product maps onto (1:1)
    L1   JDP-*               Config    joint demand plan, per region
    L2   SNP-*@DC-*          Transfer  regional distribution mirror of a plant item
    L3   SNP-*               Make      plant planning item, die units (EA)
    L4   TM32-*              Make      wafer item (WFR) -- SNP->wafer qty_per = 1/GDPW
    L5   TM32-*-SORT         Make      process stages, wafer units
    L6   TM32-*-BUMP         Make
    L7   TM32-*-ASSY         Make
    L8   TM32-*-TEST         Make
    L9   RAW-*               Buy       raw material stocked at the consuming plant
         RAWX-*              Transfer  raw material pulled in from the central hub
    L10  RAWX-*@HUB          Buy       central hub stock

Edge kinds:
- CASDP -> JDP -> (SNP | SNP@DC) use bom_type="Planning" with integer option_ratio
  values that sum to exactly 100 per parent.
- everything else is bom_type="Normal".
- Transfer parts (SNP@DC, RAWX@plant) carry exactly one PartSource row with
  source_type="Transfer" and source_site pointing at the supplying site.

Customer-facing input (CONTRACTS.md sections 14 / 19):
- ``ProductMap`` gives every EDPart (CASDP-*@CORP) exactly one product code, 1:1.
- ``CustomerDemand`` is the monthly CEILING per customer x product x month, over
  CD_MONTHS months starting at CD_MONTH_START. It is not an order book.
- the real orders are ``Demand`` rows with demand_type="Order" on those same
  EDPart nodes, dated inside the ceiling months. Ceilings are generated from the
  order total of the same (node, month), and for about CD_TIGHT_RATE of the
  products one or two months get a ceiling deliberately BELOW the orders, so the
  over-allocation report has content the moment the app loads (over quantity is
  flagged, never blocked -- that is the business rule).

Determinism: all randomness comes from ``random.Random(seed)``; no global random,
no clock, no uuid. Same seed => byte-identical tables.
"""
from __future__ import annotations

import datetime as _dt
import random
import time

try:  # package import (normal case)
    from .schema import SCHEMA
except ImportError:  # pragma: no cover - direct execution fallback
    from schema import SCHEMA  # type: ignore

TODAY = "2026-10-08"
DEMAND_HORIZON_DAYS = 180      # Demand.due_date spread over TODAY .. TODAY+179
SUPPLY_HORIZON_DAYS = 60       # Supply.due_date spread over TODAY .. TODAY+59
FORECAST_BUCKET_DAYS = 28      # long-range JDP forecast sits on monthly buckets
CALENDAR_BACK_DAYS = 30
CALENDAR_DAYS = 400

# --- customer demand window (section 19) ------------------------------------
CD_MONTH_START = "2026-10"     # first ceiling month (the month TODAY falls in)
CD_MONTHS = 6                  # ceiling horizon, in whole months
CD_ORDER_DAYS = (10, 20)       # EDPart order dates inside each ceiling month
CD_UNIT = 500.0                # customer demand quantities are multiples of this
CD_TIGHT_RATE = 0.35           # share of products that run short in some month
CD_TWO_MONTH_RATE = 0.30       # of those, the share short in two months, not one
CD_SHORT = (0.55, 0.90)        # ceiling / orders factor in a short month
CD_HEADROOM = (1.05, 1.80)     # ceiling / orders factor in a covered month

# --- levels: the structural DAG guarantee -----------------------------------
L_CASDP, L_JDP, L_DC, L_SNP, L_WAFER = 0, 1, 2, 3, 4
L_SORT, L_BUMP, L_ASSY, L_TEST = 5, 6, 7, 8
L_RAW, L_RAW_HUB = 9, 10

LEVELS = {
    "CASDP": L_CASDP, "JDP": L_JDP, "SNP_DC": L_DC, "SNP": L_SNP, "WAFER": L_WAFER,
    "SORT": L_SORT, "BUMP": L_BUMP, "ASSY": L_ASSY, "TEST": L_TEST,
    "RAW": L_RAW, "RAW_HUB": L_RAW_HUB,
}

# --- sites ------------------------------------------------------------------
SITE_CORP = "CORP"
SITE_HUB = "HUB"
JDP_SITES = ("TW", "US", "JP", "EU", "CN")
DC_SITES = ("DC-TW", "DC-US", "DC-JP", "DC-EU", "DC-CN")
FAB_SITES = ("F12", "F14", "F15", "F18", "F20", "F22")
BUMP_SITES = ("AP1", "AP3", "AP5", "AP6", "AP7")
ASSY_SITES = ("AP1", "AP3", "AP5", "AP6", "AP7", "AP8")
TEST_SITES = ("AP2", "AP4", "AP6", "AP8")
RAW_SITES = FAB_SITES + ("AP1", "AP3", "AP5", "AP6", "AP8")

TECH_FAMILIES = ("N2", "N3E", "N3P", "N4P", "N5", "N6", "N7",
                 "CoWoS-L", "CoWoS-S", "InFO", "N16")
MAT_FAMILIES = ("CHEM", "GAS", "SUBSTRATE", "LEADFRAME", "TARGET",
                "PHOTORESIST", "WIRE", "MOLD", "SOLDER", "RETICLE")
RAW_UOMS = ("KG", "L", "EA", "M3", "PCS")
CUSTOMERS = tuple(f"CUST-{c}{n:02d}" for c in "ABCDE" for n in range(1, 7))

# Key accounts: the handful of customers that place EDPart-level orders and own
# a monthly ceiling. Codenames on purpose -- a real deployment would map these
# onto the account master.
KEY_ACCOUNTS = ("KA-ORION", "KA-VEGA", "KA-LYRA", "KA-NOVA",
                "KA-ATLAS", "KA-HELIOS", "KA-RIGEL", "KA-TITAN")

# §60.1 product groups (Part.ProductGroup1): one per CASDP product, inherited
# down the chain CASDP -> JDP -> SNP (and its DC mirror) -> wafer -> stage parts.
# Raw materials stay blank and resolve through where-used / the default row.
PRODUCT_GROUPS = ("CoWoS-S", "CoWoS-L", "SoIC", "MI450", "SAGGITA", "SOTRA")

# --- fan-out / density knobs (shared by every preset, so the BOM-per-part
#     ratio stays the same while the absolute scale changes) ----------------
FANOUT = {
    "jdp_per_casdp": (2, 6),
    "snp_per_jdp": (2, 6),
    "wafer_per_snp": (1, 3),
    "raw_per_wafer": (8, 16),
    "raw_per_sort": (4, 8),
    "raw_per_bump": (6, 12),
    "raw_per_assy": (8, 16),
    "raw_per_test": (6, 14),
    "dem_per_casdp": (40, 80),
    "dem_per_jdp": (10, 30),
    "dem_per_snp": (5, 11),
    "dem_per_dc": (5, 11),
    "accounts_per_product": (2, 4),   # most key accounts buy only a subset
}

# large is calibrated against the real Maestro sandbox counts:
# parts ~13,000 / BOM ~84,000 / Demand ~28,000. medium ~1/5, small ~1/50.
PRESETS = {
    "small": {
        "label": "小型（冒煙測試）",
        "casdp": 3, "jdp": 8, "snp": 24, "snp_dc": 8, "wafer": 30,
        "raw": 52, "raw_xfer": 8, "supply": 160,
    },
    "medium": {
        "label": "中型（示範用）",
        "casdp": 24, "jdp": 80, "snp": 240, "snp_dc": 80, "wafer": 300,
        "raw": 520, "raw_xfer": 80, "supply": 1600,
    },
    "large": {
        "label": "大型（對齊 sandbox 實查量級）",
        "casdp": 120, "jdp": 400, "snp": 1200, "snp_dc": 400, "wafer": 1500,
        "raw": 2600, "raw_xfer": 400, "supply": 8000,
    },
}


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def _iso_range(start: str, days: int) -> list[str]:
    """``days`` consecutive ISO date strings starting at ``start``."""
    base = _dt.date.fromisoformat(start)
    return [(base + _dt.timedelta(days=i)).isoformat() for i in range(days)]


def _shift(day: str, delta: int) -> str:
    return (_dt.date.fromisoformat(day) + _dt.timedelta(days=delta)).isoformat()


def _month_end(month: str) -> str:
    """'2026-11' -> '2026-11-30'. Month-grain forecast is dated at month end."""
    import calendar as _cal
    y, m = int(month[:4]), int(month[5:7])
    return f"{month}-{_cal.monthrange(y, m)[1]:02d}"


def _months(start: str, n: int) -> list[str]:
    """``n`` consecutive "YYYY-MM" month keys starting at ``start``."""
    y, m = int(start[:4]), int(start[5:7])
    out: list[str] = []
    for i in range(n):
        carry, mm = divmod(m - 1 + i, 12)
        out.append(f"{y + carry:04d}-{mm + 1:02d}")
    return out


def _month_dates(months: list[str], days: tuple[int, ...],
                 not_before: str) -> list[str]:
    """Order dates inside ``months`` (day numbers in ``days``), >= ``not_before``.

    Orders are kept on a few dates per month rather than on every day: the month
    is the only time dimension the customer gives us, and a bounded number of
    distinct dates per node keeps the planned-order count realistic.
    """
    out = [f"{mth}-{d:02d}" for mth in months for d in days]
    return [ds for ds in out if ds >= not_before]


def _split_100(rng: random.Random, k: int) -> list[int]:
    """``k`` integer option ratios, each >= 1, summing to exactly 100."""
    if k <= 1:
        return [100]
    k = min(k, 99)
    cuts = sorted(rng.sample(range(1, 100), k - 1))
    out: list[int] = []
    prev = 0
    for c in cuts:
        out.append(c - prev)
        prev = c
    out.append(100 - prev)
    return out


def _ensure_tables(store) -> None:
    """Create any DeltaSim table the store does not have yet (idempotent)."""
    existing = set(getattr(store, "tables", {}) or ())
    for name, cols in SCHEMA.items():
        if name not in existing:
            store.add_table(name, cols)


def _yld(rng: random.Random, lo: float = 0.85, hi: float = 0.99) -> float:
    return round(rng.uniform(lo, hi), 4)


def part_level(part: str, site: str) -> int:
    """Level of a generated node, derivable from its name (see module docstring).

    Every BOM / Transfer edge produced by ``generate`` runs from a lower level to
    a strictly higher one, which is what keeps the network acyclic.
    """
    if part.startswith("CASDP-"):
        return L_CASDP
    if part.startswith("JDP-"):
        return L_JDP
    if part.startswith("SNP-"):
        return L_DC if site.startswith("DC-") else L_SNP
    if part.startswith("TM32-"):
        for tier, lv in (("-SORT", L_SORT), ("-BUMP", L_BUMP),
                         ("-ASSY", L_ASSY), ("-TEST", L_TEST)):
            if part.endswith(tier):
                return lv
        return L_WAFER
    if part.startswith("RAWX-"):
        return L_RAW_HUB if site == SITE_HUB else L_RAW
    if part.startswith("RAW-"):
        return L_RAW
    return L_RAW_HUB


# --------------------------------------------------------------------------
# generator
# --------------------------------------------------------------------------
def generate(store, preset: str = "medium", seed: int = 42) -> dict:
    """Fill ``store`` with a deterministic TSMC-shaped network.

    Returns {"parts","boms","demands","supplies","sources",
             "customer_demands","product_maps","ms"}.
    """
    t0 = time.perf_counter()
    try:
        cfg = PRESETS[preset]
    except KeyError:
        raise ValueError(
            f"unknown preset {preset!r}; expected one of {sorted(PRESETS)}") from None

    rng = random.Random(seed)
    _ensure_tables(store)

    # ---- spec row writers -------------------------------------------------
    # The network builder below speaks its own compact vocabulary; these writers
    # turn each row into the shape of the vendor Data Spec. Keeping the whole
    # translation here means the generation logic never has to know that lead
    # time lives on PartSource or that on-hand inventory is its own table.
    t_part = store.table("Part")
    t_src = store.table("PartSource")
    t_bom = store.table("BillOfMaterial")
    t_idem = store.table("IndependentDemand")
    t_fc = store.table("ForecastDetail")
    t_sr = store.table("ScheduledReceipt")
    t_oh = store.table("OnHand")
    t_cal = store.table("Calendar")
    t_pm = store.table("ProductToEDPart")
    t_site = store.table("Site")
    t_cust = store.table("Customer")
    t_cd = store.table("CustomerDemand")
    t_map = store.table("SNPtoJDPtoCASDP")
    t_yv = store.table("YieldValue")
    # §55 additions draw from their own stream so every pre-v12 table stays
    # byte-identical for the same seed
    rng2 = random.Random(seed * 7919 + 1)
    version = TODAY.replace("-", "")

    _lot = {}            # node -> (MinimumQty, MultipleQty), read by s_add
    _pm_target = {}      # product -> node, read by cd_add
    _seen_site, _seen_cust = set(), set()
    _n = {"oh": 0}

    def _site_row(site):
        if not site or site in _seen_site:
            return
        _seen_site.add(site)
        t_site.append({"id": site, "Value": site, "Description": f"{site} 廠區",
                       "Region": "TW" if site.startswith(("F", "AP")) else "GLOBAL",
                       "Type": "Internal",
                       "Calendar": ""})          # section 62.4: blank = calendar days

    def _cust_row(cid):
        if not cid or cid in _seen_cust:
            return
        _seen_cust.add(cid)
        t_cust.append({"id": cid, "Id": cid, "Name": cid, "Site": "HQ",
                       "Region": "GLOBAL", "Group": "KeyAccount"})

    def p_add(r):
        node = r["id"]
        _lot[node] = (r.get("min_qty", 0), r.get("multiple_qty", 0))
        _site_row(r["site"])
        t_part.append({
            "id": node, "Name": r["part"], "Site": r["site"],
            "Description": f'{r["part"]} ({r["type"]})', "Type": r["type"],
            "UnitOfMeasure": r.get("uom", "EA"),
            "ProductFamily": r.get("family"), "ProductGroup1": r.get("group"),
            "TM6": r.get("tm6"), "StageSegmentL1": r.get("stage"),
            "GrossDiePerWafer": r.get("gdpw"),
            "AdjustedGrossDiePerWafer": r.get("gdpw"),
            "SafetyStock": r.get("safety_stock", 0),
            "ReferencePart": None,
            # section 62.4: wave-1 part parameters at their behaviour-neutral
            # values (no consumption window, no fence, no coverage, no SLT)
            "BeforeForecastInterval": 0, "AfterForecastInterval": 0,
            "DemandTimeFence": 0, "SafetyStockDays": 0, "SafetyStockPercent": 0,
            "SafetyLeadTime": 0,
            # section 64: single-date CTP, no share fence, the common pool, one
            # seeded (Ignore) multi-level search rule
            "IncrementalRule": "Off", "SupplyShareFence": 0, "Pool": None,
            "MultiLevelSearchRule": "Default", "AllocationMultiple": 0, "UnsatisfiedDemandTolerance": 0,
            # section 63: no excess fence, no minimum shelf life
            "ExcessFence": 0, "MinimumShelfLife": 0,
            "SafetyStockPolicy": "Default",       # section 61.3: one seeded policy row
        })
        if r.get("onhand"):
            _n["oh"] += 1
            t_oh.append({"id": f"OH{_n['oh']:07d}", "PartName": r["part"],
                         "Site": r["site"], "Type": r.get("oh_type", "Available"),
                         "Location": "MAIN", "Quantity": r["onhand"],
                         "ExpiryDate": None, "Pool": None})

    def s_add(r):
        node = f'{r["part"]}@{r["site"]}'
        mn, mu = _lot.get(node, (0, 0))
        primary = r.get("priority", 1) == 1
        transfer = r.get("source_type") == "Transfer"
        t_src.append({
            "id": r["id"], "PartName": r["part"], "Site": r["site"],
            "SupplierId": "XFER" if transfer else "INTERNAL",
            "SourceId": r["id"], "Type": r.get("source_type"),
            "TransferPartName": r["part"] if transfer else None,
            "TransferPartSite": r.get("source_site") if transfer else None,
            "Priority": r.get("priority", 1),
            "FixedLeadTime": r.get("lead_time", 0), "DockToStockLeadTime": 0,
            "MinimumQty": mn if primary else 0,
            "MultipleQty": mu if primary else 0,
            "Yield": r.get("yield", 1.0), "OrderPolicy": "LotForLot",
            "EffectiveInDate": None, "EffectiveOutDate": None,
            "MaximumQty": 0, "PlanningTimeFence": 0,      # section 62.4: no cap, no fence
            "KanbanBinQty": 0, "KanbanBins": 0,           # section 64.6: no kanban
            "SecondaryPriority": 0,
        })

    def b_add(r):
        t_bom.append({
            "id": r["id"], "AssemblyName": r["parent"],
            "AssemblySiteValue": r["parent_site"],
            "ComponentName": r["component"],
            "ComponentSiteValue": r["component_site"],
            "QuantityPer": r["qty_per"], "Scrap": r.get("scrap", 0),
            "Type": r.get("bom_type", "Normal"),
            "OptionRatio": r.get("option_ratio"), "Alternate": "Primary",
            "EffectiveInDate": None, "EffectiveOutDate": None,
            # section 63.2: no substitute groups in the synthetic BOM
            "SubstituteGroup": None, "SubstitutionSequence": 0, "Target": 0,
        })

    def d_add(r):
        """Orders land in IndependentDemand, forecast in ForecastDetail."""
        _cust_row(r.get("customer"))
        if r.get("demand_type") == "Order":
            t_idem.append({
                "id": r["id"], "Id": r["id"], "Line": "1", "Site": r["site"],
                "PartName": r["part"], "Customer": r.get("customer"),
                "OrderType": "Order", "OrderPriority": r.get("priority", 1),
                "DueDate": r["due_date"], "RequestDate": r["due_date"],
                "Quantity": r["qty"], "Status": "Open", "Pool": None,
            })
        else:
            t_fc.append({
                "id": r["id"], "Category": "Baseline",
                "CustomerId": r.get("customer"), "CustomerSite": "HQ",
                "PartName": r["part"], "PartSite": r["site"],
                "Date": r["due_date"], "Quantity": r["qty"],
                "DemandType": r.get("demand_type", "Forecast"),
                "InputUoM": "EA", "UoMQuantity": None,
            })

    def cd_add(r):
        """Customer demand is month-grain forecast — the CASD ceiling itself.

        §55: the same (customer, product, month, qty) also lands in the
        CustomerDemand inbox (Category JD, EA) as the input of Demand Conversion.
        """
        _cust_row(r.get("customer"))
        node = _pm_target.get(r["product"])
        if node is None:
            return
        part, _, site = node.partition("@")
        month = str(r["month"])[:7]
        t_fc.append({
            "id": r["id"], "Category": "CASD", "CustomerId": r.get("customer"),
            "CustomerSite": "HQ", "PartName": part, "PartSite": site,
            "Date": _month_end(month), "Quantity": r["qty"],
            "DemandType": "CASD", "InputUoM": "EA", "UoMQuantity": None,
        })
        t_cd.append({
            "id": r["id"].replace("CD", "CDM", 1), "CustomerId": r.get("customer"),
            "CustomerSite": "HQ", "Product": r["product"], "Category": "JD",
            "Month": month, "InputUoM": "EA", "Quantity": r["qty"],
            "Version": version, "Status": "New", "ReceivedAt": TODAY,
        })

    def u_add(r):
        t_sr.append({
            "id": r["id"], "Id": r["id"], "Line": "1", "Site": r["site"],
            "Type": r.get("supply_type", "PO"), "PartName": r["part"],
            "Status": "Open", "Supplier": "INTERNAL",
            "StartDate": r["due_date"], "DueDate": r["due_date"],
            "Quantity": r["qty"],
            "ExpiryDate": None,                   # section 63.4: lots never expire
            "Pool": None,                         # section 64.3: the common pool
        })

    def c_add(r):
        t_cal.append({"id": r["id"], "Name": "Default", "Date": r["date"],
                      "Workday": r["workday"]})

    def pm_add(r):
        _pm_target[r["product"]] = f'{r["ed_part"]}@{r["ed_site"]}'
        t_pm.append({"id": r["id"], "Product": r["product"],
                     "EDPartName": r["ed_part"], "EDPartSite": r["ed_site"]})

    dem_dates = _iso_range(TODAY, DEMAND_HORIZON_DAYS)
    sup_dates = _iso_range(TODAY, SUPPLY_HORIZON_DAYS)
    cd_months = _months(CD_MONTH_START, CD_MONTHS)
    ed_order_dates = _month_dates(cd_months, CD_ORDER_DAYS, TODAY)

    # ---- calendar (weekends are non-workdays) ----------------------------
    for ds in _iso_range(_shift(TODAY, -CALENDAR_BACK_DAYS), CALENDAR_DAYS):
        c_add({"id": ds, "date": ds, "workday": 0 if _dt.date.fromisoformat(ds).weekday() >= 5 else 1})
    # section 62.4: a second calendar, "Workday" (Monday to Friday), that
    # GlobalSetting.LeadTimeCalendar / Site.Calendar can name; nothing names
    # it by default, so lead times stay calendar days
    for ds in _iso_range(_shift(TODAY, -CALENDAR_BACK_DAYS), CALENDAR_DAYS):
        t_cal.append({"id": f"WD-{ds}", "Name": "Workday", "Date": ds,
                      "Workday": 0 if _dt.date.fromisoformat(ds).weekday() >= 5 else 1})

    n_src = 0

    def add_source(part: str, site: str, stype: str, source_site, lead: float,
                   yld: float, priority: int) -> None:
        nonlocal n_src
        n_src += 1
        s_add({"id": f"PS{n_src:07d}", "part": part, "site": site,
               "source_type": stype, "source_site": source_site,
               "lead_time": lead, "yield": yld, "priority": priority})

    n_bom = 0

    def add_bom(parent: tuple[str, str], comp: tuple[str, str], qty_per: float,
                bom_type: str, option_ratio, scrap: float) -> None:
        nonlocal n_bom
        n_bom += 1
        b_add({"id": f"B{n_bom:08d}", "parent": parent[0], "parent_site": parent[1],
               "component": comp[0], "component_site": comp[1],
               "qty_per": qty_per, "bom_type": bom_type,
               "option_ratio": option_ratio, "scrap": scrap})

    # ======================================================================
    # L0  CASDP-*  (Config, corporate)
    # ======================================================================
    casdp: list[tuple[str, str]] = []
    for i in range(cfg["casdp"]):
        part = f"CASDP-{i + 1:04d}"
        fam = TECH_FAMILIES[i % len(TECH_FAMILIES)]
        p_add({"id": f"{part}@{SITE_CORP}", "part": part, "site": SITE_CORP,
               "type": "Config", "lead_time": 0, "yield": _yld(rng, 0.97, 0.99),
               "min_qty": 0, "multiple_qty": 0, "safety_stock": 0, "onhand": 0,
               "uom": "EA", "family": fam})
        add_source(part, SITE_CORP, "Make", None, 0, 0.99, 1)
        casdp.append((part, SITE_CORP))

    # ======================================================================
    # L1  JDP-*  (Config, per region)
    # ======================================================================
    jdp: list[tuple[str, str]] = []
    for i in range(cfg["jdp"]):
        part = f"JDP-{i + 1:05d}"
        site = JDP_SITES[i % len(JDP_SITES)]
        fam = TECH_FAMILIES[i % len(TECH_FAMILIES)]
        p_add({"id": f"{part}@{site}", "part": part, "site": site,
               "type": "Config", "lead_time": 0, "yield": _yld(rng, 0.97, 0.99),
               "min_qty": 0, "multiple_qty": 0, "safety_stock": 0, "onhand": 0,
               "uom": "EA", "family": fam})
        add_source(part, site, "Make", None, 0, 0.99, 1)
        jdp.append((part, site))

    # ======================================================================
    # L3  SNP-*  (Make, plant planning item, die units)
    # ======================================================================
    snp: list[tuple[str, str]] = []
    snp_family: list[str] = []
    for i in range(cfg["snp"]):
        part = f"SNP-{i + 1:05d}"
        site = FAB_SITES[i % len(FAB_SITES)]
        fam = TECH_FAMILIES[rng.randrange(len(TECH_FAMILIES))]
        snp_family.append(fam)
        lead = rng.randint(2, 6)
        p_add({"id": f"{part}@{site}", "part": part, "site": site,
               "type": "Make", "lead_time": lead, "yield": _yld(rng),
               "min_qty": rng.choice((1000, 2000, 5000)),
               "multiple_qty": rng.choice((0, 500, 1000)),
               "safety_stock": rng.choice((0, 2000, 5000, 10000, 20000)),
               "onhand": rng.randrange(0, 60000, 1000),
               "uom": "EA", "family": fam})
        add_source(part, site, "Make", None, lead, _yld(rng), 1)
        snp.append((part, site))

    # ======================================================================
    # L2  SNP-*@DC-*  (Transfer mirror of a plant item, regional warehouse)
    # ======================================================================
    dc: list[tuple[str, str]] = []
    for k, i in enumerate(sorted(rng.sample(range(cfg["snp"]), min(cfg["snp_dc"], cfg["snp"])))):
        part, src_site = snp[i]
        site = DC_SITES[k % len(DC_SITES)]
        lead = rng.randint(3, 14)
        p_add({"id": f"{part}@{site}", "part": part, "site": site,
               "type": "Transfer", "lead_time": lead, "yield": _yld(rng, 0.97, 0.99),
               "min_qty": rng.choice((0, 1000)), "multiple_qty": rng.choice((0, 500)),
               "safety_stock": rng.choice((0, 1000, 3000, 8000)),
               "onhand": rng.randrange(0, 30000, 1000),
               "uom": "EA", "family": snp_family[i]})
        # exactly one Transfer source per Transfer part (no demand duplication)
        add_source(part, site, "Transfer", src_site, lead, 0.99, 1)
        dc.append((part, site))

    # ======================================================================
    # L4  TM32-* wafer  +  L5..L8 process stages (Make)
    # ======================================================================
    wafer: list[tuple[str, str]] = []
    gdpw: list[int] = []
    wafer_tm6: list[str] = []
    stage_parts: list[tuple[tuple[str, str], str]] = []   # ((part,site), tier)
    stage_specs = (
        ("SORT", FAB_SITES, (2, 6)),      # sort stays in the fab
        ("BUMP", BUMP_SITES, (5, 11)),    # bump / CoWoS site
        ("ASSY", ASSY_SITES, (4, 10)),
        ("TEST", TEST_SITES, (3, 8)),
    )

    for i in range(cfg["wafer"]):
        base = f"TM32-{i + 1:05d}"
        fab = FAB_SITES[i % len(FAB_SITES)]
        fam = TECH_FAMILIES[rng.randrange(len(TECH_FAMILIES))]
        g = rng.randint(300, 800)                 # gross die per wafer (§55: 300-800 per TM6)
        gdpw.append(g)
        tm6 = f"T{i + 1:05d}"                     # §54: six-char representative code
        wafer_tm6.append(tm6)
        w_lead = rng.randint(40, 75)              # fab cycle time, calendar days
        # §55: the wafer item is the front-end (WF) part of its SNP chain: it carries
        # the TM6, the GDPW, the WF unit and a Nettable on-hand row
        p_add({"id": f"{base}@{fab}", "part": base, "site": fab, "type": "Make",
               "lead_time": w_lead, "yield": _yld(rng),
               "min_qty": 25, "multiple_qty": 25,
               "safety_stock": rng.choice((0, 25, 50, 100, 200)),
               "onhand": rng.randrange(0, 600, 25),
               "uom": "WF", "family": fam, "tm6": tm6, "gdpw": g, "stage": "WF",
               "oh_type": "Nettable"})
        add_source(base, fab, "Make", None, w_lead, _yld(rng), 1)
        wafer.append((base, fab))
        stage_parts.append(((base, fab), "wafer"))

        # stage chain hangs below the wafer item, one level per stage
        prev = (base, fab)
        for tier, sites, lead_rng in stage_specs:
            part = f"{base}-{tier}"
            site = sites[rng.randrange(len(sites))]
            lead = rng.randint(*lead_rng)
            p_add({"id": f"{part}@{site}", "part": part, "site": site, "type": "Make",
                   "lead_time": lead, "yield": _yld(rng),
                   "min_qty": 25, "multiple_qty": rng.choice((0, 25)),
                   "safety_stock": rng.choice((0, 0, 25, 50, 100)),
                   "onhand": rng.randrange(0, 400, 25),
                   "uom": "WFR", "family": fam, "tm6": tm6})
            add_source(part, site, "Make", None, lead, _yld(rng), 1)
            node = (part, site)
            # wafer -> SORT -> BUMP -> ASSY -> TEST, same wafer flowing through
            add_bom(prev, node, 1.0, "Normal", None, round(rng.uniform(0.0, 0.03), 4))
            stage_parts.append((node, tier))
            prev = node

    # ======================================================================
    # L9/L10  RAW-* (Buy at plant) and RAWX-* (Transfer from HUB)
    # ======================================================================
    raw_consumable: list[tuple[str, str]] = []     # what a Make part may consume
    for i in range(cfg["raw"]):
        part = f"RAW-{i + 1:05d}"
        site = RAW_SITES[i % len(RAW_SITES)]
        lead = rng.randint(14, 60)
        p_add({"id": f"{part}@{site}", "part": part, "site": site, "type": "Buy",
               "lead_time": lead, "yield": _yld(rng),
               "min_qty": rng.choice((10, 50, 100, 500)),
               "multiple_qty": rng.choice((0, 5, 10, 25)),
               "safety_stock": rng.choice((0, 50, 100, 500, 1000)),
               "onhand": rng.randrange(0, 5000, 50),
               "uom": RAW_UOMS[rng.randrange(len(RAW_UOMS))],
               "family": MAT_FAMILIES[rng.randrange(len(MAT_FAMILIES))]})
        add_source(part, site, "Buy", None, lead, _yld(rng), 1)
        if rng.random() < 0.3:      # alternate vendor, lower priority
            add_source(part, site, "Buy", None, lead + rng.randint(5, 20), _yld(rng), 2)
        raw_consumable.append((part, site))

    for i in range(cfg["raw_xfer"]):
        part = f"RAWX-{i + 1:05d}"
        site = RAW_SITES[i % len(RAW_SITES)]
        fam = MAT_FAMILIES[rng.randrange(len(MAT_FAMILIES))]
        uom = RAW_UOMS[rng.randrange(len(RAW_UOMS))]
        hub_lead = rng.randint(21, 70)
        # L10 central hub stock (Buy)
        p_add({"id": f"{part}@{SITE_HUB}", "part": part, "site": SITE_HUB, "type": "Buy",
               "lead_time": hub_lead, "yield": _yld(rng),
               "min_qty": rng.choice((100, 500, 1000)),
               "multiple_qty": rng.choice((0, 50, 100)),
               "safety_stock": rng.choice((0, 500, 1000, 5000)),
               "onhand": rng.randrange(0, 20000, 100),
               "uom": uom, "family": fam})
        add_source(part, SITE_HUB, "Buy", None, hub_lead, _yld(rng), 1)
        # L9 plant-side Transfer mirror
        x_lead = rng.randint(3, 14)
        p_add({"id": f"{part}@{site}", "part": part, "site": site, "type": "Transfer",
               "lead_time": x_lead, "yield": _yld(rng, 0.97, 0.99),
               "min_qty": rng.choice((0, 50, 100)), "multiple_qty": rng.choice((0, 25)),
               "safety_stock": rng.choice((0, 100, 500)),
               "onhand": rng.randrange(0, 3000, 50),
               "uom": uom, "family": fam})
        add_source(part, site, "Transfer", SITE_HUB, x_lead, 0.99, 1)
        raw_consumable.append((part, site))

    # ---- Make parts consume raw materials --------------------------------
    raw_n = len(raw_consumable)
    knob_by_tier = {
        "wafer": FANOUT["raw_per_wafer"], "SORT": FANOUT["raw_per_sort"],
        "BUMP": FANOUT["raw_per_bump"], "ASSY": FANOUT["raw_per_assy"],
        "TEST": FANOUT["raw_per_test"],
    }
    for node, tier in stage_parts:
        lo, hi = knob_by_tier[tier]
        k = min(rng.randint(lo, hi), raw_n)
        seen = set()
        for _ in range(k):
            j = rng.randrange(raw_n)
            if j in seen:
                continue
            seen.add(j)
            add_bom(node, raw_consumable[j], round(rng.uniform(0.02, 6.0), 4),
                    "Normal", None, round(rng.uniform(0.0, 0.05), 4))

    # ---- SNP -> wafer: the die/wafer conversion, qty_per = 1/GDPW --------
    wafer_n = len(wafer)
    snp_tm6: dict[str, str] = {}                  # SNP part name -> TM6 of its first wafer
    wafers_of_snp: dict[str, list[int]] = {}      # SNP part name -> wafer indexes (§60 groups)
    for node in snp:
        k = rng.randint(*FANOUT["wafer_per_snp"])
        seen = set()
        for _ in range(min(k, wafer_n)):
            j = rng.randrange(wafer_n)
            if j in seen:
                continue
            seen.add(j)
            add_bom(node, wafer[j], round(1.0 / gdpw[j], 8), "Normal", None,
                    round(rng.uniform(0.0, 0.02), 4))
            snp_tm6.setdefault(node[0], wafer_tm6[j])
            wafers_of_snp.setdefault(node[0], []).append(j)
    for part, site in snp + dc:                  # the SNP (and its DC mirror) share the TM6
        tm6 = snp_tm6.get(part)
        if tm6:
            t_part.set(t_part.idx_of(f"{part}@{site}"), "TM6", tm6)

    # ---- Planning layer: CASDP -> JDP -> (SNP | SNP@DC) ------------------
    jdp_n = len(jdp)
    jdps_of_casdp: dict[str, list[str]] = {}
    for node in casdp:
        k = min(rng.randint(*FANOUT["jdp_per_casdp"]), jdp_n)
        picks = rng.sample(range(jdp_n), k)
        for ratio, j in zip(_split_100(rng, k), picks):
            add_bom(node, jdp[j], 1.0, "Planning", ratio,
                    round(rng.uniform(0.0, 0.01), 4))
            jdps_of_casdp.setdefault(node[0], []).append(jdp[j][0])

    sellable = snp + dc            # JDP children live at L3 and L2, both > L1
    sell_n = len(sellable)
    snps_of_jdp: dict[str, list[str]] = {}
    for node in jdp:
        k = min(rng.randint(*FANOUT["snp_per_jdp"]), sell_n)
        picks = rng.sample(range(sell_n), k)
        for ratio, j in zip(_split_100(rng, k), picks):
            add_bom(node, sellable[j], 1.0, "Planning", ratio,
                    round(rng.uniform(0.0, 0.01), 4))
            lst = snps_of_jdp.setdefault(node[0], [])
            if sellable[j][0] not in lst:
                lst.append(sellable[j][0])

    # ---- §55 SNPtoJDPtoCASDP: read back off the Planning BOM links -------
    n_map = 0
    for casdp_part, jdps_ in jdps_of_casdp.items():
        for jdp_part in jdps_:
            for snp_part in snps_of_jdp.get(jdp_part, ()):
                n_map += 1
                t_map.append({"id": f"MAP{n_map:06d}", "TM6": snp_tm6.get(snp_part),
                              "SNP": snp_part, "JDP": jdp_part, "CASDP": casdp_part})

    # ---- §60 product groups: one per CASDP (own random stream, so every
    #      pre-v13 table stays byte-identical), inherited down the chain; the
    #      first assignment wins where a JDP / SNP / wafer serves several parents
    rng3 = random.Random(seed * 104729 + 3)
    group_of_part: dict[str, str] = {}            # part name -> group
    for part, _site in casdp:
        group_of_part[part] = PRODUCT_GROUPS[rng3.randrange(len(PRODUCT_GROUPS))]
        for jdp_part in jdps_of_casdp.get(part, ()):
            group_of_part.setdefault(jdp_part, group_of_part[part])
            for snp_part in snps_of_jdp.get(jdp_part, ()):
                group_of_part.setdefault(snp_part, group_of_part[jdp_part])
                for j in wafers_of_snp.get(snp_part, ()):
                    group_of_part.setdefault(wafer[j][0], group_of_part[snp_part])
    for (part, site), tier in stage_parts:
        if tier != "wafer":                       # TM32-x-SORT/BUMP/ASSY/TEST follow their wafer
            base_part = part.rsplit("-", 1)[0]
            if base_part in group_of_part:
                group_of_part.setdefault(part, group_of_part[base_part])
    for i in range(t_part.n):
        g = group_of_part.get(t_part.get(i, "Name"))
        if g is not None:
            t_part.set(i, "ProductGroup1", g)

    # ---- §55 YieldValue: SortM / AS_Test per plant SNP, effective from the
    #      first ceiling month (own random stream) ---------------------------
    n_yv = 0
    for part, site in snp:
        for item, lo, hi in (("SortM", 0.93, 0.99), ("AS_Test", 0.90, 0.98)):
            n_yv += 1
            t_yv.append({"id": f"YV{n_yv:06d}", "PartName": part, "Site": site,
                         "YieldItem": item, "EffectiveDate": f"{CD_MONTH_START}-01",
                         "YieldValue": round(rng2.uniform(lo, hi), 4)})

    # ======================================================================
    # Demand: customer orders on the EDPart tier, forecast on JDP,
    #         plant/warehouse orders on the sellable layer
    # ======================================================================
    # The long-range JDP plan is bucketed like a real aggregate forecast: one
    # due_date per planning bucket. Orders on the sellable layer keep daily
    # dates. Bucketing is what keeps the number of distinct shortage dates per
    # node (hence planned orders) realistic instead of one order per day.
    n_dem = 0

    # ---- EDPart tier: the real customer orders ---------------------------
    # These are genuine orders ("Order"), not a forecast: the forecast side of
    # this tier is CustomerDemand (the ceiling) further down. Both sides are
    # keyed by (node, month), so the dates stay inside the ceiling window.
    # Customer orders carry no priority dimension (section 14) -> constant 1.
    ed_orders: dict[tuple[str, str], dict[str, float]] = {}
    n_ed_dates = len(ed_order_dates)
    lo, hi = FANOUT["dem_per_casdp"]
    for part, site in casdp:
        by_month = ed_orders.setdefault((part, site), {})
        for _ in range(rng.randint(lo, hi)):
            qty = float(rng.randrange(20000, 400000, 1000))
            due = ed_order_dates[rng.randrange(n_ed_dates)]
            n_dem += 1
            d_add({"id": f"D{n_dem:07d}", "part": part, "site": site, "qty": qty,
                   "due_date": due, "priority": 1, "demand_type": "Order",
                   "customer": KEY_ACCOUNTS[rng.randrange(len(KEY_ACCOUNTS))]})
            by_month[due[:7]] = by_month.get(due[:7], 0.0) + qty

    dem_plan = (
        (jdp, "dem_per_jdp", "Forecast", (5000, 120000, 500), FORECAST_BUCKET_DAYS),
        (snp, "dem_per_snp", "Order", (1000, 60000, 500), 1),
        (dc, "dem_per_dc", "Order", (500, 30000, 500), 1),
    )
    for nodes, knob, dtype, (q_lo, q_hi, q_step), bucket in dem_plan:
        lo, hi = FANOUT[knob]
        dates = dem_dates[::bucket] if bucket > 1 else dem_dates
        n_dates = len(dates)
        for part, site in nodes:
            for _ in range(rng.randint(lo, hi)):
                n_dem += 1
                d_add({"id": f"D{n_dem:07d}", "part": part, "site": site,
                       "qty": float(rng.randrange(q_lo, q_hi, q_step)),
                       "due_date": dates[rng.randrange(n_dates)],
                       "priority": rng.randint(1, 5), "demand_type": dtype,
                       "customer": CUSTOMERS[rng.randrange(len(CUSTOMERS))]})

    # ======================================================================
    # Supply: open POs on Buy parts, open WOs on Make/Transfer parts
    # ======================================================================
    n_sup = 0
    sup_pool: list[tuple[str, str, str]] = []
    for part, site in raw_consumable:
        sup_pool.append((part, site, "PO"))
    for node, _tier in stage_parts:
        sup_pool.append((node[0], node[1], "WO"))
    for part, site in snp:
        sup_pool.append((part, site, "WO"))
    for part, site in dc:
        sup_pool.append((part, site, "XFER"))
    pool_n = len(sup_pool)
    for _ in range(cfg["supply"]):
        part, site, stype = sup_pool[rng.randrange(pool_n)]
        n_sup += 1
        qty = 25.0 * rng.randint(1, 40) if stype in ("WO", "XFER") else float(rng.randrange(50, 4000, 50))
        u_add({"id": f"SUP{n_sup:07d}", "part": part, "site": site, "qty": qty,
               "due_date": sup_dates[rng.randrange(SUPPLY_HORIZON_DAYS)],
               "supply_type": stype})

    # ---- §55 front-end supply: one FECASD receipt per WF wafer item, and WIP
    #      on every other SORT stage (own random stream; existing rows keep
    #      their PO / WO / XFER types and count as "Incoming") ---------------
    for part, site in wafer:
        n_sup += 1
        u_add({"id": f"SUP{n_sup:07d}", "part": part, "site": site,
               "qty": 25.0 * rng2.randint(2, 20),
               "due_date": sup_dates[rng2.randrange(SUPPLY_HORIZON_DAYS)],
               "supply_type": "FECASD"})
    for k, (node, tier) in enumerate(stage_parts):
        if tier == "SORT" and k % 2 == 0:
            n_sup += 1
            u_add({"id": f"SUP{n_sup:07d}", "part": node[0], "site": node[1],
                   "qty": 25.0 * rng2.randint(1, 10),
                   "due_date": sup_dates[rng2.randrange(SUPPLY_HORIZON_DAYS)],
                   "supply_type": "WIP"})
    _site_row("DummyDC")                          # §54: the demand site

    # ======================================================================
    # §63.1 capacity: two LoadOnly constraints per back-end site (BOND for the
    # bump / assembly stages, TEST for the test stage), every Make stage part
    # at the site loading one unit per unit (ConstraintFactor 1), and a daily
    # Rate worth 1.2 x the site's monthly demand. "Monthly demand" is the
    # site's open work orders over the supply horizon scaled to a month (the
    # only demand figure a back-end site has before a plan exists), floored at
    # one wafer lot a day. LoadOnly never changes the plan, so every number
    # here is behaviour-neutral; no random stream is consumed.
    # ======================================================================
    t_con = store.table("Constraint")
    t_cav = store.table("ConstraintAvailable")
    t_scn = store.table("SourceConstraint")
    backend_sites = sorted(set(BUMP_SITES) | set(ASSY_SITES) | set(TEST_SITES))
    load_parts: dict[tuple[str, str], list[tuple[str, str]]] = {}   # (constraint, site) -> parts
    for (part, site), tier in stage_parts:
        if site not in backend_sites or tier == "wafer":
            continue
        cname = "TEST" if tier == "TEST" else "BOND"
        load_parts.setdefault((cname, site), []).append((part, site))
    wo_by_part: dict[tuple[str, str], float] = {}
    for i in range(t_sr.n):
        if t_sr.get(i, "Type") == "WO":
            k = (t_sr.get(i, "PartName"), t_sr.get(i, "Site"))
            wo_by_part[k] = wo_by_part.get(k, 0.0) + float(t_sr.get(i, "Quantity") or 0.0)
    n_con = n_scn = 0
    for site in backend_sites:
        for cname in ("BOND", "TEST"):
            n_con += 1
            t_con.append({"id": f"CON{n_con:04d}", "Name": cname, "Site": site,
                          "Type": "LoadOnly", "Calendar": ""})
            parts = load_parts.get((cname, site), [])
            monthly = sum(wo_by_part.get(p, 0.0) for p in parts) * (30.0 / SUPPLY_HORIZON_DAYS)
            rate = max(25.0, 25.0 * -(-(1.2 * monthly / 30.0) // 25.0))   # ceil to a 25-wafer lot
            t_cav.append({"id": f"CAV{n_con:04d}", "ConstraintName": cname, "Site": site,
                          "Date": TODAY, "Rate": rate})
            for part, psite in parts:
                n_scn += 1
                t_scn.append({"id": f"SCN{n_scn:06d}", "PartName": part, "Site": psite,
                              "ConstraintName": cname, "ConstraintSite": site,
                              "ConstraintFactor": 1.0, "FixedConstraintFactor": 0.0})

    # ======================================================================
    # §63.2 substitution: every TM32 wafer gets an alternate wafer of the same
    # fab (the next wafer item in that fab, cyclic) under AlternatePart Type
    # "ALT", whose seeded AlternatePartType rule is Ignore -- behaviour-neutral
    # until a planner flips the type to Substitute / Interchangeable. The
    # Part count is pinned by the golden digests, so the alternate is an
    # existing wafer node rather than a new "-ALT" part.
    # ======================================================================
    t_alt = store.table("AlternatePart")
    by_fab: dict[str, list[tuple[str, str]]] = {}
    for part, fab in wafer:
        by_fab.setdefault(fab, []).append((part, fab))
    n_alt = 0
    for fab in sorted(by_fab):
        ws = by_fab[fab]
        if len(ws) < 2:
            continue
        for k, (part, site) in enumerate(ws):
            alt, _ = ws[(k + 1) % len(ws)]
            n_alt += 1
            t_alt.append({"id": f"ALT{n_alt:05d}", "PrimaryPartName": part, "PrimaryPartSite": site,
                          "SubstitutePartName": alt, "SubstitutePartSite": site,
                          "Sequence": 1, "Type": "ALT",
                          "EffectiveInDate": None, "EffectiveOutDate": None})

    # ======================================================================
    # ProductMap: one customer-facing product code per EDPart, 1:1
    # ======================================================================
    # The customer buys a product; the product is one final part (the EDPart).
    # Everything below the EDPart is the mix the planner may re-weight, which is
    # why the customer side never mentions a site.
    n_pm = 0
    products: list[tuple[str, str, str]] = []        # (product, ed_part, ed_site)
    for i, (part, site) in enumerate(casdp):
        product = f"PRD-{i + 1:04d}"
        n_pm += 1
        pm_add({"id": f"PM{n_pm:05d}", "product": product,
                "ed_part": part, "ed_site": site})
        products.append((product, part, site))

    # ======================================================================
    # CustomerDemand: the monthly ceiling, per customer x product x month
    # ======================================================================
    # Anchored on the real order total of the same (EDPart, month). Shortfalls
    # are shaped per PRODUCT rather than sprinkled over every month: roughly
    # CD_TIGHT_RATE of the products run short in one or two months, which is
    # what a tight product line actually looks like, and the first product is
    # always one of them so the over-allocation report has content on first load
    # even for the 'small' preset. Quantities are whole multiples of CD_UNIT and
    # the per-month customer rows sum back to exactly the intended ceiling.
    n_cd = 0
    acc_lo, acc_hi = FANOUT["accounts_per_product"]
    for p_i, (product, part, site) in enumerate(products):
        by_month = ed_orders.get((part, site), {})
        avg = sum(by_month.values()) / len(by_month) if by_month else 60000.0
        roster = rng.sample(KEY_ACCOUNTS, min(rng.randint(acc_lo, acc_hi),
                                             len(KEY_ACCOUNTS)))
        tight = p_i == 0 or rng.random() < CD_TIGHT_RATE
        short_months = set()
        if tight:
            k_short = 2 if rng.random() < CD_TWO_MONTH_RATE else 1
            # only a month that actually carries orders can come out over
            pool = [m for m in cd_months if by_month.get(m, 0.0) > 1000.0] or cd_months
            short_months = set(rng.sample(pool, min(k_short, len(pool))))
        for month in cd_months:
            orders = by_month.get(month, 0.0)
            base = orders if orders > 0.0 else avg
            if month in short_months:
                ceiling = float(int(base * rng.uniform(*CD_SHORT) / 1000.0) * 1000)
                if orders > 1000.0 and ceiling >= orders:   # keep it truly short
                    ceiling = orders - 1000.0
            else:
                ceiling = float(int(base * rng.uniform(*CD_HEADROOM) / 1000.0) * 1000)
                if ceiling <= orders:                       # keep it truly covered
                    ceiling = orders + 1000.0
            ceiling = max(1000.0, ceiling)

            # most accounts buy only a subset of the months
            picks = rng.sample(roster, rng.randint(1, len(roster)))
            units = int(ceiling / CD_UNIT)
            if units < len(picks):
                picks = picks[:max(1, units)]
            k = len(picks)
            rest = units - k
            alloc = [1 + rest * share // 100 for share in _split_100(rng, k)]
            alloc[0] += units - sum(alloc)                  # exact, no drift
            for customer, u in zip(picks, alloc):
                n_cd += 1
                cd_add({"id": f"CD{n_cd:07d}", "customer": customer,
                        "product": product, "month": month,
                        "qty": float(u) * CD_UNIT})

    return {
        "parts": t_part.n,
        "boms": t_bom.n,
        "demands": t_idem.n,
        "forecast": t_fc.n,
        "supplies": t_sr.n,
        "sources": t_src.n,
        "onhand": t_oh.n,
        "sites": t_site.n,
        "customers": t_cust.n,
        "product_maps": t_pm.n,
        "customer_demands": t_cd.n,
        "snp_map": t_map.n,
        "yield_values": t_yv.n,
        "product_groups": len(set(group_of_part.values())),
        "constraints": t_con.n,
        "source_constraints": t_scn.n,
        "alternate_parts": t_alt.n,
        "ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }
