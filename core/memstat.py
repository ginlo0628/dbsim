# -*- coding: utf-8 -*-
"""Memory distribution report (CONTRACTS.md section 71).

One data generation lives in RAM once (the columnar Store); every scenario on
top of it holds only what it changed. This module measures, without touching
anything, what each layer costs so the /memory page can show it honestly:

* data delta       -- the scenario's overlay (changed cells, added / deleted rows)
* planning result  -- the NodeResult objects the scenario computed ITSELF; a
                      branch starts from its parent's result (clone_planner
                      copies the outer dict, not the node objects) and only the
                      nodes it replanned are new objects
* pointer tables   -- the dict / set shells a branch owns that point at the
                      shared node objects (res.nodes, res.dep, planner._out)
* caches           -- the engine's query index (``sc._mrp_index``) and the
                      forecast conversion cache (``sc._fc_cache``); these are
                      built per scenario today, which is why they are reported
                      apart: they are the next thing to make delta-aware
* graph            -- the dependency graph; shared with the parent unless the
                      branch changed the structure (then it has its own)

Sizes come from ``sys.getsizeof`` walked recursively; big containers are
sampled (SAMPLE items, extrapolated) so the report costs milliseconds, not
seconds, on a 60k-node network. Numbers are estimates, labelled as such.
"""
import os
import random
import sys
import threading
from datetime import datetime
from time import perf_counter

from core.scenario import Scenario
from core.store import Store, Table

SAMPLE = 160          # items walked per big container below the top level
TOP_SAMPLE = 400      # the node collection itself is heavy-tailed, so it gets more
_LEAF = (str, bytes, int, float, bool, type(None))
_STOP = (Scenario, Store, Table)
_MAX_DEPTH = 14
_DELTA_ATTRS = {"_added_ids", "_rows_cache_hint"}


def approx_size(obj, seen=None, depth=0, sample=None, inner=SAMPLE):
    """Deep ``sys.getsizeof`` with identity de-duplication and sampling.

    Objects of the engine's big shared types (Scenario, Store, Table) count 0:
    they are measured on their own and only appear here as back-references.
    """
    if type(obj) is int and -5 <= obj <= 256:
        return 0                       # interpreter singletons, shared by everyone
    if seen is None:
        seen = set()
    oid = id(obj)
    if oid in seen:
        return 0
    seen.add(oid)
    if isinstance(obj, _LEAF):
        # a date string shared by thousands of event dicts is one object in
        # RAM, so it is counted once per walk
        return sys.getsizeof(obj)
    if isinstance(obj, _STOP):
        return 0
    total = sys.getsizeof(obj)
    if depth > _MAX_DEPTH:
        return total
    k_samp = (sample or TOP_SAMPLE) if depth == 0 else (inner or sys.maxsize)
    if isinstance(obj, dict):
        n = len(obj)
        if n <= k_samp:
            for k, v in obj.items():
                total += approx_size(k, seen, depth + 1, inner=inner) + approx_size(v, seen, depth + 1, inner=inner)
        else:
            keys = list(obj)
            step = max(1, n // k_samp)
            samp = keys[::step][:k_samp]
            s = sum(approx_size(k, seen, depth + 1, inner=inner) + approx_size(obj[k], seen, depth + 1, inner=inner) for k in samp)
            total += int(s * n / len(samp))
    elif isinstance(obj, (list, tuple, set, frozenset)):
        seq = obj if isinstance(obj, (list, tuple)) else list(obj)
        n = len(seq)
        if n <= k_samp:
            for v in seq:
                total += approx_size(v, seen, depth + 1, inner=inner)
        else:
            step = max(1, n // k_samp)
            samp = seq[::step][:k_samp]
            s = sum(approx_size(v, seen, depth + 1, inner=inner) for v in samp)
            total += int(s * n / len(samp))
    elif hasattr(obj, "__dict__"):
        total += approx_size(vars(obj), seen, depth + 1, inner=inner)
    elif hasattr(obj, "__slots__"):
        for name in obj.__slots__:
            if hasattr(obj, name):
                total += approx_size(getattr(obj, name), seen, depth + 1, inner=inner)
    return total


def nodes_size(nodes, seen, exact=False):
    """Bytes of a collection of NodeResult objects, walked fully inside each
    node (events share date strings and quantities, so no inner sampling).

    Up to TOP_SAMPLE nodes are walked outright. Beyond that an evenly spread
    sample is walked in two parts with one ``seen`` set: the second part's
    per-node increment is what a node still costs once the strings it shares
    with earlier nodes are already counted, and that marginal cost is what the
    unwalked nodes are charged -- a plain average would bill the shared
    objects once per node."""
    items = list(nodes)
    n = len(items)
    if n == 0:
        return 0
    if exact or n <= TOP_SAMPLE:
        return sum(approx_size(x, seen, 1, inner=None) for x in items)
    step = max(1, n // TOP_SAMPLE)
    samp = items[::step][:TOP_SAMPLE]
    # plan order grows heavier down the BOM, so the split must not follow it
    random.Random(7).shuffle(samp)
    cut = len(samp) * 3 // 4
    head = sum(approx_size(x, seen, 1, inner=None) for x in samp[:cut])
    tail = sum(approx_size(x, seen, 1, inner=None) for x in samp[cut:])
    marginal = tail / max(1, len(samp) - cut)
    return int(head + tail + marginal * (n - len(samp)))


def process_rss():
    """Resident set size of this process in bytes, or None when the platform
    gives no cheap answer (no psutil dependency)."""
    try:
        with open("/proc/self/status", encoding="ascii", errors="ignore") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except OSError:
        pass
    if sys.platform == "win32":
        try:
            import ctypes
            import ctypes.wintypes as wt

            class PMC(ctypes.Structure):
                _fields_ = [("cb", wt.DWORD), ("PageFaultCount", wt.DWORD),
                            ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                            ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.GetCurrentProcess.restype = wt.HANDLE
            fn = k32.K32GetProcessMemoryInfo
            fn.argtypes = [wt.HANDLE, ctypes.POINTER(PMC), wt.DWORD]
            fn.restype = wt.BOOL
            pmc = PMC()
            pmc.cb = ctypes.sizeof(PMC)
            if fn(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
                return int(pmc.WorkingSetSize)
        except Exception:  # noqa: BLE001
            return None
    try:
        import resource

        ru = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return int(ru if sys.platform == "darwin" else ru * 1024)
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------------ per scenario

class _Layered:
    """A seen set stacked on the base's: a branch walk skips every object the
    base generation already owns and records only what it adds."""
    __slots__ = ("own", "base")

    def __init__(self, base):
        self.own = set()
        self.base = base

    def __contains__(self, k):
        return k in self.own or k in self.base

    def add(self, k):
        self.own.add(k)


_CACHE = {}       # sid -> (signature, estimated stats)   -- answered at once
_EXACT = {}       # sid -> (signature, exact stats)       -- filled by the worker
_LOCK = threading.Lock()
_QUEUE = []       # [(sc, ip, parent_ip, signature)] waiting for the worker
_WORKER = {"thread": None}


def _signature(sc, ip):
    res = ip.res if ip is not None else None
    last = ip.last if ip is not None else {}
    return (
        id(res), len(res.nodes) if res is not None else 0,
        last.get("ms"), last.get("recomputed"), last.get("mode"),
        sc.delta_cells(), sc.chain_epoch(), sc.chain_fepoch(),
        id(getattr(sc, "_mrp_index", None)), id(getattr(sc, "_fc_cache", None)),
        id(ip.graph) if ip is not None else None,
    )


def _pointer_tables(res, ip):
    """Bytes of the container shells the planner owns itself (not the node
    objects they point to)."""
    total = sys.getsizeof(res.nodes) + sys.getsizeof(res.dep) + sys.getsizeof(res.capacity)
    for d in res.dep.values():
        total += sys.getsizeof(d) + sum(sys.getsizeof(evs) for evs in d.values())
    total += sum(sys.getsizeof(b) for b in res.capacity.values())
    out = getattr(ip, "_out", None) or {}
    total += sys.getsizeof(out) + sum(sys.getsizeof(s) for s in out.values())
    return total


def _full(o, seen):
    return approx_size(o, seen, sample=sys.maxsize, inner=None)


def _measure(sc, ip, parent_ip, exact, seen=None):
    """One scenario's layers. ``exact`` walks every node and cache object
    (seconds on a 15k-node network, so it runs in the worker thread); the
    estimate samples and answers in milliseconds. One ``seen`` set covers the
    whole scenario (result, caches, graph share objects), and the worker hands
    a branch a set layered on the base's so shared objects count once."""
    walk = _full if exact else approx_size
    if seen is None:
        seen = set()
    st = {
        "delta_cells": sc.delta_cells(),
        "delta_bytes": sc.mem_bytes(),
        "total_nodes": 0, "own_nodes": 0,
        "result_bytes": 0, "pointer_bytes": 0, "cache_bytes": 0,
        "graph_bytes": 0, "graph_shared": parent_ip is not None,
        "planner": ip is not None and ip.res is not None,
    }
    if ip is not None and ip.res is not None:
        res = ip.res
        pres = parent_ip.res if (parent_ip is not None and parent_ip.res is not None) else None
        if pres is None:
            own = list(res.nodes.values())
        else:
            pn = pres.nodes
            own = [nr for n, nr in res.nodes.items() if pn.get(n) is not nr]
        # the node objects (events, planned orders, explosions); the dependency
        # table points at the same event dicts, so it is counted as shells only
        st["result_bytes"] = nodes_size(own, seen, exact=exact) + walk(res.capacity, seen)
        st["total_nodes"] = len(res.nodes)
        st["own_nodes"] = len(own)
        st["pointer_bytes"] = _pointer_tables(res, ip)
        shared = parent_ip is not None and ip.graph is parent_ip.graph
        st["graph_shared"] = shared
        if ip.graph is not None and not shared:
            st["graph_bytes"] = walk(ip.graph, seen)
    # every private cache the engine parks on the scenario object (query index,
    # forecast conversion, decision rows, row lists) -- built per scenario today
    cache = 0
    for name, val in vars(sc).items():
        if name.startswith("_") and name not in _DELTA_ATTRS and val is not None:
            cache += walk(val, seen)
    st["cache_bytes"] = cache
    st["bytes"] = st["delta_bytes"] + st["result_bytes"] + st["pointer_bytes"] + st["cache_bytes"] + st["graph_bytes"]
    st["exact"] = exact
    return st


def scenario_stats(sc, ip, parent_ip, base=None):
    """Exact numbers when the worker has them for the scenario's current
    state, else a sampled estimate now and the exact walk queued. ``base`` is
    (root scenario, its planner) so a branch walk can exclude the root's objects."""
    sig = _signature(sc, ip)
    hit = _EXACT.get(sc.sid)
    if hit is not None and hit[0] == sig:
        return dict(hit[1])
    est = _CACHE.get(sc.sid)
    if est is None or est[0] != sig:
        est = (sig, _measure(sc, ip, parent_ip, exact=False))
        _CACHE[sc.sid] = est
    _enqueue_exact(sc, ip, parent_ip, sig, base)
    return dict(est[1])


def _enqueue_exact(sc, ip, parent_ip, sig, base):
    with _LOCK:
        if any(q[0].sid == sc.sid and q[3] == sig for q in _QUEUE):
            return
        _QUEUE.append((sc, ip, parent_ip, sig, base))
        th = _WORKER["thread"]
        if th is None or not th.is_alive():
            th = threading.Thread(target=_exact_worker, name="memstat-exact", daemon=True)
            _WORKER["thread"] = th
            th.start()


def _exact_worker():
    """One scenario at a time; a result is kept only if the scenario did not
    change while it was being walked (a recompute mutating the result mid-walk
    raises, and the next report simply queues it again)."""
    base_seen = {}            # root sid -> seen set of its exact walk (this pass only)
    while True:
        with _LOCK:
            if not _QUEUE:
                return
            sc, ip, parent_ip, sig, base = _QUEUE.pop(0)
        try:
            if sc.parent is None or base is None:
                seen = set()
                st = _measure(sc, ip, parent_ip, exact=True, seen=seen)
                base_seen[sc.sid] = seen
            else:
                bsc, bip = base
                if bsc.sid not in base_seen:
                    bsig = _signature(bsc, bip)
                    seen = set()
                    bst = _measure(bsc, bip, None, exact=True, seen=seen)
                    if _signature(bsc, bip) == bsig:
                        _EXACT[bsc.sid] = (bsig, bst)
                    base_seen[bsc.sid] = seen
                st = _measure(sc, ip, parent_ip, exact=True, seen=_Layered(base_seen[bsc.sid]))
            if _signature(sc, ip) == sig:
                _EXACT[sc.sid] = (sig, st)
        except Exception:  # noqa: BLE001
            pass


def wait_exact(timeout=None):
    """Tests: block until the worker drained its queue."""
    th = _WORKER["thread"]
    if th is not None:
        th.join(timeout)


def forget(sid=None):
    """Drop cached measurements (a scenario was discarded, or a new generation loaded)."""
    if sid is None:
        _CACHE.clear()
        _EXACT.clear()
    else:
        _CACHE.pop(sid, None)
        _EXACT.pop(sid, None)


# ------------------------------------------------------------------ report

def report(store, scenarios, planners, meta_of):
    """The /api/memory payload. ``meta_of(sc)`` returns the section 36 record
    (status / owner / changes / updated_at) so this module stays free of app.py."""
    t0 = perf_counter()
    live = {sid for sid in scenarios}
    for sid in list(_CACHE):
        if sid not in live:
            _CACHE.pop(sid, None)
    for sid in list(_EXACT):
        if sid not in live:
            _EXACT.pop(sid, None)
    tables = sorted(
        ({"name": n, "rows": t.n, "bytes": t.mem_bytes()} for n, t in store.tables.items()),
        key=lambda r: -r["bytes"],
    )
    store_bytes = sum(r["bytes"] for r in tables)
    rows = []
    base_row = None
    roots = {sc.sid: (sc, planners.get(sc.sid)) for sc in scenarios.values() if sc.parent is None}
    for sc in scenarios.values():
        ip = planners.get(sc.sid)
        pip = planners.get(sc.parent.sid) if sc.parent is not None else None
        st = scenario_stats(sc, ip, pip, roots.get(sc.root().sid) if sc.parent is not None else None)
        m = meta_of(sc)
        row = {
            "sid": sc.sid, "name": sc.name, "parent": sc.parent.sid if sc.parent else None,
            "owner": sc.owner, "is_base": sc.parent is None,
            "status": m.get("status"), "changes": m.get("changes"), "updated_at": m.get("updated_at"),
            "description": m.get("description"),
            **st,
        }
        if row["is_base"]:
            row["bytes"] += store_bytes
            row["store_bytes"] = store_bytes
            base_row = row
        rows.append(row)
    base_bytes = base_row["bytes"] if base_row else store_bytes
    for row in rows:
        row["pct_of_base"] = round(row["bytes"] / base_bytes * 100, 4) if base_bytes else None
    branches = [r for r in rows if not r["is_base"]]
    branch_bytes = sum(r["bytes"] for r in branches)
    rss = process_rss()
    accounted = base_bytes + branch_bytes
    totals = {
        "branches": len(branches),
        "base_bytes": base_bytes,
        "branch_bytes": branch_bytes,
        "accounted_bytes": accounted,
        "other_bytes": max(0, rss - accounted) if rss else None,
        "full_copy_bytes": base_bytes * len(branches),
        "saving_x": round(base_bytes * len(branches) / branch_bytes, 1) if branch_bytes and branches else None,
        "delta_bytes": sum(r["delta_bytes"] for r in branches),
        "result_bytes": sum(r["result_bytes"] for r in branches),
        "pointer_bytes": sum(r["pointer_bytes"] for r in branches),
        "cache_bytes": sum(r["cache_bytes"] for r in branches),
        "graph_bytes": sum(r["graph_bytes"] for r in branches),
        "delta_cells": sum(r["delta_cells"] for r in branches),
        "own_nodes": sum(r["own_nodes"] for r in branches),
        "exact": all(r["exact"] for r in rows),
        "pending": sum(1 for r in rows if not r["exact"]),
    }
    return {
        "measured_at": datetime.now().isoformat(timespec="seconds"),
        "ms": round((perf_counter() - t0) * 1000, 2),
        "process": {"rss_bytes": rss, "pid": os.getpid(),
                    "python": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"},
        "base": {
            "sid": base_row["sid"] if base_row else None,
            "store_bytes": store_bytes,
            "tables": tables,
            "result_bytes": base_row["result_bytes"] if base_row else 0,
            "pointer_bytes": base_row["pointer_bytes"] if base_row else 0,
            "cache_bytes": base_row["cache_bytes"] if base_row else 0,
            "graph_bytes": base_row["graph_bytes"] if base_row else 0,
            "nodes": base_row["total_nodes"] if base_row else 0,
            "bytes": base_bytes,
        },
        "scenarios": rows,
        "totals": totals,
    }
