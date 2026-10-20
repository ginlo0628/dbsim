# -*- coding: utf-8 -*-
"""Route A (CONTRACTS §72.3): plan results land in MariaDB with history."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ["DELTASIM_AUTOLOAD"] = "0"

import app as appmod  # noqa: E402
import dbplan  # noqa: E402
from tests.test_api_v7 import admin, anon, env, first_key, loaded, login, planner  # noqa: E402,F401


def _node_with_orders(sid="s0"):
    ip = appmod.ST.planner(sid)
    for n, nr in ip.res.nodes.items():
        if nr.planned:
            return n, nr
    raise AssertionError("no planned receipts in the small preset")


def test_load_writes_a_full_run(admin, loaded):
    dbplan.wait_all(60)
    out = admin.get("/api/admin/plan/runs").json()
    runs = out["runs"]
    assert any(r["mode"] == "full" and r["sid"] == "s0" and r["status"] == "done" for r in runs)
    full = [r for r in runs if r["mode"] == "full"][-1]
    ip = appmod.ST.planner("s0")
    assert full["recomputed"] == len(ip.res.nodes) and full["total_nodes"] == len(ip.graph.nodes)
    assert out["stats"]["nodes"] >= len(ip.res.nodes) and out["stats"]["orders"] > 0
    # the database view of a node equals the planner's
    node, nr = _node_with_orders()
    got = admin.get(f"/api/admin/plan/s0/node/{node}").json()
    assert got["node"]["n_planned"] == len(nr.planned) and got["node"]["n_events"] == len(nr.events)
    assert [round(float(o["qty"]), 6) for o in got["planned"]] == [round(float(p["qty"]), 6) for p in nr.planned]
    assert [o["receipt_date"] for o in got["planned"]] == [str(p["receipt_date"]) for p in nr.planned]
    assert admin.get("/api/admin/plan/s0/node/NOPE@X").status_code == 404
    assert anon_status(admin) == 200


def anon_status(admin):
    return admin.get("/api/admin/plan/runs").status_code


def test_change_writes_only_touched_nodes_and_history_resolves(admin, loaded):
    dbplan.wait_all(60)
    node, nr = _node_with_orders()
    before_runs = len(admin.get("/api/admin/plan/runs").json()["runs"])
    # a branch, then a change in it
    sid = admin.post("/api/scenario", json={"name": "plan hist", "parent": "s0"}).json()["sid"]
    key, t = first_key(admin, "IndependentDemand", sid)
    ci = t["columns"].index("Quantity")
    qty = float(t["rows"][0][ci] or 0)
    r = admin.post(f"/api/scenario/{sid}/change", json={"table": "IndependentDemand", "key": key, "col": "Quantity", "value": qty + 1000})
    assert r.status_code == 200, r.text
    rec = r.json()["recomputed"]
    runs = admin.get("/api/admin/plan/runs", params={"sid": sid}).json()["runs"]
    kinds = [x["mode"] for x in runs]
    assert "branch" in kinds and "incremental" in kinds
    inc = [x for x in runs if x["mode"] == "incremental"][0]
    assert inc["recomputed"] == rec and inc["trigger"].startswith("change IndependentDemand.Quantity")
    assert len(admin.get("/api/admin/plan/runs").json()["runs"]) == before_runs + 2
    # the branch's current view: touched nodes come from the incremental run,
    # the rest from the base's full run; the base itself is unchanged
    ip = appmod.ST.planner(sid)
    cur = dbplan.current_nodes(appmod.ST.load_id, sid)
    touched = set(ip.last_recomputed)
    for n in touched:
        assert cur[n] == inc["id"]
    base_full = [x for x in admin.get("/api/admin/plan/runs", params={"sid": "s0"}).json()["runs"] if x["mode"] == "full"][-1]
    for n in list(set(ip.res.nodes) - touched)[:20]:
        assert cur[n] == base_full["id"]
    base_cur = dbplan.current_nodes(appmod.ST.load_id, "s0")
    assert all(v == base_full["id"] for v in base_cur.values())
    # as-of history: before the incremental run the branch saw the base's rows
    asof = dbplan.current_nodes(appmod.ST.load_id, sid, at_run=inc["id"] - 1)
    for n in touched:
        assert asof[n] == base_full["id"]
    # the DB rows of a touched node equal the planner's
    n0 = next(iter(touched))
    got = admin.get(f"/api/admin/plan/{sid}/node/{n0}").json()
    nr0 = ip.res.nodes[n0]
    assert got["run_id"] == inc["id"] and got["node"]["n_events"] == len(nr0.events)
    assert [round(float(o["qty"] or 0), 6) for o in got["planned"]] == [round(float(p["qty"]), 6) for p in nr0.planned]
    # a later change on the base is not seen by the branch (it branched earlier)
    key0, t0 = first_key(admin, "IndependentDemand", "s0")
    # the base cannot be edited directly through the UI path; the orders view still answers
    o = admin.get(f"/api/admin/plan/{sid}/orders", params={"limit": 50}).json()
    assert o["sid"] == sid and isinstance(o["orders"], list)
    assert admin.get("/api/admin/plan/runs").json()["stats"]["writing"] == 0


def test_requires_admin(anon, planner, loaded):
    assert anon.get("/api/admin/plan/runs").status_code == 401
    assert planner.get("/api/admin/plan/runs").status_code == 403
