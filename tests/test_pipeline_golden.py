# -*- coding: utf-8 -*-
"""Golden plan digests (CONTRACTS.md section 61.6).

The v14 refactor (pass pipeline, policy resolver, knob registry) promises zero
behaviour change: the full plan of every synthetic preset must come out
identical, planned order by planned order and event by event, to what the v13
code produced. This module pins that promise.

``tests/golden/v13_plan_digests.json`` was generated from the v13 code BEFORE
any engine file was touched (``python -m tests.test_pipeline_golden --write``)
and is committed. The test rebuilds each preset exactly the way the app loads
it (data.schema.create_tables -> data.synth.generate -> data.registry.seed_control
-> Scenario -> engine.mrp.plan; see app.State.load) and compares the digests.
data/control.json is deliberately NOT applied: it is an operator file, not part
of the engine's behaviour.

A failure here means the engine changed what it plans. If that change is
intended, regenerate the file with --write and say so in the commit.
"""
import hashlib
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

GOLDEN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "golden",
                      "v13_plan_digests.json")
PRESETS = ("small", "medium", "large")
SEED = 42


def build_base(preset, seed=SEED):
    """The base scenario of one preset, loaded the way app.State.load does
    (minus the operator's control.json overlay)."""
    from core.scenario import Scenario
    from core.store import Store
    from data.registry import seed_control
    from data.schema import create_tables
    from data.synth import generate

    store = Store()
    create_tables(store)
    generate(store, preset=preset, seed=seed)
    seed_control(store)
    return store, Scenario(store, name="Enterprise Data")


def _s(x):
    return "" if x is None else str(x)


def _q(x):
    return round(0.0 if x is None else float(x), 6)


def planned_rows(res):
    """Every planned order of the plan as the section 61.6 tuple, sorted."""
    out = []
    for node in res.nodes.values():
        for p in node.planned:
            out.append((_s(p.get("node")), _q(p.get("qty")), _s(p.get("receipt_date")),
                        _s(p.get("release_date")), int(p.get("late_days") or 0),
                        _s(p.get("peg"))))
    out.sort()
    return out


def event_rows(res):
    """Every event of every node (node, date, kind, qty, ref, peg), sorted."""
    out = []
    for name, node in res.nodes.items():
        for e in node.events:
            out.append((_s(name), _s(e.get("date")), _s(e.get("kind")), _q(e.get("qty")),
                        _s(e.get("ref")), _s(e.get("peg"))))
    out.sort()
    return out


def sha(rows):
    blob = json.dumps(rows, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def digests(preset):
    from engine.mrp import TODAY, plan

    _store, base = build_base(preset)
    res = plan(base, today=TODAY)
    planned = planned_rows(res)
    events = event_rows(res)
    return {
        "planned_sha256": sha(planned),
        "events_sha256": sha(events),
        "nodes": len(res.nodes),
        "planned": len(planned),
        "events": len(events),
        "late": sum(1 for p in planned if p[4] > 0),
    }


def load_golden():
    with open(GOLDEN, encoding="utf-8") as f:
        return json.load(f)


def write_golden(path=GOLDEN):
    out = {"today": None, "seed": SEED, "presets": {}}
    from engine.mrp import TODAY
    out["today"] = TODAY
    for preset in PRESETS:
        out["presets"][preset] = digests(preset)
        print(preset, out["presets"][preset])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1, sort_keys=True)
        f.write("\n")
    return out


# ------------------------------------------------------------------ the tests

def test_golden_file_exists_and_covers_every_preset():
    assert os.path.exists(GOLDEN), (
        "tests/golden/v13_plan_digests.json is missing; it must be generated from the "
        "v13 engine (python -m tests.test_pipeline_golden --write) and committed")
    g = load_golden()
    assert set(g["presets"]) == set(PRESETS)
    for preset in PRESETS:
        d = g["presets"][preset]
        assert len(d["planned_sha256"]) == 64 and len(d["events_sha256"]) == 64
        assert d["planned"] > 0 and d["events"] > d["planned"]


@pytest.mark.parametrize("preset", PRESETS)
def test_full_plan_matches_the_v13_digest(preset):
    from engine.mrp import TODAY

    g = load_golden()
    assert g["today"] == TODAY, "TODAY moved; the golden digests are dated"
    want = g["presets"][preset]
    got = digests(preset)
    assert got["nodes"] == want["nodes"], (preset, "node count", got, want)
    assert got["planned"] == want["planned"], (preset, "planned order count", got, want)
    assert got["events"] == want["events"], (preset, "event count", got, want)
    assert got["planned_sha256"] == want["planned_sha256"], (
        "%s: the planned orders differ from v13 (%d orders, %d late)"
        % (preset, got["planned"], got["late"]))
    assert got["events_sha256"] == want["events_sha256"], (
        "%s: the node events differ from v13" % preset)


if __name__ == "__main__":
    if "--write" in sys.argv:
        write_golden()
    else:
        for p in PRESETS:
            print(p, digests(p))
