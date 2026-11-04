#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DbSim MCP server (CONTRACTS.md §77.7).

Lets Claude (Claude Code, Claude Cowork / Desktop) build small "apps" inside
DbSim from a spoken description: MariaDB user tables, the SQL logic of a
report, and the workbook / dashboard that shows it. It is a thin client of
DbSim's HTTP API (§77, §38): every permission, validation and audit stays in
DbSim, and nothing here talks to MariaDB.

Standard library only (MCP over stdio is newline-delimited JSON-RPC 2.0), so it
runs on any Python 3.9+ without installing anything.

Configuration (environment, or KEY=VALUE lines in the file DBSIM_MCP_ENV,
default ``.env.mcp`` next to this script):

    DBSIM_URL         http://127.0.0.1:8030
    DBSIM_PUBLIC_URL  base of the links handed to the user (default DBSIM_URL)
    DBSIM_USER        a DbSim account (DDL needs an admin)
    DBSIM_PASSWORD    its password
    DBSIM_LANG        Accept-Language for DbSim's messages (default zh-TW)
"""
from __future__ import annotations

import json
import os
import sys
import traceback
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

VERSION = "1.0.0"
PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
HERE = Path(__file__).resolve().parent


def _log(*a):
    print("[dbsim-mcp]", *a, file=sys.stderr, flush=True)


def _load_env():
    p = Path(os.environ.get("DBSIM_MCP_ENV") or HERE / ".env.mcp")
    if p.is_file():
        for line in p.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


_load_env()
URL = os.environ.get("DBSIM_URL", "http://127.0.0.1:8030").rstrip("/")
PUBLIC_URL = os.environ.get("DBSIM_PUBLIC_URL", URL).rstrip("/")
USER = os.environ.get("DBSIM_USER", "admin")
PASSWORD = os.environ.get("DBSIM_PASSWORD", "")
LANG = os.environ.get("DBSIM_LANG", "zh-TW")
TIMEOUT = float(os.environ.get("DBSIM_TIMEOUT", "180"))


# ------------------------------------------------------------------ HTTP client

class ApiError(Exception):
    def __init__(self, status, detail, path):
        super().__init__(f"HTTP {status} {path}: {detail}")
        self.status, self.detail, self.path = status, detail, path


class DbSim:
    def __init__(self, url=URL, user=USER, password=PASSWORD, opener=None):
        self.url, self.user, self.password = url, user, password
        self.token = None
        self.me = None
        self._open = opener or urllib.request.urlopen

    def login(self):
        if not self.password:
            raise ApiError(0, "DBSIM_PASSWORD is not set (see mcp/README.md)", "/api/login")
        out = self._send("POST", "/api/login", {"username": self.user, "password": self.password}, auth=False)
        self.token, self.me = out["token"], out.get("user")
        return out

    def _send(self, method, path, body=None, query=None, raw=None, auth=True, want="json"):
        url = self.url + path
        if query:
            q = {k: ("true" if v is True else "false" if v is False else v)
                 for k, v in query.items() if v is not None and v != ""}
            if q:
                url += "?" + urllib.parse.urlencode(q)
        headers = {"Accept-Language": LANG, "Accept": "application/json"}
        data = None
        if raw is not None:
            data = raw
            headers["Content-Type"] = "application/octet-stream"
        elif body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        if auth and self.token:
            headers["Authorization"] = "Bearer " + self.token
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with self._open(req, timeout=TIMEOUT) as resp:
                payload = resp.read()
        except urllib.error.HTTPError as e:
            text = e.read().decode("utf-8", "replace")
            try:
                detail = json.loads(text).get("detail", text)
            except ValueError:
                detail = text
            raise ApiError(e.code, detail, path) from None
        except urllib.error.URLError as e:
            raise ApiError(0, f"cannot reach DbSim at {self.url} ({e.reason})", path) from None
        if want == "bytes":
            return payload
        return json.loads(payload.decode("utf-8")) if payload else None

    def call(self, method, path, body=None, query=None, raw=None, want="json"):
        if self.token is None:
            self.login()
        try:
            return self._send(method, path, body, query, raw, want=want)
        except ApiError as e:
            if e.status != 401:
                raise
            self.login()                      # token expired: once more
            return self._send(method, path, body, query, raw, want=want)

    def get(self, path, **query):
        return self.call("GET", path, query=query)

    def post(self, path, body=None, **query):
        return self.call("POST", path, body=body if body is not None else {}, query=query)


API = DbSim()


def link(kind, oid):
    return f"{PUBLIC_URL}/app/{'dashboards' if kind == 'dashboard' else 'workbooks'}/{oid}"


# --------------------------------------------------------------------- shaping

def _clip(v, n=120):
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    return s if len(s) <= n else s[:n] + "…"


def _batch_summary(r):
    keep = ("table", "dry_run", "ok", "batch_id", "inserted", "updated", "deleted", "unchanged",
            "error_count", "matched", "rows_read", "ignored_columns", "ms")
    out = {k: r[k] for k in keep if k in r}
    out["errors"] = r.get("errors", [])[:30]
    out["preview"] = r.get("preview", [])[:15]
    return out


def _ws_brief(w):
    out = {"id": w["id"], "name": w.get("name"), "kind": w.get("kind")}
    if w.get("kind") == "sql":
        out["sql"] = _clip(w.get("sql") or "", 160)
        out["layout"] = "pivot" if w.get("crosstab") else (w.get("viz") or "table")
    elif w.get("kind") == "datagrid":
        out["table"] = w.get("table")
    elif w.get("source"):
        out["source"] = w["source"]
    return out


def _workbooks():
    return API.get("/api/workbooks")


def _by_name(items, name, kind=None):
    for x in items:
        if x.get("name") == name and (kind is None or x.get("kind") == kind):
            return x
    return None


# ----------------------------------------------------------------------- tools

TOOLS = []


def tool(name, description, schema, title=None):
    def deco(fn):
        TOOLS.append({"name": name, "title": title or name, "description": description,
                      "inputSchema": {"type": "object", **schema}, "fn": fn})
        return fn
    return deco


COLUMN_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "description": "ASCII identifier: letter, then letters/digits/_ (e.g. Part, Month, Qty)"},
        "label": {"type": "string", "description": "Display name, may be Chinese (e.g. 料號)"},
        "type": {"type": "string", "enum": ["text", "long_text", "int", "number", "date", "month", "bool", "datetime"]},
        "required": {"type": "boolean"},
        "default": {},
        "min": {"type": "number"}, "max": {"type": "number"},
        "choices": {"type": "array", "items": {}},
        "lookup": {"type": "object", "properties": {"table": {"type": "string"}, "column": {"type": "string"}},
                   "description": "Values must exist in this column of another user table or a ref_<DbSimTable> copy; the grid shows a dropdown"},
        "description": {"type": "string"},
    },
    "required": ["name"],
}


@tool("dbsim_status", "Check the connection: who is logged in, whether DbSim has data loaded, and how many user "
      "tables, workbooks and dashboards exist. Call this first in a session.", {"properties": {}})
def t_status(a):
    health = API._send("GET", "/api/health", auth=False)
    API.login()
    ut = API.get("/api/ut")
    wb = _workbooks()
    kinds = [w.get("kind") for w in wb["workbooks"]]
    return {"dbsim": URL, "public_url": PUBLIC_URL, "user": API.me, "health": health,
            "app_database": ut.get("database"), "user_tables": [t["name"] for t in ut["tables"]],
            "workbooks": kinds.count("workbook"), "dashboards": kinds.count("dashboard"),
            "worksheets": len(wb["worksheets"])}


@tool("list_dbsim_tables",
      "List DbSim's own planning tables (Part, IndependentDemand, PlannedOrder, …). SQL worksheets read any of them "
      "as ref_<Name> (a copy of the base scenario s0, refreshed automatically when the data changes). Use q to "
      "filter by name/label; set columns=true to include column names.",
      {"properties": {"q": {"type": "string"}, "layer": {"type": "string", "enum": ["input", "control", "calculated", "derived"]},
                      "columns": {"type": "boolean", "default": False}}})
def t_list_dbsim(a):
    out = API.get("/api/tables")
    q = (a.get("q") or "").lower()
    res = []
    for t in out["tables"]:
        lab = t.get("label") or {}
        if a.get("layer") and t.get("layer") != a["layer"]:
            continue
        hay = " ".join([t["name"], str(lab.get("en", "")), str(lab.get("zh", ""))]).lower()
        if q and q not in hay:
            continue
        row = {"name": t["name"], "ref": "ref_" + t["name"], "layer": t.get("layer"),
               "label": lab.get("zh") or lab.get("en"), "rows": t.get("rows")}
        if a.get("columns"):
            row["columns"] = t.get("columns") or []
        res.append(row)
    return {"tables": res, "count": len(res)}


@tool("describe_dbsim_table", "Columns, key and a few sample rows of one DbSim table, to write correct SQL against ref_<Name>.",
      {"properties": {"name": {"type": "string"}, "sample": {"type": "integer", "default": 5}}, "required": ["name"]})
def t_describe_dbsim(a):
    t = API.get(f"/api/table/{urllib.parse.quote(a['name'])}", limit=max(1, min(int(a.get("sample") or 5), 50)))
    return {"name": t["name"], "ref": "ref_" + t["name"], "layer": t.get("layer"), "key": t.get("key"),
            "label": t.get("zh"), "description": t.get("desc"), "columns": t["columns"],
            "total_rows": t.get("total"), "sample": [dict(zip(t["columns"], r)) for r in t["rows"]]}


@tool("list_user_tables", "List the user tables built so far (name, label, key, columns, row count, who may edit).",
      {"properties": {}})
def t_list_ut(a):
    out = API.get("/api/ut")
    return {"tables": [{"name": t["name"], "label": t.get("label"), "key": t.get("key"), "rows": t.get("rows"),
                        "edit_roles": t.get("edit_roles"),
                        "columns": [{k: c[k] for k in ("name", "label", "type", "required", "choices", "lookup")
                                     if c.get(k) not in (None, False, [])} for c in t["columns"]]}
                       for t in out["tables"]], "types": out.get("types")}


@tool("create_user_table",
      "Create a MariaDB user table (admin only). Give ASCII column names with Chinese labels. `key` is the business "
      "key (1-4 columns, UNIQUE): uploads, pastes and pivots match rows on it, and an editable pivot needs its "
      "row+column dimensions to equal this key (e.g. key [Part, Month] for a part × month pivot). Use type month "
      "(YYYY-MM) for monthly grain. edit_roles defaults to admin+planner.",
      {"properties": {"name": {"type": "string", "description": "letters/digits/_, max 48, not starting with ref_"},
                      "label": {"type": "string"}, "description": {"type": "string"},
                      "columns": {"type": "array", "items": COLUMN_SCHEMA},
                      "key": {"type": "array", "items": {"type": "string"}},
                      "edit_roles": {"type": "array", "items": {"type": "string",
                                                                "enum": ["admin", "planner", "am", "buod", "ppd"]}}},
       "required": ["name", "columns"]})
def t_create_ut(a):
    return API.post("/api/ut", a)


@tool("alter_user_table",
      "Change a user table (admin only): add_columns, drop_columns (not key columns), update_columns "
      "([{name, label?, type?, required?, choices?, min?, max?, lookup?}] — a type change is checked against stored "
      "values first), key, label, description, edit_roles.",
      {"properties": {"name": {"type": "string"},
                      "add_columns": {"type": "array", "items": COLUMN_SCHEMA},
                      "drop_columns": {"type": "array", "items": {"type": "string"}},
                      "update_columns": {"type": "array", "items": {"type": "object"}},
                      "key": {"type": "array", "items": {"type": "string"}},
                      "label": {"type": "string"}, "description": {"type": "string"},
                      "edit_roles": {"type": "array", "items": {"type": "string"}}},
       "required": ["name"]})
def t_alter_ut(a):
    name = a.pop("name")
    return API.call("PATCH", f"/api/ut/{urllib.parse.quote(name)}", body=a)


@tool("drop_user_table", "Delete a user table and its change history (admin only). Ask the user first; "
      "pass confirm equal to the table name.",
      {"properties": {"name": {"type": "string"}, "confirm": {"type": "string"}}, "required": ["name", "confirm"]})
def t_drop_ut(a):
    return API.call("DELETE", f"/api/ut/{urllib.parse.quote(a['name'])}", query={"confirm": a["confirm"]})


WHERE_SCHEMA = {"type": "array", "items": {"type": "object", "properties": {
    "col": {"type": "string"},
    "op": {"type": "string", "enum": ["=", "!=", ">", ">=", "<", "<=", "contains", "starts", "in", "empty", "not_empty"]},
    "value": {}}, "required": ["col"]}}


@tool("query_user_table", "Read rows of a user table (filter with q and/or where; at most 500 rows returned).",
      {"properties": {"table": {"type": "string"}, "q": {"type": "string"}, "where": WHERE_SCHEMA,
                      "sort": {"type": "string"}, "desc": {"type": "boolean"},
                      "offset": {"type": "integer"}, "limit": {"type": "integer", "default": 50}},
       "required": ["table"]})
def t_query_ut(a):
    out = API.post(f"/api/ut/{urllib.parse.quote(a['table'])}/query",
                   {"q": a.get("q") or "", "where": a.get("where") or [], "sort": a.get("sort"),
                    "desc": bool(a.get("desc")), "offset": int(a.get("offset") or 0),
                    "limit": max(1, min(int(a.get("limit") or 50), 500))})
    return {"table": out["table"], "key": out["key"], "total": out["total"], "offset": out["offset"],
            "rows": out["rows"], "can_edit": out.get("can_edit")}


@tool("write_rows",
      "Insert / update / delete rows of a user table as ONE batch (all-or-nothing). rows are upserted: a row with "
      "_id updates that row, else it matches on the key, else it is inserted (mode=insert forces inserts). "
      "deletes: list of _id numbers or key objects. dry_run defaults to TRUE: show the user the preview "
      "(counts, errors, first changes), then call again with dry_run=false.",
      {"properties": {"table": {"type": "string"},
                      "rows": {"type": "array", "items": {"type": "object"}},
                      "mode": {"type": "string", "enum": ["upsert", "insert"], "default": "upsert"},
                      "deletes": {"type": "array", "items": {}},
                      "dry_run": {"type": "boolean", "default": True}, "note": {"type": "string"}},
       "required": ["table"]})
def t_write_rows(a):
    mode = a.get("mode") or "upsert"
    ops = [{"op": mode, "row": r} for r in a.get("rows") or []]
    for d in a.get("deletes") or []:
        ops.append({"op": "delete", "key": d} if isinstance(d, dict) else {"op": "delete", "_id": d})
    out = API.post(f"/api/ut/{urllib.parse.quote(a['table'])}/batch",
                   {"ops": ops, "dry_run": a.get("dry_run", True) is not False, "note": a.get("note") or ""})
    return _batch_summary(out)


@tool("bulk_update",
      "Change many rows at once: every row matching q/where (or the given _ids) gets set: {column: {op: "
      "set|add|mul|clear, value, round?}} (a bare value means set). Example: Qty × 1.1 for parts starting with "
      "'TM': set={Qty:{op:'mul',value:1.1,round:0}}, where=[{col:'Part',op:'starts',value:'TM'}]. dry_run "
      "defaults to TRUE; show the preview first.",
      {"properties": {"table": {"type": "string"}, "set": {"type": "object"}, "q": {"type": "string"},
                      "where": WHERE_SCHEMA, "ids": {"type": "array", "items": {"type": "integer"}},
                      "dry_run": {"type": "boolean", "default": True}, "note": {"type": "string"}},
       "required": ["table", "set"]})
def t_bulk(a):
    out = API.post(f"/api/ut/{urllib.parse.quote(a['table'])}/bulk",
                   {"set": a["set"], "q": a.get("q") or "", "where": a.get("where") or [], "ids": a.get("ids"),
                    "dry_run": a.get("dry_run", True) is not False, "note": a.get("note") or ""})
    return _batch_summary(out)


@tool("import_file",
      "Load a local .xlsx / .csv / .tsv file into a user table as one batch. Headers match column names or "
      "labels; rows match on _id, else the key; a _delete column with 1 deletes. dry_run defaults to TRUE.",
      {"properties": {"table": {"type": "string"}, "path": {"type": "string", "description": "absolute local path"},
                      "dry_run": {"type": "boolean", "default": True}, "note": {"type": "string"}},
       "required": ["table", "path"]})
def t_import(a):
    p = Path(a["path"]).expanduser()
    if not p.is_file():
        raise ApiError(0, f"file not found: {p}", "import_file")
    out = API.call("POST", f"/api/ut/{urllib.parse.quote(a['table'])}/import", raw=p.read_bytes(),
                   query={"filename": p.name, "dry_run": a.get("dry_run", True) is not False,
                          "note": a.get("note") or p.name})
    return _batch_summary(out)


@tool("export_table", "Save a user table (optionally filtered) as an .xlsx the user can edit and upload back.",
      {"properties": {"table": {"type": "string"}, "path": {"type": "string", "description": "where to save (.xlsx)"},
                      "q": {"type": "string"}, "where": WHERE_SCHEMA},
       "required": ["table", "path"]})
def t_export(a):
    data = API.call("GET", f"/api/ut/{urllib.parse.quote(a['table'])}/export",
                    query={"q": a.get("q"), "where": json.dumps(a["where"]) if a.get("where") else None},
                    want="bytes")
    p = Path(a["path"]).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return {"saved": str(p), "bytes": len(data)}


@tool("list_batches", "Recent write batches (who, when, what kind, how many rows) of one table or all tables.",
      {"properties": {"table": {"type": "string"}, "limit": {"type": "integer", "default": 20}}})
def t_batches(a):
    return API.get("/api/ut-batches", table=a.get("table"), limit=int(a.get("limit") or 20))


@tool("undo_batch", "Undo one batch (writes the inverse as a new batch). Refused when rows changed since. "
      "dry_run defaults to TRUE.",
      {"properties": {"batch_id": {"type": "integer"}, "dry_run": {"type": "boolean", "default": True}},
       "required": ["batch_id"]})
def t_undo(a):
    return API.post(f"/api/ut-batches/{int(a['batch_id'])}/undo", {"dry_run": a.get("dry_run", True) is not False})


@tool("run_sql",
      "Test a SELECT before saving it in a worksheet. One SELECT / WITH statement, read-only, 20 s, at most "
      "50,000 rows. It can read user tables and DbSim tables as ref_<Name> (e.g. ref_Part, ref_PlannedOrder). "
      "MariaDB syntax.",
      {"properties": {"sql": {"type": "string"}, "limit": {"type": "integer", "default": 20}}, "required": ["sql"]})
def t_sql(a):
    out = API.post("/api/sql/run", {"sql": a["sql"], "limit": max(1, min(int(a.get("limit") or 20), 200))})
    return out


WORKSHEET_DOC = (
    "Worksheet definitions. kind=sql: {name, sql, description?, and EITHER viz ('table' | 'kpi' | 'bar' | 'barh' | "
    "'line' | 'area' | 'pie' | 'donut' | 'combo' | ...) with chart {category, series_by?, measures:[{col, agg}], "
    "stacked?, top_n?, target?} OR crosstab {rows:[dim ≤3], cols:[dim ≤1, date columns may use :month / :week], "
    "values:[{col, agg: sum|count|avg|max|min|distinct, label?, edit?: {table, column, keys?: {dim: keyColumn}}}], "
    "totals: true}}. A pivot value with edit is editable in the UI when rows+cols (no date bucket) equal the target "
    "user table's key and every cell sums exactly one row. kind=datagrid: {name, table: user table, columns?, "
    "filter?: {q, where}, sort?: {col, desc}, limit?, readonly?} — the maintenance grid (edit, paste from Excel, "
    "bulk edit, upload/download, undo).")


def _save_ws(body):
    return API.post("/api/worksheets", body)


@tool("save_worksheet",
      "Create or update one worksheet (pass id to update). " + WORKSHEET_DOC,
      {"properties": {"id": {"type": "string"}, "name": {"type": "string"},
                      "kind": {"type": "string", "enum": ["sql", "datagrid", "table", "crosstab"]}},
       "required": ["name", "kind"], "additionalProperties": True})
def t_save_ws(a):
    ws = _save_ws(a)
    return {"worksheet": ws, "hint": "add it to a workbook (save_workbook) or a dashboard tile (save_dashboard)"}


def _preview_sql(body):
    out = API.post("/api/sqlsheet/run", body)
    if out.get("layout") == "pivot":
        return {"layout": "pivot", "rows": out["rows"], "cols": out["cols"][:24],
                "values": [v.get("col") for v in out["values"]], "total_rows": out["total_rows"],
                "editable": out.get("editable"), "editable_reason": out.get("editable_reason"),
                "sample": out["data"][:8], "grand_total": out.get("grand_total"), "refs": out.get("refs"),
                "source_truncated": out.get("source_truncated")}
    res = {"layout": out.get("layout"), "columns": out["columns"], "total": out["total"],
           "rows": out["rows"][:10], "refs": out.get("refs"), "source_truncated": out.get("source_truncated")}
    if out.get("chart"):
        ch = out["chart"]
        res["chart"] = {"categories": (ch.get("categories") or [])[:20],
                        "series": [{"name": s.get("name"), "values": (s.get("values") or [])[:20]}
                                   for s in (ch.get("series") or [])[:4]]}
    return res


@tool("preview_worksheet",
      "Run a worksheet the way the UI will (saved by id, or an unsaved definition) and get a compact result: "
      "columns + first rows, or for a pivot the column keys, first rows, totals and whether each value is "
      "editable (and why not).",
      {"properties": {"id": {"type": "string"}, "worksheet": {"type": "object"}}})
def t_preview(a):
    if a.get("worksheet"):
        ws = a["worksheet"]
        if ws.get("kind", "sql") == "datagrid":
            return t_query_ut({"table": ws["table"], "limit": 10})
        return _preview_sql({"worksheet": ws})
    wb = _workbooks()
    ws = next((w for w in wb["worksheets"] if w["id"] == a.get("id")), None)
    if ws is None:
        raise ApiError(404, f"worksheet {a.get('id')} not found", "preview_worksheet")
    if ws["kind"] == "datagrid":
        return t_query_ut({"table": ws["table"], "limit": 10})
    if ws["kind"] != "sql":
        return {"worksheet": ws, "note": "only sql and datagrid sheets have a preview here"}
    return _preview_sql({"id": ws["id"]})


@tool("list_workbooks", "List workbooks, dashboards and worksheets (ids, names, what each sheet shows).",
      {"properties": {"kind": {"type": "string", "enum": ["workbook", "dashboard"]}, "q": {"type": "string"}}})
def t_list_wb(a):
    wb = _workbooks()
    q = (a.get("q") or "").lower()
    ws_by = {w["id"]: w for w in wb["worksheets"]}
    items = []
    for w in wb["workbooks"]:
        if a.get("kind") and w["kind"] != a["kind"]:
            continue
        if q and q not in (w.get("name") or "").lower():
            continue
        item = {"id": w["id"], "kind": w["kind"], "name": w["name"], "owner": w.get("owner"),
                "link": link(w["kind"], w["id"])}
        if w["kind"] == "workbook":
            item["sheets"] = [_ws_brief(ws_by[s]) for s in w.get("sheets", []) if s in ws_by]
        else:
            item["tiles"] = [{**t, "sheet": _ws_brief(ws_by[t["worksheet"]]) if t["worksheet"] in ws_by else None}
                             for t in w.get("tiles", [])]
        items.append(item)
    return {"items": items, "worksheets": len(wb["worksheets"])}


@tool("get_worksheet", "The full definition of one worksheet.", {"properties": {"id": {"type": "string"}},
                                                                  "required": ["id"]})
def t_get_ws(a):
    ws = next((w for w in _workbooks()["worksheets"] if w["id"] == a["id"]), None)
    if ws is None:
        raise ApiError(404, f"worksheet {a['id']} not found", "get_worksheet")
    return ws


@tool("save_workbook",
      "Create or update a workbook: worksheets shown as tabs in the given order. Pass id to update (or the same "
      "name: an existing workbook of that name is updated). Returns its link.",
      {"properties": {"id": {"type": "string"}, "name": {"type": "string"}, "description": {"type": "string"},
                      "sheets": {"type": "array", "items": {"type": "string"}, "description": "worksheet ids"},
                      "shared": {"type": "boolean", "default": True}},
       "required": ["name", "sheets"]})
def t_save_wb(a):
    body = {"kind": "workbook", "name": a["name"], "description": a.get("description") or "",
            "sheets": a["sheets"], "shared": a.get("shared", True)}
    oid = a.get("id") or (_by_name(_workbooks()["workbooks"], a["name"], "workbook") or {}).get("id")
    if oid:
        body["id"] = oid
    wb = API.post("/api/workbooks", body)
    return {"workbook": wb, "link": link("workbook", wb["id"])}


@tool("save_dashboard",
      "Create or update a dashboard: tiles on a 12-column grid, laid out left to right in order, each "
      "{worksheet: id, w: 1-12 columns, h: 1-6 rows, title?}. Typical: KPI tiles w=3 h=1, charts w=6 h=3, a pivot "
      "w=12 h=4. Pass id to update (or the same name). Returns its link.",
      {"properties": {"id": {"type": "string"}, "name": {"type": "string"}, "description": {"type": "string"},
                      "tiles": {"type": "array", "items": {"type": "object", "properties": {
                          "worksheet": {"type": "string"}, "w": {"type": "integer"}, "h": {"type": "integer"},
                          "title": {"type": "string"}}, "required": ["worksheet"]}},
                      "shared": {"type": "boolean", "default": True}},
       "required": ["name", "tiles"]})
def t_save_db(a):
    body = {"kind": "dashboard", "name": a["name"], "description": a.get("description") or "",
            "tiles": a["tiles"], "shared": a.get("shared", True)}
    oid = a.get("id") or (_by_name(_workbooks()["workbooks"], a["name"], "dashboard") or {}).get("id")
    if oid:
        body["id"] = oid
    db = API.post("/api/workbooks", body)
    return {"dashboard": db, "link": link("dashboard", db["id"])}


@tool("delete_object", "Delete a workbook, dashboard or worksheet (ask the user first). Deleting a worksheet "
      "also removes it from every workbook and dashboard.",
      {"properties": {"kind": {"type": "string", "enum": ["workbook", "dashboard", "worksheet"]},
                      "id": {"type": "string"}}, "required": ["kind", "id"]})
def t_delete(a):
    path = "/api/worksheets/" if a["kind"] == "worksheet" else "/api/workbooks/"
    return API.call("DELETE", path + urllib.parse.quote(a["id"]))


@tool("apply_app_spec",
      "Build or update a whole small app in one call, from a spec you wrote with the user: "
      "{tables: [create_user_table bodies] (existing tables are kept; an 'alter' object on an entry is applied), "
      "rows: {table: [rows to upsert]}, worksheets: [{key: local handle, ...worksheet definition}], "
      "workbook: {name, description, sheets: [worksheet keys or ids]}, "
      "dashboard: {name, description, tiles: [{sheet: key or id, w, h, title?}]}}. "
      "Objects are matched by name, so applying an edited spec updates them instead of duplicating. "
      "dry_run defaults to TRUE: it checks every SQL sheet that can already run and reports what would be "
      "created; then call with dry_run=false. " + WORKSHEET_DOC,
      {"properties": {"spec": {"type": "object"}, "dry_run": {"type": "boolean", "default": True}},
       "required": ["spec"]})
def t_apply(a):
    spec, dry = a["spec"], a.get("dry_run", True) is not False
    rep = {"dry_run": dry, "tables": [], "rows": [], "worksheets": [], "workbook": None, "dashboard": None,
           "problems": []}
    existing = {t["name"].lower(): t for t in API.get("/api/ut")["tables"]}
    pending = {str(t.get("name", "")).lower() for t in spec.get("tables") or []} - set(existing)
    for t in spec.get("tables") or []:
        name = t.get("name", "")
        alter = t.get("alter")
        if name.lower() in existing:
            if alter and not dry:
                API.call("PATCH", f"/api/ut/{urllib.parse.quote(name)}", body=alter)
                rep["tables"].append({"name": name, "action": "altered"})
            else:
                rep["tables"].append({"name": name, "action": "exists" + (" (alter pending)" if alter else "")})
            continue
        if dry:
            rep["tables"].append({"name": name, "action": "create",
                                  "columns": [c.get("name") for c in t.get("columns") or []], "key": t.get("key")})
        else:
            body = {k: v for k, v in t.items() if k != "alter"}
            API.post("/api/ut", body)
            existing[name.lower()] = body
            rep["tables"].append({"name": name, "action": "created"})
    for tname, rows in (spec.get("rows") or {}).items():
        if tname.lower() not in existing and dry:
            rep["rows"].append({"table": tname, "action": f"upsert {len(rows)} rows after the table is created"})
            continue
        r = API.post(f"/api/ut/{urllib.parse.quote(tname)}/batch",
                     {"ops": [{"op": "upsert", "row": x} for x in rows], "dry_run": dry, "note": "apply_app_spec"})
        rep["rows"].append(_batch_summary(r))
        if not r.get("ok"):
            rep["problems"].append(f"rows of {tname}: {r.get('error_count')} errors")
    wb = _workbooks()
    ids = {}
    for w in spec.get("worksheets") or []:
        key = w.get("key") or w.get("name")
        body = {k: v for k, v in w.items() if k != "key"}
        old = _by_name(wb["worksheets"], body.get("name"))
        if old and not body.get("id"):
            body["id"] = old["id"]
        check = None
        if body.get("kind") == "sql":
            try:
                check = _preview_sql({"worksheet": {**body, "id": body.get("id") or "preview"}})
            except ApiError as e:
                sql = str(body.get("sql") or "").lower()
                if dry and any(n and n in sql for n in pending):
                    check = {"error": "checked after its tables are created (dry_run)"}
                else:
                    check = {"error": e.detail}
                    rep["problems"].append(f"worksheet {body.get('name')}: {e.detail}")
        entry = {"key": key, "name": body.get("name"), "kind": body.get("kind"),
                 "action": ("update" if body.get("id") else "create")}
        if check is not None:
            entry["check"] = {k: check.get(k) for k in ("layout", "columns", "total", "total_rows", "cols",
                                                        "editable", "editable_reason", "error") if k in check}
        if not dry:
            saved = _save_ws(body)
            ids[key] = saved["id"]
            entry["id"] = saved["id"]
        rep["worksheets"].append(entry)

    def resolve(ref):
        return ids.get(ref) or ref

    if spec.get("workbook"):
        b = spec["workbook"]
        sheets = [resolve(s) for s in b.get("sheets") or []]
        if dry:
            rep["workbook"] = {"name": b.get("name"), "sheets": sheets, "action":
                               "update" if _by_name(wb["workbooks"], b.get("name"), "workbook") else "create"}
        else:
            rep["workbook"] = t_save_wb({"name": b["name"], "description": b.get("description"), "sheets": sheets,
                                         "shared": b.get("shared", True)})
            rep["workbook"] = {"id": rep["workbook"]["workbook"]["id"], "link": rep["workbook"]["link"]}
    if spec.get("dashboard"):
        b = spec["dashboard"]
        tiles = [{"worksheet": resolve(t.get("sheet") or t.get("worksheet")),
                  **{k: t[k] for k in ("w", "h", "title") if k in t}} for t in b.get("tiles") or []]
        if dry:
            rep["dashboard"] = {"name": b.get("name"), "tiles": tiles, "action":
                                "update" if _by_name(wb["workbooks"], b.get("name"), "dashboard") else "create"}
        else:
            out = t_save_db({"name": b["name"], "description": b.get("description"), "tiles": tiles,
                             "shared": b.get("shared", True)})
            rep["dashboard"] = {"id": out["dashboard"]["id"], "link": out["link"]}
    return rep


# --------------------------------------------------------------- instructions

INSTRUCTIONS = """DbSim app builder. The user (usually an IT engineer, later possibly business users) describes a data-maintenance screen or a report; you build it inside DbSim:
1. Understand the need: what is maintained (grain = the key, e.g. part × month), what is calculated, how it is shown (most reports are pivots), who edits.
2. Look before designing: dbsim_status, list_user_tables, list_dbsim_tables / describe_dbsim_table (never guess DbSim column names), list_workbooks.
3. Propose the design in plain words (tables + key, the SQL logic, the sheets and the layout) and get a yes before creating anything.
4. Build: create_user_table (or apply_app_spec for everything at once), seed rows with write_rows / import_file (dry_run first, show the preview, then dry_run=false), test SQL with run_sql, save worksheets, then save_workbook (tabs) and/or save_dashboard (12-column tiles). Give the user the links.
Rules: user tables live in their own database and never touch the planning engine; DbSim data is read in SQL as ref_<Table> (base scenario s0 only, not what-if scenarios). SQL is one read-only MariaDB SELECT. Editable pivot = value with edit {table, column} and pivot rows+cols equal to that table's key, no date bucket. Writes are batches: all-or-nothing, undoable (list_batches / undo_batch). Prefer counts and short samples over dumping many rows into the conversation. Answer in the user's language (often Traditional Chinese)."""


# ------------------------------------------------------------- JSON-RPC loop

def _result_text(obj):
    return json.dumps(obj, ensure_ascii=False, default=str, indent=1)


def handle(req):
    method = req.get("method")
    rid = req.get("id")
    params = req.get("params") or {}
    if rid is None:                          # a notification: nothing to answer
        return None
    if method == "initialize":
        want = params.get("protocolVersion")
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": want if want in PROTOCOLS else PROTOCOLS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "dbsim", "title": "DbSim app builder", "version": VERSION},
            "instructions": INSTRUCTIONS}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": [
            {k: t[k] for k in ("name", "title", "description", "inputSchema")} for t in TOOLS]}}
    if method == "tools/call":
        name = params.get("name")
        t = next((x for x in TOOLS if x["name"] == name), None)
        if t is None:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": f"unknown tool {name}"}}
        try:
            out = t["fn"](dict(params.get("arguments") or {}))
            return {"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": _result_text(out)}], "isError": False}}
        except ApiError as e:
            return {"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": _result_text(
                    {"error": e.detail, "status": e.status, "path": e.path})}], "isError": True}}
        except Exception as e:  # noqa: BLE001 - the tool must answer, never crash the server
            _log(traceback.format_exc())
            return {"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": f"internal error: {e!r}"}], "isError": True}}
    if method in ("resources/list", "prompts/list"):
        return {"jsonrpc": "2.0", "id": rid, "result": {method.split("/")[0]: []}}
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"method not found: {method}"}}


def main():
    _log(f"v{VERSION} -> {URL} as {USER}")
    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line.decode("utf-8"))
        except ValueError:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        else:
            batch = req if isinstance(req, list) else [req]
            outs = [r for r in (handle(x) for x in batch if isinstance(x, dict)) if r is not None]
            if not outs:
                continue
            resp = outs if isinstance(req, list) else outs[0]
        stdout.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
        stdout.flush()


if __name__ == "__main__":
    main()
