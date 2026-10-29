# -*- coding: utf-8 -*-
"""Section 75 acceptance: multi-level search, phase 2.

Builds on the section 64.5 network of tests/test_wave3.py. TODAY 2026-10-08;
a demand of 100 due 11-01 on a part with lead 40 is late 16 (release clamped).
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ["DELTASIM_AUTOLOAD"] = "0"

from data import registry  # noqa: E402
from engine.calc_tables import materialize  # noqa: E402
from engine.incremental import IncrementalPlanner  # noqa: E402
from engine.mrp import TODAY, plan  # noqa: E402
from tests.test_wave3 import _mls_net, _mls_rows, build, cmp_cold, ctl, decisions, one, order, planned  # noqa: E402

F1 = "F1"


def src(store, sid, part, prio, lead, sec=0, pre=0, eff_in=None):
    store.table("PartSource").append({"id": sid, "PartName": part, "Site": F1, "SupplierId": sid,
                                      "SourceId": sid, "Type": "Buy", "Priority": prio, "FixedLeadTime": lead,
                                      "DockToStockLeadTime": 0, "MinimumQty": 0.0, "MultipleQty": 0.0, "Yield": 1.0,
                                      "OrderPolicy": "LotForLot", "MaximumQty": 0, "PlanningTimeFence": 0,
                                      "SecondaryPriority": sec, "MLSPreTargetSequence": pre,
                                      "EffectiveInDate": eff_in})


def searched(store, *names):
    t = store.table("Part")
    for n in names:
        t.set(t.idx_of(f"{n}@{F1}"), "MultiLevelSearchRule", "Search")


def three_source_net(H):
    """S (lead 40, late 16): PS-SB prio 2 / secondary 1 / lead 30 (late 6),
    PS-SA prio 2 / secondary 5 / lead 5 (on time), PS-SC prio 3 / lead 1."""
    store, base = build(H, parts=[one(H, "S", lead=40)])
    order(store, "D-S", "S", 100.0, "2026-11-01")
    src(store, "PS-SA", "S", 2, 5, sec=5)
    src(store, "PS-SB", "S", 2, 30, sec=1)
    src(store, "PS-SC", "S", 3, 1)
    searched(store, "S")
    registry.seed_control(store)
    ctl(base, "MultiLevelSearchRule", "Search", "processing_rule", "Use")
    return store, base


def test_alternate_sources_are_ranked_and_cut_at_the_source_limit(H):
    store, base = three_source_net(H)
    plan(base, today=TODAY)
    assert _mls_rows(base) == [("D-S", "S@F1", "alt_source", "PS-SA", 16, 0)], "SB tried first (6), SA wins (0)"
    ctl(base, "GlobalSetting", "default", "mls_part_source_limit", 1)
    plan(base, today=TODAY)
    assert _mls_rows(base) == [("D-S", "S@F1", "alt_source", "PS-SB", 16, 6)], "only the first-ranked source"
    t = store.table("PartSource")
    base.set("PartSource", base.idx_of("PartSource", "PS-SA"), "SecondaryPriority", 0)
    plan(base, today=TODAY)
    assert _mls_rows(base)[0][3] == "PS-SA", "SecondaryPriority breaks the Priority tie"
    base.set("PartSource", base.idx_of("PartSource", "PS-SA"), "MLSPreTargetSequence", 2)
    plan(base, today=TODAY)
    assert _mls_rows(base)[0][3] == "PS-SB", "MLSPreTargetSequence ranks before SecondaryPriority"
    assert t.n >= 4


def test_future_availability_ignore_lists_no_source(H):
    store, base = three_source_net(H)
    ctl(base, "MultiLevelSearchRule", "Search", "future_availability", "Ignore")
    res = plan(base, today=TODAY)
    assert _mls_rows(base) == [("D-S", "S@F1", "", "", 16, 16)]
    assert planned(res, "S@F1")[0][3] == 16


def test_source_effectivity_rule(H):
    store, base = three_source_net(H)
    base.set("PartSource", base.idx_of("PartSource", "PS-SA"), "EffectiveInDate", "2026-11-05")
    plan(base, today=TODAY)
    # DueDate: SA is not effective on 11-01 -> SB (6), then SC (0) wins
    assert _mls_rows(base) == [("D-S", "S@F1", "alt_source", "PS-SC", 16, 0)]
    ctl(base, "MultiLevelSearchRule", "Search", "source_effectivity_rule", "AvailableDate")
    plan(base, today=TODAY)
    assert _mls_rows(base) == [("D-S", "S@F1", "alt_source", "PS-SA", 16, 0)]


def two_level_net(H):
    """T (Make, lead 40, alt PS-T2 lead 30) <- C (lead 10, alt PS-C2 lead 1).
    Round 1 fixes T (16 -> 6 at T, C late 10); round 2 fixes C (10 -> 1)."""
    store, base = build(H, parts=[one(H, "T", typ="Make", lead=40), one(H, "C", lead=10)])
    store.table("BillOfMaterial").append({"id": "B-TC", "AssemblyName": "T", "AssemblySiteValue": F1,
                                          "ComponentName": "C", "ComponentSiteValue": F1, "QuantityPer": 1.0,
                                          "Scrap": 0.0, "Type": "Normal", "OptionRatio": 100.0})
    order(store, "D-T", "T", 100.0, "2026-11-01")
    src(store, "PS-T2", "T", 2, 30)
    src(store, "PS-C2", "C", 2, 1)
    searched(store, "T")
    registry.seed_control(store)
    ctl(base, "MultiLevelSearchRule", "Search", "processing_rule", "Use")
    return store, base


def _late(res, ref):
    return max(p["late_days"] for nr in res.nodes.values() for p in nr.planned if p.get("peg") == ref)


def test_depth_searches_the_next_bottleneck(H):
    store, base = two_level_net(H)
    res0 = plan(base, today=TODAY)
    rows = _mls_rows(base)
    assert rows == [("D-T", "T@F1", "alt_source", "PS-T2", 16, 10)] and _late(res0, "D-T") == 10
    ctl(base, "GlobalSetting", "default", "mls_depth", 2)
    res = plan(base, today=TODAY)
    # the round-1 row is kept (decisions are data); round 2 adds C's source
    assert _mls_rows(base) == [("D-T", "C@F1", "alt_source", "PS-C2", 10, 6),
                               ("D-T", "T@F1", "alt_source", "PS-T2", 16, 10)]
    assert {r["node"]: r["level"] for r in decisions(base, "MlsDecision")} == {"T@F1": 1, "C@F1": 2}
    assert _late(res, "D-T") == 6
    # a fresh scenario searched with depth 2 from the start agrees
    store2, base2 = two_level_net(H)
    ctl(base2, "GlobalSetting", "default", "mls_depth", 2)
    plan(base2, today=TODAY)
    assert _mls_rows(base2) == _mls_rows(base)


def test_partial_planning_gives_up_a_hopeless_demand(H):
    store, base = _mls_net(H)
    ctl(base, "MultiLevelSearchRule", "Search", "processing_rule", "Use")
    ctl(base, "DemandType", "Order", "planning_rule", "Partial")
    res = plan(base, today=TODAY)
    rows = _mls_rows(base)
    assert ("D-MLS3", "MLS3@F1", "unsatisfied", "", 16, 16) in rows
    assert not any(r[0] == "D-MLS3" and r[2] != "unsatisfied" for r in rows)
    assert res.nodes["MLS3@F1"].planned == [] and res.nodes["MLS3@F1"].unmet == 100.0
    assert [(e["kind"], e["qty"]) for e in res.nodes["MLS3@F1"].events] == [("unmet", 100.0)]
    # the demands the search could fix are kept
    assert ("D-MLS2", "MLS2@F1", "alt_source", "PS-MLS2B", 16, 0) in rows
    # a tolerance of 16 days keeps D-MLS3 (fresh scenario: decisions persist)
    store2, base2 = _mls_net(H)
    ctl(base2, "MultiLevelSearchRule", "Search", "processing_rule", "Use")
    ctl(base2, "DemandType", "Order", "planning_rule", "Partial")
    ctl(base2, "GlobalSetting", "default", "mls_lateness_tolerance", 16)
    res2 = plan(base2, today=TODAY)
    assert ("D-MLS3", "MLS3@F1", "", "", 16, 16) in _mls_rows(base2)
    assert planned(res2, "MLS3@F1")[0][3] == 16


def test_logging_rule_keeps_every_trial(H):
    store, base = three_source_net(H)
    ip = IncrementalPlanner(base, TODAY)
    ip.full()
    assert decisions(base, "MlsDecision")[0]["trials"] == ""
    store, base = three_source_net(H)
    ctl(base, "MultiLevelSearchRule", "Search", "logging_rule", "UnsatisfiedDemand")
    ip = IncrementalPlanner(base, TODAY)
    ip.full()
    row = decisions(base, "MlsDecision")[0]
    assert json.loads(row["trials"]) == [
        {"action": "alt_source", "late_days": 6, "node": "S@F1", "param": "PS-SB"},
        {"action": "alt_source", "late_days": 0, "node": "S@F1", "param": "PS-SA"},
        {"action": "alt_source", "late_days": 0, "node": "S@F1", "param": "PS-SC"}]
    out, total, cols = materialize(base, ip, "MLSActivity", limit=None)
    assert [(r[cols.index("param")], r[cols.index("late_days")], r[cols.index("chosen")]) for r in out] == [
        ("PS-SB", 6, "N"), ("PS-SA", 0, "Y"), ("PS-SC", 0, "N")]


def test_global_switch_overrides_the_part_rule(H):
    store, base = three_source_net(H)
    ctl(base, "GlobalSetting", "default", "multi_level_search_rule", "Ignore")
    plan(base, today=TODAY)
    assert _mls_rows(base) == []
    ctl(base, "GlobalSetting", "default", "multi_level_search_rule", "PerPart")
    ctl(base, "MultiLevelSearchRule", "Search", "processing_rule", "Ignore")
    plan(base, today=TODAY)
    assert _mls_rows(base) == []
    ctl(base, "GlobalSetting", "default", "multi_level_search_rule", "Use")
    plan(base, today=TODAY)
    assert _mls_rows(base) == [("D-S", "S@F1", "alt_source", "PS-SA", 16, 0)]


def test_phase_two_incremental_equals_cold(H):
    store, base = two_level_net(H)
    ctl(base, "GlobalSetting", "default", "mls_depth", 2)
    ip = IncrementalPlanner(base, TODAY)
    ip.full()
    cmp_cold(H, ip, base, "depth 2")
    ip.apply_change("IndependentDemand", base.idx_of("IndependentDemand", "D-T"), "Quantity", 150.0)
    cmp_cold(H, ip, base, "edit under depth 2")
    store, base = _mls_net(H)
    ctl(base, "MultiLevelSearchRule", "Search", "processing_rule", "Use")
    ctl(base, "DemandType", "Order", "planning_rule", "Partial")
    ip = IncrementalPlanner(base, TODAY)
    ip.full()
    cmp_cold(H, ip, base, "partial")


def test_legacy_control_file_does_not_switch_mls_off(tmp_path):
    """Before control format 2 the global column was a reference-only seed
    (Ignore); an old saved file must leave the live switch at PerPart."""
    import app as appmod
    from core.store import Store
    from data.schema import create_tables

    def load(blob):
        store = Store()
        create_tables(store)
        registry.seed_control(store)
        f = tmp_path / "control.json"
        f.write_text(json.dumps(blob), encoding="utf-8")
        appmod.apply_saved_control(store, f)
        t = store.table("GlobalSetting")
        return t.get(t.idx_of("default"), "multi_level_search_rule")

    row = {"id": "default", "value": "default", "multi_level_search_rule": "Ignore"}
    assert load({"tables": {"GlobalSetting": [row]}}) == "PerPart"
    assert load({"format": 2, "tables": {"GlobalSetting": [row]}}) == "Ignore"
    assert load({"tables": {"GlobalSetting": [dict(row, multi_level_search_rule="Use")]}}) == "Use"


def test_legacy_snapshot_does_not_switch_mls_off():
    """The same rule for a MariaDB snapshot restored by load_from_db."""
    import dbstore
    from core.store import Store
    from data.schema import create_tables

    store = Store()
    create_tables(store)
    registry.seed_control(store)
    t = store.table("GlobalSetting")
    t.set(t.idx_of("default"), "multi_level_search_rule", "Ignore")
    assert dbstore.migrate_controls(store, 2) == 0 and t.get(t.idx_of("default"), "multi_level_search_rule") == "Ignore"
    assert dbstore.migrate_controls(store, 1) == 1 and t.get(t.idx_of("default"), "multi_level_search_rule") == "PerPart"
