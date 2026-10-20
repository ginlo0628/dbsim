"""Section 70: the plain data-set importer and the three simulation worlds
(shared component, shared resource, WIP cycle time by expedite class), run
through the live code paths exactly as tools/sim_scenarios.py seeds them."""
import sys
from pathlib import Path

import pytest

openpyxl = pytest.importorskip("openpyxl")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import sim_scenarios as sim  # noqa: E402
from tests.test_api_v7 import env  # noqa: E402,F401  (persist DB + fresh State for section 70.6)
from core.store import Store  # noqa: E402
from data import import_plain  # noqa: E402
from data.schema import create_tables  # noqa: E402


def _rows(A, sid, source, where=None):
    ws = {"kind": "table", "source": source, "limit": 500, "filter": {"q": "", "where": where or []}}
    r = A.worksheet_run(A.WsRunIn(sid=sid, worksheet=ws))
    return [dict(zip(r["columns"], row)) for row in r["rows"]]


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Load one generated world into a fresh app State (its own control file,
    DELTASIM_TODAY = the worlds' planning date) and return (app, name)."""
    import app as appmod
    from tests.test_api_v7 import env  # noqa: F401

    def load(name):
        folder, counts = sim.write_world(name, tmp_path / "ds", control_dir=tmp_path)
        st = appmod.State()
        monkeypatch.setattr(appmod, "ST", st)
        monkeypatch.setattr(appmod, "TODAY", sim.TODAY)
        monkeypatch.setitem(appmod.DATASETS, name, {"path": str(folder), "label": name, "label_zh": name,
                                                   "today": sim.TODAY, "tm32": [], "demand": "open"})
        monkeypatch.setattr(appmod, "control_file_for", lambda preset=None, n=name: tmp_path / f"control.{n}.json")
        st.load(name)
        return appmod, counts

    return load


def _branch(A, changes):
    base = A.ST.base
    child = base.branch("probe", owner="admin")
    A.ST.scenarios[child.sid] = child
    sc, ip = A.ST.sc(child.sid), A.ST.planner(child.sid)
    for table, key, col, value in changes:
        A._replay_change(sc, ip, table, sim._key(A, sc, table, key), col, value)
    return child.sid


# --------------------------------------------------------------------------- importer
def test_plain_folder_detection_and_load(tmp_path):
    folder, counts = sim.write_world("sim_wip_leadtime", tmp_path / "ds", control_dir=tmp_path)
    assert import_plain.is_plain_folder(folder)
    assert not import_plain.is_plain_folder(tmp_path)              # no workbook at all
    st = Store()
    create_tables(st)
    rep = import_plain.load_folder(st, folder)
    assert rep["source"] == "plain" and rep["parts"] == counts["Part"] == 4
    assert rep["supplies"] == 8 and rep["demands"] == 6
    tp = st.table("Part")
    assert tp.idx_of("PROD-X@AP1") is not None                    # blank id -> Name@Site
    sr = st.table("ScheduledReceipt")
    assert sr.get(0, "StartDate") == "2026-07-14" and sr.get(0, "DueDate") == "2026-07-24"   # dates -> ISO
    assert st.table("Site").n == 1 and st.table("Site").get(0, "Value") == "AP1"             # derived site
    assert rep["import"]["tables"]["ScheduledReceipt"]["loaded"] == 8


def test_plain_dataset_dispatch_and_control_file(world):
    A, counts = world("sim_share_resource")
    sc = A.ST.base
    assert A.ST.store.table("Constraint").n == 1
    # the world's control file seeded the base rules
    ct = {sc.get("ConstraintType", i, "id"): sc.get("ConstraintType", i, "processing_rule") for i in sc.rows("ConstraintType")}
    assert ct["KeyTool"] == "LoadOnly"
    pr = {sc.get("OrderPriority", i, "id"): sc.get("OrderPriority", i, "planning_priority") for i in sc.rows("OrderPriority")}
    assert (pr["P1"], pr["P2"], pr["P3"]) == (1, 2, 3)


# --------------------------------------------------------------------------- world 1
def test_shared_component_base_freezes_buy_and_sharing_splits_the_buckets(world):
    A, _ = world("sim_share_component")
    base = A.ST.base.sid
    # base: inside the 60-day fence no substrate can land; the buy is frozen to the fence
    po = [r for r in _rows(A, base, "PlannedOrder") if r["node"] == "SUBSTRATE-X@AP1"]
    assert po and all(r["receipt_date"] == "2026-09-21" for r in po) and max(r["late_days"] for r in po) == 52
    assert _rows(A, base, "Allocation") == []
    # FairShare: the 50 left in the week of 07-27 split 30 / 20 (150 : 100)
    fair = _branch(A, sim.SCENARIOS["sim_share_component"][0][2])
    al = {(r["bucket"], r["customer"]): r for r in _rows(A, fair, "Allocation")}
    assert al[("2026-07-27", "CUST-A")]["allocated"] == 30.0 and al[("2026-07-27", "CUST-B")]["allocated"] == 20.0
    assert al[("2026-08-03", "CUST-A")]["allocated"] == 120.0 and al[("2026-08-03", "CUST-B")]["allocated"] == 80.0
    # priority: B (P1) is served first, A takes what is left
    prio = _branch(A, sim.SCENARIOS["sim_share_component"][1][2])
    al = {(r["bucket"], r["customer"]): r for r in _rows(A, prio, "Allocation")}
    assert al[("2026-07-27", "CUST-B")]["allocated"] == 50.0 and al[("2026-07-27", "CUST-A")]["allocated"] == 0.0
    assert ("2026-08-03", "CUST-B") not in al                      # B got its 100 in full
    assert al[("2026-08-03", "CUST-A")]["allocated"] == 100.0
    # reserve: A's 100-a-month allotment is served first, the rest is shared
    res = _branch(A, sim.SCENARIOS["sim_share_component"][2][2])
    al = {(r["bucket"], r["customer"]): r for r in _rows(A, res, "Allocation")}
    assert al[("2026-07-27", "CUST-A")]["allocated"] == 50.0 and al[("2026-07-27", "CUST-B")]["allocated"] == 0.0
    assert round(al[("2026-08-03", "CUST-A")]["allocated"], 3) == 133.333
    assert round(al[("2026-08-03", "CUST-B")]["allocated"], 3) == 66.667
    # the base scenario is untouched
    assert _rows(A, base, "Allocation") == []


# --------------------------------------------------------------------------- world 2
def test_shared_resource_loadonly_then_constrained_defers_the_least_urgent(world):
    A, _ = world("sim_share_resource")
    base = A.ST.base.sid
    load = {r["bucket"]: r for r in _rows(A, base, "CapacityLoad")}
    assert load["2026-07-27"]["load"] == 460.0 and load["2026-07-27"]["available"] == 420.0
    assert load["2026-07-27"]["overload"] == 40.0 and load["2026-08-31"]["overload"] == 0.0
    assert _rows(A, base, "ConstraintDeferral") == [] and A._kpis(base)["late_orders"] == 0
    # Constrained: C (P3) is pushed into September, nothing is overloaded any more
    con = _branch(A, sim.SCENARIOS["sim_share_resource"][0][2])
    d = _rows(A, con, "ConstraintDeferral")
    assert len(d) == 5 and {r["node"] for r in d} == {"PROD-C@AP1"}
    assert all(r["to_bucket"] >= "2026-08-31" for r in d)
    assert all(r["overload"] == 0.0 for r in _rows(A, con, "CapacityLoad"))
    assert A._kpis(con)["late_orders"] == 5 and A._kpis(con)["top_late"][0]["node"] == "PROD-C@AP1"
    # more hours: 490 h a week holds August, no deferral
    more = _branch(A, sim.SCENARIOS["sim_share_resource"][1][2])
    assert _rows(A, more, "ConstraintDeferral") == [] and A._kpis(more)["late_orders"] == 0
    assert all(r["available"] == 490.0 for r in _rows(A, more, "CapacityLoad"))
    # C most urgent: the deferred product changes
    swap = _branch(A, sim.SCENARIOS["sim_share_resource"][2][2])
    assert {r["node"] for r in _rows(A, swap, "ConstraintDeferral")} == {"PROD-B@AP1"}


# --------------------------------------------------------------------------- world 3
def test_wip_cycle_time_by_expedite_class(world):
    A, _ = world("sim_wip_leadtime")
    base = A.ST.base.sid
    k0 = A._kpis(base)
    assert k0["late_orders"] == 2 and k0["max_late_days"] == 6
    # Override + factors: the hot / super hot lots land 3 / 5 days earlier
    a = _branch(A, sim.SCENARIOS["sim_wip_leadtime"][0][2])
    k1 = A._kpis(a)
    assert k1["late_orders"] == 1 and k1["max_late_days"] == 2
    sc = A.ST.sc(a)
    events = A.ST.planner(a).result().nodes["PROD-X@AP1"].events
    by_id = {sc.get("ScheduledReceipt", i, "id"): sc.get("ScheduledReceipt", i, "Id") for i in sc.rows("ScheduledReceipt")}
    dates = {by_id[e["ref"]]: e["date"] for e in events if e["kind"] == "receipt"}
    assert dates["WIP-L01"] == "2026-07-24"                       # normal: start + 10 (unchanged)
    assert dates["WIP-L03"] == "2026-07-25"                       # hot: 07-18 + 7
    assert dates["WIP-L05"] == "2026-07-26"                       # super hot: 07-21 + 5
    # expediting one more lot closes the last gap
    b = _branch(A, sim.SCENARIOS["sim_wip_leadtime"][1][2])
    assert A._kpis(b)["late_orders"] == 0
    # the base scenario still plans with the feed system's dates
    assert A._kpis(base)["late_orders"] == 2


# --------------------------------------------------------------------------- 70.6 seeds on load
def test_load_dataset_seeds_shipped_scenarios(tmp_path, monkeypatch, env):
    """A NEW generation of a sim data set gets its what-if scenarios (persisted,
    with change counts); a restore of the same preset does not duplicate them;
    switching to another data set archives them and seeds that set's own."""
    import app as appmod
    import persist
    from data.scenario_seeds import SEEDS

    for name in ("sim_wip_leadtime", "sim_share_component"):
        folder, _ = sim.write_world(name, tmp_path / "ds", control_dir=tmp_path)
        monkeypatch.setitem(appmod.DATASETS, name, {"path": str(folder), "label": name, "label_zh": name,
                                                   "today": sim.TODAY, "tm32": [], "demand": "open"})
    monkeypatch.setattr(appmod, "control_file_for",
                        lambda preset=None: tmp_path / f"control.{preset or appmod.ST.preset}.json")
    monkeypatch.setattr(appmod, "TODAY", sim.TODAY)
    monkeypatch.setattr(appmod, "ST", appmod.State())

    gen, restored = appmod.load_dataset("sim_wip_leadtime", by="admin")
    assert restored is None
    seeded = gen["seeded"]
    assert [s["name"] for s in seeded] == [s[0] for s in SEEDS["sim_wip_leadtime"]]
    assert [s["changes"] for s in seeded] == [len(s[2]) for s in SEEDS["sim_wip_leadtime"]]
    assert len(appmod.ST.scenarios) == 1 + len(seeded)
    lid = appmod.ST.load_id
    rows = {r["sid"]: r for r in persist.scenarios_of(lid)} if hasattr(persist, "scenarios_of") else {}
    if rows:
        assert all(rows[s["sid"]]["changes"] == s["changes"] for s in seeded)
    # the seeded what-if plans differently from the base (S3-b: no late orders)
    k_base, k_b = appmod._kpis(appmod.ST.base.sid), appmod._kpis(seeded[-1]["sid"])
    assert k_base["late_orders"] == 2 and k_b["late_orders"] == 0

    # same preset again -> restore, same generation, no duplicates
    gen2, restored2 = appmod.load_dataset("sim_wip_leadtime", by="admin")
    assert restored2 is not None and gen2["seeded"] == []
    assert appmod.ST.load_id == lid
    assert len(appmod.ST.scenarios) == 1 + len(seeded)
    assert appmod._kpis(seeded[-1]["sid"])["late_orders"] == 0

    # another data set -> new generation with its own seeds; the old ones are archived
    gen3, restored3 = appmod.load_dataset("sim_share_component", by="admin")
    assert restored3 is None and appmod.ST.load_id != lid
    assert [s["name"] for s in gen3["seeded"]] == [s[0] for s in SEEDS["sim_share_component"]]
    assert len(appmod.ST.scenarios) == 1 + len(SEEDS["sim_share_component"])
    old = persist.get_scenario(lid, seeded[0]["sid"])
    assert old is not None and old["status"] == "archived"


# --------------------------------------------------------------------------- 70.7 compare
def test_seed_keys_resolve_business_keys(world):
    """Section 70.8: seeds name rows by business keys (SR:/D:/PS:) that
    survive a re-import; plain row ids pass through; a miss raises."""
    A, _ = world("sim_share_resource")
    sc = A.ST.base
    ps = {(sc.get("PartSource", i, "PartName"), sc.get("PartSource", i, "Site"), sc.get("PartSource", i, "Type")):
          sc.get("PartSource", i, "id") for i in sc.rows("PartSource")}
    assert A._seed_key(sc, "PartSource", "PS:PROD-A@AP1:Make") == ps[("PROD-A", "AP1", "Make")]
    assert A._seed_key(sc, "PartSource", "PS:WAFER-A@AP1") == ps[("WAFER-A", "AP1", "Buy")]
    dem = {sc.get("IndependentDemand", i, "Id"): sc.get("IndependentDemand", i, "id")
           for i in sc.rows("IndependentDemand")}
    assert A._seed_key(sc, "IndependentDemand", "D:SO-A-001") == dem["SO-A-001"]
    assert A._seed_key(sc, "PartSource", ps[("PROD-A", "AP1", "Make")]) == ps[("PROD-A", "AP1", "Make")]
    assert A._seed_key(sc, "OrderPriority", "P1") == "P1"
    with pytest.raises(KeyError):
        A._seed_key(sc, "IndependentDemand", "D:nope")
    with pytest.raises(KeyError):
        A._seed_key(sc, "PartSource", "PS:PROD-A@NOWHERE")
    # every shipped seed is (name, description, [(table, key, col, value)...])
    from data.scenario_seeds import SEEDS
    for preset, items in SEEDS.items():
        for name, desc, changes in items:
            assert name and desc and changes, (preset, name)
            assert all(len(c) == 4 for c in changes), (preset, name)
    assert len(SEEDS["sample0723"]) == 5


def test_diff_compares_two_sibling_scenarios(world):
    """Scenario compare on the shared-resource world: S2-b (Constrained + Rate
    70) against S2-a (Constrained). Net cells list only the Rate cell, held by
    A; KPIs carry both sides and a - b; ConstraintDeferral rows exist only in
    B; PlannedOrder rows align by ref and the deferred ones differ in dates."""
    A, _ = world("sim_share_resource")
    changes = dict((s[0], s[2]) for s in sim.SCENARIOS["sim_share_resource"])
    s2a = _branch(A, changes["S2-a 受限規劃（Constrained）"])
    s2b = _branch(A, changes["S2-b 受限 ＋ 加班（60 → 70 h/日）"])

    d = A.diff(s2b, vs=s2a)
    assert d["a"] == s2b and d["b"] == s2a and d["truncated"] is False
    assert [(c["table"], c["key"], c["col"], c["a"], c["b"], c["side"]) for c in d["cells"]] == [
        ("ConstraintAvailable", "CAV00001", "Rate", 70.0, 60.0, "a")]
    assert d["kpis"]["a"]["late_orders"] == 0 and d["kpis"]["b"]["late_orders"] == 5
    assert d["kpis"]["delta"]["late_orders"] == -5 and d["late_delta"] == -5
    cd = d["decisions"]["ConstraintDeferral"]
    assert cd["key"] == ["id"] and cd["only_a"] == [] and len(cd["only_b"]) == 5 and cd["changed"] == []
    po = d["decisions"]["PlannedOrder"]
    assert po["key"] == ["ref"] and po["only_a"] == [] and po["only_b"] == []
    assert len(po["changed"]) == 5 and all("receipt_date" in c["cols"] for c in po["changed"])
    assert set(d["labels"]) >= {"ConstraintAvailable", "PlannedOrder", "Allocation", "ConstraintDeferral"}

    # the other direction flips the side and the sign
    r = A.diff(s2a, vs=s2b)
    assert r["cells"][0]["side"] == "b" and r["cells"][0]["a"] == 60.0 and r["kpis"]["delta"]["late_orders"] == 5
    assert len(r["decisions"]["ConstraintDeferral"]["only_a"]) == 5

    # both sides edited the same cell to different values -> "both"; identical edits vanish
    s2c = _branch(A, changes["S2-c 受限 ＋ C 改最急"])
    both = A.diff(s2c, vs=s2b)
    cells = {(c["table"], c["key"], c["col"]): c for c in both["cells"]}
    assert ("ConstraintType", "KeyTool", "processing_rule") not in cells       # Constrained on both sides
    assert cells[("OrderPriority", "P3", "planning_priority")]["side"] == "a"
    assert cells[("ConstraintAvailable", "CAV00001", "Rate")]["side"] == "b"
    # a scenario against itself is empty everywhere
    self_d = A.diff(s2b, vs=s2b)
    assert self_d["cells"] == [] and all(v == 0 or v is None for v in self_d["kpis"]["delta"].values())
    assert all(t["only_a"] == [] and t["only_b"] == [] and t["changed"] == [] for t in self_d["decisions"].values())
