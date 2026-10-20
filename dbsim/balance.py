"""Balance check in SQL.

One query per request: the scenario's effective IndependentDemand,
ForecastDetail, ScheduledReceipt and OnHand (each a ``view_sql`` derived table)
are bucketed by month and part name, mapped to the requested level through
SNPtoJDPtoCASDP, and the running balance is a window SUM. Nothing is cached:
change a cell in a branch and the next call sees it.

What it does and does not do (first cut, kept deliberately small):
  * demand  = orders (IndependentDemand by DueDate) + forecast (ForecastDetail by Date)
  * supply  = scheduled receipts by DueDate; opening balance = sum of OnHand
  * balance = onhand + cumulative (supply - demand) over months, earliest first
  * no MRP: there are no planned orders, no forecast consumption, no lead-time
    offsets; the row is what the data says, not what a planner would do
"""
from __future__ import annotations

from .scenario import view_sql

LEVELS = ("SNP", "JDP", "CASDP")


def _months(start: str, n: int) -> list[str]:
    y, m = int(start[:4]), int(start[5:7])
    out = []
    for _ in range(n):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            m, y = 1, y + 1
    return out


def sql_for(level: str, chain: list[str]) -> str:
    target = {"SNP": "m.SNP", "JDP": "m.JDP", "CASDP": "m.CASDP"}[level]
    # which part names feed a node of this level: the node itself plus the
    # names below it in SNPtoJDPtoCASDP (there is no BOM explosion here, so an
    # order booked on the CASDP part has to count at the CASDP row directly)
    members = [f"SELECT m.SNP AS member, {target} AS target FROM M m"]
    if level in ("JDP", "CASDP"):
        members.append(f"SELECT m.JDP, {target} FROM M m")
    if level == "CASDP":
        members.append("SELECT m.CASDP, m.CASDP FROM M m")
    member_sql = " UNION ".join(members)
    return f"""
WITH
  M AS ({view_sql('SNPtoJDPtoCASDP', chain)}),
  D AS ({view_sql('IndependentDemand', chain)}),
  F AS ({view_sql('ForecastDetail', chain)}),
  S AS ({view_sql('ScheduledReceipt', chain)}),
  O AS ({view_sql('OnHand', chain)}),
  P AS ({view_sql('Part', chain)}),
  map AS (SELECT DISTINCT member, target FROM (
          {member_sql}
        ) x WHERE member IS NOT NULL AND target IS NOT NULL),
  u AS (
    SELECT PartName AS member, DATE_FORMAT(DueDate, '%%Y-%%m') AS month,
           Quantity AS orders, 0 AS forecast, 0 AS sr FROM D WHERE DueDate IS NOT NULL
    UNION ALL
    SELECT PartName, DATE_FORMAT(`Date`, '%%Y-%%m'), 0, Quantity, 0 FROM F WHERE `Date` IS NOT NULL
    UNION ALL
    SELECT PartName, DATE_FORMAT(DueDate, '%%Y-%%m'), 0, 0, Quantity FROM S WHERE DueDate IS NOT NULL
  ),
  mm AS (
    SELECT map.target, u.month,
           SUM(u.orders) AS orders, SUM(u.forecast) AS forecast, SUM(u.sr) AS sr
    FROM u JOIN map ON map.member = u.member
    GROUP BY map.target, u.month
  ),
  oh AS (
    SELECT map.target, SUM(O.Quantity) AS onhand
    FROM O JOIN map ON map.member = O.PartName
    GROUP BY map.target
  ),
  pinfo AS (
    SELECT p.Name AS target, MIN(p.Site) AS site, MIN(p.Type) AS type, MIN(p.TM6) AS tm6,
           MIN(p.ProductGroup1) AS grp, MIN(p.StageSegmentL1) AS stage, MIN(p.UnitOfMeasure) AS uom
    FROM P p GROUP BY p.Name
  )
SELECT mm.target AS node, mm.month, mm.orders, mm.forecast, mm.sr,
       COALESCE(oh.onhand, 0) AS onhand,
       COALESCE(oh.onhand, 0) + SUM(mm.sr - mm.orders - mm.forecast)
           OVER (PARTITION BY mm.target ORDER BY mm.month) AS balance,
       pinfo.site, pinfo.type, pinfo.tm6, pinfo.grp, pinfo.stage, pinfo.uom
FROM mm
LEFT JOIN oh ON oh.target = mm.target
LEFT JOIN pinfo ON pinfo.target = mm.target
ORDER BY mm.target, mm.month
"""


def compute(c, chain, level="CASDP", start=None, months=12, q="", only_short=False, today="2026-10-08"):
    """Rows per node with a cell per requested month (DeltaSim §57.1 shape,
    trimmed to the measures this engine has)."""
    from . import db
    level = level.upper()
    if level not in LEVELS:
        raise ValueError(level)
    start = (start or today)[:7]
    mlist = _months(start, int(months))
    mset = set(mlist)
    sql = sql_for(level, chain)
    flat, ms = db.timed(db.query, c, sql)
    rows = []
    cur = None
    ql = (q or "").strip().lower()
    totals = {m: {"demand": 0.0, "supply": 0.0, "balance": 0.0, "short_nodes": 0} for m in mlist}

    def flush(r):
        if r is None:
            return
        if ql and ql not in f"{r['node']} {r['tm6'] or ''}".lower():
            return
        # months the data never mentions still carry the running balance
        last = r["onhand"]
        cells = {}
        worst = 0.0
        for m in mlist:
            got = r["_m"].get(m)
            if got is None:
                cell = {"demand": 0.0, "orders": 0.0, "forecast": 0.0, "sr": 0.0, "supply": 0.0,
                        "onhand": r["onhand"], "balance": last, "short": last < -1e-9}
            else:
                cell = got
                last = cell["balance"]
            cells[m] = cell
            if cell["short"]:
                worst = max(worst, -cell["balance"])
        any_short = any(cl["short"] for cl in cells.values())
        if only_short and not any_short:
            return
        for m, cell in cells.items():
            t = totals[m]
            t["demand"] += cell["demand"]
            t["supply"] += cell["supply"]
            t["balance"] += cell["balance"]
            t["short_nodes"] += 1 if cell["short"] else 0
        rows.append({"node": r["node"], "part": r["node"], "site": r["site"], "type": r["type"],
                     "tm6": r["tm6"], "group": r["grp"], "stage": r["stage"], "uom": r["uom"],
                     "cells": cells, "shortage_total": round(worst, 6), "any_short": any_short})

    for f in flat:
        if cur is None or cur["node"] != f["node"]:
            flush(cur)
            cur = {"node": f["node"], "site": f["site"], "type": f["type"], "tm6": f["tm6"],
                   "grp": f["grp"], "stage": f["stage"], "uom": f["uom"],
                   "onhand": float(f["onhand"] or 0.0), "_m": {}, "_last": float(f["onhand"] or 0.0)}
        bal = float(f["balance"] or 0.0)
        # a month before the window still moves the opening balance of the window
        if f["month"] < mlist[0]:
            cur["onhand"] = bal
            continue
        orders, fc, sr = float(f["orders"] or 0), float(f["forecast"] or 0), float(f["sr"] or 0)
        if f["month"] in mset:
            cur["_m"][f["month"]] = {"demand": round(orders + fc, 6), "orders": round(orders, 6),
                                     "forecast": round(fc, 6), "sr": round(sr, 6), "supply": round(sr, 6),
                                     "onhand": round(cur["onhand"], 6), "balance": round(bal, 6),
                                     "short": bal < -1e-9}
    flush(cur)
    for t in totals.values():
        for k in ("demand", "supply", "balance"):
            t[k] = round(t[k], 6)
    return {"level": level, "months": mlist, "rows": rows, "totals": totals,
            "ms_sql": ms, "nodes": len(rows), "short_nodes": sum(1 for r in rows if r["any_short"])}
