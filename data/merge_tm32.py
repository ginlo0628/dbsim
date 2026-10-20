"""Tie the TM32 BOM to the SNP spine (CONTRACTS.md section 69.8).

The Maestro export keeps two worlds in one Store: the SNP spine (CASDP ->
JDP -> SNP as Planning BOM rows, SNP -> SNP stage chains) and the TM32 BOM
(TM32 -> TM32 rows at the export's placeholder site). The only bridge is the
``SrcPartMappingToSNP`` table: which SNP each TM32 source part rolls up into.
``SNPtoJDPtoCASDP`` then says which JDP / CASDP the SNP belongs to.

``tiers()`` classifies every node, ``enrich()`` fills the section-69 columns
the export cannot (service stage from the SNP name, the L1 segment from the
``_`` suffix, EndPart for the roots of the TM32 sub-graph) so the structure
page can show the whole chain. Nothing here adds BOM rows: the SNP -> TM32
links stay a view (section 69.8 "View" mode) until a policy says otherwise.
"""
from __future__ import annotations

TIER_CASDP, TIER_JDP, TIER_SNP, TIER_TM32, TIER_BUY, TIER_OTHER = ("CASDP", "JDP", "SNP", "TM32",
                                                                      "Buy", "other")


def _col(store_or_sc, table, col):
    """Column values of a table from a Store or a Scenario."""
    if hasattr(store_or_sc, "rows") and hasattr(store_or_sc, "get") and not hasattr(store_or_sc, "table"):
        sc = store_or_sc
        if not sc.has_table(table):
            return []
        return [sc.get(table, i, col) for i in sc.rows(table)]
    t = store_or_sc.table(table) if table in store_or_sc.tables else None
    return list(t.cols[col]) if t is not None else []


class Tiers:
    """Lookups built from the two mapping tables and the Part table."""

    def __init__(self, src):
        self.src_to_snp = {}          # TM32 source part name -> SNP name
        self.snp_to_src = {}          # SNP name -> [TM32 source part names]
        for s, n in zip(_col(src, "SrcPartMappingToSNP", "SrcPartID"), _col(src, "SrcPartMappingToSNP", "SNPName")):
            if s and n:
                self.src_to_snp[s] = n
                self.snp_to_src.setdefault(n, []).append(s)
        self.snp_up = {}              # SNP -> {"jdp", "casdp", "tm6"}
        for tm6, snp, jdp, casdp in zip(_col(src, "SNPtoJDPtoCASDP", "TM6"), _col(src, "SNPtoJDPtoCASDP", "SNP"),
                                        _col(src, "SNPtoJDPtoCASDP", "JDP"), _col(src, "SNPtoJDPtoCASDP", "CASDP")):
            if snp:
                self.snp_up[snp] = {"jdp": jdp, "casdp": casdp, "tm6": tm6}
        self.snp_names = set(self.snp_to_src) | set(self.snp_up)
        self.tm32_names = set(self.src_to_snp) | set(x for x in _col(src, "TM32Bom", "new_src_part_id") if x)
        self.part_type = {}
        self.part_stage = {}
        for name, ptype, stage in zip(_col(src, "Part", "Name"), _col(src, "Part", "Type"), _col(src, "Part", "ServiceStage")):
            self.part_type.setdefault(name, ptype)
            if stage:
                self.part_stage.setdefault(name, stage)

    def tier(self, name):
        name = name or ""
        if name.startswith("CASDP-"):
            return TIER_CASDP
        if name.startswith("JDP-"):
            return TIER_JDP
        if name in self.snp_names:
            return TIER_SNP
        if name in self.tm32_names or name in self.part_stage:
            return TIER_BUY if self.part_type.get(name) == "Buy" else TIER_TM32
        if self.part_type.get(name) == "Buy":
            return TIER_BUY
        return TIER_OTHER

    def mapping(self, name):
        """{"snp", "jdp", "casdp", "tm6"} for a TM32 or SNP name, {} otherwise."""
        snp = self.src_to_snp.get(name) or (name if name in self.snp_names else None)
        if not snp:
            return {}
        up = self.snp_up.get(snp, {})
        return {"snp": snp, "jdp": up.get("jdp"), "casdp": up.get("casdp"), "tm6": up.get("tm6")}


STAGES = ("WF", "WF Bank", "BP", "BP Bank", "CP", "AS", "FT")


def stage_of_snp(snp_name):
    """``TMWE84-AS-00001`` -> ``AS``; ``TMLA65-BP Bank-00001`` -> ``BP Bank``;
    a buy-side SNP such as ``A341-SBT (Cust. Con)-...`` -> None (not a stage)."""
    parts = str(snp_name or "").split("-")
    if len(parts) < 3:
        return None
    stage = parts[1].strip()
    return stage if stage in STAGES else None


def enrich(store) -> dict:
    """Fill the section-69 Part columns the export leaves blank. Returns the
    counts of what was filled. Runs on the bare store at load time."""
    if "Part" not in store.tables:
        return {}
    tiers = Tiers(store)
    tp = store.table("Part")
    assemblies = set()
    if "BillOfMaterial" in store.tables:
        tb = store.table("BillOfMaterial")
        for i in range(tb.n):
            assemblies.add((tb.get(i, "ComponentName"), tb.get(i, "ComponentSiteValue")))
    filled = {"service_stage": 0, "bop_segment": 0, "end_part": 0}
    for i in range(tp.n):
        name = tp.get(i, "Name") or ""
        if tiers.tier(name) != TIER_TM32:
            continue
        if not tp.get(i, "ServiceStage"):
            stage = stage_of_snp(tiers.src_to_snp.get(name))
            if stage:
                tp.set(i, "ServiceStage", stage)
                filled["service_stage"] += 1
        if not tp.get(i, "BopSegment") and "_" in name:
            tp.set(i, "BopSegment", name.partition("_")[2])
            filled["bop_segment"] += 1
        if not tp.get(i, "EndPart"):
            stage = tp.get(i, "ServiceStage")
            if stage in ("AS", "FT") and (name, tp.get(i, "Site")) not in assemblies and "_" not in name:
                tp.set(i, "EndPart", "Y")
                filled["end_part"] += 1
    return filled
