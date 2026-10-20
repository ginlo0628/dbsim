"""BOP segment chains and the split-level expansion (CONTRACTS.md section 69.4).

A BOP rule (``BopRule``) owns ordered segments (``BopSegment``: Seq, L1..L3,
SiteType, Route). The PDM's TM32 BOM already carries the level-1 split as
``{stage part}_{L1 code}`` nodes; this module

  * ``chain()``      turns a rule's segments into the node suffixes of a given
                     level, exactly reproducing the PDM's L1 nodes at level 1;
  * ``expand()``     rewrites a loaded Store so the L1 nodes of one rule become
                     the finer level-2 / level-3 nodes (children move to the
                     first sub-node, the consumer attaches to the last one);
  * ``preview()``    is what the /bop/tree endpoint uses for ``split > 0``
                     without touching the data.

Nothing here reads a knob directly: the caller passes the level and the
preferred route, resolved from ``BopPolicy`` by whoever loads the data.
"""
from __future__ import annotations

import re

SRC_TYPE = "SRC"
_WS = re.compile(r"\s+")


def code(label) -> str:
    """Segment code: the BOP label with every whitespace run removed
    (``C4 Bump`` -> ``C4Bump``). Blank stays blank."""
    return _WS.sub("", str(label or "").strip())


def _seq(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def pick_route(candidates, alt_default=None):
    """The one segment of a seq the stage follows (section 69.4): the route
    named by ``alt_default`` when present, else ``All``, else the smallest
    route string. ``candidates`` are the segment dicts sharing a seq."""
    if not candidates:
        return None
    if alt_default:
        for s in candidates:
            if str(s.get("Route") or "") == str(alt_default):
                return s
    for s in candidates:
        if str(s.get("Route") or "").lower() in ("all", ""):
            return s
    return sorted(candidates, key=lambda s: str(s.get("Route") or ""))[0]


def primary_route(segments, alt_default=None):
    """The rule's segments reduced to one per seq, in seq order."""
    by_seq = {}
    for s in segments:
        by_seq.setdefault(_seq(s.get("Seq")), []).append(s)
    return [pick_route(c, alt_default) for _, c in sorted(by_seq.items())]


def suffix_codes(segment, level):
    """The code path of a segment at ``level``: Code1..Code{level} with
    adjacent repeats dropped (``RW/RW/RW`` -> ``["RW"]``, ``RW/RWAT/RWAT`` at
    level 2 -> ``["RW", "RWAT"]``)."""
    level = max(1, min(int(level or 1), 3))
    labels = [segment.get("Code1") or code(segment.get("L1")),
              segment.get("Code2") or code(segment.get("L2")),
              segment.get("Code3") or code(segment.get("L3"))][:level]
    out = []
    for lab in labels:
        lab = code(lab)
        if lab and (not out or out[-1] != lab):
            out.append(lab)
    return out


def chain(segments, level=1, alt_default=None):
    """[{"suffix", "codes", "l1", "site_type", "route", "seqs"}] upstream
    first. Adjacent segments with the same suffix merge into one node, which is
    how the PDM collapses ``RW, RW, CoW`` into ``_RW`` and ``_CoW``."""
    out = []
    for s in primary_route(segments, alt_default):
        if s is None:
            continue
        codes = suffix_codes(s, level)
        if not codes:
            continue
        suffix = "_" + "_".join(codes)
        if out and out[-1]["suffix"] == suffix:
            out[-1]["seqs"].append(_seq(s.get("Seq")))
            continue
        out.append({"suffix": suffix, "codes": codes, "l1": codes[0],
                    "site_type": s.get("SiteType"), "route": s.get("Route"),
                    "seqs": [_seq(s.get("Seq"))]})
    return out


def alternatives(segments):
    """Segments whose seq has more than one route, grouped by seq."""
    by_seq = {}
    for s in segments:
        by_seq.setdefault(_seq(s.get("Seq")), []).append(s)
    return {k: v for k, v in sorted(by_seq.items()) if len(v) > 1}


def split_name(name):
    """``X_RW`` -> (``X``, ``RW``); a name without ``_`` -> (name, "")."""
    base, sep, suf = str(name or "").partition("_")
    return (base, suf) if sep else (base, "")


def group_subnodes(nodes, l1_codes):
    """Map each L1 code (the PDM's suffix) to its sub-nodes in a chain built at
    a finer level. ``nodes`` is ``chain()`` output; a code missing from the
    chain maps to [] so the caller can fall back to the data as it is."""
    out = {c: [n for n in nodes if n["l1"] == c] for c in l1_codes}
    return out


# ---------------------------------------------------------------------------
# store rewrite
# ---------------------------------------------------------------------------
def _rows(store, table):
    t = store.table(table)
    return [{c: t.cols[c][i] for c in t.colnames} for i in range(t.n)]


def rule_segments(store, rule_id):
    return [r for r in _rows(store, "BopSegment") if r.get("Rule") == rule_id]


def expand(store, rule_id, level, alt_default=None, report=None):
    """Section 69.4: replace the L1 segment nodes of ``rule_id`` with the
    ``level`` chain. Returns the number of nodes created. ``level <= 1`` is a
    no-op. Runs on a bare Store at load time (before any Scenario exists)."""
    from data.registry import drop_rows

    level = int(level or 1)
    if level <= 1:
        return 0
    segs = rule_segments(store, rule_id)
    if not segs:
        return 0
    nodes = chain(segs, level, alt_default)
    l1_nodes = chain(segs, 1, alt_default)
    part_t, bom_t, src_t = store.table("Part"), store.table("BillOfMaterial"), store.table("PartSource")

    # the rule's L1 nodes grouped by (stage base name, site) = one chain each
    groups = {}
    for i in range(part_t.n):
        if part_t.get(i, "BopRule") != rule_id or not part_t.get(i, "BopSegment"):
            continue
        base, suf = split_name(part_t.get(i, "Name"))
        groups.setdefault((base, part_t.get(i, "Site")), {})[suf] = i
    if not groups:
        return 0

    created = 0
    drop_parts, drop_boms, drop_srcs = [], [], []
    bom_rows = _rows(store, "BillOfMaterial")
    src_rows = _rows(store, "PartSource")
    for (base, site), l1 in groups.items():
        codes_in_data = [n["l1"] for n in l1_nodes]
        if sorted(l1) != sorted(codes_in_data):
            # the PDM's L1 nodes do not match the csv's L1 chain: positional
            # fallback when the counts agree, otherwise leave this chain alone
            if len(l1) != len(codes_in_data):
                if report is not None:
                    report.skip("BopExpand", "l1_mismatch")
                continue
            order = sorted(l1, key=lambda s: -_seq_of_node(bom_rows, base, s, site))
            remap = dict(zip(order, codes_in_data))
            l1 = {remap[s]: idx for s, idx in l1.items()}
        subs = group_subnodes(nodes, list(l1))
        if any(not v for v in subs.values()):
            if report is not None:
                report.skip("BopExpand", "l1_mismatch")
            continue
        old_names = {f"{base}_{c}" for c in l1}
        template = {c: {col: part_t.get(idx, col) for col in part_t.colnames} for c, idx in l1.items()}
        new_names = set()
        for c, sub in subs.items():
            for n in sub:
                name = base + n["suffix"]
                new_names.add(name)
                if name in old_names:
                    continue                            # the L1 node itself survives unchanged
                row = dict(template[c])
                row.update({"id": f"{name}@{site}", "Name": name,
                            "BopSegment": "_".join(n["codes"])})
                part_t.append(row)
                created += 1
                for s in src_rows:
                    if s.get("PartName") == f"{base}_{c}" and s.get("Site") == site:
                        src_t.append({**s, "id": f"{s['id']}#{n['suffix']}", "PartName": name})
        # re-point the existing edges first (only rows that predate this
        # chain), then add the chain edges between adjacent sub-nodes
        first_of = {c: base + sub[0]["suffix"] for c, sub in subs.items()}
        last_node = base + nodes[-1]["suffix"]
        n_before = bom_t.n
        for bi in range(n_before):
            a, asite = bom_t.get(bi, "AssemblyName"), bom_t.get(bi, "AssemblySiteValue")
            comp, csite = bom_t.get(bi, "ComponentName"), bom_t.get(bi, "ComponentSiteValue")
            a_old = a in old_names and asite == site
            c_old = comp in old_names and csite == site
            if a_old and c_old:
                drop_boms.append(bi)                    # the old L1 chain edge
            elif a_old:
                bom_t.set(bi, "AssemblyName", first_of[split_name(a)[1]])
            elif c_old:
                bom_t.set(bi, "ComponentName", last_node)
        for up, down in zip(nodes, nodes[1:]):
            bom_t.append({"id": f"B:{base}{down['suffix']}<{base}{up['suffix']}@{site}",
                          "AssemblyName": base + down["suffix"], "AssemblySiteValue": site,
                          "ComponentName": base + up["suffix"], "ComponentSiteValue": site,
                          "QuantityPer": 1.0, "Scrap": None, "Type": SRC_TYPE})
        for c, idx in l1.items():
            if f"{base}_{c}" not in new_names:
                drop_parts.append(idx)
                for si in range(src_t.n):
                    if src_t.get(si, "PartName") == f"{base}_{c}" and src_t.get(si, "Site") == site:
                        drop_srcs.append(si)
    drop_rows(bom_t, sorted(set(drop_boms)))
    drop_rows(src_t, sorted(set(drop_srcs)))
    drop_rows(part_t, sorted(set(drop_parts)))
    return created


def _seq_of_node(bom_rows, base, suf, site):
    """Depth of an L1 node in its chain: how many old chain edges lead down
    from it (the consumer-side node has the most)."""
    name, depth = f"{base}_{suf}", 0
    seen = set()
    while name not in seen:
        seen.add(name)
        nxt = [r for r in bom_rows if r.get("AssemblyName") == name and r.get("AssemblySiteValue") == site
               and str(r.get("ComponentName") or "").startswith(base + "_")]
        if not nxt:
            break
        name, depth = nxt[0]["ComponentName"], depth + 1
    return depth


def preview(rule_segments_, l1_code, level, alt_default=None):
    """For the tree endpoint: the sub-nodes (upstream first) a data node with
    L1 code ``l1_code`` splits into at ``level``; [] when the chain does not
    know the code."""
    nodes = chain(rule_segments_, level, alt_default)
    return [n for n in nodes if n["l1"] == l1_code]
