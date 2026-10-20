"""Fill the base tables from DeltaSim's synthetic generator so both engines
plan the very same network (the comparison in docs/BENCH.md depends on it).

DeltaSim is imported from ``DBSIM_SIMENGINE`` (default: ../simengine); only its
``core.store.Store`` and ``data.synth.generate`` are used, in this process,
then every table the DB schema knows is bulk-inserted. The in-memory store is
dropped afterwards -- the database is the only copy."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from . import admin, db
from .schema import SCHEMA, SOURCE_NAME
from .scenario import ensure_base

SIMENGINE = Path(os.environ.get("DBSIM_SIMENGINE", str(Path(__file__).resolve().parent.parent.parent / "simengine")))


def _synth():
    if str(SIMENGINE) not in sys.path:
        # appended, not prepended: DeltaSim also has an ``app`` module and ours must win
        sys.path.append(str(SIMENGINE))
    os.environ.setdefault("DELTASIM_AUTOLOAD", "0")
    from core.store import Store  # noqa: E402
    from data import synth  # noqa: E402
    return Store, synth


def presets() -> dict:
    _, synth = _synth()
    return {k: v.get("label", k) for k, v in synth.PRESETS.items()}


def generate_rows(preset: str, seed: int = 42):
    """{table: [row dict]} for the tables in our schema, plus the generator's stats."""
    Store, synth = _synth()
    store = Store()
    stats = synth.generate(store, preset, seed=seed)
    out = {}
    for t, cols in SCHEMA.items():
        if t not in store.tables:
            out[t] = []
            continue
        tab = store.table(t)
        have = [(c, SOURCE_NAME.get(c, c)) for c in cols if SOURCE_NAME.get(c, c) in tab.colnames]
        out[t] = [{c: tab.cols[src][i] for c, src in have} for i in range(tab.n)]
    return out, stats


def load(preset: str, seed: int = 42, replace: bool = True) -> dict:
    """Replace the base data (and every scenario) with a fresh preset."""
    t0 = time.perf_counter()
    rows, stats = generate_rows(preset, seed)
    t1 = time.perf_counter()
    counts = {}
    with db.conn() as c:
        if replace:
            admin.truncate_all(c)
        for t, rs in rows.items():
            counts[t] = admin.bulk_insert(c, t, rs)
        ensure_base(c)
        admin.set_meta(c, "preset", preset)
        admin.set_meta(c, "seed", seed)
        admin.set_meta(c, "loaded_at", time.strftime("%Y-%m-%dT%H:%M:%S"))
        admin.set_meta(c, "generate_ms", round((t1 - t0) * 1000, 1))
        admin.set_meta(c, "insert_ms", round((time.perf_counter() - t1) * 1000, 1))
    return {"preset": preset, "counts": counts, "generate_ms": round((t1 - t0) * 1000, 1),
            "insert_ms": round((time.perf_counter() - t1) * 1000, 1), "rows": sum(counts.values())}
