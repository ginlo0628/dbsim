"""DeltaSim API server.

Holds one in-memory Store, a tree of Scenarios over it, and one warm
IncrementalPlanner per scenario. Branching a scenario clones the parent's plan
cache by reference, so a new what-if starts instantly and only pays for what it
changes.
"""
import json
import logging
import math
import os
import random
import re
import threading
import zlib
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from time import perf_counter
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel

import auth
import dbconn
import dbfs
import dbplan
import dbstore
import i18n
import master
import persist
import usertables as UT
from i18n import label as bilabel, msg
from core.graph import Graph
from core.scenario import Scenario
from core.store import Store
from data import derived as dvt
from data import import_plain, import_tm32, import_xlsx
from engine import bop
from data.datasets import (DATASETS, labels as dataset_labels, today_for as dataset_today, tm32_folders,
                           demand_rule as dataset_demand_rule)
from data import casd_place, merge_tm32, scenario_seeds
from data.schema import SCHEMA, create_tables
from data.synth import PRESETS, generate
from engine import charts
from engine.ctp import clone_planner, ctp
from engine.incremental import IncrementalPlanner
from engine.mrp import TODAY

ROOT = Path(__file__).parent
STATIC = ROOT / "static"

NUMERIC_COLS = {
    "FixedLeadTime", "DockToStockLeadTime", "Yield", "MinimumQty",
    "MultipleQty", "SafetyStock", "Quantity", "QuantityPer", "OptionRatio",
    "Scrap", "Priority", "GrossDiePerWafer", "AdjustedGrossDiePerWafer",
    "RequestedQty", "RequestedWafers", "AllocatedQty", "AllocatedWafers",
    "YieldValue", "UoMQuantity",
    # section 62.4 wave-1 input columns
    "BeforeForecastInterval", "AfterForecastInterval", "DemandTimeFence",
    "SafetyStockDays", "SafetyStockPercent", "SafetyLeadTime", "MaximumQty",
    "PlanningTimeFence", "LeadTime",
    # section 63 wave-2 input columns (ConstraintAvailable.Rate, SourceConstraint
    # factors, BillOfMaterial.Target): the engine reads a word here as 0
    "Rate", "ConstraintFactor", "FixedConstraintFactor", "Target",
}
# whole-number input columns that are not registry knobs: (table, column) -> (min, max)
INT_COLS = {
    ("SNPTimePhasedLeadTimeValue", "LeadTime"): (0, 3650),
    ("AlternatePart", "Sequence"): (0, 999),
}
_MONTH_RE = re.compile(r"\d{4}-(0[1-9]|1[0-2])")


def _month_ok(s):
    return bool(_MONTH_RE.fullmatch(str(s or "")))


def _months_from(start, n):
    y, m = int(start[:4]), int(start[5:7])
    out = []
    for i in range(n):
        carry, mm = divmod(m - 1 + i, 12)
        out.append(f"{y + carry:04d}-{mm + 1:02d}")
    return out

app = FastAPI(title="DeltaSim")

# Scenario metadata (§36), the per-scenario change log and the audit trail (§39)
# live in data/deltasim.db (§46, persist.py). SCEN_META is only a cache of the
# current generation's scenarios rows; the change log and audit are read from
# the DB. While a restore replays the event log nothing is written back.
SCEN_META = {}       # sid -> {description,status,created_at,updated_at,changes,created_by}
_REPLAY = {"on": False, "refreshed": False}
_REFRESH_LOCK = threading.RLock()     # §73: one master refresh / scenario update at a time
_PINS_CACHE = {}                      # §73: (load_id, v_from, v_to) -> master.pins_between(...)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _meta_new(created_by="", description=""):
    ts = _now()
    return {"description": description or "", "status": "active",
            "created_at": ts, "updated_at": ts, "changes": 0,
            "created_by": created_by or ""}


def _meta_from_row(row):
    return {"description": row.get("description") or "",
            "status": row.get("status") or "active",
            "created_at": row.get("created_at") or _now(),
            "updated_at": row.get("updated_at") or _now(),
            "changes": int(row.get("changes") or 0),
            "created_by": row.get("created_by") or ""}


def _reset_scenario_meta(base):
    SCEN_META.clear()
    SCEN_META[base.sid] = _meta_new(description=msg("scenario.base_description", _lang="en"))


def _db_on():
    """Writes go to the DB only outside a replay and once a generation exists."""
    return not _REPLAY["on"] and ST.load_id is not None


def _register_scenario_row(sc, meta):
    if not _db_on():
        return
    persist.upsert_scenario(ST.load_id, sc.sid, name=sc.name, owner=sc.owner,
                            parent=sc.parent.sid if sc.parent is not None else None,
                            description=meta["description"], status=meta["status"],
                            created_at=meta["created_at"], updated_at=meta["updated_at"],
                            changes=meta["changes"], created_by=meta["created_by"],
                            base_ver=getattr(sc, "base_ver", 0))


def _touch(sid):
    m = SCEN_META.get(sid)
    if m is None:
        return
    m["updated_at"] = _now()
    if _db_on():
        persist.touch_scenario(ST.load_id, sid, m["updated_at"])


def _audit(user, kind, detail, sid=None):
    if _REPLAY["on"]:
        return
    persist.add_audit(ST.load_id, user or "", kind, detail, sid)


def _event(sid, user, kind, payload):
    """One replayable event (§46); nothing is written while replaying."""
    if not _db_on():
        return None
    eid = persist.add_event(ST.load_id, user or "", sid, kind, payload)
    _mirror_delta(sid, kind)
    _record_plan(sid, kind, eid, payload)
    return eid


def _record_plan(sid, kind, eid=None, payload=None):
    """Route A (§72.3): the recompute this event caused becomes a plan_run
    (the touched nodes' results); a branch writes its marker run; a commit
    also records the parent's recompute."""
    try:
        sc, ip = ST.scenarios.get(sid), ST.planners.get(sid)
        if sc is None or ip is None or ip.res is None:
            return
        trig = kind
        if payload and payload.get("table"):
            trig = f"{kind} {payload.get('table')}.{payload.get('col')} @ {payload.get('key')}"
        if kind == "branch":
            dbplan.record(ST.load_id, sc, ip, mode="branch", trigger=trig, event_id=eid)
        elif kind == "discard":
            return
        else:
            dbplan.record(ST.load_id, sc, ip, trigger=trig, event_id=eid)
            if kind == "commit" and sc.parent is not None:
                pip = ST.planners.get(sc.parent.sid)
                if pip is not None and pip.res is not None:
                    dbplan.record(ST.load_id, sc.parent, pip, trigger=f"commit from {sid}", event_id=eid)
    except Exception as e:                          # noqa: BLE001 - history must never break a change
        _log.warning("plan run of %s skipped: %s", sid, e)


def _mirror_delta(sid, kind=None):
    """DB edition: after an event the scenario's overlay is re-synced to
    scenario_delta (a commit also moves cells into the parent)."""
    try:
        sc = ST.scenarios.get(sid)
        if sc is not None:
            dbstore.sync_delta(ST.load_id, sc)
            if kind == "commit" and sc.parent is not None:
                dbstore.sync_delta(ST.load_id, sc.parent)
        elif kind == "discard":
            dbstore.sync_delta(ST.load_id, _Gone(sid))
    except Exception as e:                          # noqa: BLE001 - the mirror must never break a change
        _log.warning("delta mirror of %s skipped: %s", sid, e)


class _Gone:
    """An empty overlay under a sid: wipes that sid's mirror rows."""
    overlay, added, deleted = {}, {}, {}

    def __init__(self, sid):
        self.sid = sid


def _log_change(sid, user, table, key, col, before, after, recomputed, kind="change", extra=None):
    """One successful cell change (or demand insert): event + changes counter.
    Failed changes never get here, so they leave no event."""
    m = SCEN_META.setdefault(sid, _meta_new())
    if _REPLAY["on"]:
        return
    ts = _now()
    payload = {"table": table, "key": key, "col": col, "before": before,
               "after": after, "recomputed": recomputed}
    if extra:
        payload.update(extra)
    _event(sid, user, kind, payload)
    m["changes"] += 1
    m["updated_at"] = ts
    if ST.load_id is not None:
        persist.bump_changes(ST.load_id, sid, 1, ts)


def _import_store(preset):
    """A fresh Store with the data set / preset imported and the control rows
    seeded: the import half of State.load, shared (§73) with the staging
    loader, which stages a data set without replacing the live base."""
    from data.registry import seed_control

    store = Store()
    create_tables(store)
    if preset in DATASETS:
        # a real data set: control rows are seeded from the values the data
        # uses, then the data set's OWN saved control file (section 69.2:
        # data/control.<name>.json) is overlaid; data/control.json belongs
        # to the synthetic presets (its ProductGroup list would drop the
        # real groups). A TM32 x BOP folder (section 69.3) reads SiteMap and
        # BopPolicy from that file before import, because they decide where
        # the nodes land and how far the segments split.
        path = DATASETS[preset]["path"]
        cfile = control_file_for(preset)
        saved = _saved_control_tables(cfile)
        site_map = {r["id"]: r.get("site") for r in saved.get("SiteMap", []) if r.get("site")}
        policy = {r["id"]: r for r in saved.get("BopPolicy", []) if r.get("id")}
        if import_tm32.is_tm32_folder(path):
            gen = import_tm32.load_folder(store, path, site_map=site_map, policy=policy)
        elif import_plain.is_plain_folder(path):
            # section 70.1: schema-named sheets (hand-made scenario worlds)
            gen = import_plain.load_folder(store, path)
        else:
            gen = import_xlsx.load_folder(store, path, demand_rule=dataset_demand_rule(preset))
        # section 69.8: TM32 x BOP folders registered with the data set are
        # merged on top (same part keeps its site, known edges are not
        # added twice), then the mapping tables fill stage / EndPart
        gen["tm32"] = []
        for folder in tm32_folders(preset):
            try:
                sub = import_tm32.load_folder(store, folder, site_map=site_map, policy=policy)
            except FileNotFoundError as e:
                _log.warning("tm32 folder %s skipped: %s", folder, e)
                continue
            gen["tm32"].append({k: sub[k] for k in ("folder", "parts", "boms", "parts_updated",
                                                    "end_parts", "bop_rules", "rules_missing", "import")})
        gen["enriched"] = merge_tm32.enrich(store)
        seed_control(store)
        gen["control_restored"] = apply_saved_control(store, cfile)
        gen["today_expected"] = dataset_today(preset) or gen.get("data_date")
        gen["today_engine"] = TODAY
    else:
        gen = generate(store, preset=preset)
        seed_control(store)                 # defaults reproduce prior behaviour
        gen["control_restored"] = apply_saved_control(store)
    return store, gen


class State:
    def __init__(self):
        self.store = None
        self.base = None
        self.scenarios = {}
        self.planners = {}
        self.preset = None
        self.load_ms = 0.0
        self.full_ms = 0.0
        self.counts = {}
        self.load_id = None          # the persist.loads generation we are in
        self.master_ver = 0          # §73: the master-data version the base reads

    @property
    def loaded(self):
        return self.base is not None

    def load(self, preset):
        t0 = perf_counter()
        self.store, gen = _import_store(preset)
        self.base = Scenario(self.store, name="Enterprise Data")
        self.scenarios = {self.base.sid: self.base}
        _reset_scenario_meta(self.base)
        self.load_ms = round((perf_counter() - t0) * 1000, 2)
        ip = IncrementalPlanner(self.base, TODAY)
        ip.full()
        self.planners = {self.base.sid: ip}
        self.preset = preset
        self.counts = self.store.counts()
        self.full_ms = ip.last["ms"]
        return gen

    def load_from_db(self, load_id, preset):
        """DB edition: rebuild the Store of a generation from its MariaDB
        snapshot (dbstore) instead of re-reading the export or regenerating
        the preset; everything after that is exactly load()."""
        t0 = perf_counter()
        self.store = dbstore.load_store(load_id)
        gen = dbstore.get_gen(load_id) or {}
        gen["from_db"] = True
        gen["columns_added"] = dbstore.reconcile_columns(self.store)   # schema newer than the snapshot
        try:
            fmt = int(dbstore.get_meta(load_id, "control_format", 1) or 1)
        except (TypeError, ValueError):
            fmt = 1
        gen["control_migrated"] = dbstore.migrate_controls(self.store, fmt)
        gen["db_counts"] = self.store.counts()
        self.base = Scenario(self.store, name="Enterprise Data")
        self.scenarios = {self.base.sid: self.base}
        _reset_scenario_meta(self.base)
        self.load_ms = round((perf_counter() - t0) * 1000, 2)
        ip = IncrementalPlanner(self.base, TODAY)
        ip.full()
        self.planners = {self.base.sid: ip}
        self.preset = preset
        self.counts = self.store.counts()
        self.full_ms = ip.last["ms"]
        return gen

    def sc(self, sid):
        s = self.scenarios.get(sid)
        if s is None:
            raise HTTPException(404, msg("scenario.not_found", sid=sid))
        return s

    def planner(self, sid):
        ip = self.planners.get(sid)
        if ip is None:
            ip = IncrementalPlanner(self.sc(sid), TODAY)
            ip.full()
            self.planners[sid] = ip
        return ip


ST = State()


def need_loaded():
    if not ST.loaded:
        raise HTTPException(409, msg("data.not_loaded"))


def scen_info(sc):
    """§36 scenario record: engine facts from Scenario.info() plus our metadata."""
    info = sc.info()
    m = SCEN_META.get(sc.sid)
    if m is None:
        m = SCEN_META[sc.sid] = _meta_new(created_by=sc.owner)
    for k in ("description", "status", "created_at", "updated_at", "changes"):
        info[k] = m[k]
    ip = ST.planners.get(sc.sid)
    info["last_recompute"] = ip.last if ip else None
    # §73: which master version the scenario reads, and how far behind it is
    info["base_ver"] = _effective_ver(sc)
    info["master_ver"] = ST.master_ver
    info["stale"] = _is_stale(sc)
    info["behind"] = _behind(sc)
    return info


# ----------------------------------------------------------------- auth (§35)

_OPEN_API = {"/api/health", "/api/login", "/api/logout"}
_ADMIN_POST = {"/api/load", "/api/benchmark", "/api/concurrent/demo", "/api/control/save"}
_ADMIN_PREFIX = ("/api/users", "/api/admin/", "/api/control/product-groups")


def _needs_admin(method, path):
    if path.startswith(_ADMIN_PREFIX):
        return True
    return method == "POST" and path in _ADMIN_POST


def _user_from_scope(scope):
    req = Request(scope)
    hdr = req.headers.get("authorization", "")
    token = hdr[7:].strip() if hdr.lower().startswith("bearer ") else ""
    if not token:
        token = req.cookies.get(auth.COOKIE, "")
    return auth.user_from_token(token) if token else None


class AuthMiddleware:
    """Every /api/* call except the open list needs a session; a few need admin.

    Pure ASGI so FileResponse / streaming below it are untouched. The user is
    parked in scope["state"], which is what request.state reads from, so an
    endpoint gets it back through user_of(request).
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        # §53: every message below answers in the caller's language
        i18n.set_lang(i18n.lang_from_header(Request(scope).headers.get("accept-language", "")))
        path = scope.get("path", "")
        if not path.startswith("/api/") or path in _OPEN_API:
            return await self.app(scope, receive, send)
        user = _user_from_scope(scope)
        if user is None:
            resp = JSONResponse({"detail": msg("auth.not_logged_in")}, status_code=401)
            return await resp(scope, receive, send)
        if _needs_admin(scope.get("method", "GET"), path) and user["role"] != "admin":
            resp = JSONResponse({"detail": msg("auth.admin_required")}, status_code=403)
            return await resp(scope, receive, send)
        scope.setdefault("state", {})["user"] = user
        await self.app(scope, receive, send)


app.add_middleware(AuthMiddleware)


def user_of(request):
    u = getattr(request.state, "user", None) if request is not None else None
    if u is None:
        raise HTTPException(401, msg("auth.not_logged_in"))
    return u


def is_admin(user):
    return (user or {}).get("role") == "admin"


def require_admin(request):
    u = user_of(request)
    if not is_admin(u):
        raise HTTPException(403, msg("auth.admin_required"))
    return u


def require_owner(request, sc):
    """The scenario's owner or an admin; anyone else is told whose it is and
    to branch (the message the UI shows next to its Branch button)."""
    u = user_of(request)
    if is_admin(u) or (sc.owner and sc.owner == u["username"]):
        return u
    raise HTTPException(403, msg("auth.owner_required"))


class LoginIn(BaseModel):
    username: str = ""
    password: str = ""


@app.post("/api/login")
def login(body: LoginIn):
    u = auth.verify(body.username.strip(), body.password)
    if u is None:
        raise HTTPException(401, msg("auth.bad_credentials"))
    token = auth.make_token(u["username"])
    resp = JSONResponse({"token": token, "user": auth.public(u)})
    resp.set_cookie(auth.COOKIE, token, max_age=auth.TOKEN_TTL, httponly=True,
                    samesite="lax", path="/")
    _audit(u["username"], "login", msg("audit.login", _lang="en", user=u["username"]))
    return resp


@app.post("/api/logout")
def logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.COOKIE, path="/")
    return resp


@app.get("/api/me")
def me(request: Request):
    return user_of(request)


class PasswordIn(BaseModel):
    old: str = ""
    new: str = ""


@app.post("/api/me/password")
def my_password(body: PasswordIn, request: Request):
    u = user_of(request)
    if auth.verify(u["username"], body.old) is None:
        raise HTTPException(400, msg("auth.old_password_wrong"))
    if not body.new:
        raise HTTPException(400, msg("auth.new_password_empty"))
    auth.set_password(u["username"], body.new)
    _audit(u["username"], "user", msg("audit.password_self", _lang="en", user=u["username"]))
    return {"ok": True}


_log = logging.getLogger("deltasim")


def coerce(col, value):
    if col in NUMERIC_COLS:
        try:
            return float(value)
        except (TypeError, ValueError):
            return value
    return value


def _finite(col, value):
    """``value`` as a finite float, else 400 (bools and NaN / inf included:
    the engine would read them as numbers they are not)."""
    if isinstance(value, bool):
        raise HTTPException(400, msg("value.not_number", col=col, value=repr(value)))
    try:
        f = float(value)
    except (TypeError, ValueError):
        raise HTTPException(400, msg("value.not_number", col=col, value=repr(value)))
    if f != f or f in (float("inf"), float("-inf")):
        raise HTTPException(400, msg("value.not_number", col=col, value=repr(value)))
    return f


def _whole_number(col, value, bounds):
    """``value`` as an int inside ``bounds`` = (lo, hi), else 400: a day count
    or a month count stored as 2.5, -5 or '30 days' would be read as 0 by the
    engine while the cell shows the junk."""
    f = _finite(col, value)
    lo, hi = bounds or (None, None)
    if f != int(f) or (lo is not None and not (lo <= f <= hi)):
        raise HTTPException(400, msg("knobs.out_of_range", col=col, lo=lo, hi=hi))
    return int(f)


def _input_knob(table, col):
    """The KnobSpec registered on input table ``table``, column ``col``, or None."""
    if not table:
        return None
    from data.knobs import CONTROL_TABLES, knobs_for_table

    if table in CONTROL_TABLES:
        return None
    return next((k for k in knobs_for_table(table) if k.column == col), None)


def validate_value(col, value, table=None):
    """Coerce and sanity-check a cell value BEFORE it reaches the overlay.

    A value the engine cannot digest (a non-ISO date, a non-numeric quantity)
    used to be written first and blow up in the replan afterwards, leaving the
    scenario poisoned. Numeric columns must parse as finite numbers; *Date
    columns must be empty or an ISO date and are normalised to YYYY-MM-DD.
    With ``table`` the column's knob registration (section 61.3) adds its
    kind: an int knob must be a whole number inside its (min, max), a number
    knob a finite number, an enum / yn knob one of its allowed values
    (case-insensitively); the whole-number columns of INT_COLS are checked
    the same way.
    """
    spec = _input_knob(table, col)
    if spec is not None and spec.kind == "int":
        return _whole_number(col, value, spec.values)
    if spec is not None and spec.kind == "number":
        return _finite(col, value)
    if spec is not None and spec.kind in ("enum", "yn"):
        v = _knob_value(table, col, value)
        allowed = spec.allowed()
        if v not in allowed:
            raise HTTPException(400, msg("data.enum_only", col=col, allowed=", ".join(allowed)))
        return v
    if (table, col) in INT_COLS:
        return _whole_number(col, value, INT_COLS[(table, col)])
    if col in NUMERIC_COLS:
        return _finite(col, value)
    if col.endswith("Date"):
        s = "" if value is None else str(value).strip()
        if not s:
            return None
        try:
            return date.fromisoformat(s).isoformat()
        except ValueError:
            raise HTTPException(400, msg("value.not_date", col=col, value=repr(value)))
    if col.endswith("Month"):                       # §55 AllocMonth / Month: YYYY-MM
        s = "" if value is None else str(value).strip()
        if not _month_ok(s):
            raise HTTPException(400, msg("value.not_month", col=col, value=repr(value)))
        return s
    return value


# --------------------------------------------------------------------- pages

def page(name):
    f = STATIC / name
    if not f.exists():
        return JSONResponse({"error": msg("page.not_generated", name=name)}, status_code=404)
    return FileResponse(f, headers={"Cache-Control": "no-store"})


@app.get("/")
def p_index():
    """The planner-facing app lives at /app/; the PoC overview moved to /overview."""
    return RedirectResponse(url="/app/", status_code=302)


@app.get("/overview")
@app.get("/legacy")
def p_overview():
    return page("index.html")


@app.get("/scenarios")
def p_scen():
    return page("scenarios.html")


@app.get("/ctp")
def p_ctp():
    return page("ctp.html")


@app.get("/bench")
def p_bench():
    return page("bench.html")


@app.get("/network")
def p_net():
    return page("network.html")


# ----------------------------------------------------------------------- api

_FAVICON = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
    '<text y=".9em" font-size="90">⚡</text></svg>'
)


@app.get("/static/{name}")
def static_file(name: str):
    """Serve the shared theme/shell assets. Same-origin only, no traversal."""
    if "/" in name or "\\" in name or name.startswith("."):
        raise HTTPException(404, "not found")
    f = STATIC / name
    if not f.exists() or f.suffix not in (".css", ".js"):
        raise HTTPException(404, msg("static.not_found", name=name))
    media = "text/css" if f.suffix == ".css" else "text/javascript"
    return FileResponse(f, media_type=media,
                        headers={"Cache-Control": "no-store"})


@app.get("/favicon.ico")
def favicon():
    from fastapi.responses import Response
    return Response(content=_FAVICON, media_type="image/svg+xml")


@app.get("/api/health")
def health():
    return {"ok": True, "loaded": ST.loaded, "preset": ST.preset}


@app.get("/api/state")
def state():
    scens = []
    if ST.loaded:
        for sc in ST.scenarios.values():
            scens.append(scen_info(sc))
    return {
        "today": TODAY,
        "loaded": ST.loaded,
        "preset": ST.preset,
        "presets": list(PRESETS),
        # real data sets (Maestro exports) are listed apart from the synthetic
        # presets so the golden tests' preset list stays what it is
        "datasets": list(DATASETS),
        "dataset_labels": dataset_labels(i18n.lang_of(None)),
        "dataset_today": {n: dataset_today(n) for n in DATASETS},
        "counts": ST.counts,
        "load_ms": ST.load_ms,
        "full_ms": ST.full_ms,
        "scenarios": scens,
        "base_mem_mb": round(ST.store.mem_bytes() / 1048576, 2) if ST.loaded else 0.0,
        "tables": list(SCHEMA),
        "master_ver": ST.master_ver,                      # §73
        "scenario_limit": master.scenario_limit(),
    }


@app.get("/api/admin/plan/runs")
def plan_runs(sid: str = "", limit: int = 200):
    """§72.3: the plan history of the generation (newest first)."""
    need_loaded()
    return {"load_id": ST.load_id, "runs": dbplan.runs(ST.load_id, sid or None, limit),
            "stats": dbplan.stats(ST.load_id)}


@app.get("/api/admin/plan/{sid}/orders")
def plan_orders(sid: str, at_run: int = 0, limit: int = 500, late_only: bool = False):
    """§72.3: the scenario's planned receipts as the database has them
    (current, or as of a run id)."""
    need_loaded()
    ST.sc(sid)
    return {"sid": sid, "at_run": at_run or None,
            "orders": dbplan.orders(ST.load_id, sid, at_run or None, limit, late_only)}


@app.get("/api/admin/plan/{sid}/node/{node}")
def plan_node(sid: str, node: str, at_run: int = 0):
    """§72.3: one node's planned receipts and events from the database."""
    need_loaded()
    ST.sc(sid)
    out = dbplan.node(ST.load_id, sid, node, at_run or None)
    if out is None:
        raise HTTPException(404, f"no plan rows for {node}")
    return out


@app.get("/api/admin/memory")
def memory_report():
    """Section 71: where the RAM goes -- one base data set, then only what each
    scenario changed (data delta, the nodes it replanned itself, its own
    pointer tables and caches). Admin only (engine facts live in the admin
    console); read-only; sizes are sampled estimates."""
    need_loaded()
    from core import memstat

    return memstat.report(ST.store, ST.scenarios, ST.planners, scen_info)


class LoadIn(BaseModel):
    preset: str = "medium"
    restore: Optional[bool] = None      # None: restore when the preset is the last one's


def _replay_change(sc, ip, table, key, col, value):
    """Re-apply one logged cell change through the live path. Input tables go
    through _apply_one (validation included); a control table (not in SCHEMA)
    is located by its registry key, as /api/table/{name}/cell does."""
    if table in SCHEMA:
        return _apply_one(sc, ip, table, key, col, value)
    if table == _GROUP_TABLE and col in _GROUP_ROW_OPS:
        return _group_replay(sc, key, col, value)      # §60.5 row insert / delete / example
    from data.registry import TABLES

    meta = TABLES.get(table)
    if meta is None or not sc.has_table(table):
        raise HTTPException(400, msg("data.unknown_table", table=table))
    keycol = meta["key"]
    idx = next((i for i in sc.rows(table) if str(sc.get(table, i, keycol)) == str(key)), None)
    if idx is None:
        raise HTTPException(404, msg("data.row_not_found", table=table, key_col=keycol, key=key))
    before = sc.get(table, idx, col)
    stats = ip.apply_change(table, idx, col, value)
    return before, sc.get(table, idx, col), stats


def _replay_event(ev, meta, skip):
    """One §46 event through the live code paths. Returns "scenario", "event"
    or None (skipped). Raises when the event cannot be re-applied."""
    sid, kind, p = ev["sid"], ev["kind"], ev.get("payload") or {}
    if sid in skip or kind == "discard":
        return None
    if kind == "branch":
        parent = ST.scenarios.get(p.get("parent") or ST.base.sid)
        if parent is None:
            raise KeyError(f"parent {p.get('parent')} missing")
        child = parent.branch(p.get("name") or sid, owner=p.get("owner") or "", sid=sid)
        ST.scenarios[sid] = child
        mrow = meta.get(sid) or {}
        child.base_ver = int(p["base_ver"]) if p.get("base_ver") is not None else int(mrow.get("base_ver") or 0)
        pp = ST.planners.get(parent.sid)
        if pp is not None and pp.res is not None:
            ST.planners[sid] = clone_planner(pp, child)
        row = meta.get(sid)
        SCEN_META[sid] = _meta_from_row(row) if row else             _meta_new(created_by=p.get("owner"), description=p.get("description"))
        return "scenario"
    if kind == "change":
        ip = ST.planner(sid)
        _replay_change(ST.sc(sid), ip, p["table"], p["key"], p["col"], p["after"])
        _propagate_down(ST.sc(sid), ip.last_recomputed)          # section 79.5
    elif kind == "rows":
        sc, ip = ST.sc(sid), ST.planner(sid)
        _insert_rows(sc, ip, [(x["table"], dict(x["row"])) for x in p.get("rows") or []])
        _propagate_down(sc, ip.last_recomputed)
    elif kind == "demand":
        sc = ST.sc(sid)
        _add_demand(sc, ST.planner(sid), sid, p.get("customer") or "", p.get("product"),
                    p.get("month"), p.get("qty"), row_id=p.get("row_id"))
    elif kind == "patch":
        sc = ST.sc(sid)
        if p.get("name"):
            sc.name = p["name"]
        if p.get("description") is not None:
            SCEN_META.setdefault(sid, _meta_new())["description"] = p["description"]
    elif kind == "commit":
        _commit_core(ST.sc(sid))
        SCEN_META.setdefault(sid, _meta_new())["status"] = "committed"
    elif kind == "demand_convert":
        _convert_core(ST.sc(sid), sid, version=p.get("version"), force=bool(p.get("force")))
    elif kind in ("demand_publish", "casd_publish"):
        sc = ST.sc(sid)
        _write_forecast_rows(sc, ST.planner(sid), p.get("rows") or [], p.get("deleted") or [])
        if kind == "demand_publish":
            _mark_published(sc, p.get("allocation_ids") or [], p.get("demand_ids") or [])
    elif kind == "refresh":
        _refresh_enforce(int(p.get("ver") or 0))
        _REPLAY["refreshed"] = True
    elif kind == "update":
        sc = ST.sc(sid)
        for item in p.get("theirs") or []:
            t, key, col = item[0], item[1], item[2]
            idx = sc.idx_of(t, key) if sc.has_table(t) else None
            if idx is not None:
                sc.unset(t, idx, col)
        sc.base_ver = int(p.get("to_ver") or ST.master_ver)
    else:
        return None
    return "event"


def _replay(load_id):
    """§46 restore: rebuild the generation's scenarios under their original sids
    and re-apply its events in (ts, id) order through the same code paths the
    API uses. Discarded scenarios and their events are skipped, so are the
    discard events themselves. Nothing is logged while replaying.

    Section 64 review: the events are re-applied with the global passes
    suspended (node passes only, decision rows untouched) and every restored
    scenario is settled ONCE afterwards (IncrementalPlanner.resettle). The plan
    is a deterministic function of the inputs, so this equals settling after
    every event at a fraction of the cost."""
    from core.scenario import advance_sid_seq
    from engine.passes import global_

    t0 = perf_counter()
    meta = persist.scenario_meta(load_id)
    events = persist.events_for_load(load_id)
    skip = {sid for sid, m in meta.items() if m.get("status") == "discarded"}
    n_sc = n_ev = n_fail = 0
    _REPLAY["on"] = True
    _REPLAY["refreshed"] = False
    try:
        with global_.suspended():
            for ev in events:
                try:
                    kind = _replay_event(ev, meta, skip)
                except Exception as e:              # noqa: BLE001 - keep replaying the rest
                    n_fail += 1
                    _log.warning("replay skipped event %s (%s on %s): %s", ev.get("id"),
                                 ev.get("kind"), ev.get("sid"), e)
                    continue
                if kind is None:
                    continue
                if kind == "scenario":
                    n_sc += 1
                n_ev += 1                           # a branch counts as an event too
        # §73: a scenario still behind the master version gets its pins back
        # (after its own edits, which win); once a refresh was replayed the
        # clones taken before it are stale, so every plan but the base's is
        # rebuilt from scratch on first use
        if _REPLAY.get("refreshed"):
            keep = ST.planners.get(ST.base.sid)
            ST.planners = {ST.base.sid: keep} if keep is not None else {}
        for sc in list(ST.base.children):
            if sc.base_ver >= ST.master_ver:
                continue
            try:
                sc.apply_pins(_pins_for(sc.base_ver))
            except Exception as e:                  # noqa: BLE001
                n_fail += 1
                _log.warning("replay could not pin %s to v%s: %s", sc.sid, sc.base_ver, e)
            for target in [sc] + sc.descendants():
                ST.planners.pop(target.sid, None)
        # one settle per restored scenario, after its last event
        for sid, ip in list(ST.planners.items()):
            if ip.res is None:
                continue
            try:
                ip.resettle()
            except Exception as e:                  # noqa: BLE001 - a broken scenario must not stop the restore
                n_fail += 1
                _log.warning("replay could not settle %s: %s", sid, e)
    finally:
        _REPLAY["on"] = False
    advance_sid_seq(list(meta) + list(ST.scenarios))
    try:
        dbstore.sync_all(load_id, ST.scenarios)
    except Exception as e:                          # noqa: BLE001
        _log.warning("delta mirror after restore skipped: %s", e)
    try:
        if not dbplan.has_runs(load_id):
            for sid, ip in list(ST.planners.items()):
                if ip.res is not None:
                    dbplan.record(load_id, ST.sc(sid), ip, mode="restore", trigger="restore")
    except Exception as e:                          # noqa: BLE001
        _log.warning("plan runs after restore skipped: %s", e)
    return {"scenarios": n_sc, "events": n_ev, "failed": n_fail,
            "ms": round((perf_counter() - t0) * 1000, 2)}


def _seed_key(sc, table, key):
    """Section 70.6 / 70.8: a seed may name a row by a business key instead of
    the import-assigned row id, so the seeds survive a re-import:
      "SR:<Id>"                       ScheduledReceipt.Id
      "D:<Id>"                        IndependentDemand.Id
      "PS:<PartName>@<Site>[:<Type>]" the PartSource of a part at a site
                                      (optionally of one source Type)
    Anything else is the row id itself. KeyError when nothing matches."""
    if not isinstance(key, str):
        return key
    if table == "ScheduledReceipt" and key.startswith("SR:"):
        return _seed_find(sc, table, {"Id": key[3:]}, key)
    if table == "IndependentDemand" and key.startswith("D:"):
        return _seed_find(sc, table, {"Id": key[2:]}, key)
    if table == "PartSource" and key.startswith("PS:"):
        spec, typ = key[3:], None
        if ":" in spec:
            spec, typ = spec.rsplit(":", 1)
        name, _, site = spec.rpartition("@")
        want = {"PartName": name, "Site": site}
        if typ:
            want["Type"] = typ
        return _seed_find(sc, table, want, key)
    return key


def _seed_find(sc, table, want, key):
    """Row id of the first row of ``table`` whose columns equal ``want``."""
    for i in sc.rows(table):
        if all(sc.get(table, i, c) == v for c, v in want.items()):
            return sc.get(table, i, "id")
    raise KeyError(key)


def seed_scenarios(preset, by="system", owner="admin"):
    """Section 70.6: create the what-if scenarios the data set ships with
    (data/scenario_seeds.SEEDS[preset]) on the current base, through the live
    cell path, each change logged as a scenario event so a restart replays them.
    Returns [{sid, name, changes}]; a change that fails stops that one seed
    (logged) and never breaks the load."""
    made = []
    base = ST.base
    for name, desc, changes in scenario_seeds.SEEDS.get(preset) or []:
        child = base.branch(name, owner=owner)
        child.base_ver = ST.master_ver
        ST.scenarios[child.sid] = child
        pp = ST.planners.get(base.sid)
        if pp is not None and pp.res is not None:
            ST.planners[child.sid] = clone_planner(pp, child)
        SCEN_META[child.sid] = _meta_new(created_by=by, description=desc)
        _register_scenario_row(child, SCEN_META[child.sid])
        _event(child.sid, by, "branch", {"name": child.name, "owner": owner, "parent": base.sid,
                                         "description": desc, "seed": True, "base_ver": child.base_ver})
        sc, ip = ST.sc(child.sid), ST.planner(child.sid)
        n = 0
        try:
            for table, key, col, value in changes:
                key = _seed_key(sc, table, key)
                before, after, stats = _replay_change(sc, ip, table, key, col, value)
                _log_change(child.sid, by, table, key, col, before, after, stats.get("recomputed", 0))
                n += 1
        except Exception as e:                      # noqa: BLE001 - a bad seed must not break the load
            _log.warning("seed %s / %s stopped at change %d: %s", preset, name, n + 1, e)
        _register_scenario_row(child, SCEN_META[child.sid])
        made.append({"sid": child.sid, "name": child.name, "changes": n})
    return made


def load_dataset(preset, restore=None, by=""):
    """(Re)load a data set (§46). Same preset as the last generation and
    restore → replay that generation's events into the reloaded data (no new
    generation). Otherwise a new generation is opened, the old one's live
    scenarios are archived and the data set's shipped what-ifs are seeded
    (§70.6). Returns (generate stats, restored | None)."""
    if preset not in PRESETS and preset not in DATASETS:
        raise HTTPException(400, msg("data.unknown_preset", preset=preset))
    last = persist.last_load()
    same = last is not None and last["preset"] == preset
    do_restore = same and (restore if restore is not None else True)
    if do_restore and dbstore.has_store(last["id"]):
        gen = ST.load_from_db(last["id"], preset)       # DB edition: the base data comes from MariaDB
    else:
        gen = ST.load(preset)
    if do_restore:
        ST.load_id = last["id"]
        ST.master_ver = master.current_ver(ST.load_id)        # §73
        ST.base.base_ver = ST.master_ver
        _PINS_CACHE.clear()
        try:
            if master.version_row(ST.load_id, 0) is None:      # generation opened before §73
                master.record_version(ST.load_id, 0, "system", f"load {preset}",
                                      tables={t: {"rows": n} for t, n in ST.counts.items()})
        except Exception as e:                      # noqa: BLE001
            _log.warning("master version 0 back-fill skipped: %s", e)
        if not gen.get("from_db"):
            gen["snapshot"] = dbstore.save_store(ST.load_id, ST.store, gen, preset)
        row = persist.get_scenario(ST.load_id, ST.base.sid)
        if row is not None:
            SCEN_META[ST.base.sid] = _meta_from_row(row)
        else:
            _register_scenario_row(ST.base, SCEN_META[ST.base.sid])
        restored = _replay(ST.load_id)
        _audit(by, "restore", msg("audit.restore", _lang="en", **restored))
    else:
        if last is not None:
            persist.archive_load(last["id"])
        ST.load_id = persist.new_load(preset, by)
        ST.master_ver = 0                                      # §73: version 0 = the load
        ST.base.base_ver = 0
        _PINS_CACHE.clear()
        # DB edition: the generation's base data becomes tables in MariaDB;
        # older generations keep their events and scenarios, not their tables
        gen["snapshot"] = dbstore.save_store(ST.load_id, ST.store, gen, preset)
        dbstore.drop_others(ST.load_id)
        try:
            master.record_version(ST.load_id, 0, by, f"load {preset}",
                                  tables={t: {"rows": n} for t, n in ST.counts.items()})
        except Exception as e:                      # noqa: BLE001
            _log.warning("master version 0 of the load skipped: %s", e)
        _register_scenario_row(ST.base, SCEN_META[ST.base.sid])
        restored = None
        ip = ST.planner(ST.base.sid)
        try:
            gen["plan_run"] = dbplan.record(ST.load_id, ST.base, ip, mode="full", trigger=f"load {preset}")
        except Exception as e:                      # noqa: BLE001
            _log.warning("plan run of the load skipped: %s", e)
        _audit(by, "load", msg("audit.load", _lang="en", preset=preset, nodes=ip.last.get("total_nodes", 0)))
    # §67.4: derived tables with a publish target are written into their input
    # tables now, in dependency order, followed by ONE full replan
    gen["derived_published"] = _derived_after_load(by)
    # section 70.6: a NEW generation gets the what-if scenarios the data set
    # ships with; a restore already replayed them from the event log
    gen["seeded"] = [] if do_restore else seed_scenarios(preset, by=by or "system")
    return gen, restored


def _autoload():
    """§46 startup: when DELTASIM_AUTOLOAD is "1" (default), reload the last
    generation's preset and replay it. Any failure is logged, never fatal."""
    if os.environ.get("DELTASIM_AUTOLOAD", "1") != "1":
        return None
    try:
        last = persist.last_load()
    except Exception as e:                          # noqa: BLE001
        _log.warning("autoload: cannot read %s: %s", persist.DB_PATH, e)
        return None
    if not last or (last.get("preset") not in PRESETS and last.get("preset") not in DATASETS):
        return None
    try:
        _gen, restored = load_dataset(last["preset"], restore=True, by="system")
    except Exception:                               # noqa: BLE001
        _log.exception("autoload of %s failed", last["preset"])
        return None
    return restored or {"scenarios": 0, "events": 0, "failed": 0, "ms": 0.0}


@app.on_event("startup")
def _on_startup():
    _autoload()


@app.post("/api/load")
def load(body: LoadIn, request: Request):
    u = require_admin(request)
    gen, restored = load_dataset(body.preset, body.restore, by=u["username"])
    ip = ST.planner(ST.base.sid)
    return {
        "counts": ST.counts, "load_ms": ST.load_ms, "full_ms": ST.full_ms,
        "nodes": ip.last.get("total_nodes", 0),
        "generate": gen,
        "base_mem_mb": round(ST.store.mem_bytes() / 1048576, 2),
        "graph": ip.graph.stats(),
        "summary": {**ip.res.summary(), "late_nodes": ip.res.late_nodes()},
        "restored": restored,
        "load_id": ST.load_id,
    }


class ScenIn(BaseModel):
    name: str = ""
    parent: str = "s0"
    description: str = ""
    owner: str = ""          # honoured only for admins (PoC pages); else the login


@app.post("/api/scenario")
def new_scenario(body: ScenIn, request: Request):
    need_loaded()
    u = user_of(request)
    owner = body.owner if (body.owner and is_admin(u)) else u["username"]
    parent = ST.sc(body.parent)
    _check_scenario_quota(owner)                                   # §73
    child = parent.branch(body.name or msg("scenario.default_name"), owner=owner)
    child.base_ver = ST.master_ver if parent is ST.base else parent.base_ver
    ST.scenarios[child.sid] = child
    pp = ST.planners.get(parent.sid)
    if pp is not None and pp.res is not None:
        ST.planners[child.sid] = clone_planner(pp, child)
    SCEN_META[child.sid] = _meta_new(created_by=u["username"],
                                     description=body.description)
    _register_scenario_row(child, SCEN_META[child.sid])
    _event(child.sid, u["username"], "branch",
           {"name": child.name, "owner": owner, "parent": parent.sid,
            "description": body.description or "", "base_ver": child.base_ver})
    _audit(u["username"], "branch", msg("audit.branch", _lang="en", sid=child.sid, name=child.name,
                                        parent=parent.sid), sid=child.sid)
    return scen_info(child)


@app.get("/api/scenario/{sid}")
def get_scenario(sid: str):
    need_loaded()
    return scen_info(ST.sc(sid))


class ScenPatch(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None


@app.patch("/api/scenario/{sid}")
def patch_scenario(sid: str, body: ScenPatch, request: Request):
    need_loaded()
    sc = ST.sc(sid)
    require_owner(request, sc)
    m = SCEN_META.setdefault(sid, _meta_new(created_by=sc.owner))
    patch = {}
    if body.name is not None and body.name.strip():
        sc.name = body.name.strip()
        patch["name"] = sc.name
    if body.description is not None:
        m["description"] = body.description
        patch["description"] = body.description
    m["updated_at"] = _now()
    if _db_on():
        persist.upsert_scenario(ST.load_id, sid, name=sc.name, description=m["description"],
                                updated_at=m["updated_at"])
    if patch:
        _event(sid, user_of(request)["username"], "patch", patch)
    return scen_info(sc)


def _discard_tree(sc, user=""):
    for ch in list(sc.children):
        _discard_tree(ch, user)
    sc.discard()
    ST.scenarios.pop(sc.sid, None)
    ST.planners.pop(sc.sid, None)
    SCEN_META.pop(sc.sid, None)
    _event(sc.sid, user, "discard", {})
    if _db_on():
        persist.set_scenario_status(ST.load_id, sc.sid, "discarded", _now())


@app.delete("/api/scenario/{sid}")
def del_scenario(sid: str, request: Request):
    need_loaded()
    if sid == ST.base.sid:
        raise HTTPException(400, msg("scenario.base_no_delete"))
    sc = ST.sc(sid)
    u = require_owner(request, sc)
    name = sc.name
    _discard_tree(sc, u["username"])
    _audit(u["username"], "discard", msg("audit.discard", _lang="en", sid=sid, name=name), sid=sid)
    return {"ok": True}


def _commit_core(sc):
    """Merge a scenario into its parent and replan everything that reads
    through the parent (shared by the endpoint and the §46 replay)."""
    parent = sc.parent
    touched = sc.touched_nodes()           # capture before commit clears the overlay
    if sc.touched_control():
        # a control row governs a whole class of nodes, so it cannot be reduced
        # to node keys — widen to everything the committed-into scenario plans
        pip = ST.planners.get(parent.sid)
        if pip is not None and pip.graph is not None:
            touched = touched | set(pip.graph.nodes)
    out = sc.commit()

    # parent-wins propagation: everyone reading through this parent now sees the
    # committed values, except on cells they have overridden themselves — so every
    # scenario below it has to replan the nodes the commit touched.
    propagated = []
    for target in [parent] + parent.descendants():
        ip = ST.planners.get(target.sid)
        if ip is None or ip.res is None:
            continue
        ip.invalidate(touched)
        stats = ip.recompute()
        propagated.append({"sid": target.sid, "owner": target.owner,
                           "name": target.name,
                           "recomputed": stats.get("recomputed", 0),
                           "ms": stats.get("ms", 0.0)})
    out["touched_nodes"] = len(touched)
    out["propagated"] = propagated
    return out


@app.post("/api/scenario/{sid}/commit")
def commit(sid: str, request: Request):
    need_loaded()
    if sid == ST.base.sid:
        raise HTTPException(400, msg("scenario.base_no_commit"))
    sc = ST.sc(sid)
    u = require_owner(request, sc)
    parent = sc.parent
    if _is_stale(sc):                                              # §73
        raise HTTPException(400, msg("scenario.stale_commit", base_ver=sc.base_ver, master_ver=ST.master_ver))
    try:
        out = _commit_core(sc)
    except Exception as e:                      # noqa: BLE001 - report, never a bare 500
        _audit(u["username"], "commit", msg("audit.commit_failed", _lang="en", sid=sid, name=sc.name,
                                            parent=parent.sid, error=e), sid=sid)
        _log.exception("recompute after commit of %s into %s failed", sid, parent.sid)
        raise HTTPException(500, msg("scenario.commit_recompute_failed", parent=parent.sid, error=e))
    ts = _now()
    m = SCEN_META.setdefault(sid, _meta_new(created_by=sc.owner))
    m["status"] = "committed"
    m["updated_at"] = ts
    if _db_on():
        persist.set_scenario_status(ST.load_id, sid, "committed", ts)
    _touch(parent.sid)
    _event(sid, u["username"], "commit",
           {"cells": out["cells"], "rows": out["rows"], "touched_nodes": out["touched_nodes"]})
    _audit(u["username"], "commit", msg("audit.commit", _lang="en", sid=sid, name=sc.name, parent=parent.sid,
                                        cells=out["cells"], rows=out["rows"]), sid=sid)
    return out


# ------------------------------------------------- §73 master-data refresh

def _input_tables():
    """{table: cols} the staging area covers: the input schema minus the
    engine's decision tables (engine output, never enterprise data)."""
    from core.scenario import DECISION_TABLES

    return {name: list(cols) for name, cols in SCHEMA.items() if name not in DECISION_TABLES}


def _pins_for(v_from):
    """master.pins_between(v_from, current), cached per generation / version pair."""
    key = (ST.load_id, int(v_from), int(ST.master_ver))
    hit = _PINS_CACHE.get(key)
    if hit is None:
        hit = _PINS_CACHE[key] = master.pins_between(ST.load_id, int(v_from), int(ST.master_ver))
    return hit


def _is_stale(sc):
    return sc.parent is not None and sc.parent is ST.base and sc.base_ver < ST.master_ver


def _effective_ver(sc):
    """The master version a scenario reads: its own for a child of the base,
    its ancestor's for a deeper one (it reads through that ancestor)."""
    if sc.parent is None:
        return ST.master_ver
    top = sc
    while top.parent is not None and top.parent is not ST.base:
        top = top.parent
    return top.base_ver


def _row_key(sc, table, idx):
    try:
        return sc.get(table, idx, "id")
    except Exception:                               # noqa: BLE001
        return None


def _conflicts(sc, pins):
    """The cells both sides changed since the scenario's version (my edit on
    a cell the base changed), plus rows I edited that the base deleted."""
    out = []
    for (table, idx, col), (old, new) in pins.get("cells", {}).items():
        d = sc.overlay.get((table, col))
        if d is None or idx not in d or (table, col, idx) in sc.pin_cells:
            continue
        out.append({"kind": "cell", "table": table, "idx": idx, "key": _row_key(sc, table, idx), "col": col,
                    "base": old, "mine": d[idx], "theirs": new})
    for table, idxs in pins.get("kept", {}).items():
        for idx in idxs:
            mine = [col for (t, col), d in sc.overlay.items()
                    if t == table and idx in d and (t, col, idx) not in sc.pin_cells]
            if mine:
                out.append({"kind": "row_deleted", "table": table, "idx": idx, "key": _row_key(sc, table, idx),
                            "col": "", "base": None, "mine": mine, "theirs": None})
    return out


def _behind(sc):
    if not _is_stale(sc):
        return None
    pins = _pins_for(sc.base_ver)
    return {"versions": ST.master_ver - sc.base_ver, "cells": len(pins["cells"]),
            "added": sum(len(v) for v in pins["hidden"].values()),
            "deleted": sum(len(v) for v in pins["kept"].values()),
            "conflicts": len(_conflicts(sc, pins))}


def _check_scenario_quota(owner):
    """Everyone may hold at most `scenario_limit` live (active / committed)
    scenarios; the base and discarded ones do not count."""
    limit = master.scenario_limit()
    n = 0
    for sc in ST.scenarios.values():
        if sc.parent is None or sc.owner != owner:
            continue
        m = SCEN_META.get(sc.sid) or {}
        if m.get("status", "active") in ("active", "committed"):
            n += 1
    if n >= limit:
        raise HTTPException(400, msg("scenario.limit", n=n, limit=limit))


def _update_preview(sc, sample=200):
    pins = _pins_for(sc.base_ver)
    conflicts = _conflicts(sc, pins)
    changes = []
    for (table, idx, col), (old, new) in pins["cells"].items():
        if len(changes) >= sample:
            break
        changes.append({"kind": "cell", "table": table, "key": _row_key(sc, table, idx), "col": col,
                        "old": old, "new": new})
    for kind, bag in (("added", pins["hidden"]), ("deleted", pins["kept"])):
        for table, idxs in bag.items():
            for idx in idxs:
                if len(changes) >= sample:
                    break
                row = pins["rows"].get((table, idx)) or {}
                changes.append({"kind": kind, "table": table, "key": row.get("id", _row_key(sc, table, idx)),
                                "col": "", "old": row if kind == "deleted" else None,
                                "new": row if kind == "added" else None})
    total = len(pins["cells"]) + sum(len(v) for v in pins["hidden"].values()) + sum(len(v) for v in pins["kept"].values())
    vers = [v for v in master.versions(ST.load_id, 200) if sc.base_ver < int(v["ver"]) <= ST.master_ver]
    labels = {}
    for tname in sorted({c["table"] for c in changes} | {c["table"] for c in conflicts}):
        meta = _table_meta(tname)
        if meta is not None:
            labels[tname] = {"zh": meta.get("zh") or tname, "en": meta.get("en") or tname}
    return {"sid": sc.sid, "base_ver": sc.base_ver, "master_ver": ST.master_ver, "stale": _is_stale(sc),
            "incoming": {"cells": len(pins["cells"]), "added": sum(len(v) for v in pins["hidden"].values()),
                         "deleted": sum(len(v) for v in pins["kept"].values())},
            "conflicts": [{k: v for k, v in c.items() if k != "idx"} for c in conflicts],
            "changes": changes, "changes_total": total, "truncated": total > len(changes),
            "versions": vers, "labels": labels}


def _update_core(sc, resolve=None, default=None):
    """Bring a stale scenario to the current master version: drop its pins,
    settle every conflict as the owner chose (mine keeps my edit, theirs
    takes the base value; a row the base deleted is always gone), then
    replan what moved -- in the scenario and in everything below it."""
    from core.scenario import CONTROL_TABLES, LOOKUP_TABLES

    pins = _pins_for(sc.base_ver)
    conflicts = _conflicts(sc, pins)
    theirs, mine, unresolved = [], [], []
    for cf in conflicts:
        if cf["kind"] == "row_deleted":
            for col in cf["mine"]:
                theirs.append((cf["table"], cf["key"], col, cf["idx"]))
            continue
        choice = (resolve or {}).get(f"{cf['table']}|{cf['key']}|{cf['col']}") or default
        if choice == "theirs":
            theirs.append((cf["table"], cf["key"], cf["col"], cf["idx"]))
        elif choice == "mine":
            mine.append((cf["table"], cf["key"], cf["col"], cf["idx"]))
        else:
            unresolved.append(cf)
    if unresolved:
        raise HTTPException(409, msg("update.unresolved", n=len(unresolved)))
    ip = ST.planner(sc.sid)
    affected = {(t, i) for (t, i, _c) in pins["cells"]}
    affected |= {(t, i) for t, idxs in pins["hidden"].items() for i in idxs}
    affected |= {(t, i) for t, idxs in pins["kept"].items() for i in idxs}
    affected |= {(t, i) for (t, _k, _c, i) in theirs}
    wide = any(t in CONTROL_TABLES or t in LOOKUP_TABLES or t == "Site" for (t, _i) in affected)
    seeds = set()
    if not wide:
        for (t, i) in affected:
            seeds |= ip._row_nodes(t, i)             # homes before the update
    from_ver = sc.base_ver
    sc.drop_pins([(t, c, i) for (t, _k, c, i) in theirs])
    sc.base_ver = ST.master_ver
    if not wide:
        for (t, i) in affected:
            seeds |= ip._row_nodes(t, i)             # homes after it
    propagated = []
    for target in [sc] + sc.descendants():
        tip = ST.planners.get(target.sid)
        if tip is None or tip.res is None:
            continue
        try:
            if wide:
                tip.full()
            else:
                tip.invalidate(seeds)
                tip.recompute()
        except Exception as e:                      # noqa: BLE001 - fall back to a cold plan
            _log.warning("update of %s: incremental replan failed (%s), replanning in full", target.sid, e)
            tip.full()
        propagated.append({"sid": target.sid, "owner": target.owner, "name": target.name,
                           "recomputed": tip.last.get("recomputed", 0), "ms": tip.last.get("ms", 0.0)})
    return {"sid": sc.sid, "from_ver": from_ver, "to_ver": sc.base_ver,
            "cells": len(pins["cells"]), "added": sum(len(v) for v in pins["hidden"].values()),
            "deleted": sum(len(v) for v in pins["kept"].values()),
            "conflicts": len(conflicts),
            "theirs": [[t, k, c] for (t, k, c, _i) in theirs], "mine": [[t, k, c] for (t, k, c, _i) in mine],
            "propagated": propagated}


@app.get("/api/scenario/{sid}/update")
def update_preview(sid: str):
    """What updating this scenario to the current master version would do."""
    need_loaded()
    sc = ST.sc(sid)
    if sc.parent is None or sc.parent is not ST.base:
        raise HTTPException(400, msg("scenario.not_direct"))
    return _update_preview(sc)


class UpdateIn(BaseModel):
    resolve: dict = {}          # "table|key|col" -> "mine" | "theirs"
    default: Optional[str] = None   # applies to every unresolved conflict


@app.post("/api/scenario/{sid}/update")
def update_scenario(sid: str, body: UpdateIn, request: Request):
    need_loaded()
    sc = ST.sc(sid)
    u = require_owner(request, sc)
    if sc.parent is None or sc.parent is not ST.base:
        raise HTTPException(400, msg("scenario.not_direct"))
    if not _is_stale(sc):
        raise HTTPException(400, msg("scenario.not_stale"))
    if body.default not in (None, "", "mine", "theirs"):
        raise HTTPException(400, msg("update.unresolved", n=0))
    with _REFRESH_LOCK:
        out = _update_core(sc, body.resolve or {}, body.default or None)
    ts = _now()
    m = SCEN_META.setdefault(sid, _meta_new(created_by=sc.owner))
    m["updated_at"] = ts
    if _db_on():
        persist.upsert_scenario(ST.load_id, sid, base_ver=sc.base_ver, updated_at=ts)
    _event(sid, u["username"], "update", {"from_ver": out["from_ver"], "to_ver": out["to_ver"],
                                          "cells": out["cells"], "added": out["added"], "deleted": out["deleted"],
                                          "theirs": out["theirs"], "mine": out["mine"]})
    _audit(u["username"], "update", msg("audit.update", _lang="en", sid=sid, name=sc.name, from_ver=out["from_ver"],
                                        to_ver=out["to_ver"], cells=out["cells"], theirs=len(out["theirs"]),
                                        mine=len(out["mine"])), sid=sid)
    out["scenario"] = scen_info(sc)
    return out


def _stage_diff(schema, rules, ver):
    """Compare the staged rows of every non-empty staging table with the
    base: {table: {cells: [(idx, rid, col, old, new)], added: [row], deleted: [(idx, row)]}}
    plus the warnings (rows that could not be read) and the tables looked at."""
    from data.import_plain import _ID_PREFIX

    base, store = ST.base, ST.store
    status = {x["table"]: x for x in master.stage_status(schema)}
    work = [t for t in schema if status[t]["exists"] and status[t]["rows"] > 0]
    diff, warnings = {}, []
    for t in work:
        tab = store.tables.get(t)
        if tab is None or not base.has_table(t):
            warnings.append(f"{t}: not in the loaded data set")
            continue
        kinds = {c: master.column_kind(tab.cols[c]) for c in tab.colnames}
        rows = {}
        for n, raw in enumerate(master.read_stage(t, tab.colnames)):
            row, bad = {}, None
            for c in tab.colnames:
                try:
                    row[c] = master.coerce(kinds[c], raw.get(c), c)
                except ValueError as e:
                    bad = str(e)
                    break
            if bad:
                if len(warnings) < 200:
                    warnings.append(f"{t} row {n + 1}: {bad}")
                continue
            rid = row.get("id")
            if rid in (None, ""):
                if t == "Part" and row.get("Name") and row.get("Site"):
                    rid = f"{row['Name']}@{row['Site']}"
                else:
                    rid = f"{_ID_PREFIX.get(t) or t[:3].upper()}v{ver}-{n + 1}"
                row["id"] = rid
            rows[str(rid)] = row
        base_idx = {str(base.get(t, i, "id")): i for i in base.rows(t)}
        cells, added, deleted = [], [], []
        for rid, row in rows.items():
            i = base_idx.get(rid)
            if i is None:
                added.append(row)
                continue
            for c in tab.colnames:
                if c == "id":
                    continue
                old, new = base.get(t, i, c), row.get(c)
                if not master.same(old, new):
                    cells.append((i, rid, c, old, new))
        if (rules.get(t) or {}).get("mode", "replace") == "replace":
            for rid, i in base_idx.items():
                if rid not in rows:
                    deleted.append((i, base.row_dict(t, i)))
        if cells or added or deleted:
            diff[t] = {"cells": cells, "added": added, "deleted": deleted, "staged": len(rows)}
    return diff, warnings, work


def _refresh_apply(by, note="", tables=None, keep_stage=False):
    """§73: make the staged data the new base version. Every scenario that
    hangs off the base is pinned first (its data must not move), the old
    content of each touched table goes to history, the Store is changed in
    place (cells, appended rows, base deletions), the base replans, and the
    version + its change log + the touched snapshots are written."""
    from core.scenario import CONTROL_TABLES, LOOKUP_TABLES
    from core.store import INSERT_BASE

    need_loaded()
    with _REFRESH_LOCK:
        t0 = perf_counter()
        base, store = ST.base, ST.store
        schema = _input_tables()
        if tables:
            schema = {k: v for k, v in schema.items() if k in set(tables)}
        rules = {r["table"]: r for r in master.retention(_input_tables())}
        ver = ST.master_ver + 1
        diff, warnings, work = _stage_diff(schema, rules, ver)
        if not work:
            raise HTTPException(400, msg("refresh.nothing"))
        if not diff:
            raise HTTPException(400, msg("refresh.no_change"))
        for t, d in diff.items():
            tab = store.tables[t]
            if tab.n + len(d["added"]) >= INSERT_BASE:
                raise HTTPException(400, msg("refresh.too_many_rows", table=t, n=INSERT_BASE))
            d["added"] = [(tab.n + k, row) for k, row in enumerate(d["added"])]
        pins = {"cells": {(t, i, c): (old, new) for t, d in diff.items() for (i, _r, c, old, new) in d["cells"]},
                "hidden": {t: {i for i, _ in d["added"]} for t, d in diff.items() if d["added"]},
                "kept": {t: {i for i, _ in d["deleted"]} for t, d in diff.items() if d["deleted"]},
                "rows": {}}
        # 1. every scenario on the base keeps reading the version it is on
        pinned = []
        for sc in base.children:
            n = sc.apply_pins(pins)
            pinned.append({"sid": sc.sid, "cells": n[0], "hidden": n[1], "kept": n[2]})
        # 2. the content version `master_ver` had goes to history (per retention)
        hist = {}
        for t in diff:
            if int((rules.get(t) or {}).get("keep_versions", master.DEFAULT_KEEP_VERSIONS)) > 0:
                try:
                    hist[t] = master.dump_history(ST.load_id, t, ST.master_ver)
                except Exception as e:              # noqa: BLE001 - history must not block the refresh
                    _log.warning("history of %s v%s skipped: %s", t, ST.master_ver, e)
                    warnings.append(f"{t}: history not written ({e})")
        # 3. the base changes in place
        ip = ST.planner(base.sid)
        wide = any(t in CONTROL_TABLES or t in LOOKUP_TABLES or t == "Site" for t in diff)
        seeds = set()
        for t, d in diff.items():
            tab = store.tables[t]
            for (i, _rid, c, _old, new) in d["cells"]:
                if not wide:
                    seeds |= ip._row_nodes(t, i)
                if i < tab.n:
                    tab.cols[c][i] = new
                    od = base.overlay.get((t, c))
                    if od is not None:
                        od.pop(i, None)             # a value committed into the base is superseded
                else:
                    base.overlay.setdefault((t, c), {})[i] = new
                if not wide:
                    seeds |= ip._row_nodes(t, i)
            for (i, row) in d["added"]:
                got = tab.append(row)
                if got != i:
                    _log.warning("refresh: %s row landed at %s, expected %s", t, got, i)
                if not wide:
                    seeds |= ip._row_nodes(t, got)
            for (i, _row) in d["deleted"]:
                if not wide:
                    seeds |= ip._row_nodes(t, i)
                base.deleted.setdefault(t, set()).add(i)
        base._bump()
        base._bump_forecast()
        # 4. the base replans
        try:
            if wide or (ip.graph is not None and len(seeds) > 0.3 * max(1, len(ip.graph.nodes))):
                ip.full()
            else:
                ip.invalidate(seeds)
                ip.recompute()
        except Exception as e:                      # noqa: BLE001
            _log.warning("refresh: incremental replan failed (%s), replanning in full", e)
            ip.full()
        plan = dict(ip.last)
        # 5. the version, its change log, the touched snapshots, the purge
        items = []
        for t, d in diff.items():
            for (i, rid, c, old, new) in d["cells"]:
                items.append((t, i, rid, c, "cell", old, new))
            for (i, row) in d["added"]:
                items.append((t, i, row.get("id"), "", "added", None, row))
            for (i, row) in d["deleted"]:
                items.append((t, i, row.get("id"), "", "deleted", row, None))
        master.record_changes(ST.load_id, ver, items)
        counts = {t: {"cells": len(d["cells"]), "added": len(d["added"]), "deleted": len(d["deleted"]),
                      "staged": d["staged"], "history_rows": hist.get(t)} for t, d in diff.items()}
        n_cells = sum(len(d["cells"]) for d in diff.values())
        n_added = sum(len(d["added"]) for d in diff.values())
        n_deleted = sum(len(d["deleted"]) for d in diff.values())
        snapshots = {}
        for t in diff:
            try:
                snapshots[t] = dbstore.save_table(ST.load_id, store, t)["rows"]
            except Exception as e:                  # noqa: BLE001
                _log.warning("snapshot of %s after refresh skipped: %s", t, e)
                warnings.append(f"{t}: snapshot not rewritten ({e})")
        ms = round((perf_counter() - t0) * 1000, 1)
        master.record_version(ST.load_id, ver, by, note, cells=n_cells, added=n_added, deleted=n_deleted,
                              tables=counts, ms=ms)
        try:
            purged = master.purge(ST.load_id, list(_input_tables()))
        except Exception as e:                      # noqa: BLE001
            _log.warning("history purge skipped: %s", e)
            purged = {}
        ST.master_ver = ver
        base.base_ver = ver
        _PINS_CACHE.clear()
        if not keep_stage:
            master.clear_stage(work)
        try:
            _derived_drop_cache()
        except Exception:                           # noqa: BLE001
            pass
        _event(base.sid, by, "refresh", {"ver": ver, "cells": n_cells, "added": n_added, "deleted": n_deleted,
                                         "tables": list(diff)})
        _audit(by, "refresh", msg("audit.refresh", _lang="en", ver=ver, cells=n_cells, added=n_added,
                                  deleted=n_deleted, tables=", ".join(diff), ms=ms), sid=base.sid)
        return {"ver": ver, "cells": n_cells, "added": n_added, "deleted": n_deleted, "tables": counts,
                "pinned": pinned, "history": hist, "snapshots": snapshots, "purged": purged,
                "plan": plan, "warnings": warnings, "ms": ms,
                "summary": {**ip.res.summary(), "late_nodes": ip.res.late_nodes()}}


def _refresh_enforce(ver):
    """Replay of a refresh event (§46 restore): the snapshot already holds
    the refreshed base, so this only re-applies what the snapshot cannot
    carry -- cells a commit had put into the base's overlay are superseded,
    rows the version deleted are deleted again, rows it added are appended
    when (and only when) the snapshot write had failed -- then replans."""
    base, store = ST.base, ST.store
    offset = 0
    while True:
        rows, total = master.changes(ST.load_id, ver, limit=2000, offset=offset)
        for ch in rows:
            t, idx = ch["table"], int(ch["idx"])
            tab = store.tables.get(t)
            if tab is None:
                continue
            if ch["kind"] == "cell":
                col = ch["col"]
                if col not in tab.cols:
                    continue
                if idx < tab.n:
                    tab.cols[col][idx] = ch["new"]
                    od = base.overlay.get((t, col))
                    if od is not None:
                        od.pop(idx, None)
                else:
                    base.overlay.setdefault((t, col), {})[idx] = ch["new"]
            elif ch["kind"] == "added":
                if idx >= tab.n:
                    if idx != tab.n:
                        _log.warning("refresh v%s replay: %s row %s cannot be re-appended (table has %s rows)",
                                     ver, t, idx, tab.n)
                        continue
                    tab.append(ch["new"] or {})
            elif ch["kind"] == "deleted":
                base.deleted.setdefault(t, set()).add(idx)
        offset += len(rows)
        if not rows or offset >= total:
            break
    base._bump()
    base._bump_forecast()
    ip = ST.planners.get(base.sid)
    if ip is not None:
        ip.full()


class RefreshIn(BaseModel):
    note: str = ""
    tables: Optional[list] = None
    keep_stage: bool = False


class StageLoadIn(BaseModel):
    preset: str
    tables: Optional[list] = None
    batch: str = ""


class StageClearIn(BaseModel):
    tables: Optional[list] = None


class RetentionIn(BaseModel):
    rows: list = []
    scenario_limit: Optional[int] = None


def _refresh_overview():
    schema = _input_tables()
    scens = []
    if ST.loaded:
        for sc in ST.scenarios.values():
            if sc.parent is None:
                continue
            scens.append({"sid": sc.sid, "name": sc.name, "owner": sc.owner, "parent": sc.parent.sid,
                          "status": (SCEN_META.get(sc.sid) or {}).get("status", "active"),
                          "base_ver": _effective_ver(sc), "stale": _is_stale(sc), "behind": _behind(sc),
                          "pinned_cells": len(sc.pin_cells)})
    return {"loaded": ST.loaded, "load_id": ST.load_id, "preset": ST.preset, "master_ver": ST.master_ver,
            "versions": master.versions(ST.load_id, 50) if ST.load_id is not None else [],
            "stage": master.stage_status(schema), "retention": master.retention(schema),
            "scenario_limit": master.scenario_limit(),
            "history": master.history_report(ST.load_id, list(schema)) if ST.load_id is not None else [],
            "scenarios": scens, "presets": list(PRESETS), "datasets": list(DATASETS),
            "dataset_labels": dataset_labels(i18n.lang_of(None)),
            "labels": {t: {"zh": (_table_meta(t) or {}).get("zh") or t, "en": (_table_meta(t) or {}).get("en") or t}
                       for t in schema}}


@app.get("/api/admin/refresh")
def admin_refresh_get():
    return _refresh_overview()


@app.get("/api/admin/refresh/preview")
def admin_refresh_preview(tables: str = ""):
    """What applying the staged data now would change (nothing is written)."""
    need_loaded()
    schema = _input_tables()
    want = [t for t in tables.split(",") if t] if tables else None
    if want:
        schema = {k: v for k, v in schema.items() if k in set(want)}
    rules = {r["table"]: r for r in master.retention(_input_tables())}
    with _REFRESH_LOCK:
        diff, warnings, work = _stage_diff(schema, rules, ST.master_ver + 1)
    out = {}
    for t, d in diff.items():
        out[t] = {"cells": len(d["cells"]), "added": len(d["added"]), "deleted": len(d["deleted"]),
                  "staged": d["staged"],
                  "sample": ([{"kind": "cell", "key": r, "col": c, "old": o, "new": n} for (_i, r, c, o, n) in d["cells"][:20]]
                             + [{"kind": "added", "key": row.get("id"), "col": "", "old": None, "new": row} for row in d["added"][:10]]
                             + [{"kind": "deleted", "key": row.get("id"), "col": "", "old": row, "new": None} for (_i, row) in d["deleted"][:10]])}
    return {"tables": out, "work": work, "warnings": warnings, "next_ver": ST.master_ver + 1,
            "cells": sum(x["cells"] for x in out.values()), "added": sum(x["added"] for x in out.values()),
            "deleted": sum(x["deleted"] for x in out.values()),
            "scenarios_to_pin": [sc.sid for sc in ST.base.children]}


@app.post("/api/admin/refresh/apply")
def admin_refresh_apply(body: RefreshIn, request: Request):
    u = require_admin(request)
    out = _refresh_apply(u["username"], body.note, body.tables, body.keep_stage)
    out["overview"] = _refresh_overview()
    return out


@app.get("/api/admin/refresh/changes")
def admin_refresh_changes(ver: int = 0, table: str = "", kind: str = "", limit: int = 200, offset: int = 0):
    if ST.load_id is None:
        return {"changes": [], "total": 0, "ver": ver}
    rows, total = master.changes(ST.load_id, ver, table=table, kind=kind, limit=limit, offset=offset)
    return {"changes": rows, "total": total, "ver": ver, "version": master.version_row(ST.load_id, ver)}


@app.get("/api/admin/refresh/history/{table}")
def admin_refresh_history(table: str, ver: int = 0, limit: int = 200, offset: int = 0):
    if ST.load_id is None:
        return {"columns": [], "rows": [], "total": 0}
    cols, rows, total = master.hist_rows(ST.load_id, table, ver, limit=limit, offset=offset)
    return {"table": table, "ver": ver, "columns": cols, "rows": rows, "total": total}


@app.post("/api/admin/refresh/stage/init")
def admin_refresh_stage_init(request: Request):
    """Create the staging tables (one per input table) for the outside job."""
    u = require_admin(request)
    made = master.ensure_stage(_input_tables())
    _audit(u["username"], "refresh", f"staging tables ready ({len(made)} created)")
    return {"created": made, "stage": master.stage_status(_input_tables())}


@app.post("/api/admin/refresh/stage/clear")
def admin_refresh_stage_clear(body: StageClearIn, request: Request):
    u = require_admin(request)
    n = master.clear_stage(body.tables)
    _audit(u["username"], "refresh", f"staging cleared ({n} tables)")
    return {"cleared": n, "stage": master.stage_status(_input_tables())}


@app.post("/api/admin/refresh/stage/load")
def admin_refresh_stage_load(body: StageLoadIn, request: Request):
    """Stage a registered data set / preset (imported the way /api/load does,
    without touching the live base) -- the way to test the pipeline by hand."""
    u = require_admin(request)
    if body.preset not in PRESETS and body.preset not in DATASETS:
        raise HTTPException(400, msg("refresh.unknown_preset", preset=body.preset))
    t0 = perf_counter()
    store, _gen = _import_store(body.preset)
    want = set(body.tables) if body.tables else set(_input_tables())
    written = master.stage_from_store(store, want, body.batch or f"{body.preset} {_now()}")
    _audit(u["username"], "refresh", f"staged {body.preset}: {sum(written.values())} rows in {len(written)} tables")
    return {"preset": body.preset, "written": written, "ms": round((perf_counter() - t0) * 1000, 1),
            "stage": master.stage_status(_input_tables())}


@app.put("/api/admin/refresh/retention")
def admin_refresh_retention(body: RetentionIn, request: Request):
    u = require_admin(request)
    known = set(_input_tables())
    rows = [r for r in body.rows if isinstance(r, dict) and r.get("table") in known]
    try:
        master.set_retention(rows)
    except ValueError:
        raise HTTPException(400, msg("refresh.bad_mode"))
    if body.scenario_limit is not None:
        master.set_scenario_limit(body.scenario_limit)
    _audit(u["username"], "refresh", f"retention saved ({len(rows)} tables"
           + (f", scenario limit {body.scenario_limit}" if body.scenario_limit is not None else "") + ")")
    return {"retention": master.retention(_input_tables()), "scenario_limit": master.scenario_limit()}


@app.post("/api/admin/refresh/purge")
def admin_refresh_purge(request: Request):
    u = require_admin(request)
    purged = master.purge(ST.load_id, list(_input_tables()))
    _audit(u["username"], "refresh", f"history purged: {sum(purged.values())} rows")
    return {"purged": purged, "history": master.history_report(ST.load_id, list(_input_tables()))}


@app.get("/api/planners")
def planners():
    need_loaded()
    groups = {}
    for sid, sc in ST.scenarios.items():
        if sc.parent is None:
            continue                        # base belongs to nobody
        owner = sc.owner or msg("scenario.anonymous")
        info = scen_info(sc)
        g = groups.setdefault(owner, {"owner": owner, "scenarios": [],
                                      "delta_cells": 0, "mem_kb": 0.0})
        g["scenarios"].append(info)
        g["delta_cells"] += info["delta_cells"]
        g["mem_kb"] = round(g["mem_kb"] + info["mem_kb"], 2)
    out = sorted(groups.values(), key=lambda g: -g["delta_cells"])
    return out


@app.get("/api/scenario/{sid}/summary")
def summary(sid: str):
    need_loaded()
    sc, ip = ST.sc(sid), ST.planner(sid)
    res = ip.result()
    s = res.summary()
    s["shortage_nodes"] = s["shortage_nodes"][:20]
    s.update({
        "nodes": len(res.nodes),
        "late_nodes": res.late_nodes(),
        "sid": sid, "name": sc.name,
        "delta_cells": sc.delta_cells(),
        "mem_kb": round(sc.mem_bytes() / 1024, 2),
        "last_recompute": ip.last,
    })
    return s


class ChangeIn(BaseModel):
    table: str
    key: str
    col: str
    value: object = None


def _apply_one(sc, ip, table, key, col, value):
    """Validate and apply one cell change through the planner (shared by
    /change and the batch /changes). Returns (before, after, stats)."""
    from core.scenario import DECISION_TABLES

    if table not in SCHEMA:
        raise HTTPException(400, msg("data.unknown_table", table=table))
    if table in DECISION_TABLES:
        # §63: ConstraintDeferral / SubstitutionDecision are the engine's
        # output, rewritten on every plan -- an "edit" would be discarded by
        # the replan it triggers, log a change with after = null and be
        # replayed on restore; a planner could even aim at a parent's row id
        raise HTTPException(400, msg("data.engine_output", table=table))
    if not sc.has_table(table):
        raise HTTPException(409, msg("data.table_missing", table=table))
    idx = sc.idx_of(table, key)
    if idx is None:
        raise HTTPException(404, msg("data.row_not_found", table=table, key_col="id", key=key))
    if col not in SCHEMA[table]:
        raise HTTPException(400, msg("data.no_column", table=table, col=col))
    from data.registry import TABLES
    allowed = (TABLES.get(table) or {}).get("whatif_columns")
    if allowed and col not in allowed:              # §55: e.g. DemandAllocation
        raise HTTPException(400, msg("data.col_not_whatif", table=table, col=col,
                                     allowed=", ".join(allowed)))
    before = sc.get(table, idx, col)
    stats = ip.apply_change(table, idx, col, validate_value(col, value, table=table))
    return before, sc.get(table, idx, col), stats


def _propagate_down(sc, nodes):
    """Section 79.5: a cell or row written into ``sc`` is read by every
    scenario below it (the overlay chain: the child sees the parent's value
    unless it overrode the cell itself), so each of them replans the same
    nodes. Without this a child kept the plan of the old value until
    something else dirtied those nodes. Returns [{sid, recomputed, ms}]."""
    out = []
    nodes = {n for n in (nodes or ()) if n}
    if not nodes:
        return out
    for target in sc.descendants():
        tip = ST.planners.get(target.sid)
        if tip is None or tip.res is None:
            continue
        try:
            tip.invalidate(nodes)
            tip.recompute()
        except Exception as e:                      # noqa: BLE001 - fall back to a cold plan
            _log.warning("propagate to %s: incremental replan failed (%s), replanning in full", target.sid, e)
            tip.full()
        out.append({"sid": target.sid, "recomputed": tip.last.get("recomputed", 0),
                    "ms": tip.last.get("ms", 0.0)})
    return out


def _writable(request, sc):
    """Who may edit a scenario's cells: s0 only an admin (the PoC pages), any
    other scenario its owner or an admin."""
    u = user_of(request)
    if sc.sid == ST.base.sid:
        if not is_admin(u):
            raise HTTPException(400, msg("scenario.base_readonly"))
        return u
    return require_owner(request, sc)


@app.post("/api/scenario/{sid}/change")
def change(sid: str, body: ChangeIn, request: Request):
    """One what-if cell. An admin may still aim it at s0 (the PoC scenarios page
    edits the base directly); planners must branch first."""
    need_loaded()
    sc, ip = ST.sc(sid), ST.planner(sid)
    u = _writable(request, sc)
    try:
        before, after, stats = _apply_one(sc, ip, body.table, body.key, body.col, body.value)
    except HTTPException:
        raise
    except Exception as e:                      # noqa: BLE001 - the cell was rolled back
        raise HTTPException(400, msg("change.rolled_back", error=e))
    propagated = _propagate_down(sc, ip.last_recomputed)
    _log_change(sid, u["username"], body.table, body.key, body.col, before, after,
                stats.get("recomputed", 0))
    _audit(u["username"], "change", f"{body.table}.{body.col} @ {body.key}", sid=sid)
    return {
        "table": body.table, "key": body.key, "col": body.col,
        "before": before, "after": after,
        "dirty": stats.get("nodes", [])[:20],
        "recomputed": stats.get("recomputed", 0),
        "total_nodes": stats.get("total_nodes", 0),
        "ms": stats.get("ms", 0.0),
        "summary": summary(sid),
        "propagated": propagated,
    }


@app.get("/api/scenario/{sid}/changes")
def change_log(sid: str, limit: int = 200):
    need_loaded()
    ST.sc(sid)
    limit = max(1, min(int(limit), 5000))
    if ST.load_id is None:
        return {"changes": []}
    return {"changes": persist.scenario_changes(ST.load_id, sid, limit)}   # newest first


class ChangesIn(BaseModel):
    changes: list = []


@app.post("/api/scenario/{sid}/changes")
def simulate(sid: str, body: ChangesIn, request: Request):
    """「執行模擬」: apply every pending worksheet edit, one failure never
    blocking the rest, then hand back the §37 KPIs."""
    need_loaded()
    if sid == ST.base.sid:
        raise HTTPException(400, msg("scenario.base_readonly"))
    sc, ip = ST.sc(sid), ST.planner(sid)
    u = require_owner(request, sc)
    t0 = perf_counter()
    applied, failed, touched = 0, [], set()
    for i, item in enumerate(body.changes or []):
        item = item if isinstance(item, dict) else {}
        table = str(item.get("table") or "")
        key = str(item.get("key") if item.get("key") is not None else "")
        col = str(item.get("col") or "")
        try:
            before, after, stats = _apply_one(sc, ip, table, key, col, item.get("value"))
        except HTTPException as e:
            failed.append({"i": i, "table": table, "key": key, "col": col,
                           "error": str(e.detail)})
            continue
        except Exception as e:                  # noqa: BLE001 - apply_change rolled it back
            failed.append({"i": i, "table": table, "key": key, "col": col,
                           "error": msg("change.rolled_back", error=e)})
            continue
        _log_change(sid, u["username"], table, key, col, before, after,
                    stats.get("recomputed", 0))
        touched.update(ip.last_recomputed)
        applied += 1
    propagated = _propagate_down(sc, touched) if applied else []
    if applied or failed:
        _audit(u["username"], "change", msg("audit.simulate", _lang="en", applied=applied,
                                            failed=len(failed)), sid=sid)
    return {"applied": applied, "failed": failed, "kpis": _kpis(sid),
            "ms": round((perf_counter() - t0) * 1000, 2), "propagated": propagated}


# ------------------------------------------------------------------ §76 row inserts

class RowsIn(BaseModel):
    rows: list = []          # [{"table": ..., "row": {...}}]


def _prep_rows(sc, items, admin):
    """Validate §76 row inserts; returns [(table, full row)]. Input tables take
    the columns given (the rest None); a control table row is completed from
    its registry defaults and needs an admin."""
    from core.scenario import DECISION_TABLES
    from data.registry import TABLES, policy_row

    out, seen = [], set()
    for n, item in enumerate(items):
        item = item if isinstance(item, dict) else {}
        table, row = str(item.get("table") or ""), item.get("row")
        meta = TABLES.get(table)
        if meta is None or not sc.has_table(table):
            raise HTTPException(400, msg("data.unknown_table", table=table))
        if table in DECISION_TABLES or meta["layer"] not in ("input", "control"):
            raise HTTPException(400, msg("data.engine_output", table=table))
        if meta["layer"] == "control" and not admin:
            raise HTTPException(403, msg("auth.admin_required"))
        if not isinstance(row, dict) or row.get("id") in (None, ""):
            raise HTTPException(400, msg("rows.need_id", n=n + 1))
        cols = sc.store.tables[table].colnames
        bad = [c for c in row if c not in cols]
        if bad:
            raise HTTPException(400, msg("data.no_column", table=table, col=bad[0]))
        rid = str(row["id"])
        if (table, rid) in seen or sc.idx_of(table, rid) is not None:
            raise HTTPException(409, msg("rows.duplicate", table=table, key=rid))
        seen.add((table, rid))
        if meta["layer"] == "control":
            full = {**policy_row(table, row.get("value") or rid), **row}
        else:
            full = dict(row)
        out.append((table, full))
    return out


def _insert_rows(sc, ip, prepared):
    """Insert every row through the scenario, then replan once what they reach;
    any failure takes them all back out."""
    done, seeds = [], set()
    try:
        for table, row in prepared:
            idx = sc.insert(table, row)
            done.append((table, idx))
        for table, idx in done:
            seeds |= ip._seeds_for(table, idx, None)
        ip.invalidate(seeds)
        return ip.recompute()
    except Exception:
        for table, idx in reversed(done):
            sc.delete(table, idx)
        try:
            ip.invalidate(seeds)
            ip.recompute()
        except Exception:                       # noqa: BLE001 - report the original error
            pass
        raise


@app.post("/api/scenario/{sid}/rows")
def insert_rows(sid: str, body: RowsIn, request: Request):
    """§76: add whole rows (input or control tables) to a scenario in one go;
    the base stays read-only. Logged as one ``rows`` event for §46 replay."""
    need_loaded()
    if sid == ST.base.sid:
        raise HTTPException(400, msg("scenario.base_readonly"))
    sc, ip = ST.sc(sid), ST.planner(sid)
    u = require_owner(request, sc)
    prepared = _prep_rows(sc, body.rows or [], is_admin(u))
    if not prepared:
        raise HTTPException(400, msg("rows.empty"))
    try:
        stats = _insert_rows(sc, ip, prepared)
    except HTTPException:
        raise
    except Exception as e:                      # noqa: BLE001 - rolled back
        raise HTTPException(400, msg("change.rolled_back", error=e))
    propagated = _propagate_down(sc, ip.last_recomputed)
    rows = [{"table": t, "row": r} for t, r in prepared]
    _log_change(sid, u["username"], "*", "", "rows", None, len(rows), stats.get("recomputed", 0),
                kind="rows", extra={"rows": rows})
    _audit(u["username"], "change", f"rows +{len(rows)}", sid=sid)
    counts = {}
    for t, _r in prepared:
        counts[t] = counts.get(t, 0) + 1
    return {"inserted": counts, "recomputed": stats.get("recomputed", 0),
            "total_nodes": stats.get("total_nodes", 0), "ms": stats.get("ms", 0.0),
            "summary": summary(sid), "propagated": propagated}


# ------------------------------------------------------------------ KPIs (§37)

def _kpi_numbers(sid):
    """The §37 numbers for one scenario, plus every late node (sorted worst
    first) so the caller can cut top_late without a second pass."""
    from engine.demand import EPS, casd, totals
    from engine.mrp import get_index

    sc, ip = ST.sc(sid), ST.planner(sid)
    res = ip.result()
    s = res.summary()
    late = res.late_nodes(limit=len(res.nodes) + 1)
    rows = casd(sc, get_index(sc))
    t = totals(rows)
    return {
        "late_orders": s["late"],
        "late_nodes": len(late),
        "max_late_days": s["max_late_days"],
        "shortage_nodes": len(s["shortage_nodes"]),
        "planned_orders": s["planned"],
        "over_ceiling_rows": sum(1 for r in rows if r["in_casd"] and r["over"] > EPS),
        "over_ceiling_qty": round(t["over"], 6),
        "unforecast_nodes": t["unforecast_nodes"],
        "total_nodes": len(res.nodes),
    }, late


def _kpis(sid, vs=""):
    nums, late = _kpi_numbers(sid)
    top = []
    for r in late[:10]:
        part, _, site = r["node"].partition("@")
        top.append({"node": r["node"], "part": part, "site": site,
                    "late_days": r["late_days"], "orders": r["orders"]})
    out = dict(nums)
    out["vs"] = _kpi_numbers(vs)[0] if vs else None
    out["top_late"] = top
    return out


@app.get("/api/scenario/{sid}/kpis")
def api_kpis(sid: str, vs: str = ""):
    need_loaded()
    return _kpis(sid, vs)


# -------------------------------------------------------- supply network (§41)

_NET_CAP = 300


def _fnum(v):
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def _node_card(sc, ix, res, node, level, today_bucket):
    """One §41 node: master facts plus the planning-horizon quantities from
    PlanResult.node_table (weekly buckets from the base date on)."""
    pidx = ix.part.get(node)
    nr = res.nodes.get(node)
    rows = res.node_table(node, "week") if nr is not None else []
    fut = [r for r in rows if r["bucket"] >= today_bucket]
    onhand = float(ix.onhand.get(node, 0.0) or 0.0)
    if fut:
        pmin = min(r["projected"] for r in fut)
    elif rows:
        pmin = rows[-1]["projected"]            # all events in the past: the closing balance
    else:
        pmin = onhand
    late = max((p["late_days"] for p in nr.planned), default=0) if nr is not None else 0
    src = ix.source.get(node)
    part, _, site = node.partition("@")
    card = {
        "node": node, "part": part, "site": site, "type": None, "family": None,
        "level": level, "onhand": round(onhand, 6), "late_days": late,
        "planned_orders": len(nr.planned) if nr is not None else 0,
        "demand": round(sum(r["demand"] for r in fut), 6),
        "sched_receipt": round(sum(r["sched_receipt"] for r in fut), 6),
        "planned_receipt": round(sum(r["planned_receipt"] for r in fut), 6),
        "projected_min": round(pmin, 6),
        "lead_time": _fnum(sc.get("PartSource", src, "FixedLeadTime")) if src is not None else None,
        "yield": _fnum(sc.get("PartSource", src, "Yield")) if src is not None else None,
    }
    if pidx is not None:
        card["part"] = sc.get("Part", pidx, "Name") or part
        card["type"] = sc.get("Part", pidx, "Type")
        card["family"] = sc.get("Part", pidx, "ProductFamily")
    card["shortage"] = bool(late > 0 or pmin < 0)
    return card


@app.get("/api/scenario/{sid}/network")
def api_network(sid: str, part: str = "", site: str = "", up: int = 2, down: int = 2):
    """§41: the supply network around one part. Upstream (what supplies it:
    components, transfer sources) gets negative levels, downstream (where-used)
    positive. Breadth-first, nearest first, capped at _NET_CAP nodes."""
    need_loaded()
    t0 = perf_counter()
    from engine.mrp import get_index

    part, site = (part or "").strip(), (site or "").strip()
    if not part:
        raise HTTPException(400, msg("net.part_required"))
    up, down = max(0, min(int(up), 6)), max(0, min(int(down), 6))
    sc, ip = ST.sc(sid), ST.planner(sid)
    ix, res = get_index(sc), ip.result()
    g = ip.graph if ip.graph is not None else Graph.build(sc)
    if not site:
        for i in sc.rows("Part"):
            if sc.get("Part", i, "Name") == part:
                site = sc.get("Part", i, "Site") or ""
                break
        if not site:
            raise HTTPException(404, msg("net.part_not_found", part=part))
    root = f"{part}@{site}"
    if root not in g.index:
        raise HTTPException(404, msg("net.node_not_found", node=root))

    level, order, truncated = {root: 0}, [root], False
    up_front, down_front = [root], [root]
    for d in range(1, max(up, down) + 1):
        nxt_up, nxt_down = [], []
        for frontier, adj, sign, nxt in ((up_front, g.edges_down, -1, nxt_up),
                                         (down_front, g.edges_up, 1, nxt_down)):
            if d > (up if sign < 0 else down):
                continue
            for n in frontier:
                for m in adj.get(n, ()):
                    if m in level:
                        continue
                    if len(order) >= _NET_CAP:
                        truncated = True
                        break
                    level[m] = sign * d
                    order.append(m)
                    nxt.append(m)
                if truncated:
                    break
            if truncated:
                break
        if truncated:
            break
        up_front, down_front = nxt_up, nxt_down

    today_bucket = _bucket_start(TODAY, "week")
    nodes = [_node_card(sc, ix, res, n, level[n], today_bucket) for n in order]

    # edges follow the material flow: source = supplier (upstream), target = consumer
    edges, seen = [], set()
    for a in order:
        for b in ix.boms.get(a, ()):
            c = (f'{sc.get("BillOfMaterial", b, "ComponentName")}@'
                 f'{sc.get("BillOfMaterial", b, "ComponentSiteValue")}')
            if c not in level or (c, a) in seen:
                continue
            seen.add((c, a))
            planning = sc.get("BillOfMaterial", b, "Type") == "Planning"
            edges.append({"source": c, "target": a, "kind": "bom",
                          "qty_per": _fnum(sc.get("BillOfMaterial", b, "QuantityPer")),
                          "ratio": _fnum(sc.get("BillOfMaterial", b, "OptionRatio"))
                          if planning else None})
        for t in ix.transfers.get(a, ()):
            src_site = sc.get("PartSource", t, "TransferPartSite")
            if not src_site:
                continue
            tp = sc.get("PartSource", t, "TransferPartName") or sc.get("PartSource", t, "PartName")
            c = f"{tp}@{src_site}"
            if c not in level or (c, a) in seen:
                continue
            seen.add((c, a))
            edges.append({"source": c, "target": a, "kind": "transfer",
                          "qty_per": None, "ratio": None})
    return {"root": root, "up": up, "down": down, "nodes": nodes, "edges": edges,
            "truncated": truncated, "ms": round((perf_counter() - t0) * 1000, 2)}


# ------------------------------------------------------------ BOM view (§50)

_BOM_CAP = 2000
_BOM_COLS = ("QuantityPer", "Scrap", "Type", "OptionRatio", "Alternate",
             "EffectiveInDate", "EffectiveOutDate")


def _resolve_root(sc, ix, part, site):
    """'<part>@<site>' for a part name (+ optional site), or 400/404."""
    part, site = (part or "").strip(), (site or "").strip()
    if not part:
        raise HTTPException(400, msg("net.part_required"))
    if not site:
        for i in sc.rows("Part"):
            if sc.get("Part", i, "Name") == part:
                site = sc.get("Part", i, "Site") or ""
                break
        if not site:
            raise HTTPException(404, msg("net.part_not_found", part=part))
    root = f"{part}@{site}"
    if root not in ix.part:
        raise HTTPException(404, msg("net.node_not_found", node=root))
    return root


def _bom_tree(sc, ip, root, direction="down", levels=8, as_of=None, include_expired=True,
              cap=_BOM_CAP):
    """§50: the BOM under (down) or above (up) one node, flattened depth-first
    with parent_id. cum_qty per row = parent cum x qty_per x (1+scrap) /
    yield(assembly of that edge), x option_ratio/100 for Planning rows -- the
    same factors the planner's explode uses. A node already on the path is
    emitted once more with cycle=true and not expanded. Returns (rows, truncated)."""
    from engine.mrp import get_index

    ix, res = get_index(sc), ip.result()
    as_of = as_of or TODAY
    today_bucket = _bucket_start(TODAY, "week")
    up = direction == "up"
    if up:
        by_comp = {}
        for b in sc.rows("BillOfMaterial"):
            k = (f'{sc.get("BillOfMaterial", b, "ComponentName")}@'
                 f'{sc.get("BillOfMaterial", b, "ComponentSiteValue")}')
            by_comp.setdefault(k, []).append(b)

    def kids(node):
        return by_comp.get(node, ()) if up else ix.boms.get(node, ())

    def other_end(b):
        if up:
            return (f'{sc.get("BillOfMaterial", b, "AssemblyName")}@'
                    f'{sc.get("BillOfMaterial", b, "AssemblySiteValue")}')
        return (f'{sc.get("BillOfMaterial", b, "ComponentName")}@'
                f'{sc.get("BillOfMaterial", b, "ComponentSiteValue")}')

    def yield_of(node):
        src = ix.source.get(node)
        y = _fnum(sc.get("PartSource", src, "Yield")) if src is not None else None
        return y if y and y > 0 else 1.0

    def window(b):
        i, o = sc.get("BillOfMaterial", b, "EffectiveInDate"), sc.get("BillOfMaterial", b, "EffectiveOutDate")
        i, o = (str(i)[:10] if i else None), (str(o)[:10] if o else None)
        return i, o, (i is None or i <= as_of) and (o is None or as_of <= o)

    rows, truncated = [], False
    stack = [(b, None, 1, (root,), 1.0, root) for b in reversed(list(kids(root)))]
    while stack:
        b, pid, level, path, pcum, pnode = stack.pop()
        eff_in, eff_out, eff = window(b)
        if not include_expired and not eff:
            continue
        if len(rows) >= cap:
            truncated = True
            break
        node = other_end(b)
        qty_per = _fnum(sc.get("BillOfMaterial", b, "QuantityPer")) or 0.0
        scrap = _fnum(sc.get("BillOfMaterial", b, "Scrap")) or 0.0
        btype = sc.get("BillOfMaterial", b, "Type")
        ratio = _fnum(sc.get("BillOfMaterial", b, "OptionRatio"))
        assembly = node if up else pnode
        factor = qty_per * (1.0 + scrap) / yield_of(assembly)
        if btype == "Planning" and ratio is not None:
            factor *= ratio / 100.0
        cum = pcum * factor
        rid = f"r{len(rows) + 1}"
        cycle = node in path
        card = _node_card(sc, ix, res, node, level, today_bucket)
        rows.append({
            "id": rid, "parent_id": pid, "level": level,
            "node": node, "part": card["part"], "site": card["site"],
            "type": card["type"], "family": card["family"],
            "qty_per": qty_per, "scrap": scrap, "bom_type": btype, "option_ratio": ratio,
            "alternate": sc.get("BillOfMaterial", b, "Alternate"),
            "effective_in": eff_in, "effective_out": eff_out, "effective": eff,
            "cum_qty": round(cum, 6),
            "lead_time": card["lead_time"], "yield": card["yield"], "onhand": card["onhand"],
            "late_days": card["late_days"], "shortage": card["shortage"],
            "children": len(kids(node)), "cycle": cycle,
        })
        if cycle or level >= levels:
            continue
        for cb in reversed(list(kids(node))):
            stack.append((cb, rid, level + 1, path + (node,), cum, node))
    return rows, truncated


@app.get("/api/scenario/{sid}/bom")
def api_bom(sid: str, part: str = "", site: str = "", direction: str = "down",
            levels: int = 8, as_of: str = "", include_expired: bool = True):
    need_loaded()
    t0 = perf_counter()
    from engine.mrp import get_index

    if direction not in ("down", "up"):
        raise HTTPException(400, msg("bom.direction"))
    levels = max(1, min(int(levels), 20))
    as_of = (as_of or "").strip() or TODAY
    try:
        as_of = date.fromisoformat(as_of).isoformat()
    except ValueError:
        raise HTTPException(400, msg("bom.as_of"))
    sc, ip = ST.sc(sid), ST.planner(sid)
    ix = get_index(sc)
    root = _resolve_root(sc, ix, part, site)
    rows, truncated = _bom_tree(sc, ip, root, direction, levels, as_of, include_expired)
    pidx = ix.part.get(root)
    rpart, _, rsite = root.partition("@")
    return {
        "root": {"node": root, "part": sc.get("Part", pidx, "Name") or rpart, "site": rsite,
                 "type": sc.get("Part", pidx, "Type"),
                 "family": sc.get("Part", pidx, "ProductFamily")},
        "direction": direction, "levels": levels, "as_of": as_of,
        "rows": rows, "total": len(rows), "truncated": truncated,
        "ms": round((perf_counter() - t0) * 1000, 2),
    }


# ------------------------------------------------- TM32 x BOP (§69)

def _bop_segments(sc):
    """{rule id: [segment row dicts]} in (Seq, Route) order."""
    out = {}
    if not sc.has_table("BopSegment"):
        return out
    for i in sc.rows("BopSegment"):
        r = sc.row_dict("BopSegment", i)
        out.setdefault(r.get("Rule"), []).append(r)
    for v in out.values():
        v.sort(key=lambda r: (_fnum(r.get("Seq")) or 0.0, str(r.get("Route") or "")))
    return out


def _bop_policy(sc):
    out = {}
    if not sc.has_table("BopPolicy"):
        return out
    for i in sc.rows("BopPolicy"):
        r = sc.row_dict("BopPolicy", i)
        out[str(r.get("id"))] = {"split_level": int(_fnum(r.get("split_level")) or 1),
                                 "alt_rule": r.get("alt_rule") or "Default",
                                 "alt_default": r.get("alt_default") or ""}
    return out


def _bop_rule_out(sc, rid, segs, current_l1=None):
    if not rid or not sc.has_table("BopRule"):
        return None
    head = None
    for i in sc.rows("BopRule"):
        if sc.get("BopRule", i, "id") == rid:
            head = sc.row_dict("BopRule", i)
            break
    if head is None and not segs:
        return None
    head = head or {}
    return {
        "id": rid, "technology": head.get("Technology"), "service_stage": head.get("ServiceStage"),
        "bsm": head.get("BsmIncluded"), "resolution": head.get("Resolution"), "value": head.get("Value"),
        "segments": [{
            "seq": int(_fnum(r.get("Seq")) or 0), "l1": r.get("L1"), "l2": r.get("L2"), "l3": r.get("L3"),
            "code": "_".join(bop.suffix_codes(r, 3)), "site_type": r.get("SiteType"), "route": r.get("Route"),
            "current": bool(current_l1) and (r.get("Code1") or bop.code(r.get("L1"))) == current_l1,
        } for r in segs],
    }


_BOP_NODE_KEYS = ("ServiceStage", "BopSegment", "BopRule", "Technology", "MaterialCategory",
                  "CompType", "EndPart", "UnitOfMeasure")


_BOP_LINK = "SrcPartMappingToSNP"


def _bop_tiers(sc):
    """Section 69.8 lookups (mapping tables + Part) for one request."""
    return merge_tm32.Tiers(sc)


# ------------------------------------------------- CASD placement (section 83)

_CASD_FAMILY_PREFIX = "CASDP-"
# display order of the stage choices only; a code the list does not know comes after, by name
_CASD_STAGE_ORDER = ("WF", "WF Bank", "BP", "BP Bank", "uBump", "uBP", "C4Bump", "TSV", "RW", "RDL", "RW/RDL",
                     "RWAT", "BSM", "CoW", "Molding", "DummyC", "CP", "AS", "oS", "FT")
_CASD_EDIT_ROLES = ("admin", "planner", "buod")
_CASD_WALK = 8


class _CasdPlace:
    """Section 83, built per request: the SCM Planning BOM items of a scenario,
    the stage code of each, the planning group it belongs to and whether that
    group keeps CASD on it. Definition-level: nothing here changes the plan."""

    def __init__(self, sc, ix, tiers=None, by=None):
        self.sc, self.ix = sc, ix
        self.tiers = tiers or _bop_tiers(sc)
        self.cfg = casd_place.get(ST.preset)
        self._segs = None
        self._codes, self._group, self._at, self._chain = {}, {}, {}, {}
        self._chain_items, self._bom_node = {}, {}
        # one node per part name, the plant row before a transfer row (the balance sheet's pick)
        by_name = {}
        self.rows_of = {}                               # part name -> its nodes, in Part order
        for node, pidx in ix.part.items():
            name = sc.get("Part", pidx, "Name")
            self.rows_of.setdefault(name, []).append(node)
            cur = by_name.get(name)
            if cur is None or (sc.get("Part", pidx, "Type") != "Transfer"
                               and sc.get("Part", ix.part[cur], "Type") == "Transfer"):
                by_name[name] = node
        self.by_name = by_name
        t = self.tiers
        if t.snp_names:
            self.item_tier = merge_tm32.TIER_SNP
            names = [n for n in by_name if n in t.snp_names]
        else:
            self.item_tier = merge_tm32.TIER_TM32
            names = [n for n in by_name if t.tier(n) == merge_tm32.TIER_TM32]
            if not names:                               # a plain data set: every part that is made
                self.item_tier = "Make"
                names = list(by_name)
        self.items = sorted(by_name[n] for n in names
                            if sc.get("Part", ix.part[by_name[n]], "Type") not in ("Buy", "Inactive"))
        self.item_set = set(self.items)
        self.by_options = ["product_group"]
        if any(sc.get("Part", ix.part[n], "TM6") for n in self.items):
            self.by_options.insert(0, "tm6")
        if any(sc.get("Part", ix.part[n], "Technology") for n in self.items):
            self.by_options.insert(0, "technology")
        if ix.casdp_of_jdp:
            self.by_options.insert(0, "family")
        saved = self.cfg["by"] if self.cfg["by"] in self.by_options else self.by_options[0]
        self.by = by if by in self.by_options else saved
        if self.by != saved:                             # a preview of another grouping: the saved group rules are not its rules
            self.cfg = {**self.cfg, "rules": {}}

    def codes(self, node):
        """(the node's stage code, the other codes it also answers to). A BOP
        segment node answers to its L1 code and to the L2 / L3 codes its rule
        puts inside that segment; ``RW/RDL`` also answers to RW and to RDL."""
        hit = self._codes.get(node)
        if hit is not None:
            return hit
        sc, pidx = self.sc, self.ix.part.get(node)
        if pidx is None:
            hit = ("", ())
        else:
            seg = str(sc.get("Part", pidx, "BopSegment") or "").strip()
            primary = seg or str(sc.get("Part", pidx, "StageSegmentL1")
                                 or sc.get("Part", pidx, "ServiceStage") or "").strip()
            also = [p.strip() for p in primary.split("/")] if "/" in primary else []
            rule = sc.get("Part", pidx, "BopRule")
            if seg and rule:
                if self._segs is None:
                    self._segs = _bop_segments(sc)
                l1 = {seg.lower()} | {a.lower() for a in also}
                for r in self._segs.get(rule, ()):
                    if str(r.get("Code1") or "").strip().lower() in l1:
                        also += [str(r.get(k) or "").strip() for k in ("Code2", "Code3")]
            seen, out = {primary.lower(), ""}, []
            for c in also:
                if c.lower() not in seen:
                    seen.add(c.lower())
                    out.append(c)
            hit = (primary, tuple(out))
        self._codes[node] = hit
        return hit

    def _own_group(self, node):
        sc, pidx = self.sc, self.ix.part[node]
        if self.by == "family":
            for jdp in self.ix.jdp_of_snp.get(sc.get("Part", pidx, "Name")) or ():
                for casdp in self.ix.casdp_of_jdp.get(jdp) or ():
                    return casdp
            return ""
        if self.by == "tm6":
            return str(sc.get("Part", pidx, "TM6") or "").strip()
        if self.by == "technology":
            return str(sc.get("Part", pidx, "Technology") or "").strip()
        return self.ix.group_of(node)

    def group(self, node):
        """The planning group of a node: its own, else the nearest where-used
        ancestor's (an upstream item belongs to the product it goes into)."""
        if node in self._group:
            return self._group[node]
        g = ""
        if node in self.ix.part:
            seen, frontier = {node}, [node]
            for _ in range(_CASD_WALK + 1):
                for n in frontier:
                    g = self._own_group(n)
                    if g:
                        break
                if g or not frontier:
                    break
                nxt = []
                for n in frontier:
                    for p in self.ix.where_used.get(n, ()):
                        if p not in seen and p in self.ix.part:
                            seen.add(p)
                            nxt.append(p)
                frontier = nxt
        self._group[node] = g
        return g

    def label(self, group):
        if self.by == "family" and group.startswith(_CASD_FAMILY_PREFIX):
            return group[len(_CASD_FAMILY_PREFIX):] or group
        return group

    def points(self, group):
        """The stage codes a group keeps CASD on: its own rule, else the default."""
        own = self.cfg["rules"].get(group)
        return self.cfg["default"] if own is None else own

    def at(self, node):
        """The configured codes this node carries CASD for; [] = not a CASD point."""
        if node in self._at:
            return self._at[node]
        out = []
        if node in self.item_set:
            pts = self.points(self.group(node))
            if pts:
                primary, also = self.codes(node)
                mine = ({primary.lower()} | {c.lower() for c in also}) - {""}
                out = [p for p in pts if p.lower() in mine]
        self._at[node] = out
        return out

    def item_of(self, node):
        """The SCM Planning BOM item a node stands for: itself when it is one,
        else the item its part is a source part of (the section 69.8 mapping),
        else None. A TM32 part under an end part reads its CASD through this."""
        if node in self.item_set:
            return node
        name = node.partition("@")[0]
        it = self.by_name.get(name)
        if it in self.item_set:                         # section 85: the same part at another site is the same item
            return it
        snp = self.tiers.src_to_snp.get(name)
        it = self.by_name.get(snp) if snp else None
        return it if it in self.item_set else None

    def mark(self, node):
        """(codes, via): the CASD codes a node shows in the structure views and,
        when they come from the item it is a source part of, that item's node."""
        it = self.item_of(node)
        codes = self.at(it) if it is not None else []
        other = it is not None and it.partition("@")[0] != node.partition("@")[0]
        return list(codes), (it if codes and other else None)

    def bom_node(self, node):
        """Section 85: the row whose BOM stands for this part when the site is
        left out. Its own row when that has BOM rows; else the row it is
        transferred from (followed while that one has none either); else the
        first row of the same part that has BOM rows; else itself."""
        hit = self._bom_node.get(node)
        if hit is not None:
            return hit
        sc, ix = self.sc, self.ix
        name = node.partition("@")[0]
        out, cur, seen = None, node, set()
        while cur not in seen and len(seen) < 6:
            seen.add(cur)
            if ix.boms.get(cur):
                out = cur
                break
            nxt = None
            for i in ix.transfers.get(cur, ()):
                cand = f'{name}@{sc.get("PartSource", i, "TransferPartSite")}'
                if cand in ix.part and cand not in seen:
                    nxt = cand
                    break
            if nxt is None:
                break
            cur = nxt
        if out is None:
            out = next((n for n in self.rows_of.get(name, ()) if ix.boms.get(n)), node)
        self._bom_node[node] = out
        return out

    def kids(self, node, items=False):
        """The BOM rows under a node; ``items`` = the site is left out (section 85)."""
        own = self.ix.boms.get(node, ())
        if own or not items:
            return own
        return self.ix.boms.get(self.bom_node(node), ())

    def stage(self, node):
        """The stage a mark on ``node`` is named by: the stage code of its item."""
        it = self.item_of(node)
        return self.codes(it if it is not None else node)[0]

    def group_label(self, node):
        it = self.item_of(node)
        return self.label(self.group(it)) if it is not None else ""

    def chain_stages(self, node, items=False):
        """Section 84: the stages that carry CASD on the BOM under ``node``
        (itself included), in display order. One walk per node per request.
        ``items`` (section 85) walks the planning items with the site left out."""
        order = {c.lower(): i for i, c in enumerate(_CASD_STAGE_ORDER)}
        memo, sc, ix = (self._chain_items if items else self._chain), self.sc, self.ix

        def go(n, path):
            hit = memo.get(n)
            if hit is not None:
                return hit
            if n in path or n not in ix.part:
                return frozenset()
            out = set()
            if self.mark(n)[0]:
                out.add(self.stage(n))
            for b in self.kids(n, items):
                out |= go(f'{sc.get("BillOfMaterial", b, "ComponentName")}@'
                          f'{sc.get("BillOfMaterial", b, "ComponentSiteValue")}', path + (n,))
            memo[n] = frozenset(out)
            return memo[n]

        return sorted(go(node, ()) - {""}, key=lambda c: (order.get(c.lower(), 999), c.lower()))

    def summary(self):
        """Groups (items, CASD points, the codes in force) and the stage choices of the data."""
        groups, choices = {}, {}

        def choice(code, inside=None):
            c = choices.setdefault(code.lower(), {"code": code, "nodes": 0, "within": []})
            c["nodes"] += 1
            if inside and inside not in c["within"]:
                c["within"].append(inside)

        for n in self.items:
            g = self.group(n)
            cur = groups.setdefault(g, {"id": g, "label": self.label(g), "items": 0, "matched": 0})
            cur["items"] += 1
            cur["matched"] += 1 if self.at(n) else 0
            primary, also = self.codes(n)
            if primary:
                choice(primary)
            for a in also:
                choice(a, primary)
        for g in self.cfg["rules"]:                      # a saved rule whose group the data no longer has
            groups.setdefault(g, {"id": g, "label": self.label(g), "items": 0, "matched": 0})
        for g, cur in groups.items():
            cur["own"] = g in self.cfg["rules"]
            cur["points"] = list(self.points(g))
        order = {c.lower(): i for i, c in enumerate(_CASD_STAGE_ORDER)}
        return {"groups": sorted(groups.values(), key=lambda r: (r["id"] == "", r["label"].lower())),
                "choices": sorted(choices.values(), key=lambda c: (order.get(c["code"].lower(), 999), c["code"].lower())),
                "points": sum(g["matched"] for g in groups.values())}


def _casd_placement_out(sc, user, by=None):
    from engine.mrp import get_index

    place = _CasdPlace(sc, get_index(sc), by=by)
    s = place.summary()
    return {"dataset": ST.preset, "by": place.by, "by_options": place.by_options,
            "item_tier": place.item_tier, "items": len(place.items),
            "default": list(place.cfg["default"]), "groups": s["groups"], "choices": s["choices"],
            "points": s["points"], "can_edit": (user or {}).get("role") in _CASD_EDIT_ROLES}


class CasdPlacementIn(BaseModel):
    by: Optional[str] = None
    default: list = []
    rules: dict = {}


@app.get("/api/casd/placement")
def api_casd_placement(request: Request, sid: str = "s0", by: str = ""):
    """Section 83: where each planning group keeps its CASD, with the groups
    and the stage codes the loaded data offers. ``by`` previews another
    grouping without saving it (the group rules then start empty)."""
    need_loaded()
    return _casd_placement_out(ST.sc(sid), user_of(request), by or None)


@app.put("/api/casd/placement")
def api_casd_placement_put(body: CasdPlacementIn, request: Request, sid: str = "s0"):
    """Section 83: replace the placement of the loaded data set. Not scenario
    data: nothing is replanned, every scenario reads the same placement."""
    need_loaded()
    u = user_of(request)
    if u.get("role") not in _CASD_EDIT_ROLES:
        raise HTTPException(403, msg("casd.place_role"))
    if body.by is not None and body.by not in casd_place.GROUP_BYS:
        raise HTTPException(400, msg("casd.place_by", bys=", ".join(casd_place.GROUP_BYS)))
    cfg = casd_place.put(ST.preset, {"by": body.by, "default": body.default, "rules": body.rules})
    _audit(u["username"], "control",
           "CASD placement: by %s, default [%s], %d group rule(s)"
           % (cfg["by"] or "auto", ", ".join(cfg["default"]), len(cfg["rules"])))
    return _casd_placement_out(ST.sc(sid), u)


def _bop_casd_fields(place, node):
    if place is None:
        return {"casd": [], "casd_via": None}
    codes, via = place.mark(node)
    return {"casd": codes, "casd_via": via.partition("@")[0] if via else None}


def _bop_casd_summary(place, tree, cap=60):
    """Section 84: where the part at the root of ``tree`` keeps its CASD --
    its planning group, the stages in force for that group and every marked
    node of the tree (once each, upstream last)."""
    root = tree["id"]
    it = place.item_of(root)
    group = place.group(it) if it is not None else ""
    points, seen = [], set()

    def walk(n):
        if n.get("casd") and n["id"] not in seen and len(points) < cap:
            seen.add(n["id"])
            stage = str(n.get("segment") or "").split("_")[-1] if n.get("virtual") else place.stage(n["id"])
            points.append({"id": n["id"], "part": n["part"], "stage": stage or (n["casd"][0] if n["casd"] else ""),
                           "codes": n["casd"], "via": n.get("casd_via"), "level": n.get("level", 0)})
        for c in n.get("children", ()):
            walk(c)

    walk(tree)
    stages = []
    for pt in points:
        if pt["stage"] and pt["stage"] not in stages:
            stages.append(pt["stage"])
    return {"by": place.by, "configured": bool(place.cfg["default"] or any(place.cfg["rules"].values())),
            "group": group, "group_label": place.label(group), "rule": list(place.points(group)),
            "stages": stages, "points": points}


def _bop_view(view):
    """Section 85: ``items`` = the SCM Planning BOM items with the site left out; anything else = ``parts``."""
    return "items" if str(view or "").strip().lower() == "items" else "parts"


def _bop_node_out(sc, ix, res, node, level, today_bucket, qty_per=1.0, cum=1.0, tiers=None, link=None,
                  place=None, items=False):
    card = _node_card(sc, ix, res, node, level, today_bucket)
    pidx = ix.part.get(node)
    attr = {k: (sc.get("Part", pidx, k) if pidx is not None else None) for k in _BOP_NODE_KEYS}
    tier = tiers.tier(card["part"]) if tiers is not None else None
    if items and place is not None and not attr["ServiceStage"] and place.item_of(node) is not None:
        attr["ServiceStage"] = place.stage(node) or None    # section 85: a planning item is named by its stage code
    return {
        "id": node, "part": card["part"], "site": card["site"], "type": card["type"],
        "tier": tier, "link": link,
        "uom": attr["UnitOfMeasure"], "service_stage": attr["ServiceStage"],
        "segment": attr["BopSegment"], "rule": attr["BopRule"], "technology": attr["Technology"],
        "material_category": attr["MaterialCategory"], "comp_type": attr["CompType"],
        "end_part": attr["EndPart"] == "Y", "qty_per": qty_per, "cum_qty": round(cum, 6),
        "level": level, "children_count": 0, "children": [], "virtual": False,
        "late_days": card["late_days"], "onhand": card["onhand"],
        "lead_time": card["lead_time"], "yield": card["yield"],
        # section 83: the codes this node carries CASD for ([] = not a CASD point);
        # section 84: a source part shows the CASD of its SCM Planning BOM item (casd_via = that item)
        **_bop_casd_fields(place, node),
    }


def _bop_tree(sc, ip, root, levels=12, split=0, cap=_BOM_CAP, place=None, view="parts"):
    """§69.5: the BOM under ``root`` as a nested tree with the section-69 node
    attributes. ``split > 0`` stacks each `{stage}_{L1}` node into the chain
    its rule gives at that level (virtual nodes; the data is untouched).
    ``view="items"`` (section 85): the planning items only, the site left out --
    a row without BOM rows takes the BOM of the row the part is made at, and
    the mapped source parts are not hung under the items."""
    items = view == "items"
    from engine.mrp import get_index

    ix, res = get_index(sc), ip.result()
    today_bucket = _bucket_start(TODAY, "week")
    segs = _bop_segments(sc) if split else {}
    policy = _bop_policy(sc) if split else {}
    state = {"n": 0, "truncated": False}
    tiers = _bop_tiers(sc)
    place = place or _CasdPlace(sc, ix, tiers)
    by_name = {}
    if tiers.snp_to_src:
        for i in sc.rows("Part"):
            by_name.setdefault(sc.get("Part", i, "Name"), []).append(sc.get("Part", i, "id"))

    def kids(node):
        return place.kids(node, items)

    def link_kids(node):
        """Section 69.8: the TM32 source parts an SNP rolls up (view-only links)."""
        part = node.partition("@")[0]
        out = []
        for src in tiers.snp_to_src.get(part, ()):
            out.extend(by_name.get(src, ()))
        return out

    def comp_of(b):
        return (f'{sc.get("BillOfMaterial", b, "ComponentName")}@'
                f'{sc.get("BillOfMaterial", b, "ComponentSiteValue")}')

    def make(node, level, qty_per, cum, path, link=None):
        out = _bop_node_out(sc, ix, res, node, level, today_bucket, qty_per, cum, tiers, link, place, items)
        children = list(kids(node))
        links = link_kids(node) if out["tier"] == merge_tm32.TIER_SNP and not items else []
        out["children_count"] = len(children) + len(links)
        if node in path or level >= levels:
            return out
        for b in children:
            if state["n"] >= cap:
                state["truncated"] = True
                break
            state["n"] += 1
            q = _fnum(sc.get("BillOfMaterial", b, "QuantityPer")) or 0.0
            out["children"].append(wrap(comp_of(b), level + 1, q, cum * q, path + (node,)))
        for child in links:
            if state["n"] >= cap:
                state["truncated"] = True
                break
            if child in path:
                continue
            state["n"] += 1
            out["children"].append(wrap(child, level + 1, None, cum, path + (node,), link=_BOP_LINK))
        return out

    def wrap(node, level, qty_per, cum, path, link=None):
        n = make(node, level, qty_per, cum, path, link)
        if not split:
            return n
        rid, l1 = n["rule"], n["segment"]
        if not (rid and l1 and rid in segs):
            return n
        subs = bop.preview(segs[rid], l1, split, policy.get(rid, {}).get("alt_default"))
        if not subs:
            return n
        base, site = bop.split_name(n["part"])[0], n["site"]

        # section 83: a sub-segment carries the CASD mark when the group placed CASD
        # on its own code; a placement on the L1 code stays on the last sub-segment
        item = place.item_of(n["id"])
        pts = place.points(place.group(item)) if item is not None else []
        marks = [[c for c in pts if s["codes"] and c.lower() == str(s["codes"][-1]).lower()] for s in subs]
        if n["casd"] and not any(marks):
            marks[-1] = list(n["casd"])

        def as_sub(s, q, children, cnt, lvl):
            name = base + s["suffix"]
            return {**n, "id": f"{name}@{site}", "part": name, "segment": "_".join(s["codes"]),
                    "virtual": name != n["part"], "qty_per": q, "cum_qty": round(cum, 6),
                    "children": children, "children_count": cnt, "level": lvl,
                    "casd": marks[subs.index(s)]}

        # subs are upstream first: the last one faces the consumer (keeps the
        # edge quantity), the first one keeps the data node's children
        bottom_level = level + len(subs) - 1
        cur = as_sub(subs[0], 1.0 if len(subs) > 1 else qty_per, n["children"],
                     n["children_count"], bottom_level)
        for k, s in enumerate(subs[1:], start=1):
            is_top = k == len(subs) - 1
            cur = as_sub(s, qty_per if is_top else 1.0, [cur], 1, bottom_level - k)
        return cur

    tree = wrap(root, 0, 1.0, 1.0, ())
    return tree, state["n"], state["truncated"]


def _bop_flow(sc, ip, root, levels=14, split=0, view="parts"):
    """§69.10: lanes (one per material) and merge edges, derived from the tree.
    ``view="items"`` (section 85): one lane per material code of the planning
    items, and the lanes feeding a lane are laid out upstream block first, so
    a merge line never runs through another block."""
    items = view == "items"
    tree, total, truncated = _bop_tree(sc, ip, root, levels, split, view=view)
    tiers = _bop_tiers(sc)
    lanes, edges = [], []
    supplier = {}
    for i in sc.rows("PartSource"):
        if sc.get("PartSource", i, "Type") == "Buy":
            supplier.setdefault(sc.get("PartSource", i, "PartName"), sc.get("PartSource", i, "SupplierId"))

    def material_of(part):
        base = bop.split_name(part)[0]
        return base.split("-")[0] if "-" in base else base

    raw_cat = {}
    if sc.has_table("TM32Bom"):
        for i in sc.rows("TM32Bom"):
            name = sc.get("TM32Bom", i, "new_src_part_id")
            if name not in raw_cat:
                raw_cat[name] = [sc.get("TM32Bom", i, c) for c in
                                 ("material_category_1", "material_category_2", "material_category_3")]
    part_cat = {}
    for i in sc.rows("Part"):
        part_cat.setdefault(sc.get("Part", i, "Name"),
                            [sc.get("Part", i, "MaterialCategory"), None, sc.get("Part", i, "ProductFamily")])

    def categories_of(part):
        """[material_category_1, _2, _3] from the PDM row, else what Part carries."""
        return raw_cat.get(part) or part_cat.get(part) or [None, None, None]

    def same_material(parent, child):
        """0723 rows carry no CompType: same prod body + version letter = same chain."""
        if items:                                       # planning items: the code in front of the stage
            return material_of(parent["part"]) == material_of(child["part"])
        p, c = bop.split_name(parent["part"])[0], bop.split_name(child["part"])[0]
        if child["comp_type"]:
            return child["comp_type"] == "SRC"
        if child["virtual"] or (bop.split_name(child["part"])[0] == p and child["segment"]):
            return True
        return p[:8] == c[:8] and child["type"] != "Buy" and child["uom"] == "WF"

    def lane_of(node, feeds=None, qty=None, comp_type=None):
        lane = {"id": f"L{len(lanes) + 1}", "material": material_of(node["part"]),
                "label": node["part"] if node["tier"] in ("SNP", "JDP", "CASDP") else material_of(node["part"]),
                "tier": node["tier"], "uom": node["uom"], "feeds": feeds, "qty": qty, "blocks": [],
                "categories": categories_of(node["part"])}
        lanes.append(lane)
        if feeds is not None:
            edges.append({"from": None, "to": feeds, "qty": qty, "uom": node["uom"], "comp_type": comp_type,
                          "lane": lane["id"]})
        cur, feeding = node, []
        while cur is not None:
            block = {"id": cur["id"], "part": cur["part"], "stage": cur["service_stage"],
                     "segment": cur["segment"], "site": cur["site"], "uom": cur["uom"], "type": cur["type"],
                     "tier": cur["tier"], "virtual": cur["virtual"], "col": 0, "buys": [], "link": cur["link"],
                     "casd": cur.get("casd") or [],
                     # section 85: how many of this block one of the next block of the lane takes
                     "qty": cur["qty_per"] if cur is not node else None}
            lane["blocks"].insert(0, block)
            chain_next, others = None, []
            for c in cur.get("children", []):
                if c["type"] == "Buy" or c["tier"] == "Buy":
                    block["buys"].append({"part": c["part"], "qty": c["qty_per"], "uom": c["uom"],
                                          "supplier": supplier.get(c["part"])})
                elif chain_next is None and not c["link"] and same_material(cur, c):
                    chain_next = c
                else:
                    others.append(c)
            if items:
                feeding.append((block["id"], others))
            else:
                for c in others:
                    lane_of(c, block["id"], c["qty_per"], c["comp_type"] or ("map" if c["link"] else None))
            cur = chain_next
        for bid, others in reversed(feeding):           # the most upstream block's lanes first
            for c in others:
                lane_of(c, bid, c["qty_per"], c["comp_type"])
        if feeds is not None and lane["blocks"]:
            for e in edges:
                if e["lane"] == lane["id"] and e["from"] is None:
                    e["from"] = lane["blocks"][-1]["id"]
        return lane

    lane_of(tree)
    # columns: root lane's last block rightmost; a feeding lane ends one column
    # left of the block it feeds (lanes are created parents-first, so the
    # target block already has its column when the child lane is placed)
    col_of = {}
    for lane in lanes:
        if lane["feeds"] is None:
            end = len(lane["blocks"]) - 1
        else:
            end = col_of.get(lane["feeds"], 0) - 1
        for k, b in enumerate(reversed(lane["blocks"])):
            b["col"] = end - k
            col_of[b["id"]] = b["col"]
    shift = -min((b["col"] for ln in lanes for b in ln["blocks"]), default=0)
    for ln in lanes:
        for b in ln["blocks"]:
            b["col"] += shift
    for e in edges:
        e.pop("lane", None)
    columns = max((b["col"] for ln in lanes for b in ln["blocks"]), default=0) + 1
    return {"root": tree["id"], "lanes": lanes, "edges": [e for e in edges if e["from"]],
            "columns": columns, "total": total, "truncated": truncated, "view": view}


@app.get("/api/scenario/{sid}/bop/flow")
def api_bop_flow(sid: str, part: str = "", site: str = "", levels: int = 14, split: int = 0,
                 view: str = "parts"):
    need_loaded()
    t0 = perf_counter()
    from engine.mrp import get_index

    levels = max(1, min(int(levels), 30))
    split = max(0, min(int(split), 3))
    sc, ip = ST.sc(sid), ST.planner(sid)
    ix = get_index(sc)
    root = _resolve_root(sc, ix, part, site)
    out = _bop_flow(sc, ip, root, levels, split, _bop_view(view))
    out.update({"split": split, "ms": round((perf_counter() - t0) * 1000, 2)})
    return out


_BOP_KINDS = ("end", "snp", "jdp", "casdp", "pbom")


@app.get("/api/bop/endparts")
def api_bop_endparts(sid: str = "s0", q: str = "", limit: int = 200, kind: str = "end",
                     casd: str = "", stats: bool = False):
    """Sections 69.5 / 69.8: candidate roots. ``kind``: end (TM32 end parts),
    snp, jdp, casdp (one entry per name, the first site), pbom (section 83).
    Section 84: every entry carries ``casd`` (the stages of its chain that keep
    CASD) and ``pgroup``. ``casd=with|without`` keeps only the parts that do /
    do not keep CASD anywhere; ``stats=true`` adds ``casd_counts`` over every
    candidate that matches ``q`` (before ``casd`` and ``limit``)."""
    need_loaded()
    from engine.mrp import get_index

    sc = ST.sc(sid)
    ix = get_index(sc)
    q = (q or "").strip().lower()
    kind = (kind or "end").strip().lower()
    if kind not in _BOP_KINDS:
        raise HTTPException(400, msg("bop.kind", kinds=", ".join(_BOP_KINDS)))
    limit = max(1, min(int(limit), 2000))
    tiers = _bop_tiers(sc)
    cust = {}
    if sc.has_table("TM32Bom"):
        for i in sc.rows("TM32Bom"):
            name = sc.get("TM32Bom", i, "new_src_part_id")
            if name not in cust:
                cust[name] = sc.get("TM32Bom", i, "cust_code")
    want = {"end": None, "snp": merge_tm32.TIER_SNP, "jdp": merge_tm32.TIER_JDP,
            "casdp": merge_tm32.TIER_CASDP, "pbom": None}[kind]
    # section 83: pbom = the SCM Planning BOM items (the SNP tier, or the TM32 parts of a data set without one)
    place = _CasdPlace(sc, ix, tiers)
    items = {n.partition("@")[0] for n in place.items} if kind == "pbom" else set()
    out, seen = [], set()
    for i in sc.rows("Part"):
        part = sc.get("Part", i, "Name") or ""
        if kind == "end":
            if sc.get("Part", i, "EndPart") != "Y":
                continue
        elif kind == "pbom":
            if part in seen or part not in items:
                continue
            seen.add(part)
        else:
            if part in seen or tiers.tier(part) != want:
                continue
            seen.add(part)
        if q and q not in part.lower():
            continue
        node = sc.get("Part", i, "id") or f'{part}@{sc.get("Part", i, "Site")}'
        m = tiers.mapping(part)
        out.append({"node": node, "part": part, "site": sc.get("Part", i, "Site"),
                    "tier": tiers.tier(part), "technology": sc.get("Part", i, "Technology"),
                    "customer": cust.get(part), "rows": len(ix.boms.get(node, ())),
                    "snp": m.get("snp"), "jdp": m.get("jdp"), "casdp": m.get("casdp")})
    out.sort(key=lambda r: r["part"])

    def stages_of(r):                                 # section 84: where the part keeps its CASD
        # section 85: a planning item is walked with the site left out, like the item view of the tree
        return place.chain_stages(r["node"], items=(kind == "pbom")) if r["node"] in ix.part else []

    casd = (casd or "").strip().lower()
    counts = None
    if stats or casd in ("with", "without"):
        combos = {}
        for r in out:
            r["casd"] = stages_of(r)
            combos[tuple(r["casd"])] = combos.get(tuple(r["casd"]), 0) + 1
        n_with = sum(n for k, n in combos.items() if k)
        counts = {"with": n_with, "without": len(out) - n_with,
                  "combos": [{"stages": list(k), "parts": n}
                             for k, n in sorted(combos.items(), key=lambda kv: (-kv[1], kv[0]))]}
        if casd == "with":
            out = [r for r in out if r["casd"]]
        elif casd == "without":
            out = [r for r in out if not r["casd"]]
    out, total = out[:limit], len(out)
    for r in out:
        if "casd" not in r:
            r["casd"] = stages_of(r)
        r["pgroup"] = place.group_label(r["node"])
    resp = {"endparts": out, "total": total, "kind": kind}
    if stats and counts is not None:
        resp["casd_counts"] = counts
    return resp


@app.get("/api/scenario/{sid}/bop/tree")
def api_bop_tree(sid: str, part: str = "", site: str = "", levels: int = 12, split: int = 0,
                 view: str = "parts"):
    need_loaded()
    t0 = perf_counter()
    from engine.mrp import get_index

    levels = max(1, min(int(levels), 30))
    split = max(0, min(int(split), 3))
    sc, ip = ST.sc(sid), ST.planner(sid)
    ix = get_index(sc)
    root = _resolve_root(sc, ix, part, site)
    place = _CasdPlace(sc, ix)
    view = _bop_view(view)
    tree, total, truncated = _bop_tree(sc, ip, root, levels, split, place=place, view=view)
    return {"root": tree, "total": total, "truncated": truncated, "split": split,
            "levels": levels, "view": view, "casd": _bop_casd_summary(place, tree),
            "ms": round((perf_counter() - t0) * 1000, 2)}


@app.get("/api/scenario/{sid}/bop/node")
def api_bop_node(sid: str, node: str = ""):
    need_loaded()
    from engine.mrp import get_index

    sc, ip = ST.sc(sid), ST.planner(sid)
    ix, res = get_index(sc), ip.result()
    node = (node or "").strip()
    if node not in ix.part:
        part, _, site = node.partition("@")
        node = _resolve_root(sc, ix, part, site)
    pidx = ix.part[node]
    part, _, site = node.partition("@")
    today_bucket = _bucket_start(TODAY, "week")
    tiers = _bop_tiers(sc)
    place = _CasdPlace(sc, ix, tiers)
    n = _bop_node_out(sc, ix, res, node, 0, today_bucket, tiers=tiers, place=place)
    n["pgroup"] = place.group_label(node) if place.item_of(node) is not None else None
    n.pop("children", None)
    card = _node_card(sc, ix, res, node, 0, today_bucket)
    part_row = sc.row_dict("Part", pidx)
    raw = None
    if sc.has_table("TM32Bom"):
        for i in sc.rows("TM32Bom"):
            if sc.get("TM32Bom", i, "new_src_part_id") == part:
                raw = sc.row_dict("TM32Bom", i)
                break
    segs = _bop_segments(sc)
    rid = part_row.get("BopRule")
    l1 = (part_row.get("BopSegment") or "").split("_")[0] or None

    def rows_where(table, **eq):
        if not sc.has_table(table):
            return []
        out = []
        for i in sc.rows(table):
            if all(sc.get(table, i, k) == v for k, v in eq.items()):
                out.append(sc.row_dict(table, i))
        return out

    parents = []
    for i in sc.rows("BillOfMaterial"):
        if (sc.get("BillOfMaterial", i, "ComponentName") == part
                and sc.get("BillOfMaterial", i, "ComponentSiteValue") == site):
            parents.append({"node": f'{sc.get("BillOfMaterial", i, "AssemblyName")}@'
                                    f'{sc.get("BillOfMaterial", i, "AssemblySiteValue")}',
                            "qty_per": _fnum(sc.get("BillOfMaterial", i, "QuantityPer")), "link": None})
    mapping = tiers.mapping(part)
    if n["tier"] == merge_tm32.TIER_TM32 and mapping.get("snp"):
        for i in sc.rows("Part"):
            if sc.get("Part", i, "Name") == mapping["snp"]:
                parents.append({"node": sc.get("Part", i, "id"), "qty_per": None, "link": _BOP_LINK})
    if n["tier"] == merge_tm32.TIER_SNP:
        mapping["src_parts"] = len(tiers.snp_to_src.get(part, ()))
    return {
        "node": n, "part_row": part_row, "raw": raw, "mapping": mapping or None,
        "rule": _bop_rule_out(sc, rid, segs.get(rid, []), l1) if rid else None,
        "policy": _bop_policy(sc).get(rid) if rid else None,
        "sources": rows_where("PartSource", PartName=part, Site=site),
        "constraints": rows_where("SourceConstraint", PartName=part, Site=site),
        "yields": rows_where("YieldValue", PartName=part, Site=site),
        "lead_times": rows_where("SNPTimePhasedLeadTimeValue", PartName=part, Site=site),
        "parents": parents,
        "plan": {k: card[k] for k in ("onhand", "demand", "sched_receipt", "planned_receipt",
                                      "projected_min", "late_days", "planned_orders")},
    }


@app.get("/api/bop/rules")
def api_bop_rules(sid: str = "s0"):
    need_loaded()
    sc = ST.sc(sid)
    segs = _bop_segments(sc)
    rules = []
    if sc.has_table("BopRule"):
        for i in sc.rows("BopRule"):
            rid = sc.get("BopRule", i, "id")
            rules.append(_bop_rule_out(sc, rid, segs.get(rid, [])))
    site_map = {}
    if sc.has_table("SiteMap"):
        for i in sc.rows("SiteMap"):
            site_map[sc.get("SiteMap", i, "id")] = sc.get("SiteMap", i, "site")
    return {"rules": rules, "policy": _bop_policy(sc), "site_map": site_map}


# ------------------------------------------------- demand conversion (§56)

def _planning_event(sid, user, kind, payload, n):
    """A replayable planning event (convert / publish / CASD) that also counts
    `n` towards the scenario's change counter. Silent while replaying."""
    m = SCEN_META.setdefault(sid, _meta_new())
    if _REPLAY["on"]:
        return
    ts = _now()
    _event(sid, user, kind, payload)
    if n:
        m["changes"] += n
        m["updated_at"] = ts
        if ST.load_id is not None:
            persist.bump_changes(ST.load_id, sid, n, ts)


def _localize_notes(items):
    out = []
    for it in items:
        params = {k: v for k, v in it.items() if k not in ("id", "code")}
        out.append({"id": it.get("id"), "code": it.get("code"),
                    "text": msg(f"conv.{it.get('code')}", **params)})
    return out


def _convert_core(sc, sid, version=None, force=False):
    """Run §56.1 and write the result into DemandAllocation / CustomerDemand.
    Shared by the endpoint and the §46 replay."""
    from engine.conversion import convert_demands, load_policy

    policy = load_policy(sc)
    res = convert_demands(sc, policy, force=force, version=version)
    existing = {sc.get("DemandAllocation", i, "id"): i for i in sc.rows("DemandAllocation")}
    new_ids = {r["id"] for r in res["rows"]}
    converted = {r["CustomerDemandId"] for r in res["rows"]}
    for row in res["rows"]:
        idx = existing.get(row["id"])
        if idx is None:
            sc.insert("DemandAllocation", row)
        else:
            for c, v in row.items():
                if c != "id" and sc.get("DemandAllocation", idx, c) != v:
                    sc.set("DemandAllocation", idx, c, v)
    for aid, idx in existing.items():               # an SNP that fell out of the mix
        if aid not in new_ids and sc.get("DemandAllocation", idx, "CustomerDemandId") in converted:
            sc.delete("DemandAllocation", idx)
    for i in list(sc.rows("CustomerDemand")):
        if sc.get("CustomerDemand", i, "id") in converted and \
                sc.get("CustomerDemand", i, "Status") != "Converted":
            sc.set("CustomerDemand", i, "Status", "Converted")
    st = res["stats"]
    return {"converted": st["demands"], "allocations": len(res["rows"]),
            "kept_edits": st["kept_edits"], "skipped": st["skipped"],
            "wafers_total": st["wafers_total"],
            "warnings": _localize_notes(res["warnings"]), "errors": _localize_notes(res["errors"])}


class ConvertIn(BaseModel):
    version: Optional[str] = None
    force: bool = False


@app.post("/api/scenario/{sid}/demand/convert")
def demand_convert(sid: str, body: ConvertIn, request: Request):
    need_loaded()
    t0 = perf_counter()
    sc = ST.sc(sid)
    u = _writable(request, sc)
    out = _convert_core(sc, sid, body.version, body.force)
    _planning_event(sid, u["username"], "demand_convert",
                    {"table": "DemandAllocation", "key": body.version or "*", "col": "convert",
                     "before": None, "after": out["allocations"], "recomputed": 0,
                     "version": body.version, "force": body.force,
                     "converted": out["converted"], "allocations": out["allocations"],
                     "kept_edits": out["kept_edits"]}, out["allocations"])
    _audit(u["username"], "change",
           msg("audit.convert", _lang="en", version=body.version or "all", converted=out["converted"],
               allocations=out["allocations"], kept=out["kept_edits"]), sid=sid)
    out["ms"] = round((perf_counter() - t0) * 1000, 2)
    return out


def _cut_pct(requested, allocated):
    return round((requested - allocated) / requested * 100.0, 2) if requested > 1e-9 else 0.0


@app.get("/api/scenario/{sid}/demand/summary")
def demand_summary(sid: str, version: str = "", customer: str = "", product: str = "",
                   month: str = ""):
    need_loaded()
    sc = ST.sc(sid)
    cd = {}
    for i in sc.rows("CustomerDemand"):
        r = sc.row_dict("CustomerDemand", i)
        if version and str(r.get("Version") or "") != version:
            continue
        cd[r["id"]] = r
    groups, with_alloc = {}, set()
    for i in sc.rows("DemandAllocation"):
        r = sc.row_dict("DemandAllocation", i)
        with_alloc.add(r["CustomerDemandId"])
        if version and r["CustomerDemandId"] not in cd:
            continue
        if (customer and r["CustomerId"] != customer) or (product and r["Product"] != product) \
                or (month and r["Month"] != month):
            continue
        k = (r["CustomerId"], r["Product"], r["JDP"], r["CASDP"], r["Month"])
        g = groups.setdefault(k, {"requested": 0.0, "allocated": 0.0, "wafers_req": 0,
                                  "wafers_alloc": 0, "shifted": False, "published": True})
        g["requested"] += _fnum(r["RequestedQty"]) or 0.0
        g["allocated"] += _fnum(r["AllocatedQty"]) or 0.0
        g["wafers_req"] += int(_fnum(r["RequestedWafers"]) or 0)
        g["wafers_alloc"] += int(_fnum(r["AllocatedWafers"]) or 0)
        g["shifted"] = g["shifted"] or bool(r["AllocMonth"] and r["AllocMonth"] != r["Month"])
        g["published"] = g["published"] and r["Status"] == "Published"
    rows = []
    for (cust, prod, jdp, casdp, m), g in sorted(groups.items(),
                                                key=lambda kv: tuple(str(x) for x in kv[0])):
        req, alloc = round(g["requested"], 6), round(g["allocated"], 6)
        rows.append({"customer": cust, "product": prod, "jdp": jdp, "casdp": casdp, "month": m,
                     "requested": req, "allocated": alloc, "cut_pct": _cut_pct(req, alloc),
                     "shifted": g["shifted"], "wafers_req": g["wafers_req"],
                     "wafers_alloc": g["wafers_alloc"], "published": g["published"]})
    tr = round(sum(r["requested"] for r in rows), 6)
    ta = round(sum(r["allocated"] for r in rows), 6)
    totals = {"requested": tr, "allocated": ta, "cut_pct": _cut_pct(tr, ta),
              "wafers_req": sum(r["wafers_req"] for r in rows),
              "wafers_alloc": sum(r["wafers_alloc"] for r in rows),
              "customers": len({r["customer"] for r in rows}),
              "products": len({r["product"] for r in rows})}
    unmapped = [{"id": r["id"], "customer": r["CustomerId"], "product": r["Product"],
                 "month": r["Month"], "status": r["Status"]}
                for r in cd.values() if r["id"] not in with_alloc
                and not (customer and r["CustomerId"] != customer)
                and not (product and r["Product"] != product)
                and not (month and r["Month"] != month)]
    return {"rows": rows, "totals": totals, "unmapped": unmapped}


def _fd_key(sc, i):
    return tuple(sc.get("ForecastDetail", i, c)
                 for c in ("Category", "CustomerId", "PartName", "PartSite", "Date"))


def _write_forecast_rows(sc, ip, rows, deleted_ids):
    """Replace ForecastDetail rows (by id) and replan the nodes they touch.
    Shared by publish, CASD and the §46 replay of either."""
    live = set(sc.rows("ForecastDetail"))
    nodes = set()
    for fid in list(deleted_ids) + [r["id"] for r in rows]:
        idx = sc.idx_of("ForecastDetail", fid)
        if idx is not None and idx in live:
            nodes.add(f'{sc.get("ForecastDetail", idx, "PartName")}@{sc.get("ForecastDetail", idx, "PartSite")}')
            sc.delete("ForecastDetail", idx)
            live.discard(idx)
    for row in rows:
        sc.insert("ForecastDetail", dict(row))
        nodes.add(f"{row['PartName']}@{row['PartSite']}")
    ip.invalidate(nodes)
    return ip.recompute(), nodes


def _mark_published(sc, alloc_ids, demand_ids):
    aset, dset = set(alloc_ids), set(demand_ids)
    for table, ids in (("DemandAllocation", aset), ("CustomerDemand", dset)):
        for i in list(sc.rows(table)):
            if sc.get(table, i, "id") in ids and sc.get(table, i, "Status") != "Published":
                sc.set(table, i, "Status", "Published")


def _publish_core(sc, ip, sid, version=None):
    """§56.2 publish: Draft allocations -> ForecastDetail rows of the policy's
    category, one per (customer, JDP, month), replacing same-key rows."""
    from engine.conversion import load_policy, round_wafers
    from engine.mrp import get_index

    policy = load_policy(sc)
    ix = get_index(sc)
    cat, want_site = policy["publish_category"], policy["publish_site"]
    anchor = "01" if policy["month_anchor"] == "first" else "28"
    cd_ver = {sc.get("CustomerDemand", i, "id"): str(sc.get("CustomerDemand", i, "Version") or "")
              for i in sc.rows("CustomerDemand")}
    drafts = []
    for i in sc.rows("DemandAllocation"):
        r = sc.row_dict("DemandAllocation", i)
        if r["Status"] != "Draft":
            continue
        if version and cd_ver.get(r["CustomerDemandId"]) != version:
            continue
        drafts.append(r)
    if not drafts:
        raise HTTPException(400, msg("demand.nothing_to_publish"))
    cur = TODAY[:7]
    groups = {}
    for r in drafts:
        m = str(r["AllocMonth"] or r["Month"] or "")[:7]
        if not _month_ok(m) or m < cur:
            raise HTTPException(400, msg("demand.alloc_month_past", month=m, row=r["id"]))
        qty = _fnum(r["AllocatedQty"]) or 0.0
        req_q, req_w = _fnum(r["RequestedQty"]) or 0.0, _fnum(r["RequestedWafers"])
        # the AM may have changed AllocatedQty: wafers follow the requested die/wafer ratio
        wafers = round_wafers(qty * req_w / req_q, policy["rounding"]) if (req_w and req_q) \
            else int(_fnum(r["AllocatedWafers"]) or 0)
        g = groups.setdefault((r["CustomerId"], r["JDP"], m), [0.0, 0])
        g[0] += qty
        g[1] += wafers or 0
    by_name = {}
    for node, pidx in ix.part.items():
        by_name.setdefault(sc.get("Part", pidx, "Name"), []).append(
            (sc.get("Part", pidx, "Site"), sc.get("Part", pidx, "Type")))
    fallbacks = 0
    rows_out = []
    for (cust, jdp, m), (qty, waf) in sorted(groups.items(), key=lambda kv: tuple(str(x) for x in kv[0])):
        site = want_site
        if f"{jdp}@{site}" not in ix.part:         # no node at the demand site: plan it where the JDP lives
            cands = sorted(by_name.get(jdp) or [], key=lambda st: st[1] == "Transfer")
            if cands:
                site = cands[0][0]
                fallbacks += 1
        rows_out.append({"id": f"FD-{sid}-{cat}-{cust}-{jdp}-{m}", "Category": cat,
                         "CustomerId": cust, "CustomerSite": want_site, "PartName": jdp,
                         "PartSite": site, "Date": f"{m}-{anchor}", "Quantity": round(qty, 6),
                         "DemandType": "Forecast", "InputUoM": "EA", "UoMQuantity": waf})
    # §56.4: day split and the RHJD copy
    from engine.cdjd import expand_publish_rows
    rows_out, expand_stats = expand_publish_rows(rows_out, policy, sid)
    keys = {(r["Category"], r["CustomerId"], r["PartName"], r["PartSite"], r["Date"]) for r in rows_out}
    new_ids = {r["id"] for r in rows_out}
    deleted = [sc.get("ForecastDetail", i, "id") for i in sc.rows("ForecastDetail")
               if _fd_key(sc, i) in keys and sc.get("ForecastDetail", i, "id") not in new_ids]
    stats, _nodes = _write_forecast_rows(sc, ip, rows_out, deleted)
    alloc_ids = [r["id"] for r in drafts]
    demand_ids = sorted({r["CustomerDemandId"] for r in drafts})
    _mark_published(sc, alloc_ids, demand_ids)
    return {"rows": rows_out, "deleted": deleted, "allocation_ids": alloc_ids,
            "demand_ids": demand_ids, "stats": stats, "site_fallback": fallbacks, "category": cat,
            "expand": expand_stats}


class PublishIn(BaseModel):
    version: Optional[str] = None


@app.post("/api/scenario/{sid}/demand/publish")
def demand_publish(sid: str, body: PublishIn, request: Request):
    need_loaded()
    t0 = perf_counter()
    sc, ip = ST.sc(sid), ST.planner(sid)
    u = _writable(request, sc)
    out = _publish_core(sc, ip, sid, body.version)
    n_rows = len(out["rows"])
    _planning_event(sid, u["username"], "demand_publish",
                    {"table": "ForecastDetail", "key": body.version or "*", "col": "publish",
                     "before": None, "after": n_rows,
                     "recomputed": out["stats"].get("recomputed", 0), "version": body.version,
                     "rows": out["rows"], "deleted": out["deleted"],
                     "allocation_ids": out["allocation_ids"], "demand_ids": out["demand_ids"]},
                    n_rows)
    _audit(u["username"], "change",
           msg("audit.publish", _lang="en", published=len(out["allocation_ids"]), rows=n_rows,
               category=out["category"]), sid=sid)
    return {"published": len(out["allocation_ids"]), "forecast_rows": n_rows,
            "recomputed": out["stats"].get("recomputed", 0), "site_fallback": out["site_fallback"],
            "category": out["category"], "ms": round((perf_counter() - t0) * 1000, 2)}


# ------------------------------------------------------ balance / CASD (§57)

_BAL_EPS = 1e-9


def _balance(sc, ip, level, months, q="", only_short=False, group="", pgroup="", idle=True, extra=None):
    """§57.1 rows: one per CASDP / JDP / SNP node, cells per month.

    §60.4: every row carries the product group of its node; ``group`` keeps only
    that group's rows. Bucketing follows the profile of the member node whose
    quantities are being summed -- the same profile compute_node planned it
    with, so an aggregated CASDP / JDP row never reports an order or a planned
    receipt the engine left out for that member: receipts in
    ``sr_ignore_types`` are dropped, FE* receipts obey ``fe_types``,
    ``wip_types`` land in ``wip``, and with ``planned_count=N`` planned receipts
    are still reported but excluded from supply / balance / short. Only the
    row's ``group`` label is the CASDP / JDP / SNP node's own.
    §62.3: receipts a SupplyType / SupplyStatus ProcessingRule of Ignore
    leaves out of netting are left out here too; the bucket of the rest is
    SupplyType.Bucket when set, else (auto) the v13 rule: FE* -> fe_supply,
    the group's wip_types -> wip, else sr; intransit is reported under sr.
    The row shape is pinned (§62.5: the balance payload is unchanged); the
    node's PTF date and exception counts come with /api/scenario/{sid}/node.
    Section 83: level PBOM = one row per SCM Planning BOM item, level CASD =
    only the items their planning group keeps CASD on. Those rows also carry
    ``casd_at`` / ``pgroup`` / ``pgroup_label`` and ``stage`` is the item's
    stage code; ``pgroup`` keeps one planning group; ``idle=False`` leaves out
    PBOM rows with nothing in the window (counted in ``extra["idle_hidden"]``).
    Returns (rows, totals, groups, profiles)."""
    from engine.mrp import get_index, receipt_counts
    from engine.passes.shape import receipt_ignored
    from engine.policy import PolicyContext

    ix, res = get_index(sc), ip.result()
    pctx = PolicyContext(sc, ix)
    conv = getattr(ix, "conv", None) or {}
    snps_of_jdp, jdps_of_casdp = {}, {}
    for i in sc.rows("SNPtoJDPtoCASDP"):
        snp, jdp, casdp = (sc.get("SNPtoJDPtoCASDP", i, k) for k in ("SNP", "JDP", "CASDP"))
        if snp and jdp:
            snps_of_jdp.setdefault(jdp, set()).add(snp)
        if jdp and casdp:
            jdps_of_casdp.setdefault(casdp, set()).add(jdp)
    by_name = {}                                      # part name -> node (plant row preferred)
    name_nodes = {}                                   # part name -> every node of that part (section 57.3)
    for node, pidx in ix.part.items():
        name = sc.get("Part", pidx, "Name")
        name_nodes.setdefault(name, []).append(node)
        cur = by_name.get(name)
        if cur is None or (sc.get("Part", pidx, "Type") != "Transfer"
                           and sc.get("Part", ix.part[cur], "Type") == "Transfer"):
            by_name[name] = node

    place = None
    if level in ("PBOM", "CASD"):
        place = _CasdPlace(sc, ix)
        targets = [(n, [n]) for n in place.items if level == "PBOM" or place.at(n)]
    elif level == "SNP":
        names = sorted({s for v in snps_of_jdp.values() for s in v})
        targets = [(by_name[s], [by_name[s]]) for s in names if s in by_name]
    elif level == "JDP":
        targets = [(by_name[j], [by_name[s] for s in sorted(snps) if s in by_name])
                   for j, snps in sorted(snps_of_jdp.items()) if j in by_name]
    else:
        targets = [(by_name[c], [by_name[s] for j in sorted(jdps)
                                 for s in sorted(snps_of_jdp.get(j, ())) if s in by_name])
                   for c, jdps in sorted(jdps_of_casdp.items()) if c in by_name]

    keys = ("demand", "orders", "forecast", "sr", "fe_supply", "wip", "planned")
    # "_counted": the planned receipts that count towards supply (planned_count=Y)
    agg_keys = keys + ("_counted",)

    def measures(node, prof):
        """Monthly quantities of one member node, bucketed by ``prof`` -- the
        member's own profile (§60.3 / §60.4), i.e. what compute_node used."""
        out = {}

        def acc(m, k, v):
            d = out.setdefault(m, dict.fromkeys(agg_keys, 0.0))
            d[k] += v

        nr = res.nodes.get(node)
        if nr is not None:
            for e in nr.events:
                if e["kind"] == "demand":
                    acc(str(e["date"])[:7], "demand", e["qty"])
            for p in nr.planned:
                acc(str(p["receipt_date"])[:7], "planned", p["qty"])
                if prof["planned_count"]:
                    acc(str(p["receipt_date"])[:7], "_counted", p["qty"])
        if prof["orders_count"]:          # the engine already left these orders out
            # section 57.3: the orders of the part at EVERY site (a real export
            # books them on the DC transfer row, the balance row is the plant)
            same = name_nodes.get(sc.get("Part", ix.part[node], "Name")) or (node,)
            for n2 in same:
                for i in ix.demands.get(n2, ()):
                    acc(str(sc.get("IndependentDemand", i, "DueDate"))[:7], "orders",
                        _fnum(sc.get("IndependentDemand", i, "Quantity")) or 0.0)
        for i in conv.get("demand_rows", {}).get(node, ()):
            acc(str(sc.get("ForecastDetail", i, "Date"))[:7], "forecast",
                _fnum(sc.get("ForecastDetail", i, "Quantity")) or 0.0)
        for i in ix.supplies.get(node, ()):
            raw = sc.get("ScheduledReceipt", i, "Type")
            if not receipt_counts(prof, raw) or receipt_ignored(sc, i, pctx):
                continue
            t = str(raw or "").strip().lower()
            # §62.3 / §63 review: the type's SupplyType.bucket (seeded per
            # type from the v13 rule); a type with no row or a blank cell
            # keeps that rule outright; the group's wip_types still bucket a
            # type as wip; sr and intransit both report as sr
            row = (ix.ctl.get("SupplyType") or {}).get(raw)
            b = str((row or {}).get("bucket") or "").strip().lower()
            if not b:
                k = "fe_supply" if t.startswith("fe") else "wip" if t in prof["wip_types"] else "sr"
            elif b == "fe_supply":
                k = "fe_supply"                # FE wins over wip_types (the v12 order)
            elif b == "wip" or t in prof["wip_types"]:
                k = "wip"
            else:
                k = "sr"
            acc(str(sc.get("ScheduledReceipt", i, "DueDate"))[:7], k,
                _fnum(sc.get("ScheduledReceipt", i, "Quantity")) or 0.0)
        late = max((p["late_days"] for p in nr.planned), default=0) if nr is not None else 0
        return out, float(ix.onhand.get(node, 0.0) or 0.0), late

    mset = set(months)
    ql = (q or "").strip().lower()
    gq = (group or "").strip()
    pq = (pgroup or "").strip()
    pstats = {}                                       # planning group -> {"id", "label", "nodes"}
    if extra is not None:
        extra["idle_hidden"] = 0
    rows = []
    gstats = {}                                       # group -> {"id", "nodes", "short_nodes"}
    totals = {m: {"demand": 0.0, "supply": 0.0, "balance": 0.0, "short_nodes": 0} for m in months}
    for node, members in targets:
        pidx = ix.part[node]
        tm6 = sc.get("Part", pidx, "TM6")
        if ql and ql not in f"{node} {tm6 or ''}".lower():
            continue
        gid = ix.group_of(node)
        agg, onhand, late = {}, 0.0, 0
        for mem in dict.fromkeys(members):
            mm, oh, lt = measures(mem, ix.profile_of(mem))
            onhand += oh
            late = max(late, lt)
            for m, d in mm.items():
                a = agg.setdefault(m, dict.fromkeys(agg_keys, 0.0))
                for k, v in d.items():
                    a[k] += v
        cells, cum, worst = {}, onhand, 0.0
        for m in sorted(set(agg) | mset):             # cumulative: earlier months count too
            d = agg.get(m, {})
            supply = sum(d.get(k, 0.0) for k in ("sr", "fe_supply", "wip", "_counted"))
            cum += supply - d.get("demand", 0.0)
            if m in mset:
                cell = {k: round(d.get(k, 0.0), 6) for k in keys}
                cell.update({"supply": round(supply, 6), "onhand": round(onhand, 6),
                             "balance": round(cum, 6),
                             "casd": (ix.forecast.get(node) or {}).get(m),
                             "short": cum < -_BAL_EPS})
                cells[m] = cell
                if cum < -_BAL_EPS:
                    worst = max(worst, -cum)
        any_short = any(c["short"] for c in cells.values())
        if only_short and not any_short:
            continue
        casd_at = place.at(node) if place is not None else []
        if place is not None and level == "PBOM" and not idle and not ql and not casd_at and not onhand \
                and not any(c[k] for c in cells.values() for k in ("demand", "orders", "forecast", "supply", "planned", "casd")):
            if extra is not None:
                extra["idle_hidden"] += 1
            continue
        if place is not None:
            pg = place.group(node)
            ps = pstats.setdefault(pg, {"id": pg, "label": place.label(pg), "nodes": 0})
            ps["nodes"] += 1
            if pq and pg != pq:
                continue
        # §60.4: the aggregated row's group is the CASDP / JDP / SNP node's own;
        # the group summary covers the query scope before the group filter so a
        # Group dropdown keeps every option while one group is selected
        gs = gstats.setdefault(gid, {"id": gid, "nodes": 0, "short_nodes": 0})
        gs["nodes"] += 1
        gs["short_nodes"] += 1 if any_short else 0
        if gq and gid != gq:
            continue
        for m, cell in cells.items():
            t = totals[m]
            t["demand"] += cell["demand"]
            t["supply"] += cell["supply"]
            t["balance"] += cell["balance"]
            t["short_nodes"] += 1 if cell["short"] else 0
        stage = sc.get("Part", pidx, "StageSegmentL1")
        if place is not None:
            stage = place.codes(node)[0] or stage
        rows.append({"node": node, "part": sc.get("Part", pidx, "Name"),
                     "site": sc.get("Part", pidx, "Site"), "type": sc.get("Part", pidx, "Type"),
                     "tm6": tm6, "stage": stage, "fe": stage == "WF", "group": gid, "cells": cells,
                     "shortage_total": round(worst, 6), "late_days": late})
        if place is not None:
            rows[-1].update({"casd_at": list(casd_at), "pgroup": pg, "pgroup_label": place.label(pg)})
    for t in totals.values():
        for k in ("demand", "supply", "balance"):
            t[k] = round(t[k], 6)
    groups = sorted(gstats.values(), key=lambda g: (g["id"] != "default", g["id"]))
    ctl_rows = ix.ctl.get("ProductGroup") or {}
    profiles = {g["id"]: ctl_rows[g["id"]] for g in groups if g["id"] in ctl_rows}
    if "default" in ctl_rows:
        profiles.setdefault("default", ctl_rows["default"])
    if extra is not None and place is not None:
        extra["pgroups"] = sorted(pstats.values(), key=lambda g: (g["id"] == "", g["label"].lower()))
        extra["placement"] = {"by": place.by, "item_tier": place.item_tier,
                              "configured": bool(place.cfg["default"] or any(place.cfg["rules"].values()))}
    return rows, totals, groups, profiles


@app.get("/api/scenario/{sid}/balance")
def api_balance(sid: str, level: str = "CASDP", months: int = 12,
                from_month: str = Query("", alias="from"), q: str = "", only_short: bool = False,
                group: str = "", pgroup: str = "", idle: bool = True):
    need_loaded()
    t0 = perf_counter()
    if level not in _BALANCE_API_LEVELS:
        raise HTTPException(400, msg("balance.level"))
    start = (from_month or "").strip() or TODAY[:7]
    if not _month_ok(start):
        raise HTTPException(400, msg("balance.from"))
    mlist = _months_from(start, max(1, min(int(months), 36)))
    sc, ip = ST.sc(sid), ST.planner(sid)
    extra = {}
    rows, totals, groups, profiles = _balance(sc, ip, level, mlist, q, only_short, group, pgroup, idle, extra)
    out = {"level": level, "months": mlist, "from": start, "rows": rows, "totals": totals,
           "groups": groups, "profiles": profiles}
    if "placement" in extra:                          # section 83: the PBOM / CASD levels
        out.update({"pgroups": extra["pgroups"], "placement": extra["placement"],
                    "idle_hidden": extra["idle_hidden"]})
    out["ms"] = round((perf_counter() - t0) * 1000, 2)
    return out


# ------------------------------------------------- hierarchical balance (§69.14)

_HB_KINDS = ("casdp", "jdp", "snp", "pbom")
_HB_PBOM_CAP = 4000


def _hbalance_pbom(sc, ip, months, root="", q=""):
    """Section 83: the balance rows of the SCM Planning BOM items, nested by
    their own BOM (an item under the item it goes into). Roots are the items
    no other item consumes. Without ``q`` a branch with nothing in the window
    and no CASD point is left out. An item several parents share is opened
    under the first one only; later it comes back with ``repeat: true`` and
    no children, so the tree stays in the order of items + BOM rows.
    Returns (tree, truncated)."""
    from engine.mrp import get_index

    ix = get_index(sc)
    rows, _t, _g, _p = _balance(sc, ip, "PBOM", months)
    by_name = {r["part"]: r for r in rows}
    kids, has_parent = {}, set()
    for node, pidx in ix.part.items():
        name = sc.get("Part", pidx, "Name")
        if name not in by_name:
            continue
        for b in ix.boms.get(node, ()):
            comp = sc.get("BillOfMaterial", b, "ComponentName")
            if comp in by_name and comp != name:
                kids.setdefault(name, set()).add(comp)
                has_parent.add(comp)
    ql = (q or "").strip().lower()

    def busy(r):
        return bool(r["casd_at"]) or any(
            c[k] for c in r["cells"].values() for k in ("demand", "orders", "forecast", "supply", "onhand", "planned", "casd"))

    alive = {}

    def is_alive(name, path=()):
        if name in alive:
            return alive[name]
        if name in path:
            return False
        r = by_name[name]
        ok = (ql in f'{r["node"]} {r.get("tm6") or ""}'.lower()) if ql else busy(r)
        for c in kids.get(name, ()):
            ok = is_alive(c, path + (name,)) or ok
        alive[name] = ok
        return ok

    state = {"n": 0, "truncated": False}
    opened = set()

    def build(name, path):
        r = by_name[name]
        state["n"] += 1
        pidx = ix.part.get(r["node"])
        out = {"node": r["node"], "part": r["part"], "site": r["site"], "tier": "PBOM",
               "uom": sc.get("Part", pidx, "UnitOfMeasure") if pidx is not None else None,
               "group": r.get("group"), "tm6": r.get("tm6"), "cells": r["cells"],
               "shortage_total": r.get("shortage_total"), "late_days": r.get("late_days"),
               "stage": r.get("stage"), "casd_at": r.get("casd_at") or [],
               "pgroup": r.get("pgroup"), "pgroup_label": r.get("pgroup_label"), "children": []}
        if name in path:
            return out
        if name in opened:
            out["repeat"] = any(is_alive(c) for c in kids.get(name, ()))
            return out
        opened.add(name)
        for c in sorted(kids.get(name, ())):
            if not is_alive(c):
                continue
            if state["n"] >= _HB_PBOM_CAP:
                state["truncated"] = True
                break
            out["children"].append(build(c, path + (name,)))
        return out

    rp = (root or "").strip().partition("@")[0]
    if rp:
        names = [rp] if rp in by_name else []
    else:
        names = sorted(n for n in by_name if n not in has_parent and is_alive(n))
    tree = []
    for n in names:
        if state["n"] >= _HB_PBOM_CAP:
            state["truncated"] = True
            break
        tree.append(build(n, ()))
    return tree, state["truncated"]


def _hbalance(sc, ip, months, root="", kind="casdp", q=""):
    """§69.14: the balance rows of all three levels, nested CASDP -> JDP -> SNP
    by SNPtoJDPtoCASDP. Every node keeps its own unit (Part.UnitOfMeasure);
    parent cells are the §57.1 roll-up of its member SNPs (same numbers as the
    flat balance sheet at that level)."""
    from engine.mrp import get_index

    ix = get_index(sc)
    tiers = _bop_tiers(sc)
    by_level = {}
    for level in _BALANCE_LEVELS:
        rows, _t, _g, _p = _balance(sc, ip, level, months, "", False, "")
        by_level[level] = {r["node"]: r for r in rows}
    snps_of_jdp, jdps_of_casdp = {}, {}
    for i in sc.rows("SNPtoJDPtoCASDP"):
        snp, jdp, casdp = (sc.get("SNPtoJDPtoCASDP", i, k) for k in ("SNP", "JDP", "CASDP"))
        if snp and jdp:
            snps_of_jdp.setdefault(jdp, []).append(snp)
        if jdp and casdp:
            jdps_of_casdp.setdefault(casdp, []).append(jdp)
    node_of = {}                                      # part name -> balance node id per level
    for level, rows in by_level.items():
        for node in rows:
            node_of.setdefault((level, node.partition("@")[0]), node)

    def uom_of(node):
        pidx = ix.part.get(node)
        return sc.get("Part", pidx, "UnitOfMeasure") if pidx is not None else None

    def out(level, node, children):
        r = by_level[level].get(node)
        if r is None:
            return None
        return {"node": node, "part": r["part"], "site": r["site"], "tier": level, "uom": uom_of(node),
                "group": r.get("group"), "tm6": r.get("tm6"), "cells": r["cells"],
                "shortage_total": r.get("shortage_total"), "late_days": r.get("late_days"),
                "children": [c for c in children if c is not None]}

    def snp_node(name):
        n = node_of.get(("SNP", name))
        return out("SNP", n, []) if n else None

    def jdp_node(name):
        n = node_of.get(("JDP", name))
        if not n:
            return None
        kids = [snp_node(s) for s in sorted(dict.fromkeys(snps_of_jdp.get(name, ())))]
        return out("JDP", n, kids)

    def casdp_node(name):
        n = node_of.get(("CASDP", name))
        if not n:
            return None
        kids = [jdp_node(j) for j in sorted(dict.fromkeys(jdps_of_casdp.get(name, ())))]
        return out("CASDP", n, kids)

    root = (root or "").strip()
    rp = root.partition("@")[0]
    if root:
        t = tiers.tier(rp)
        tree = [casdp_node(rp) if t == "CASDP" else jdp_node(rp) if t == "JDP" else snp_node(rp)]
    elif kind == "casdp":
        tree = [casdp_node(c) for c in sorted(jdps_of_casdp)]
    elif kind == "jdp":
        tree = [jdp_node(j) for j in sorted(snps_of_jdp)]
    else:
        tree = [snp_node(s) for s in sorted({x for v in snps_of_jdp.values() for x in v})]
    tree = [t for t in tree if t is not None]
    ql = (q or "").strip().lower()
    if ql:
        def keep(n):
            n["children"] = [c for c in n["children"] if keep(c)]
            return ql in n["node"].lower() or ql in str(n.get("tm6") or "").lower() or bool(n["children"])
        tree = [n for n in tree if keep(n)]
    return tree


@app.get("/api/scenario/{sid}/hbalance")
def api_hbalance(sid: str, root: str = "", kind: str = "casdp", months: int = 12,
                 from_month: str = Query("", alias="from"), q: str = ""):
    need_loaded()
    t0 = perf_counter()
    kind = (kind or "casdp").strip().lower()
    if kind not in _HB_KINDS:
        raise HTTPException(400, msg("bop.kind", kinds=", ".join(_HB_KINDS)))
    start = (from_month or "").strip() or TODAY[:7]
    if not _month_ok(start):
        raise HTTPException(400, msg("balance.from"))
    mlist = _months_from(start, max(1, min(int(months), 36)))
    sc, ip = ST.sc(sid), ST.planner(sid)
    truncated = False
    if kind == "pbom":
        tree, truncated = _hbalance_pbom(sc, ip, mlist, root, q)
    else:
        tree = _hbalance(sc, ip, mlist, root, kind, q)

    def count(n):
        return 1 + sum(count(c) for c in n["children"])

    return {"months": mlist, "from": start, "kind": kind, "root": root or None, "tree": tree,
            "total": sum(count(n) for n in tree), "truncated": truncated,
            "ms": round((perf_counter() - t0) * 1000, 2)}


class CasdIn(BaseModel):
    rows: list = []
    category: str = "BASECASD_Current"


@app.post("/api/scenario/{sid}/balance/casd")
def balance_casd(sid: str, body: CasdIn, request: Request):
    """§57.1: write CASD ceilings as ForecastDetail rows (role=ceiling category),
    replacing every ceiling-role row of the same (node, month), then replan
    those nodes."""
    need_loaded()
    t0 = perf_counter()
    sc, ip = ST.sc(sid), ST.planner(sid)
    u = _writable(request, sc)
    if not body.rows:
        raise HTTPException(400, msg("casd.rows_required"))
    cat = (body.category or "").strip() or "BASECASD_Current"
    rows_out, months_by_node = [], {}
    for i, r in enumerate(body.rows):
        node = str((r or {}).get("node") or "")
        month = str((r or {}).get("month") or "")[:7]
        qty = _fnum((r or {}).get("qty"))
        if "@" not in node or not _month_ok(month) or qty is None or qty < 0:
            raise HTTPException(400, msg("casd.bad_row", i=i))
        part, _, site = node.partition("@")
        months_by_node.setdefault((part, site), set()).add(month)
        rows_out.append({"id": f"CASD-{sid}-{cat}-{part}-{site}-{month}", "Category": cat,
                         "CustomerId": "BUOD", "CustomerSite": "DummyDC", "PartName": part,
                         "PartSite": site, "Date": f"{month}-01", "Quantity": round(qty, 6),
                         "DemandType": "CASD", "InputUoM": "EA", "UoMQuantity": None})
    new_ids = {r["id"] for r in rows_out}
    # A written ceiling supersedes every ceiling-role row of that node-month,
    # whatever its category (a seeded baseline, an earlier publish): the engine
    # sums ceiling categories, so leaving them would show the user a total that
    # is not the number they typed. Demand-role rows are untouched, and a write
    # into a non-ceiling category (demand / ignore) only replaces its own.
    from engine.mrp import get_index
    roles = (get_index(sc).ctl or {}).get("ForecastCategory") or {}
    role_of = lambda c: (roles.get(c) or {}).get("role", "ceiling")  # noqa: E731
    superseded = (lambda c: role_of(c) == "ceiling") if role_of(cat) == "ceiling" else (lambda c: c == cat)
    deleted = []
    for i in sc.rows("ForecastDetail"):
        if not superseded(sc.get("ForecastDetail", i, "Category")):
            continue
        k = (sc.get("ForecastDetail", i, "PartName"), sc.get("ForecastDetail", i, "PartSite"))
        if k in months_by_node and str(sc.get("ForecastDetail", i, "Date"))[:7] in months_by_node[k] \
                and sc.get("ForecastDetail", i, "id") not in new_ids:
            deleted.append(sc.get("ForecastDetail", i, "id"))
    stats, _nodes = _write_forecast_rows(sc, ip, rows_out, deleted)
    _planning_event(sid, u["username"], "casd_publish",
                    {"table": "ForecastDetail", "key": cat, "col": "casd", "before": None,
                     "after": len(rows_out), "recomputed": stats.get("recomputed", 0),
                     "category": cat, "rows": rows_out, "deleted": deleted}, len(rows_out))
    _audit(u["username"], "change",
           msg("audit.casd", _lang="en", written=len(rows_out), category=cat), sid=sid)
    return {"written": len(rows_out), "recomputed": stats.get("recomputed", 0),
            "ms": round((perf_counter() - t0) * 1000, 2)}


@app.get("/api/scenario/{sid}/node")
def node(sid: str, node: str, bucket: str = "week"):
    need_loaded()
    sc, ip = ST.sc(sid), ST.planner(sid)
    res = ip.result()
    nr = res.nodes.get(node)
    if nr is None:
        raise HTTPException(404, msg("net.node_not_found", node=node))
    pidx = sc.idx_of("Part", node)
    part = sc.row_dict("Part", pidx) if pidx is not None else {}
    return {
        "node": node,
        "part": part,
        "rows": res.node_table(node, bucket),
        "planned": nr.planned[:100],
        "events": nr.events[:200],
        # §62.5: the node's binding fence (MPS / AfterPTF) and its exception
        # counts; §63.4: the quantity scrapped on expiry
        "ptf_date": getattr(nr, "fence", None),
        "exceptions": nr.exceptions(),
        "scrap": round(getattr(nr, "scrap", 0.0) or 0.0, 6),
        # §64.2 / §64.5: demand left unmet by allocation, the node's allocation
        # rows (Allocation table shape) and the multi-level search decisions
        # that sit on it or borrow from it
        "unmet": round(getattr(nr, "unmet", 0.0) or 0.0, 6),
        "allocations": _node_allocations(sc, ip, node),
        "mls_decisions": _node_mls(sc, node),
    }


def _node_allocations(sc, ip, node):
    from engine.calc_tables import materialize

    if not sc.has_table("AllocationDecision") or not sc.rows("AllocationDecision"):
        return []
    rows, _total, cols = materialize(sc, ip, "Allocation", limit=None, q=node)
    k = cols.index("node")
    return [dict(zip(cols, r)) for r in rows if r[k] == node][:200]


def _node_mls(sc, node):
    if not sc.has_table("MlsDecision"):
        return []
    out = []
    for i in sc.rows("MlsDecision"):
        r = sc.row_dict("MlsDecision", i)
        if r.get("node") == node or (r.get("action") == "substitute" and r.get("param") == node):
            out.append(r)
    out.sort(key=lambda r: str(r.get("id")))
    return out[:50]


# §70.7 decision tables the compare page aligns by key (first match wins; a
# table without any of its key columns falls back to the registry key)
_DIFF_DECISIONS = {
    "PlannedOrder": ("ref",),
    "Allocation": ("node", "bucket", "demand_ref"),
    "ConstraintDeferral": ("id",),
}
_DIFF_CAP = 500


def _diff_cells(sc, other, cap=_DIFF_CAP):
    """NET setting differences between two scenarios: every (table, row, col)
    either side overlaid, where the two scenarios read a different value.
    Decision rows (§63) are engine output, never edits. `side` says who holds
    an overlay for the cell: "a", "b" or "both"."""
    from core.scenario import DECISION_TABLES

    ov_a, ov_b = getattr(sc, "overlay", {}) or {}, getattr(other, "overlay", {}) or {}
    keys = set()
    for ov in (ov_a, ov_b):
        for (table, col), d in ov.items():
            if table in DECISION_TABLES:
                continue
            for idx in d:
                keys.add((table, col, idx))

    def read(s, table, idx, col):
        try:
            return s.get(table, idx, col)
        except Exception:                           # noqa: BLE001 - row inserted on the other side only
            return None

    cells, truncated = [], False
    for table, col, idx in sorted(keys, key=lambda k: (k[0], str(k[2]), k[1])):
        a, b = read(sc, table, idx, col), read(other, table, idx, col)
        if a == b:
            continue
        in_a = idx in ov_a.get((table, col), {})
        in_b = idx in ov_b.get((table, col), {})
        key = read(sc, table, idx, "id")
        if key in (None, ""):
            key = read(other, table, idx, "id")
        pin_a = in_a and (table, col, idx) in getattr(sc, "pin_cells", ())
        pin_b = in_b and (table, col, idx) in getattr(other, "pin_cells", ())
        cells.append({"table": table, "key": key, "col": col, "a": a, "b": b,
                      "mine": a, "base": b,                     # pre-§70.7 names
                      "side": "both" if (in_a and in_b) else ("a" if in_a else "b"),
                      # §73: "enterprise" = the holding side keeps an older master value, not an edit
                      "origin": "enterprise" if ((not in_a or pin_a) and (not in_b or pin_b)) else "mine"})
        if len(cells) >= cap:
            truncated = True
            break
    return cells, truncated


def _diff_decisions(sid, vs, cap=200):
    """The §70.7 decision tables of two scenarios aligned by key: rows only in
    A, only in B, and rows present in both whose non-key columns differ."""
    out = {}
    for table, keycols in _DIFF_DECISIONS.items():
        meta = _table_meta(table)
        if meta is None:
            continue
        try:
            ca, ra = _fetch(ST.sc(sid), sid, table, key_col=meta["key"])
            cb, rb = _fetch(ST.sc(vs), vs, table, key_col=meta["key"])
        except Exception as e:                      # noqa: BLE001
            out[table] = {"error": str(e)}
            continue
        cols = list(ca) if ca else list(cb)
        kc = [c for c in keycols if c in cols] or ([meta["key"]] if meta["key"] in cols else cols[:1])
        ix = [cols.index(c) for c in kc]
        other_ix = [i for i in range(len(cols)) if i not in ix]

        def keyed(rows, cols_):
            m = {}
            remap = [cols_.index(c) if c in cols_ else None for c in cols]
            for r in rows:
                row = [None if j is None or j >= len(r) else r[j] for j in remap]
                k = " · ".join("" if row[i] is None else str(row[i]) for i in ix)
                m.setdefault(k, row)
            return m

        ma, mb = keyed(ra, ca), keyed(rb, cb)
        only_a = [ma[k] for k in ma if k not in mb]
        only_b = [mb[k] for k in mb if k not in ma]
        changed, same = [], 0
        for k in ma:
            if k not in mb:
                continue
            x, y = ma[k], mb[k]
            diff_cols = [cols[i] for i in other_ix if x[i] != y[i]]
            if diff_cols:
                changed.append({"key": k, "a": x, "b": y, "cols": diff_cols})
            else:
                same += 1
        truncated = len(only_a) > cap or len(only_b) > cap or len(changed) > cap
        out[table] = {"key": kc, "columns": cols, "total_a": len(ra), "total_b": len(rb), "same": same,
                      "only_a": only_a[:cap], "only_b": only_b[:cap], "changed": changed[:cap],
                      "truncated": truncated}
    return out


@app.get("/api/scenario/{sid}/diff")
def diff(sid: str, vs: str = "s0", decisions: bool = True):
    """§70.7 scenario compare: A (`sid`) against B (`vs`, default the base).
    `cells` are the NET setting differences (both directions), `kpis` the §37
    numbers of both plus a - b, `decisions` the planned orders / allocation /
    deferrals aligned by key. `late_delta` etc. stay for older callers."""
    need_loaded()
    sc, other = ST.sc(sid), ST.sc(vs)
    cells, truncated = _diff_cells(sc, other)
    ka, kb = _kpi_numbers(sid)[0], _kpi_numbers(vs)[0]
    delta = {k: (ka[k] - kb[k]) if isinstance(ka.get(k), (int, float)) and isinstance(kb.get(k), (int, float)) else None
             for k in ka}
    labels = {}
    for tname in sorted({c["table"] for c in cells} | set(_DIFF_DECISIONS)):
        meta = _table_meta(tname)
        if meta is not None:
            labels[tname] = {"zh": meta.get("zh") or tname, "en": meta.get("en") or tname}
    return {
        "a": sid, "b": vs,
        "cells": cells, "truncated": truncated,
        "kpis": {"a": ka, "b": kb, "delta": delta},
        "decisions": _diff_decisions(sid, vs) if decisions else {},
        "labels": labels,
        "late_delta": delta.get("late_orders"),
        "planned_delta": delta.get("planned_orders"),
        "max_late_delta": delta.get("max_late_days"),
    }


class CtpIn(BaseModel):
    sid: str = "s0"
    part: str
    site: str
    qty: float
    due_date: str


@app.post("/api/ctp")
def api_ctp(body: CtpIn):
    need_loaded()
    sc, ip = ST.sc(body.sid), ST.planner(body.sid)
    return ctp(sc, body.part, body.site, body.qty, body.due_date,
               today=TODAY, base_planner=ip)


class PromiseIn(BaseModel):
    """§64.1 quote: the node as ``node`` ("PART@SITE") or ``part`` + ``site``,
    the date as ``date`` or ``due_date``; ``request_date`` is optional."""
    node: Optional[str] = None
    part: Optional[str] = None
    site: Optional[str] = None
    qty: Any = 0.0
    date: Optional[str] = None
    due_date: Optional[str] = None
    request_date: Optional[str] = None
    forward: Optional[bool] = True      # section 79.4: CTP quote also runs the availability pass


def _promise_date(label, value):
    """``value`` as an ISO date (YYYY-MM-DD), else 400.

    The quote body names its dates ``date`` / ``due_date`` / ``request_date``,
    which validate_value's "*Date" suffix rule does not match, so an
    unparseable date was handed to the promise pass verbatim and compared to
    real ISO dates as a plain string ("nope" > every date = everything
    available) instead of being rejected.
    """
    s = "" if value is None else str(value).strip()
    try:
        return date.fromisoformat(s).isoformat()
    except (TypeError, ValueError):
        raise HTTPException(400, msg("value.not_date", col=label, value=repr(value)))


def _promise_args(body):
    node = (body.node or "").strip()
    part, site = body.part, body.site
    if node and not (part and site):
        part, _, site = node.partition("@")
    if not part or not site:
        raise HTTPException(400, msg("promise.node_required"))
    node = f"{part}@{site}"
    try:
        qty = _finite("qty", body.qty)
    except HTTPException:
        raise HTTPException(400, msg("promise.qty_positive"))
    if qty <= 0:
        raise HTTPException(400, msg("promise.qty_positive"))
    d = body.date or body.due_date
    if d is None or not str(d).strip():
        raise HTTPException(400, msg("promise.date_required"))
    d = _promise_date("date", d)
    req = _promise_date("request_date", body.request_date) if body.request_date else None
    return node, part, site, qty, d, req


def _promise_node(sc, node):
    """404 unless ``node`` ("PART@SITE") is a Part of this scenario."""
    if sc.idx_of("Part", node) is None:
        raise HTTPException(404, msg("net.node_not_found", node=node))


@app.post("/api/scenario/{sid}/atp")
def api_atp(sid: str, body: PromiseIn):
    """§64.1 available-to-promise for one node, read off the scenario's plan
    (nothing changes): {available, by_date, source, feasible, shortfall}."""
    need_loaded()
    from engine.passes.promise import atp

    sc, ip = ST.sc(sid), ST.planner(sid)
    node, _part, _site, qty, d, _req = _promise_args(body)
    _promise_node(sc, node)
    try:
        out = atp(sc, node, qty, d, today=TODAY, planner=ip)
    except KeyError:
        raise HTTPException(404, msg("net.node_not_found", node=node))
    out["sid"] = sid
    return out


@app.post("/api/scenario/{sid}/ctp")
def api_scenario_ctp(sid: str, body: PromiseIn):
    """§64.1 capable-to-promise on one scenario (the body of /api/ctp with the
    sid in the path; ``segments`` and ``request_late_days`` included)."""
    need_loaded()
    sc, ip = ST.sc(sid), ST.planner(sid)
    node, part, site, qty, d, req = _promise_args(body)
    _promise_node(sc, node)
    out = ctp(sc, part, site, qty, d, today=TODAY, base_planner=ip, request_date=req,
              forward=body.forward is not False)
    out["sid"] = sid
    return out


@app.get("/api/parts")
def parts(q: str = "", limit: int = 50, sid: str = "s0"):
    need_loaded()
    from engine.mrp import get_index

    sc = ST.sc(sid)
    ix = get_index(sc)
    ql = q.strip().lower()
    out = []
    for i in sc.rows("Part"):
        pid = sc.get("Part", i, "id")
        if pid is None:
            continue
        if ql and ql not in pid.lower():
            continue
        src = ix.source.get(pid)
        out.append({
            "id": pid,
            "part": sc.get("Part", i, "Name"),
            "site": sc.get("Part", i, "Site"),
            "type": sc.get("Part", i, "Type"),
            "family": sc.get("Part", i, "ProductFamily"),
            "lead_time": sc.get("PartSource", src, "FixedLeadTime") if src is not None else 0,
            "yield": sc.get("PartSource", src, "Yield") if src is not None else 1.0,
            "onhand": ix.onhand.get(pid, 0.0),
        })
        if len(out) >= limit:
            break
    return out


@app.get("/api/network")
def network(root: str = "", depth: int = 3, sid: str = "s0"):
    need_loaded()
    sc = ST.sc(sid)
    from engine.mrp import get_index

    ixn = get_index(sc)
    g = ST.planner(sid).graph or Graph.build(sc)
    if not root:
        root = g.topo[0] if g.topo else ""
    if root not in g.index:
        raise HTTPException(404, msg("net.node_not_found", node=root))
    level = {root: 0}
    order = [root]
    i = 0
    while i < len(order):
        n = order[i]
        i += 1
        if level[n] >= depth:
            continue
        for m in g.edges_down.get(n, ()):
            if m not in level:
                level[m] = level[n] + 1
                order.append(m)
            if len(order) > 400:
                break
    qty_per = {}
    for b in sc.rows("BillOfMaterial"):
        a = (f'{sc.get("BillOfMaterial", b, "AssemblyName")}@'
             f'{sc.get("BillOfMaterial", b, "AssemblySiteValue")}')
        c = (f'{sc.get("BillOfMaterial", b, "ComponentName")}@'
             f'{sc.get("BillOfMaterial", b, "ComponentSiteValue")}')
        if a in level and c in level:
            qty_per[(a, c)] = sc.get("BillOfMaterial", b, "QuantityPer")
    nodes = []
    for n in order:
        pidx = sc.idx_of("Part", n)
        nodes.append({
            "id": n, "level": level[n],
            "type": sc.get("Part", pidx, "Type") if pidx is not None else "?",
            "lead_time": (sc.get("PartSource", ixn.source[n], "FixedLeadTime")
                          if n in ixn.source else None),
            "yield": (sc.get("PartSource", ixn.source[n], "Yield")
                      if n in ixn.source else None),
            "onhand": ixn.onhand.get(n, 0.0),
        })
    links = []
    seen = set(order)
    for n in order:
        for m in g.edges_down.get(n, ()):
            if m in seen and (n, m) not in {(l["source"], l["target"]) for l in links}:
                links.append({"source": n, "target": m, "qty_per": qty_per.get((n, m))})
    return {"root": root, "depth": depth, "nodes": nodes, "links": links}


class BenchIn(BaseModel):
    preset: str = "medium"
    mutations: int = 12


@app.post("/api/benchmark")
def benchmark(body: BenchIn):
    if body.preset not in PRESETS:
        raise HTTPException(400, msg("data.unknown_preset", preset=body.preset))
    n_mut = max(1, min(int(body.mutations), 60))

    t0 = perf_counter()
    store = Store()
    create_tables(store)
    gen = generate(store, preset=body.preset)
    base = Scenario(store, name="bench-base")
    load_ms = round((perf_counter() - t0) * 1000, 2)

    ip = IncrementalPlanner(base, TODAY)
    ip.full()
    full_ms = ip.last["ms"]
    total_nodes = ip.last["total_nodes"]

    rnd = random.Random(1234)
    part_rows = base.rows("Part")
    dem_rows = base.rows("IndependentDemand")
    src_rows = base.rows("PartSource")
    work = base.branch("bench-what-if")
    wip = clone_planner(ip, work)

    incr = []
    for k in range(n_mut):
        if dem_rows and k % 3 == 2:
            idx = rnd.choice(dem_rows)
            table, col = "IndependentDemand", "Quantity"
            val = round(float(work.get(table, idx, col) or 1) * rnd.uniform(1.2, 2.5), 3)
            key = work.get(table, idx, "id")
        elif k % 3 == 1:
            idx = rnd.choice(src_rows)
            table, col = "PartSource", rnd.choice(["FixedLeadTime", "Yield"])
            cur = float(work.get(table, idx, col) or 0)
            val = (cur + rnd.randint(1, 20) if col == "FixedLeadTime"
                   else round(max(0.5, min(0.99, cur * rnd.uniform(0.9, 1.05))), 4))
            key = work.get(table, idx, "id")
        else:
            idx = rnd.choice(part_rows)
            table, col = "Part", "SafetyStock"
            cur = float(work.get(table, idx, col) or 0)
            val = round(cur + rnd.uniform(100, 5000), 3)
            key = work.get(table, idx, "id")
        stats = wip.apply_change(table, idx, col, val)
        incr.append({
            "mutation": f"{table}.{col} @ {key}",
            "dirty": stats.get("recomputed", 0),
            "recomputed": stats.get("recomputed", 0),
            "ms": stats.get("ms", 0.0),
        })

    avg_incr = sum(r["ms"] for r in incr) / len(incr) if incr else 0.0
    speedup = round(full_ms / avg_incr, 1) if avg_incr > 0 else None

    # memory as scenario count rises: each branch changes 10 cells
    mem_curve = []
    branches = []
    for n in range(1, 21):
        b = base.branch(f"mem-{n}")
        for _ in range(10):
            idx = rnd.choice(part_rows)
            b.set("Part", idx, "SafetyStock", rnd.uniform(1, 999))
        branches.append(b)
        if n in (1, 5, 10, 20):
            delta = sum(x.mem_bytes() for x in branches)
            mem_curve.append({
                "n": n,
                "mb": round(delta / 1048576, 4),
                "base_mb": round(store.mem_bytes() / 1048576, 2),
            })
    for b in branches:
        b.discard()
    work.discard()

    return {
        "preset": body.preset,
        "counts": store.counts(),
        "generate": gen,
        "load_ms": load_ms,
        "full_ms": full_ms,
        "nodes": total_nodes,
        "incr": incr,
        "avg_incr_ms": round(avg_incr, 3),
        "speedup": speedup,
        "scenarios_mem": mem_curve,
        "base_mem_mb": round(store.mem_bytes() / 1048576, 2),
    }


# ------------------------------------------------------- concurrent planning

def _shift_date(iso, days):
    from datetime import date, timedelta
    try:
        return (date.fromisoformat(str(iso)) + timedelta(days=days)).isoformat()
    except (TypeError, ValueError):
        return iso


# Each persona edits a different kind of field, so a demo run exercises several
# independent slices of the model at once rather than the same column N times.
PERSONAS = [
    ("阿凱 · 前段產能", "拉長晶圓前置時間", "PartSource", "FixedLeadTime",
     lambda cur, r: float(cur or 1) + r.randint(10, 30)),
    ("小雯 · 物料", "提高安全庫存水位", "Part", "SafetyStock",
     lambda cur, r: round(float(cur or 0) + r.uniform(500, 5000), 1)),
    ("Ken · 良率", "下修良率假設", "PartSource", "Yield",
     lambda cur, r: round(max(0.5, float(cur or 0.9) - r.uniform(0.05, 0.2)), 4)),
    ("Judy · 庫存", "盤出額外在庫", "OnHand", "Quantity",
     lambda cur, r: round(float(cur or 0) + r.uniform(1000, 20000), 1)),
    ("大維 · 業務", "放大一張客戶訂單", "IndependentDemand", "Quantity",
     lambda cur, r: round(float(cur or 1) * r.uniform(1.5, 3.0), 1)),
    ("Ruby · 排程", "縮小最小批量", "PartSource", "MinimumQty",
     lambda cur, r: round(max(1.0, float(cur or 100) * r.uniform(0.2, 0.6)), 1)),
    ("阿哲 · 採購", "延後一張訂單交期", "IndependentDemand", "DueDate",
     lambda cur, r: _shift_date(cur, r.randint(7, 45))),
    ("Mia · 製程", "調高 BOM 單位用量", "BillOfMaterial", "QuantityPer",
     lambda cur, r: round(float(cur or 1) * r.uniform(1.1, 2.0), 4)),
]


class ConcIn(BaseModel):
    planners: int = 4
    edits: int = 3


@app.post("/api/concurrent/demo")
def concurrent_demo(body: ConcIn):
    need_loaded()
    n_pl = max(2, min(int(body.planners), len(PERSONAS)))
    n_ed = max(1, min(int(body.edits), 6))

    base = ST.base
    base_ip = ST.planner(base.sid)
    before = base_ip.result().summary()
    full_ms = ST.full_ms or base_ip.last.get("ms", 0.0)

    rnd = random.Random(20261008)
    rows = {t: base.rows(t) for t in
            ("Part", "PartSource", "OnHand", "IndependentDemand", "BillOfMaterial")}
    # one source every PartSource-persona touches first, so the run also proves
    # two people can hold different values for the very same cell
    contested = rnd.choice(rows["PartSource"])

    crew = []
    for i in range(n_pl):
        owner, intent, table, col, fn = PERSONAS[i]
        sc = base.branch(f"{owner} 的規劃", owner=owner)
        crew.append({"sc": sc, "ip": clone_planner(base_ip, sc), "owner": owner,
                     "intent": intent, "table": table, "col": col, "fn": fn,
                     "edits": [], "cells": {}})

    rounds = []
    t0 = perf_counter()
    for r in range(n_ed):
        for i, m in enumerate(crew):          # round-robin: planners interleave
            table, col = m["table"], m["col"]
            if r == 0 and table == "PartSource":
                idx = contested
                if i < 2:
                    col = "FixedLeadTime"     # first two genuinely collide
            else:
                idx = rnd.choice(rows[table])
            cur = m["sc"].get(table, idx, col)
            val = m["fn"](cur, rnd) if col == m["col"] else float(cur or 1) + rnd.randint(5, 40)
            stats = m["ip"].apply_change(table, idx, col, val)
            key = m["sc"].get(table, idx, "id")
            m["cells"][(table, idx, col)] = val
            rec = {"table": table, "key": key, "col": col, "value": val,
                   "recomputed": stats.get("recomputed", 0), "ms": stats.get("ms", 0.0)}
            m["edits"].append(rec)
            rounds.append({"round": r + 1, "owner": m["owner"], "ms": rec["ms"],
                           "recomputed": rec["recomputed"], "col": col})
    wall_ms = round((perf_counter() - t0) * 1000, 2)

    # isolation: can anyone see a cell that somebody else changed?
    runs = []
    for i, m in enumerate(crew):
        saw = 0
        for j, other in enumerate(crew):
            if i == j:
                continue
            for (table, idx, col), val in other["cells"].items():
                if (table, idx, col) in m["cells"]:
                    continue                  # they edited it too; their own value wins
                if m["sc"].get(table, idx, col) != base.get(table, idx, col):
                    saw += 1
        s = m["ip"].result().summary()
        runs.append({
            "owner": m["owner"], "sid": m["sc"].sid, "intent": m["intent"],
            "edits": m["edits"], "planned": s["planned"], "late": s["late"],
            "max_late_days": s["max_late_days"],
            "delta_cells": m["sc"].delta_cells(),
            "mem_kb": round(m["sc"].mem_bytes() / 1024, 2),
            "isolated": saw == 0, "saw_others": saw,
        })

    after = base_ip.result().summary()
    base_unchanged = (before == after)
    total_delta_kb = round(sum(r["mem_kb"] for r in runs), 2)
    sum_incr = round(sum(r["ms"] for r in rounds), 2)

    for m in crew:
        m["sc"].discard()                     # the demo measures, it does not persist

    return {
        "base": {"nodes": len(base_ip.result().nodes), "full_ms": full_ms,
                 "planned": before["planned"], "late": before["late"]},
        "runs": runs,
        "rounds": rounds,
        "planners": n_pl, "edits_each": n_ed,
        "total_delta_mem_kb": total_delta_kb,
        "base_mem_mb": round(ST.store.mem_bytes() / 1048576, 2),
        "base_unchanged": base_unchanged,
        "wall_ms": wall_ms,
        "sum_incr_ms": sum_incr,
        "full_if_serial_ms": round(full_ms * n_pl * n_ed, 2),
        "contested_part": base.get("PartSource", contested, "id"),
    }


# ------------------------------------------------------------- architecture

_MODULES = [
    ("介面層", "app.py", "app.py", "FastAPI：HTTP 端點、情境登錄簿、每個情境一個暖的 planner"),
    ("介面層", "auth.py", "auth.py", "登入：使用者檔、pbkdf2 密碼雜湊、HMAC 簽章的 12 小時 token"),
    ("介面層", "persist.py", "persist.py", "SQLite 持久化：載入世代、情境中繼資料、可重放事件日誌、稽核"),
    ("引擎層", "engine/mrp.py", "engine/mrp.py", "逐期淨算、批量、前置時間位移、BOM 與轉撥展開"),
    ("引擎層", "engine/incremental.py", "engine/incremental.py", "髒節點傳播、拓樸序局部重算、比對後剪枝"),
    ("引擎層", "engine/ctp.py", "engine/ctp.py", "接單試算：開暫時分支、插需求、增量重算、丟棄"),
    ("核心層", "core/store.py", "core/store.py", "欄式記憶體儲存：一欄一個 list，列以整數索引"),
    ("核心層", "core/scenario.py", "core/scenario.py", "情境疊加差異：(表,欄)→{列:值}，讀取沿母鏈往上找"),
    ("核心層", "core/graph.py", "core/graph.py", "(料號,廠區) 相依圖與拓樸序，含回邊偵測"),
    ("資料層", "data/schema.py", "data/schema.py", "六張表的欄位定義"),
    ("資料層", "data/synth.py", "data/synth.py", "合成資料產生器，形狀與量級對齊實際供應網路"),
]


def _count_tests():
    """Number of test *cases* pytest would collect — a parametrised function
    counts once per case, so this matches `pytest -q` rather than undercounting.
    """
    import ast

    total = 0
    for f in sorted((ROOT / "tests").glob("test_*.py")):
        try:
            tree = ast.parse(f.read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not node.name.startswith("test_"):
                continue
            cases = 1
            for dec in node.decorator_list:
                call = dec if isinstance(dec, ast.Call) else None
                if call is None:
                    continue
                target = call.func
                name = getattr(target, "attr", getattr(target, "id", ""))
                if name != "parametrize" or len(call.args) < 2:
                    continue
                arg = call.args[1]
                if isinstance(arg, (ast.List, ast.Tuple)):
                    cases *= max(1, len(arg.elts))
            total += cases
    return total


def _loc(rel):
    f = ROOT / rel
    try:
        return sum(1 for _ in f.open(encoding="utf-8"))
    except OSError:
        return 0


@app.get("/api/arch")
def arch():
    import sys as _sys
    mods = [{"layer": layer, "name": name, "path": path, "loc": _loc(path), "role": role}
            for layer, name, path, role in _MODULES]
    html_loc = sum(_loc(f"static/{p.name}") for p in STATIC.glob("*.html"))
    n_tests = _count_tests()
    return {
        "modules": mods,
        "totals": {
            "python_loc": sum(m["loc"] for m in mods),
            "html_loc": html_loc,
            "tests": n_tests,
        },
        "runtime": {
            "python": f"{_sys.version_info.major}.{_sys.version_info.minor}.{_sys.version_info.micro}",
            "today": TODAY, "port": 8020, "deps": ["fastapi", "uvicorn"],
        },
        "counts": ST.counts,
        "loaded": ST.loaded,
        "preset": ST.preset,
        "base_mem_mb": round(ST.store.mem_bytes() / 1048576, 2) if ST.loaded else 0.0,
    }


@app.get("/concurrent")
def p_conc():
    return page("concurrent.html")


@app.get("/arch")
def p_arch():
    return page("arch.html")


# -------------------------------------------------------- demand / CASD

@app.get("/api/scenario/{sid}/casd")
def api_casd(sid: str, month: str = "", over_only: bool = False, limit: int = 200):
    need_loaded()
    from engine.demand import casd, totals
    from engine.mrp import get_index

    sc = ST.sc(sid)
    ST.planner(sid)                       # make sure the scenario has a warm plan
    rows = casd(sc, get_index(sc))
    months = sorted({r["month"] for r in rows})
    sel = rows
    if month:
        sel = [r for r in sel if r["month"] == month]
    if over_only:
        sel = [r for r in sel if r["over"] > 0]
    sel = sorted(sel, key=lambda r: (-r["over"], r["node"], r["month"]))
    return {
        "rows": sel[: max(1, min(limit, 2000))],
        "shown": min(len(sel), max(1, min(limit, 2000))),
        "matched": len(sel),
        "totals": totals(rows),
        "filtered_totals": totals(sel),
        "months": months,
        "unmapped": get_index(sc).conv.get("unmapped", []),
    }


@app.get("/api/scenario/{sid}/demand-chain")
def demand_chain(sid: str, product: str = ""):
    need_loaded()
    from engine.demand import month_due_date
    from engine.mrp import get_index

    sc = ST.sc(sid)
    ip = ST.planner(sid)
    ix = get_index(sc)

    if not sc.has_table("ProductToEDPart"):
        raise HTTPException(409, msg("demand.no_product_map"))

    node = ed_part = ed_site = None
    products = []
    for i in sc.rows("ProductToEDPart"):
        p = sc.get("ProductToEDPart", i, "Product")
        products.append(p)
        if p == product:
            ed_part = sc.get("ProductToEDPart", i, "EDPartName")
            ed_site = sc.get("ProductToEDPart", i, "EDPartSite")
            node = f"{ed_part}@{ed_site}"
    if node is None:
        return {"product": product, "unmapped": True, "ed_part": None,
                "customer_rows": [], "branches": [], "explode": [],
                "products": sorted(p for p in products if p)[:50]}

    customer_rows = []
    for i in sc.rows("ForecastDetail"):
        fnode = (f'{sc.get("ForecastDetail", i, "PartName")}@'
                 f'{sc.get("ForecastDetail", i, "PartSite")}')
        if fnode != node:
            continue
        customer_rows.append({
            "id": sc.get("ForecastDetail", i, "id"),
            "customer": sc.get("ForecastDetail", i, "CustomerId"),
            "month": str(sc.get("ForecastDetail", i, "Date"))[:7],
            "qty": float(sc.get("ForecastDetail", i, "Quantity") or 0),
        })
    customer_rows.sort(key=lambda r: (r["month"], r["customer"] or ""))

    ceiling = ix.forecast.get(node, {})
    _s = ix.source.get(node)
    yld = float(sc.get("PartSource", _s, "Yield") or 1.0) if _s is not None else 1.0

    branches = []
    for b in ix.boms.get(node, ()):
        comp = (f'{sc.get("BillOfMaterial", b, "ComponentName")}@'
                f'{sc.get("BillOfMaterial", b, "ComponentSiteValue")}')
        btype = sc.get("BillOfMaterial", b, "Type")
        ratio = (float(sc.get("BillOfMaterial", b, "OptionRatio") or 100.0)
                 if btype == "Planning" else 100.0)
        branches.append({
            "component": comp,
            "bom_type": btype,
            "option_ratio": ratio,
            "qty_per": float(sc.get("BillOfMaterial", b, "QuantityPer") or 0.0),
            "bom_id": sc.get("BillOfMaterial", b, "id"),
        })

    explode = []
    for m in sorted(ceiling):
        for br in branches:
            explode.append({
                "node": br["component"], "month": m,
                "qty": round(ceiling[m] / max(yld, 1e-9) * br["qty_per"]
                             * br["option_ratio"] / 100.0, 3),
                "due": month_due_date(m),
            })

    res = ip.result()
    actual = []
    for br in branches:
        nr = res.nodes.get(br["component"])
        actual.append({
            "node": br["component"],
            "planned_qty": round(sum(p["qty"] for p in nr.planned), 3) if nr else 0.0,
            "planned_orders": len(nr.planned) if nr else 0,
        })

    return {
        "product": product, "unmapped": False,
        "ed_part": ed_part, "site": ed_site, "node": node, "yield": yld,
        "customer_rows": customer_rows,
        "ceiling": [{"month": m, "qty": ceiling[m]} for m in sorted(ceiling)],
        "branches": branches, "explode": explode, "actual": actual,
        "casd": res.nodes[node].casd if node in res.nodes else [],
    }


class CustDemandIn(BaseModel):
    customer: str = ""
    product: str
    month: str
    qty: float


def _add_demand(sc, ip, sid, customer, product, month, qty, row_id=None):
    """Insert one customer demand row and replan its node (shared by the
    endpoint and the §46 replay, which passes the original row_id)."""
    from engine.demand import month_due_date

    if not sc.has_table("ForecastDetail"):
        raise HTTPException(409, msg("demand.no_forecast_table"))
    month = str(month)[:7]
    if len(month) != 7 or month[4] != "-":
        raise HTTPException(400, msg("demand.month_format"))
    try:
        qty = float(qty)
    except (TypeError, ValueError):
        raise HTTPException(400, msg("demand.qty_number"))
    target = None
    for i in sc.rows("ProductToEDPart"):
        if sc.get("ProductToEDPart", i, "Product") == product:
            target = (sc.get("ProductToEDPart", i, "EDPartName"),
                      sc.get("ProductToEDPart", i, "EDPartSite"))
            break
    if target is None:
        raise HTTPException(404, msg("demand.product_unmapped", product=product))
    row = {"id": row_id or f"FC-{sid}-{len(sc.rows('ForecastDetail'))+1}-{month}",
           "Category": "CASD", "CustomerId": customer, "CustomerSite": "HQ",
           "PartName": target[0], "PartSite": target[1],
           "Date": month_due_date(month), "Quantity": qty,
           "DemandType": "CASD"}
    idx = sc.insert("ForecastDetail", row)
    node = sc.node_key_for("ForecastDetail", idx)
    if node is None:
        sc.delete("ForecastDetail", idx)
        raise HTTPException(404, msg("demand.no_node"))
    try:
        ip.invalidate({node})
        stats = ip.recompute()
    except Exception as e:                      # noqa: BLE001 - take the row back out
        sc.delete("ForecastDetail", idx)
        ip.invalidate({node})
        ip.recompute()
        raise HTTPException(400, msg("demand.rolled_back", error=e))
    return row, node, stats, month


@app.post("/api/scenario/{sid}/customer-demand")
def add_customer_demand(sid: str, body: CustDemandIn, request: Request):
    need_loaded()
    sc, ip = ST.sc(sid), ST.planner(sid)
    u = _writable(request, sc)                  # same rule as /change
    row, node, stats, month = _add_demand(sc, ip, sid, body.customer or msg("demand.default_customer"),
                                          body.product,
                                          body.month, body.qty)
    _log_change(sid, u["username"], "ForecastDetail", row["id"], "Quantity",
                None, row["Quantity"], stats.get("recomputed", 0), kind="demand",
                extra={"customer": body.customer, "product": body.product, "month": month,
                       "qty": row["Quantity"], "row_id": row["id"], "node": node})
    _audit(u["username"], "change", msg("audit.demand", _lang="en", customer=row["CustomerId"],
                                        product=body.product, month=month, qty=row["Quantity"], node=node),
           sid=sid)
    return {
        "added": row, "node": node,
        "dirty": [node],                       # same shape as /change
        "recomputed": stats.get("recomputed", 0),
        "total_nodes": stats.get("total_nodes", 0),
        "ms": stats.get("ms", 0.0),
        "summary": summary(sid),
    }


@app.get("/demand")
def p_demand():
    return page("demand.html")


# ----------------------------------------------------- tables / data browser

def _table_rows_input(sc, name, cols, q, sort, desc, offset, limit):
    idxs = sc.rows(name)
    rows = [[sc.get(name, i, c) for c in cols] for i in idxs]
    if q:
        needle = q.strip().lower()
        rows = [r for r in rows
                if any(needle in str(v).lower() for v in r if v is not None)]
    if sort in cols:
        k = cols.index(sort)

        def key(r):
            v = r[k]
            return (v is None, v if isinstance(v, (int, float)) else str(v))

        rows.sort(key=key, reverse=bool(desc))
    total = len(rows)
    return rows[offset:offset + limit], total


def _table_meta(name):
    """Registry meta of a table, or the meta synthesised for a derived table
    (§67.6); None when neither exists."""
    from data.registry import TABLES

    meta = TABLES.get(name)
    if meta is not None:
        return meta
    d = dvt.get(name)
    if d is None:
        return None
    return dvt.meta_of(d, _derived_key_hint(d))


@app.get("/api/tables")
def api_tables(request: Request, sid: str = "s0"):
    need_loaded()
    from core.scenario import DECISION_TABLES
    from data.registry import LAYERS, TABLES
    from engine.calc_tables import COLUMNS as CALC_COLS

    sc = ST.sc(sid)
    admin = is_admin(user_of(request))
    out = []
    for name, meta in TABLES.items():
        n = None
        if meta["layer"] == "calculated":
            n = None                       # counted lazily; materialising is not free
        elif sc.has_table(name):
            n = len(sc.rows(name))
        out.append({**meta, "name": name, "rows": n,
                    "whatif": meta["layer"] == "input",
                    # §63: the decision tables are engine output -- the what-if
                    # endpoints reject them and worksheets expose no editable
                    # column; the flag lets the UI drop its "edit in a
                    # scenario" hints (whatif itself stays layer-derived)
                    "engine_output": name in DECISION_TABLES,
                    # §53: bilingual label/desc objects; zh / desc_zh stay strings for the PoC pages
                    "label": bilabel(meta["en"], meta["zh"]),
                    "desc": bilabel(meta["desc_en"], meta["desc"]),
                    "desc_zh": meta["desc"],
                    "columns": (CALC_COLS.get(name) if meta["layer"] == "calculated"
                                else (sc.store.tables[name].colnames
                                      if sc.has_table(name) else []))})
    # §67.4: derived tables; an invisible one is listed for admins only
    for d in sorted(dvt.all_defs(), key=lambda x: x["id"]):
        if not d["visible"] and not admin:
            continue
        meta = _table_meta(d["id"])
        try:
            cols, rows = _derived_materialize(sc, sid, d)
            n, cols = len(rows), list(cols)
        except HTTPException:
            n, cols = None, []
        out.append({**meta, "name": d["id"], "rows": n, "whatif": False, "engine_output": False,
                    "label": bilabel(meta["en"], meta["zh"]),
                    "desc": bilabel(meta["desc_en"], meta["desc"]),
                    "desc_zh": meta["desc"], "columns": cols})
    layers = {k: {**v, "label": bilabel(v["en"], v["zh"]), "desc": bilabel(v["desc_en"], v["desc"]),
                  "desc_zh": v["desc"], "persist": bilabel(v["persist_en"], v["persist"]),
                  "persist_zh": v["persist"]}
              for k, v in LAYERS.items()}
    return {"layers": layers, "tables": out, "sid": sid}


@app.get("/api/table/{name}")
def api_table(name: str, sid: str = "s0", offset: int = 0, limit: int = 50,
              q: str = "", sort: str = "", desc: bool = False, owner: str = ""):
    need_loaded()
    from data.registry import ENUMS
    from engine.calc_tables import OWNER, PeggingTooLarge, materialize

    meta = _table_meta(name)
    if meta is None:
        raise HTTPException(404, msg("data.unknown_table", table=name))
    sc = ST.sc(sid)
    offset = max(0, int(offset))
    limit = max(1, min(int(limit), 500))

    if meta["layer"] == "derived":
        # §67.6: q / sort / paging over the materialised rows
        d = dvt.get(name)
        cols, all_rows = _derived_materialize(sc, sid, d)
        rows, total = dvt.page_rows(cols, all_rows, q, sort, desc, offset, limit)
        meta = {**meta, "key": dvt.default_key(d, cols)}
    elif meta["layer"] == "calculated":
        try:
            rows, total, cols = materialize(sc, ST.planner(sid), name,
                                            limit=limit, offset=offset, q=q,
                                            sort=sort or None, desc=desc, owner=owner)
        except PeggingTooLarge as e:
            raise HTTPException(400, msg("pegging.too_large", nodes=e.args[0] if e.args else "?"))
    else:
        if not sc.has_table(name):
            raise HTTPException(409, msg("data.table_missing", table=name))
        cols = sc.store.tables[name].colnames
        rows, total = _table_rows_input(sc, name, cols, q, sort, desc, offset, limit)

    out = {
        "name": name, "layer": meta["layer"], "zh": meta["zh"],
        "desc": meta["desc"], "editable": meta["editable"],
        "persisted": meta["persisted"], "key": meta["key"],
        "columns": cols, "rows": rows, "total": total,
        "offset": offset, "limit": limit,
        "enums": {c: ENUMS[(name, c)] for c in cols if (name, c) in ENUMS},
    }
    if name in OWNER:
        # §78.3: owner-filtered -- say what the owner is, and that none was given
        out["owner"] = {"ref": OWNER[name], "value": owner}
        if not owner.strip():
            out["note"] = msg("pegging.owner_required", table=name, owner=OWNER[name])
    return out


# --------------------------------------------------------------------------
# §78: availability (Maestro's CTP after netting) and owner-filtered pegging
# --------------------------------------------------------------------------

def _availability(sid):
    from engine import available

    sc, ip = ST.sc(sid), ST.planner(sid)
    return available.compute(sc, ip.result(), ip.today), sc


@app.get("/api/scenario/{sid}/available")
def api_available(sid: str, demands: str = "", q: str = "", late_only: bool = False, limit: int = 200):
    """§78.2: per independent demand, the available date the bottom-up pass
    gives, the on-time quantity and the gating part. ``demands`` limits it to
    those ids; ``q`` filters on demand / part / site / gating part."""
    need_loaded()
    av, _sc = _availability(sid)
    ids = [d.strip() for d in demands.split(",") if d.strip()]
    rows = av.summary_rows(ids or None)
    if q.strip():
        needle = q.strip().lower()
        rows = [r for r in rows if any(needle in str(r.get(k) or "").lower()
                                       for k in ("demand", "part", "site", "gating_part", "node"))]
    if late_only:
        rows = [r for r in rows if r["available_date"] is None or r["late_days"]]
    rows.sort(key=lambda r: (-(r["late_days"] if r["late_days"] is not None else 10 ** 6), r["due"], r["demand"]))
    total = len(rows)
    limit = max(1, min(int(limit), 2000))
    late = sum(1 for r in av.tops.values() if r["available_date"] is None or r["late_days"])
    return {"rows": rows[:limit], "total": total, "demands": len(av.tops), "late_demands": late, "ms": av.ms}


@app.get("/api/scenario/{sid}/available/demand")
def api_available_demand(sid: str, id: str):
    """§78.3 owner = IndependentDemand: the demand's availability, every supply
    it consumed at every level (WhereConsumedForDemand) and its late supplies."""
    need_loaded()
    from engine import available

    av, _sc = _availability(sid)
    if id not in av.tops:
        raise HTTPException(404, msg("data.row_not_found", table="IndependentDemand", key_col="id", key=id))
    rows = available.consumed_for_demand(av, [id])
    return {"demand": av.tops[id], "consumed": rows, "late": [r for r in rows if r["late"]]}


@app.get("/api/scenario/{sid}/available/supply")
def api_available_supply(sid: str, node: str, supply: str = ""):
    """§78.3 owner = Part@Site: which top demands each supply of ``node`` (or
    only ``supply``) ends up serving, with the node's supplies and allotments."""
    need_loaded()
    from engine import available

    av, _sc = _availability(sid)
    sups = []
    for (n, ref), s in sorted(av.supplies.items()):
        if n != node or (supply and ref != supply):
            continue
        sups.append({"ref": ref, "kind": s.kind, "qty": s.qty,
                     "segments": [{"date": g.avail, "qty": g.qty} for g in s.segs]})
    return {"node": node, "supplies": sups, "rows": available.where_consumed(av, node, supply or None)}


class CellIn(BaseModel):
    sid: str = "s0"
    key: str
    col: str
    value: object = None


@app.post("/api/table/{name}/cell")
def api_table_cell(name: str, body: CellIn, request: Request):
    need_loaded()
    from data.registry import ENUMS, TABLES

    meta = TABLES.get(name)
    if meta is None:
        raise HTTPException(404, msg("data.unknown_table", table=name))
    if not meta["editable"]:
        raise HTTPException(403, msg("data.not_editable", table=name, layer=meta["layer"]))
    # a control row steers the engine for everybody, so only an admin may touch it
    u = require_admin(request) if meta["layer"] == "control" else user_of(request)
    sc, ip = ST.sc(body.sid), ST.planner(body.sid)
    if not sc.has_table(name):
        raise HTTPException(409, msg("data.table_missing", table=name))
    cols = sc.store.tables[name].colnames
    if body.col not in cols:
        raise HTTPException(400, msg("data.no_column", table=name, col=body.col))
    value = body.value
    if name == _GROUP_TABLE:
        # §60.5: the generic route obeys the same rules as PATCH product-groups:
        # the key columns are locked and every other cell is validated
        if body.col in ("id", "value"):
            raise HTTPException(400, msg("groups.col_locked", col=body.col))
        value = _group_value(body.col, value)
    elif meta["layer"] == "control":
        # §61.3: a knob column is validated by its registered kind
        value = _knob_value(name, body.col, value)
    allowed = ENUMS.get((name, body.col))
    if allowed and value not in allowed:
        raise HTTPException(400, msg("data.enum_only", col=body.col, allowed=", ".join(allowed)))

    idx = None
    keycol = meta["key"]
    for i in sc.rows(name):
        if str(sc.get(name, i, keycol)) == str(body.key):
            idx = i
            break
    if idx is None:
        raise HTTPException(404, msg("data.row_not_found", table=name, key_col=keycol, key=body.key))

    before = sc.get(name, idx, body.col)
    stats = ip.apply_change(name, idx, body.col, value)
    propagated = _propagate_down(sc, ip.last_recomputed)
    _log_change(body.sid, u["username"], name, body.key, body.col, before,
                sc.get(name, idx, body.col), stats.get("recomputed", 0))
    _audit(u["username"], "control" if meta["layer"] == "control" else "change",
           f"{name}.{body.col} @ {body.key} = {value!r}", sid=body.sid)
    return {
        "table": name, "key": body.key, "col": body.col,
        "before": before, "after": sc.get(name, idx, body.col),
        "recomputed": stats.get("recomputed", 0),
        "total_nodes": stats.get("total_nodes", 0),
        "ms": stats.get("ms", 0.0),
        "summary": summary(body.sid),
        "propagated": propagated,
    }


# DB edition: control documents live in MariaDB (dbfs.files), seeded from data/
CONTROL_FILE = dbfs.DbPath("control.json")
# section 75: format 2 = GlobalSetting.multi_level_search_rule is a live switch
CONTROL_FORMAT = 2


def control_file_for(preset=None):
    """Section 69.2: the synthetic presets share data/control.json; every
    registered data set keeps its own data/control.<name>.json so settings made
    on real data survive a reload without touching the presets' file."""
    preset = preset if preset is not None else ST.preset
    if preset in DATASETS:
        return CONTROL_FILE.with_name(f"control.{preset}.json")
    return CONTROL_FILE


def _saved_control_tables(path):
    """{table: [row dicts]} of a saved control file, {} when absent/unreadable."""
    import json
    try:
        blob = json.loads(dbfs.as_path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    tables = blob.get("tables", {}) if isinstance(blob, dict) else {}
    return {k: [r for r in v if isinstance(r, dict)] for k, v in tables.items() if isinstance(v, list)}


@app.get("/api/control/status")
def control_status():
    import json
    from data.registry import CONTROL_SCHEMA

    cfile = control_file_for()
    info = {"exists": cfile.exists(), "path": str(cfile),
            "saved_at": None, "rows": 0, "tables": list(CONTROL_SCHEMA)}
    if cfile.exists():
        try:
            blob = json.loads(cfile.read_text(encoding="utf-8"))
            info["saved_at"] = blob.get("saved_at")
            info["rows"] = sum(len(v) for v in blob.get("tables", {}).values())
        except (OSError, ValueError) as e:
            info["error"] = str(e)
    return info


@app.post("/api/control/save")
def control_save(request: Request):
    from data.registry import CONTROL_SCHEMA

    need_loaded()
    u = require_admin(request)
    sc = ST.base
    blob = {"saved_at": _now(), "format": CONTROL_FORMAT, "tables": {}}
    n = 0
    for name in CONTROL_SCHEMA:
        if not sc.has_table(name):
            continue
        rows = [sc.row_dict(name, i) for i in sc.rows(name)]
        blob["tables"][name] = rows
        n += len(rows)
    cfile = control_file_for()
    cfile.parent.mkdir(exist_ok=True)
    cfile.write_text(json.dumps(blob, ensure_ascii=False, indent=1), encoding="utf-8")
    _audit(u["username"], "control", msg("audit.control_save", _lang="en", n=n))
    return {"saved": n, "path": str(cfile), "saved_at": blob["saved_at"]}


def apply_saved_control(store, path=None):
    """Overlay the saved control file (data/control.json, or the data set's
    own file, section 69.2) onto the freshly seeded control tables.

    §60.5: for ``ProductGroup`` the file is authoritative. seed_control has
    just re-created one row per ``Part.ProductGroup1`` value, so a group the
    admin deleted (and saved) would otherwise come back on every reload;
    rows the saved table does not list are dropped again, ``default`` never.
    Runs on the bare store before any scenario exists, so row indices may
    still move."""
    import json
    from data.registry import ENUMS, PRODUCT_GROUP_DEFAULT_ID, drop_rows

    path = dbfs.as_path(path) if path is not None else CONTROL_FILE
    if not path.exists():
        return 0
    try:
        blob = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    n = 0
    tables = blob.get("tables", {})
    if not isinstance(tables, dict):
        return 0

    from data.knobs import knobs_for_table

    specs = {(t, k.column): k for t in store.tables for k in knobs_for_table(t)}

    def stale(name, c, v):
        # §62: a value saved under an older value list of the knob (the
        # registry's lists changed in v15) is not applied; the seeded default
        # stays and the Algorithms page shows what the engine actually reads.
        # §63 review: int knobs must be whole numbers inside their bounds and
        # text / list knobs plain strings, or the saved cell is stale as well.
        if v in (None, ""):
            return False
        allowed = ENUMS.get((name, c))
        if allowed:
            return v not in allowed
        spec = specs.get((name, c))
        if spec is None:
            return False
        if spec.kind == "int":
            if isinstance(v, bool):
                return True
            try:
                f = float(v)
            except (TypeError, ValueError):
                return True
            lo, hi = spec.values or (None, None)
            return f != int(f) or (lo is not None and not (lo <= f <= hi))
        if spec.kind == "number":
            if isinstance(v, bool):
                return True
            try:
                f = float(v)
            except (TypeError, ValueError):
                return True
            return f != f or f in (float("inf"), float("-inf"))
        if spec.kind in ("text", "list"):
            return not isinstance(v, (str, int, float))
        return False

    # section 75: before control format 2 GlobalSetting.multi_level_search_rule
    # was a reference-only column seeded Ignore; it is a live switch now
    # (PerPart / Use / Ignore), so an old file's Ignore is the dead seed and
    # must not switch every part's search off
    legacy = int(blob.get("format") or 1) < CONTROL_FORMAT

    def dead(name, c, v):
        return legacy and name == "GlobalSetting" and c == "multi_level_search_rule" and v == "Ignore"

    for name, rows in tables.items():
        if name not in store.tables or not isinstance(rows, list):
            continue
        t = store.table(name)
        for row in rows:
            if not isinstance(row, dict):
                continue
            idx = t.idx_of(row.get("id"))
            if idx is None:
                t.append({c: (None if stale(name, c, v) or dead(name, c, v) else v) for c, v in row.items()})
            else:
                for c, v in row.items():
                    if c in t.colnames and not stale(name, c, v) and not dead(name, c, v):
                        t.set(idx, c, v)
            n += 1
    saved = tables.get(_GROUP_TABLE)
    if isinstance(saved, list) and _GROUP_TABLE in store.tables:
        keep = {str(r.get("id")) for r in saved if isinstance(r, dict) and r.get("id") is not None}
        keep.add(PRODUCT_GROUP_DEFAULT_ID)
        t = store.table(_GROUP_TABLE)
        drop_rows(t, [i for i in range(t.n) if str(t.get(i, "id")) not in keep])
    return n


# ------------------------------------------------ algorithm knobs (§61.5)

KNOBS_CATALOG_FILE = ROOT / "data" / "knobs_catalog.json"


def _knob_current(sc, spec):
    """§61.5 "current": the control rows' values of the knob's column keyed by
    row id, the single row's value for ConversionPolicy / GlobalSetting, or
    "per part" for a knob that lives on an input table."""
    from data.knobs import CONTROL_TABLES

    meta = CONTROL_TABLES.get(spec.table)
    if meta is None:
        return "per part"
    if sc is None or not sc.has_table(spec.table):
        return None
    if meta.single:
        for i in sc.rows(spec.table):
            if str(sc.get(spec.table, i, "id")) == "default":
                return sc.get(spec.table, i, spec.column)
        rows = list(sc.rows(spec.table))
        return sc.get(spec.table, rows[0], spec.column) if rows else None
    out = {}
    for i in sc.rows(spec.table):
        key = sc.get(spec.table, i, "id")
        if key is not None:
            out[str(key)] = sc.get(spec.table, i, spec.column)
    return dict(sorted(out.items(), key=lambda kv: (kv[0] != "default", kv[0])))


def _knob_value(table, col, value):
    """Validate / canonicalise one control cell by its knob's kind (section
    61.3): int -> whole number inside (min, max); number -> finite float;
    date -> YYYY-MM-DD or blank; enum / yn are stripped (yn upper-cased, like
    _group_value) and then checked against ENUMS by the caller; list / text
    pass as strings. Unknown columns pass through."""
    from data.knobs import knobs_for_table

    spec = next((k for k in knobs_for_table(table) if k.column == col), None)
    if spec is None:
        return value
    if spec.kind in ("enum", "yn"):
        v = str(value if value is not None else "").strip()
        if spec.kind == "yn":
            v = v.upper()
        else:
            # an enum value typed in the wrong case is still that value
            hit = next((a for a in spec.allowed() if a.lower() == v.lower()), None)
            v = hit if hit is not None else v
        return v
    if spec.kind in ("int", "number"):
        if isinstance(value, bool):
            raise HTTPException(400, msg("value.not_number", col=col, value=value))
        try:
            f = float(value)
        except (TypeError, ValueError):
            raise HTTPException(400, msg("value.not_number", col=col, value=value))
        if f != f or f in (float("inf"), float("-inf")):
            raise HTTPException(400, msg("value.not_number", col=col, value=value))
        if spec.kind == "int":
            if f != int(f):
                raise HTTPException(400, msg("value.not_number", col=col, value=value))
            f = int(f)
            lo, hi = spec.values or (None, None)
            if lo is not None and not (lo <= f <= hi):
                raise HTTPException(400, msg("knobs.out_of_range", col=col, lo=lo, hi=hi))
        return f
    if spec.kind == "date":
        if value in (None, ""):
            return None
        try:
            date.fromisoformat(str(value))
        except ValueError:
            raise HTTPException(400, msg("value.not_date", col=col, value=value))
        return str(value)
    if spec.kind in ("list", "text"):
        return "" if value is None else str(value)
    return value


@app.get("/api/knobs")
def api_knobs(sid: str = "s0"):
    """§61.5: the registry by family, every knob with its current value summary
    (from the base scenario unless ``sid`` names another one), plus counts."""
    from data import knobs as _knobs

    sc = None
    if ST.loaded:
        sc = ST.scenarios.get(sid) or ST.base
    families = []
    for fam in _knobs.by_family():
        items = []
        for spec in fam["knobs"]:
            d = spec.to_dict()
            d["current"] = _knob_current(sc, spec)
            items.append(d)
        families.append({"id": fam["id"], "en": fam["en"], "zh": fam["zh"],
                         "counts": fam["counts"], "knobs": items})
    return {"families": families, "counts": _knobs.counts(), "total": len(_knobs.KNOBS),
            "loaded": ST.loaded, "sid": sc.sid if sc is not None else None}


@app.get("/api/attributes/rules")
def api_attribute_rules(sid: str = "s0"):
    """Section 74.5: every AttributeMap row as the engine parses it (kind,
    weight, what it is used for, usable or not and why), for the scenario
    ``sid`` (default the base)."""
    from engine.mrp import get_index
    from engine.passes.attributes import all_rules

    if not ST.loaded:
        return {"rules": [], "usable": 0, "sid": None}
    sc = ST.scenarios.get(sid) or ST.base
    ix = get_index(sc)
    rules = [r.to_dict() for r in all_rules(sc, ix.ctl)]
    return {"rules": rules, "usable": sum(1 for r in rules if r["usable"]), "sid": sc.sid}


@app.get("/api/knobs/catalog")
def api_knobs_catalog():
    """§61.5: data/knobs_catalog.json as is (name / family / kind / values /
    our_knob per Maestro mechanism; read-only)."""
    if not KNOBS_CATALOG_FILE.exists():
        raise HTTPException(404, msg("knobs.catalog_missing"))
    try:
        return json.loads(KNOBS_CATALOG_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise HTTPException(500, msg("knobs.catalog_bad", error=str(e)))


# ------------------------------------------------ product groups (§60.5, admin)

_GROUP_PATH = "/api/control/product-groups"
_GROUP_TABLE = "ProductGroup"
# Row-level edits are logged as ordinary "change" events whose col names the
# operation (the event store's kinds are fixed); _replay_change dispatches them.
_GROUP_ROW_OPS = ("insert", "delete", "example")


def _group_replay(sc, key, col, value):
    """§46 replay of a logged ProductGroup row operation."""
    if col == "insert":
        _group_add_core(sc, value if isinstance(value, dict) else {"id": key})
    elif col == "delete":
        _group_delete_core(sc, str(key))
    else:
        _group_example_core(sc)
    return None, value, {}


def _group_rows(sc):
    """{group id: row idx} of the ProductGroup table as ``sc`` sees it."""
    out = {}
    for i in sc.rows(_GROUP_TABLE):
        gid = sc.get(_GROUP_TABLE, i, "id")
        if gid is not None:
            out[str(gid)] = i
    return out


def _replan_groups(sc, include_self=True):
    """A ProductGroup row changed in ``sc``: any node may now read a different
    profile, so replan the whole graph of ``sc`` (unless the planner already
    did) and of every scenario below it -- the same parent-wins propagation a
    commit does. Returns the per-scenario stats."""
    out = []
    targets = ([sc] if include_self else []) + sc.descendants()
    for target in targets:
        ip = ST.planners.get(target.sid)
        if ip is None or ip.res is None:
            continue
        ip.invalidate(set(ip.graph.nodes))
        stats = ip.recompute()
        out.append({"sid": target.sid, "owner": target.owner, "name": target.name,
                    "recomputed": stats.get("recomputed", 0), "ms": stats.get("ms", 0.0)})
    return out


def _group_add_core(sc, row):
    """Insert one complete ProductGroup row (no-op when the id exists) and replan."""
    from data.registry import product_group_row

    gid = str((row or {}).get("id") or "").strip()
    if not gid or gid in _group_rows(sc):
        return None, []
    full = product_group_row(gid, row, description=row.get("description"))
    idx = sc.insert(_GROUP_TABLE, full)
    return idx, _replan_groups(sc)


def _group_delete_core(sc, gid):
    rows = _group_rows(sc)
    if gid not in rows:
        return False, []
    sc.delete(_GROUP_TABLE, rows[gid])
    return True, _replan_groups(sc)


def _group_example_core(sc):
    """Write the §60.5 example profiles: every switch column of the six groups
    becomes default + example (rows that do not exist are created). Cells are
    written straight into the scenario and the graph replanned once."""
    from data.registry import PRODUCT_GROUP_DEFAULTS, PRODUCT_GROUP_EXAMPLE, product_group_row

    rows = _group_rows(sc)
    inserted, cells = [], 0
    for gid, vals in PRODUCT_GROUP_EXAMPLE.items():
        full = product_group_row(gid, vals)
        idx = rows.get(gid)
        if idx is None:
            sc.insert(_GROUP_TABLE, full)
            inserted.append(gid)
            continue
        for col in PRODUCT_GROUP_DEFAULTS:
            if sc.get(_GROUP_TABLE, idx, col) != full[col]:
                sc.set(_GROUP_TABLE, idx, col, full[col])
                cells += 1
    propagated = _replan_groups(sc)
    return {"written": len(PRODUCT_GROUP_EXAMPLE), "inserted": inserted, "cells": cells,
            "propagated": propagated}


def _group_value(col, value):
    """Validate / canonicalise one ProductGroup cell for PATCH (ENUMS, lists,
    the horizon); raises HTTPException(400) like the generic cell endpoint."""
    from data.registry import ENUMS, PRODUCT_GROUP_LIST_COLS, split_list

    allowed = ENUMS.get((_GROUP_TABLE, col))
    if allowed:
        v = str(value if value is not None else "").strip().upper()
        if v not in allowed:
            raise HTTPException(400, msg("data.enum_only", col=col, allowed=", ".join(allowed)))
        return v
    if col in PRODUCT_GROUP_LIST_COLS:
        if value is None:
            return ""
        if not isinstance(value, (str, list, tuple)):
            raise HTTPException(400, msg("groups.bad_list", col=col, value=value))
        items = value if isinstance(value, (list, tuple)) else str(value).split(",")
        toks = []
        for it in items:
            if not isinstance(it, str) or "\n" in it or len(it.strip()) > 64:
                raise HTTPException(400, msg("groups.bad_list", col=col, value=value))
            t = it.strip()
            if t and t.lower() not in split_list(toks):
                toks.append(t)
        return ",".join(toks)
    if col == "horizon_months":
        # a JSON 1e999 parses to inf, and int(inf) raises OverflowError; nan
        # and bool are not horizons either
        try:
            if isinstance(value, bool):
                raise TypeError(value)
            f = float(value)
            if not math.isfinite(f):
                raise ValueError(value)
            h = int(f)
        except (TypeError, ValueError, OverflowError):
            raise HTTPException(400, msg("value.not_number", col=col, value=value))
        return max(1, min(36, h))
    return "" if value is None else str(value)


def _group_sum(propagated, key="recomputed"):
    return sum(p.get(key, 0) for p in propagated)


@app.get(_GROUP_PATH)
def product_groups_get():
    need_loaded()
    from data.registry import CONTROL_SCHEMA, ENUMS, PRODUCT_GROUP_EXAMPLE, product_group_row
    from engine.mrp import get_index

    sc = ST.base
    cols = CONTROL_SCHEMA[_GROUP_TABLE]
    rows = [sc.row_dict(_GROUP_TABLE, i) for i in sc.rows(_GROUP_TABLE)]
    rows.sort(key=lambda r: (r.get("id") != "default", str(r.get("id"))))
    ix = get_index(sc)
    fcat = ix.ctl.get("ForecastCategory") or {}

    def distinct(table, col):
        if not sc.has_table(table):
            return []
        return sorted({str(sc.get(table, i, col)) for i in sc.rows(table)
                       if sc.get(table, i, col) not in (None, "")})

    counts = {}
    for node in ix.part:
        g = ix.group_of(node)
        counts[g] = counts.get(g, 0) + 1
    return {
        "rows": rows, "columns": cols,
        "enums": {c: ENUMS[(_GROUP_TABLE, c)] for c in cols if (_GROUP_TABLE, c) in ENUMS},
        "choices": {
            "forecast_categories": sorted(v for v, r in fcat.items() if r.get("role") == "demand"),
            "ceiling_categories": sorted(v for v, r in fcat.items() if r.get("role") == "ceiling"),
            "onhand_types": distinct("OnHand", "Type"),
            "sr_types": distinct("ScheduledReceipt", "Type"),
        },
        "node_counts": counts,
        "example": {gid: product_group_row(gid, vals) for gid, vals in PRODUCT_GROUP_EXAMPLE.items()},
    }


class GroupIn(BaseModel):
    id: str = ""
    copy_from: Optional[str] = None


# §60.5 group id rule: it has to survive as a URL path segment of
# DELETE / PATCH {gid}, so no slash, no control characters, bounded length,
# and never a word that is itself a route below _GROUP_PATH.
_GROUP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.\-]{0,63}$")
_GROUP_RESERVED = frozenset({"example"})


def _group_id(raw):
    gid = str(raw or "").strip()
    if not gid:
        raise HTTPException(400, msg("groups.id_empty"))
    if not _GROUP_ID_RE.match(gid) or gid.lower() in _GROUP_RESERVED:
        shown = gid if len(gid) <= 40 else gid[:37] + "..."
        raise HTTPException(400, msg("groups.bad_id", id=shown))
    return gid


@app.post(_GROUP_PATH)
def product_groups_add(body: GroupIn, request: Request):
    need_loaded()
    from data.registry import product_group_row

    u = require_admin(request)
    sc = ST.base
    t0 = perf_counter()
    gid = _group_id(body.id)
    rows = _group_rows(sc)
    if gid in rows:
        raise HTTPException(400, msg("groups.exists", id=gid))
    src = (body.copy_from or "").strip() or None
    if src is not None and src not in rows:
        raise HTTPException(404, msg("groups.not_found", id=src))
    values = sc.row_dict(_GROUP_TABLE, rows[src]) if src else {}
    row = product_group_row(gid, values)
    idx, propagated = _group_add_core(sc, row)
    recomputed = _group_sum(propagated)
    _log_change(sc.sid, u["username"], _GROUP_TABLE, gid, "insert", None,
                sc.row_dict(_GROUP_TABLE, idx), recomputed)
    _audit(u["username"], "control",
           msg("audit.group_add", _lang="en", id=gid, source=src or "default"), sid=sc.sid)
    return {**sc.row_dict(_GROUP_TABLE, idx), "recomputed": recomputed, "propagated": propagated,
            "ms": round((perf_counter() - t0) * 1000, 2)}


@app.post(_GROUP_PATH + "/example")
def product_groups_example(request: Request):
    need_loaded()
    u = require_admin(request)
    sc = ST.base
    t0 = perf_counter()
    out = _group_example_core(sc)
    recomputed = _group_sum(out["propagated"])
    _log_change(sc.sid, u["username"], _GROUP_TABLE, "example", "example", None, out["written"],
                recomputed, extra={"inserted": out["inserted"]})
    _audit(u["username"], "control", msg("audit.group_example", _lang="en", n=out["written"]), sid=sc.sid)
    return {"written": out["written"], "inserted": out["inserted"], "cells": out["cells"],
            "recomputed": recomputed, "propagated": out["propagated"],
            "ms": round((perf_counter() - t0) * 1000, 2)}


@app.delete(_GROUP_PATH + "/{gid}")
def product_groups_delete(gid: str, request: Request):
    need_loaded()
    from data.registry import PRODUCT_GROUP_DEFAULT_ID

    u = require_admin(request)
    sc = ST.base
    t0 = perf_counter()
    if gid == PRODUCT_GROUP_DEFAULT_ID:
        raise HTTPException(400, msg("groups.default_locked"))
    ok, propagated = _group_delete_core(sc, gid)
    if not ok:
        raise HTTPException(404, msg("groups.not_found", id=gid))
    recomputed = _group_sum(propagated)
    _log_change(sc.sid, u["username"], _GROUP_TABLE, gid, "delete", gid, None, recomputed)
    _audit(u["username"], "control", msg("audit.group_delete", _lang="en", id=gid), sid=sc.sid)
    return {"deleted": gid, "recomputed": recomputed, "propagated": propagated,
            "ms": round((perf_counter() - t0) * 1000, 2)}


@app.patch(_GROUP_PATH + "/{gid}")
def product_groups_patch(gid: str, body: dict, request: Request):
    """Several cells of one group in one call; each goes through
    ip.apply_change like a generic control cell edit, then the scenarios
    below the base are replanned."""
    need_loaded()
    from data.registry import CONTROL_SCHEMA

    u = require_admin(request)
    sc, ip = ST.base, ST.planner(ST.base.sid)
    t0 = perf_counter()
    rows = _group_rows(sc)
    if gid not in rows:
        raise HTTPException(404, msg("groups.not_found", id=gid))
    idx = rows[gid]
    cols = CONTROL_SCHEMA[_GROUP_TABLE]
    changes = []
    for col, value in (body or {}).items():
        if col not in cols:
            raise HTTPException(400, msg("data.no_column", table=_GROUP_TABLE, col=col))
        if col in ("id", "value"):
            raise HTTPException(400, msg("groups.col_locked", col=col))
        changes.append((col, _group_value(col, value)))
    applied, recomputed = [], 0
    for col, value in changes:
        before = sc.get(_GROUP_TABLE, idx, col)
        if before == value:
            continue
        try:
            stats = ip.apply_change(_GROUP_TABLE, idx, col, value)
        except Exception as e:                      # noqa: BLE001 - the cell was rolled back
            raise HTTPException(400, msg("change.rolled_back", error=e))
        after = sc.get(_GROUP_TABLE, idx, col)
        _log_change(sc.sid, u["username"], _GROUP_TABLE, gid, col, before, after,
                    stats.get("recomputed", 0))
        recomputed += stats.get("recomputed", 0)
        applied.append({"col": col, "before": before, "after": after,
                        "recomputed": stats.get("recomputed", 0)})
    propagated = _replan_groups(sc, include_self=False) if applied else []
    if applied:
        _audit(u["username"], "control",
               msg("audit.group_patch", _lang="en", id=gid, cells=len(applied)), sid=sc.sid)
    return {"id": gid, "row": sc.row_dict(_GROUP_TABLE, idx), "applied": applied,
            "recomputed": recomputed, "propagated": propagated,
            "ms": round((perf_counter() - t0) * 1000, 2)}


@app.get("/data")
def p_data():
    return page("data.html")


# ------------------------------------------------- workbooks / worksheets

# DB edition: the workbook document lives in MariaDB (dbfs.files), seeded from data/
WORKBOOK_FILE = dbfs.DbPath("workbooks.json")
WB = {"workbooks": {}, "worksheets": {}}
_wb_seq = {"wb": 0, "ws": 0}
_wb_state = {"ready": False}       # file read (and seeded if empty) once, lazily


def _clamp_int(v, lo, hi, default):
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return default


def _norm_tile(t):
    out = {"worksheet": str(t["worksheet"]),
           "w": _clamp_int(t.get("w"), 1, 12, 4),
           "h": _clamp_int(t.get("h"), 1, 6, 2)}
    if t.get("title"):
        out["title"] = str(t["title"])
    return out


def _norm_wb(w, now=None):
    """§38 shape for a workbook or dashboard; also upgrades v1 records (which
    only had tiles) in place."""
    now = now or _now()
    kind = w.get("kind")
    if kind not in ("workbook", "dashboard"):
        kind = "dashboard" if (w.get("tiles") and not w.get("sheets")) else "workbook"
    return {
        "id": w["id"], "kind": kind,
        "name": w.get("name") or msg("wb.default_dashboard_name" if kind == "dashboard" else "wb.default_name"),
        "description": w.get("description") or "",
        "owner": w.get("owner") or "",
        "shared": bool(w.get("shared", True)),
        "sheets": [s for s in (w.get("sheets") or []) if isinstance(s, str)],
        "tiles": [_norm_tile(t) for t in (w.get("tiles") or [])
                  if isinstance(t, dict) and t.get("worksheet")],
        "created_at": w.get("created_at") or now,
        "updated_at": w.get("updated_at") or now,
    }


_WS_TABLE_FIELDS = ("source", "viz", "group_by", "measure", "agg", "chart")
_WS_KINDS = ("table", "pivot", "crosstab", "network", "bom", "balance", "datagrid", "sql")
_BALANCE_LEVELS = ("CASDP", "JDP", "SNP")
_BALANCE_API_LEVELS = _BALANCE_LEVELS + ("PBOM", "CASD")     # section 83
_BALANCE_MEASURES = ("demand", "supply", "balance", "casd", "shortage")
_AGG_NAMES = ("sum", "count", "avg", "max", "min", "distinct")
_JOIN_TYPES = ("left", "inner")
_JOIN_MODES = ("first", "expand", "aggregate")
_JOIN_AGGS = _AGG_NAMES + ("first",)


def _norm_joins(raw):
    """§49 join list: [{table, on: [[left, right], ...], type, mode, order,
    columns, aggregates, prefix}]. Defaults: type left, mode first, order null,
    columns [] (= right columns minus the pair columns minus id), prefix
    "<table>.". Entries without a table or a usable pair are dropped."""
    out = []
    for j in raw or ():
        if not isinstance(j, dict) or not j.get("table"):
            continue
        table = str(j["table"])
        on = [[p[0], p[1]] for p in (j.get("on") or ())
              if isinstance(p, (list, tuple)) and len(p) == 2
              and all(isinstance(x, str) and x for x in p)]
        if not on:
            continue
        order = j.get("order") if isinstance(j.get("order"), dict) and j["order"].get("col") else None
        aggregates = []
        for a in j.get("aggregates") or ():
            if not isinstance(a, dict):
                continue
            agg = a.get("agg") if a.get("agg") in _JOIN_AGGS else "sum"
            col = str(a["col"]) if a.get("col") else None
            if col is None and agg != "count":
                continue
            aggregates.append({"col": col, "agg": agg,
                               "as": str(a["as"]) if a.get("as") else None})
        prefix = j.get("prefix")
        out.append({"table": table, "on": on,
                    "type": j.get("type") if j.get("type") in _JOIN_TYPES else "left",
                    "mode": j.get("mode") if j.get("mode") in _JOIN_MODES else "first",
                    "order": ({"col": str(order["col"]), "desc": bool(order.get("desc"))}
                              if order else None),
                    "columns": [c for c in (j.get("columns") or []) if isinstance(c, str)],
                    "aggregates": aggregates,
                    "prefix": str(prefix) if prefix is not None else f"{table}."})
    return out


def _norm_bom(raw):
    b = raw if isinstance(raw, dict) else {}
    out = {"part": str(b.get("part") or ""), "site": str(b.get("site") or ""),
           "direction": b.get("direction") if b.get("direction") in ("down", "up") else "down",
           "levels": _clamp_int(b.get("levels"), 1, 20, 8),
           "include_expired": bool(b.get("include_expired", True))}
    if b.get("preset"):                 # section 69.12: the data set the seed was filled for
        out["preset"] = str(b["preset"])
    return out


def _norm_balance(raw):
    """§57.2 block of a `balance` worksheet."""
    b = raw if isinstance(raw, dict) else {}
    out = {"level": b.get("level") if b.get("level") in _BALANCE_API_LEVELS else "CASDP",
           "months": _clamp_int(b.get("months"), 1, 36, 12),
           "measure": b.get("measure") if b.get("measure") in _BALANCE_MEASURES else "balance",
           "only_short": bool(b.get("only_short", False))}
    if b.get("group"):                  # §60.6: optional product-group filter of the sheet
        out["group"] = str(b["group"])
    return out


def _norm_crosstab(raw):
    """§43 block: 1..3 row dims, 0..1 col dim, 1..4 values (agg defaults to sum)."""
    ct = raw if isinstance(raw, dict) else {}
    values = []
    for v in ct.get("values") or ():
        if isinstance(v, dict) and v.get("col"):
            values.append({"col": str(v["col"]),
                           "agg": v.get("agg") if v.get("agg") in _AGG_NAMES else "sum"})
    return {"rows": [d for d in (ct.get("rows") or []) if isinstance(d, str) and d][:3],
            "cols": [d for d in (ct.get("cols") or []) if isinstance(d, str) and d][:1],
            "values": values[:4],
            "totals": bool(ct.get("totals", True)),
            "limit": _clamp_int(ct.get("limit"), 1, 5000, 500)}


def _norm_network(raw):
    n = raw if isinstance(raw, dict) else {}
    out = {"part": str(n.get("part") or ""), "site": str(n.get("site") or ""),
           "up": _clamp_int(n.get("up"), 0, 6, 2), "down": _clamp_int(n.get("down"), 0, 6, 2)}
    if n.get("preset"):                 # section 69.12
        out["preset"] = str(n["preset"])
    return out


def _norm_filter(w):
    flt = w.get("filter") if isinstance(w.get("filter"), dict) else {}
    return {"q": str(flt.get("q") or ""),
            "where": [c for c in (flt.get("where") or []) if isinstance(c, dict)]}


def _norm_sort(w):
    srt = w.get("sort") if isinstance(w.get("sort"), dict) else {}
    return {"col": str(srt.get("col") or ""), "desc": bool(srt.get("desc"))}


def _norm_datagrid(w):
    """§77.6: a maintenance grid over one user table."""
    return {"table": str(w.get("table") or ""),
            "columns": [c for c in (w.get("columns") or []) if isinstance(c, str)],
            "filter": _norm_filter(w), "sort": _norm_sort(w),
            "limit": _clamp_int(w.get("limit"), 1, 5000, 500),
            "readonly": bool(w.get("readonly", False))}


def _norm_edit(e):
    if not isinstance(e, dict) or not e.get("table") or not e.get("column"):
        return None
    keys = e.get("keys") if isinstance(e.get("keys"), dict) else {}
    return {"table": str(e["table"]), "column": str(e["column"]),
            "keys": {str(k): str(v) for k, v in keys.items() if v}}


def _norm_sqlsheet(w, strict=False):
    """§77.4: one SELECT, shown as a table, a §68 chart / kpi, or a §43 pivot
    whose values may write back (``edit``)."""
    sql = str(w.get("sql") or "")
    if strict and sql:
        try:
            UT.scan_sql(sql)
        except UT.UTError as e:
            raise _ut_http(e)
    out = {"sql": sql, "description": str(w.get("description") or ""),
           "filter": _norm_filter(w), "sort": _norm_sort(w),
           "columns": [c for c in (w.get("columns") or []) if isinstance(c, str)],
           "limit": _clamp_int(w.get("limit"), 1, 1000, 200)}
    raw_ct = w.get("crosstab")
    if isinstance(raw_ct, dict) and raw_ct.get("rows"):
        ct = _norm_crosstab(raw_ct)
        raw_vals = [v for v in (raw_ct.get("values") or ()) if isinstance(v, dict) and v.get("col")][:4]
        for v, rv in zip(ct["values"], raw_vals):
            if rv.get("label"):
                v["label"] = str(rv["label"])
            e = _norm_edit(rv.get("edit"))
            if e:
                v["edit"] = e
        out["crosstab"] = ct
        out["viz"] = "table"
    else:
        out["viz"] = charts.normalize_viz(w.get("viz") or "table")
        if out["viz"] != "table" and isinstance(w.get("chart"), dict):
            out["chart"] = charts.normalize_chart({**w, "viz": out["viz"]})
        for k in ("group_by", "measure", "agg"):
            if w.get(k) is not None:
                out[k] = w[k]
    return out


def _infer_kind(w):
    for k in ("pivot", "crosstab", "network", "bom", "balance"):
        if w.get(k):
            return k
    return "table"


def _norm_ws(w, now=None, strict=False):
    """§38 / §41–§43 worksheet shape, built from the field whitelist (nothing a
    client sends outside the contract is stored or echoed).

    strict=True (the API) rejects an unknown kind with 400; a record read from
    the file is normalised leniently. A missing kind is inferred from which
    block is present (pivot / crosstab / network, else table).
    """
    now = now or _now()
    kind = w.get("kind")
    if kind not in _WS_KINDS:
        if strict and kind is not None:
            raise HTTPException(400, msg("ws.kind_unsupported", kind=repr(kind)))
        kind = _infer_kind(w)
    out = {"id": str(w["id"]), "kind": kind,
           "name": w.get("name") or msg("ws.default_name"),
           "owner": w.get("owner") or "",
           "updated_at": w.get("updated_at") or now}
    if kind == "pivot":
        p = dict(w.get("pivot") or {})
        if p.get("measure") not in _MEASURES:
            p["measure"] = "projected"
        if p.get("bucket") not in ("week", "month"):
            p["bucket"] = "week"
        for k, d in (("q", ""), ("type", ""), ("site", ""), ("only_late", False)):
            p.setdefault(k, d)
        out["pivot"] = p
    elif kind == "network":
        out["network"] = _norm_network(w.get("network"))
    elif kind == "bom":
        out["bom"] = _norm_bom(w.get("bom"))
    elif kind == "balance":
        out["balance"] = _norm_balance(w.get("balance"))
    elif kind == "datagrid":
        out.update(_norm_datagrid(w))
    elif kind == "sql":
        out.update(_norm_sqlsheet(w, strict))
    else:                                   # table and crosstab share source/joins/filter
        out["source"] = str(w.get("source") or "")
        out["joins"] = _norm_joins(w.get("joins"))
        flt = w.get("filter") if isinstance(w.get("filter"), dict) else {}
        out["filter"] = {"q": str(flt.get("q") or ""),
                         "where": [c for c in (flt.get("where") or []) if isinstance(c, dict)]}
        if kind == "crosstab":
            out["crosstab"] = _norm_crosstab(w.get("crosstab"))
        else:
            for k in _WS_TABLE_FIELDS:
                if w.get(k) is not None:
                    out[k] = w[k]
            out["source"] = str(w.get("source") or "")
            # section 68: viz is one of engine/charts.VIZ_TYPES (unknown -> table);
            # a chart block is stored normalised (defaults filled, bad enums
            # coerced) so run and the editor read one shape; table viz keeps none
            out["viz"] = charts.normalize_viz(w.get("viz") or "table")
            if out["viz"] == "table":
                out.pop("chart", None)
            elif isinstance(w.get("chart"), dict):
                out["chart"] = charts.normalize_chart({**w, "viz": out["viz"]})
            out["columns"] = [c for c in (w.get("columns") or []) if isinstance(c, str)]
            srt = w.get("sort") if isinstance(w.get("sort"), dict) else {}
            out["sort"] = {"col": str(srt.get("col") or ""), "desc": bool(srt.get("desc"))}
            out["limit"] = _clamp_int(w.get("limit"), 1, 1000, 200)
    return out


def _bump_seq(wid, pre):
    if wid.startswith(pre):
        try:
            _wb_seq[pre] = max(_wb_seq[pre], int(wid[len(pre):]))
        except ValueError:
            pass


def _read_workbooks_blob():
    """Parsed data/workbooks.json. utf-8-sig so a BOM from Notepad is fine."""
    blob = json.loads(WORKBOOK_FILE.read_text(encoding="utf-8-sig"))
    if not isinstance(blob, dict):
        raise ValueError("top level is not a JSON object")
    return blob


def _load_workbooks():
    """Objects loaded from the file: 0 when it does not exist, None when it
    exists but cannot be read or parsed. The caller must treat None as
    "somebody's data is in there" and never overwrite it with seeds."""
    if not WORKBOOK_FILE.exists():
        return 0
    try:
        blob = _read_workbooks_blob()
    except (OSError, ValueError) as e:
        _log.warning("%s is unreadable (%s); serving an empty set and leaving the "
                     "file untouched", WORKBOOK_FILE, e)
        _wb_state["unreadable"] = str(e)
        return None
    WB["workbooks"] = {w["id"]: _norm_wb(w) for w in blob.get("workbooks", [])
                       if isinstance(w, dict) and w.get("id")}
    WB["worksheets"] = {w["id"]: _norm_ws(w) for w in blob.get("worksheets", [])
                        if isinstance(w, dict) and w.get("id")}
    for wid in WB["workbooks"]:
        _bump_seq(wid, "wb")
    for wid in WB["worksheets"]:
        _bump_seq(wid, "ws")
    _wb_state.pop("unreadable", None)
    return len(WB["workbooks"]) + len(WB["worksheets"])


def _save_workbooks():
    """Atomic write (temp file + os.replace). If the file on disk could not be
    parsed at load time it is moved aside first, so nobody's work is lost."""
    blob = {"saved_at": _now(),
            "workbooks": list(WB["workbooks"].values()),
            "worksheets": list(WB["worksheets"].values())}
    WORKBOOK_FILE.parent.mkdir(parents=True, exist_ok=True)
    if _wb_state.get("unreadable") and WORKBOOK_FILE.exists():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup = WORKBOOK_FILE.with_name(f"{WORKBOOK_FILE.name}.bad-{stamp}")
        dbfs.replace(WORKBOOK_FILE, backup)
        _log.warning("moved unreadable %s to %s", WORKBOOK_FILE, backup)
        _wb_state.pop("unreadable", None)
    tmp = WORKBOOK_FILE.with_name(WORKBOOK_FILE.name + ".tmp")
    tmp.write_text(json.dumps(blob, ensure_ascii=False, indent=1), encoding="utf-8")
    dbfs.replace(tmp, WORKBOOK_FILE)
    return {"saved": len(blob["workbooks"]) + len(blob["worksheets"]),
            "path": str(WORKBOOK_FILE), "saved_at": blob["saved_at"]}


def _workbooks_file_info():
    info = {"exists": WORKBOOK_FILE.exists(), "path": str(WORKBOOK_FILE), "saved_at": None}
    if info["exists"]:
        try:
            info["saved_at"] = _read_workbooks_blob().get("saved_at")
        except (OSError, ValueError) as e:
            info["error"] = str(e)
    return info


def _seed_workbooks():
    """§38 defaults: three workbooks and one dashboard, owned by "system".

    Every source is a registry table and every column a real column of it, so
    the seeds run unchanged against any loaded data set.
    """
    ts = _now()

    def table(wid, name, source, columns, sort=None, where=None, limit=200, **extra):
        ws = {"id": wid, "name": name, "kind": "table", "source": source,
              "columns": columns, "filter": {"q": "", "where": where or []},
              "sort": sort or {"col": "", "desc": False}, "limit": limit,
              "viz": "table", "owner": "system", "updated_at": ts}
        ws.update(extra)
        return _norm_ws(ws, ts)

    def pivot(wid, name, measure="projected", bucket="week"):
        return _norm_ws({"id": wid, "name": name, "kind": "pivot", "owner": "system",
                         "updated_at": ts,
                         "pivot": {"measure": measure, "bucket": bucket, "q": "",
                                   "type": "", "site": "", "only_late": False}}, ts)

    def book(wid, kind, sheets=(), tiles=()):
        obj = {"id": wid, "kind": kind, "name": _sn(wid), "description": SEED_DESCS[wid][0],
               "owner": "system", "shared": True, "created_at": ts, "updated_at": ts}
        if kind == "dashboard":
            obj["tiles"] = [{"worksheet": w, "w": cw, "h": ch, "title": TILE_TITLES[w][0]}
                            for w, cw, ch in tiles]
        else:
            obj["sheets"] = list(sheets)
        return _norm_wb(obj, ts)

    sheets = [
        # Supply & Demand Overview
        pivot("ws1", _sn("ws1")),
        table("ws2", _sn("ws2"), "IndependentDemand",
              ["id", "PartName", "Site", "Customer", "OrderType", "DueDate", "Quantity", "Status"],
              sort={"col": "DueDate", "desc": False}),
        table("ws3", _sn("ws3"), "PlannedOrder",
              ["node", "part", "site", "qty", "receipt_date", "release_date", "late_days", "peg"],
              sort={"col": "late_days", "desc": True}),
        table("ws4", _sn("ws4"), "Shortage", ["node", "part", "site", "late_days", "orders"],
              sort={"col": "late_days", "desc": True}),
        # Master Data
        table("ws5", _sn("ws5"), "Part",
              ["id", "Name", "Site", "Type", "ProductFamily", "UnitOfMeasure", "SafetyStock"]),
        table("ws6", _sn("ws6"), "PartSource",
              ["id", "PartName", "Site", "Type", "TransferPartName", "TransferPartSite",
               "FixedLeadTime", "Yield", "MinimumQty", "MultipleQty"]),
        table("ws7", _sn("ws7"), "BillOfMaterial",
              ["id", "AssemblyName", "AssemblySiteValue", "ComponentName", "ComponentSiteValue",
               "QuantityPer", "Type", "OptionRatio"]),
        table("ws8", _sn("ws8"), "OnHand",
              ["id", "PartName", "Site", "Type", "Location", "Quantity", "ExpiryDate"]),
        table("ws9", _sn("ws9"), "ScheduledReceipt",
              ["id", "PartName", "Site", "Type", "Status", "DueDate", "Quantity"],
              sort={"col": "DueDate", "desc": False}),
        # Demand Conversion
        table("ws10", _sn("ws10"), "ForecastDetail",
              ["id", "CustomerId", "PartName", "PartSite", "Date", "Quantity", "DemandType"],
              sort={"col": "Date", "desc": False}),
        table("ws11", _sn("ws11"), "CASD",
              ["node", "product", "site", "month", "ceiling", "orders", "consumed",
               "remaining", "over", "in_casd"],
              sort={"col": "over", "desc": True}),
        table("ws12", _sn("ws12"), "ProductToEDPart", ["id", "Product", "EDPartName", "EDPartSite"]),
        # Planning Overview (dashboard tiles)
        table("ws13", _sn("ws13"), "PlannedOrder", ["node", "qty", "receipt_date", "late_days"],
              where=[{"col": "late_days", "op": ">", "value": 0}],
              viz="kpi", agg="count"),
        table("ws14", _sn("ws14"), "Shortage", ["node", "part", "site", "late_days", "orders"],
              viz="kpi", agg="count"),
        table("ws15", _sn("ws15"), "PlannedOrder", ["node", "part", "site", "qty", "late_days"],
              viz="kpi", measure="node", agg="distinct"),
        table("ws16", _sn("ws16"), "CASD", ["node", "month", "ceiling", "orders", "over"],
              where=[{"col": "over", "op": ">", "value": 0}],
              viz="kpi", measure="over", agg="sum"),
        table("ws17", _sn("ws17"), "Shortage", ["node", "part", "site", "late_days", "orders"],
              viz="bar", group_by="site", agg="count"),
        table("ws18", _sn("ws18"), "Shortage", ["node", "part", "site", "late_days", "orders"],
              sort={"col": "late_days", "desc": True}, limit=20),
        table("ws19", _sn("ws19"), "CASD", ["node", "month", "ceiling", "orders", "over"],
              where=[{"col": "over", "op": ">", "value": 0}],
              viz="bar", group_by="month", measure="over", agg="sum"),
    ]
    books = [
        book("wb1", "workbook", sheets=["ws1", "ws2", "ws3", "ws4"]),
        book("wb2", "workbook", sheets=["ws5", "ws6", "ws7", "ws8", "ws9"]),
        book("wb3", "workbook", sheets=["ws10", "ws11", "ws12"]),
        book("wb4", "dashboard", tiles=[("ws13", 3, 1), ("ws14", 3, 1), ("ws15", 3, 1),
                                        ("ws16", 3, 1), ("ws17", 6, 3), ("ws18", 6, 3),
                                        ("ws19", 12, 3)]),
    ]
    WB["workbooks"] = {w["id"]: w for w in books}
    WB["worksheets"] = {w["id"]: w for w in sheets}
    for wid in WB["workbooks"]:
        _bump_seq(wid, "wb")
    for wid in WB["worksheets"]:
        _bump_seq(wid, "ws")
    _upgrade_seeds()                         # the §45 additions ride the same seed


# §45 seeds: named ids so they never collide with a user's ws<N>, and so an
# existing file can be upgraded in place.
V8_SEED_IDS = ("ws_network", "ws_site_month_demand", "ws_part_source")
V10_SEED_IDS = ("ws_bom",)
V12_SEED_IDS = ("ws_customer_demand", "ws_allocation", "ws_alloc_by_month",
                "ws_balance", "ws_forecast_detail", "ws_sched_receipts")
# §64 (v17): the Capacity and Promising workbooks and the overload KPI tile
V17_SEED_IDS = ("ws_capacity_load", "ws_load_by_week", "ws_overloaded",
                "ws_atp", "ws_allocation_dec", "ws_where_used_demand")
SEED_IDS = V8_SEED_IDS + V10_SEED_IDS + V12_SEED_IDS + V17_SEED_IDS
_V8_HOME = {"ws_network": "wb1", "ws_site_month_demand": "wb1",
            "ws_part_source": "wb2", "ws_bom": "wb2",
            "ws_customer_demand": "wb_demand", "ws_allocation": "wb_demand",
            "ws_alloc_by_month": "wb_demand",
            "ws_balance": "wb_balance", "ws_forecast_detail": "wb_balance",
            "ws_sched_receipts": "wb_balance",
            "ws_capacity_load": "wb_capacity", "ws_load_by_week": "wb_capacity",
            "ws_overloaded": "wb_capacity",
            "ws_atp": "wb_promising", "ws_allocation_dec": "wb_promising",
            "ws_where_used_demand": "wb_promising"}
# §59 / §64 workbooks that the upgrade creates when a seeded file lacks them
SEED_BOOKS = ("wb_demand", "wb_balance", "wb_capacity", "wb_promising")

# §59 worksheet definitions (name/owner/id are filled in by _v8_seed_sheet)
_V12_SHEETS = {
    "ws_customer_demand": lambda: {
        "kind": "table", "source": "CustomerDemand",
        "columns": ["id", "CustomerId", "Product", "Category", "Month", "InputUoM", "Quantity",
                    "Version", "Status"],
        "filter": {"q": "", "where": []}, "sort": {"col": "Month", "desc": False},
        "limit": 200, "viz": "table"},
    "ws_allocation": lambda: {
        "kind": "table", "source": "DemandAllocation",
        "columns": ["id", "CustomerId", "Product", "JDP", "SNP", "TM6", "Month", "RequestedQty",
                    "RequestedWafers", "AllocatedQty", "AllocatedWafers", "AllocMonth", "Note",
                    "Status"],
        "filter": {"q": "", "where": []}, "sort": {"col": "Month", "desc": False},
        "limit": 200, "viz": "table"},
    "ws_alloc_by_month": lambda: {
        "kind": "crosstab", "source": "DemandAllocation", "filter": {"q": "", "where": []},
        "crosstab": {"rows": ["CustomerId"], "cols": ["AllocMonth"],
                     "values": [{"col": "AllocatedQty", "agg": "sum"},
                                {"col": "RequestedQty", "agg": "sum"}],
                     "totals": True, "limit": 500}},
    "ws_balance": lambda: {
        "kind": "balance",
        "balance": {"level": "CASDP", "months": 12, "measure": "balance", "only_short": False}},
    "ws_forecast_detail": lambda: {
        "kind": "table", "source": "ForecastDetail",
        "columns": ["id", "Category", "CustomerId", "PartName", "PartSite", "Date", "Quantity",
                    "InputUoM", "UoMQuantity"],
        "filter": {"q": "", "where": []}, "sort": {"col": "Date", "desc": False},
        "limit": 200, "viz": "table"},
    "ws_sched_receipts": lambda: {
        "kind": "table", "source": "ScheduledReceipt",
        "columns": ["id", "PartName", "Site", "Type", "Status", "DueDate", "Quantity"],
        "filter": {"q": "", "where": []}, "sort": {"col": "DueDate", "desc": False},
        "limit": 200, "viz": "table"},
    # ---- §64 (v17): Capacity ----
    "ws_capacity_load": lambda: {
        "kind": "table", "source": "CapacityLoad",
        "columns": ["constraint", "site", "bucket", "available", "load", "utilization", "overload"],
        "filter": {"q": "", "where": []}, "sort": {"col": "overload", "desc": True},
        "limit": 200, "viz": "table"},
    "ws_load_by_week": lambda: {
        "kind": "crosstab", "source": "CapacityLoad", "filter": {"q": "", "where": []},
        "crosstab": {"rows": ["constraint"], "cols": ["bucket"],
                     "values": [{"col": "load", "agg": "sum"},
                                {"col": "available", "agg": "sum"}],
                     "totals": True, "limit": 500}},
    "ws_overloaded": lambda: {
        "kind": "table", "source": "CapacityLoad",
        "columns": ["constraint", "site", "bucket", "load", "available", "overload"],
        "filter": {"q": "", "where": [{"col": "overload", "op": ">", "value": 0}]},
        "sort": {"col": "overload", "desc": True}, "limit": 200,
        "viz": "kpi", "measure": "constraint", "agg": "distinct"},
    # ---- §64 (v17): Promising ----
    "ws_atp": lambda: {
        "kind": "table", "source": "ATP",
        "columns": ["node", "date", "available", "consumed", "remaining"],
        "filter": {"q": "", "where": []}, "sort": {"col": "node", "desc": False},
        "limit": 200, "viz": "table"},
    "ws_allocation_dec": lambda: {
        "kind": "table", "source": "Allocation",
        "columns": ["node", "bucket", "demand_ref", "customer", "priority", "requested",
                    "allocated", "short"],
        "filter": {"q": "", "where": []}, "sort": {"col": "short", "desc": True},
        "limit": 200, "viz": "table"},
    "ws_where_used_demand": lambda: {
        "kind": "table", "source": "WhereUsedDemand",
        "columns": ["top_demand", "node", "supply_ref", "qty", "level"],
        "filter": {"q": "", "where": []}, "sort": {"col": "top_demand", "desc": False},
        "limit": 200, "viz": "table"},
}

# §53: seed display names, (English, the pre-v11 Chinese). The Chinese is what
# older data/workbooks.json files hold; _rename_legacy_seeds turns it into the
# English name once, for system-owned objects only.
SEED_NAMES = {
    "wb1": ("Supply & Demand Overview", "供需總覽"), "wb2": ("Master Data", "主檔維護"),
    "wb3": ("Demand Conversion", "需求轉換"), "wb4": ("Planning Overview", "規劃總覽"),
    "ws1": ("Time-Phased Plan", "時間分段表"), "ws2": ("Independent Demand", "獨立需求"),
    "ws3": ("Planned Orders", "建議計畫單"), "ws4": ("Shortages", "遲交節點"),
    "ws5": ("Parts", "料號主檔"), "ws6": ("Part Sources", "供應來源"),
    "ws7": ("Bill of Materials", "用料結構"), "ws8": ("On Hand", "現有庫存"),
    "ws9": ("Scheduled Receipts", "在途供給"), "ws10": ("Forecast Detail", "預測明細"),
    "ws11": ("CASD Ceiling", "天花板沖銷"), "ws12": ("Product Map", "產品對應"),
    "ws13": ("Late Orders", "遲交計畫單"), "ws14": ("Late Nodes", "遲交節點"),
    "ws15": ("Short Nodes", "缺料節點"), "ws16": ("Over-Ceiling Qty", "超額需求"),
    "ws17": ("Late Nodes by Site", "各廠區遲交節點數"), "ws18": ("Worst Lateness", "最嚴重遲交"),
    "ws19": ("Over-Ceiling by Month", "各月超額需求"),
    "ws_network": ("Supply Network", "供應網路"),
    "ws_site_month_demand": ("Demand by Site and Month", "各廠區各月需求"),
    "ws_part_source": ("Parts with Sources", "料號與供應來源"),
    "ws_bom": ("BOM Viewer", "BOM 檢視"),
    # §59 (no pre-v11 Chinese name existed; the zh is the translation)
    # named "(AM)" because §53 already gave wb3 the name "Demand Conversion"
    "wb_demand": ("Demand Conversion (AM)", "需求轉換（AM）"),
    "wb_balance": ("Balance Check", "供需平衡檢查"),
    "ws_customer_demand": ("Customer Demand", "客戶需求"),
    "ws_allocation": ("Allocation", "需求配置"),
    "ws_alloc_by_month": ("Allocation by Month", "各月配置"),
    "ws_balance": ("Balance (CASDP)", "供需平衡（CASDP）"),
    "ws_forecast_detail": ("Forecast Detail", "預測明細"),
    "ws_sched_receipts": ("Scheduled Receipts", "在途供給"),
    # §64 (v17): capacity and promising
    "wb_capacity": ("Capacity", "產能"),
    "wb_promising": ("Promising", "接單承諾"),
    "ws_capacity_load": ("Capacity Load", "產能負載"),
    "ws_load_by_week": ("Load by Week", "各週負載"),
    "ws_overloaded": ("Overloaded constraints", "超載限制"),
    "ws_atp": ("ATP", "可承諾量"),
    "ws_allocation_dec": ("Allocation", "供給分配"),
    "ws_where_used_demand": ("Where Used (demand)", "全階釘對（需求）"),
}
SEED_DESCS = {
    "wb1": ("Time-phased plan, actual orders, planned orders and late nodes.",
            "時間分段計畫、實際訂單、建議計畫單與遲交節點。"),
    "wb2": ("Parts, part sources, bill of materials, on-hand and scheduled receipts.",
            "料號、供應來源、用料結構、庫存與在途供給。"),
    "wb3": ("How forecast detail becomes monthly ceilings, and how orders consume them.",
            "預測明細如何變成月天花板，以及實單沖銷的結果。"),
    "wb4": ("Four KPIs, late nodes by site, worst lateness and over-ceiling by month.",
            "四個 KPI、各廠區遲交、最嚴重遲交與各月超額需求。"),
    "wb_demand": ("Customer demand inbox, SNP allocation and the allocation by month "
                  "(Account Manager workspace).",
                  "客戶需求收件匣、SNP 配置與各月配置（AM 工作區）。"),
    "wb_balance": ("Supply / demand balance by CASDP, the forecast detail behind it and the "
                   "scheduled receipts (BUOD workspace).",
                   "CASDP 層的供需平衡、背後的預測明細與在途供給（BUOD 工作區）。"),
    "wb_capacity": ("Capacity load per constraint and bucket, the load-by-week crosstab and the "
                    "overloaded-constraint count (section 63.1 / 64).",
                    "每個限制每個桶的產能負載、各週負載交叉表與超載限制數（63.1／64）。"),
    "wb_promising": ("Available to promise, the allocation pass's decisions and full-level "
                     "pegging by top demand (section 64).",
                     "可承諾量、分配 pass 的決策與依頂層需求的全階釘對（64）。"),
}
TILE_TITLES = {                       # worksheet id -> (English, pre-v11 tile title)
    "ws13": ("Late Orders", "遲交計畫單"), "ws14": ("Late Nodes", "遲交節點"),
    "ws15": ("Short Nodes", "缺料節點"), "ws16": ("Over-Ceiling Qty", "超額數量"),
    "ws17": ("Late Nodes by Site", "各廠區遲交節點數"), "ws18": ("Worst Lateness", "最嚴重遲交"),
    "ws19": ("Over-Ceiling by Month", "各月超額需求"),
    "ws_network": ("Supply Network", "供應網路"),
    "ws_site_month_demand": ("Demand by Site and Month", "各廠區各月需求"),
    "ws_balance": ("Balance (CASDP)", "供需平衡（CASDP）"),
    "ws_overloaded": ("Overloaded constraints", "超載限制"),
}
_V8_TILES = [{"worksheet": "ws_network", "w": 6, "h": 3, "title": TILE_TITLES["ws_network"][0]},
             {"worksheet": "ws_site_month_demand", "w": 6, "h": 3,
              "title": TILE_TITLES["ws_site_month_demand"][0]},
             {"worksheet": "ws_balance", "w": 12, "h": 3, "title": TILE_TITLES["ws_balance"][0]},
             # §64: the overloaded-constraint KPI on Planning Overview
             {"worksheet": "ws_overloaded", "w": 3, "h": 1, "title": TILE_TITLES["ws_overloaded"][0]}]


def _sn(wid):
    """English seed name of a seed object."""
    return SEED_NAMES[wid][0]


def _rename_legacy_seeds(ts):
    """§53: a system-owned seed object whose name / description / tile title is
    still the pre-v11 Chinese one gets the English text. Anything a user owns
    or renamed is left alone. Idempotent. Returns how many fields changed."""
    n = 0
    for coll in ("workbooks", "worksheets"):
        for wid, obj in WB[coll].items():
            if obj.get("owner") != "system" or wid not in SEED_NAMES:
                continue
            en, zh = SEED_NAMES[wid]
            if obj.get("name") == zh:
                obj["name"], obj["updated_at"] = en, ts
                n += 1
            if wid in SEED_DESCS and obj.get("description") == SEED_DESCS[wid][1]:
                obj["description"], obj["updated_at"] = SEED_DESCS[wid][0], ts
                n += 1
    for wb in WB["workbooks"].values():
        if wb.get("owner") != "system":
            continue
        for t in wb.get("tiles", []):
            pair = TILE_TITLES.get(t.get("worksheet"))
            if pair and t.get("title") == pair[1]:
                t["title"], wb["updated_at"] = pair[0], ts
                n += 1
    return n


def _default_network_part():
    """(part, site) for the seeded network sheet: the worst-late TM32 node of
    the base plan, else the first TM32 part, else ("", "") when nothing is
    loaded yet (filled in later by _fill_network_seed)."""
    if not ST.loaded:
        return "", ""
    from engine.mrp import get_index

    sc = ST.base
    ix = get_index(sc)

    def has_children(node):
        return bool(ix.boms.get(node))

    # section 69.12: data-driven -- the worst-late node that has a BOM under
    # it (any data set), else the first end part / Make part with a BOM
    ip = ST.planners.get(ST.base.sid)
    if ip is not None and ip.res is not None:
        late = [r["node"] for r in ip.res.late_nodes(limit=100_000) if has_children(r["node"])]

        def rank(node):
            pidx = ix.part.get(node)
            end = pidx is not None and sc.get("Part", pidx, "EndPart") == "Y"
            make = pidx is not None and sc.get("Part", pidx, "Type") == "Make"
            return (0 if end else 1 if node.startswith("TM32") else 2 if make else 3)

        for node in sorted(late, key=rank):
            if rank(node) < 3:
                part, _, site = node.partition("@")
                return part, site
    first_make = None
    for i in sc.rows("Part"):
        node = sc.get("Part", i, "id")
        if not has_children(node):
            continue
        if sc.get("Part", i, "EndPart") == "Y":
            return sc.get("Part", i, "Name"), sc.get("Part", i, "Site") or ""
        if first_make is None and sc.get("Part", i, "Type") == "Make":
            first_make = (sc.get("Part", i, "Name"), sc.get("Part", i, "Site") or "")
    return first_make or ("", "")


def _ensure_seed_books(ts):
    """§59: create the Demand Conversion / Balance Check workbooks in a seeded
    file that predates them (a user-only file, without wb1, is left alone)."""
    if _find_book("wb1") is None:
        return 0
    n = 0
    for wid in SEED_BOOKS:
        if _find_book(wid) is None:
            WB["workbooks"][wid] = _norm_wb({"id": wid, "kind": "workbook", "name": _sn(wid),
                                             "description": SEED_DESCS[wid][0], "owner": "system",
                                             "shared": True, "sheets": [], "created_at": ts,
                                             "updated_at": ts}, ts)
            n += 1
    return n


def _v8_seed_sheet(wid, ts):
    if wid in _V12_SHEETS:
        return _norm_ws({**_V12_SHEETS[wid](), "id": wid, "name": _sn(wid), "owner": "system",
                         "updated_at": ts}, ts)
    if wid == "ws_network":
        part, site = _default_network_part()
        return _norm_ws({"id": wid, "name": _sn(wid), "kind": "network", "owner": "system",
                         "updated_at": ts,
                         "network": {"part": part, "site": site, "up": 2, "down": 2}}, ts)
    if wid == "ws_site_month_demand":
        return _norm_ws({"id": wid, "name": _sn(wid), "kind": "crosstab",
                         "owner": "system", "updated_at": ts, "source": "IndependentDemand",
                         "filter": {"q": "", "where": []},
                         "crosstab": {"rows": ["Site"], "cols": ["DueDate:month"],
                                      "values": [{"col": "Quantity", "agg": "sum"}],
                                      "totals": True, "limit": 500}}, ts)
    if wid == "ws_bom":
        part, site = _default_network_part()
        return _norm_ws({"id": wid, "name": _sn(wid), "kind": "bom", "owner": "system",
                         "updated_at": ts,
                         "bom": {"part": part, "site": site, "direction": "down",
                                 "levels": 8, "include_expired": True}}, ts)
    # Part has no PartName column -- its name column is "Name" (§45 wording adjusted)
    return _norm_ws({"id": wid, "name": _sn(wid), "kind": "table", "owner": "system",
                     "updated_at": ts, "source": "Part",
                     "joins": [{"table": "PartSource",
                                "on": [["Name", "PartName"], ["Site", "Site"]],
                                "type": "left", "mode": "first",
                                "order": {"col": "Priority", "desc": False},
                                "columns": ["FixedLeadTime", "Yield", "MinimumQty"],
                                "prefix": "PartSource."}],
                     "columns": ["Name", "Site", "Type", "ProductFamily", "SafetyStock",
                                 "PartSource.FixedLeadTime", "PartSource.Yield",
                                 "PartSource.MinimumQty"],
                     "filter": {"q": "", "where": []},
                     "sort": {"col": "Name", "desc": False}, "limit": 200, "viz": "table"}, ts)


def _find_book(wid, kind="workbook"):
    """The seed workbook `wid`: by id, else by either of its seed names."""
    wb = WB["workbooks"].get(wid)
    if wb is not None and wb.get("kind") == kind:
        return wb
    names = set(SEED_NAMES.get(wid, ()))
    for other, wb in WB["workbooks"].items():
        if other in SEED_NAMES and other != wid:
            continue                               # another seed never stands in for this one
        if wb.get("name") in names and wb.get("kind") == kind:
            return wb
    return None


def _upgrade_seeds():
    """§45: add the v8 seed sheets (and their dashboard tiles) to a workbooks
    set that lacks them. Checked by id, and skipped when the target workbook
    already holds a sheet of the same name, so a user's own objects are never
    touched or duplicated. Tiles are added only together with their sheet, so
    a tile the user removed does not come back. Returns the number added."""
    ts = _now()
    added, new_ids = 0, set()
    added += _rename_legacy_seeds(ts)              # §53: English seed names
    added += _ensure_seed_books(ts)                # §59: AM / BUOD workbooks
    # §51: the seeded Part x PartSource sheet gets an explicit first/order once
    ps = WB["worksheets"].get("ws_part_source")
    if ps is not None and ps.get("owner") == "system":
        for j in ps.get("joins", []):
            if j.get("table") == "PartSource" and not j.get("order"):
                j["mode"], j["type"] = "first", j.get("type") or "left"
                j["order"] = {"col": "Priority", "desc": False}
                ps["updated_at"] = ts
                added += 1
    for wid in SEED_IDS:
        if wid in WB["worksheets"]:
            continue
        book = _find_book(_V8_HOME[wid])
        if book is None:
            continue                 # no seeded workbook to live in: not our file to touch
        ws = _v8_seed_sheet(wid, ts)
        taken = set(SEED_NAMES[wid])
        if any(WB["worksheets"].get(s, {}).get("name") in taken
               for s in book.get("sheets", [])):
            continue                 # the user already has one of these here (either language)
        WB["worksheets"][wid] = ws
        new_ids.add(wid)
        added += 1
        if wid not in book["sheets"]:
            book["sheets"].append(wid)
            book["updated_at"] = ts
    dash = _find_book("wb4", kind="dashboard")
    if dash is not None:
        have = {t.get("worksheet") for t in dash.get("tiles", [])}
        for t in _V8_TILES:
            if t["worksheet"] in new_ids and t["worksheet"] not in have:
                dash["tiles"].append(_norm_tile(t))
                dash["updated_at"] = ts
                added += 1
    return added


_SYNTH_NODE = re.compile(r"^(TM32|SNP|RAW|RAWX|JDP|CASDP)-\d{3,6}$")


def _fill_network_seed():
    """The seeded network and BOM sheets get their part the first time the
    workbooks are listed with a data set loaded (the seed may have run before
    /api/load)."""
    if not ST.loaded:
        return
    from engine.mrp import get_index

    ix = get_index(ST.base)
    part = site = None
    dirty = False
    # section 69.12: a network / BOM sheet is re-pointed at the data-driven
    # default only when its saved node is NOT in the loaded data AND the
    # node is a leftover of another data set: either the sheet records the
    # preset it was filled for and that differs from the loaded one, or it
    # predates that record and names a synthetic-preset node (TM32-00157,
    # SNP-00016, CASDP-0001...). A user's own target that merely does not
    # resolve is kept (section 45: existing seeds are not re-targeted).
    for wid, ws in WB["worksheets"].items():
        block = ws.get("kind") if ws.get("kind") in ("network", "bom") else None
        if block is None:
            continue
        cur = ws.get(block, {}) or {}
        node = f'{cur.get("part") or ""}@{cur.get("site") or ""}'
        if cur.get("part") and node in ix.part:
            continue
        if cur.get("part"):
            stale_preset = cur.get("preset") is not None and cur.get("preset") != ST.preset
            synthetic = cur.get("preset") is None and _SYNTH_NODE.match(str(cur.get("part"))) is not None
            if not (stale_preset or synthetic):
                continue
        elif ws.get("owner") != "system":
            continue
        if part is None:
            part, site = _default_network_part()
        if part:
            ws.setdefault(block, {})
            ws[block]["part"], ws[block]["site"] = part, site
            ws[block]["preset"] = ST.preset
            ws["updated_at"] = _now()
            dirty = True
    if dirty:
        _save_workbooks()


def _ensure_workbooks():
    """Read data/workbooks.json the first time anybody asks; seed it when it is
    missing or empty, upgrade it with the §45 seeds when it predates them.
    Lazy so importing app.py never writes to data/."""
    if _wb_state["ready"]:
        return
    _wb_state["ready"] = True
    if not WB["workbooks"] and not WB["worksheets"]:
        if _load_workbooks() is None:
            return                   # unreadable file: serve empty, never seed over it
    if not WB["workbooks"] and not WB["worksheets"]:
        _seed_workbooks()
        _save_workbooks()
    elif _upgrade_seeds():
        _save_workbooks()


def _new_id(pre):
    _wb_seq[pre] += 1
    return "%s%d" % (pre, _wb_seq[pre])


def _table_rows(sc, sid, name):
    """(columns, rows, registry meta) of one table in full: no filter, no page.

    A calculated table is materialised once whole; paging it 500 at a time
    rebuilt the table on every page and turned a 105k-row KPI into a 20 s request.
    """
    from engine.calc_tables import materialize

    meta = _table_meta(name)
    if meta is None:
        raise HTTPException(404, msg("data.unknown_table", table=name))
    if meta["layer"] == "derived":
        d = dvt.get(name)
        cols, rows = _derived_materialize(sc, sid, d)
        return list(cols), rows, {**meta, "key": dvt.default_key(d, cols)}
    if meta["layer"] == "calculated":
        rows, _total, cols = materialize(sc, ST.planner(sid), name, limit=None)
        return list(cols), rows, meta
    if not sc.has_table(name):
        raise HTTPException(409, msg("data.table_missing", table=name))
    cols = list(sc.store.tables[name].colnames)
    return cols, [[sc.get(name, i, c) for c in cols] for i in sc.rows(name)], meta


def _join_key(v):
    """Join values compare as text so '1' and 1.0 still meet."""
    if v is None:
        return None
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _sort_key(v):
    """Order mixed None / number / text values without a TypeError."""
    if v is None:
        return (2, 0.0, "")
    if isinstance(v, (int, float)):
        return (0, float(v), "")
    return (1, 0.0, str(v))


def _agg_name(a):
    return a["as"] or (f"{a['agg']}_{a['col']}" if a["col"] else "count")


def _agg_group(grp, a, rcols):
    """One aggregate over the matching right rows of a base row."""
    if a["col"] is None:                              # count without a column
        return len(grp)
    ci = rcols.index(a["col"])
    vals = [rr[ci] for rr in grp]
    if a["agg"] == "first":
        return vals[0] if vals else None
    return _reduce_values(vals, a["agg"])


def _apply_joins(sc, sid, cols, rows, joins, key_col=None):
    """§49 joins, applied in order so a later join may use an earlier join's
    columns as its left side. Keys compare as text. Returns
    (cols, rows, stats, groups): one stats entry and one column group per join.

    type   left keeps unmatched base rows (right columns null, counts 0),
           inner drops them.
    mode   first      one row per base row, the first matching right row
                      (after `order`, else right-table order);
           expand     one row per (base row x matching right row); the base
                      key column becomes "<key>|<right id>" and the sheet is
                      read-only;
           aggregate  one row per base row, one column per aggregates entry.
    """
    stats, groups = [], []
    for j in _norm_joins(joins):
        rcols, rrows, rmeta = _table_rows(sc, sid, j["table"])
        rset = set(rcols)
        for left, right in j["on"]:
            if right not in rset:
                raise HTTPException(400, msg("join.no_column", table=j["table"], col=right))
            if left not in cols:
                raise HTTPException(400, msg("join.left_missing", col=left))
        for c in j["columns"]:
            if c not in rset:
                raise HTTPException(400, msg("join.no_column", table=j["table"], col=c))
        if j["order"] and j["order"]["col"] not in rset:
            raise HTTPException(400, msg("join.no_column", table=j["table"], col=j["order"]["col"]))
        if j["mode"] == "aggregate":
            if not j["aggregates"]:
                raise HTTPException(400, msg("join.aggregates_required"))
            for a in j["aggregates"]:
                if a["col"] is not None and a["col"] not in rset:
                    raise HTTPException(400, msg("join.no_column", table=j["table"], col=a["col"]))

        li = [cols.index(left) for left, _ in j["on"]]
        ri = [rcols.index(right) for _, right in j["on"]]
        if j["order"]:
            oi = rcols.index(j["order"]["col"])
            rrows = sorted(rrows, key=lambda rr: _sort_key(rr[oi]), reverse=j["order"]["desc"])
        by_key = {}
        for rr in rrows:
            by_key.setdefault(tuple(_join_key(rr[i]) for i in ri), []).append(rr)

        pair_rights = {right for _, right in j["on"]}
        if j["mode"] == "aggregate":
            defs = [(a, j["prefix"] + _agg_name(a)) for a in j["aggregates"]]
            defs = [(a, n) for a, n in defs if n not in cols]
            names = [n for _, n in defs]
            empty = [0 if a["agg"] == "count" else None for a, _ in defs]
        else:
            take = j["columns"] or [c for c in rcols if c not in pair_rights and c != "id"]
            picked = [(rcols.index(c), j["prefix"] + c) for c in take if j["prefix"] + c not in cols]
            oidx = [i for i, _ in picked]
            names = [n for _, n in picked]
            empty = [None] * len(oidx)
        kidx = cols.index(key_col) if (j["mode"] == "expand" and key_col in cols) else None
        rid_i = rcols.index("id") if "id" in rset else None

        matched = unmatched = 0
        out = []
        for r in rows:
            grp = by_key.get(tuple(_join_key(r[i]) for i in li))
            if not grp:
                unmatched += 1
                if j["type"] == "left":
                    out.append(list(r) + empty)
                continue
            matched += 1
            if j["mode"] == "first":
                out.append(list(r) + [grp[0][i] for i in oidx])
            elif j["mode"] == "expand":
                for n, rr in enumerate(grp):
                    nr = list(r) + [rr[i] for i in oidx]
                    if kidx is not None:
                        rid = rr[rid_i] if rid_i is not None else n
                        nr[kidx] = f"{r[kidx]}|{rid}"
                    out.append(nr)
            else:
                out.append(list(r) + [_agg_group(grp, a, rcols) for a, _ in defs])
        cols = cols + names
        rows = out
        stats.append({"table": j["table"], "mode": j["mode"], "type": j["type"],
                      "prefix": j["prefix"], "matched": matched, "unmatched": unmatched,
                      "rows_out": len(out)})
        groups.append({"name": j["table"],
                       "label": bilabel(rmeta.get("en", j["table"]), rmeta.get("zh", j["table"])),
                       "columns": list(names)})
    return cols, rows, stats, groups


def _fetch(sc, sid, name, q="", where=(), sort=None, desc=False, joins=(), key_col=None,
           info=None):
    """Every row of one table (plus its joins), filtered and sorted but NOT
    paged. Chart aggregation has to see the whole filtered set: aggregating the
    visible page instead silently collapses a trend line into a single point.
    q / where / sort all work over the widened (joined) column set. Pass a dict
    as `info` to receive the §49 join stats and column groups (computed over
    the whole set, before q/where)."""
    cols, rows, _meta = _table_rows(sc, sid, name)
    stats, groups = [], []
    if joins:
        cols, rows, stats, groups = _apply_joins(sc, sid, cols, rows, joins, key_col=key_col)
    if info is not None:
        info["joins"], info["groups"] = stats, groups
    return cols, _filter_sort(cols, rows, q, where, sort, desc)


def _filter_sort(cols, rows, q="", where=(), sort=None, desc=False):
    """Quick search, where conditions and sort over row lists (§29 / §77.4)."""
    if q:
        needle = q.strip().lower()
        rows = [r for r in rows
                if any(needle in str(v).lower() for v in r if v is not None)]

    for cond in where or ():
        col = cond.get("col")
        op = cond.get("op", "=")
        val = cond.get("value")
        if col not in cols:
            continue
        k = cols.index(col)

        def keep(r, k=k, op=op, val=val):
            v = r[k]
            if op == "contains":
                return str(val).lower() in str(v).lower()
            try:
                a, b = float(v), float(val)
            except (TypeError, ValueError):
                a, b = str(v), str(val)
            if op == "=":
                return a == b
            if op == "!=":
                return a != b
            try:
                return {">": a > b, ">=": a >= b, "<": a < b, "<=": a <= b}[op]
            except (KeyError, TypeError):
                return True

        rows = [r for r in rows if keep(r)]

    if sort in cols:
        k = cols.index(sort)
        rows.sort(key=lambda r: (r[k] is None,
                                 r[k] if isinstance(r[k], (int, float)) else str(r[k])),
                  reverse=bool(desc))
    return rows


_AGG = {
    "sum": lambda vs: round(sum(vs), 6),
    "count": len,
    "avg": lambda vs: round(sum(vs) / len(vs), 6) if vs else 0.0,
    "max": lambda vs: max(vs) if vs else 0.0,
    "min": lambda vs: min(vs) if vs else 0.0,
}


class WsRunIn(BaseModel):
    sid: str = "s0"
    worksheet: dict
    offset: int = 0


def _base_columns(sc, name, meta):
    from engine.calc_tables import COLUMNS as CALC_COLS
    if meta["layer"] == "calculated":
        return list(CALC_COLS.get(name, []))
    if meta["layer"] == "derived":
        return list(_derived_materialize(sc, sc.sid, dvt.get(name))[0])
    return list(sc.store.tables[name].colnames) if sc.has_table(name) else []


def _editable_columns(meta, base_cols, sid, name=None):
    """§42: only the base table's own columns, only for an input-layer table,
    only outside s0. Joined columns are never editable; a table with
    `whatif_columns` (§55 DemandAllocation) exposes just those; the §63
    decision tables (engine output) expose none."""
    from core.scenario import DECISION_TABLES

    if meta["layer"] != "input" or sid == ST.base.sid or name in DECISION_TABLES:
        return []
    cols = [c for c in base_cols if c != meta["key"]]
    allowed = meta.get("whatif_columns")
    return [c for c in cols if c in allowed] if allowed else cols


@app.post("/api/worksheet/run")
def worksheet_run(body: WsRunIn):
    need_loaded()

    t0 = perf_counter()
    ws = body.worksheet or {}
    sc = ST.sc(body.sid)
    name = ws.get("source")
    if not name:
        raise HTTPException(400, msg("ws.source_required"))
    meta = _table_meta(name)
    if meta is None:
        raise HTTPException(404, msg("data.unknown_table", table=name))
    if meta["layer"] == "derived":
        # the key defaults from the real output columns (§67.3)
        meta = {**meta, "key": dvt.default_key(dvt.get(name), _base_columns(sc, name, meta))}
    flt = ws.get("filter") or {}
    srt = ws.get("sort") or {}
    info = {}
    cols, rows = _fetch(sc, body.sid, name, q=flt.get("q", ""),
                        where=flt.get("where") or (),
                        sort=srt.get("col"), desc=bool(srt.get("desc")),
                        joins=ws.get("joins") or (), key_col=meta["key"], info=info)
    total = len(rows)

    # section 68: every chart shape is built by engine/charts.py over the whole
    # filtered set (never the page); `series` stays the legacy first series so
    # the tiles saved before v18 read exactly what they used to
    series, chart = [], None
    viz = charts.normalize_viz(ws.get("viz", "table"))
    cfg = charts.normalize_chart({**ws, "viz": viz}) if viz != "table" else None
    if cfg is not None:
        chart = charts.build_chart(cols, rows, cfg, viz, default_label=str(ws.get("name") or name))
        series = charts.legacy_series(chart)

    want = [c for c in (ws.get("columns") or cols) if c in cols]
    limit = max(1, min(int(ws.get("limit") or 50), 1000))
    offset = max(0, int(body.offset or 0))
    page = rows[offset:offset + limit]
    if want and want != cols:
        keep_idx = [cols.index(c) for c in want]
        page = [[r[i] for i in keep_idx] for r in page]

    out_cols = want or cols
    base_cols = _base_columns(sc, name, meta)
    base_set = set(base_cols)
    column_groups = [{"name": name, "label": bilabel(meta.get("en", name), meta.get("zh", name)),
                      "columns": [c for c in out_cols if c in base_set]}]
    for g in info.get("groups", []):
        mine = set(g["columns"])
        column_groups.append({"name": g["name"], "label": g["label"],
                              "columns": [c for c in out_cols if c in mine]})
    joins = info.get("joins", [])
    editable = [] if any(s["mode"] == "expand" for s in joins) \
        else _editable_columns(meta, base_cols, body.sid, name)

    return {"columns": out_cols, "rows": page, "total": total,
            "offset": offset, "limit": limit, "key": meta["key"],
            "editable_columns": editable,
            "joins": joins, "column_groups": column_groups,
            "series": series, "chart": chart,
            "ms": round((perf_counter() - t0) * 1000, 2)}


# -------------------------------------------------------- join suggest (§49)

_SUGGEST_SKIP = {"id", "Id", "Type", "Description",
                 "Pool",         # section 64.3: an inventory-pool label on several tables, not a key
                 "Attribute1", "Attribute2"}     # section 74: generic attribute columns, not keys
# the "which site" columns, most specific first; CustomerSite is a different thing
_SITE_COLS = ("Site", "PartSite", "AssemblySiteValue", "ComponentSiteValue",
              "TransferPartSite", "EDPartSite")
_NAME_COLS = ("Name", "PartName", "AssemblyName", "ComponentName", "TransferPartName",
              "EDPartName")


def _is_generic(col):
    return col in _SUGGEST_SKIP or col.endswith("Date")


def suggest_pairs(left_cols, right_cols):
    """§49 heuristics, in order: same-name columns (generic ones excluded),
    Name<->PartName, <X>Name<->Name, one site pair among the site columns,
    AssemblyName/ComponentName<->Name/PartName. Each left and each right column
    is used at most once; name pairs are listed before site pairs."""
    lset, rset = list(dict.fromkeys(left_cols)), set(right_cols)
    used_l, used_r, names, sites, same = set(), set(), [], [], []

    def take(l, r, bucket):
        if l in lset and r in rset and l not in used_l and r not in used_r:
            used_l.add(l)
            used_r.add(r)
            bucket.append([l, r])
            return True
        return False

    for c in lset:                                    # 1. same name
        if not _is_generic(c) and c in rset:
            take(c, c, names if c in _NAME_COLS else sites if c in _SITE_COLS else same)
    take("Name", "PartName", names)                   # 2.
    take("PartName", "Name", names)
    for c in lset:                                    # 3. <X>Name <-> Name
        if c.endswith("Name") and c != "Name":
            take(c, "Name", names)
    for r in rset:
        if r.endswith("Name") and r != "Name":
            take("Name", r, names)
    if not sites:                                     # 4. one site pair
        for l in _SITE_COLS:
            if any(take(l, r, sites) for r in _SITE_COLS):
                break
    for l in ("AssemblyName", "ComponentName"):       # 5.
        for r in ("Name", "PartName"):
            take(l, r, names)
    for r in ("AssemblyName", "ComponentName"):
        for l in ("Name", "PartName"):
            take(l, r, names)
    pairs = names + same + sites
    return pairs, msg("join.suggest_ok" if pairs else "join.suggest_none")


@app.get("/api/join/suggest")
def join_suggest(right: str = "", left_cols: str = "", left: str = ""):
    need_loaded()
    from data.registry import TABLES
    from engine.calc_tables import COLUMNS as CALC_COLS

    def cols_of(name):
        meta = _table_meta(name)
        if meta is None:
            raise HTTPException(404, msg("data.unknown_table", table=name))
        if meta["layer"] == "calculated":
            return list(CALC_COLS.get(name, []))
        if meta["layer"] == "derived":
            return list(_derived_materialize(ST.base, ST.base.sid, dvt.get(name))[0])
        return list(ST.base.store.tables[name].colnames) if ST.base.has_table(name) else []

    if not right:
        raise HTTPException(400, msg("join.right_required"))
    rcols = cols_of(right)
    if left_cols.strip():
        lcols = [c.strip() for c in left_cols.split(",") if c.strip()]
    elif left:
        lcols = cols_of(left[3:] if left.startswith("ws:") else left)
    else:
        raise HTTPException(400, msg("join.left_required"))
    pairs, reason = suggest_pairs(lcols, rcols)
    return {"pairs": pairs, "reason": reason}


# ------------------------------------------------------------ crosstab (§43)

_CT_COL_CAP = 60


def _agg_label(col, agg):
    """{"en": "Quantity sum", "zh": "Quantity 加總"}"""
    return bilabel(f"{col} {msg('agg.' + agg, _lang='en')}", f"{col} {msg('agg.' + agg, _lang='zh')}")


def _dim(spec):
    """'DueDate:month' -> ('DueDate', 'month'); only year/month/week are buckets."""
    col, _, b = spec.partition(":")
    return col, (b if b in ("year", "month", "week") else "")


def _bucket_value(v, bucket):
    """Date bucket for a value; a value that is not a date is returned as is
    (the suffix is ignored on non-date columns)."""
    if not bucket or v is None:
        return v
    s = str(v)
    try:
        d = date.fromisoformat(s[:10])
    except ValueError:
        return v
    if bucket == "year":
        return d.strftime("%Y")
    if bucket == "month":
        return d.strftime("%Y-%m")
    return (d - timedelta(days=d.weekday())).isoformat()


def _reduce_values(vals, agg):
    """Aggregate raw cell values: count/distinct ignore None, the numeric aggs
    ignore anything that is not a number."""
    if agg == "count":
        return sum(1 for v in vals if v is not None)
    if agg == "distinct":
        return len({v for v in vals if v is not None})
    nums = []
    for v in vals:
        try:
            nums.append(float(v))
        except (TypeError, ValueError):
            pass
    return _AGG.get(agg, _AGG["sum"])(nums)


class WsCrosstabIn(BaseModel):
    sid: str = "s0"
    worksheet: dict


@app.post("/api/worksheet/crosstab")
def worksheet_crosstab(body: WsCrosstabIn):
    """§43 pivot table over one (joined, filtered) table. Totals are recomputed
    from the underlying values, so avg/distinct totals are exact, and they cover
    what is returned (rows within the limit, columns within the cap)."""
    need_loaded()
    t0 = perf_counter()
    ws = body.worksheet or {}
    sc = ST.sc(body.sid)
    name = ws.get("source")
    if not name:
        raise HTTPException(400, msg("ws.source_required"))
    ct = _norm_crosstab(ws.get("crosstab"))
    if not ct["rows"]:
        raise HTTPException(400, msg("ct.rows_required"))
    if not ct["values"]:
        raise HTTPException(400, msg("ct.values_required"))
    flt = ws.get("filter") or {}
    cols, rows = _fetch(sc, body.sid, name, q=flt.get("q", ""),
                        where=flt.get("where") or (), joins=ws.get("joins") or ())
    out = _crosstab_compute(cols, rows, ct)
    out.pop("_max_n", None)
    out["ms"] = round((perf_counter() - t0) * 1000, 2)
    return out


def _crosstab_compute(cols, rows, ct):
    """§43 pivot over (cols, row lists). `_max_n` is, per value, the most raw
    values any one cell aggregated (§77.4 uses it to tell a one-row grain)."""
    rdims = [_dim(d) for d in ct["rows"]]
    cdims = [_dim(d) for d in ct["cols"]]
    for c, _b in rdims + cdims:
        if c not in cols:
            raise HTTPException(400, msg("ct.dim_missing", col=c))
    for v in ct["values"]:
        if v["col"] not in cols:
            raise HTTPException(400, msg("ct.value_missing", col=v["col"]))
    ri = [(cols.index(c), b) for c, b in rdims]
    ci = [(cols.index(c), b) for c, b in cdims]
    vi = [cols.index(v["col"]) for v in ct["values"]]
    aggs = [v["agg"] for v in ct["values"]]
    nv = len(vi)
    all_key, blank_key = msg("ct.all"), msg("ct.blank")     # "(All)" / "(Blank)" in the caller's language

    cells = {}                        # (row keys, col key) -> [raw values] per value
    for r in rows:
        keys = tuple(_bucket_value(r[i], b) for i, b in ri)
        if ci:
            ck = _bucket_value(r[ci[0][0]], ci[0][1])
            ck = blank_key if ck is None else str(ck)
        else:
            ck = all_key
        slot = cells.get((keys, ck))
        if slot is None:
            slot = cells[(keys, ck)] = [[] for _ in range(nv)]
        for k, i in enumerate(vi):
            slot[k].append(r[i])

    row_keys = sorted({k for k, _ in cells},
                      key=lambda ks: tuple((x is None, str(x)) for x in ks))
    col_keys = sorted({c for _, c in cells})
    total_rows = len(row_keys)
    truncated = total_rows > ct["limit"] or len(col_keys) > _CT_COL_CAP
    row_keys = row_keys[:ct["limit"]]
    col_keys = col_keys[:_CT_COL_CAP]

    data = []
    col_acc = {c: [[] for _ in range(nv)] for c in col_keys}
    grand = [[] for _ in range(nv)]
    for ks in row_keys:
        row_acc = [[] for _ in range(nv)]
        out_cells = {}
        for c in col_keys:
            slot = cells.get((ks, c))
            if slot is None:
                continue                                  # empty cell: omitted
            out_cells[c] = [_reduce_values(slot[k], aggs[k]) for k in range(nv)]
            for k in range(nv):
                row_acc[k].extend(slot[k])
                col_acc[c][k].extend(slot[k])
                grand[k].extend(slot[k])
        data.append({"keys": list(ks), "cells": out_cells,
                     "total": [_reduce_values(row_acc[k], aggs[k]) for k in range(nv)]})

    return {
        "rows": ct["rows"], "cols": col_keys,
        "values": [{"col": v["col"], "agg": v["agg"], "label": _agg_label(v["col"], v["agg"])}
                   for v in ct["values"]],
        "data": data,
        "col_totals": {c: [_reduce_values(col_acc[c][k], aggs[k]) for k in range(nv)]
                       for c in col_keys},
        "grand_total": [_reduce_values(grand[k], aggs[k]) for k in range(nv)],
        "total_rows": total_rows, "truncated": truncated,
        "_max_n": [max((len(sl[k]) for sl in cells.values()), default=0) for k in range(nv)],
    }


# ------------------------------------------------------- derived tables (§67)
#
# A derived table is a saved query (data/derived.py) that is materialised when
# read: _fetch over its source (rows + joins + filter), then group_by /
# aggregates / column selection. Nothing is stored in the Store; auto tables
# are cached per scenario on sc._derived keyed by a data stamp, manual tables
# are computed once in s0 and kept as a snapshot file. publish copies the rows
# into an input table of the base Store and replans once.

_DERIVED_ROLES = ("admin", "planner")


def _derived_http(e):
    return HTTPException(e.status, msg(e.key, **e.kw))


def _require_planner(request):
    u = user_of(request)
    if u.get("role") not in _DERIVED_ROLES:
        raise HTTPException(403, msg("derived.planner_required"))
    return u


def _derived_or_404(did):
    d = dvt.get(did)
    if d is None:
        raise HTTPException(404, msg("derived.not_found", id=did))
    return d


def _is_registry_table(name):
    from data.registry import TABLES
    return name in TABLES


def _is_publish_dest(name):
    from core.scenario import DECISION_TABLES
    from data.registry import TABLES
    meta = TABLES.get(name)
    return meta is not None and meta["layer"] == "input" and name not in DECISION_TABLES


def _table_columns_hint(name):
    """Column names of a table without materialising anything: the Store's
    column list, the calculated table's fixed columns, or a derived table's
    definition-implied columns."""
    from data.registry import TABLES
    from engine.calc_tables import COLUMNS as CALC_COLS

    meta = TABLES.get(name)
    if meta is not None:
        if meta["layer"] == "calculated":
            return list(CALC_COLS.get(name, []))
        if ST.loaded and ST.base.has_table(name):
            return list(ST.base.store.tables[name].colnames)
        return list(SCHEMA.get(name, []))
    d = dvt.get(name)
    if d is None:
        return []
    return _derived_cols_hint(d)


def _derived_cols_hint(d):
    return dvt.output_columns_hint(d["query"], _table_columns_hint(d["query"]["source"]))


def _derived_key_hint(d):
    return d["key"] or dvt.default_key(d, _derived_cols_hint(d))


def _derived_stamp(sc, sid, d):
    """§67.3: the data a derived table was computed from, as a JSON string so it
    survives the snapshot file. The planner result id is part of it only when a
    calculated table is read somewhere in the dependency closure."""
    from data.registry import TABLES

    tables = dvt.base_tables(d["id"])
    calc = any((TABLES.get(t) or {}).get("layer") == "calculated" for t in tables)
    res_id = id(ST.planner(sid).res) if calc else None
    deps = []
    for x in dvt.closure(d["id"]):
        if x["id"] == d["id"]:
            continue
        snap = dvt.load_snapshot(x["id"]) if x["refresh"] == "manual" else None
        deps.append([x["id"], x["version"], snap.get("computed_at") if snap else None])
    # a what-if edit of a plain value column bumps no epoch (only key / forecast
    # columns do) and an incremental replan keeps the same result object, so the
    # overlay cells of the chain are part of the stamp too: those of the tables
    # read, or of every table when a calculated table is involved
    sig = _overlay_signature(sc, None if calc else set(tables))
    return json.dumps([list(sc.chain_epoch()), list(sc.chain_fepoch()), sc.depoch, res_id, deps, sig])


def _overlay_signature(sc, tables=None):
    """[(sid, table, col, cells, crc)] over the scenario chain's overlays, in a
    stable form (no process-random hashing, so a snapshot's stamp compares
    across restarts)."""
    out = []
    for s in sc.chain():
        for (table, col), d in s.overlay.items():
            if tables is not None and table not in tables:
                continue
            body = repr(sorted(d.items(), key=lambda kv: str(kv[0]))).encode("utf-8", "replace")
            out.append([s.sid, table, col, len(d), zlib.crc32(body)])
    return out


def _derived_compute(sc, sid, d):
    """One materialisation: (cols, rows, synth_id, ms)."""
    t0 = perf_counter()
    q = d["query"]
    src = _table_meta(q["source"])
    if src is None:
        raise HTTPException(400, msg("derived.unknown_source", table=q["source"]))
    cols, rows = _fetch(sc, sid, q["source"], q=q["filter"]["q"], where=q["filter"]["where"],
                        joins=q["joins"], key_col=src["key"])
    try:
        out_cols, out_rows, synth = dvt.shape_rows(cols, rows, q)
    except dvt.DerivedError as e:
        raise _derived_http(e)
    return out_cols, out_rows, synth, round((perf_counter() - t0) * 1000, 2)


def _derived_write_snapshot(d):
    """manual: compute in s0 and keep the rows on disk (and in memory)."""
    need_loaded()
    base = ST.base
    cols, rows, synth, ms = _derived_compute(base, base.sid, d)
    snap = {"id": d["id"], "version": d["version"], "stamp": _derived_stamp(base, base.sid, d),
            "cols": cols, "rows": rows, "synth_id": synth, "computed_at": _now(), "ms": ms}
    return dvt.save_snapshot(d["id"], snap)


def _derived_snapshot(d):
    snap = dvt.load_snapshot(d["id"])
    if snap is None:
        snap = _derived_write_snapshot(d)
    return snap


def _derived_materialize(sc, sid, d):
    """(cols, rows) of a derived table as scenario `sid` sees it. The row list
    is a fresh list (callers sort in place); the inner rows are shared."""
    if d["refresh"] == "manual":
        snap = _derived_snapshot(d)
        return list(snap["cols"]), list(snap["rows"])
    cache = sc.__dict__.setdefault("_derived", {})
    stamp = _derived_stamp(sc, sid, d)
    hit = cache.get(d["id"])
    if hit is not None and hit["version"] == d["version"] and hit["stamp"] == stamp:
        return list(hit["cols"]), list(hit["rows"])
    cols, rows, synth, ms = _derived_compute(sc, sid, d)
    cache[d["id"]] = {"version": d["version"], "stamp": stamp, "cols": cols, "rows": rows,
                      "synth_id": synth, "computed_at": _now(), "ms": ms}
    return list(cols), list(rows)


def _derived_drop_cache(did=None):
    for sc in ST.scenarios.values():
        cache = sc.__dict__.get("_derived")
        if not cache:
            continue
        if did is None:
            cache.clear()
        else:
            cache.pop(did, None)


def _derived_status(sc, sid, d):
    st = {"rows": None, "computed_at": None, "ms": None, "stale": False,
          "snapshot": d["refresh"] == "manual"}
    try:
        if d["refresh"] == "manual":
            snap = _derived_snapshot(d)
            st.update(rows=len(snap["rows"]), computed_at=snap.get("computed_at"), ms=snap.get("ms"))
            try:
                st["stale"] = snap.get("stamp") != _derived_stamp(ST.base, ST.base.sid, d)
            except HTTPException:
                st["stale"] = True
        else:
            _derived_materialize(sc, sid, d)
            hit = sc.__dict__["_derived"][d["id"]]
            st.update(rows=len(hit["rows"]), computed_at=hit["computed_at"], ms=hit["ms"])
    except HTTPException as e:
        st["error"] = e.detail if isinstance(e.detail, str) else json.dumps(e.detail, ensure_ascii=False)
    return st


def _derived_worksheets(did):
    """Worksheets reading the derived table (source or join)."""
    _ensure_workbooks()
    out = []
    for w in WB["worksheets"].values():
        if w.get("source") == did or any(j.get("table") == did for j in (w.get("joins") or [])):
            out.append(w["id"])
    return out


def _derived_publish_rows(d):
    """Row dicts to write into the publish destination (manual: the snapshot;
    auto: computed in s0 now)."""
    pub = d.get("publish")
    if not pub:
        raise HTTPException(400, msg("derived.publish_not_set", id=d["id"]))
    if not _is_publish_dest(pub["table"]) or not ST.base.has_table(pub["table"]):
        raise HTTPException(400, msg("derived.publish_dest_invalid", table=pub["table"]))
    if d["refresh"] == "manual":
        snap = _derived_snapshot(d)
        cols, rows, synth = snap["cols"], snap["rows"], bool(snap.get("synth_id"))
    else:
        cols, rows, synth, _ms = _derived_compute(ST.base, ST.base.sid, d)
    dest_cols = ST.store.tables[pub["table"]].colnames
    try:
        return dvt.publish_rows(d["id"], cols, rows, synth, dest_cols, pub["map"])
    except dvt.DerivedError as e:
        raise _derived_http(e)


def _derived_write_table(dest, dict_rows):
    """Whole-table replace in the base Store (colnames kept)."""
    t = ST.store.tables[dest]
    t.cols = {c: [] for c in t.colnames}
    t.n = 0
    t.next_idx = 0
    t.id_index = {}
    for r in dict_rows:
        t.append(r)


def _derived_replan():
    """After the base Store changed underneath every scenario: invalidate the
    row caches, rebuild the base plan once, let child planners rebuild lazily."""
    base = ST.base
    base._bump()                       # new row set -> every scenario's rows() cache is stale
    ST.counts = ST.store.counts()
    for sid in list(ST.planners):
        if sid != base.sid:
            del ST.planners[sid]
    ip = ST.planners.get(base.sid)
    if ip is None:
        ip = ST.planners[base.sid] = IncrementalPlanner(base, TODAY)
    ip.full()
    ST.full_ms = ip.last["ms"]
    _derived_drop_cache()
    return ip.last["ms"]


def _derived_publish(d, by, note=""):
    rows = _derived_publish_rows(d)
    _derived_write_table(d["publish"]["table"], rows)
    _audit(by, "derived.publish",
           f"Published derived table {d['id']} into {d['publish']['table']}: {len(rows)} rows{note}")
    return len(rows)


def _derived_after_load(by=""):
    """§67.4 (1): publish every derived table that has a target, in DAG order,
    then ONE full replan. A broken definition is logged and skipped."""
    defs = [d for d in dvt.topo_order() if d.get("publish")]
    if not defs or not ST.loaded:
        return 0
    n = 0
    for d in defs:
        try:
            _derived_publish(d, by, note=" (on load)")
            n += 1
        except HTTPException as e:                  # noqa: PERF203
            _log.warning("derived publish of %s skipped on load: %s", d["id"], e.detail)
    if n:
        _derived_replan()
    return n


def _derived_out(sc, sid, d):
    return {**d, "status": _derived_status(sc, sid, d)}


class DerivedPreviewIn(BaseModel):
    sid: str = "s0"
    query: dict = {}
    limit: int = 50


class DerivedSidIn(BaseModel):
    sid: str = "s0"


@app.get("/api/derived")
def derived_list(request: Request, sid: str = "s0"):
    need_loaded()
    u = user_of(request)
    sc = ST.sc(sid)
    defs = sorted(dvt.all_defs(), key=lambda x: x["id"])
    if u.get("role") not in _DERIVED_ROLES:
        defs = [d for d in defs if d["visible"]]
    return {"derived": [_derived_out(sc, sid, d) for d in defs], "sid": sid}


def _derived_build(body, u, old=None):
    body = body if isinstance(body, dict) else {}
    if "publish" in body and body.get("publish") is not None and not is_admin(u):
        raise HTTPException(403, msg("derived.publish_admin"))
    if old is not None and "publish" in body and body.get("publish") is None and old.get("publish") \
            and not is_admin(u):
        raise HTTPException(403, msg("derived.publish_admin"))
    try:
        return dvt.build_definition(body, is_table=_is_registry_table, is_publish_dest=_is_publish_dest,
                                    old=old, owner=u["username"], now=_now())
    except dvt.DerivedError as e:
        raise _derived_http(e)


@app.post("/api/derived")
def derived_create(body: dict, request: Request):
    u = _require_planner(request)
    d = _derived_build(body, u)
    dvt.put(d)
    dvt.save()
    if d["refresh"] == "manual" and ST.loaded:
        try:
            _derived_write_snapshot(d)
        except HTTPException:
            dvt.remove(d["id"])
            dvt.save()
            raise
    _audit(u["username"], "derived.create", f"Created derived table {d['id']} \"{d['name']}\"")
    sc = ST.base if ST.loaded else None
    return _derived_out(sc, sc.sid, d) if sc is not None else {**d, "status": None}


@app.put("/api/derived/{did}")
def derived_update(did: str, body: dict, request: Request):
    u = _require_planner(request)
    old = _derived_or_404(did)
    d = _derived_build(body, u, old=old)
    query_changed = d["query"] != old["query"] or d["key"] != old["key"]
    dvt.put(d)
    dvt.save()
    _derived_drop_cache(did)
    if d["refresh"] == "manual":
        if (query_changed or old["refresh"] != "manual") and ST.loaded:
            try:
                _derived_write_snapshot(d)
            except HTTPException:
                dvt.put(old)
                dvt.save()
                raise
    else:
        dvt.delete_snapshot(did)
    _audit(u["username"], "derived.update", f"Updated derived table {did} to version {d['version']}")
    sc = ST.base if ST.loaded else None
    return _derived_out(sc, sc.sid, d) if sc is not None else {**d, "status": None}


@app.delete("/api/derived/{did}")
def derived_delete(did: str, request: Request):
    u = _require_planner(request)
    _derived_or_404(did)
    deps = dvt.dependents(did)
    if deps:
        raise HTTPException(409, {"message": msg("derived.in_use", ids=", ".join(deps)),
                                  "dependents": deps})
    sheets = _derived_worksheets(did)
    dvt.remove(did)
    dvt.save()
    dvt.delete_snapshot(did)
    _derived_drop_cache(did)
    _audit(u["username"], "derived.delete", f"Deleted derived table {did}")
    return {"ok": True, "id": did, "worksheets": sheets}


@app.post("/api/derived/preview")
def derived_preview(body: DerivedPreviewIn, request: Request):
    need_loaded()
    user_of(request)
    t0 = perf_counter()
    sc = ST.sc(body.sid)
    q = dvt.norm_query(body.query)
    for t in [q["source"]] + [str(j["table"]) for j in q["joins"]]:
        if not (_is_registry_table(t) or dvt.is_derived(t)):
            raise HTTPException(400, msg("derived.unknown_source", table=t))
    cols, rows, _synth, _ms = _derived_compute(sc, body.sid, {"id": "", "query": q})
    limit = max(1, min(int(body.limit or 50), 500))
    return {"columns": cols, "rows": rows[:limit], "total": len(rows),
            "ms": round((perf_counter() - t0) * 1000, 2)}


@app.post("/api/derived/{did}/recompute")
def derived_recompute(did: str, body: DerivedSidIn, request: Request):
    need_loaded()
    u = _require_planner(request)
    d = _derived_or_404(did)
    sc = ST.sc(body.sid)
    if d["refresh"] == "manual":
        _derived_write_snapshot(d)
    _derived_drop_cache(did)
    _audit(u["username"], "derived.recompute", f"Recomputed derived table {did}", sid=body.sid)
    return _derived_status(sc, body.sid, d)


@app.post("/api/derived/{did}/publish")
def derived_publish(did: str, request: Request):
    need_loaded()
    u = user_of(request)
    if not is_admin(u):
        raise HTTPException(403, msg("derived.publish_admin"))
    d = _derived_or_404(did)
    n = _derived_publish(d, u["username"])
    ms = _derived_replan()
    return {"table": d["publish"]["table"], "published_rows": n, "replanned_ms": ms}


@app.get("/api/derived/graph")
def derived_graph(request: Request):
    user_of(request)
    nodes, edges = {}, []
    for d in dvt.topo_order():
        nodes[d["id"]] = "derived"
        for t in dvt.tables_of(d):
            nodes.setdefault(t, "derived" if dvt.is_derived(t) else "table")
            edges.append([t, d["id"]])
        if d.get("publish"):
            nodes.setdefault(d["publish"]["table"], "table")
            edges.append([d["id"], d["publish"]["table"]])
    _ensure_workbooks()
    for w in WB["worksheets"].values():
        refs = [w.get("source")] + [j.get("table") for j in (w.get("joins") or [])]
        refs = [r for r in refs if r and dvt.is_derived(r)]
        if not refs:
            continue
        nodes[w["id"]] = "worksheet"
        for r in refs:
            edges.append([r, w["id"]])
    return {"nodes": [{"id": k, "kind": v} for k, v in nodes.items()], "edges": edges}


@app.get("/api/derived/{did}/lineage")
def derived_lineage(did: str, request: Request):
    """Section 67.8: the tables behind a derived table, all the way up, and where
    each of its columns comes from. Definition-level only (nothing is
    materialised), so it answers in milliseconds on any dataset."""
    u = user_of(request)
    d = _derived_or_404(did)
    if not d["visible"] and u.get("role") not in _DERIVED_ROLES:
        raise HTTPException(404, msg("derived.not_found", id=did))
    lineage = {}

    def cols_of(name):
        if dvt.is_derived(name):
            return [c["col"] for c in lin_of(name)["columns"]]
        return _table_columns_hint(name)

    def lin_of(x):
        if x not in lineage:
            lineage[x] = dvt.column_lineage(dvt.get(x)["query"], cols_of)
        return lineage[x]

    nodes, edges = [], []
    for dd in dvt.closure(did):                    # dependencies first
        ln = lin_of(dd["id"])
        nodes.append({"id": dd["id"], "kind": "derived", "layer": "derived", "name": dd["name"],
                      "visible": dd["visible"], "refresh": dd["refresh"],
                      "columns": [c["col"] for c in ln["columns"]]})
        edges.append({"from": ln["source"], "to": dd["id"], "role": "source"})
        for j in ln["joins"]:
            edges.append({"from": j["table"], "to": dd["id"], "role": "join", "type": j["type"],
                          "mode": j["mode"], "prefix": j["prefix"], "on": j["on"],
                          "columns": j["columns"]})
    for t in dvt.base_tables(did):
        meta = _table_meta(t)
        nodes.append({"id": t, "kind": "table", "layer": meta["layer"] if meta else None,
                      "name": None, "columns": _table_columns_hint(t)})
    trace = {c["col"]: dvt.trace_column(did, c["col"], lineage) for c in lineage[did]["columns"]}
    return {"root": did, "nodes": nodes, "edges": edges, "lineage": lineage, "trace": trace}


@app.get("/api/derived/{did}")
def derived_get(did: str, request: Request, sid: str = "s0"):
    """One definition with its status in ``sid`` (section 67.5 addendum).
    Declared after /api/derived/graph so the literal route wins the match."""
    need_loaded()
    u = user_of(request)
    d = _derived_or_404(did)
    if not d["visible"] and u.get("role") not in _DERIVED_ROLES:
        raise HTTPException(404, msg("derived.not_found", id=did))
    sc = ST.sc(sid)
    return _derived_out(sc, sid, d)


@app.get("/api/workbooks")
def list_workbooks():
    _ensure_workbooks()
    _fill_network_seed()
    return {"workbooks": list(WB["workbooks"].values()),
            "worksheets": list(WB["worksheets"].values())}


def _owner_for(old, body, u):
    """Owner of an upserted object: unchanged when it exists; otherwise the
    login (an admin may hand a new object to someone else)."""
    if old is not None:
        return old.get("owner") or ""
    if body.get("owner") and is_admin(u):
        return str(body["owner"])
    return u["username"]


def _check_object_owner(request, obj):
    u = user_of(request)
    if is_admin(u) or not obj.get("owner") or obj["owner"] == u["username"]:
        return u
    raise HTTPException(403, msg("auth.object_owner_required"))


@app.post("/api/workbooks")
def upsert_workbook(body: dict, request: Request):
    """Upsert a workbook or dashboard (§38); fields left out keep their value."""
    _ensure_workbooks()
    u = user_of(request)
    wid = str(body.get("id") or _new_id("wb"))
    old = WB["workbooks"].get(wid)
    if old is not None:
        _check_object_owner(request, old)       # shared objects are read / save-as only
    now = _now()
    merged = {**(old or {}), **body, "id": wid}
    merged["owner"] = _owner_for(old, body, u)
    merged["created_at"] = (old or {}).get("created_at") or now
    merged["updated_at"] = now
    wb = _norm_wb(merged, now)
    WB["workbooks"][wid] = wb
    _bump_seq(wid, "wb")
    _save_workbooks()
    return wb                        # echoed with its id; the UI adopts it


@app.delete("/api/workbooks/{wid}")
def delete_workbook(wid: str, request: Request):
    _ensure_workbooks()
    wb = WB["workbooks"].get(wid)
    if wb is None:
        raise HTTPException(404, msg("wb.not_found", id=wid))
    _check_object_owner(request, wb)
    WB["workbooks"].pop(wid, None)
    _save_workbooks()
    return {"ok": True}


@app.post("/api/worksheets")
def upsert_worksheet(body: dict, request: Request):
    _ensure_workbooks()
    u = user_of(request)
    wid = str(body.get("id") or _new_id("ws"))
    old = WB["worksheets"].get(wid)
    if old is not None:
        _check_object_owner(request, old)       # shared objects are read / save-as only
    now = _now()
    merged = {**(old or {}), **body, "id": wid}
    merged["owner"] = _owner_for(old, body, u)
    merged["updated_at"] = now
    ws = _norm_ws(merged, now, strict=True)
    WB["worksheets"][wid] = ws
    _bump_seq(wid, "ws")
    _save_workbooks()
    return ws


@app.delete("/api/worksheets/{wid}")
def delete_worksheet(wid: str, request: Request):
    _ensure_workbooks()
    ws = WB["worksheets"].get(wid)
    if ws is None:
        raise HTTPException(404, msg("ws.not_found", id=wid))
    _check_object_owner(request, ws)
    WB["worksheets"].pop(wid, None)
    for wb in WB["workbooks"].values():
        wb["tiles"] = [t for t in wb.get("tiles", []) if t.get("worksheet") != wid]
        wb["sheets"] = [s for s in wb.get("sheets", []) if s != wid]
    _save_workbooks()
    return {"ok": True}


# ---------------------------------------------- worksheet lineage (section 82)

_ENGINE_KINDS = ("pivot", "network", "bom", "balance")
_SQL_NOISE = re.compile(r"""'(?:[^'\\]|\\.|'')*'|"(?:[^"\\]|\\.|"")*"|--[^\n]*|\#[^\n]*|/\*.*?\*/""", re.S)
_SQL_WORD = re.compile(r"`([^`]+)`|([A-Za-z_][A-Za-z0-9_]*)")


def _sql_parts(sql):
    """Section 82: ([(cte name, body)], main statement) of one SELECT, with string
    literals and comments blanked. A statement without WITH has no parts."""
    s = _SQL_NOISE.sub(" ", str(sql or "")).strip().rstrip(";")
    m = re.match(r"(?is)\s*with\s+(recursive\s+)?", s)
    if not m:
        return [], s
    i, parts = m.end(), []
    while True:
        m = re.compile(r"\s*`?([A-Za-z_][A-Za-z0-9_]*)`?\s*(\([^()]*\))?\s*as\s*\(", re.I).match(s, i)
        if not m:
            return [], s                                # not the shape we know: treat as one statement
        depth, j = 1, m.end()
        while j < len(s) and depth:
            depth += (s[j] == "(") - (s[j] == ")")
            j += 1
        parts.append((m.group(1), s[m.end():j - 1]))
        k = re.compile(r"\s*,").match(s, j)
        if not k:
            return parts, s[j:]
        i = k.end()


def _sql_reads(text, known):
    """Names of ``known`` ({lower name: display name}) that ``text`` mentions, in order."""
    out = []
    for m in _SQL_WORD.finditer(text):
        name = known.get((m.group(1) or m.group(2)).lower())
        if name and name not in out:
            out.append(name)
    return out


def _ut_meta_by_name():
    try:
        return {m["name"].lower(): m for m in UT.list_tables()}
    except Exception:                                   # no app database: SQL sheets cannot exist either
        return {}


def _ws_lineage(ws, ut_meta=None):
    """Section 82: every object behind one worksheet, upstream first, with the
    configured operation of each step. Definition-level (nothing is run).
    ``ut_meta`` is the user-table list when the caller already has it."""
    from data.registry import TABLES

    nodes, edges = {}, []
    if ut_meta is None:
        ut_meta = _ut_meta_by_name()
    lin_cache = {}

    def cols_of(name):
        if dvt.is_derived(name):
            return [c["col"] for c in lin_of(name)["columns"]]
        return _table_columns_hint(name)

    def lin_of(x):
        if x not in lin_cache:
            lin_cache[x] = dvt.column_lineage(dvt.get(x)["query"], cols_of)
        return lin_cache[x]

    def query_ops(src, joins, flt, group_by=(), aggregates=(), columns=()):
        ops = [{"op": "source", "table": src}] if src else []
        for j in joins or ():
            ops.append({"op": "join", "table": j["table"], "type": j.get("type") or "left",
                        "mode": j.get("mode") or "first", "on": [list(p) for p in j.get("on") or ()],
                        "columns": list(j.get("columns") or ()),
                        "aggregates": [dict(a) for a in j.get("aggregates") or ()]})
        flt = flt or {}
        if flt.get("q") or flt.get("where"):
            ops.append({"op": "filter", "q": flt.get("q") or "",
                        "where": [{"col": w.get("col"), "op": w.get("op"), "value": w.get("value")}
                                  for w in flt.get("where") or ()]})
        if group_by:
            ops.append({"op": "group", "by": list(group_by),
                        "aggregates": [{"col": a.get("col"), "agg": a.get("agg"), "as": a.get("as")}
                                       for a in aggregates or ()]})
        elif columns:
            ops.append({"op": "select", "columns": [{"col": c["col"], "as": c.get("as")} for c in columns]})
        return ops

    def add_table(name):
        """A node for a registry table, a derived table (with its whole
        upstream), or a user table; returns the node id."""
        if name in nodes:
            return name
        if dvt.is_derived(name):
            d = dvt.get(name)
            q = d["query"]
            nodes[name] = {"id": name, "kind": "derived", "layer": "derived", "name": d.get("name") or name,
                           "columns": [c["col"] for c in lin_of(name)["columns"]],
                           "refresh": d.get("refresh"), "visible": bool(d.get("visible", True)),
                           "publish": (d.get("publish") or {}).get("table"),
                           "ops": query_ops(q["source"], q["joins"], q["filter"], q["group_by"],
                                            q["aggregates"], q["columns"])}
            for t in dvt.tables_of(d):
                edges.append({"from": add_table(t), "to": name,
                              "role": "source" if t == q["source"] else "join"})
            return name
        meta = TABLES.get(name)
        if meta is not None:
            nodes[name] = {"id": name, "kind": "table", "layer": meta.get("layer"),
                           "name": bilabel(meta.get("en", name), meta.get("zh", name)),
                           "columns": _table_columns_hint(name), "ops": []}
            return name
        um = ut_meta.get(name.lower())
        if um is not None:
            nid = "ut:" + um["name"]
            if nid not in nodes:
                nodes[nid] = {"id": nid, "kind": "usertable", "layer": "user", "name": um.get("label") or um["name"],
                              "table": um["name"], "columns": [c["name"] for c in um.get("columns") or ()],
                              "key": list(um.get("key") or ()), "ops": []}
            return nid
        nid = "?:" + name
        nodes.setdefault(nid, {"id": nid, "kind": "unknown", "layer": None, "name": name, "columns": [], "ops": []})
        return nid

    kind = ws.get("kind")
    root = "ws:" + ws["id"]
    ops, sql, writes = [], None, []
    if kind in _ENGINE_KINDS:
        nodes["engine"] = {"id": "engine", "kind": "engine", "layer": "calculated", "name": "", "columns": [], "ops": []}
        edges.append({"from": "engine", "to": root, "role": "engine"})
        ops.append({"op": "engine", "view": kind})
    elif kind == "datagrid":
        if ws.get("table"):
            edges.append({"from": add_table(ws["table"]), "to": root, "role": "source"})
        ops = query_ops(ws.get("table"), (), ws.get("filter"))
        if not ws.get("readonly") and ws.get("table"):
            writes.append({"table": ws["table"], "column": None})
    elif kind == "sql":
        sql = ws.get("sql") or ""
        read = []
        try:
            _stmt, idents = UT.scan_sql(sql)
        except UT.UTError:
            idents = []
        seen = set()
        for w in idents:
            lw = w.lower()
            if lw in seen:
                continue
            seen.add(lw)
            if lw.startswith("ref_") and len(w) > 4:
                name = w[4:]
                real = next((t for t in list(TABLES) + [d["id"] for d in dvt.all_defs()] if t.lower() == name.lower()), name)
                edges.append({"from": add_table(real), "to": root, "role": "sql", "ref": True})
                read.append("ref_" + real)
            elif lw in ut_meta:
                edges.append({"from": add_table(w), "to": root, "role": "sql", "ref": False})
                read.append(ut_meta[lw]["name"])
        # the layers inside the statement: each WITH part and what it reads
        known = {t.lower(): t for t in read}
        parts, main = _sql_parts(sql)
        ctes = []
        for name, body in parts:
            ctes.append({"name": name, "reads": _sql_reads(body, known)})
            known[name.lower()] = name
        ops.append({"op": "sql", "tables": read, "ctes": ctes,
                    "final": _sql_reads(main, known) if ctes else []})
        flt = ws.get("filter") or {}
        if flt.get("q") or flt.get("where"):
            ops += query_ops(None, (), flt)
    else:                                               # table / crosstab
        src = ws.get("source") or ""
        if src:
            edges.append({"from": add_table(src), "to": root, "role": "source"})
        for j in ws.get("joins") or ():
            edges.append({"from": add_table(j["table"]), "to": root, "role": "join"})
        ops = query_ops(src, ws.get("joins"), ws.get("filter"))
        if ws.get("group_by") and ws.get("viz") not in (None, "table"):
            ops.append({"op": "group", "by": [ws["group_by"]] if isinstance(ws["group_by"], str) else list(ws["group_by"]),
                        "aggregates": [{"col": ws.get("measure"), "agg": ws.get("agg") or "sum", "as": None}]})
    ct = ws.get("crosstab")
    if ct and ct.get("rows") and ct.get("values"):
        ops.append({"op": "pivot", "rows": list(ct["rows"]), "cols": list(ct.get("cols") or ()),
                    "values": [{"col": v["col"], "agg": v.get("agg") or "sum"} for v in ct["values"]]})
        for v in ct["values"]:
            e = v.get("edit")
            if e and not any(x["table"] == e["table"] and x["column"] == e["column"] for x in writes):
                writes.append({"table": e["table"], "column": e["column"]})
    elif ws.get("viz") and ws.get("viz") != "table":
        ops.append({"op": "chart", "viz": ws["viz"]})
    for wr in writes:
        nid = add_table(wr["table"])
        if not any(e["from"] == root and e["to"] == nid for e in edges):
            edges.append({"from": root, "to": nid, "role": "writeback"})
    nodes[root] = {"id": root, "kind": "worksheet", "layer": None, "name": ws.get("name") or ws["id"],
                   "sheet_kind": kind, "columns": [], "ops": ops}

    # level = longest read path from a stored object to this one (write-back edges do not count)
    ups = {}
    for e in edges:
        if e["role"] != "writeback":
            ups.setdefault(e["to"], []).append(e["from"])
    level = {}

    def lv(n, trail=()):
        if n in level:
            return level[n]
        if n in trail:
            return 0
        level[n] = 1 + max((lv(u, trail + (n,)) for u in ups.get(n, ())), default=-1)
        return level[n]

    for n in nodes:
        nodes[n]["level"] = lv(n)

    upstream, stack = [], list(ups.get(root, ()))      # everything the sheet reads, however far up
    while stack:
        n = stack.pop()
        if n not in upstream:
            upstream.append(n)
            stack.extend(ups.get(n, ()))
    direct_up = [nodes[n] for n in dict.fromkeys(ups.get(root, ()))]
    reshaped = any(o["op"] in ("join", "group", "sql", "pivot") for o in ops)
    if kind in _ENGINE_KINDS:
        mode = "engine"
    elif len(direct_up) == 1 and not reshaped and direct_up[0]["kind"] in ("table", "usertable"):
        mode = "calculated" if direct_up[0]["layer"] == "calculated" else "direct"
    else:
        mode = "composed"
    order = sorted(nodes.values(), key=lambda n: (n["level"], n["kind"] == "worksheet", n["id"]))
    return {"sheet": {"id": ws["id"], "name": ws.get("name") or ws["id"], "kind": kind}, "root": root,
            "mode": mode, "depth": nodes[root]["level"],
            "sources": sorted(n for n in upstream if not ups.get(n)),
            "intermediates": sorted(n for n in upstream if nodes[n]["kind"] == "derived"),
            "nodes": order, "edges": edges, "sql": sql, "writes": writes}


@app.get("/api/worksheets/{wid}/lineage")
def worksheet_lineage(wid: str, request: Request):
    """Section 82: where a worksheet's data comes from, the whole way up."""
    user_of(request)
    _ensure_workbooks()
    ws = WB["worksheets"].get(wid)
    if ws is None:
        raise HTTPException(404, msg("ws.not_found", id=wid))
    return _ws_lineage(ws)


@app.get("/api/worksheet-lineage")
def worksheet_lineage_summary(request: Request):
    """Section 82: {worksheet id: {mode, depth, sources, intermediates}} for every worksheet."""
    user_of(request)
    _ensure_workbooks()
    out = {}
    ut_meta = _ut_meta_by_name()                    # read once, not once per worksheet
    for wid, ws in list(WB["worksheets"].items()):
        try:
            ln = _ws_lineage(ws, ut_meta)
        except Exception:                               # a broken definition must not hide the others
            continue
        out[wid] = {"mode": ln["mode"], "depth": ln["depth"], "sources": len(ln["sources"]),
                    "intermediates": len(ln["intermediates"])}
    return {"worksheets": out}


@app.post("/api/workbooks/save")
def save_workbooks():
    """Kept for the PoC page; every upsert/delete already saves."""
    _ensure_workbooks()
    return _save_workbooks()


@app.get("/workbook")
def p_workbook():
    return page("workbook.html")


# -------------------------------------------------------------- pivot grid

_MEASURES = ("projected", "demand", "sched_receipt", "planned_receipt")


def _bucket_start(iso, bucket):
    from datetime import date, timedelta
    d = date.fromisoformat(iso)
    if bucket == "month":
        return d.replace(day=1).isoformat()
    return (d - timedelta(days=d.weekday())).isoformat()


def _pivot_rows(sc, ip, bucket, q, type_, site, only_late, sort, desc):
    """Candidate nodes for the grid, filtered and sorted but not paged."""
    from engine.mrp import get_index

    res = ip.result()
    ix = get_index(sc)
    ql = (q or "").strip().lower()
    out = []
    for node, nr in res.nodes.items():
        if not nr.events:
            continue
        pidx = ix.part.get(node)
        if pidx is None:
            continue
        ptype = sc.get("Part", pidx, "Type")
        psite = sc.get("Part", pidx, "Site")
        if type_ and ptype != type_:
            continue
        if site and psite != site:
            continue
        fam = sc.get("Part", pidx, "ProductFamily")
        if ql and ql not in f"{node} {ptype} {fam or ''}".lower():
            continue
        late = max((p["late_days"] for p in nr.planned), default=0)
        if only_late and late <= 0:
            continue
        out.append({
            "node": node, "part": sc.get("Part", pidx, "Name"), "site": psite,
            "type": ptype, "family": fam,
            "uom": sc.get("Part", pidx, "UnitOfMeasure"),
            "onhand": ix.onhand.get(node, 0.0), "late_days": late,
            "planned_orders": len(nr.planned),
        })
    key = {"late_days": lambda r: (r["late_days"], r["node"]),
           "onhand": lambda r: (r["onhand"], r["node"])}.get(sort, lambda r: r["node"])
    out.sort(key=key, reverse=bool(desc))
    return out, res


def _cells_for(res, node, bucket, measure, today):
    """One node's time-phased values, with everything before today folded into 'past'."""
    cells = {}
    past_last = None
    for r in res.node_table(node, bucket):
        b = r["bucket"]
        v = r[measure]
        if b < _bucket_start(today, bucket):
            if measure == "projected":
                past_last = v
            else:
                cells["past"] = round(cells.get("past", 0.0) + v, 6)
        else:
            cells[b] = v
    if measure == "projected" and past_last is not None:
        cells["past"] = past_last
    return cells


def _densify(cells, columns, measure, onhand):
    """Give every column a value. node_table() only emits buckets that have
    events, so a running balance must carry the last value forward (no event
    means the balance did not move, starting from on-hand); a flow measure is
    simply 0 in an empty bucket. The grid then never shows a blank that could
    be read as "no data"."""
    out = {}
    carry = onhand if measure == "projected" else 0.0
    for c in columns:
        if c in cells:
            carry = cells[c]
        elif measure != "projected":
            carry = 0.0
        out[c] = carry
    return out


@app.get("/api/scenario/{sid}/pivot")
def api_pivot(sid: str, measure: str = "projected", bucket: str = "week",
              q: str = "", type: str = "", site: str = "", only_late: bool = False,
              sort: str = "node", desc: bool = False, offset: int = 0, limit: int = 200):
    need_loaded()
    t0 = perf_counter()
    if measure not in _MEASURES:
        raise HTTPException(400, msg("pivot.measure", allowed=", ".join(_MEASURES)))
    if bucket not in ("week", "month"):
        raise HTTPException(400, msg("pivot.bucket"))
    sc, ip = ST.sc(sid), ST.planner(sid)
    rows, res = _pivot_rows(sc, ip, bucket, q, type, site, only_late, sort, desc)
    total = len(rows)
    offset = max(0, int(offset))
    limit = max(1, min(int(limit), 1000))
    page = rows[offset:offset + limit]

    cols = set()
    for r in page:
        r["cells"] = _cells_for(res, r["node"], bucket, measure, TODAY)
        cols.update(k for k in r["cells"] if k != "past")
    columns = ["past"] + sorted(cols)
    for r in page:
        r["cells"] = _densify(r["cells"], columns, measure, r["onhand"])
    return {"measure": measure, "bucket": bucket, "columns": columns,
            "rows": page, "total": total, "offset": offset, "limit": limit,
            "ms": round((perf_counter() - t0) * 1000, 2)}


@app.get("/api/scenario/{sid}/pivot/compare")
def api_pivot_compare(sid: str, vs: str = "s0", measure: str = "projected",
                      bucket: str = "week", q: str = "", type: str = "", site: str = "",
                      only_late: bool = False, sort: str = "node", desc: bool = False,
                      offset: int = 0, limit: int = 200):
    need_loaded()
    t0 = perf_counter()
    if measure not in _MEASURES:
        raise HTTPException(400, msg("pivot.measure", allowed=", ".join(_MEASURES)))
    sc, ip = ST.sc(sid), ST.planner(sid)
    sc_b, ip_b = ST.sc(vs), ST.planner(vs)
    rows, res_a = _pivot_rows(sc, ip, bucket, q, type, site, only_late, sort, desc)
    res_b = ip_b.result()
    total = len(rows)
    offset = max(0, int(offset))
    limit = max(1, min(int(limit), 1000))
    page = rows[offset:offset + limit]

    cols = set()
    raw = []
    for r in page:
        a = _cells_for(res_a, r["node"], bucket, measure, TODAY)
        b = _cells_for(res_b, r["node"], bucket, measure, TODAY) \
            if r["node"] in res_b.nodes else {}
        raw.append((r, a, b))
        cols.update(k for k in set(a) | set(b) if k != "past")
    columns = ["past"] + sorted(cols)

    changed = 0
    rows_changed = 0
    for r, a, b in raw:
        nb = res_b.nodes.get(r["node"])
        a = _densify(a, columns, measure, r["onhand"])
        b = _densify(b, columns, measure, getattr(nb, "onhand", 0.0) if nb else 0.0)
        merged = {}
        for k in columns:
            av, bv = a[k], b[k]
            merged[k] = {"a": av, "b": bv, "d": round(av - bv, 6)}
            if abs(av - bv) > 1e-6:
                changed += 1
        r["cells"] = merged
        # row-level facts move even when a per-period measure does not: a lead
        # time change shows up as lateness long before it shows up as balance
        r["late_days_b"] = max((p["late_days"] for p in nb.planned), default=0) if nb else 0
        r["planned_orders_b"] = len(nb.planned) if nb else 0
        if r["late_days_b"] != r["late_days"] or r["planned_orders_b"] != r["planned_orders"]:
            rows_changed += 1
    return {"measure": measure, "bucket": bucket, "vs": vs, "columns": columns,
            "rows": page, "total": total, "offset": offset, "limit": limit,
            "changed_cells": changed, "rows_changed": rows_changed,
            "hint": (msg("pivot.hint")
                     if (changed == 0 and measure == "projected" and rows_changed) else None),
            "ms": round((perf_counter() - t0) * 1000, 2)}


# ------------------------------------- user tables / SQL worksheets (§77)
#
# usertables.py owns the app database (DDL, batches, import / export, undo,
# the SQL guard, ref_ copies). This section is the HTTP face: roles, i18n of
# its errors, and the SQL worksheet run / pivot write-back, which need the
# §43 crosstab and §68 chart code that lives here.

def _ut_http(e):
    return HTTPException(e.status, msg(e.key, **e.kw))


def _ut(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except UT.UTError as e:
        raise _ut_http(e)


_SQL_ROLES = ("admin", "planner")


def _require_sql_author(request):
    u = user_of(request)
    if u.get("role") not in _SQL_ROLES:
        raise HTTPException(403, msg("ut.inline_needs_planner"))
    return u


def _ut_audit(u, kind, detail):
    if ST.load_id is not None:
        try:
            _audit(u.get("username"), kind, detail)
        except Exception as e:  # noqa: BLE001 - auditing never fails the call
            _log.warning("ut audit failed: %s", e)


class _RefProvider:
    """DbSim tables as seen by ref_ copies: s0 rows, with the §67.3 data
    stamp idea (epochs, planner result, overlay cells) deciding a re-copy."""

    def resolve(self, name):
        from data.registry import TABLES
        low = str(name).lower()
        for t in TABLES:
            if t.lower() == low:
                return t
        d = dvt.get(low)
        return d["id"] if d else None

    def stamp(self, name):
        need_loaded()
        base = ST.base
        meta = _table_meta(name) or {}
        if meta.get("layer") == "derived":
            return json.dumps([ST.load_id, ST.master_ver, _derived_stamp(base, base.sid, dvt.get(name))])
        calc = meta.get("layer") == "calculated"
        res_id = id(ST.planner(base.sid).res) if calc else None
        sig = _overlay_signature(base, None if calc else {name})
        return json.dumps([ST.load_id, ST.master_ver, list(base.chain_epoch()), list(base.chain_fepoch()),
                           base.depoch, res_id, sig])

    def rows(self, name):
        need_loaded()
        cols, rows, meta = _table_rows(ST.base, ST.base.sid, name)
        key = meta.get("key") if isinstance(meta, dict) else None
        return cols, rows, key


UT.REF_PROVIDER = _RefProvider()


@app.get("/api/ut")
def ut_list(request: Request):
    user_of(request)
    return {"tables": _ut(UT.list_tables), "types": list(UT.TYPES), "database": dbconn.app_database()}


@app.post("/api/ut")
def ut_create(body: dict, request: Request):
    u = require_admin(request)
    t = _ut(UT.create_table, body, u)
    _ut_audit(u, "ut_create", f"user table {t['name']} ({len(t['columns'])} columns)")
    return t


@app.get("/api/ut-batches")
def ut_batches(request: Request, table: str = "", limit: int = 50):
    user_of(request)
    return {"batches": _ut(UT.list_batches, table or None, max(1, min(limit, 500)))}


@app.get("/api/ut-batches/{bid}")
def ut_batch(bid: int, request: Request):
    user_of(request)
    return _ut(UT.batch_detail, bid)


class UtUndoIn(BaseModel):
    dry_run: bool = False


@app.post("/api/ut-batches/{bid}/undo")
def ut_undo(bid: int, body: UtUndoIn, request: Request):
    u = user_of(request)
    return _ut(UT.undo_batch, bid, u, dry_run=body.dry_run)


@app.get("/api/ut/{name}")
def ut_get(name: str, request: Request):
    user_of(request)
    return _ut(UT.table_info, name)


@app.patch("/api/ut/{name}")
def ut_alter(name: str, body: dict, request: Request):
    u = require_admin(request)
    t = _ut(UT.alter_table, name, body, u)
    _ut_audit(u, "ut_alter", f"user table {t['name']}")
    return t


@app.delete("/api/ut/{name}")
def ut_drop(name: str, request: Request, confirm: str = ""):
    u = require_admin(request)
    out = _ut(UT.drop_table, name, confirm)
    _ut_audit(u, "ut_drop", f"user table {out['name']}")
    return out


class UtQueryIn(BaseModel):
    q: str = ""
    where: list = []
    sort: Optional[str] = None
    desc: bool = False
    offset: int = 0
    limit: int = 500
    ids: Optional[list] = None


@app.post("/api/ut/{name}/query")
def ut_query(name: str, body: UtQueryIn, request: Request):
    user_of(request)
    out = _ut(UT.query_rows, name, q=body.q, where=body.where, sort=body.sort, desc=body.desc,
              offset=body.offset, limit=body.limit, ids=body.ids)
    out["can_edit"] = UT.can_edit(out["meta"], user_of(request))
    return out


class UtBatchIn(BaseModel):
    ops: list
    dry_run: bool = True
    note: str = ""


@app.post("/api/ut/{name}/batch")
def ut_batch_write(name: str, body: UtBatchIn, request: Request):
    u = user_of(request)
    return _ut(UT.apply_batch, name, body.ops, u, dry_run=body.dry_run, note=body.note)


class UtBulkIn(BaseModel):
    set: dict
    q: str = ""
    where: list = []
    ids: Optional[list] = None
    dry_run: bool = True
    note: str = ""


@app.post("/api/ut/{name}/bulk")
def ut_bulk(name: str, body: UtBulkIn, request: Request):
    u = user_of(request)
    return _ut(UT.bulk_update, name, u, body.set, q=body.q, where=body.where, ids=body.ids,
               dry_run=body.dry_run, note=body.note)


@app.post("/api/ut/{name}/import")
async def ut_import(name: str, request: Request, filename: str = "upload.xlsx", dry_run: bool = True,
                    note: str = ""):
    """The file is the raw request body (no multipart: python-multipart is not
    a dependency); the name says .xlsx / .csv / .tsv."""
    u = user_of(request)
    data = await request.body()
    if len(data) > 30 * 1024 * 1024:
        raise HTTPException(413, msg("ut.bad_file", error="> 30 MB"))
    from starlette.concurrency import run_in_threadpool
    return await run_in_threadpool(_ut, UT.import_rows, name, filename, data, u, dry_run=dry_run, note=note)


@app.get("/api/ut/{name}/export")
def ut_export(name: str, request: Request, q: str = "", where: str = "", sort: str = "", desc: bool = False):
    user_of(request)
    try:
        cond = json.loads(where) if where else []
    except ValueError:
        cond = []
    data = _ut(UT.export_xlsx, name, q=q, where=cond, sort=sort or None, desc=desc)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return Response(content=data,
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}-{stamp}.xlsx"'})


@app.get("/api/ut/{name}/options/{col}")
def ut_options(name: str, col: str, request: Request, q: str = "", limit: int = 200):
    user_of(request)
    return _ut(UT.options, name, col, q=q, limit=max(1, min(limit, 2000)))


class SqlRunIn(BaseModel):
    sql: str
    limit: int = 200


@app.post("/api/sql/run")
def sql_run(body: SqlRunIn, request: Request):
    """Ad-hoc SELECT for authors (the MCP tests its SQL here before saving)."""
    _require_sql_author(request)
    res = _ut(UT.run_sql, body.sql)
    n = max(1, min(int(body.limit or 200), 5000))
    return {"columns": res["columns"], "rows": res["rows"][:n], "total": len(res["rows"]),
            "truncated": res["truncated"] or len(res["rows"]) > n, "ms": res["ms"], "refs": res["refs"]}


@app.get("/api/sql/refs")
def sql_refs(request: Request):
    """DbSim tables a SQL worksheet can read as ref_<Table>, and the copies made so far."""
    from data.registry import TABLES
    user_of(request)
    avail = [{"name": t, "ref": "ref_" + t, "layer": m.get("layer"),
              "label": bilabel(m.get("en", t), m.get("zh", t))} for t, m in TABLES.items()]
    for d in dvt.all_defs():
        avail.append({"name": d["id"], "ref": "ref_" + d["id"], "layer": "derived",
                      "label": bilabel(d.get("name") or d["id"], d.get("name") or d["id"])})
    return {"available": avail, "copies": _ut(UT.ref_status)}


@app.post("/api/sql/refs/{name}/refresh")
def sql_ref_refresh(name: str, request: Request):
    _require_sql_author(request)
    return {"refs": _ut(UT.ensure_refs, [name[4:] if name.lower().startswith("ref_") else name],
                        UT.REF_PROVIDER, force=True)}


class SqlSheetIn(BaseModel):
    id: Optional[str] = None
    worksheet: Optional[dict] = None
    offset: int = 0
    limit: Optional[int] = None
    q: Optional[str] = None


def _sql_sheet(wid, inline, u):
    if wid and not inline:
        _ensure_workbooks()
        ws = WB["worksheets"].get(wid)
        if ws is None:
            raise HTTPException(404, msg("ws.not_found", id=wid))
        if ws.get("kind") != "sql":
            raise HTTPException(400, msg("ut.not_sql_sheet", id=wid))
        return ws
    if u.get("role") not in _SQL_ROLES:
        raise HTTPException(403, msg("ut.inline_needs_planner"))
    w = dict(inline or {})
    w["id"] = str(w.get("id") or wid or "inline")
    w["kind"] = "sql"
    return _norm_ws(w, strict=True)


def _edit_target(e, dims, u):
    """(reason, info) for one pivot value's write-back: info = {table, column,
    keys: {dim: key column}}; reason is None when the value is editable."""
    if not e:
        return msg("ut.edit_no_mapping"), None
    if any(":" in d for d in dims):
        return msg("ut.edit_bucket"), None
    try:
        meta = UT.get_meta(e["table"])
    except UT.UTError as err:
        return msg(err.key, **err.kw), None
    cols = {c["name"].lower(): c["name"] for c in meta["columns"]}
    col = cols.get(e["column"].lower())
    if col is None or col in meta["key"]:
        return msg("ut.edit_column_missing", table=meta["name"], col=e["column"]), None
    mapping = {}
    for d in dims:
        tgt = cols.get(str((e.get("keys") or {}).get(d) or d).lower())
        mapping[d] = tgt
    if not meta["key"] or None in mapping.values() or \
            sorted(v.lower() for v in mapping.values()) != sorted(k.lower() for k in meta["key"]):
        return msg("ut.edit_key_mismatch", dims=", ".join(dims), table=meta["name"],
                   key=", ".join(meta["key"]) or "–"), None
    if not UT.can_edit(meta, u):
        return msg("ut.edit_role", table=meta["name"]), None
    return None, {"table": meta["name"], "column": col, "keys": mapping}


@app.post("/api/sqlsheet/run")
def sqlsheet_run(body: SqlSheetIn, request: Request):
    """§77.4: run a SQL worksheet (saved by id, or inline for authors)."""
    u = user_of(request)
    ws = _sql_sheet(body.id, body.worksheet, u)
    t0 = perf_counter()
    if not ws.get("sql"):
        raise HTTPException(400, msg("ut.sql_empty"))
    res = _ut(UT.run_sql, ws["sql"])
    cols = res["columns"]
    flt = ws.get("filter") or {}
    q = flt.get("q", "") if body.q is None else body.q
    srt = ws.get("sort") or {}
    rows = _filter_sort(cols, res["rows"], q, flt.get("where") or (), srt.get("col") or None, srt.get("desc"))
    extra = {"refs": res["refs"], "source_truncated": res["truncated"], "sql_ms": res["ms"]}
    ct = ws.get("crosstab")
    if ct and ct.get("rows") and ct.get("values"):
        for d in ct["rows"] + ct["cols"]:
            if _dim(d)[0] not in cols:
                raise HTTPException(400, msg("ct.dim_missing", col=_dim(d)[0]))
        for v in ct["values"]:
            if v["col"] not in cols:
                raise HTTPException(400, msg("ct.value_missing", col=v["col"]))
        out = _crosstab_compute(cols, rows, ct)
        max_n = out.pop("_max_n")
        dims = ct["rows"] + ct["cols"]
        editable, reasons = [], []
        for vi, v in enumerate(ct["values"]):
            if not v.get("edit"):
                editable.append(None)
                reasons.append(None)
                continue
            reason, info = _edit_target(v["edit"], dims, u)
            if reason is None and max_n[vi] > 1:
                reason, info = msg("ut.edit_grain", n=max_n[vi]), None
            editable.append(info)
            reasons.append(reason)
        for v, x in zip(out["values"], ct["values"]):
            if x.get("label"):
                v["label"] = bilabel(x["label"], x["label"])
        out.update(extra, layout="pivot", editable=editable, editable_reason=reasons,
                   ms=round((perf_counter() - t0) * 1000, 2))
        return out
    viz = charts.normalize_viz(ws.get("viz", "table"))
    chart, series = None, []
    if viz != "table":
        cfg = charts.normalize_chart({**ws, "viz": viz})
        chart = charts.build_chart(cols, rows, cfg, viz, default_label=str(ws.get("name") or "SQL"))
        series = charts.legacy_series(chart)
    want = [c for c in (ws.get("columns") or cols) if c in cols]
    limit = max(1, min(int(body.limit or ws.get("limit") or 200), 5000))
    offset = max(0, int(body.offset or 0))
    page = rows[offset:offset + limit]
    if want != cols:
        keep = [cols.index(c) for c in want]
        page = [[r[i] for i in keep] for r in page]
    return {"columns": want, "rows": page, "total": len(rows), "offset": offset, "limit": limit,
            "key": None, "editable_columns": [], "joins": [], "column_groups": [],
            "series": series, "chart": chart, "layout": "chart" if viz != "table" else "table",
            **extra, "ms": round((perf_counter() - t0) * 1000, 2)}


class SqlWriteIn(BaseModel):
    id: str
    changes: list
    dry_run: bool = True
    note: str = ""


@app.post("/api/sqlsheet/write")
def sqlsheet_write(body: SqlWriteIn, request: Request):
    """§77.4: pivot cells back into their user table, one batch per table;
    every table is validated before any is written."""
    u = user_of(request)
    ws = _sql_sheet(body.id, None, u)
    ct = ws.get("crosstab") or {}
    rdims, cdims = ct.get("rows") or [], ct.get("cols") or []
    values = ct.get("values") or []
    special = {msg("ct.all"), msg("ct.blank")}
    groups = {}
    for ch in body.changes:
        if not isinstance(ch, dict):
            raise HTTPException(400, msg("ut.bad_op_row"))
        vi = _clamp_int(ch.get("vi"), 0, max(0, len(values) - 1), 0)
        if not values:
            raise HTTPException(400, msg("ct.values_required"))
        v = values[vi]
        reason, info = _edit_target(v.get("edit"), rdims + cdims, u)
        if reason:
            raise HTTPException(400, msg("ut.not_editable", value=v["col"], reason=reason))
        keys = ch.get("keys") or []
        if len(keys) != len(rdims):
            raise HTTPException(400, msg("ut.bad_op_row"))
        row = {info["keys"][d]: keys[j] for j, d in enumerate(rdims)}
        if cdims:
            ck = ch.get("col")
            if ck is None or ck in special:
                raise HTTPException(400, msg("ut.not_editable", value=v["col"], reason=msg("ut.edit_all_key")))
            row[info["keys"][cdims[0]]] = ck
        row[info["column"]] = ch.get("new")
        op = {"op": "upsert", "row": row}
        if "old" in ch:
            op["old"] = {info["column"]: ch.get("old")}
        groups.setdefault(info["table"], []).append(op)
    note = body.note or str(ws.get("name") or "")
    results = [_ut(UT.apply_batch, t, ops, u, dry_run=True, note=note, kind="pivot") for t, ops in groups.items()]
    ok = all(r["ok"] for r in results)
    if ok and not body.dry_run:
        results = [_ut(UT.apply_batch, t, ops, u, dry_run=False, note=note, kind="pivot")
                   for t, ops in groups.items()]
        ok = all(r["ok"] for r in results)
    return {"ok": ok, "dry_run": body.dry_run, "batches": results}


# ------------------------------------------------------------- admin (§39)
# Every route here is admin-only; AuthMiddleware enforces that by path prefix.

@app.get("/api/admin/engine")
def admin_engine():
    scens, graph, nodes = [], {}, 0
    if ST.loaded:
        scens = [scen_info(sc) for sc in ST.scenarios.values()]
        ip = ST.planners.get(ST.base.sid)
        if ip is not None:
            graph = ip.graph.stats() if ip.graph is not None else {}
            nodes = (ip.last or {}).get("total_nodes", 0)
    return {
        "loaded": ST.loaded, "preset": ST.preset, "presets": list(PRESETS),
        "counts": ST.counts, "today": TODAY, "nodes": nodes,
        "base_mem_mb": round(ST.store.mem_bytes() / 1048576, 2) if ST.loaded else 0.0,
        "load_ms": ST.load_ms, "full_ms": ST.full_ms, "graph": graph,
        "scenarios": scens,
        "control": control_status(),
        "workbooks_file": _workbooks_file_info(),
        "persistence": _persistence_info(),
    }


# ----------------------------------------------------- admin queries (§47)

def _persistence_info():
    try:
        info = persist.stats()
        info["last_load"] = persist.last_load()
        info["db_ok"] = True
    except Exception as e:                          # noqa: BLE001 - the card must still render
        info = {"path": str(persist.DB_PATH), "size_bytes": 0, "journal_mode": None,
                "counts": {}, "last_load": None, "db_ok": False, "error": str(e)}
    info["autoload"] = os.environ.get("DELTASIM_AUTOLOAD", "1") == "1"
    return info


def _csv_response(columns, rows, name):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return Response(content=persist.to_csv(columns, rows),
                    media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}-{stamp}.csv"',
                             "Cache-Control": "no-store"})


def _query_args(limit, offset, format):
    if format == "csv":
        return persist.CSV_MAX_ROWS, 0
    return max(1, min(int(limit), persist.MAX_LIMIT)), max(0, int(offset))


@app.get("/api/admin/audit")
def admin_audit(limit: int = 200, offset: int = 0, user: str = "", kind: str = "",
                sid: str = "", q: str = "", since: str = "", until: str = "",
                load: str = "current", format: str = "json"):
    lim, off = _query_args(limit, offset, format)
    rows, total = persist.query_audit(ST.load_id, load == "all", user, kind, sid, q,
                                      since, until, lim, off)
    if format == "csv":
        return _csv_response(persist.AUDIT_COLUMNS, rows, "audit")
    return {"events": rows, "total": total}


@app.get("/api/admin/changes")
def admin_changes(limit: int = 100, offset: int = 0, user: str = "", sid: str = "",
                  table: str = "", key: str = "", col: str = "", q: str = "",
                  since: str = "", until: str = "", load: str = "current",
                  format: str = "json"):
    lim, off = _query_args(limit, offset, format)
    rows, total = persist.query_changes(ST.load_id, load == "all", user, sid, table, key,
                                        col, q, since, until, lim, off)
    if format == "csv":
        return _csv_response(persist.CHANGE_COLUMNS, rows, "changes")
    return {"changes": rows, "total": total}


@app.get("/api/admin/scenarios")
def admin_scenarios(status: str = "all", load: str = "current"):
    if status not in ("all",) + persist.STATUSES:
        raise HTTPException(400, msg("admin.status_values"))
    rows = persist.query_scenarios(ST.load_id, load == "all", status)
    for r in rows:
        r["in_memory"] = bool(ST.loaded and r["load_id"] == ST.load_id
                              and r["sid"] in ST.scenarios)
    return {"scenarios": rows}


@app.get("/api/admin/persistence")
def admin_persistence():
    return _persistence_info()


@app.get("/api/admin/dbschema")
def admin_dbschema():
    """Section 86: every MariaDB table in use, what it is for and its DDL as
    the database has it. Admin only; needs no loaded data set and writes
    nothing."""
    import dbcatalog

    return dbcatalog.catalog()


@app.get("/api/users")
def list_users():
    return {"users": [auth.public(u) for u in auth.load_users()]}


class UserIn(BaseModel):
    username: str = ""
    name: str = ""
    role: str = "planner"
    password: str = ""


@app.post("/api/users")
def create_user(body: UserIn, request: Request):
    me_ = user_of(request)
    username = body.username.strip()
    if not username:
        raise HTTPException(400, msg("user.username_empty"))
    if body.role not in auth.ROLES:
        raise HTTPException(400, msg("user.role_invalid"))
    if not body.password:
        raise HTTPException(400, msg("user.password_empty"))
    try:
        u = auth.create(username, body.name.strip() or username, body.role, body.password)
    except ValueError:
        raise HTTPException(400, msg("user.exists", username=username))
    _audit(me_["username"], "user", msg("audit.user_create", _lang="en", username=username, role=body.role))
    return auth.public(u)


@app.delete("/api/users/{username}")
def delete_user(username: str, request: Request):
    me_ = user_of(request)
    if username == me_["username"]:
        raise HTTPException(400, msg("user.no_self_delete"))
    target = auth.find(username)
    if target is None:
        raise HTTPException(404, msg("user.not_found", username=username))
    if target.get("role") == "admin" and len(auth.admins()) <= 1:
        raise HTTPException(400, msg("user.last_admin"))
    auth.delete(username)
    _audit(me_["username"], "user", msg("audit.user_delete", _lang="en", username=username))
    return {"ok": True}


class NewPasswordIn(BaseModel):
    new: str = ""


@app.post("/api/users/{username}/password")
def reset_password(username: str, body: NewPasswordIn, request: Request):
    me_ = user_of(request)
    if not body.new:
        raise HTTPException(400, msg("auth.new_password_empty"))
    if not auth.set_password(username, body.new):
        raise HTTPException(404, msg("user.not_found", username=username))
    _audit(me_["username"], "user", msg("audit.user_reset", _lang="en", username=username))
    return {"ok": True}


# ---------------------------------------------------------- React app (/app)

WEB_DIST = ROOT / "web" / "dist"


@app.get("/app")
@app.get("/app/{path:path}")
def spa(path: str = ""):
    """Serve the built React workspace; unknown paths fall back to index.html."""
    if not WEB_DIST.exists():
        return JSONResponse({"error": msg("web.not_built")},
                            status_code=503)
    target = (WEB_DIST / path).resolve() if path else WEB_DIST / "index.html"
    try:
        target.relative_to(WEB_DIST.resolve())
    except ValueError:
        raise HTTPException(404, "not found")
    if not target.is_file():
        target = WEB_DIST / "index.html"
    headers = {"Cache-Control": "no-store"} if target.suffix == ".html" \
        else {"Cache-Control": "public, max-age=31536000, immutable"}
    return FileResponse(target, headers=headers)
