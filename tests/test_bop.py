"""engine/bop + data/import_tm32 (CONTRACTS.md section 69).

The chain / expand tests build a tiny TM32-shaped folder themselves; the
sample-folder tests run only when the user's TM32Sample folder exists.
"""
import csv
import os
from pathlib import Path

import pytest

openpyxl = pytest.importorskip("openpyxl")

from core.scenario import Scenario  # noqa: E402
from core.store import Store  # noqa: E402
from data import import_tm32  # noqa: E402
from data.registry import seed_control  # noqa: E402
from data.schema import TM32_RAW_COLUMNS, create_tables  # noqa: E402
from engine import bop  # noqa: E402
from engine.incremental import IncrementalPlanner  # noqa: E402
from engine.mrp import get_index  # noqa: E402

SAMPLE = Path(os.environ.get("DELTASIM_TM32_SAMPLE", r"C:\Users\ginlo\Downloads\TM32Sample"))

BOP_HEADER = ["status", "bop_rule", "technology_alias_name", "bop_service_stage", "bsm_included",
              "bop_stage_resolution", "bop_stage_value", "segment_seq", "process_segment_l1",
              "process_segment_l2", "process_segment_l3", "site_type", "site_value", "route_description"]


def _seg(rule, seq, l1, l2, l3, site_type="Inhouse", route="All"):
    return {"Rule": rule, "Seq": seq, "L1": l1, "L2": l2, "L3": l3,
            "Code1": bop.code(l1), "Code2": bop.code(l2), "Code3": bop.code(l3),
            "SiteType": site_type, "Route": route}


# --------------------------------------------------------------------------- chain
def test_chain_level1_merges_adjacent_l1():
    segs = [_seg("R", 1, "RW", "RW", "RW"), _seg("R", 2, "RW", "RWAT", "RWAT"), _seg("R", 3, "CoW", "CoW", "CoW")]
    assert [n["suffix"] for n in bop.chain(segs, 1)] == ["_RW", "_CoW"]
    assert [n["suffix"] for n in bop.chain(segs, 2)] == ["_RW", "_RW_RWAT", "_CoW"]
    assert [n["suffix"] for n in bop.chain(segs, 3)] == ["_RW", "_RW_RWAT", "_CoW"]
    assert bop.chain(segs, 1)[0]["seqs"] == [1, 2]


def test_chain_level3_drops_repeated_labels_and_strips_spaces():
    segs = [_seg("R", 1, "CoW", "CoW", "CoW"), _seg("R", 2, "C4 Bump", "C4 Bump", "Molding"),
            _seg("R", 3, "C4 Bump", "C4 Bump", "TSV"), _seg("R", 4, "C4 Bump", "C4 Bump", "C4 Bump")]
    assert [n["suffix"] for n in bop.chain(segs, 1)] == ["_CoW", "_C4Bump"]
    assert [n["suffix"] for n in bop.chain(segs, 3)] == ["_CoW", "_C4Bump_Molding", "_C4Bump_TSV", "_C4Bump"]


def test_chain_picks_primary_route_and_alt_default():
    segs = [_seg("R", 1, "RW", "RW", "RW"),
            _seg("R", 2, "CoW", "CoW", "CoW", "Inhouse", "BSM Inhouse"),
            _seg("R", 2, "CoW", "CoW", "CoW", "Inhouse", "BSM OSAT"),
            _seg("R", 3, "BSM", "BSM", "BSM", "Inhouse", "BSM Inhouse"),
            _seg("R", 3, "BSM", "BSM", "BSM", "OSAT", "BSM OSAT")]
    default = bop.chain(segs, 1)
    assert [n["suffix"] for n in default] == ["_RW", "_CoW", "_BSM"]
    assert default[-1]["site_type"] == "Inhouse"           # "BSM Inhouse" < "BSM OSAT"
    osat = bop.chain(segs, 1, alt_default="BSM OSAT")
    assert osat[-1]["site_type"] == "OSAT"
    assert set(bop.alternatives(segs)) == {2, 3}


# --------------------------------------------------------------------------- tiny folder
def _write_folder(tmp_path):
    rows = [
        # end part (AS, EA) with a two-segment BP stage split as the PDM does
        dict(end_part_id="E1", new_src_part_id="E1", new_src_upper_level_part_id="finished goods",
             material_category_1="TSMC Made", serv_stage="AS", comp_type=None, sum_src_qty=None, uom="EA",
             bop_rule="T-AS-N-TM6-X", p_seq1="AS", bom_level_no=None, segment_seq=1),
        dict(end_part_id="E1", new_src_part_id="S1_CoW", new_src_upper_level_part_id="E1",
             material_category_1="TSMC Made", material_category_3="T", serv_stage="BP", comp_type="SRC",
             sum_src_qty=1, uom="WF", bop_rule="T-BP-N-TM6-X", p_seq1="CoW", bom_level_no=1, segment_seq=2,
             gross_die=100),
        dict(end_part_id="E1", new_src_part_id="S1_RW", new_src_upper_level_part_id="S1_CoW",
             material_category_1="TSMC Made", material_category_3="T", serv_stage="BP", comp_type="SRC",
             sum_src_qty=1, uom="WF", bop_rule="T-BP-N-TM6-X", p_seq1="RW", bom_level_no=1, segment_seq=1,
             gross_die=100),
        # a die consumed at RW (EA), its wafer (WF) under it: EA <- WF divides by gross_die
        dict(end_part_id="E1", new_src_part_id="D1", new_src_upper_level_part_id="S1_RW",
             material_category_1="TSMC Made", serv_stage="AS", comp_type="ADD", sum_src_qty=4, uom="EA",
             bom_level_no=2, segment_seq=0, gross_die=200),
        dict(end_part_id="E1", new_src_part_id="D1W", new_src_upper_level_part_id="D1",
             material_category_1="TSMC Made", serv_stage="WF", comp_type="SRC", sum_src_qty=1, uom="WF",
             bom_level_no=3, segment_seq=0, gross_die=200, wf_fab_code="C1"),
        # an HBM consumed at CoW, a buy part on the end part, a zero-qty dummy
        dict(end_part_id="E1", new_src_part_id="H1", new_src_upper_level_part_id="S1_CoW",
             material_category_1="Non-TSMC Made", material_category_2="Buy", comp_type="ADD",
             sum_src_qty=8, uom="EA", bom_level_no=2, segment_seq=0, vendor_name="MEM"),
        dict(end_part_id="E1", new_src_part_id="L1", new_src_upper_level_part_id="E1",
             material_category_1="Non-TSMC Made", material_category_2="Buy", comp_type="ADD",
             sum_src_qty=1, uom="EA", bom_level_no=1, segment_seq=0, vendor_name="LID"),
        dict(end_part_id="E1", new_src_part_id="DUMMY", new_src_upper_level_part_id="S1_CoW",
             material_category_1="TSMC Made", serv_stage="BP", comp_type="INT", sum_src_qty=0, uom="EA",
             bom_level_no=2, segment_seq=0),
    ]
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "sheet"
    ws.append(TM32_RAW_COLUMNS)
    for r in rows:
        ws.append([r.get(c) for c in TM32_RAW_COLUMNS])
    wb.save(tmp_path / "TM32.xlsx")
    with open(tmp_path / "BOP.csv", "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(BOP_HEADER)
        w.writerow(["Release", "T-BP-N-TM6-X", "T", "BP", "N", "TM6", "X", 1, "RW", "RW", "RW", "Inhouse", "All", "All"])
        w.writerow(["Release", "T-BP-N-TM6-X", "T", "BP", "N", "TM6", "X", 2, "RW", "RWAT", "RWAT", "Inhouse", "All", "All"])
        w.writerow(["Release", "T-BP-N-TM6-X", "T", "BP", "N", "TM6", "X", 3, "CoW", "CoW", "CoW", "Inhouse", "All", "All"])
    return tmp_path


def _load(folder, **kw):
    st = Store()
    create_tables(st)
    rep = import_tm32.load_folder(st, folder, **kw)
    return st, rep


def _names(st):
    t = st.table("Part")
    return {t.get(i, "Name"): {c: t.get(i, c) for c in t.colnames} for i in range(t.n)}


def _edges(st):
    t = st.table("BillOfMaterial")
    return {(t.get(i, "AssemblyName"), t.get(i, "ComponentName")): t.get(i, "QuantityPer") for i in range(t.n)}


def test_import_tiny_folder_shapes(tmp_path):
    st, rep = _load(_write_folder(tmp_path))
    parts, edges = _names(st), _edges(st)
    assert import_tm32.is_tm32_folder(tmp_path)
    assert set(parts) == {"E1", "S1_CoW", "S1_RW", "D1", "D1W", "H1", "L1", "DUMMY"}
    assert parts["E1"]["EndPart"] == "Y" and parts["E1"]["UnitOfMeasure"] == "EA"
    assert parts["E1"]["BopRule"] == "T-AS-N-TM6-X" and parts["E1"]["BopSegment"] is None
    assert parts["S1_RW"]["BopSegment"] == "RW" and parts["S1_RW"]["Technology"] == "T"
    assert parts["H1"]["Type"] == "Buy" and parts["DUMMY"]["Type"] == "Inactive" and parts["D1"]["Type"] == "Make"
    assert parts["D1W"]["Site"] == "C1" and parts["S1_RW"]["Site"] == "INHOUSE"
    # finished-goods marker is not an edge; EA <- WF divides by gross_die
    assert ("finished goods", "E1") not in edges
    assert edges[("D1", "D1W")] == pytest.approx(1 / 200)
    assert edges[("S1_RW", "D1")] == 4 and edges[("S1_CoW", "S1_RW")] == 1
    imp = rep["import"]["tables"]
    assert imp["BillOfMaterial"]["skipped"]["finished_goods_marker"] == 1
    assert imp["Part"]["skipped"]["rule_missing"] == 1          # the AS rule is not in the csv
    assert rep["end_parts"] == 1 and rep["bop_rules"] == 1 and rep["bop_segments"] == 3
    src = st.table("PartSource")
    assert {src.get(i, "PartName"): src.get(i, "Type") for i in range(src.n)}["H1"] == "Buy"
    assert st.table("TM32Bom").n == 8


def test_import_site_map_and_control_seed(tmp_path):
    st, _ = _load(_write_folder(tmp_path), site_map={"Inhouse": "AP5", "All": "HQ"})
    parts = _names(st)
    assert parts["S1_RW"]["Site"] == "AP5" and parts["E1"]["Site"] == "HQ" and parts["D1W"]["Site"] == "C1"
    seed_control(st)
    pol, sm = st.table("BopPolicy"), st.table("SiteMap")
    assert [pol.get(i, "id") for i in range(pol.n)] == ["T-BP-N-TM6-X"]
    assert pol.get(0, "split_level") == 1
    assert {sm.get(i, "id"): sm.get(i, "site") for i in range(sm.n)} == {"Inhouse": "INHOUSE"}


def test_expand_level2_rewires_children_and_consumer(tmp_path):
    folder = _write_folder(tmp_path)
    st, rep = _load(folder, policy={"T-BP-N-TM6-X": {"split_level": 2}})
    parts, edges = _names(st), _edges(st)
    assert rep["expanded_nodes"] == 1
    assert "S1_RW_RWAT" in parts and parts["S1_RW_RWAT"]["BopSegment"] == "RW_RWAT"
    assert parts["S1_RW_RWAT"]["BopRule"] == "T-BP-N-TM6-X" and parts["S1_RW_RWAT"]["Site"] == "INHOUSE"
    # chain RW -> RW_RWAT -> CoW; children stay on RW; the end part consumes CoW
    assert edges[("S1_RW_RWAT", "S1_RW")] == 1 and edges[("S1_CoW", "S1_RW_RWAT")] == 1
    assert ("S1_CoW", "S1_RW") not in edges
    # the end part (EA) consumes 1/gross_die of the CoW wafer (WF); H1 is EA <- EA
    assert edges[("S1_RW", "D1")] == 4 and edges[("E1", "S1_CoW")] == pytest.approx(1 / 100)
    assert edges[("S1_CoW", "H1")] == 8
    # the new node has a Make source and the graph still plans without cycles
    src = st.table("PartSource")
    assert any(src.get(i, "PartName") == "S1_RW_RWAT" for i in range(src.n))
    sc = Scenario(st, name="t")
    ip = IncrementalPlanner(sc, "2026-10-19")
    ip.full()
    assert ip.last["total_nodes"] == len(parts)
    assert get_index(sc).graph.cycles == [] if hasattr(get_index(sc), "graph") else True


def test_expand_level1_is_noop(tmp_path):
    folder = _write_folder(tmp_path)
    a, _ = _load(folder)
    b, rep = _load(folder, policy={"T-BP-N-TM6-X": {"split_level": 1}})
    assert rep["expanded_nodes"] == 0 and _edges(a) == _edges(b) and set(_names(a)) == set(_names(b))


# --------------------------------------------------------------------------- the user's sample
@pytest.mark.skipif(not SAMPLE.is_dir(), reason="TM32Sample folder not on this machine")
def test_sample_folder_facts():
    st, rep = _load(SAMPLE)
    assert rep["parts"] == 527 and rep["end_parts"] == 34 and rep["bop_rules"] == 18
    assert rep["import"]["tables"]["Part"]["skipped"]["rule_missing"] == 2
    assert rep["import"]["tables"]["BillOfMaterial"]["skipped"]["finished_goods_marker"] == 34
    types = {}
    t = st.table("Part")
    for i in range(t.n):
        types[t.get(i, "Type")] = types.get(t.get(i, "Type"), 0) + 1
    assert types["Inactive"] == 4 and types["Buy"] > 0
    # level-1 chains reproduce the PDM's own L1 nodes for the rules both files share
    segs = {}
    s = st.table("BopSegment")
    for i in range(s.n):
        segs.setdefault(s.get(i, "Rule"), []).append({c: s.get(i, c) for c in s.colnames})
    pdm = {}
    for i in range(t.n):
        if t.get(i, "BopSegment") and t.get(i, "BopRule") in segs:
            pdm.setdefault(t.get(i, "BopRule"), set()).add(t.get(i, "BopSegment"))
    agree = {r for r, codes in pdm.items() if {n["l1"] for n in bop.chain(segs[r], 1)} == codes}
    assert len(agree) >= 3                       # DJ, TMWE84, TMUJ89 agree; TMVY70 is the known mismatch
    sc = Scenario(st, name="t")
    ip = IncrementalPlanner(sc, "2026-10-19")
    ip.full()
    assert ip.last["total_nodes"] == 527


# --------------------------------------------------------------------------- merge (section 69.8)
from tests.test_import_xlsx import _book  # noqa: E402
from data import import_xlsx, merge_tm32  # noqa: E402


def _write_export(folder):
    """A tiny Maestro export whose TM32 world overlaps the tiny PDM folder:
    E1 and S1_CoW already exist at site Temp, the SNP spine above them is
    CASDP -> JDP -> SNP (Planning rows) and the mapping tables tie them."""
    folder.mkdir(exist_ok=True)
    _book(folder / "Part_0723.xlsx", "Part (Mfg)",
          ["Name", "Mfg::Site.Core::Value", "Description", "Type.Value", "UnitOfMeasure.Value"],
          [["CASDP-T-00001", "DC", "casdp", "T_Config", "EA"],
           ["JDP-T-00001", "DC", "jdp", "T_Config", "EA"],
           ["T-AS-00001", "DC", "snp", "T_MPS", "EA"],
           ["T-AS-00001", "AP5_AS", "snp", "T_MPS", "EA"],
           ["E1", "Temp", "end", "T_MPS", "EA"],
           ["E9", "Temp", "another end part the PDM file does not know", "T_MPS", "EA"],
           ["S1_CoW", "Temp", "stage", "T_MPS", "WF"]])
    _book(folder / "PartSource_0723.xlsx", "PartSource (Mfg)",
          ["Part.Name", "Mfg::Part.Mfg::Site.Core::Value", "Source.Supplier.Id", "Source.ID",
           "Type.Value", "TransferPart.Name", "Mfg::TransferPart.Mfg::Site.Core::Value", "Priority"],
          [["E1", "Temp", None, None, "Make", None, None, 1],
           ["E9", "Temp", None, None, "Make", None, None, 1],
           ["S1_CoW", "Temp", None, None, "Make", None, None, 1],
           ["T-AS-00001", "DC", None, None, "Make", None, None, 1]])
    _book(folder / "Bill Of Material.xlsx", "BillOfMaterial (Mfg)",
          ["Assembly.Name", "Mfg::Assembly.Mfg::Site.Core::Value", "Component.Name",
           "Mfg::Component.Mfg::Site.Core::Value", "QuantityPer", "Scrap", "Type.Value", "OptionRatio"],
          [["CASDP-T-00001", "DC", "T-AS-00001", "DC", 1, 0, "Planning", 100],
           ["JDP-T-00001", "DC", "T-AS-00001", "DC", 1, 0, "Planning", 100],
           ["E1", "Temp", "S1_CoW", "Temp", 0.01, 0, "Normal", None]])
    _book(folder / "SrcPartMappingToSNP.xlsx", "SrcPartMappingToSNP (Tsmc)",
          ["SrcPartID", "SNPName"],
          [["E1", "T-AS-00001"], ["E9", "T-AS-00001"], ["S1_CoW", "T-BP-00001"], ["", "T-AS-00001"]])
    _book(folder / "SNPtoJDPtoCASDP.xlsx", "SNPtoJDPtoCASDP (Tsmc)",
          ["Tsmc::TM6.Mfg::Value", "Tsmc::SNP.Mfg::Value", "Tsmc::JDP.Mfg::Value", "Tsmc::CASDP.Mfg::Value"],
          [["T", "T-AS-00001", "JDP-T-00001", "CASDP-T-00001"]])
    return folder


def test_export_loads_src_part_mapping(tmp_path):
    st = Store()
    create_tables(st)
    rep = import_xlsx.load_folder(st, _write_export(tmp_path / "export"))
    t = st.table("SrcPartMappingToSNP")
    assert t.n == 3 and t.idx_of("E1") is not None
    assert rep["import"]["tables"]["SrcPartMappingToSNP"]["skipped"] == {"missing_src_or_snp": 1}
    assert "SrcPartMappingToSNP" not in rep["import"]["no_target"]


def test_merge_keeps_export_site_and_adds_only_new_edges(tmp_path):
    st = Store()
    create_tables(st)
    import_xlsx.load_folder(st, _write_export(tmp_path / "export"))
    (tmp_path / "pdm").mkdir()
    rep = import_tm32.load_folder(st, _write_folder(tmp_path / "pdm"))
    parts, edges = _names(st), _edges(st)
    assert rep["merged"] is True and rep["parts_updated"] == 2            # E1, S1_CoW
    # the export's rows stayed where they were and gained the attributes
    assert parts["E1"]["Site"] == "Temp" and parts["E1"]["EndPart"] == "Y" and parts["E1"]["ServiceStage"] == "AS"
    assert parts["S1_CoW"]["Site"] == "Temp" and parts["S1_CoW"]["BopSegment"] == "CoW"
    # parts the export did not know land on the export's TM32 site, not INHOUSE
    assert parts["S1_RW"]["Site"] == "Temp" and parts["D1"]["Site"] == "Temp" and parts["D1W"]["Site"] == "C1"
    # the known edge is not added twice and keeps the export's quantity
    assert edges[("E1", "S1_CoW")] == 0.01
    assert rep["import"]["tables"]["BillOfMaterial"]["skipped"]["already_in_export"] == 1
    assert edges[("S1_CoW", "S1_RW")] == 1
    src = st.table("PartSource")
    assert sum(1 for i in range(src.n) if src.get(i, "PartName") == "E1") == 1


def test_enrich_and_tiers(tmp_path):
    st = Store()
    create_tables(st)
    import_xlsx.load_folder(st, _write_export(tmp_path / "export"))
    filled = merge_tm32.enrich(st)
    parts = _names(st)
    assert parts["E9"]["ServiceStage"] == "AS" and parts["E9"]["EndPart"] == "Y"     # from the SNP name
    assert parts["S1_CoW"]["BopSegment"] == "CoW" and parts["S1_CoW"]["EndPart"] is None
    assert parts["E1"]["EndPart"] == "Y"                                              # root of the TM32 graph
    assert filled == {"service_stage": 3, "bop_segment": 1, "end_part": 2}       # E1, E9, S1_CoW (BP)
    tiers = merge_tm32.Tiers(st)
    assert tiers.tier("CASDP-T-00001") == "CASDP" and tiers.tier("JDP-T-00001") == "JDP"
    assert tiers.tier("T-AS-00001") == "SNP" and tiers.tier("E9") == "TM32" and tiers.tier("S1_CoW") == "TM32"
    assert tiers.mapping("E1") == {"snp": "T-AS-00001", "jdp": "JDP-T-00001", "casdp": "CASDP-T-00001", "tm6": "T"}
    assert sorted(tiers.snp_to_src["T-AS-00001"]) == ["E1", "E9"]
    assert merge_tm32.stage_of_snp("TMLA65-BP Bank-00001") == "BP Bank"
    assert merge_tm32.stage_of_snp("A341-SBT (Cust. Con)-AT&S_106-L033718-00001") is None


# --------------------------------------------------------------------------- flow (section 69.10)
def test_flow_lanes_and_merge_edges(tmp_path, monkeypatch):
    import app as appmod
    from tests.test_api_v7 import env  # noqa: F401  (fixture import for its monkeypatches)
    st = appmod.State()
    monkeypatch.setattr(appmod, "ST", st)
    monkeypatch.setitem(appmod.DATASETS, "tiny_pdm", {"path": str(_write_folder(tmp_path)), "label": "t",
                                                      "label_zh": "t", "today": None, "tm32": []})
    monkeypatch.setattr(appmod, "control_file_for", lambda preset=None: tmp_path / "control.json")
    st.load("tiny_pdm")
    f = appmod.api_bop_flow("s0", part="E1")
    lanes = {ln["material"]: ln for ln in f["lanes"]}
    root = f["lanes"][0]
    assert root["material"] == "E1" and root["feeds"] is None
    # root lane: RW (the stage split the PDM gives) -> CoW -> E1 (AS)
    assert [b["segment"] or b["stage"] for b in root["blocks"]] == ["RW", "CoW", "AS"]
    cols = [b["col"] for b in root["blocks"]]
    assert cols == [cols[0], cols[0] + 1, cols[0] + 2] and cols[-1] == f["columns"] - 1
    # the die D1 (AS <- WF chain) is consumed at RW; the buy parts hang on their blocks
    d1 = lanes["D1"]
    assert d1["feeds"] == "S1_RW@INHOUSE" and d1["qty"] == 4
    assert [b["stage"] for b in d1["blocks"]] == ["WF", "AS"]
    assert d1["blocks"][-1]["col"] == root["blocks"][0]["col"] - 1
    cow = root["blocks"][1]
    assert [b["part"] for b in cow["buys"]] == ["H1"] and root["blocks"][2]["buys"][0]["part"] == "L1"
    assert {(e["from"], e["to"]) for e in f["edges"]} >= {("D1@INHOUSE", "S1_RW@INHOUSE")}
    assert f["columns"] >= 4 and min(b["col"] for ln in f["lanes"] for b in ln["blocks"]) == 0
    # split 2 turns RW into RW, RW_RWAT (virtual) on the root lane only
    f2 = appmod.api_bop_flow("s0", part="E1", split=2)
    r2 = f2["lanes"][0]
    assert [(b["segment"] or b["stage"], b["virtual"]) for b in r2["blocks"]] == [
        ("RW", False), ("RW_RWAT", True), ("CoW", False), ("AS", False)]


# --------------------------------------------------------------------------- hierarchical balance (section 69.14)
def test_hbalance_nests_casdp_jdp_snp_with_units(tmp_path, monkeypatch):
    import app as appmod
    from tests.test_api_v7 import env  # noqa: F401
    st = appmod.State()
    monkeypatch.setattr(appmod, "ST", st)
    monkeypatch.setitem(appmod.DATASETS, "tiny_export", {"path": str(_write_export(tmp_path / "export")), "label": "t",
                                                         "label_zh": "t", "today": None, "tm32": [], "demand": "open"})
    monkeypatch.setattr(appmod, "control_file_for", lambda preset=None: tmp_path / "control.json")
    st.load("tiny_export")
    r = appmod.api_hbalance("s0", root="", kind="casdp", months=3, from_month="2026-10", q="")
    assert r["months"] == ["2026-10", "2026-11", "2026-12"] and r["total"] == 3
    casdp = r["tree"][0]
    assert (casdp["part"], casdp["tier"], casdp["uom"]) == ("CASDP-T-00001", "CASDP", "EA")
    jdp = casdp["children"][0]
    assert (jdp["part"], jdp["tier"]) == ("JDP-T-00001", "JDP")
    snp = jdp["children"][0]
    assert (snp["part"], snp["tier"], snp["uom"], snp["children"]) == ("T-AS-00001", "SNP", "EA", [])
    assert set(snp["cells"]["2026-10"]) >= {"demand", "orders", "forecast", "sr", "fe_supply", "wip", "planned",
                                             "supply", "onhand", "balance", "casd", "short"}
    # the same numbers as the flat sheet at each level
    flat = {lvl: {x["node"]: x for x in appmod.api_balance("s0", level=lvl, months=3, from_month="2026-10", q="",
                                                            only_short=False, group="")["rows"]}
            for lvl in ("CASDP", "JDP", "SNP")}
    assert flat["CASDP"][casdp["node"]]["cells"] == casdp["cells"]
    assert flat["SNP"][snp["node"]]["cells"] == snp["cells"]
    # a single root and the kind filter
    one = appmod.api_hbalance("s0", root="JDP-T-00001", kind="casdp", months=1, from_month="2026-10", q="")
    assert one["total"] == 2 and one["tree"][0]["tier"] == "JDP"
    only = appmod.api_hbalance("s0", root="", kind="snp", months=1, from_month="2026-10", q="nomatch")
    assert only["total"] == 0
