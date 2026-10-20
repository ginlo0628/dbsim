"""Where the bytes are: InnoDB sizes from information_schema, split into base
tables and delta tables, plus each scenario's delta footprint. This is the
database counterpart of DeltaSim's memory dashboard -- except here the Python
process holds nothing, so the process RSS is just the web server."""
from __future__ import annotations

import os
import sys

from . import db
from .schema import BASE_SID, SCHEMA, q


def process_rss() -> int | None:
    try:
        if sys.platform.startswith("win"):
            import ctypes
            from ctypes import wintypes

            class PMC(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                            ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                            ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            k32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
            k32.K32GetProcessMemoryInfo.restype = wintypes.BOOL
            pmc = PMC()
            pmc.cb = ctypes.sizeof(PMC)
            if k32.K32GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
                return int(pmc.WorkingSetSize)
            return None
        with open("/proc/self/status", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except Exception:  # noqa: BLE001
        return None
    return None


def server_status(c) -> dict:
    rows = db.query(c, "SHOW GLOBAL STATUS WHERE Variable_name IN "
                       "('Innodb_buffer_pool_bytes_data','Innodb_buffer_pool_pages_total','Threads_connected','Uptime','Queries')")
    st = {r["Variable_name"]: r["Value"] for r in rows}
    v = db.query(c, "SHOW GLOBAL VARIABLES WHERE Variable_name IN ('innodb_buffer_pool_size','innodb_page_size','version','datadir')")
    st.update({r["Variable_name"]: r["Value"] for r in v})
    return st


def report(c) -> dict:
    # InnoDB statistics lag behind inserts; refresh them and count rows exactly
    db.execute(c, "ANALYZE TABLE " + ", ".join(q(t) for t in SCHEMA) + ", "
               + ", ".join(q(t + "_delta") for t in SCHEMA))
    exact = {t: db.one(c, f"SELECT COUNT(*) AS n FROM {q(t)}")["n"] for t in SCHEMA}
    tables = db.query(c, "SELECT table_name AS name, table_rows AS `rows`, data_length AS data_bytes, "
                         "index_length AS index_bytes, data_free AS free_bytes "
                         "FROM information_schema.tables WHERE table_schema = DATABASE() ORDER BY table_name")
    base, delta, other = [], [], []
    # Windows MariaDB lower-cases table names (lower_case_table_names=1)
    spelling = {t.lower(): t for t in SCHEMA}
    spelling.update({(t + "_delta").lower(): t + "_delta" for t in SCHEMA})
    for t in tables:
        t = {k: (int(v) if v is not None else 0) if k != "name" else v for k, v in t.items()}
        t["name"] = spelling.get(t["name"].lower(), t["name"])
        t["bytes"] = t["data_bytes"] + t["index_bytes"]
        if t["name"] in SCHEMA:
            t["rows"] = int(exact[t["name"]])
            base.append(t)
        elif t["name"].endswith("_delta"):
            delta.append(t)
        else:
            other.append(t)
    # exact row counts for the deltas (information_schema estimates are coarse)
    per_sid = {}
    for t in SCHEMA:
        for r in db.query(c, f"SELECT sid, COUNT(*) AS n, "
                             f"COALESCE(SUM(CASE WHEN op='upsert' THEN JSON_LENGTH(cols) ELSE 0 END),0) AS cells "
                             f"FROM {q(t + '_delta')} GROUP BY sid"):
            d = per_sid.setdefault(r["sid"], {"sid": r["sid"], "rows": 0, "cells": 0, "tables": {}})
            d["rows"] += int(r["n"])
            d["cells"] += int(r["cells"])
            d["tables"][t] = int(r["n"])
    scen = db.query(c, "SELECT sid, name, parent_sid, changes FROM scenario ORDER BY created_at, sid")
    base_rows = sum(t["rows"] for t in base)
    base_bytes = sum(t["bytes"] for t in base)
    delta_bytes = sum(t["bytes"] for t in delta)
    delta_rows = sum(d["rows"] for d in per_sid.values())
    # bytes per base row, used to price a full copy per branch
    per_row = (base_bytes / base_rows) if base_rows else 0.0
    srows = []
    for s in scen:
        d = per_sid.get(s["sid"], {"rows": 0, "cells": 0, "tables": {}})
        est = int(d["rows"] * per_row) if s["sid"] != BASE_SID else base_bytes
        srows.append({"sid": s["sid"], "name": s["name"], "parent": s["parent_sid"], "changes": s["changes"],
                      "is_base": s["sid"] == BASE_SID, "delta_rows": d["rows"], "delta_cells": d["cells"],
                      "tables": d["tables"], "est_bytes": est,
                      "pct_of_base": round(100.0 * est / base_bytes, 4) if base_bytes else None})
    branches = [s for s in srows if not s["is_base"]]
    return {
        "process": {"rss_bytes": process_rss(), "pid": os.getpid(), "python": sys.version.split()[0]},
        "server": server_status(c),
        "base": {"rows": base_rows, "bytes": base_bytes, "tables": base},
        "delta": {"rows": delta_rows, "bytes": delta_bytes, "tables": delta},
        "other": other,
        "scenarios": srows,
        "totals": {"branches": len(branches), "base_bytes": base_bytes, "delta_bytes": delta_bytes,
                   "full_copy_bytes": base_bytes * (1 + len(branches)),
                   "actual_bytes": base_bytes + delta_bytes,
                   "saving_x": round((base_bytes * (1 + len(branches))) / (base_bytes + delta_bytes), 2)
                   if base_bytes + delta_bytes else None},
    }
