# -*- coding: utf-8 -*-
"""Same data, two engines: DeltaSim (in-memory + delta, imported in-process
from ../simengine) against DbSim (MariaDB). Measures the steps the boss asked
about and stores the table in meta.bench for /api/bench.

Usage: python tools/bench.py [small|medium] [repeat]
The preset is (re)loaded into MariaDB first, so the DB holds exactly the rows
DeltaSim generates. Read-only towards DeltaSim's own data and server."""
from __future__ import annotations

import json
import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["DELTASIM_AUTOLOAD"] = "0"
os.environ.setdefault("DELTASIM_TODAY", "2026-10-08")

from dbsim import admin, balance, config, db, loader, scenario, storage  # noqa: E402
from dbsim.schema import BASE_SID  # noqa: E402

preset = sys.argv[1] if len(sys.argv) > 1 else "small"
repeat = int(sys.argv[2]) if len(sys.argv) > 2 else 5
MONTHS = 12


def med(fn, n=repeat):
    xs = []
    for _ in range(n):
        t0 = time.perf_counter()
        fn()
        xs.append((time.perf_counter() - t0) * 1000.0)
    return round(statistics.median(xs), 2)


rows = []


def row(step, ds, dbv, note=""):
    ratio = round(dbv / ds, 1) if ds and dbv is not None else None
    rows.append({"step": step, "deltasim": ds, "dbsim": dbv, "ratio": ratio, "note": note})


# ------------------------------------------------------------------ DbSim
rss0 = storage.process_rss() or 0
t0 = time.perf_counter()
info = loader.load(preset, 42)
db_load_ms = round((time.perf_counter() - t0) * 1000.0, 1)


def db_balance(chain, level="CASDP"):
    with db.conn() as c:
        return balance.compute(c, chain, level, months=MONTHS, today=config.TODAY)


with db.conn() as c:
    snp = db.one(c, "SELECT m.SNP FROM SNPtoJDPtoCASDP m JOIN IndependentDemand d ON d.PartName = m.SNP LIMIT 1")["SNP"]
    dem = db.one(c, "SELECT id, Quantity FROM IndependentDemand WHERE PartName=%s LIMIT 1", (snp,))
    s = scenario.create_scenario(c, "bench", BASE_SID, "bench")
    chain = scenario.chain_of(c, s["sid"])

db_bal_base = med(lambda: db_balance([BASE_SID]))
db_bal_snp = med(lambda: db_balance([BASE_SID], "SNP"))
db_branch = med(lambda: None)  # creating a scenario row is one INSERT; measured below


def db_create_and_drop():
    with db.conn() as c:
        x = scenario.create_scenario(c, "tmp", BASE_SID)
        scenario.delete_scenario(c, x["sid"])


db_branch = med(db_create_and_drop)


_dflip = [0]


def db_edit():
    _dflip[0] += 1
    with db.conn() as c:
        scenario.set_cell(c, s["sid"], chain, "IndependentDemand", dem["id"], "Quantity", float(dem["Quantity"]) + _dflip[0])


db_edit_ms = med(db_edit)
db_bal_branch = med(lambda: db_balance(chain))
with db.conn() as c:
    st = storage.report(c)
db_bytes = st["totals"]["base_bytes"] + st["totals"]["delta_bytes"]
py_rss = storage.process_rss() or 0

# --------------------------------------------------------------- DeltaSim
sys.path.insert(0, str(loader.SIMENGINE))
os.chdir(str(loader.SIMENGINE))          # DeltaSim reads data/*.json relative to its root
import app as DS  # noqa: E402

rss_a = storage.process_rss() or 0
t0 = time.perf_counter()
DS.ST.load(preset)
ip = DS.ST.planner(DS.ST.base.sid)
ip.result()
ds_load_ms = round((time.perf_counter() - t0) * 1000.0, 1)
rss_b = storage.process_rss() or 0
base = DS.ST.base
months = balance._months(config.TODAY[:7], MONTHS)


def ds_balance(sc, ip_, level="CASDP"):
    return DS._balance(sc, ip_, level, months)


ds_bal_base = med(lambda: ds_balance(base, ip))
ds_bal_snp = med(lambda: ds_balance(base, ip, "SNP"))


def ds_branch():
    b = base.branch("tmp")
    DS.ST.scenarios[b.sid] = b
    DS.ST.planners[b.sid] = DS.clone_planner(DS.ST.planner(base.sid), b) if hasattr(DS, "clone_planner") else DS.ST.planner(b.sid)
    DS.ST.scenarios.pop(b.sid, None)
    DS.ST.planners.pop(b.sid, None)


try:
    ds_branch_ms = med(ds_branch)
except Exception:  # noqa: BLE001
    ds_branch_ms = None

br = base.branch("bench")
DS.ST.scenarios[br.sid] = br
bip = DS.ST.planner(br.sid)
bip.result()
didx = br.idx_of("IndependentDemand", dem["id"])


_flip = [0]


def ds_edit():
    # the same call DeltaSim's /api/table/{name}/cell makes: overlay the cell
    # and replan the touched nodes incrementally (a changing value each time,
    # otherwise the engine rightly does nothing)
    _flip[0] += 1
    bip.apply_change("IndependentDemand", didx, "Quantity", float(dem["Quantity"]) + _flip[0])


ds_edit_ms = med(ds_edit)
ds_bal_branch = med(lambda: ds_balance(br, bip))

row("載入資料集", ds_load_ms, db_load_ms, "DeltaSim: 產生＋建索引＋全網規劃；DbSim: 產生＋INSERT 進 MariaDB")
row("開一個分支", ds_branch_ms, db_branch, "DeltaSim: 複製規劃器指標；DbSim: 一列 INSERT（含刪除）")
row("改一格需求 ＋ 讓結果就緒", ds_edit_ms, db_edit_ms, "DeltaSim: 覆寫一格＋增量重算受影響節點；DbSim: 一列 delta upsert（沒有重算，查詢時才算）")
row(f"Balance check CASDP {MONTHS} 個月（基準）", ds_bal_base, db_bal_base, "DeltaSim 從規劃結果彙總；DbSim 一條 SQL")
row(f"Balance check SNP {MONTHS} 個月（基準）", ds_bal_snp, db_bal_snp, "")
row(f"Balance check CASDP {MONTHS} 個月（分支）", ds_bal_branch, db_bal_branch, "DbSim 多了 delta 疊加的 UNION／NOT EXISTS")

out = {"preset": preset, "repeat": repeat, "when": time.strftime("%Y-%m-%d %H:%M"), "rows": rows,
       "memory": {"deltasim_bytes": max(rss_b - rss_a, 0), "dbsim_python_bytes": py_rss, "dbsim_db_bytes": db_bytes},
       "counts": info["counts"],
       "note": "DeltaSim 的 balance 含 MRP 計畫單與預測消耗；DbSim 只有訂單＋預測 vs 在途＋庫存，所以數字不同，比的是反應時間與佔用。"}
with db.conn() as c:
    scenario.delete_scenario(c, s["sid"])
    admin.set_meta(c, "bench", json.dumps(out, ensure_ascii=False))
print(json.dumps(out, ensure_ascii=False, indent=1))
