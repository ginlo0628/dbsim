# -*- coding: utf-8 -*-
"""v14 acceptance (CONTRACTS.md section 61.2-61.5): the knob registry, the
policy resolver and the honesty of every knob's status.

Registry integrity: every KnobSpec points at a column that exists, enum
defaults are allowed values, implemented knobs name the pass that reads them,
CONTROL_SCHEMA / ENUMS / GOVERNS are the registry's own derivations, and the
Maestro catalog carries only names / kinds / values.

Status honesty, on two hand-built networks:
  * every ``implemented`` knob, flipped to some non-default value, changes the
    observable its ``read_by`` pass produces -- the full plan for the node
    passes, the Balance rows for ``balance``, the conversion output (and the
    publish rows) for ``conversion``. A knob that changes nothing is not
    implemented, whatever its record says;
  * every ``planned`` knob, set to any allowed value, changes none of the three.
    Its table and column exist and the UI can edit it, but the engine does not
    read it yet -- so flipping it must be inert.
"""
import hashlib
import json
import os
import re
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ["DELTASIM_AUTOLOAD"] = "0"

import app as appmod  # noqa: E402
from core.scenario import CONTROL_TABLES as SCENARIO_CONTROL_TABLES  # noqa: E402
from data import knobs  # noqa: E402
from data import registry  # noqa: E402
from data.schema import SCHEMA  # noqa: E402
from engine import conversion  # noqa: E402
from engine import mrp  # noqa: E402
from engine.incremental import IncrementalPlanner  # noqa: E402
from engine.mrp import TODAY, plan  # noqa: E402
from engine.passes import context as pass_ctx  # noqa: E402
from engine.policy import PolicyContext, resolve  # noqa: E402
from tests.test_pipeline_golden import event_rows, planned_rows  # noqa: E402

CATALOG = os.path.join(ROOT, "data", "knobs_catalog.json")
CJK = re.compile(r"[一-鿿]")
NODE_PASSES = ("prepare", "shape", "net", "explode")
MONTHS = ("2026-10", "2026-11", "2026-12", "2027-01")


def sha(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode("utf-8")).hexdigest()


# =============================================================================
# 1. registry integrity
# =============================================================================

def test_families_are_the_twenty_of_section_61_4():
    want = ["lead_time", "netting", "order_policy", "safety_stock", "sourcing", "mps_consumption",
            "scheduling", "promising", "pegging", "priority_allocation", "capacity", "substitution",
            "coproducts", "expiry", "effectivity", "pooling", "attributes", "mls", "forecasting",
            "optimization", "global"]     # section 74 adds attributes
    assert list(knobs.FAMILY_IDS) == want
    assert [f["id"] for f in knobs.FAMILIES] == want
    for f in knobs.FAMILIES:
        assert f["en"] and f["zh"] and CJK.search(f["zh"]) and not CJK.search(f["en"])


def test_registry_has_about_a_hundred_knobs_with_honest_counts():
    c = knobs.counts()
    assert c["implemented"] >= 30, c
    assert c["planned"] >= 50, c                          # sections 74 / 75 implemented a few
    assert 90 <= len(knobs.KNOBS) <= 260, len(knobs.KNOBS)     # section 64: wave 3 registers ~25 more; 74 / 75 ~15
    assert sum(c.values()) == len(knobs.KNOBS)


@pytest.mark.parametrize("name", sorted(knobs.KNOBS))
def test_knob_record_is_well_formed(name):
    k = knobs.KNOBS[name]
    assert k.name == name
    assert k.family in knobs.FAMILY_IDS
    assert k.scope in knobs.SCOPES and k.kind in knobs.KINDS
    assert k.status in knobs.STATUSES and k.wave in knobs.WAVES
    assert k.read_by is None or k.read_by in knobs.READ_BY
    # table / column exist: a control table of the registry or an input table
    if k.table in knobs.CONTROL_TABLES:
        assert k.column in registry.CONTROL_SCHEMA[k.table], (name, k.table, k.column)
        assert k.column not in ("id", "value", "description")
    else:
        assert k.table in SCHEMA, (name, k.table)
        assert k.column in SCHEMA[k.table], (name, k.table, k.column)
    # values and defaults
    if k.kind in ("enum", "yn"):
        allowed = k.allowed()
        assert allowed and k.default in allowed, (name, k.default, allowed)
        for v in (k.defaults_by_value or {}).values():
            assert v in allowed
        if k.kind == "enum":
            assert len(set(allowed)) == len(allowed) >= 2
    elif k.kind == "int":
        lo, hi = k.values
        assert lo <= k.default <= hi and isinstance(k.default, int)
    elif k.kind == "number":
        assert isinstance(k.default, (int, float))
    elif k.kind == "date":
        assert k.default is None
    else:
        assert k.default is None or isinstance(k.default, str)
    # bilingual description, English default UI
    assert k.en.strip() and k.zh.strip()
    assert not CJK.search(k.en), (name, k.en)
    assert CJK.search(k.zh), (name, k.zh)
    # an implemented knob must say which pass reads it
    if k.status == "implemented":
        assert k.read_by is not None, name
    # the wire form the UI consumes
    d = k.to_dict()
    assert d["name"] == name and d["status"] == k.status and "values" in d
    if k.kind == "int":
        assert d["values"] == [k.values[0], k.values[1]]
    elif k.kind in ("enum", "yn"):
        assert d["values"] == k.allowed()
    else:
        assert d["values"] is None


def test_control_schema_enums_and_governs_are_generated_from_the_registry():
    assert registry.CONTROL_SCHEMA == knobs.control_schema()
    assert registry.ENUMS == knobs.enums()
    assert registry.GOVERNS == knobs.governs()
    assert set(registry.CONTROL_SCHEMA) == set(knobs.CONTROL_TABLES)
    for table, cols in registry.CONTROL_SCHEMA.items():
        assert cols[0] == "id" and cols[1] == "value" and "description" in cols
        knob_cols = {k.column for k in knobs.knobs_for_table(table)}
        rest = set(cols) - {"id", "value", "description"}
        assert rest == knob_cols, (table, rest ^ knob_cols)
        assert len(cols) == len(set(cols)), table
    for (table, col), allowed in registry.ENUMS.items():
        spec = next(k for k in knobs.knobs_for_table(table) if k.column == col)
        assert spec.kind in ("enum", "yn") and allowed == spec.allowed()
    # the v13 constants still read as they did
    assert registry.PRODUCT_GROUP_DEFAULTS == {
        "orders_count": "Y", "orders_consume": "Y", "forecast_categories": "",
        "ceiling_categories": "", "onhand_types": "", "fe_types": "", "wip_types": "WIP",
        "sr_ignore_types": "", "planned_count": "Y", "horizon_months": 12}
    assert registry.POLICY_DEFAULTS == conversion.POLICY_DEFAULTS


def test_every_layer_agrees_on_the_control_table_set():
    names = set(knobs.CONTROL_TABLES)
    assert names == set(SCENARIO_CONTROL_TABLES), "core.scenario.CONTROL_TABLES"
    assert names == set(mrp.CONTROL_KEYS), "engine.mrp.CONTROL_KEYS"
    assert names == {n for n, t in registry.TABLES.items() if t["layer"] == "control"}
    for n in names:
        assert registry.TABLES[n]["key"] == "id" and registry.TABLES[n]["editable"]
    assert {"OrderPolicy", "SupplyType", "SupplyStatus", "SafetyStockPolicy", "OrderPriority",
            "GlobalSetting"} <= names
    for n in ("ConversionPolicy", "GlobalSetting"):
        assert knobs.CONTROL_TABLES[n].single and knobs.CONTROL_TABLES[n].governs == ()
    assert registry.GOVERNS["OrderPolicy"] == [("PartSource", "OrderPolicy")]
    assert registry.GOVERNS["SupplyType"] == [("ScheduledReceipt", "Type")]
    assert registry.GOVERNS["SupplyStatus"] == [("ScheduledReceipt", "Status")]
    assert registry.GOVERNS["SafetyStockPolicy"] == [("Part", "SafetyStockPolicy")]
    assert registry.GOVERNS["OrderPriority"] == [("IndependentDemand", "OrderPriority")]
    assert "SafetyStockPolicy" in SCHEMA["Part"]


def test_pass_package_states_the_node_locality_rule():
    import engine.passes as passes
    doc = passes.__doc__ or ""
    assert "NODE-LOCALITY" in doc and "MUST NOT read" in doc
    for mod in NODE_PASSES + ("global_", "promise"):
        __import__(f"engine.passes.{mod}")
    from engine.passes.global_ import GLOBAL_PASSES
    # section 63 / 64: the wave-2 and wave-3 global passes, in the order settle() runs them
    assert [gp.name for gp in GLOBAL_PASSES] == ["capacity", "substitution", "allocation", "mls"]
    assert [gp.table for gp in GLOBAL_PASSES] == ["ConstraintDeferral", "SubstitutionDecision",
                                                  "AllocationDecision", "MlsDecision"]
    from engine import ctp
    from engine.passes import promise
    assert ctp.ctp is promise.ctp and ctp.clone_planner is promise.clone_planner
    from engine.passes.net import lot_size
    assert mrp.lot_size is lot_size


# =============================================================================
# 2. seeding the v14 tables on the synthetic data
# =============================================================================

def test_seed_control_builds_the_v14_tables_at_the_defaults(H):
    store = H.synth_store("small", seed=42)
    registry.seed_control(store)
    base = H.base_scenario(store)

    def distinct(table, col):
        return sorted({str(v) for v in store.table(table).cols[col] if v})

    for table in registry.POLICY_TABLES:
        t = store.table(table)
        (gt, gc), = registry.GOVERNS[table]
        assert sorted(t.cols["value"]) == distinct(gt, gc), table
        for i in range(t.n):
            row = store.table(table).cols
            for spec in knobs.knobs_for_table(table):
                if (table, spec.column) == ("SupplyType", "bucket"):
                    # section 62.3 (review): the one value-dependent seed, the
                    # v13 rule per type (FE* -> fe_supply, WIP -> wip, else sr)
                    assert row[spec.column][i] == registry.supply_type_bucket(row["value"][i])
                    continue
                assert row[spec.column][i] == spec.default, (table, spec.column)
            assert row["id"][i] == row["value"][i]
    assert store.table("SafetyStockPolicy").cols["value"] == ["Default"]
    assert distinct("Part", "SafetyStockPolicy") == ["Default"]
    assert set(store.table("SupplyType").cols["value"]) >= {"PO", "WO", "FECASD", "WIP"}
    gs = store.table("GlobalSetting")
    assert gs.n == 1 and gs.get(0, "id") == "default" and gs.get(0, "max_planned_orders") == 0
    # seeding twice adds nothing
    assert registry.seed_control(store) == 0
    # the resolver reads the seeded defaults through every tier
    ix = mrp.get_index(base)
    pctx = PolicyContext(base, ix)
    assert resolve("GlobalSetting.MaxPlannedOrders", ctx=pctx) == 0
    node = next(iter(ix.part))
    row = pass_ctx.Row(base, "Part", ix.part[node])
    assert resolve("PartType.ProcessingRule", part_row=row, ctx=pctx) in ("MRP", "MPS", "MPSConfig")
    assert resolve("ProductGroup.OrdersCount", node=node, ctx=pctx) is True
    assert resolve("ConversionPolicy.Rounding", ctx=pctx) == "Up"


def test_synth_part_gains_safety_stock_policy_and_nothing_else_moves(H):
    """The one input-table change of v14: Part.SafetyStockPolicy = "Default".
    Every other column of every other table is byte-identical to v13, which
    the golden digests already prove for the plan; here the row counts and the
    Part columns are pinned directly."""
    store = H.synth_store("small", seed=42)
    part = store.table("Part")
    assert part.colnames[-1] == "SafetyStockPolicy"
    assert set(part.cols["SafetyStockPolicy"]) == {"Default"}
    assert part.n == 261
    assert store.table("BillOfMaterial").n > 0 and "SafetyStockPolicy" not in store.table("PartSource").cols


# =============================================================================
# 3. the catalog
# =============================================================================

def test_catalog_carries_names_kinds_values_and_our_mapping_only():
    assert os.path.exists(CATALOG), "data/knobs_catalog.json is missing"
    with open(CATALOG, encoding="utf-8") as f:
        blob = json.load(f)
    entries = blob["entries"]
    assert blob["count"] == len(entries) == 633
    assert blob["fields"] == ["name", "family", "kind", "values", "our_knob"]
    mapped = 0
    for e in entries:
        assert set(e) == {"name", "family", "kind", "values", "our_knob"}, e
        assert e["name"].strip() and e["kind"].strip()
        assert e["family"] in knobs.FAMILY_IDS, e
        assert e["values"] is None or (isinstance(e["values"], list) and e["values"])
        if e["our_knob"] is not None:
            assert e["our_knob"] in knobs.KNOBS, e
            mapped += 1
    assert blob["mapped"] == mapped >= 100
    # no vendor prose keys anywhere in the file
    text = json.dumps(blob)
    for word in ('"effect"', '"purpose"', '"page"', '"ex"', '"exz"'):
        assert word not in text, word
    # every Maestro name a registered knob claims appears in the catalog once mapped
    ours = {e["our_knob"] for e in entries if e["our_knob"]}
    for name in ("PartType.ProcessingRule", "OrderPolicy.MinimumUsage", "SafetyStockPolicy.SafetyStockRule",
                 "PartSource.FixedLeadTime", "GlobalSetting.MaxPlannedOrders"):
        assert name in ours, name


# =============================================================================
# 4. the two hand networks
# =============================================================================

def _fd(fid, cat, part, qty, date, site="F1"):
    return {"id": fid, "Category": cat, "CustomerId": "C1", "CustomerSite": "HQ",
            "PartName": part, "PartSite": site, "Date": date, "Quantity": float(qty),
            "DemandType": "CASD" if cat in ("CASD", "BASECASD_Current") else "Forecast",
            "InputUoM": "EA", "UoMQuantity": None}


def plan_net(H):
    """Everything an implemented knob can touch, in one plan.

    CFG@F1 (Config) --Planning 60/40--> ED1@F1 / ED2@F1 (Make, lt 5)
    ED1: yield .9, on hand 10 Available + 20 Nettable, ss 20, group G1;
         orders 300 @11-10 and 900 @12-05; ceiling CASD 1200 (11) + 500 (12)
         and BASECASD_Current 200 (11); demand-role forecast JD_Current 150
         @11-18 and RHJD_Current 100 @11-22; receipts FECASD 100, FEJD 50,
         WIP 70, PO 30 (early November)
    ED1 --qp 2, scrap .05--> SUB@F1 (Make lt 3, own demand 50) <--qp 1-- ED2
    SUB --qp 3--> RAW@F1 (Buy; sources PS-RAW1 prio 1 lt 10 min 100 mult 50,
                          PS-RAW2 prio 2 lt 30; receipt 100 @11-01)
    SUB --qp 1--> MOV@F1 (Transfer lt 2 from F2) -> MOV@F2 (Buy lt 7); a second
         Transfer row (priority 2) from MOV@F3 (Buy lt 4) -- section 78.1
    SNPtoJDPtoCASDP maps ED1 / ED2 under CFG so the Balance view has rows.
    """
    store, base = H.build_scn(
        parts=[
            H.mk_part("CFG", "F1", type="Config", lead_time=0, family="PLAN"),
            H.mk_part("ED1", "F1", type="Make", lead_time=5, yld=0.9, onhand=10.0,
                      safety_stock=20.0, family="LOGIC"),
            H.mk_part("ED2", "F1", type="Make", lead_time=5, family="LOGIC"),
            H.mk_part("SUB", "F1", type="Make", lead_time=3, family="LOGIC"),
            H.mk_part("RAW", "F1", type="Buy", lead_time=10, min_qty=100.0, multiple_qty=50.0),
            H.mk_part("MOV", "F1", type="Transfer", lead_time=2),
            H.mk_part("MOV", "F2", type="Buy", lead_time=7),
            # section 78.1: a second, lower-priority Transfer source, so the
            # Transfer source rule has something to choose between
            H.mk_part("MOV", "F3", type="Buy", lead_time=4),
        ],
        boms=[
            H.mk_bom("CB1", "CFG", "ED1", bom_type="Planning", option_ratio=60.0),
            H.mk_bom("CB2", "CFG", "ED2", bom_type="Planning", option_ratio=40.0),
            H.mk_bom("EB1", "ED1", "SUB", qty_per=2.0, scrap=0.05),
            H.mk_bom("EB2", "ED2", "SUB", qty_per=1.0),
            H.mk_bom("SB1", "SUB", "RAW", qty_per=3.0),
            H.mk_bom("SB2", "SUB", "MOV", qty_per=1.0),
        ],
        demands=[
            H.mk_demand("D1", "CFG", 500.0, "2026-12-15"),
            H.mk_demand("ORD1", "ED1", 300.0, "2026-11-10", demand_type="Order"),
            H.mk_demand("ORD2", "ED1", 900.0, "2026-12-05", demand_type="Order"),
            H.mk_demand("D2", "SUB", 50.0, "2026-11-20"),
        ],
        supplies=[
            H.mk_supply("S1", "RAW", 100.0, "2026-11-01"),
            H.mk_supply("FE1", "ED1", 100.0, "2026-11-01", supply_type="FECASD"),
            H.mk_supply("FE2", "ED1", 50.0, "2026-11-02", supply_type="FEJD"),
            H.mk_supply("W1", "ED1", 70.0, "2026-11-03", supply_type="WIP"),
            H.mk_supply("P1", "ED1", 30.0, "2026-11-04", supply_type="PO"),
        ],
        sources=[
            H.mk_source("PS-RAW1", "RAW", "Buy", lead_time=10, priority=1),
            H.mk_source("PS-RAW2", "RAW", "Buy", lead_time=30, priority=2),
            H.mk_source("PS-MOV", "MOV", "Transfer", site="F1", source_site="F2", lead_time=2),
            H.mk_source("PS-MOV3", "MOV", "Transfer", site="F1", source_site="F3", lead_time=2, priority=2),
        ],
        forecast=[
            _fd("FC1", "CASD", "ED1", 1200.0, "2026-11-30"),
            _fd("FC2", "CASD", "ED1", 500.0, "2026-12-31"),
            _fd("FC3", "BASECASD_Current", "ED1", 200.0, "2026-11-01"),
            _fd("FD1", "JD_Current", "ED1", 150.0, "2026-11-18"),
            _fd("FD2", "RHJD_Current", "ED1", 100.0, "2026-11-22"),
        ],
    )
    store.table("OnHand").append({"id": "OH-NET", "PartName": "ED1", "Site": "F1",
                                  "Type": "Nettable", "Location": "MAIN", "Quantity": 20.0,
                                  "ExpiryDate": None})
    tm = store.table("SNPtoJDPtoCASDP")
    tm.append({"id": "M1", "TM6": "T1", "SNP": "ED1", "JDP": "CFG", "CASDP": "CFG"})
    tm.append({"id": "M2", "TM6": "T1", "SNP": "ED2", "JDP": "CFG", "CASDP": "CFG"})
    tp = store.table("Part")
    tp.set(tp.idx_of("ED1@F1"), "ProductGroup1", "G1")
    for i in range(tp.n):
        tp.set(i, "SafetyStockPolicy", "Default")
    registry.seed_control(store)
    return store, base


def conv_net(H):
    """CPN P1 -> JDP J1 -> S1 (60%) / S2 (40%); TM6 T1 has GDPW 500 / adjusted
    400 on S1, T2 300 / 250 on S2; yields SortM .9 x AS_Test .8 on S1, SortM
    .95 on S2. Two customer demands: 10000 EA in 2026-11 and 13 WF in 2026-12."""
    store, base = H.build_scn(
        parts=[H.mk_part("J1", "TW", type="Config"), H.mk_part("S1", "F1", type="Make"),
               H.mk_part("S2", "F1", type="Make")],
        boms=[H.mk_bom("B1", "J1", "S1", parent_site="TW", bom_type="Planning", option_ratio=60.0),
              H.mk_bom("B2", "J1", "S2", parent_site="TW", bom_type="Planning", option_ratio=40.0)],
        product_map=[{"id": "PM1", "Product": "P1", "EDPartName": "J1", "EDPartSite": "TW"}],
    )
    tp = store.table("Part")
    for name, tm6, g, ag in (("S1", "T1", 500.0, 400.0), ("S2", "T2", 300.0, 250.0)):
        idx = tp.idx_of(f"{name}@F1")
        tp.set(idx, "TM6", tm6)
        tp.set(idx, "GrossDiePerWafer", g)
        tp.set(idx, "AdjustedGrossDiePerWafer", ag)
    tm = store.table("SNPtoJDPtoCASDP")
    tm.append({"id": "M1", "TM6": "T1", "SNP": "S1", "JDP": "J1", "CASDP": "C1"})
    tm.append({"id": "M2", "TM6": "T2", "SNP": "S2", "JDP": "J1", "CASDP": "C1"})
    ty = store.table("YieldValue")
    ty.append({"id": "Y1", "PartName": "S1", "Site": "F1", "YieldItem": "SortM",
               "EffectiveDate": "2026-10-01", "YieldValue": 0.9})
    ty.append({"id": "Y2", "PartName": "S1", "Site": "F1", "YieldItem": "AS_Test",
               "EffectiveDate": "2026-10-01", "YieldValue": 0.8})
    ty.append({"id": "Y3", "PartName": "S2", "Site": "F1", "YieldItem": "SortM",
               "EffectiveDate": "2026-10-01", "YieldValue": 0.95})
    tc = store.table("CustomerDemand")
    tc.append({"id": "CDM1", "CustomerId": "KA-1", "CustomerSite": "HQ", "Product": "P1",
               "Category": "JD", "Month": "2026-11", "InputUoM": "EA", "Quantity": 10000.0,
               "Version": "20261008", "Status": "New", "ReceivedAt": TODAY})
    tc.append({"id": "CDM2", "CustomerId": "KA-2", "CustomerSite": "HQ", "Product": "P1",
               "Category": "JD", "Month": "2026-12", "InputUoM": "WF", "Quantity": 13.0,
               "Version": "20261008", "Status": "New", "ReceivedAt": TODAY})
    registry.seed_control(store)
    return store, base


# ---- observables -------------------------------------------------------------

def plan_digest(sc):
    res = plan(sc, today=TODAY)
    return sha([planned_rows(res), event_rows(res)])


def balance_digest(sc):
    ip = IncrementalPlanner(sc, TODAY)
    ip.full()
    rows, totals, groups, profiles = appmod._balance(sc, ip, "SNP", list(MONTHS))
    assert rows, "the balance view must have rows for the comparison to mean anything"
    return sha([rows, totals, groups, profiles])


def conversion_digest(sc):
    """Conversion rows AND the publish rows (on a throw-away branch), so every
    ConversionPolicy knob -- the ones Publish reads included -- is observable."""
    pol = conversion.load_policy(sc)
    out = conversion.convert_demands(sc, pol)
    assert out["rows"] and not out["errors"], out
    br = sc.branch("publish-probe")
    for row in out["rows"]:
        br.insert("DemandAllocation", dict(row))
    ip = IncrementalPlanner(br, TODAY)
    ip.full()
    pub = appmod._publish_core(br, ip, br.sid)
    br.discard()
    # the publish row ids carry the branch sid, which differs per call
    pub_rows = [{k: v for k, v in r.items() if k != "id"} for r in pub["rows"]]
    return sha([pol, out["rows"], out["warnings"], pub_rows])


OBSERVABLE = {"balance": balance_digest, "conversion": conversion_digest}
for _p in NODE_PASSES + ("global", "promise"):
    OBSERVABLE[_p] = plan_digest


@pytest.fixture(scope="module")
def nets(H):
    store_p, base_p = plan_net(H)
    store_c, base_c = conv_net(H)
    return {
        "plan": (store_p, base_p, {"plan": plan_digest(base_p), "balance": balance_digest(base_p)}),
        "conv": (store_c, base_c, {"conversion": conversion_digest(base_c)}),
    }


# ---- how a knob is flipped ----------------------------------------------------

# input-table knobs: (table, row id, the non-default value) on the plan network
INPUT_PROBES = {
    "PartSource.FixedLeadTime": ("PartSource", "AUTO-ED1@F1", 25),
    "PartSource.DockToStockLeadTime": ("PartSource", "AUTO-ED1@F1", 15),
    "PartSource.Yield": ("PartSource", "AUTO-ED1@F1", 0.5),
    "PartSource.MinimumQty": ("PartSource", "PS-RAW1", 400.0),
    "PartSource.MultipleQty": ("PartSource", "PS-RAW1", 300.0),
    "PartSource.Priority": ("PartSource", "PS-RAW2", 0),
    "PartSource.Type": ("PartSource", "PS-MOV", "Buy"),
    "Part.SafetyStock": ("Part", "ED1@F1", 500.0),
    "BillOfMaterial.Scrap": ("BillOfMaterial", "EB1", 0.5),
    "BillOfMaterial.OptionRatio": ("BillOfMaterial", "CB1", 10.0),
    # planned input-column knobs: any value, no effect
    "PartSource.EffectiveInDate": ("PartSource", "AUTO-ED1@F1", "2026-11-01"),
    "PartSource.EffectiveOutDate": ("PartSource", "AUTO-ED1@F1", "2026-11-01"),
    "BillOfMaterial.EffectiveInDate": ("BillOfMaterial", "EB1", "2026-12-31"),
    "BillOfMaterial.EffectiveOutDate": ("BillOfMaterial", "EB1", "2026-10-01"),
    "BillOfMaterial.Alternate": ("BillOfMaterial", "EB1", "Alt-2"),
    "OnHand.ExpiryDate": ("OnHand", "OH-NET", "2026-10-01"),
    "IndependentDemand.RequestDate": ("IndependentDemand", "ORD1", "2026-10-20"),
    "IndependentDemand.OrderPriority": ("IndependentDemand", "ORD1", 7),
}

# list / text knobs: values that touch something in the networks
LIST_CANDIDATES = {
    "forecast_categories": ["JD_Current", "RHJD_Current"],
    "ceiling_categories": ["CASD", "BASECASD_Current"],
    "onhand_types": ["Nettable", "Available"],
    "fe_types": ["FEJD", "FECASD"],
    "sr_ignore_types": ["PO", "WIP", "FECASD"],
    "wip_types": ["", "PO"],
    "yield_items": ["SortM", "AS_Test"],
    "publish_category": ["JD_Probe"],
    "publish_site": ["F1"],
}


def candidates(spec, current):
    """Non-default values to try for one knob."""
    if spec.kind in ("enum", "yn"):
        vals = [v for v in spec.allowed() if v != current]
    elif spec.kind == "int":
        lo, hi = spec.values
        vals = sorted({max(lo, 1), min(hi, 2), min(hi, 24)})
        vals = [v for v in vals if v != current]
    elif spec.kind in ("list", "text"):
        vals = [v for v in LIST_CANDIDATES.get(spec.column, ["probe"]) if v != current]
    elif spec.kind == "date":
        vals = ["2026-11-15"]
    else:
        vals = [7.5]
    assert vals, spec.name
    return vals


def control_rows(sc, table):
    return [(i, sc.get(table, i, "id")) for i in sc.rows(table)]


def flips(sc, spec):
    """Every (label, writer) that sets the knob to a non-default value on a branch."""
    out = []
    if spec.table in knobs.CONTROL_TABLES:
        rows = control_rows(sc, spec.table)
        assert rows, f"{spec.table} has no row to flip {spec.name} on"
        for idx, rid in rows:
            cur = sc.get(spec.table, idx, spec.column)
            for v in candidates(spec, cur):
                out.append((f"{spec.table}[{rid}].{spec.column}={v!r}",
                            lambda br, i=idx, v=v: br.set(spec.table, i, spec.column, v)))
    else:
        table, rid, value = INPUT_PROBES[spec.name]
        idx = sc.idx_of(table, rid)
        assert idx is not None, (spec.name, rid)
        out.append((f"{table}[{rid}].{spec.column}={value!r}",
                    lambda br, i=idx, v=value: br.set(table, i, spec.column, v)))
    return out


def network_for(spec):
    return "conv" if spec.read_by == "conversion" else "plan"


# section 69: knobs read at load time (SiteMap / BopPolicy) act before any
# scenario exists, so a branch cannot probe them; data/import_tm32 tests do
IMPLEMENTED = sorted(k for k, s in knobs.KNOBS.items() if s.status == "implemented" and s.read_by != "load")
PLANNED = sorted(k for k, s in knobs.KNOBS.items() if s.status == "planned" and s.read_by != "load")


# =============================================================================
# 5. implemented knobs move their observable
# =============================================================================

@pytest.mark.parametrize("name", IMPLEMENTED)
def test_implemented_knob_changes_what_its_pass_produces(nets, name):
    spec = knobs.KNOBS[name]
    store, base, baseline = nets[network_for(spec)]
    observe = OBSERVABLE[spec.read_by]
    key = "plan" if spec.read_by in NODE_PASSES + ("global", "promise") else spec.read_by
    before = baseline[key]
    moved = []
    tried = []
    for label, write in flips(base, spec):
        br = base.branch(f"probe {name}")
        try:
            write(br)
            after = observe(br)
        finally:
            br.discard()
        tried.append(label)
        if after != before:
            moved.append(label)
    assert moved, (
        f"{name} is registered as implemented (read by {spec.read_by}) but none of "
        f"{tried} changed the {key}; either the engine does not read it or the probe "
        f"network does not exercise it")
    # the base scenario never moved
    assert observe(base) == before


# =============================================================================
# 6. planned knobs are inert
# =============================================================================

@pytest.mark.parametrize("name", PLANNED)
def test_planned_knob_changes_nothing(nets, name):
    spec = knobs.KNOBS[name]
    store, base, baseline = nets["plan"]
    for label, write in flips(base, spec):
        br = base.branch(f"probe {name}")
        try:
            write(br)
            assert plan_digest(br) == baseline["plan"], f"{label} moved the plan"
            assert balance_digest(br) == baseline["balance"], f"{label} moved the balance view"
        finally:
            br.discard()


def test_planned_control_knobs_do_not_move_the_conversion(nets):
    """Conversion reads ConversionPolicy only: flipping one value of every
    planned control knob on the conversion network leaves it alone."""
    store, base, baseline = nets["conv"]
    for name in PLANNED:
        spec = knobs.KNOBS[name]
        if spec.table not in knobs.CONTROL_TABLES:
            continue
        rows = control_rows(base, spec.table)
        if not rows:
            continue
        idx = rows[0][0]
        v = candidates(spec, base.get(spec.table, idx, spec.column))[0]
        br = base.branch(f"probe {name}")
        try:
            br.set(spec.table, idx, spec.column, v)
            assert conversion_digest(br) == baseline["conversion"], name
        finally:
            br.discard()


# =============================================================================
# 7. the resolver's order of precedence
# =============================================================================

def test_resolver_tiers_on_the_plan_network(nets):
    store, base, _ = nets["plan"]
    ix = mrp.get_index(base)
    pctx = PolicyContext(base, ix)
    ed1 = pass_ctx.Row(base, "Part", ix.part["ED1@F1"])
    src = pass_ctx.Row(base, "PartSource", ix.source["ED1@F1"])
    # (1) row-level: the cell, else the built-in default
    assert resolve("PartSource.FixedLeadTime", source_row=src, ctx=pctx) == 5
    assert resolve("Part.SafetyStock", part_row=ed1, ctx=pctx) == 20.0
    assert resolve("PartSource.FixedLeadTime", ctx=pctx) == 0, "no row -> default"
    # (2) product-group profile, normalised
    assert resolve("ProductGroup.OrdersCount", node="ED1@F1", ctx=pctx) is True
    assert resolve("ProductGroup.WipTypes", node="ED1@F1", ctx=pctx) == frozenset({"wip"})
    # (3) policy row by the governed value (Make -> seeded MPS), unknown value -> default
    assert resolve("PartType.ProcessingRule", part_row=ed1, ctx=pctx) == "MPS"
    ghost = {"Type": "Phantom"}
    assert resolve("PartType.ProcessingRule", part_row=ghost, ctx=pctx) == "MRP"
    assert resolve("BOMType.RatioRule", bom_row={"Type": "Planning"}, ctx=PolicyContext(base, ix, {})) == "OptionRatio"
    assert resolve("BOMType.RatioRule", bom_row={"Type": "Normal"}, ctx=PolicyContext(base, ix, {})) == "Full"
    # (4) the single rows
    assert resolve("GlobalSetting.MaxPlannedOrders", ctx=pctx) == 0
    assert resolve("ConversionPolicy.SplitRule", ctx=pctx) == "PlanningBOM"
    # (5) no table at all -> default
    assert resolve("OrderPolicy.MinimumUsage", source_row=src, ctx=PolicyContext(base, ix, {})) == "Use"
    # the cache is per context and keyed by the governed value
    assert ("PartType.ProcessingRule", "Make") in pctx.policy
    assert ("PartType.ProcessingRule", "Phantom") in pctx.policy
    # a blank cell reads as the default, an edit as its value
    br = base.branch("blank")
    idx = next(i for i in br.rows("PartType") if br.get("PartType", i, "id") == "Make")
    br.set("PartType", idx, "processing_rule", "")
    assert resolve("PartType.ProcessingRule", part_row=ed1, ctx=PolicyContext(br)) == "MRP"
    br.set("PartType", idx, "processing_rule", "Ignore")
    assert resolve("PartType.ProcessingRule", part_row=ed1, ctx=PolicyContext(br)) == "Ignore"
    br.discard()
    with pytest.raises(KeyError):
        resolve("NoSuch.Knob", ctx=pctx)


def test_max_planned_orders_caps_each_node(nets):
    """The one v14 engine read: GlobalSetting.max_planned_orders = n raises at
    most n planned orders per node; 0 is unlimited and equals v13."""
    store, base, _ = nets["plan"]
    res0 = plan(base, today=TODAY)
    assert max(len(nr.planned) for nr in res0.nodes.values()) >= 2
    br = base.branch("cap")
    gs = next(iter(br.rows("GlobalSetting")))
    br.set("GlobalSetting", gs, "max_planned_orders", 1)
    res1 = plan(br, today=TODAY)
    assert all(len(nr.planned) <= 1 for nr in res1.nodes.values())
    assert sum(len(nr.planned) for nr in res1.nodes.values()) < sum(len(nr.planned) for nr in res0.nodes.values())
    # incremental == full under the cap (section 60.3-style equivalence)
    ip = IncrementalPlanner(br, TODAY)
    ip.full()
    br.set("GlobalSetting", gs, "max_planned_orders", 2)
    ip.invalidate(set(ip.graph.nodes))
    ip.recompute()
    from tests.conftest import _HELPERS
    _HELPERS.assert_plans_equal(ip.result(), plan(br, today=TODAY), label="cap 2")
    br.set("GlobalSetting", gs, "max_planned_orders", 0)
    _HELPERS.assert_plans_equal(plan(br, today=TODAY), res0, label="cap 0 == v13")
    br.discard()


# =============================================================================
# 8. the API
# =============================================================================

@pytest.fixture(scope="module")
def client(tmp_path_factory):
    import auth
    import persist
    from fastapi.testclient import TestClient

    d = tmp_path_factory.mktemp("knobs")
    mp = pytest.MonkeyPatch()
    mp.setattr(auth, "USERS_FILE", d / "users.json")
    mp.setattr(auth, "SECRET_FILE", d / ".secret")
    mp.setattr(appmod, "WORKBOOK_FILE", d / "workbooks.json")
    mp.setattr(appmod, "CONTROL_FILE", d / "control.json")
    mp.setattr(appmod, "WB", {"workbooks": {}, "worksheets": {}})
    mp.setattr(appmod, "_wb_seq", {"wb": 0, "ws": 0})
    mp.setattr(appmod, "_wb_state", {"ready": False})
    mp.setattr(persist, "DB_PATH", d / "deltasim.db")
    mp.setattr(appmod, "ST", appmod.State())
    mp.setenv("DELTASIM_AUTOLOAD", "0")
    auth._cache.clear()
    auth._secret_cache.clear()
    c = TestClient(appmod.app)
    r = c.post("/api/login", json={"username": "planner", "password": "planner123"})
    assert r.status_code == 200, r.text
    yield c
    mp.undo()


def test_knobs_api_lists_every_family_and_knob_before_and_after_load(client):
    r = client.get("/api/knobs")
    assert r.status_code == 200, r.text
    j = r.json()
    assert [f["id"] for f in j["families"]] == list(knobs.FAMILY_IDS)
    assert j["counts"] == knobs.counts() and j["loaded"] is False
    flat = {k["name"]: k for f in j["families"] for k in f["knobs"]}
    assert set(flat) == set(knobs.KNOBS)
    for f in j["families"]:
        assert f["en"] and f["zh"] and set(f["counts"]) == set(knobs.STATUSES)
        for k in f["knobs"]:
            assert k["family"] == f["id"]
            for key in ("name", "maestro", "family", "scope", "kind", "values", "default", "table",
                        "column", "read_by", "status", "en", "zh", "wave", "current"):
                assert key in k, key
    assert flat["PartType.ProcessingRule"]["current"] is None, "nothing loaded yet"
    assert flat["PartSource.FixedLeadTime"]["current"] == "per part"

    admin = client.__class__(appmod.app)
    assert admin.post("/api/login", json={"username": "admin", "password": "admin123"}).status_code == 200
    assert admin.post("/api/load", json={"preset": "small"}).status_code == 200
    j = client.get("/api/knobs").json()
    flat = {k["name"]: k for f in j["families"] for k in f["knobs"]}
    assert j["loaded"] is True and j["sid"] == "s0"
    cur = flat["PartType.ProcessingRule"]["current"]
    assert isinstance(cur, dict) and cur.get("Make") == "MPS" and cur.get("Buy") == "MRP"
    assert flat["GlobalSetting.MaxPlannedOrders"]["current"] == 0
    assert flat["ConversionPolicy.Rounding"]["current"] == "Up"
    assert flat["SafetyStockPolicy.SafetyStockRule"]["current"] == {"Default": "Always"}
    assert flat["GlobalSetting.MaxPlannedOrders"]["values"] == [0, 100000]
    # the new tables are ordinary control tables for the existing endpoints
    for table in ("OrderPolicy", "SupplyType", "SupplyStatus", "SafetyStockPolicy", "OrderPriority",
                  "GlobalSetting"):
        t = client.get(f"/api/table/{table}", params={"sid": "s0"}).json()
        assert t["layer"] == "control" and t["editable"] and t["total"] >= 1, table
        assert t["columns"] == registry.CONTROL_SCHEMA[table]
    st = client.get("/api/control/status").json()
    assert set(st["tables"]) == set(registry.CONTROL_SCHEMA)
    # writes keep their admin path: a planner may not, an admin may (and the plan reacts)
    body = {"sid": "s0", "key": "default", "col": "max_planned_orders", "value": 1}
    assert client.post("/api/table/GlobalSetting/cell", json=body).status_code == 403
    before = admin.get("/api/scenario/s0/kpis").json()["planned_orders"]
    r = admin.post("/api/table/GlobalSetting/cell", json=body)
    assert r.status_code == 200 and r.json()["after"] == 1 and r.json()["recomputed"] > 0
    after = admin.get("/api/scenario/s0/kpis").json()["planned_orders"]
    assert after < before
    r = admin.post("/api/table/GlobalSetting/cell", json={**body, "value": "x"})
    assert r.status_code == 400
    assert admin.post("/api/table/GlobalSetting/cell", json={**body, "value": 0}).status_code == 200
    assert admin.get("/api/scenario/s0/kpis").json()["planned_orders"] == before
    # control.json round trip carries the new tables
    r = admin.post("/api/control/save")
    assert r.status_code == 200
    blob = json.loads(appmod.CONTROL_FILE.read_text(encoding="utf-8"))
    assert set(blob["tables"]) == set(registry.CONTROL_SCHEMA)
    assert blob["tables"]["GlobalSetting"][0]["max_planned_orders"] == 0


def test_knobs_catalog_api_serves_the_file(client):
    r = client.get("/api/knobs/catalog")
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["count"] == 633 and len(j["entries"]) == 633
    assert j["fields"] == ["name", "family", "kind", "values", "our_knob"]
    e = next(e for e in j["entries"] if e["our_knob"] == "PartType.ProcessingRule")
    assert e["name"] == "PartType.ProcessingRule" and e["family"] == "netting"


# =============================================================================
# 9. wave 1 (CONTRACTS.md section 62.6): the probe network grows the rows the
#    wave-1 knobs act on, and the new input-column knobs get their probes
# =============================================================================
# The parametrised tests above read IMPLEMENTED / PLANNED from the registry,
# so every section-62 knob joins them by itself. What they need from here is
# (a) a probe per new input-column knob and (b) a network on which each of
# those knobs, and each wave-1 control knob, has something to act on: a Jan
# ceiling for the consumption window, a second part with a window and a
# demand time fence, two same-day orders of different priority, a source
# with a planning time fence, a part whose orders split on MaximumQty, parts
# with coverage-based safety stock, a working-day calendar and Site rows,
# effectivity dates on a source and a BOM row, time-phased lead-time and yield
# rows. The baseline switches those features on where a parameter only works
# under a non-default rule (e.g. Part.SafetyStockDays needs RangeOfCoverage);
# every v14 probe still moves the plan on the grown network, and every knob
# that stays planned is still inert on it.
from datetime import date as _w1_date, timedelta as _w1_timedelta  # noqa: E402

_plan_net_v14 = plan_net


def _wave1_grow(store):
    """Add the section-62 rows to the v14 probe network (store already seeded)."""
    t_part, t_src = store.table("Part"), store.table("PartSource")
    t_id, t_fc = store.table("IndependentDemand"), store.table("ForecastDetail")
    t_sr, t_bom = store.table("ScheduledReceipt"), store.table("BillOfMaterial")

    def part(name, site, typ, lead, min_q=0.0, mult_q=0.0, ss=0.0, policy="Default",
             order_policy="LotForLot", **cols):
        node = f"{name}@{site}"
        row = {"id": node, "Name": name, "Site": site, "Description": name, "Type": typ,
               "UnitOfMeasure": "EA", "ProductFamily": "GEN", "SafetyStock": ss,
               "SafetyStockPolicy": policy}
        row.update(cols)
        t_part.append(row)
        t_src.append({"id": f"AUTO-{node}", "PartName": name, "Site": site,
                      "SupplierId": "INTERNAL", "SourceId": f"AUTO-{node}", "Type": typ,
                      "Priority": 1, "FixedLeadTime": lead, "DockToStockLeadTime": 0,
                      "MinimumQty": min_q, "MultipleQty": mult_q, "Yield": 1.0,
                      "OrderPolicy": order_policy, "MaximumQty": 0, "PlanningTimeFence": 0})

    def order(did, name, qty, due, typ="Order", prio=1):
        t_id.append({"id": did, "Id": did, "Line": "1", "Site": "F1", "PartName": name,
                     "Customer": "C1", "OrderType": typ, "OrderPriority": prio, "DueDate": due,
                     "RequestDate": due, "Quantity": float(qty), "Status": "Open"})

    # -- consumption window: ED1 gains a Jan ceiling (AfterForecastInterval has
    #    somewhere to go), ED2 gets its own ceilings, two same-day orders of
    #    different priority, a window of 1/1 and a demand time fence
    t_fc.append(_fd("FC4", "CASD", "ED1", 600.0, "2027-01-31"))
    t_fc.append(_fd("FC5", "CASD", "ED2", 600.0, "2026-11-30"))
    t_fc.append(_fd("FC6", "CASD", "ED2", 100.0, "2026-12-31"))
    t_fc.append(_fd("FC7", "CASD", "ED2", 300.0, "2027-01-31"))
    order("ORD3", "ED2", 400.0, "2026-12-10", prio=1)
    order("ORD4", "ED2", 100.0, "2026-12-10", prio=2)
    ed2 = t_part.idx_of("ED2@F1")
    t_part.set(ed2, "BeforeForecastInterval", 1)
    t_part.set(ed2, "AfterForecastInterval", 1)
    # fence 2026-12-07: the Nov remainder (dated 11-30) is inside it, Jan's is not
    t_part.set(ed2, "DemandTimeFence", 60)
    # -- safety lead time on SUB, a planning time fence on its source
    t_part.set(t_part.idx_of("SUB@F1"), "SafetyLeadTime", 2)
    t_src.set(t_src.idx_of("AUTO-SUB@F1"), "PlanningTimeFence", 30)
    # -- effectivity: a second, later source for MOV@F2 with the first one
    #    expired; the SUB -> MOV BOM row expires in November
    t_src.append({"id": "PS-MOV2B", "PartName": "MOV", "Site": "F2", "SupplierId": "ALT",
                  "SourceId": "PS-MOV2B", "Type": "Buy", "Priority": 2, "FixedLeadTime": 20,
                  "DockToStockLeadTime": 0, "MinimumQty": 0.0, "MultipleQty": 0.0, "Yield": 1.0,
                  "OrderPolicy": "LotForLot", "MaximumQty": 0, "PlanningTimeFence": 0})
    t_src.set(t_src.idx_of("AUTO-MOV@F2"), "EffectiveOutDate", "2026-10-01")
    t_bom.set(t_bom.idx_of("SB2"), "EffectiveOutDate", "2026-11-10")
    # -- order policy: BIG splits on MaximumQty 100 (multiple 30), SML has a
    #    minimum / multiple its tiny demand never reaches
    part("BIG", "F1", "Buy", 5, mult_q=30.0, order_policy="Max")
    t_src.set(t_src.idx_of("AUTO-BIG@F1"), "MaximumQty", 100)
    order("D-BIG", "BIG", 250.0, "2026-11-15", typ="Forecast")
    part("SML", "F1", "Buy", 2, min_q=100.0, mult_q=7.0)
    order("D-SML", "SML", 10.0, "2026-11-12", typ="Forecast")
    # -- safety stock: coverage / percent policies, and a date-rule probe node
    part("SSC", "F1", "Buy", 3, policy="Coverage")
    order("D-SSC1", "SSC", 100.0, "2026-11-12", typ="Forecast")
    order("D-SSC2", "SSC", 60.0, "2026-11-25", typ="Forecast")
    part("SSP", "F1", "Buy", 3, policy="Percent", SafetyStockDays=30)
    order("D-SSP1", "SSP", 80.0, "2026-11-20", typ="Forecast")
    order("D-SSP2", "SSP", 40.0, "2026-12-05", typ="Forecast")
    part("SSD", "F1", "Buy", 20, ss=50.0)
    t_sr.append({"id": "R-SSD", "Id": "R-SSD", "Line": "1", "Site": "F1", "Type": "PO",
                 "PartName": "SSD", "Status": "Open", "Supplier": "INTERNAL",
                 "StartDate": "2026-10-10", "DueDate": "2026-10-10", "Quantity": 10.0})
    order("D-SSD", "SSD", 100.0, "2026-11-15", typ="Forecast")
    # -- sites and a Monday-to-Friday calendar; time-phased lead time and yield for ED1
    t_site = store.table("Site")
    for s in ("F1", "F2"):
        t_site.append({"id": s, "Value": s, "Description": s, "Region": "TW", "Type": "Internal",
                       "Calendar": ""})
    t_cal = store.table("Calendar")
    d = _w1_date(2026, 9, 1)
    while d.isoformat() <= "2027-06-30":
        t_cal.append({"id": f"WD-{d.isoformat()}", "Name": "Workday", "Date": d.isoformat(),
                      "Workday": 0 if d.weekday() >= 5 else 1})
        d = d + _w1_timedelta(days=1)
    store.table("SNPTimePhasedLeadTimeValue").append(
        {"id": "TP1", "PartName": "ED1", "Site": "F1", "EffectiveDate": "2026-10-01", "LeadTime": 12})
    store.table("YieldValue").append(
        {"id": "YV-ED1", "PartName": "ED1", "Site": "F1", "YieldItem": "SortM",
         "EffectiveDate": "2026-10-01", "YieldValue": 0.5})

    # -- control rows the new values need, then the baseline rules that make
    #    the per-part parameters observable
    t_op = store.table("OrderPolicy")
    t_op.append(registry.policy_row("OrderPolicy", "Max"))
    t_op.set(t_op.idx_of("Max"), "maximum_usage", "Use")
    t_ssp = store.table("SafetyStockPolicy")
    t_ssp.append(registry.policy_row("SafetyStockPolicy", "Coverage"))
    t_ssp.set(t_ssp.idx_of("Coverage"), "safety_stock_quantity_rule", "RangeOfCoverage")
    t_ssp.append(registry.policy_row("SafetyStockPolicy", "Percent"))
    t_ssp.set(t_ssp.idx_of("Percent"), "safety_stock_quantity_rule", "PercentOfDemand")
    t_pr = store.table("OrderPriority")
    t_pr.append(registry.policy_row("OrderPriority", "2"))
    t_pr.set(t_pr.idx_of("2"), "planning_priority", 50)
    pt = store.table("PartType")
    make = pt.idx_of("Make")
    pt.set(make, "commit_level", "High")
    pt.set(make, "dtf_rule", "DropForecast")
    pt.set(make, "use_safety_lead_time", "Y")
    bt = store.table("BOMType")
    bt.set(bt.idx_of("Normal"), "effectivity_rule", "Always")
    gs = store.table("GlobalSetting")
    gs.set(gs.idx_of("default"), "source_effectivity", "Y")
    return store


def plan_net(H):  # noqa: F811 -- the wave-1 network (section 62.6) wraps the v14 one
    store, base = _plan_net_v14(H)
    _wave1_grow(store)
    return store, base


# probes for the wave-1 input-column knobs (section 62.4 columns), plus the
# v14 "planned" probes that are implemented now and need a value that bites
INPUT_PROBES.update({
    "Part.BeforeForecastInterval": ("Part", "ED1@F1", 1),
    "Part.AfterForecastInterval": ("Part", "ED1@F1", 1),
    "Part.DemandTimeFence": ("Part", "ED1@F1", 90),
    "Part.SafetyStockDays": ("Part", "SSC@F1", 30),
    "Part.SafetyStockPercent": ("Part", "SSP@F1", 50.0),
    "Part.SafetyLeadTime": ("Part", "ED1@F1", 3),
    "PartSource.MaximumQty": ("PartSource", "AUTO-BIG@F1", 60.0),
    "PartSource.PlanningTimeFence": ("PartSource", "AUTO-SUB@F1", 60),
    "PartSource.EffectiveOutDate": ("PartSource", "AUTO-ED1@F1", "2026-10-01"),
    "Site.Calendar": ("Site", "F2", "Workday"),
})
LIST_CANDIDATES["lead_time_calendar"] = ["Workday"]

# section 62.7: a planned order's source is the one effective on its due date.
# ED1's earliest order is due 11-10, so a window opening on 11-01 covers every
# order and is inert by design; one opening on 12-01 leaves the November
# orders without a source (lead 0, yield 1) and moves the plan.
INPUT_PROBES["PartSource.EffectiveInDate"] = ("PartSource", "AUTO-ED1@F1", "2026-12-01")


# =============================================================================
# 10. wave 2 (CONTRACTS.md section 63.5): the probe network grows the rows the
#     wave-2 knobs act on, and the new input-column knobs get their probes
# =============================================================================
# Capacity: constraint K1 (type "Cap", seeded Unconstrained) loaded by ED1 so
# flipping the type to Constrained defers its orders; constraint K2 (type
# "Constrained", seeded Constrained, weekly) loaded by SUB and RAW with a rate
# that overloads, so the bucket and the iteration cap are observable.
# Substitution: pair PRI -> SUBA of type "ALT" (seeded Ignore) so the type flip
# moves the plan; pairs PRI2 -> SUBB and PRI3 -> SUBA of type "SUB" (set to
# Substitute) so the preference, the excess rule and the excess fence bite; BOM
# groups G1 (type "SG", Ignore), G2 (type "OptionRatio", Targets 60/40) and G3
# (type "OptionRatio", blank Targets, sequences) on three assemblies.
# Co-products: negative rows of BOM types "Co" (ExplodeNegatives = Y, product
# type Normal) and "Co2" (CoProduct, ExplodeNegatives = N), so either knob
# alone turns the receipt on. Expiry: Make parts use PartType.ExpiryRule = Use
# with an extra dated lot on ED1 (MinimumShelfLife bites), and part EXP of type
# "Perish" (seeded Ignore) with an expiring lot so the type flip bites.
_plan_net_v15 = plan_net


def _wave2_grow(store):
    """Add the section-63 rows to the wave-1 probe network (store already seeded)."""
    t_part, t_src = store.table("Part"), store.table("PartSource")
    t_id, t_bom, t_oh = store.table("IndependentDemand"), store.table("BillOfMaterial"), store.table("OnHand")
    t_sr = store.table("ScheduledReceipt")

    def part(name, typ, lead, onhand=None, **cols):
        node = f"{name}@F1"
        row = {"id": node, "Name": name, "Site": "F1", "Description": name, "Type": typ,
               "UnitOfMeasure": "EA", "ProductFamily": "GEN", "SafetyStock": 0.0,
               "ExcessFence": 0, "MinimumShelfLife": 0, "SafetyStockPolicy": "Default"}
        row.update(cols)
        t_part.append(row)
        t_src.append({"id": f"AUTO-{node}", "PartName": name, "Site": "F1", "SupplierId": "INTERNAL",
                      "SourceId": f"AUTO-{node}", "Type": typ if typ in ("Make", "Buy", "Transfer") else "Buy",
                      "Priority": 1, "FixedLeadTime": lead, "DockToStockLeadTime": 0, "MinimumQty": 0.0,
                      "MultipleQty": 0.0, "Yield": 1.0, "OrderPolicy": "LotForLot", "MaximumQty": 0,
                      "PlanningTimeFence": 0})
        if onhand:
            t_oh.append({"id": f"OH-{name}", "PartName": name, "Site": "F1", "Type": "Available",
                         "Location": "MAIN", "Quantity": float(onhand), "ExpiryDate": None})

    def order(did, name, qty, due, typ="Order", prio=1):
        t_id.append({"id": did, "Id": did, "Line": "1", "Site": "F1", "PartName": name, "Customer": "C1",
                     "OrderType": typ, "OrderPriority": prio, "DueDate": due, "RequestDate": due,
                     "Quantity": float(qty), "Status": "Open"})

    def receipt(rid, name, qty, due, typ="PO", expiry=None):
        t_sr.append({"id": rid, "Id": rid, "Line": "1", "Site": "F1", "Type": typ, "PartName": name,
                     "Status": "Open", "Supplier": "INTERNAL", "StartDate": due, "DueDate": due,
                     "Quantity": float(qty), "ExpiryDate": expiry})

    def bom(bid, asm, comp, qty_per, typ="Normal", group=None, seq=0, target=0.0):
        t_bom.append({"id": bid, "AssemblyName": asm, "AssemblySiteValue": "F1", "ComponentName": comp,
                      "ComponentSiteValue": "F1", "QuantityPer": qty_per, "Scrap": 0.0, "Type": typ,
                      "OptionRatio": None, "Alternate": "Primary", "EffectiveInDate": None,
                      "EffectiveOutDate": None, "SubstituteGroup": group, "SubstitutionSequence": seq,
                      "Target": target})

    # -- wave-1 review: LotSizeLastOrder is the minimum applied to the last
    #    piece, so BIG (multiple 30, cap 100 -> pieces of 90) gets a minimum
    #    the remainder falls short of
    t_src.set(t_src.idx_of("AUTO-BIG@F1"), "MinimumQty", 100.0)

    # -- capacity: K1 (type Cap, Unconstrained until flipped) is loaded by ED1
    #    and SML, whose orders share the week of 11-09 (150 + 105 > 175);
    #    K2 (Constrained, 140 a week) is loaded by CX (demand 11-18), CP
    #    (demand 11-20) and CP's child CC (lead 6): round 1 defers CP out of
    #    the week of 11-16, round 2 defers CC, which CP's new release pulled
    #    into that week -- so the iteration cap and the bucket are observable
    t_con, t_cav, t_scn = store.table("Constraint"), store.table("ConstraintAvailable"), store.table("SourceConstraint")
    t_con.append({"id": "K1", "Name": "K1", "Site": "F1", "Type": "Cap", "Calendar": ""})
    t_cav.append({"id": "CA-K1", "ConstraintName": "K1", "Site": "F1", "Date": "2026-10-01", "Rate": 25.0})
    for n in ("ED1", "SML"):
        t_scn.append({"id": f"SC-K1-{n}", "PartName": n, "Site": "F1", "ConstraintName": "K1", "ConstraintSite": "F1",
                      "ConstraintFactor": 1.0, "FixedConstraintFactor": 0.0})
    part("CP", "Make", 1)
    part("CC", "Buy", 6)
    part("CX", "Buy", 1)
    bom("CPB", "CP", "CC", 1.0)
    order("D-CP", "CP", 100.0, "2026-11-20", typ="Forecast")
    order("D-CX", "CX", 100.0, "2026-11-18", typ="Forecast")
    t_con.append({"id": "K2", "Name": "K2", "Site": "F1", "Type": "Constrained", "Calendar": ""})
    t_cav.append({"id": "CA-K2", "ConstraintName": "K2", "Site": "F1", "Date": "2026-10-01", "Rate": 20.0})
    for n in ("CP", "CC", "CX"):
        t_scn.append({"id": f"SC-K2-{n}", "PartName": n, "Site": "F1", "ConstraintName": "K2", "ConstraintSite": "F1",
                      "ConstraintFactor": 1.0, "FixedConstraintFactor": 0.0})

    # -- substitution: alternate pairs
    t_alt = store.table("AlternatePart")
    for name, typ, dem_due in (("PRI", "Alt1", "2026-11-15"), ("PRI2", "Alt3", "2026-11-15"),
                               ("PRI3", "Alt5", "2026-11-16")):
        part(name, typ, 1)
        order(f"D-{name}", name, 100.0, dem_due, typ="Forecast")
    for name, typ in (("SUBA", "Alt2"), ("SUBB", "Alt4")):
        part(name, typ, 1, onhand=60.0)
        receipt(f"R-{name}", name, 40.0, "2026-11-12")
        order(f"D-{name}", name, 20.0, "2026-11-25", typ="Forecast")
    t_alt.append({"id": "AP-1", "PrimaryPartName": "PRI", "PrimaryPartSite": "F1", "SubstitutePartName": "SUBA",
                  "SubstitutePartSite": "F1", "Sequence": 1, "Type": "ALT", "EffectiveInDate": None,
                  "EffectiveOutDate": None})
    t_alt.append({"id": "AP-2", "PrimaryPartName": "PRI2", "PrimaryPartSite": "F1", "SubstitutePartName": "SUBB",
                  "SubstitutePartSite": "F1", "Sequence": 1, "Type": "SUB", "EffectiveInDate": None,
                  "EffectiveOutDate": None})
    t_alt.append({"id": "AP-3", "PrimaryPartName": "PRI3", "PrimaryPartSite": "F1", "SubstitutePartName": "SUBA",
                  "SubstitutePartSite": "F1", "Sequence": 1, "Type": "SUB", "EffectiveInDate": None,
                  "EffectiveOutDate": None})
    # -- substitution: BOM groups
    t_sg = store.table("SubstituteGroup")
    t_sg.append({"id": "SG-G1", "Value": "G1", "Site": "F1", "Type": "SG"})
    t_sg.append({"id": "SG-G2", "Value": "G2", "Site": "F1", "Type": "OptionRatio"})
    t_sg.append({"id": "SG-G3", "Value": "G3", "Site": "F1", "Type": "OptionRatio"})
    for asm, comps, group, targets in (("ASM", ("C1", "C2"), "G1", (70.0, 30.0)),
                                       ("ASM2", ("C3", "C4"), "G2", (60.0, 40.0)),
                                       ("ASM3", ("C5", "C6"), "G3", (0.0, 0.0))):
        part(asm, "Grp", 1)
        order(f"D-{asm}", asm, 100.0, "2026-11-20", typ="Forecast")
        for k, (comp, tgt) in enumerate(zip(comps, targets), start=1):
            part(comp, "Buy", 1)
            bom(f"GB{comp[1:]}", asm, comp, 1.0, group=group, seq=k, target=tgt)

    # -- co-products: two negative rows of two BOM types below ED2
    part("BYP", "Buy", 1)
    part("BYP2", "Buy", 1)
    bom("CO1", "ED2", "BYP", -0.5, typ="Co")
    bom("CO2", "ED2", "BYP2", -0.5, typ="Co2")

    # -- expiry: a dated lot on ED1 (Make, rule Use below) and a perishable part
    t_oh.append({"id": "OH-EXP1", "PartName": "ED1", "Site": "F1", "Type": "Nettable", "Location": "MAIN",
                 "Quantity": 10.0, "ExpiryDate": "2027-01-15"})
    part("EXP", "Perish", 0, onhand=50.0)
    t_oh.set(t_oh.idx_of("OH-EXP"), "ExpiryDate", "2026-11-20")
    order("D-EXP1", "EXP", 30.0, "2026-11-10", typ="Forecast")
    order("D-EXP2", "EXP", 30.0, "2026-12-10", typ="Forecast")

    # -- control rows the new values need (seed_control already ran, so the
    #    new governed values get their rows here), then the baseline rules
    for table in ("ConstraintType", "AlternatePartType", "SubstituteGroupType"):
        t = store.table(table)
        (gt, gc), = registry.GOVERNS[table]
        for v in sorted({str(x) for x in store.table(gt).cols[gc] if x}):
            if t.idx_of(v) is None:
                t.append(registry.policy_row(table, v))
    pt = store.table("PartType")
    for v in ("Alt1", "Alt2", "Alt3", "Alt4", "Alt5", "Grp", "Perish"):
        if pt.idx_of(v) is None:
            pt.append({"id": v, "value": v, **knobs.seed_defaults("PartType"),
                       "processing_rule": "MRP", "explode_rule": "Always", "safety_stock_rule": "Always",
                       "description": f"Default handling for {v} parts"})
    bt = store.table("BOMType")
    for v in ("Co", "Co2"):
        if bt.idx_of(v) is None:
            bt.append({"id": v, "value": v, **knobs.seed_defaults("BOMType"), "ratio_rule": "Full",
                       "description": v})
    store.table("AlternatePartType").set(store.table("AlternatePartType").idx_of("SUB"), "processing_rule", "Substitute")
    pt.set(pt.idx_of("Alt2"), "excess_rule", "Fence")          # SUBA lends inside today + ExcessFence (0)
    pt.set(pt.idx_of("Make"), "expiry_rule", "Use")
    bt.set(bt.idx_of("Co"), "explode_negatives", "Y")
    bt.set(bt.idx_of("Co2"), "product_type", "CoProduct")
    return store


def plan_net(H):  # noqa: F811 -- the wave-2 network (section 63.5) wraps the wave-1 one
    store, base = _plan_net_v15(H)
    _wave2_grow(store)
    return store, base


INPUT_PROBES.update({
    "Part.ExcessFence": ("Part", "SUBA@F1", 90),
    "Part.MinimumShelfLife": ("Part", "ED1@F1", 90),
    "ScheduledReceipt.ExpiryDate": ("ScheduledReceipt", "P1", "2026-11-05"),
    "BillOfMaterial.Target": ("BillOfMaterial", "GB3", 10.0),
    "BillOfMaterial.SubstitutionSequence": ("BillOfMaterial", "GB5", 24),
    "Constraint.Calendar": ("Constraint", "K1", "Workday"),
})

# section 62.2 groups (review of wave 1): every knob of one row of the 62.2
# table is read by the pass that CONSUMES it, so a planner reading the
# Algorithms page sees one pass per rule
READ_BY_GROUPS = {
    "net": ("PartType.ProcessingRule", "OrderPolicy.OrderGenerationRule", "OrderPolicy.PTFRule",
            "PartSource.PlanningTimeFence", "OrderPolicy.MinimumUsage", "OrderPolicy.MultipleUsage",
            "OrderPolicy.MaximumUsage", "PartSource.MaximumQty", "OrderPolicy.LotSizeLastOrder",
            "OrderPolicy.DaysSupply", "SafetyStockPolicy.SafetyStockRule",
            "SafetyStockPolicy.SafetyStockQuantityRule", "SafetyStockPolicy.SafetyStockDateRule",
            "Part.SafetyStockDays", "Part.SafetyStockPercent", "PartType.SafetyStockRule",
            "Part.SafetyLeadTime", "PartType.UseSafetyLeadTime", "GlobalSetting.LeadTimeCalendar",
            "Site.Calendar", "GlobalSetting.UseTimePhasedLeadTime", "GlobalSetting.MaxPlannedOrders",
            "PartType.ExpiryRule", "Part.MinimumShelfLife", "OnHand.ExpiryDate",
            "ScheduledReceipt.ExpiryDate"),
    "explode": ("OrderPolicy.YieldUsage", "OrderPolicy.UseTimePhasedYield", "BOMType.EffectivityRule",
                "BOMType.DateRule", "BOMType.ProductType", "BOMType.ExplodeNegatives",
                "SubstituteGroupType.ProcessingRule", "BillOfMaterial.Target",
                "BillOfMaterial.SubstitutionSequence"),
    "global": ("ConstraintType.ProcessingRule", "ConstraintType.Bucket", "GlobalSetting.ConstraintIterations",
               "AlternatePartType.ProcessingRule", "PartType.SubstitutionPreference", "PartType.ExcessRule",
               "Part.ExcessFence"),
}


def test_read_by_is_consistent_within_each_rule_group():
    for pass_name, names in READ_BY_GROUPS.items():
        for name in names:
            spec = knobs.KNOBS[name]
            assert spec.status == "implemented", name
            assert spec.read_by == pass_name, (name, spec.read_by, pass_name)


def test_wave_2_knobs_are_implemented_and_the_rest_of_the_wave_stays_planned():
    wave2 = {k.name: k for k in knobs.KNOBS.values() if k.wave == 2}
    implemented = {n for n, k in wave2.items() if k.status == "implemented"}
    assert implemented == {
        "ConstraintType.ProcessingRule", "ConstraintType.Bucket", "GlobalSetting.ConstraintIterations",
        "AlternatePartType.ProcessingRule", "SubstituteGroupType.ProcessingRule",
        "PartType.SubstitutionPreference", "PartType.ExcessRule", "Part.ExcessFence",
        "BillOfMaterial.Target", "BillOfMaterial.SubstitutionSequence",
        "BOMType.ProductType", "BOMType.ExplodeNegatives",
        "PartType.ExpiryRule", "Part.MinimumShelfLife", "OnHand.ExpiryDate", "ScheduledReceipt.ExpiryDate"}
    for n, k in wave2.items():
        if n not in implemented:
            assert k.status == "planned", n
    assert knobs.KNOBS["PartType.ExpiryRule"].allowed() == ["Ignore", "Use"]
    assert knobs.KNOBS["PartType.SubstitutionPreference"].allowed() == ["Primary", "OnHand"]
    assert knobs.KNOBS["PartType.ExcessRule"].allowed() == ["Ignore", "Fence"]
    assert registry.GOVERNS["ConstraintType"] == [("Constraint", "Type")]
    assert registry.GOVERNS["AlternatePartType"] == [("AlternatePart", "Type")]
    assert registry.GOVERNS["SubstituteGroupType"] == [("SubstituteGroup", "Type")]
    assert {"Constraint", "ConstraintAvailable", "SourceConstraint", "AlternatePart", "SubstituteGroup",
            "ConstraintDeferral", "SubstitutionDecision"} <= set(SCHEMA)
    assert SCHEMA["Part"][-3:] == ["ExcessFence", "MinimumShelfLife", "SafetyStockPolicy"]
    assert SCHEMA["ScheduledReceipt"][-1] in ("ExpiryDate", "Pool")     # section 64.3 appends Pool
    assert SCHEMA["BillOfMaterial"][-3:] == ["SubstituteGroup", "SubstitutionSequence", "Target"]


# =============================================================================
# 11. wave 3 (CONTRACTS.md section 64.7): the probe network grows the rows the
#     wave-3 knobs act on, the new input-column knobs get their probes, and the
#     plan observable grows the promise answers and the full-level pegging
# =============================================================================
# The promise knobs (ATPCTPRule, IncrementalRule, AvailableDateLimit) change
# the ATP / CTP answers, not the plan, and PeggingDepth changes the where-used
# tables; so the "plan" observable of the parametrised tests becomes
# plan + ATP rows of two probe nodes + one CTP quote + the where-used rows
# (``plan_digest`` is rebound, the way plan_net was rebound per wave). The
# grown network carries: an ATP node with on hand, a receipt and a demand; a
# CTP quote part whose quote is late (lead 60) with stock for part of it; a
# two-date demand of priority 2 (rule UseRequestDate); an allocation node of
# type Alloc (SupplyShareRule Use, orders frozen to a 60-day fence) with three
# demands of two customers, a receipt and two allotments (AllotmentRule stays
# Ignore so Cap / Reserve are flips); a pooled part (PoolRule Net) with a pool
# "X"; three searched parts (MultiLevelSearchRule "Search" = Use) with a full
# substitute (two late demands, so MlsMaxDemands bites), a partial substitute
# plus a second source, and nothing; a kanban part (4 bins of 25); a
# days-supply-7 part with three shortages.
_plan_net_v16 = plan_net
_plan_digest_v16 = plan_digest


def _wave3_grow(store):
    """Add the section-64 rows to the wave-2 probe network (store already seeded)."""
    t_part, t_src = store.table("Part"), store.table("PartSource")
    t_id, t_oh, t_sr = store.table("IndependentDemand"), store.table("OnHand"), store.table("ScheduledReceipt")

    def part(name, typ, lead, order_policy="LotForLot", onhand=None, mls="Default", **cols):
        node = f"{name}@F1"
        row = {"id": node, "Name": name, "Site": "F1", "Description": name, "Type": typ,
               "UnitOfMeasure": "EA", "ProductFamily": "GEN", "SafetyStock": 0.0,
               "SafetyStockPolicy": "Default", "MultiLevelSearchRule": mls,
               "ExcessFence": 0, "MinimumShelfLife": 0, "SupplyShareFence": 0}
        row.update(cols)
        t_part.append(row)
        t_src.append({"id": f"AUTO-{node}", "PartName": name, "Site": "F1", "SupplierId": "INTERNAL",
                      "SourceId": f"AUTO-{node}", "Type": "Buy", "Priority": 1, "FixedLeadTime": lead,
                      "DockToStockLeadTime": 0, "MinimumQty": 0.0, "MultipleQty": 0.0, "Yield": 1.0,
                      "OrderPolicy": order_policy, "MaximumQty": 0, "PlanningTimeFence": 0,
                      "KanbanBinQty": 0, "KanbanBins": 0})
        if onhand:
            t_oh.append({"id": f"OH-{name}", "PartName": name, "Site": "F1", "Type": "Available",
                         "Location": "MAIN", "Quantity": float(onhand), "ExpiryDate": None, "Pool": None})

    def order(did, name, qty, due, prio=1, cust="C1", request=None, pool=None):
        t_id.append({"id": did, "Id": did, "Line": "1", "Site": "F1", "PartName": name, "Customer": cust,
                     "OrderType": "Forecast", "OrderPriority": prio, "DueDate": due,
                     "RequestDate": request or due, "Quantity": float(qty), "Status": "Open", "Pool": pool})

    def receipt(rid, name, qty, due, start=None, pool=None):
        t_sr.append({"id": rid, "Id": rid, "Line": "1", "Site": "F1", "Type": "PO", "PartName": name,
                     "Status": "Open", "Supplier": "INTERNAL", "StartDate": start or due, "DueDate": due,
                     "Quantity": float(qty), "ExpiryDate": None, "Pool": pool})

    # every existing part names the (Ignore) search rule, so the control table has a row to flip
    for i in range(t_part.n):
        if t_part.get(i, "MultiLevelSearchRule") in (None, ""):
            t_part.set(i, "MultiLevelSearchRule", "Default")
    # -- 64.1 promising: an ATP node (stock, a receipt with an earlier start, a
    #    demand in between) and a late CTP quote part with some stock
    part("ATPN", "Atp", 0, onhand=50.0)
    receipt("R-ATP", "ATPN", 100.0, "2026-11-05", start="2026-10-20")
    order("D-ATP", "ATPN", 80.0, "2026-11-10")
    part("CTPQ", "Buy", 60, onhand=20.0)
    # -- 70.4 WIP cycle time by expedite class: a receipt of its own type whose
    #    StartDate is well before its DueDate; the type reads the override, so
    #    SupplyStatus.LeadTimeFactor has a receipt to move
    t_sr.append({"id": "R-WIPX", "Id": "R-WIPX", "Line": "1", "Site": "F1", "Type": "WIPX", "PartName": "CTPQ",
                 "Status": "Open", "Supplier": "INTERNAL", "StartDate": "2026-10-15", "DueDate": "2026-11-30",
                 "Quantity": 30.0, "ExpiryDate": None, "Pool": None})
    t_st = store.table("SupplyType")
    if t_st.idx_of("WIPX") is None:
        t_st.append(registry.policy_row("SupplyType", "WIPX"))
    t_st.set(t_st.idx_of("WIPX"), "lead_time_rule", "Override")
    # -- 64.1 two-date: priority 2 plans to the request date
    part("TWO", "Buy", 3)
    order("D-TWO", "TWO", 100.0, "2026-11-20", prio=2, request="2026-11-12")
    # -- 64.2 / 64.3 allocation: a node whose orders are frozen to the fence
    #    (12-07) and so short of supply in the week of 11-09, a receipt in the
    #    week of 11-23, two customers and two allotments
    part("ALC", "Alloc", 0, order_policy="Frz", onhand=100.0)
    t_src.set(t_src.idx_of("AUTO-ALC@F1"), "PlanningTimeFence", 60)
    order("D-ALC1", "ALC", 60.0, "2026-11-10", cust="CA")
    order("D-ALC2", "ALC", 90.0, "2026-11-12", cust="CB")
    order("D-ALC3", "ALC", 30.0, "2026-11-25", cust="CA")
    receipt("R-ALC", "ALC", 50.0, "2026-11-25")
    t_al = store.table("Allotment")
    t_al.append({"id": "AL-CA", "PartName": "ALC", "Site": "F1", "CustomerId": "CA", "Bucket": "2026-11-09",
                 "Quantity": 20.0})
    t_al.append({"id": "AL-CB", "PartName": "ALC", "Site": "F1", "CustomerId": "CB", "Bucket": "2026-11-09",
                 "Quantity": 50.0})
    # -- 64.3 pools: the default pool holds 100, pool X 30 + a receipt of 20
    part("PLN", "Pool", 0)
    t_oh.append({"id": "OH-PLN-C", "PartName": "PLN", "Site": "F1", "Type": "Available", "Location": "MAIN",
                 "Quantity": 100.0, "ExpiryDate": None, "Pool": None})
    t_oh.append({"id": "OH-PLN-X", "PartName": "PLN", "Site": "F1", "Type": "Available", "Location": "MAIN",
                 "Quantity": 30.0, "ExpiryDate": None, "Pool": "X"})
    order("D-PLN1", "PLN", 50.0, "2026-11-10")
    order("D-PLN2", "PLN", 60.0, "2026-11-12", pool="X")
    receipt("R-PLN", "PLN", 20.0, "2026-11-11", pool="X")
    # -- 64.5 multi-level search: MLS1 has a full substitute, MLS2 a partial
    #    substitute and a second source, MLS3 nothing (stays late: sync bites)
    for name in ("MLS1", "MLS2", "MLS3"):
        part(name, "Buy", 40, mls="Search")
        order(f"D-{name}", name, 100.0, "2026-11-01")
    order("D-MLS1B", "MLS1", 50.0, "2026-11-03")       # a second late demand: MlsMaxDemands bites
    part("ALTM", "Buy", 0, onhand=200.0)
    part("ALTM2", "Buy", 0, onhand=30.0)
    t_alt = store.table("AlternatePart")
    t_alt.append({"id": "AP-MLS1", "PrimaryPartName": "MLS1", "PrimaryPartSite": "F1", "SubstitutePartName": "ALTM",
                  "SubstitutePartSite": "F1", "Sequence": 1, "Type": "MLSALT", "EffectiveInDate": None,
                  "EffectiveOutDate": None})
    t_alt.append({"id": "AP-MLS2", "PrimaryPartName": "MLS2", "PrimaryPartSite": "F1", "SubstitutePartName": "ALTM2",
                  "SubstitutePartSite": "F1", "Sequence": 1, "Type": "MLSALT", "EffectiveInDate": None,
                  "EffectiveOutDate": None})
    t_src.append({"id": "PS-MLS2B", "PartName": "MLS2", "Site": "F1", "SupplierId": "ALT", "SourceId": "PS-MLS2B",
                  "Type": "Buy", "Priority": 2, "FixedLeadTime": 5, "DockToStockLeadTime": 0, "MinimumQty": 0.0,
                  "MultipleQty": 0.0, "Yield": 1.0, "OrderPolicy": "LotForLot", "MaximumQty": 0,
                  "PlanningTimeFence": 0, "KanbanBinQty": 0, "KanbanBins": 0})
    # -- 64.6 kanban (4 bins of 25 against a demand of 110) and days supply 7
    part("KBN", "Buy", 0, order_policy="Kanban")
    kb = t_src.idx_of("AUTO-KBN@F1")
    t_src.set(kb, "KanbanBinQty", 25.0)
    t_src.set(kb, "KanbanBins", 4)
    order("D-KBN", "KBN", 110.0, "2026-11-10")
    part("DSP", "Buy", 0, order_policy="DS7")
    order("D-DSP1", "DSP", 30.0, "2026-11-11")
    order("D-DSP2", "DSP", 30.0, "2026-11-16")
    order("D-DSP3", "DSP", 30.0, "2026-11-19")

    # -- control rows the new values need, then the baseline rules
    t_op = store.table("OrderPolicy")
    for v, col, val in (("Frz", "order_generation_rule", "AfterPTF"), ("Kanban", "maximum_usage", "Kanban"),
                        ("DS7", "days_supply", 7)):
        if t_op.idx_of(v) is None:
            t_op.append(registry.policy_row("OrderPolicy", v))
        t_op.set(t_op.idx_of(v), col, val)
    pt = store.table("PartType")
    for v in ("Atp", "Alloc", "Pool"):
        if pt.idx_of(v) is None:
            pt.append({"id": v, "value": v, **knobs.seed_defaults("PartType"),
                       "processing_rule": "MRP", "explode_rule": "Always", "safety_stock_rule": "Always",
                       "description": f"Default handling for {v} parts"})
    pt.set(pt.idx_of("Alloc"), "supply_share_rule", "Use")    # allotments stay Ignore: Cap / Reserve are flips
    pt.set(pt.idx_of("Pool"), "pool_rule", "Net")
    t_pr = store.table("OrderPriority")
    t_pr.set(t_pr.idx_of("2"), "two_date_planning_rule", "UseRequestDate")
    t_apt = store.table("AlternatePartType")
    if t_apt.idx_of("MLSALT") is None:
        t_apt.append(registry.policy_row("AlternatePartType", "MLSALT"))
    t_mls = store.table("MultiLevelSearchRule")
    for v in ("Default", "Search"):
        if t_mls.idx_of(v) is None:
            t_mls.append(registry.policy_row("MultiLevelSearchRule", v))
    t_mls.set(t_mls.idx_of("Search"), "processing_rule", "Use")
    return store


def plan_net(H):  # noqa: F811 -- the wave-3 network (section 64.7) wraps the wave-2 one
    store, base = _plan_net_v16(H)
    _wave3_grow(store)
    return store, base


def promise_rows(sc, res):
    """The promise answers the digest covers: ATP rows of the ATP node and the
    CTP quote part, and one CTP quote on CTPQ (its stable fields only)."""
    from engine.passes.promise import atp_rows, ctp

    out = {"atp": {n: atp_rows(sc, res, n, TODAY) for n in ("ATPN@F1", "CTPQ@F1") if n in res.nodes}}
    q = ctp(sc, "CTPQ", "F1", 50.0, "2026-12-01", today=TODAY, request_date="2026-11-20")
    out["ctp"] = {k: q[k] for k in ("promise_date", "late_days", "request_late_days", "segments",
                                    "feasible", "bottlenecks")}
    return out


def plan_digest(sc):  # noqa: F811 -- the plan, the promise answers and the full-level pegging
    from engine.policy import PolicyContext
    res = plan(sc, today=TODAY)
    depth = int(resolve("GlobalSetting.PeggingDepth", ctx=PolicyContext(sc, mrp.get_index(sc))) or 0)
    return sha([planned_rows(res), event_rows(res), promise_rows(sc, res),
                res.where_used(depth) if depth > 0 else []])


for _p in NODE_PASSES + ("global", "promise"):
    OBSERVABLE[_p] = plan_digest

INPUT_PROBES.update({
    "Part.IncrementalRule": ("Part", "CTPQ@F1", "On"),
    "IndependentDemand.RequestDate": ("IndependentDemand", "D-TWO", "2026-11-01"),
    "Part.SupplyShareFence": ("Part", "ALC@F1", 1),
    "Part.Pool": ("Part", "PLN@F1", "X"),
    "IndependentDemand.Pool": ("IndependentDemand", "D-PLN1", "X"),
    "OnHand.Pool": ("OnHand", "OH-PLN-C", "X"),
    "ScheduledReceipt.Pool": ("ScheduledReceipt", "R-PLN", ""),
    "PartSource.KanbanBinQty": ("PartSource", "AUTO-KBN@F1", 7.5),
    "PartSource.KanbanBins": ("PartSource", "AUTO-KBN@F1", 1),
    # planned input-column knobs of wave 3: any value, no effect
    "PartSource.SecondaryPriority": ("PartSource", "AUTO-ED1@F1", 5),
    "Part.AllocationMultiple": ("Part", "ED1@F1", 7.5),
    "Part.UnsatisfiedDemandTolerance": ("Part", "ED1@F1", 7.5),
})

READ_BY_GROUPS.update({
    "promise": ("PartType.ATPCTPRule", "Part.IncrementalRule", "SupplyStatus.AvailableDateLimit"),
    "shape": ("OrderPriority.TwoDatePlanningRule", "IndependentDemand.RequestDate"),
})
READ_BY_GROUPS["net"] += ("PartType.PoolRule", "PartType.PoolFlowToCommon", "Part.Pool", "IndependentDemand.Pool",
                          "OnHand.Pool", "ScheduledReceipt.Pool", "PartSource.KanbanBinQty",
                          "PartSource.KanbanBins", "OrderPolicy.DaysSupplyRule",
                          "MultiLevelSearchRule.SynchronizationRule")
READ_BY_GROUPS["global"] += ("OrderPriority.AllocationType", "GlobalSetting.AllocationBucket",
                             "PartType.SupplyShareRule", "Part.SupplyShareFence", "PartType.AllotmentRule",
                             "MultiLevelSearchRule.ProcessingRule", "GlobalSetting.MlsCandidates",
                             "GlobalSetting.MlsMaxDemands", "GlobalSetting.PeggingDepth")


def test_wave_3_knobs_are_implemented_and_the_rest_of_the_wave_stays_planned():
    wave3 = {k.name: k for k in knobs.KNOBS.values() if k.wave == 3}
    implemented = {n for n, k in wave3.items() if k.status == "implemented"}
    assert implemented == {
        "PartType.ATPCTPRule", "Part.IncrementalRule", "SupplyStatus.AvailableDateLimit",
        "OrderPriority.TwoDatePlanningRule", "IndependentDemand.RequestDate",
        "GlobalSetting.PeggingDepth",
        # section 78.1: which Transfer rows an order feeds (wave-3 sourcing record)
        "GlobalSetting.TransferSourceRule",
        # section 79.3: on-time reallocation inside the availability pass
        "PartType.OnTimeAllocationRule", "Part.UnsatisfiedDemandTolerance", "GlobalSetting.ForecastCalendar",
        "OrderPriority.AllocationType", "GlobalSetting.AllocationBucket", "PartType.SupplyShareRule",
        "Part.SupplyShareFence", "PartType.AllotmentRule",
        "PartType.PoolRule", "PartType.PoolFlowToCommon", "Part.Pool", "IndependentDemand.Pool",
        "OnHand.Pool", "ScheduledReceipt.Pool",
        "MultiLevelSearchRule.ProcessingRule", "MultiLevelSearchRule.SynchronizationRule",
        "GlobalSetting.MlsCandidates", "GlobalSetting.MlsMaxDemands",
        # section 75 (MLS phase 2) implements these wave-3 records
        "MultiLevelSearchRule.SourceEffectivityRule", "MultiLevelSearchRule.FutureAvailability",
        "MultiLevelSearchRule.LoggingRule", "GlobalSetting.MultiLevelSearchRule",
        "GlobalSetting.MLSPartSourceLimit", "PartSource.SecondaryPriority",
        "PartSource.KanbanBinQty", "PartSource.KanbanBins", "OrderPolicy.DaysSupplyRule"}
    for n, k in wave3.items():
        if n not in implemented:
            assert k.status == "planned", n
    assert knobs.KNOBS["OrderPolicy.MaximumUsage"].allowed() == ["Ignore", "Use", "Kanban"]
    assert knobs.KNOBS["SupplyStatus.AvailableDateLimit"].allowed() == ["CalcStart", "Now", "Due"]
    assert knobs.KNOBS["OrderPriority.TwoDatePlanningRule"].allowed() == ["Ignore", "UseRequestDate"]
    assert knobs.KNOBS["PartType.PoolRule"].allowed() == ["Ignore", "Net"]
    assert registry.GOVERNS["MultiLevelSearchRule"] == [("Part", "MultiLevelSearchRule")]
    assert {"Allotment", "AllocationDecision", "MlsDecision"} <= set(SCHEMA)
    assert SCHEMA["Part"][-3:] == ["ExcessFence", "MinimumShelfLife", "SafetyStockPolicy"]
    assert {"IncrementalRule", "SupplyShareFence", "Pool", "MultiLevelSearchRule"} <= set(SCHEMA["Part"])
    assert {"KanbanBinQty", "KanbanBins"} <= set(SCHEMA["PartSource"])
    for t in ("IndependentDemand", "OnHand", "ScheduledReceipt"):
        assert "Pool" in SCHEMA[t], t
    i = registry.CALCULATED.index("ATP")      # sections 74 / 75 / 78 tables follow them
    assert registry.CALCULATED[i:i + 4] == ["ATP", "Allocation", "WhereUsedDemand", "WhereUsedSupply"]


# =============================================================================
# 12. sections 74 / 75 (attribute-based planning, MLS phase 2): the probe
#     network grows an attribute part and three more searched parts, and the
#     plan observable grows the attribute allotment and the MLS decision rows
# =============================================================================
# ABPZ (PartType Abp, AttributeRule Net): stock 100 made at Fab2, a Fab1
# receipt on 10-25, the primary source at Fab1 (lead 10, multiple 30) and a
# Fab2 source (lead 12); four customers -- CPT wants Fab2, DMO Fab1, BPM Fab1
# or Fab2, AMC anything (and Attribute2 = K, the forecast stream it consumes);
# a ceiling of 50 for stream K and 400 common. MLSS has four alternate
# sources (one effective only from 11-05) so the ranking, the source limit and
# the effectivity rule each pick another; MLST <- MLSC needs two rounds; MLSP
# is hopeless and of a Partial demand type.
_plan_net_v17 = plan_net
_plan_digest_v17 = plan_digest


def _wave4_grow(store):
    t_part, t_src = store.table("Part"), store.table("PartSource")
    t_id, t_oh, t_sr = store.table("IndependentDemand"), store.table("OnHand"), store.table("ScheduledReceipt")

    def part(name, typ, lead, mls="Default", multiple=0.0):
        node = f"{name}@F1"
        t_part.append({"id": node, "Name": name, "Site": "F1", "Description": name, "Type": typ,
                       "UnitOfMeasure": "EA", "ProductFamily": "GEN", "SafetyStock": 0.0,
                       "SafetyStockPolicy": "Default", "MultiLevelSearchRule": mls,
                       "ExcessFence": 0, "MinimumShelfLife": 0, "SupplyShareFence": 0})
        t_src.append({"id": f"AUTO-{node}", "PartName": name, "Site": "F1", "SupplierId": "INTERNAL",
                      "SourceId": f"AUTO-{node}", "Type": "Buy", "Priority": 1, "FixedLeadTime": lead,
                      "DockToStockLeadTime": 0, "MinimumQty": 0.0, "MultipleQty": multiple, "Yield": 1.0,
                      "OrderPolicy": "LotForLot", "MaximumQty": 0, "PlanningTimeFence": 0,
                      "KanbanBinQty": 0, "KanbanBins": 0})

    def source(sid, name, prio, lead, sec=0, pre=0, eff_in=None, attr=None):
        t_src.append({"id": sid, "PartName": name, "Site": "F1", "SupplierId": sid, "SourceId": sid,
                      "Type": "Buy", "Priority": prio, "FixedLeadTime": lead, "DockToStockLeadTime": 0,
                      "MinimumQty": 0.0, "MultipleQty": 0.0, "Yield": 1.0, "OrderPolicy": "LotForLot",
                      "MaximumQty": 0, "PlanningTimeFence": 0, "KanbanBinQty": 0, "KanbanBins": 0,
                      "SecondaryPriority": sec, "MLSPreTargetSequence": pre, "EffectiveInDate": eff_in,
                      "Attribute1": attr})

    def order(did, name, qty, due, cust="C1", otype="Forecast", a2=None):
        t_id.append({"id": did, "Id": did, "Line": "1", "Site": "F1", "PartName": name, "Customer": cust,
                     "OrderType": otype, "OrderPriority": 1, "DueDate": due, "RequestDate": due,
                     "Quantity": float(qty), "Status": "Open", "Pool": None, "Attribute2": a2})

    # -- 74: the attribute part
    part("ABPZ", "Abp", 10, multiple=30.0)
    t_src.set(t_src.idx_of("AUTO-ABPZ@F1"), "Attribute1", "Fab1")
    source("PS-ABPZ2", "ABPZ", 2, 12, attr="Fab2")
    t_oh.append({"id": "OH-ABPZ", "PartName": "ABPZ", "Site": "F1", "Type": "Available", "Location": "MAIN",
                 "Quantity": 100.0, "ExpiryDate": None, "Pool": None, "Attribute1": "Fab2"})
    t_sr.append({"id": "R-ABPZ", "Id": "R-ABPZ", "Line": "1", "Site": "F1", "Type": "PO", "PartName": "ABPZ",
                 "Status": "Open", "Supplier": "Fab1", "StartDate": "2026-10-15", "DueDate": "2026-10-25",
                 "Quantity": 100.0, "ExpiryDate": None, "Pool": None, "Attribute1": "Fab1"})
    order("D-ABP-BPM", "ABPZ", 100.0, "2026-11-01", cust="BPM")
    order("D-ABP-CPT", "ABPZ", 100.0, "2026-11-02", cust="CPT")
    order("D-ABP-AMC", "ABPZ", 100.0, "2026-11-03", cust="AMC", a2="K")
    order("D-ABP-DMO", "ABPZ", 100.0, "2026-11-04", cust="DMO")
    t_fd = store.table("ForecastDetail")
    for fid, a2, qty in (("FD-ABPK", "K", 50.0), ("FD-ABPC", None, 400.0)):
        t_fd.append({"id": fid, "Category": "BASECASD_Current", "CustomerId": "X1", "CustomerSite": "HQ",
                     "PartName": "ABPZ", "PartSite": "F1", "Date": "2026-11-15", "Quantity": qty,
                     "DemandType": "CASD", "InputUoM": "EA", "UoMQuantity": None, "Attribute2": a2})
    t_am = store.table("AttributeMap")
    for rid, typ, frm, fval, to, tval in (
            ("R-BPM", "SpSlct", "Customer", "BPM", "Attribute1", "Fab1, Fab2"),
            ("R-CPT", "SpSlct", "Customer", "CPT", "Attribute1", "Fab2"),
            ("R-DMO", "SpSlct", "Customer", "DMO", "Attribute1", "Fab1"),
            ("R-A1", "SpSlct", "Attribute1", "Q", "Attribute1", "Fab2"),
            ("R-FC", "FcT", "Attribute2", None, None, None)):
        t_am.append({"id": rid, "Type": typ, "FromAttributeName": frm, "FromAttributeValue": fval,
                     "ToAttributeName": to, "ToAttributeValue": tval, "Enabled": "Y", "Weight": None})
    t_amt = store.table("AttributeMapType")
    for v, sup, fc in (("SpSlct", "Y", "N"), ("FcT", "N", "Y")):
        if t_amt.idx_of(v) is None:
            t_amt.append(registry.policy_row("AttributeMapType", v))
        t_amt.set(t_amt.idx_of(v), "supply_selection", sup)
        t_amt.set(t_amt.idx_of(v), "forecast_consumption", fc)
    pt = store.table("PartType")
    if pt.idx_of("Abp") is None:
        pt.append({"id": "Abp", "value": "Abp", **knobs.seed_defaults("PartType"),
                   "processing_rule": "MRP", "explode_rule": "Always", "safety_stock_rule": "Always",
                   "description": "Attribute-based parts"})
    pt.set(pt.idx_of("Abp"), "attribute_rule", "Net")

    # -- 75: ranked alternate sources (SA is appended first, so it wins a full tie with SB)
    part("MLSS", "Buy", 40, mls="Search")
    order("D-MLSS", "MLSS", 100.0, "2026-11-01")
    source("PS-MLSSA", "MLSS", 2, 5, sec=5)
    source("PS-MLSSB", "MLSS", 2, 30, sec=1)
    source("PS-MLSSC", "MLSS", 2, 1, sec=3)
    source("PS-MLSSD", "MLSS", 2, 2, sec=0, eff_in="2026-11-05")
    # -- 75: two rounds (the assembly source first, then the component source)
    part("MLST", "Make", 40, mls="Search")
    part("MLSC", "Buy", 10)
    store.table("BillOfMaterial").append({"id": "B-MLSTC", "AssemblyName": "MLST", "AssemblySiteValue": "F1",
                                          "ComponentName": "MLSC", "ComponentSiteValue": "F1", "QuantityPer": 1.0,
                                          "Scrap": 0.0, "Type": "Normal", "OptionRatio": 100.0})
    order("D-MLST", "MLST", 100.0, "2026-11-01")
    source("PS-MLST2", "MLST", 2, 30)
    source("PS-MLSC2", "MLSC", 2, 1)
    # -- 75: partial planning (a demand type of its own, Partial in the baseline)
    part("MLSP", "Buy", 40, mls="Search")
    order("D-MLSP", "MLSP", 100.0, "2026-11-01", otype="PartialT")
    t_dt = store.table("DemandType")
    if t_dt.idx_of("PartialT") is None:
        t_dt.append(registry.policy_row("DemandType", "PartialT"))
    t_dt.set(t_dt.idx_of("PartialT"), "planning_rule", "Partial")
    return store


def plan_net(H):  # noqa: F811 -- the section 74 / 75 network wraps the wave-3 one
    store, base = _plan_net_v17(H)
    _wave4_grow(store)
    return store, base


def plan_digest(sc):  # noqa: F811 -- the wave-3 observable plus attribute allotment and MLS rows
    res = plan(sc, today=TODAY)
    alloc = sorted((a["node"], a["demand_ref"], a["supply_ref"], round(a["qty"], 6))
                   for nr in res.nodes.values() for a in (getattr(nr, "attr_alloc", None) or ()))
    mls_rows = sorted(tuple(sorted((k, str(v)) for k, v in sc.row_dict("MlsDecision", i).items()))
                      for i in sc.rows("MlsDecision")) if sc.has_table("MlsDecision") else []
    return sha([_plan_digest_v17(sc), alloc, mls_rows])


for _p in NODE_PASSES + ("global", "promise"):
    OBSERVABLE[_p] = plan_digest

INPUT_PROBES.update({
    "IndependentDemand.Attribute1": ("IndependentDemand", "D-ABP-AMC", "Q"),
    "OnHand.Attribute1": ("OnHand", "OH-ABPZ", "Fab9"),
    "ScheduledReceipt.Attribute1": ("ScheduledReceipt", "R-ABPZ", "Fab9"),
    "PartSource.Attribute1": ("PartSource", "AUTO-ABPZ@F1", "Fab9"),
    "AttributeMap.Enabled": ("AttributeMap", "R-CPT", "N"),
    "AttributeMap.Weight": ("AttributeMap", "R-BPM", 7.5),
    "PartSource.SecondaryPriority": ("PartSource", "PS-MLSSA", 1),
    "PartSource.MLSPreTargetSequence": ("PartSource", "PS-MLSSC", 5),
})


def test_sections_74_75_knobs_are_wave_4_or_flipped_wave_3():
    wave4 = {k.name for k in knobs.KNOBS.values() if k.wave == 4}
    assert wave4 == {
        "PartType.AttributeRule", "PartType.AttributeExcessRule", "PartType.AttributeFlowToCommon",
        "AttributeMapType.SupplySelection", "AttributeMapType.ForecastConsumption", "AttributeMap.Enabled",
        "AttributeMap.Weight", "IndependentDemand.Attribute1", "OnHand.Attribute1",
        "ScheduledReceipt.Attribute1", "PartSource.Attribute1",
        "PartSource.MLSPreTargetSequence", "GlobalSetting.MlsDepth", "GlobalSetting.MlsLatenessTolerance"}
    assert all(knobs.KNOBS[n].status == "implemented" for n in wave4)
    assert knobs.KNOBS["DemandType.PlanningRule"].status == "implemented"
    assert knobs.KNOBS["GlobalSetting.MultiLevelSearchRule"].allowed() == ["PerPart", "Use", "Ignore"]
    assert registry.GOVERNS["AttributeMapType"] == [("AttributeMap", "Type")]
    i = registry.CALCULATED.index("AttributeAllotment")    # section 78 tables follow them
    assert registry.CALCULATED[i:i + 2] == ["AttributeAllotment", "MLSActivity"]
    for t in ("IndependentDemand", "ForecastDetail", "OnHand", "ScheduledReceipt", "PartSource"):
        assert {"Attribute1", "Attribute2"} <= set(SCHEMA[t]), t
    left = {k.name for k in knobs.KNOBS.values() if k.family == "mls" and k.status == "planned"}
    assert left == {"MultiLevelSearchRule.ShortTermExcess", "MultiLevelSearchRule.ScheduledSupplyRule",
                    "GlobalSetting.MLSSynchronizationRule", "OrderPriority.MLSAllocationRule"}


# =============================================================================
# 13. section 79 (Maestro parity of the availability pass): the plan
#     observable grows the availability pass's answer (CTPDemand rows and the
#     planned orders' segments) and the probe network an on-time-allocation
#     part: OTA (PartType Ota = ImproveWithTolerance, no orders) with D-OTA1
#     due 11-02 and D-OTA2 due 11-16 of one priority, receipts on 11-10 and
#     11-30. Plain allotment gives D-OTA1 the 11-10 receipt and D-OTA2 the
#     11-30 one (both late); ImproveWithTolerance (tolerance 0 weeks) moves
#     11-10 to D-OTA2 (on time) and 11-30 to D-OTA1; a tolerance of 2 weeks
#     or a Month calendar keeps the plain allotment.
# =============================================================================
_plan_net_v78 = plan_net
_plan_digest_v78 = plan_digest


def _wave79_grow(store):
    t_part, t_src = store.table("Part"), store.table("PartSource")
    t_id, t_sr = store.table("IndependentDemand"), store.table("ScheduledReceipt")
    pt, op = store.table("PartType"), store.table("OrderPolicy")
    if pt.idx_of("Ota") is None:
        pt.append({"id": "Ota", "value": "Ota", **knobs.seed_defaults("PartType"),
                   "processing_rule": "MRP", "explode_rule": "Always", "safety_stock_rule": "Always",
                   "description": "On-time allocation probe"})
    pt.set(pt.idx_of("Ota"), "on_time_allocation_rule", "ImproveWithTolerance")
    if op.idx_of("OtaNo") is None:
        op.append(registry.policy_row("OrderPolicy", "OtaNo"))
    op.set(op.idx_of("OtaNo"), "order_generation_rule", "NoOrders")
    t_part.append({"id": "OTA@F1", "Name": "OTA", "Site": "F1", "Description": "OTA", "Type": "Ota",
                   "UnitOfMeasure": "EA", "ProductFamily": "GEN", "SafetyStock": 0.0,
                   "SafetyStockPolicy": "Default", "MultiLevelSearchRule": "Default",
                   "ExcessFence": 0, "MinimumShelfLife": 0, "SupplyShareFence": 0,
                   "UnsatisfiedDemandTolerance": 0})
    t_src.append({"id": "AUTO-OTA@F1", "PartName": "OTA", "Site": "F1", "SupplierId": "INTERNAL",
                  "SourceId": "AUTO-OTA@F1", "Type": "Buy", "Priority": 1, "FixedLeadTime": 0,
                  "DockToStockLeadTime": 0, "MinimumQty": 0.0, "MultipleQty": 0.0, "Yield": 1.0,
                  "OrderPolicy": "OtaNo", "MaximumQty": 0, "PlanningTimeFence": 0,
                  "KanbanBinQty": 0, "KanbanBins": 0})
    for did, due in (("D-OTA1", "2026-11-02"), ("D-OTA2", "2026-11-16")):
        t_id.append({"id": did, "Id": did, "Line": "1", "Site": "F1", "PartName": "OTA", "Customer": "C1",
                     "OrderType": "Forecast", "OrderPriority": 1, "DueDate": due, "RequestDate": due,
                     "Quantity": 100.0, "Status": "Open", "Pool": None})
    for rid, due in (("R-OTA1", "2026-11-10"), ("R-OTA2", "2026-11-30")):
        t_sr.append({"id": rid, "Id": rid, "Line": "1", "Site": "F1", "Type": "PO", "PartName": "OTA",
                     "Status": "Open", "Supplier": "INTERNAL", "StartDate": due, "DueDate": due,
                     "Quantity": 100.0, "ExpiryDate": None, "Pool": None})
    return store


def plan_net(H):  # noqa: F811 -- the section 79 network wraps the section 74 / 75 one
    store, base = _plan_net_v78(H)
    _wave79_grow(store)
    return store, base


def availability_rows(sc, res):
    from engine import available

    av = available.compute(sc, res, TODAY)
    tops = sorted(tuple(sorted((k, str(v)) for k, v in r.items())) for r in av.summary_rows())
    segs = sorted((n, ref, tuple((g.avail, g.qty) for g in s.segs))
                  for (n, ref), s in av.supplies.items() if s.kind == "planned")
    return [tops, segs]


def plan_digest(sc):  # noqa: F811 -- the section 74 / 75 observable plus the availability pass
    res = plan(sc, today=TODAY)
    return sha([_plan_digest_v78(sc), availability_rows(sc, res)])


for _p in NODE_PASSES + ("global", "promise"):
    OBSERVABLE[_p] = plan_digest

INPUT_PROBES["Part.UnsatisfiedDemandTolerance"] = ("Part", "OTA@F1", 2)


def test_section_79_knobs_are_implemented():
    for n in ("SupplyStatus.RescheduleRule", "PartType.OnTimeAllocationRule", "Part.UnsatisfiedDemandTolerance",
              "GlobalSetting.ForecastCalendar"):
        assert knobs.KNOBS[n].status == "implemented", n
    assert knobs.KNOBS["GlobalSetting.ForecastCalendar"].allowed() == ["Everyday", "Week", "Month"]
    assert knobs.KNOBS["PartType.OnTimeAllocationRule"].allowed() == ["Normal", "ImproveWithTolerance"]


def test_improve_with_tolerance_moves_the_early_receipt_to_the_demand_it_can_make_on_time(H):
    from engine import available

    store, base = plan_net(H)
    res = plan(base, today=TODAY)
    av = available.compute(base, res, TODAY)
    d1, d2 = av.tops["D-OTA1"], av.tops["D-OTA2"]
    assert (d2["available_date"], d2["on_time_qty"]) == ("2026-11-10", 100.0)
    assert (d1["available_date"], d1["on_time_qty"]) == ("2026-11-30", 0.0)
    br = base.branch("normal")
    pt = br.idx_of("PartType", "Ota")
    br.set("PartType", pt, "on_time_allocation_rule", "Normal")
    av = available.compute(br, plan(br, today=TODAY), TODAY)
    assert av.tops["D-OTA1"]["available_date"] == "2026-11-10"
    assert av.tops["D-OTA2"]["available_date"] == "2026-11-30"
    br.discard()
