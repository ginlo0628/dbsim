# -*- coding: utf-8 -*-
"""§77.7 acceptance: the stdio MCP server, end to end against the API.

The server's HTTP client is pointed at a TestClient (the opener adapter below),
so each tool call runs the real endpoints on dbsim_test / dbsim_test_app. One
test also starts the script as a subprocess to check the stdio framing.
"""
import io
import json
import os
import subprocess
import sys
import urllib.error

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "mcp"))
os.environ["DELTASIM_AUTOLOAD"] = "0"

import dbconn  # noqa: E402
import dbsim_mcp as M  # noqa: E402
import usertables as UT  # noqa: E402
from tests.test_api_v7 import admin, anon, env, loaded, login, planner  # noqa: E402,F401


@pytest.fixture(scope="module", autouse=True)
def _fresh_app_db():
    with dbconn.db(dbconn.app_database()) as c:
        for r in dbconn.query(c, "SHOW TABLES"):
            dbconn.execute(c, "DROP TABLE IF EXISTS `%s`" % list(r.values())[0])
    UT._ready.clear()
    yield


class _Resp:
    def __init__(self, body):
        self._b = body

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def opener_for(client):
    def _open(req, timeout=None):
        url = req.full_url.split("://", 1)[1]
        path = url[url.index("/"):]
        r = client.request(req.get_method(), path, content=req.data,
                           headers={k: v for k, v in req.header_items()})
        if r.status_code >= 400:
            raise urllib.error.HTTPError(req.full_url, r.status_code, "err", {}, io.BytesIO(r.content))
        return _Resp(r.content)
    return _open


@pytest.fixture(scope="module")
def mcp(env, admin):
    from fastapi.testclient import TestClient
    import app as appmod
    M.API = M.DbSim("http://testserver", "admin", "admin123", opener=opener_for(TestClient(appmod.app)))
    return M


def call(m, name, **args):
    out = m.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    res = out["result"]
    body = json.loads(res["content"][0]["text"])
    return body, res["isError"]


SPEC = {
    "tables": [{"name": "mcp_fc", "label": "月預測", "key": ["Part", "Month"],
                "columns": [{"name": "Part", "label": "料號"}, {"name": "Month", "type": "month", "label": "月份"},
                            {"name": "Qty", "type": "number", "label": "數量", "min": 0}]}],
    "rows": {"mcp_fc": [{"Part": "DEMO-A01", "Month": "2026-12", "Qty": 10},
                        {"Part": "DEMO-A01", "Month": "2027-01", "Qty": 20},
                        {"Part": "DEMO-B02", "Month": "2026-12", "Qty": 5}]},
    "worksheets": [
        {"key": "grid", "kind": "datagrid", "name": "MCP 預測維護", "table": "mcp_fc"},
        {"key": "pivot", "kind": "sql", "name": "MCP 預測 pivot", "sql": "SELECT Part, Month, Qty FROM mcp_fc",
         "crosstab": {"rows": ["Part"], "cols": ["Month"], "totals": True,
                      "values": [{"col": "Qty", "agg": "sum", "label": "預測",
                                  "edit": {"table": "mcp_fc", "column": "Qty"}}]}},
        {"key": "kpi", "kind": "sql", "name": "MCP 預測總量", "viz": "kpi", "sql": "SELECT Qty FROM mcp_fc",
         "chart": {"measures": [{"col": "Qty", "agg": "sum"}]}},
    ],
    "workbook": {"name": "MCP 預測", "sheets": ["grid", "pivot"]},
    "dashboard": {"name": "MCP 預測儀表板", "tiles": [{"sheet": "kpi", "w": 3, "h": 1}, {"sheet": "pivot", "w": 12, "h": 4}]},
}


def test_initialize_and_tool_list_are_well_formed():
    out = M.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t"}}})
    assert out["result"]["protocolVersion"] == "2025-06-18" and "tools" in out["result"]["capabilities"]
    assert M.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    tools = M.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
    names = [t["name"] for t in tools]
    assert len(names) == len(set(names)) >= 20 and "apply_app_spec" in names
    assert all(t["inputSchema"]["type"] == "object" and t["description"] for t in tools)
    assert M.handle({"jsonrpc": "2.0", "id": 3, "method": "nope"})["error"]["code"] == -32601


def test_apply_app_spec_dry_run_then_build(mcp):
    rep, err = call(mcp, "apply_app_spec", spec=SPEC)
    assert not err and rep["dry_run"] and rep["tables"][0]["action"] == "create"
    assert rep["worksheets"][1]["check"]["error"].startswith("checked after") and not rep["problems"]
    assert UT.list_tables() == []
    rep, err = call(mcp, "apply_app_spec", spec=SPEC, dry_run=False)
    assert not err and not rep["problems"], rep
    assert rep["rows"][0]["inserted"] == 3
    assert rep["workbook"]["link"].endswith("/app/workbooks/" + rep["workbook"]["id"])
    assert rep["worksheets"][1]["check"]["editable"][0]["table"] == "mcp_fc"
    again, _ = call(mcp, "apply_app_spec", spec=SPEC, dry_run=False)        # idempotent: updates by name
    assert [w["id"] for w in again["worksheets"]] == [w["id"] for w in rep["worksheets"]]
    assert again["workbook"]["id"] == rep["workbook"]["id"] and again["rows"][0]["unchanged"] == 3


def test_preview_and_list_show_what_was_built(mcp):
    lst, _ = call(mcp, "list_workbooks", q="MCP 預測")
    wb = next(i for i in lst["items"] if i["kind"] == "workbook")
    assert [s["kind"] for s in wb["sheets"]] == ["datagrid", "sql"]
    pid = wb["sheets"][1]["id"]
    pv, _ = call(mcp, "preview_worksheet", id=pid)
    assert pv["layout"] == "pivot" and pv["cols"] == ["2026-12", "2027-01"] and pv["grand_total"] == [35.0]
    db = next(i for i in lst["items"] if i["kind"] == "dashboard")
    assert [(t["w"], t["h"]) for t in db["tiles"]] == [(3, 1), (12, 4)]


def test_write_bulk_and_undo_round_trip(mcp):
    dry, _ = call(mcp, "write_rows", table="mcp_fc", rows=[{"Part": "DEMO-C03", "Month": "2026-12", "Qty": 1}])
    assert dry["dry_run"] and dry["inserted"] == 1 and dry["batch_id"] is None
    bad, _ = call(mcp, "write_rows", table="mcp_fc", rows=[{"Part": "DEMO-C03", "Month": "13月", "Qty": -1}],
                  dry_run=False)
    assert not bad["ok"] and bad["error_count"] == 2
    b, _ = call(mcp, "bulk_update", table="mcp_fc", set={"Qty": {"op": "mul", "value": 2}},
                where=[{"col": "Part", "op": "=", "value": "DEMO-A01"}], dry_run=False)
    assert b["matched"] == 2 and b["updated"] == 2
    q, _ = call(mcp, "query_user_table", table="mcp_fc", where=[{"col": "Part", "op": "=", "value": "DEMO-A01"}])
    assert sorted(r["Qty"] for r in q["rows"]) == [20.0, 40.0]
    u, _ = call(mcp, "undo_batch", batch_id=b["batch_id"], dry_run=False)
    assert u["ok"]
    sql, _ = call(mcp, "run_sql", sql="SELECT SUM(Qty) AS s FROM mcp_fc")
    assert sql["rows"] == [[35.0]]


def test_export_then_import_a_local_file(mcp, tmp_path):
    p = tmp_path / "fc.xlsx"
    out, err = call(mcp, "export_table", table="mcp_fc", path=str(p))
    assert not err and p.stat().st_size == out["bytes"] > 0
    from openpyxl import load_workbook
    wb = load_workbook(p)
    wb["data"].append([None, "DEMO-D04", "2027-02", 7])
    wb.save(p)
    r, _ = call(mcp, "import_file", table="mcp_fc", path=str(p), dry_run=False)
    assert (r["inserted"], r["updated"], r["unchanged"]) == (1, 0, 3)


def test_errors_come_back_as_tool_errors(mcp):
    body, err = call(mcp, "run_sql", sql="DELETE FROM mcp_fc")
    assert err and body["status"] == 400 and "SELECT" in body["error"]
    out = M.handle({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "no_such_tool"}})
    assert out["error"]["code"] == -32602


def test_stdio_framing_without_a_server():
    env = {**os.environ, "DBSIM_URL": "http://127.0.0.1:9", "DBSIM_PASSWORD": "x", "DBSIM_MCP_ENV": os.devnull}
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_user_tables", "arguments": {}}}]
    p = subprocess.run([sys.executable, os.path.join(ROOT, "mcp", "dbsim_mcp.py")],
                       input="\n".join(json.dumps(m) for m in msgs).encode("utf-8") + b"\n",
                       capture_output=True, env=env, timeout=60)
    lines = [json.loads(x) for x in p.stdout.decode("utf-8").splitlines() if x.strip()]
    assert [x["id"] for x in lines] == [1, 2, 3]
    assert lines[0]["result"]["protocolVersion"] == "2025-03-26"
    assert lines[2]["result"]["isError"] and "cannot reach DbSim" in lines[2]["result"]["content"][0]["text"]
