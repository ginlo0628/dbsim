# -*- coding: utf-8 -*-
"""Build data/knobs_catalog.json from the kinaxis_agent knob extraction.

CONTRACTS.md section 61.3 / 61.7: the catalog is the vendor's 633 mechanisms
reduced to name / family / kind / values, with ``our_knob`` naming the
registry knob that implements (or will implement) the mechanism. Only those
four fields are copied; the vendor prose (effect, purpose, page, examples)
stays in kinaxis_agent and never enters this repository.

Sources (read by absolute path, never copied here):
  <kinaxis_agent>/km/claims/algo_config_knobs.json   clusters -> algorithms -> knobs
                                                       (mechanism, kind)
  <kinaxis_agent>/km/claims/algo_knobs_vals.json     per mechanism, the value list

Family: the registry family of ``our_knob`` when the mechanism is mapped
(section 62 housekeeping), else the family of the vendor algorithm the
mechanism belongs to (ALGORITHM_FAMILY below). Mapping: a mechanism maps to
the registry knob whose ``maestro`` equals the mechanism name; when several
knobs claim the same name, the one whose own name equals it wins, else the
first registered.

    python tools/build_knobs_catalog.py [--source DIR] [--check]

--check rebuilds in memory and exits 1 when data/knobs_catalog.json differs.
"""
import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from data import knobs  # noqa: E402

DEFAULT_SOURCE = r"C:\Users\ginlo\kinaxis_agent\km\claims"
OUT = os.path.join(ROOT, "data", "knobs_catalog.json")
FIELDS = ["name", "family", "kind", "values", "our_knob"]

# vendor algorithm (algo_config_knobs.json items[].algorithm) -> registry family
ALGORITHM_FAMILY = {
    "Lead time calculations": "lead_time",
    "Material Requirements Planning (netting)": "netting",
    "Master Production Scheduling (MPS)": "mps_consumption",
    "Production Planning (production wheels)": "scheduling",
    "Campaign planning": "scheduling",
    "Two-date planning": "promising",
    "Capable-to-Promise (CTP)": "promising",
    "Full-level pegging (FLP)": "pegging",
    "Order priority": "priority_allocation",
    "Capacity Requirements Planning (CRP)": "capacity",
    "Kanban": "order_policy",
    "Constraint Analysis": "capacity",
    "Interchangeable parts": "substitution",
    "Global part substitution": "substitution",
    "BOM level part substitution": "substitution",
    "Alternate BOM": "substitution",
    "Co-products and by-products": "coproducts",
    "Material expiration": "expiry",
    "Model & Unit Effectivity": "effectivity",
    "Inventory pooling": "pooling",
    "Allotment overrides": "priority_allocation",
    "Inventory turns calculations": "global",
    "Statistical forecasting": "forecasting",
    "Consensus forecast": "forecasting",
    "Forecast disaggregation": "forecasting",
    "Event management": "forecasting",
    "Distribution planning": "sourcing",
    "Multi-site calculations": "sourcing",
    "Attribute-based planning": "pooling",
    "Feature BOMs": "effectivity",
    "Supply chain optimization (SPOE)": "optimization",
    "Algorithm overview, modifiers and compatibility (Ch.11)": "global",
    "Processing rules and control-table fields that gate record activity (read within Ch.50/51)": "netting",
}
# prefixes for the long algorithm titles that vary in punctuation
ALGORITHM_FAMILY_PREFIX = (
    ("Multi-level search", "mls"),
    ("MLS ", "mls"),
    ("MEIO", "optimization"),
    ("Global settings", "global"),
    ("Workbook parameters", "global"),
)


def family_of_algorithm(name):
    fam = ALGORITHM_FAMILY.get(name)
    if fam:
        return fam
    for prefix, f in ALGORITHM_FAMILY_PREFIX:
        if name.startswith(prefix):
            return f
    raise KeyError(f"no family for vendor algorithm {name!r}")


def knob_by_maestro():
    """maestro name -> our knob name (exact-name claimant first)."""
    out = {}
    for spec in knobs.KNOBS.values():
        m = spec.maestro
        if m is None:
            continue
        cur = out.get(m)
        if cur is None or (spec.name == m and cur != m):
            out[m] = spec.name
    return out


def build(source=DEFAULT_SOURCE):
    with open(os.path.join(source, "algo_config_knobs.json"), encoding="utf-8") as f:
        clusters = json.load(f)
    with open(os.path.join(source, "algo_knobs_vals.json"), encoding="utf-8") as f:
        vals = json.load(f)
    values_of = {}
    for v in vals:
        lst = [x["v"] for x in (v.get("vals") or []) if x.get("v")]
        values_of.setdefault(v["m"], lst)
    mapping = knob_by_maestro()
    entries = []
    for cluster in clusters:
        for algo in cluster["items"]:
            fam = family_of_algorithm(algo["algorithm"])
            for k in algo["knobs"]:
                name = k["mechanism"]
                ours = mapping.get(name)
                entries.append({
                    "name": name,
                    "family": knobs.KNOBS[ours].family if ours else fam,
                    "kind": k.get("kind") or "other",
                    "values": values_of.get(name) or None,
                    "our_knob": ours,
                })
    return {
        "source": "kinaxis_agent/km/claims/algo_config_knobs.json + algo_knobs_vals.json "
                  "(names, kinds and value lists only)",
        "fields": FIELDS,
        "count": len(entries),
        "mapped": sum(1 for e in entries if e["our_knob"]),
        "entries": entries,
    }


def dump(blob):
    return json.dumps(blob, ensure_ascii=False, indent=1) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--source", default=DEFAULT_SOURCE)
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args(argv)
    blob = build(args.source)
    text = dump(blob)
    if args.check:
        with open(OUT, encoding="utf-8") as f:
            same = f.read() == text
        print("up to date" if same else "STALE: run tools/build_knobs_catalog.py")
        return 0 if same else 1
    with open(OUT, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    print(f"wrote {OUT}: {blob['count']} entries, {blob['mapped']} mapped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
