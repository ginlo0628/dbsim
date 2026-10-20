"""DbSim: DeltaSim's balance check with MariaDB as the only data layer.

No in-memory store, no planner cache: every request opens a connection, runs
SQL over the scenario's effective rows (base + the chain's delta rows) and
returns. Scenarios, their deltas and the data live in the database and survive
a restart; the Python process holds nothing but the web server.
"""
from __future__ import annotations

import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from dbsim import admin, balance, config, db, scenario, storage
from dbsim.schema import SCHEMA

ROOT = Path(__file__).resolve().parent
app = FastAPI(title="DbSim", version="0.1")


# ------------------------------------------------------------------ helpers
def _chain(c, sid):
    try:
        return scenario.chain_of(c, sid)
    except KeyError:
        raise HTTPException(404, f"unknown scenario {sid}") from None


def _meta(c):
    return {"preset": admin.get_meta(c, "preset"), "seed": admin.get_meta(c, "seed"),
            "loaded_at": admin.get_meta(c, "loaded_at"), "today": config.TODAY}


# ------------------------------------------------------------------- state
@app.get("/api/health")
def health():
    st = db.ping()
    if not st["ok"]:
        return {"ok": False, "db": st}
    with db.conn() as c:
        meta = _meta(c)
        counts = admin.counts(c)
    return {"ok": True, "db": st, "loaded": bool(meta["preset"]), **meta, "counts": counts}


@app.get("/api/presets")
def presets():
    from dbsim import loader
    return loader.presets()


class LoadIn(BaseModel):
    preset: str = "small"
    seed: int = 42


@app.post("/api/load")
def load(body: LoadIn):
    from dbsim import loader
    try:
        return loader.load(body.preset, body.seed)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@app.get("/api/tables")
def tables():
    with db.conn() as c:
        counts = admin.counts(c)
    return [{"name": t, "columns": cols, "rows": counts.get(t, 0)} for t, cols in SCHEMA.items()]


# --------------------------------------------------------------- scenarios
class ScenarioIn(BaseModel):
    name: str
    parent: str = scenario.BASE_SID
    owner: str = ""
    description: str | None = None


@app.get("/api/scenarios")
def scenarios():
    with db.conn() as c:
        rows = scenario.list_scenarios(c)
        for r in rows:
            d = scenario.delta_summary(c, r["sid"])
            r["delta_rows"], r["delta_cells"] = d["rows"], d["cells"]
    return rows


@app.post("/api/scenarios")
def create_scenario(body: ScenarioIn):
    with db.conn() as c:
        try:
            return scenario.create_scenario(c, body.name, body.parent, body.owner, body.description)
        except KeyError:
            raise HTTPException(404, f"unknown parent {body.parent}") from None


@app.delete("/api/scenarios/{sid}")
def delete_scenario(sid: str):
    with db.conn() as c:
        if scenario.get_scenario(c, sid) is None:
            raise HTTPException(404, f"unknown scenario {sid}")
        try:
            scenario.delete_scenario(c, sid)
        except ValueError:
            raise HTTPException(400, "the base cannot be deleted") from None
    return {"ok": True}


@app.get("/api/scenario/{sid}/delta")
def delta(sid: str, limit: int = 200):
    with db.conn() as c:
        _chain(c, sid)
        out = scenario.delta_summary(c, sid)
        out["rows_detail"] = scenario.delta_rows(c, sid, limit)
    return out


# -------------------------------------------------------------------- data
@app.get("/api/scenario/{sid}/table/{table}")
def table_rows(sid: str, table: str, limit: int = Query(100, le=2000), offset: int = 0, q: str = ""):
    if table not in SCHEMA:
        raise HTTPException(404, f"unknown table {table}")
    with db.conn() as c:
        chain = _chain(c, sid)
        where, params = "", ()
        if q:
            like = f"%{q}%"
            cands = [col for col in ("id", "Name", "PartName", "AssemblyName", "ComponentName", "SNP", "JDP", "CASDP")
                     if col in SCHEMA[table]]
            where = " OR ".join(f"v.`{col}` LIKE %s" for col in cands)
            params = tuple(like for _ in cands)
        t0 = time.perf_counter()
        rows = scenario.rows(c, table, chain, limit, offset, where, params)
        total = scenario.count(c, table, chain, where, params)
    return {"table": table, "columns": SCHEMA[table], "rows": scenario.serial_rows(rows), "total": total,
            "ms": scenario.now_ms(t0), "chain": chain}


class EditIn(BaseModel):
    table: str
    id: str
    col: str
    val: str | float | int | None = None


class InsertIn(BaseModel):
    table: str
    row: dict


class DeleteIn(BaseModel):
    table: str
    id: str


@app.post("/api/scenario/{sid}/edit")
def edit(sid: str, body: EditIn):
    with db.conn() as c:
        chain = _chain(c, sid)
        try:
            out = scenario.set_cell(c, sid, chain, body.table, body.id, body.col, body.val)
        except KeyError as e:
            raise HTTPException(404, f"not found: {e}") from None
        except ValueError as e:
            raise HTTPException(400, f"bad value: {e}") from None
        out["delta_summary"] = scenario.delta_summary(c, sid)
    return out


@app.post("/api/scenario/{sid}/insert")
def insert(sid: str, body: InsertIn):
    with db.conn() as c:
        chain = _chain(c, sid)
        try:
            return scenario.insert_row(c, sid, chain, body.table, body.row)
        except KeyError as e:
            raise HTTPException(404, f"not found: {e}") from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from None


@app.post("/api/scenario/{sid}/delete")
def delete_row(sid: str, body: DeleteIn):
    with db.conn() as c:
        chain = _chain(c, sid)
        try:
            scenario.delete_row(c, sid, chain, body.table, body.id)
        except KeyError as e:
            raise HTTPException(404, f"not found: {e}") from None
    return {"ok": True}


# ----------------------------------------------------------------- balance
@app.get("/api/scenario/{sid}/balance")
def api_balance(sid: str, level: str = "CASDP", months: int = Query(12, ge=1, le=36),
                start: str = "", q: str = "", only_short: bool = False, explain: bool = False):
    if level.upper() not in balance.LEVELS:
        raise HTTPException(400, "level must be SNP, JDP or CASDP")
    with db.conn() as c:
        chain = _chain(c, sid)
        if explain:
            return {"sql": balance.sql_for(level.upper(), chain), "chain": chain}
        t0 = time.perf_counter()
        out = balance.compute(c, chain, level, start or None, months, q, only_short, config.TODAY)
    out["ms"] = scenario.now_ms(t0)
    out["sid"], out["chain"] = sid, chain
    return out


# ----------------------------------------------------------------- storage
@app.get("/api/storage")
def api_storage():
    with db.conn() as c:
        t0 = time.perf_counter()
        out = storage.report(c)
        out["meta"] = _meta(c)
    out["ms"] = scenario.now_ms(t0)
    return out


@app.get("/api/bench")
def api_bench():
    """The last tools/bench.py run (DeltaSim in-memory vs this engine)."""
    import json
    with db.conn() as c:
        raw = admin.get_meta(c, "bench")
    return json.loads(raw) if raw else {}


# ---------------------------------------------------------------------- web
STATIC = ROOT / "static"
app.mount("/app/static", StaticFiles(directory=str(STATIC)), name="static")


@app.get("/")
def root():
    return RedirectResponse("/app")


@app.get("/app")
@app.get("/app/{rest:path}")
def spa(rest: str = ""):
    return FileResponse(str(STATIC / "index.html"))
