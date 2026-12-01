# -*- coding: utf-8 -*-
"""data/registry.py -- the three-layer table metadata contract.

Contract: CONTRACTS.md 追加契約 v4, sections 21-23.

The business asked for one place that answers, for every table in the system,
three questions: where did this data come from, may we change it here, and will
the change survive a restart. Section 21 turns that into one metadata record per
table and three layers:

- input      : master data streamed from upstream -- memory only, read only.
- control    : the settings we maintain inside the system -- editable and
               persisted, and they steer the engine (see tests/test_control.py).
- calculated : engine output, materialised on demand, never stored.

The point of the layering is that those two flags are *not* free variables: a
table's layer determines them. Everything below is about that metadata being
trustworthy, because the data browser (section 25) and the cell editor
(section 24) decide what to allow from it -- an input table wrongly marked
editable is a silent data-integrity hole, and a control table wrongly marked
unpersisted means a planner's settings vanish at the next restart.

Nothing here calls the engine: this file is about the contract, not behaviour.
"""

import pytest

from data import registry
from data.schema import SCHEMA

# --- the contract, written out -----------------------------------------------
LAYERS = ("input", "control", "calculated")

# section 21: the seven metadata keys of every entry
META_KEYS = ("layer", "zh", "desc", "source", "editable", "persisted", "key")

# The input layer, as 追加契約 v5 section 26 now lists it. It was eight tables
# under section 21; the realignment to the vendor Data Spec split inventory out
# into OnHand and added the Site and Customer master tables, so the same
# "exactly these, nothing else" check is now over eleven.
INPUT_TABLES = {
    "Site", "Calendar", "Part", "PartSource", "BillOfMaterial", "Customer",
    "IndependentDemand", "ForecastDetail", "ScheduledReceipt", "OnHand",
    "ProductToEDPart",
    # section 55 (v12): demand conversion inputs
    "CustomerDemand", "SNPtoJDPtoCASDP", "YieldValue", "DemandAllocation",
    # section 62.4 (v15): time-phased lead times (GlobalSetting.UseTimePhasedLeadTime)
    "SNPTimePhasedLeadTimeValue",
    # section 63 (v16): capacity and substitution masters, and the two
    # decision tables the global passes write (decisions as data)
    "Constraint", "ConstraintAvailable", "SourceConstraint",
    "AlternatePart", "SubstituteGroup",
    "ConstraintDeferral", "SubstitutionDecision",
    # section 69 (v19): TM32 x BOP
    "BopRule", "BopSegment", "TM32Bom", "SrcPartMappingToSNP",
}

# section 21: "source" per layer, and the (editable, persisted) pair the layer
# forces. input and calculated share the flags but differ in provenance.
LAYER_SOURCE = {
    "input": "上游系統",
    "control": "系統內維護",
    "calculated": "引擎計算",
}
LAYER_FLAGS = {
    "input": (False, False),
    "control": (True, True),
    "calculated": (False, False),
}

# section 22: the control tables and their columns
CONTROL_COLS = {
    "PartType": ["id", "value", "processing_rule", "explode_rule",
                 "safety_stock_rule", "description"],
    "DemandType": ["id", "value", "consumes_ceiling", "description"],
    "BOMType": ["id", "value", "ratio_rule", "description"],
    # section 55 (v12)
    "ForecastCategory": ["id", "value", "role", "consumes", "description"],
    "ConversionPolicy": ["id", "value", "rounding", "use_yield", "yield_items",
                         "gdpw_field", "split_rule", "publish_category",
                         "publish_site", "month_anchor", "description"],
    # section 60 (v13)
    "ProductGroup": ["id", "value", "description", "orders_count", "orders_consume",
                     "forecast_categories", "ceiling_categories", "onhand_types",
                     "fe_types", "wip_types", "sr_ignore_types", "planned_count",
                     "horizon_months"],
    # section 61.3 (v14): policy tables generated from the knob registry; the
    # engine reads only GlobalSetting.max_planned_orders so far
    "OrderPolicy": ["id", "value", "use_fixed_lead_time", "use_var_lead_time",
                    "order_generation_rule", "ptf_rule", "yield_usage", "minimum_usage",
                    "maximum_usage", "lot_size_last_order", "order_threshold_usage",
                    "kanban_bins", "kanban_bin_qty", "description"],
    "SupplyType": ["id", "value", "lead_time_rule", "processing_rule", "source",
                   "capacity_processing_rule", "description"],
    "SupplyStatus": ["id", "value", "reschedule_rule", "expedite_limit", "ignore_supply",
                     "split_late_supply", "allow_late_plan", "co_by_product_usage",
                     "available_date_limit", "incremental_split", "priority_source",
                     "description"],
    "SafetyStockPolicy": ["id", "value", "safety_stock_rule", "safety_stock_quantity_rule",
                          "safety_stock_date_rule", "demand_transformation_rule",
                          "ctp_hold_rule", "expiry_rule", "description"],
    "OrderPriority": ["id", "value", "constraint_allocation_rule", "two_date_planning_rule",
                      "planning_priority", "allocation_rule", "allocation_type",
                      "period_effective", "maintain_commitments", "schedule_priority",
                      "mls_allocation_rule", "description"],
    "GlobalSetting": ["id", "value", "max_planned_orders", "constraint_preplanning",
                      "pegging_max_level", "pegging_horizon_days",
                      "transaction_sequence_enabled", "multi_level_search_rule",
                      "mls_synchronization_rule", "mls_part_source_limit",
                      "time_unit_bucket_days", "constraint_iterations", "description"],
    # section 63 (v16): capacity and substitution type tables
    "ConstraintType": ["id", "value", "processing_rule", "bucket", "description"],
    "AlternatePartType": ["id", "value", "processing_rule", "description"],
    "SubstituteGroupType": ["id", "value", "processing_rule", "description"],
}

# section 23: the calculated tables and their columns, plus the fifth one
# section 27 adds (DependentDemand -- what an assembly hands down to its
# components, which the vendor spec also treats as engine output)
CALC_COLS = {
    "PlannedOrder": ["node", "part", "site", "qty", "receipt_date",
                     "release_date", "late_days", "peg", "ref"],
    "NodePlan": ["node", "bucket", "demand", "sched_receipt",
                 "planned_receipt", "projected"],
    "CASD": ["node", "product", "ed_part", "site", "month", "ceiling",
             "orders", "consumed", "remaining", "over", "in_casd"],
    "Shortage": ["node", "late_days", "orders"],
    "DependentDemand": ["node", "source_node", "date", "qty", "peg", "ref"],
    # section 63.1 (v16): the capacity pass's output
    "CapacityLoad": ["constraint", "site", "bucket", "available", "load", "utilization",
                     "overload"],
}

# Characters that exist only in the simplified set, used to catch Simplified
# Chinese slipping into UI text (project rule: Traditional / Taiwan usage).
# Every character here has a distinct traditional form, so a hit is never a
# false positive on legitimate 繁體 copy.
SIMPLIFIED = (
    "计划单数层统产规则时间设调节维护输结构应这为项态类别实际预测库订级总执"
    "资讯载储记忆体验证确认选择显变换转网络边图关闭开发处运营业务优补货仓线满"
)


# =============================================================================
# local helpers
# =============================================================================
CONTROL_HOMES = ("data.registry", "data.schema", "data.control")


def control_schema_home():
    """The module that actually defines CONTROL_SCHEMA, or None.

    Section 22 prints the constant but not its module, so probe the plausible
    homes instead of hard-coding one.
    """
    for mod_name in CONTROL_HOMES:
        try:
            mod = __import__(mod_name, fromlist=["CONTROL_SCHEMA"])
        except Exception:  # noqa: BLE001 - module may legitimately not exist
            continue
        cs = getattr(mod, "CONTROL_SCHEMA", None)
        if isinstance(cs, dict) and cs:
            return mod_name, {k: list(v) for k, v in cs.items()}
    return None, None


def control_schema():
    """CONTROL_SCHEMA if it exists, else the section 22 text.

    The fallback keeps the rest of this file pinned to what the contract says
    rather than to where the constant ended up; the one test that cares about
    it existing at all says so explicitly.
    """
    _, cs = control_schema_home()
    if cs:
        return cs
    return {k: list(v) for k, v in CONTROL_COLS.items()}


def tables():
    t = registry.TABLES
    assert isinstance(t, dict), (
        "registry.TABLES must be a dict of table -> metadata "
        "(CONTRACTS.md 21); got %r" % type(t))
    assert t, "registry.TABLES is empty"
    return t


def columns_of(name):
    """Declared columns of a table, from whichever schema owns it (or None)."""
    if name in SCHEMA:
        return list(SCHEMA[name])
    cs = control_schema()
    if name in cs:
        return list(cs[name])
    if name in CALC_COLS:
        return list(CALC_COLS[name])
    return None


def simplified_in(text):
    return sorted({ch for ch in str(text) if ch in SIMPLIFIED})


def has_cjk(text):
    return any("\u4e00" <= ch <= "\u9fff" for ch in str(text))


# =============================================================================
# the registry exists and covers the store
# =============================================================================
def test_registry_exposes_the_contract_surface():
    for attr in ("TABLES", "LAYERS"):
        assert hasattr(registry, attr), (
            "data/registry.py must define %s (CONTRACTS.md 21)" % attr)
    for fn in ("layer_of", "tables_in"):
        assert callable(getattr(registry, fn, None)), (
            "data/registry.py must define %s() (CONTRACTS.md 21)" % fn)


def test_every_schema_table_is_registered():
    """A table in the store with no registry entry cannot be browsed at all."""
    missing = sorted(set(SCHEMA) - set(tables()))
    assert not missing, (
        "these data/schema.py tables have no registry.TABLES entry, so "
        "/api/tables cannot describe them: %s" % missing)


def test_every_registered_input_table_exists_in_the_schema():
    """The reverse direction, for input only: calculated tables are *not*
    store tables (section 23), so the identity is one-way by design."""
    reg = tables()
    orphans = sorted(
        name for name, m in reg.items()
        if m.get("layer") == "input" and name not in SCHEMA)
    assert not orphans, (
        "registry marks these as layer 'input' but data/schema.py has no such "
        "table, so the browser would open an empty page: %s" % orphans)


def test_input_layer_is_exactly_the_section_26_tables():
    got = {name for name, m in tables().items() if m.get("layer") == "input"}
    assert got == INPUT_TABLES, (
        "section 26 names exactly these %d input tables; missing=%s "
        "unexpected=%s" % (len(INPUT_TABLES), sorted(INPUT_TABLES - got),
                           sorted(got - INPUT_TABLES)))


def test_calculated_tables_are_not_store_tables():
    """Section 23: materialised from PlanResult on demand, 不存進 Store."""
    stored = sorted(
        name for name, m in tables().items()
        if m.get("layer") == "calculated" and name in SCHEMA)
    assert not stored, (
        "these calculated tables are also declared in data/schema.py, which "
        "would allocate real columns for engine output: %s" % stored)


# =============================================================================
# every entry is complete and well typed
# =============================================================================
def test_every_entry_has_all_seven_metadata_keys():
    problems = []
    for name, m in sorted(tables().items()):
        if not isinstance(m, dict):
            problems.append("%s: metadata is %s, not a dict" % (name, type(m)))
            continue
        missing = [k for k in META_KEYS if k not in m]
        if missing:
            problems.append("%s: missing %s" % (name, missing))
    assert not problems, (
        "section 21 pins seven metadata keys %s:\n  %s"
        % (list(META_KEYS), "\n  ".join(problems)))


def test_metadata_values_have_the_right_types():
    problems = []
    for name, m in sorted(tables().items()):
        for key in ("zh", "desc", "source", "key"):
            val = m.get(key)
            if not isinstance(val, str) or not val.strip():
                problems.append("%s.%s must be a non-empty str, got %r"
                                % (name, key, val))
        for key in ("editable", "persisted"):
            val = m.get(key)
            # a truthy int would survive `if m["editable"]` and then serialise
            # as 1 in JSON; the API contract (section 24) says bool.
            if not isinstance(val, bool):
                problems.append("%s.%s must be a bool, got %r (%s)"
                                % (name, key, val, type(val).__name__))
    assert not problems, "\n  " + "\n  ".join(problems)


def test_layer_is_one_of_the_three():
    problems = []
    for name, m in sorted(tables().items()):
        layer = m.get("layer")
        if layer not in LAYERS:
            problems.append("%s.layer=%r" % (name, layer))
    assert not problems, (
        "layer must be one of %s (CONTRACTS.md 21): %s"
        % (list(LAYERS), problems))


def test_zh_names_are_chinese_and_unique():
    seen = {}
    problems = []
    for name, m in sorted(tables().items()):
        zh = str(m.get("zh", ""))
        if not has_cjk(zh):
            problems.append("%s.zh=%r carries no Chinese name" % (name, zh))
        if zh in seen:
            problems.append("%s.zh=%r collides with %s" % (name, zh, seen[zh]))
        seen[zh] = name
    assert not problems, (
        "the data browser lists tables by their Chinese name, so each one "
        "needs a distinct non-empty 中文名:\n  " + "\n  ".join(problems))


def test_no_simplified_characters_in_user_facing_text():
    problems = []
    for name, m in sorted(tables().items()):
        for key in ("zh", "desc", "source"):
            hits = simplified_in(m.get(key, ""))
            if hits:
                problems.append("%s.%s %r contains %s"
                                % (name, key, m.get(key), hits))
    for layer, info in sorted(getattr(registry, "LAYERS", {}).items()):
        if not isinstance(info, dict):
            continue
        for key, val in sorted(info.items()):
            hits = simplified_in(val) if isinstance(val, str) else []
            if hits:
                problems.append("LAYERS[%r].%s %r contains %s"
                                % (layer, key, val, hits))
    assert not problems, (
        "UI text must be 繁體中文（臺灣用語）:\n  " + "\n  ".join(problems))


# =============================================================================
# the layer invariants -- the reason the layering exists
# =============================================================================
@pytest.mark.parametrize("layer", LAYERS)
def test_layer_forces_editable_and_persisted(layer):
    want_edit, want_persist = LAYER_FLAGS[layer]
    problems = []
    for name, m in sorted(tables().items()):
        if m.get("layer") != layer:
            continue
        if m.get("editable") is not want_edit:
            problems.append("%s.editable=%r, layer %s requires %r"
                            % (name, m.get("editable"), layer, want_edit))
        if m.get("persisted") is not want_persist:
            problems.append("%s.persisted=%r, layer %s requires %r"
                            % (name, m.get("persisted"), layer, want_persist))
    assert not problems, (
        "section 21 ties the flags to the layer (input/calculated: 只放記憶體、"
        "不可改；control: 可調、常駐):\n  " + "\n  ".join(problems))


def test_only_control_tables_are_editable_or_persisted():
    """Said the other way round, so a stray editable table cannot hide behind
    a mislabelled layer: nothing outside the control layer may be written to
    through /api/table/{name}/cell, and nothing outside it is kept on disk."""
    control = {name for name, m in tables().items()
               if m.get("layer") == "control"}
    editable = {name for name, m in tables().items() if m.get("editable")}
    persisted = {name for name, m in tables().items() if m.get("persisted")}
    assert editable == control, (
        "editable tables must be exactly the control layer; editable-not-control"
        "=%s control-not-editable=%s"
        % (sorted(editable - control), sorted(control - editable)))
    assert persisted == control, (
        "persisted tables must be exactly the control layer; persisted-not-"
        "control=%s control-not-persisted=%s"
        % (sorted(persisted - control), sorted(control - persisted)))


@pytest.mark.parametrize("layer", LAYERS)
def test_source_matches_the_layer(layer):
    want = LAYER_SOURCE[layer]
    problems = []
    for name, m in sorted(tables().items()):
        if m.get("layer") != layer:
            continue
        src = str(m.get("source", ""))
        # 追加契約 v5 §28: an input table with no "spec" has no vendor Data Spec
        # table behind it -- it is one of our own (ProductToEDPart). Such a
        # table sits in the input layer because it is read-only and lives in
        # memory, but its provenance honestly is "維護在系統內", so for these
        # the layer no longer implies the provenance string. What the layer
        # does govern -- the two flags -- is asserted here as well, so the
        # exception cannot become a hiding place for an editable input table.
        if layer == "input" and m.get("spec") is None:
            if LAYER_SOURCE["control"] not in src:
                problems.append(
                    "%s has no spec table, so it is one of ours and its source "
                    "should say %r; got %r" % (name, LAYER_SOURCE["control"], src))
            if LAYER_SOURCE["input"] in src:
                problems.append("%s.source=%r claims to come from upstream, but "
                                "it has no spec table" % (name, src))
            if m.get("editable") or m.get("persisted"):
                problems.append(
                    "%s is in the input layer, so it must stay editable=False "
                    "persisted=False whatever its source says; got %r / %r"
                    % (name, m.get("editable"), m.get("persisted")))
            continue
        # a qualified source such as "上游系統（SAP）" is fine; a source that
        # claims the wrong provenance for its layer is not.
        if want not in src:
            problems.append("%s.source=%r, layer %s means %r"
                            % (name, src, layer, want))
        for other, other_src in LAYER_SOURCE.items():
            if other != layer and other_src in src:
                problems.append("%s.source=%r also claims the %s provenance %r"
                                % (name, src, other, other_src))
    assert not problems, "\n  " + "\n  ".join(problems)


def test_key_names_a_real_column():
    problems = []
    for name, m in sorted(tables().items()):
        cols = columns_of(name)
        key = m.get("key")
        if cols is None:
            problems.append("%s: no column list anywhere to check key=%r "
                            "against (not in SCHEMA / CONTROL_SCHEMA / "
                            "section 23)" % (name, key))
            continue
        if key not in cols:
            problems.append("%s.key=%r is not one of its columns %s"
                            % (name, key, cols))
        # section 1: the primary key column of a stored table is always "id"
        if m.get("layer") in ("input", "control") and key != "id":
            problems.append("%s is a stored table, so its key must be 'id' "
                            "(CONTRACTS.md 1), not %r" % (name, key))
    assert not problems, "\n  " + "\n  ".join(problems)


# =============================================================================
# layer_of / tables_in / the partition
# =============================================================================
def test_layer_of_agrees_with_tables():
    problems = []
    for name, m in sorted(tables().items()):
        got = registry.layer_of(name)
        if got != m.get("layer"):
            problems.append("layer_of(%r)=%r but TABLES says %r"
                            % (name, got, m.get("layer")))
    assert not problems, "\n  " + "\n  ".join(problems)


@pytest.mark.parametrize("layer", LAYERS)
def test_tables_in_agrees_with_tables(layer):
    got = registry.tables_in(layer)
    assert isinstance(got, list), (
        "tables_in() must return a list (CONTRACTS.md 21), got %r" % type(got))
    assert len(got) == len(set(got)), "tables_in(%r) repeats itself: %s" % (
        layer, got)
    want = sorted(name for name, m in tables().items()
                  if m.get("layer") == layer)
    assert sorted(got) == want, (
        "tables_in(%r)=%s but TABLES says %s" % (layer, sorted(got), want))
    assert got, "layer %r has no tables at all" % layer


def test_the_three_layers_partition_the_registry():
    reg = tables()
    buckets = {layer: set(registry.tables_in(layer)) for layer in LAYERS}
    union = set()
    for layer, names in buckets.items():
        overlap = union & names
        assert not overlap, (
            "%s overlaps an earlier layer: %s" % (layer, sorted(overlap)))
        union |= names
    assert union == set(reg), (
        "the three layers must partition registry.TABLES; unclassified=%s "
        "extra=%s" % (sorted(set(reg) - union), sorted(union - set(reg))))


# =============================================================================
# the control and calculated layers hold what sections 22-23 say they hold
# =============================================================================
def test_control_schema_is_defined_as_a_named_constant():
    """Section 22 names CONTROL_SCHEMA, and /api/control/save needs it to know
    which columns to write out, so it has to be a constant, not a literal
    buried in whoever creates the tables."""
    home, cs = control_schema_home()
    assert home is not None, (
        "CONTROL_SCHEMA (CONTRACTS.md 22) is not importable from any of %s"
        % list(CONTROL_HOMES))
    assert set(cs) == set(CONTROL_COLS), (
        "%s.CONTROL_SCHEMA must hold exactly %s; got %s"
        % (home, sorted(CONTROL_COLS), sorted(cs)))


def test_every_control_schema_table_is_registered_as_control():
    cs = control_schema()
    assert cs, "CONTROL_SCHEMA is empty (CONTRACTS.md 22)"
    reg = tables()
    problems = []
    for name in sorted(cs):
        if name not in reg:
            problems.append("%s is in CONTROL_SCHEMA but not in TABLES" % name)
        elif reg[name].get("layer") != "control":
            problems.append("%s is in CONTROL_SCHEMA but registered as layer %r"
                            % (name, reg[name].get("layer")))
    assert not problems, "\n  " + "\n  ".join(problems)


def test_control_layer_is_exactly_control_schema():
    cs = control_schema()
    got = {name for name, m in tables().items() if m.get("layer") == "control"}
    assert got == set(cs), (
        "the control layer and CONTROL_SCHEMA must be the same set; a control "
        "table with no schema has no columns to edit, and a schema table "
        "outside the layer never gets persisted; missing=%s extra=%s"
        % (sorted(set(cs) - got), sorted(got - set(cs))))


def test_control_schema_columns_match_the_contract():
    cs = control_schema()
    problems = []
    for name, want in sorted(CONTROL_COLS.items()):
        if name not in cs:
            problems.append("CONTROL_SCHEMA has no %r table" % name)
            continue
        missing = [c for c in want if c not in cs[name]]
        if missing:
            problems.append("%s is missing the section 22 columns %s (got %s)"
                            % (name, missing, cs[name]))
    assert not problems, "\n  " + "\n  ".join(problems)


@pytest.mark.parametrize("name", sorted(CALC_COLS))
def test_every_calculated_table_is_registered_as_calculated(name):
    reg = tables()
    assert name in reg, (
        "section 23 lists %s as a calculated table, but registry.TABLES has no "
        "entry, so /api/table/%s cannot resolve" % (name, name))
    assert reg[name].get("layer") == "calculated", (
        "%s is engine output and must be layer 'calculated', not %r"
        % (name, reg[name].get("layer")))


def test_calculated_layer_is_exactly_the_section_23_and_27_tables():
    got = {name for name, m in tables().items()
           if m.get("layer") == "calculated"}
    assert got == set(CALC_COLS), (
        "sections 23 and 27 list exactly these %d calculated tables; "
        "missing=%s extra=%s" % (len(CALC_COLS), sorted(set(CALC_COLS) - got),
                                 sorted(got - set(CALC_COLS))))


# =============================================================================
# LAYERS -- the Chinese name and blurb each layer shows in the browser
# =============================================================================
def test_layers_describes_the_three_layers():
    layers = registry.LAYERS
    assert isinstance(layers, dict), (
        "registry.LAYERS must be a dict (CONTRACTS.md 21), got %r"
        % type(layers))
    assert set(layers) == set(LAYERS) | {"derived"}, (   # section 67.6: + the derived layer
        "LAYERS must describe exactly %s; got %s"
        % (list(LAYERS), sorted(layers)))

    problems = []
    for layer in LAYERS:
        info = layers[layer]
        if not isinstance(info, dict):
            problems.append("LAYERS[%r] must be a dict, got %r"
                            % (layer, type(info)))
            continue
        # section 21 only pins the content ("各層的中文名與說明"), not the key
        # spelling, so accept the obvious ones.
        name = next((info[k] for k in ("zh", "name", "label")
                     if isinstance(info.get(k), str) and info[k].strip()), None)
        desc = next((info[k] for k in ("desc", "description", "note")
                     if isinstance(info.get(k), str) and info[k].strip()), None)
        if name is None or not has_cjk(name):
            problems.append("LAYERS[%r] has no Chinese name (zh/name/label): %r"
                            % (layer, info))
        if desc is None:
            problems.append("LAYERS[%r] has no 說明 (desc/description): %r"
                            % (layer, info))
    assert not problems, "\n  " + "\n  ".join(problems)


# =============================================================================
# section 64 (v17): the wave-3 tables join the pins above -- the Allotment
# input table, the two new decision tables (allocation, multi-level search),
# the MultiLevelSearchRule control table and the four calculated tables of
# promising, allocation and full-level pegging. Appended so the exact-set
# checks keep covering the whole registry.
# =============================================================================
INPUT_TABLES |= {"Allotment", "AllocationDecision", "MlsDecision"}
CONTROL_COLS["MultiLevelSearchRule"] = ["id", "value", "processing_rule", "synchronization_rule",
                                        "description"]
# section 69 (v19): BOP split policy per rule and the BOP site-type map
CONTROL_COLS["BopPolicy"] = ["id", "value", "split_level", "alt_rule", "alt_default", "description"]
CONTROL_COLS["SiteMap"] = ["id", "value", "site", "description"]
CALC_COLS["ATP"] = ["node", "date", "available", "consumed", "remaining"]
CALC_COLS["Allocation"] = ["node", "bucket", "demand_ref", "customer", "priority", "requested",
                           "allocated", "short"]
CALC_COLS["WhereUsedDemand"] = ["top_demand", "node", "supply_ref", "qty", "level"]
CALC_COLS["WhereUsedSupply"] = ["supply_ref", "node", "top_demand", "qty"]


# =============================================================================
# sections 74 / 75: the attribute rule table (ours: no Data Spec table behind
# it), its type control table, and the two calculated tables (attribute
# allotment, the MLS activity log) join the pins above
# =============================================================================
INPUT_TABLES |= {"AttributeMap"}
CONTROL_COLS["AttributeMapType"] = ["id", "value", "supply_selection", "forecast_consumption", "description"]
CALC_COLS["AttributeAllotment"] = ["node", "demand_ref", "attr", "supply_ref", "supply_kind", "date", "qty"]
CALC_COLS["MLSActivity"] = ["demand_ref", "level", "node", "action", "param", "late_days", "chosen"]


# =============================================================================
# section 78: the bottom-up availability pass (Maestro's CTP after netting) and
# the owner-filtered pegging tables join the pins above
# =============================================================================
CALC_COLS["CTPDemand"] = ["demand", "node", "part", "site", "due", "qty", "priority", "available_date",
                          "on_time_qty", "late_qty", "late_days", "gating_part", "gating_node",
                          "gating_reason", "gating_constraint"]
CALC_COLS["CTPPlannedOrder"] = ["ref", "node", "part", "site", "qty", "receipt_date", "available_date",
                                "on_time_qty", "late_days", "gating_node", "gating_reason", "gating_constraint"]
CALC_COLS["SupplyDemand"] = ["node", "supply_ref", "demand_ref", "qty", "available_date", "need_date"]
CALC_COLS["WhereConsumedForDemand"] = ["demand", "level", "node", "supply_ref", "kind", "qty", "need_date",
                                       "available_date", "late"]
CALC_COLS["LateSupply"] = ["demand", "level", "node", "supply_ref", "kind", "qty", "need_date",
                           "available_date"]
CALC_COLS["WhereConsumed"] = ["supply_ref", "node", "demand", "qty", "level", "need_date", "available_date"]
# section 79
CALC_COLS["RescheduleRecommendation"] = ["ref", "node", "part", "site", "rule", "qty", "due_date",
                                         "recommended_date", "resched_date"]
CALC_COLS["CTPCapacity"] = ["constraint", "bucket", "available", "used", "remaining"]
