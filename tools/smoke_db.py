# -*- coding: utf-8 -*-
"""DB-edition smoke: load a preset (snapshot to MariaDB), branch + edit, then
pretend a restart (fresh State) and restore from the database only. Verifies
the restored Store equals the generated one cell for cell, and that the
scenarios, their deltas and the planner summaries come back identical.
Usage: python tools/smoke_db.py [small|medium]   (uses dbconn.DATABASE)"""
import io
import json
import os
import sys
import time
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
os.environ["DELTASIM_AUTOLOAD"] = "0"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

import app as A  # noqa: E402
import dbconn  # noqa: E402
import dbstore  # noqa: E402
import persist  # noqa: E402

preset = sys.argv[1] if len(sys.argv) > 1 else "small"
print("database", dbconn.DATABASE)

t0 = time.perf_counter()
gen, restored = A.load_dataset(preset, restore=False, by="smoke")
print("load", preset, "ms", round((time.perf_counter() - t0) * 1000), "snapshot", gen.get("snapshot"),
      "seeded", [s["sid"] for s in gen.get("seeded", [])])
load_id = A.ST.load_id
store1 = A.ST.store
counts1 = store1.counts()

# a branch with one change through the live cell path
base = A.ST.base
child = base.branch("smoke what-if", owner="admin")
A.ST.scenarios[child.sid] = child
A.SCEN_META[child.sid] = A._meta_new(created_by="smoke")
A._register_scenario_row(child, A.SCEN_META[child.sid])
A._event(child.sid, "smoke", "branch", {"name": child.name, "owner": "admin", "parent": base.sid})
sc, ip = A.ST.sc(child.sid), A.ST.planner(child.sid)
i0 = next(iter(sc.rows("IndependentDemand")))
key = sc.get("IndependentDemand", i0, "id")
before = sc.get("IndependentDemand", i0, "Quantity")
stats = ip.apply_change("IndependentDemand", i0, "Quantity", float(before) + 7)
A._log_change(child.sid, "smoke", "IndependentDemand", key, "Quantity", before, float(before) + 7, stats.get("recomputed", 0))
sids1 = sorted(A.ST.scenarios)
summ1 = {sid: A.summary(sid) for sid in sids1}
delta1 = {sid: A.ST.scenarios[sid].delta_cells() for sid in sids1}
mirror1 = dbstore.delta_counts(load_id)
print("scenarios", sids1, "delta cells", delta1, "mirror", mirror1)

# ---- "restart": a fresh State, restore from MariaDB only
A.ST = A.State()
t0 = time.perf_counter()
gen2, restored2 = A.load_dataset(preset, restore=True, by="smoke")
print("restore ms", round((time.perf_counter() - t0) * 1000), "from_db", gen2.get("from_db"), "restored", restored2)
assert gen2.get("from_db"), "the restore did not come from the database snapshot"
store2 = A.ST.store
assert A.ST.load_id == load_id, (A.ST.load_id, load_id)

# cell-for-cell equality, types included
assert list(store1.tables) == list(store2.tables), "table order differs"
bad = 0
for name, t1 in store1.tables.items():
    t2 = store2.tables[name]
    assert t1.colnames == t2.colnames, name
    assert t1.n == t2.n, (name, t1.n, t2.n)
    for col in t1.colnames:
        a, b = t1.cols[col], t2.cols[col]
        for i in range(t1.n):
            x, y = a[i], b[i]
            if x != y or type(x) is not type(y):
                if isinstance(x, float) and isinstance(y, float) and x != x and y != y:
                    continue
                bad += 1
                if bad <= 5:
                    print("DIFF", name, i, col, repr(x), repr(y))
assert bad == 0, f"{bad} cells differ"
print("store round-trip exact:", sum(counts1.values()), "rows in", len(counts1), "tables")

sids2 = sorted(A.ST.scenarios)
assert sids1 == sids2, (sids1, sids2)
for sid in sids1:
    assert A.ST.scenarios[sid].delta_cells() == delta1[sid], (sid, delta1[sid], A.ST.scenarios[sid].delta_cells())
    s2 = A.summary(sid)
    if s2 != summ1[sid]:
        diff = {k: (summ1[sid].get(k), s2.get(k)) for k in set(summ1[sid]) | set(s2) if summ1[sid].get(k) != s2.get(k)}
        print("summary differs for", sid, json.dumps(diff, ensure_ascii=False, default=str)[:600])
        assert not {k for k in diff if k not in ("ms", "last_recompute", "elapsed_ms", "mem_kb")}, sid
mirror2 = dbstore.delta_counts(load_id)
assert mirror2 == mirror1, (mirror1, mirror2)
print("scenarios + deltas + plan summaries identical after restart; mirror", mirror2)
print("persist", persist.stats())
print("OK")
