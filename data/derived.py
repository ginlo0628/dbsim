"""Derived tables (CONTRACTS.md section 67): the fourth registry layer.

A derived table is a saved query over input / control / calculated tables (or
other derived tables): source + joins + filter, then either a column selection
or a group_by with aggregates. It is never part of the SCHEMA: no what-if edit
can touch it and the incremental planner ignores it; it only exists when read.

This module holds everything that does not need FastAPI or the live engine:

  * the definition file data/derived.json (atomic write) and the per-table
    snapshot files data/derived/<id>.json used by refresh="manual"
  * validation and normalisation of a definition
  * the dependency DAG (cycle / depth checks, topological order, dependents)
  * the pure materialisation step ``shape_rows`` and the publish row mapping

app.py wires these to ``_fetch`` (rows + joins + filter), the scenarios and the
planner.
"""
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import dbfs

ROOT = Path(__file__).resolve().parent
# DB edition: definitions and snapshots are documents in MariaDB (dbfs.files)
DERIVED_FILE = dbfs.DbPath("derived.json")
DERIVED_DIR = dbfs.DbPath("derived")

ID_RE = re.compile(r"^dv_[a-z0-9_]{1,40}$")
AGGS = ("sum", "count", "avg", "max", "min", "distinct", "first")
REFRESH = ("auto", "manual")
MAX_DEPTH = 10
SOURCE_ZH, SOURCE_EN = "衍生表", "Derived table"

REG = {"ready": False, "derived": {}}      # id -> normalised definition
SNAP = {}                                  # id -> snapshot blob (manual tables)
_state = {}                                # "unreadable": text when the file could not be parsed


class DerivedError(ValueError):
    """A contract error: ``key`` is the i18n key, ``kw`` its format arguments."""

    def __init__(self, key, status=400, **kw):
        super().__init__(key)
        self.key, self.status, self.kw = key, status, kw


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _str(v):
    return str(v) if v is not None else ""


# ----------------------------------------------------------------- registry

def reset():
    """Forget everything in memory (tests; the next access re-reads the files)."""
    REG["ready"] = False
    REG["derived"] = {}
    SNAP.clear()
    _state.clear()


def ensure_loaded():
    """Read data/derived.json the first time anybody asks. Entries that fail
    the contract (bad id, cycle) are dropped rather than taking the server down."""
    if REG["ready"]:
        return
    REG["ready"] = True
    REG["derived"] = {}
    if not DERIVED_FILE.exists():
        return
    try:
        blob = json.loads(DERIVED_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        _state["unreadable"] = str(e)
        return
    for raw in blob.get("derived", []) if isinstance(blob, dict) else []:
        if not isinstance(raw, dict) or not isinstance(raw.get("id"), str):
            continue
        if not ID_RE.match(raw["id"]):
            continue
        REG["derived"][raw["id"]] = _normalise_stored(raw)
    for did in list(REG["derived"]):
        try:
            check_dag(REG["derived"][did])
        except DerivedError:
            del REG["derived"][did]


def all_defs():
    ensure_loaded()
    return list(REG["derived"].values())


def get(did):
    ensure_loaded()
    return REG["derived"].get(did)


def is_derived(name):
    ensure_loaded()
    return name in REG["derived"]


def put(d):
    ensure_loaded()
    REG["derived"][d["id"]] = d


def remove(did):
    ensure_loaded()
    return REG["derived"].pop(did, None)


def save():
    """Atomic write (temp file + os.replace), same pattern as workbooks.json.
    An unreadable file is moved aside first so nobody's work is lost."""
    ensure_loaded()
    blob = {"saved_at": _now(), "derived": list(REG["derived"].values())}
    DERIVED_FILE.parent.mkdir(parents=True, exist_ok=True)
    if _state.get("unreadable") and DERIVED_FILE.exists():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        dbfs.replace(DERIVED_FILE, DERIVED_FILE.with_name(f"{DERIVED_FILE.name}.bad-{stamp}"))
        _state.pop("unreadable", None)
    tmp = DERIVED_FILE.with_name(DERIVED_FILE.name + ".tmp")
    tmp.write_text(json.dumps(blob, ensure_ascii=False, indent=1), encoding="utf-8")
    dbfs.replace(tmp, DERIVED_FILE)
    return {"saved": len(blob["derived"]), "path": str(DERIVED_FILE), "saved_at": blob["saved_at"]}


# ---------------------------------------------------------------- snapshots

def snapshot_path(did):
    return DERIVED_DIR / f"{did}.json"


def load_snapshot(did):
    s = SNAP.get(did)
    if s is not None:
        return s
    p = snapshot_path(did)
    if not p.exists():
        return None
    try:
        s = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(s, dict) or not isinstance(s.get("cols"), list) or not isinstance(s.get("rows"), list):
        return None
    SNAP[did] = s
    return s


def save_snapshot(did, blob):
    DERIVED_DIR.mkdir(parents=True, exist_ok=True)
    p = snapshot_path(did)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(blob, ensure_ascii=False), encoding="utf-8")
    dbfs.replace(tmp, p)
    SNAP[did] = blob
    return blob


def delete_snapshot(did):
    SNAP.pop(did, None)
    p = snapshot_path(did)
    if p.exists():
        try:
            p.unlink()
        except OSError:
            pass


# -------------------------------------------------------------- definitions

def slug_id(name, taken=()):
    base = re.sub(r"[^a-z0-9]+", "_", _str(name).lower()).strip("_")[:36]
    if not base:
        # a name with no ASCII (Chinese, say) still gets a stable, telling id
        import zlib
        base = "t%06x" % (zlib.crc32(_str(name).encode("utf-8")) & 0xFFFFFF)
    did, n = f"dv_{base}", 2
    while did in taken:
        did = f"dv_{base[:33]}_{n}"
        n += 1
    return did


def norm_query(q):
    q = q if isinstance(q, dict) else {}
    flt = q.get("filter") if isinstance(q.get("filter"), dict) else {}
    cols = []
    for c in q.get("columns") or ():
        if isinstance(c, str) and c:
            cols.append({"col": c, "as": None})
        elif isinstance(c, dict) and c.get("col"):
            cols.append({"col": str(c["col"]), "as": str(c["as"]) if c.get("as") else None})
    aggs = []
    for a in q.get("aggregates") or ():
        if not isinstance(a, dict):
            continue
        agg = a.get("agg") if a.get("agg") in AGGS else "sum"
        col = str(a["col"]) if a.get("col") else None
        if col is None and agg != "count":
            continue
        aggs.append({"col": col, "agg": agg, "as": str(a["as"]) if a.get("as") else None})
    return {
        "source": _str(q.get("source")).strip(),
        "joins": [j for j in (q.get("joins") or ()) if isinstance(j, dict) and j.get("table")],
        "filter": {"q": _str(flt.get("q")),
                   "where": [c for c in (flt.get("where") or []) if isinstance(c, dict)]},
        "columns": cols,
        "group_by": [g for g in (q.get("group_by") or []) if isinstance(g, str) and g],
        "aggregates": aggs,
    }


def norm_publish(p):
    if not isinstance(p, dict) or not p.get("table"):
        return None
    m = p.get("map") if isinstance(p.get("map"), dict) else {}
    return {"table": str(p["table"]), "mode": "replace",
            "map": {str(k): str(v) for k, v in m.items() if k and v}}


def _normalise_stored(raw):
    """Lenient shape for a record read from disk."""
    now = _now()
    return {
        "id": raw["id"],
        "name": _str(raw.get("name")) or raw["id"],
        "description": _str(raw.get("description")),
        "owner": _str(raw.get("owner")),
        "created_at": raw.get("created_at") or now,
        "updated_at": raw.get("updated_at") or now,
        "version": int(raw.get("version") or 1),
        "query": norm_query(raw.get("query")),
        "key": _str(raw.get("key")),
        "visible": bool(raw.get("visible", True)),
        "refresh": raw.get("refresh") if raw.get("refresh") in REFRESH else "auto",
        "publish": norm_publish(raw.get("publish")),
    }


def tables_of(d):
    """Every table name a definition reads: source first, then join tables."""
    q = d["query"]
    out = [q["source"]] if q["source"] else []
    for j in q["joins"]:
        t = str(j["table"])
        if t not in out:
            out.append(t)
    return out


def build_definition(body, *, is_table, is_publish_dest, old=None, did=None, owner="", now=None):
    """Validate + normalise a create (old=None) or update (old=existing) body.

    is_table(name)         -> registry table exists (any layer)
    is_publish_dest(name)  -> input-layer table that is not a decision table
    Raises DerivedError with the contract's i18n keys.
    """
    body = body if isinstance(body, dict) else {}
    now = now or _now()
    ensure_loaded()
    name = _str(body.get("name")).strip()
    if not name:
        raise DerivedError("derived.name_required")
    if old is None:
        did = _str(did or body.get("id")).strip() or slug_id(name, REG["derived"])
        if not ID_RE.match(did):
            raise DerivedError("derived.bad_id", id=did)
        if did in REG["derived"]:
            raise DerivedError("derived.exists", status=409, id=did)
    else:
        did = old["id"]
    query = norm_query(body.get("query") if "query" in body else (old or {}).get("query"))
    if not query["source"]:
        raise DerivedError("derived.unknown_source", table="")
    for t in tables_of(query_holder(did, query)):
        if t == did:
            raise DerivedError("derived.cycle", path=f"{did} -> {did}")
        if not (is_table(t) or t in REG["derived"]):
            raise DerivedError("derived.unknown_source", table=t)
    publish = norm_publish(body.get("publish")) if "publish" in body else (old or {}).get("publish")
    if publish and not is_publish_dest(publish["table"]):
        raise DerivedError("derived.publish_dest_invalid", table=publish["table"])
    refresh = body.get("refresh") if body.get("refresh") in REFRESH else (old["refresh"] if old else "auto")
    d = {
        "id": did,
        "name": name,
        "description": _str(body.get("description")) if "description" in body else (old or {}).get("description", ""),
        "owner": (old or {}).get("owner") or owner,
        "created_at": old["created_at"] if old else now,
        "updated_at": now,
        "version": (old["version"] + 1) if old else 1,
        "query": query,
        "key": _str(body.get("key")) if "key" in body else (old or {}).get("key", ""),
        "visible": bool(body.get("visible")) if "visible" in body else (old["visible"] if old else True),
        "refresh": refresh,
        "publish": publish,
    }
    check_dag(d)
    return d


def query_holder(did, query):
    return {"id": did, "query": query}


# ---------------------------------------------------------------------- DAG

def _derived_deps(d, defs):
    return [t for t in tables_of(d) if t in defs]


def check_dag(d):
    """Validate the whole registry with ``d`` inserted: no cycle, every chain at
    most MAX_DEPTH levels. Raises derived.cycle / derived.depth."""
    ensure_loaded()
    defs = dict(REG["derived"])
    defs[d["id"]] = d
    memo = {}

    def depth(did, path):
        if did in memo:
            return memo[did]
        if did in path:
            cyc = path[path.index(did):] + [did]
            raise DerivedError("derived.cycle", path=" -> ".join(cyc))
        dd = defs.get(did)
        if dd is None:
            return 0
        sub = [depth(t, path + [did]) for t in _derived_deps(dd, defs)]
        memo[did] = 1 + (max(sub) if sub else 0)
        return memo[did]

    for did in defs:
        if depth(did, []) > MAX_DEPTH:
            raise DerivedError("derived.depth", max=MAX_DEPTH)


def dependents(did):
    """Derived tables that read ``did`` directly (source or join)."""
    ensure_loaded()
    return sorted(x["id"] for x in REG["derived"].values()
                  if x["id"] != did and did in tables_of(x))


def closure(did):
    """``did`` and every derived table it depends on, transitively, dependencies first."""
    ensure_loaded()
    out, seen = [], set()

    def walk(x):
        if x in seen:
            return
        seen.add(x)
        dd = REG["derived"].get(x)
        if dd is None:
            return
        for t in _derived_deps(dd, REG["derived"]):
            walk(t)
        out.append(dd)

    walk(did)
    return out


def topo_order():
    """Every definition, dependencies before dependents."""
    ensure_loaded()
    out, seen = [], set()
    for did in sorted(REG["derived"]):
        for dd in closure(did):
            if dd["id"] not in seen:
                seen.add(dd["id"])
                out.append(dd)
    return out


def base_tables(did):
    """Non-derived tables read anywhere in the closure of ``did``."""
    ensure_loaded()
    out = []
    for dd in closure(did):
        for t in tables_of(dd):
            if t not in REG["derived"] and t not in out:
                out.append(t)
    return out


# -------------------------------------------------------- materialisation

_AGG = {
    "sum": lambda vs: round(sum(vs), 6),
    "count": len,
    "avg": lambda vs: round(sum(vs) / len(vs), 6) if vs else 0.0,
    "max": lambda vs: max(vs) if vs else 0.0,
    "min": lambda vs: min(vs) if vs else 0.0,
}


def reduce_values(vals, agg):
    """Same semantics as app._reduce_values (worksheet crosstab): count and
    distinct ignore None, the numeric aggregates ignore non-numbers; ``first``
    is the first value in row order."""
    if agg == "count":
        return sum(1 for v in vals if v is not None)
    if agg == "distinct":
        return len({v for v in vals if v is not None})
    if agg == "first":
        return vals[0] if vals else None
    nums = []
    for v in vals:
        try:
            nums.append(float(v))
        except (TypeError, ValueError):
            pass
    return _AGG.get(agg, _AGG["sum"])(nums)


def agg_name(a):
    return a["as"] or (f"{a['agg']}_{a['col']}" if a["col"] else "count")


def output_columns_hint(query, source_cols):
    """The output columns that follow from the definition alone. Without
    columns / group_by the real output also carries the join columns, but the
    first columns are always the source's, which is all ``default_key`` needs."""
    rename = {c["col"]: (c["as"] or c["col"]) for c in query["columns"]}
    if query["group_by"]:
        cols = [rename.get(g, g) for g in query["group_by"]] + [agg_name(a) for a in query["aggregates"]]
    elif query["columns"]:
        cols = [c["as"] or c["col"] for c in query["columns"]]
    else:
        cols = list(source_cols or [])
    return cols if "id" in cols else ["id"] + cols


def default_key(d, cols):
    """The definition's key when the output has it, else the first non-id column."""
    if d.get("key") and d["key"] in cols:
        return d["key"]
    for c in cols:
        if c != "id":
            return c
    return "id"


def shape_rows(cols, rows, query):
    """The pure half of materialisation: (cols, rows) of the fetched source
    (joins and filter already applied) -> (out_cols, out_rows, synth_id).

    group_by non-empty: one row per distinct combination, output = group_by
    columns (renamed through ``columns``) + one column per aggregate.
    Otherwise ``columns`` selects / renames; empty keeps everything.
    An output without an ``id`` column gets one prepended (row number as text)
    and synth_id is True.
    """
    cols = list(cols)
    gb = query.get("group_by") or []
    rename = {c["col"]: (c["as"] or c["col"]) for c in query.get("columns") or []}
    if gb:
        for g in gb:
            if g not in cols:
                raise DerivedError("derived.no_column", col=g)
        aggs = query.get("aggregates") or []
        for a in aggs:
            if a["col"] is not None and a["col"] not in cols:
                raise DerivedError("derived.no_column", col=a["col"])
        gi = [cols.index(g) for g in gb]
        ai = [cols.index(a["col"]) if a["col"] is not None else None for a in aggs]
        out_cols = [rename.get(g, g) for g in gb] + [agg_name(a) for a in aggs]
        buckets = {}
        for r in rows:
            buckets.setdefault(tuple(r[i] for i in gi), []).append(r)
        out_rows = []
        for key, grp in buckets.items():
            vals = list(key)
            for a, i in zip(aggs, ai):
                vals.append(len(grp) if i is None else reduce_values([rr[i] for rr in grp], a["agg"]))
            out_rows.append(vals)
    else:
        sel = query.get("columns") or []
        if sel:
            for c in sel:
                if c["col"] not in cols:
                    raise DerivedError("derived.no_column", col=c["col"])
            idx = [cols.index(c["col"]) for c in sel]
            out_cols = [c["as"] or c["col"] for c in sel]
            out_rows = [[r[i] for i in idx] for r in rows]
        else:
            out_cols, out_rows = cols, [list(r) for r in rows]
    synth = "id" not in out_cols
    if synth:
        out_cols = ["id"] + list(out_cols)
        out_rows = [[str(n)] + r for n, r in enumerate(out_rows)]
    return list(out_cols), out_rows, synth


def page_rows(cols, rows, q="", sort="", desc=False, offset=0, limit=50):
    """q / sort / paging over a materialised (cols, rows) list, with the same
    rules as the input-table browser."""
    if q:
        needle = q.strip().lower()
        rows = [r for r in rows if any(needle in str(v).lower() for v in r if v is not None)]
    else:
        rows = list(rows)
    if sort in cols:
        k = cols.index(sort)
        rows.sort(key=lambda r: (r[k] is None, r[k] if isinstance(r[k], (int, float)) else str(r[k])),
                  reverse=bool(desc))
    total = len(rows)
    return rows[offset:offset + limit], total


def publish_rows(did, out_cols, out_rows, synth_id, dest_cols, mapping):
    """Row dicts for the destination table. ``mapping`` is {dest col: source
    col}; a destination column not in the map takes the same-named output
    column; a destination ``id`` with no real source gets "<id>:<n>"."""
    src_idx = {}
    for dc in dest_cols:
        src = mapping.get(dc)
        if src is None and dc in out_cols and not (dc == "id" and synth_id):
            src = dc
        if src is None:
            continue
        if src not in out_cols:
            raise DerivedError("derived.no_column", col=src)
        src_idx[dc] = out_cols.index(src)
    need_id = "id" in dest_cols and "id" not in src_idx
    out = []
    for n, r in enumerate(out_rows):
        row = {dc: r[i] for dc, i in src_idx.items()}
        if need_id:
            row["id"] = f"{did}:{n}"
        out.append(row)
    return out


def meta_of(d, key):
    """The registry-shaped meta of a derived table (section 67.6)."""
    return {"layer": "derived", "zh": d["name"], "en": d["name"],
            "desc": d["description"], "desc_en": d["description"],
            "key": key, "editable": False, "persisted": d["refresh"] == "manual",
            "source": SOURCE_ZH, "source_en": SOURCE_EN,
            "visible": d["visible"], "refresh": d["refresh"], "publish": d["publish"],
            "spec": None, "note": None, "note_en": None, "whatif_columns": None}


# -------------------------------------------------------------- lineage (§67.8)

_JOIN_TYPES = ("left", "inner")
_JOIN_MODES = ("first", "expand", "aggregate")


def _join_defaults(j):
    """The §49 defaults app._norm_joins applies, mirrored here so the lineage
    of a definition can be read without the live engine."""
    table = str(j["table"])
    aggs = []
    for a in j.get("aggregates") or ():
        if not isinstance(a, dict):
            continue
        agg = a.get("agg") if a.get("agg") in AGGS else "sum"
        col = str(a["col"]) if a.get("col") else None
        if col is None and agg != "count":
            continue
        aggs.append({"col": col, "agg": agg, "as": str(a["as"]) if a.get("as") else None})
    prefix = j.get("prefix")
    return {"table": table,
            "on": [[str(p[0]), str(p[1])] for p in (j.get("on") or ())
                   if isinstance(p, (list, tuple)) and len(p) == 2 and p[0] and p[1]],
            "type": j.get("type") if j.get("type") in _JOIN_TYPES else "left",
            "mode": j.get("mode") if j.get("mode") in _JOIN_MODES else "first",
            "columns": [c for c in (j.get("columns") or []) if isinstance(c, str)],
            "aggregates": aggs,
            "prefix": str(prefix) if prefix is not None else f"{table}."}


def column_lineage(query, cols_of):
    """Where every output column of one definition comes from, one step up.

    ``cols_of(table)`` returns the column names of a source / join table (for a
    derived table: the columns this function reports for it). The result::

        source    the source table
        joins     [{table, type, mode, prefix, on:[{left, right, left_from}], columns:[out names]}]
        filter    {q, where:[{col, op, value, from}]}
        group_by  [{col, from}]
        columns   [{col, from:{table, col}|None, via:[tag...]}]

    ``from`` names the column in the immediate upstream table (``col`` None for
    a row count); ``via`` lists what happened on the way, in order:
    ``join``, ``agg:<agg>``, ``group``, ``rename``, ``count``, ``synthetic``
    (an ``id`` the materialisation adds). An untouched source column has ``[]``.
    """
    q = norm_query(query)
    src = q["source"]
    fetched = []                                   # [(name, origin{table, col, via[]})]
    names = set()
    for c in cols_of(src):
        fetched.append((c, {"table": src, "col": c, "via": []}))
        names.add(c)
    joins = []
    for j in (_join_defaults(x) for x in q["joins"]):
        rcols = list(cols_of(j["table"]))
        pair_rights = {r for _, r in j["on"]}
        origin_of = dict(fetched)
        on = [{"left": left, "right": right,
               "left_from": ({"table": origin_of[left]["table"], "col": origin_of[left]["col"]}
                             if left in origin_of else None)} for left, right in j["on"]]
        out = []
        if j["mode"] == "aggregate":
            for a in j["aggregates"]:
                n = j["prefix"] + agg_name(a)
                if n in names:
                    continue
                via = ["join", "count"] if a["col"] is None else ["join", "agg:" + a["agg"]]
                fetched.append((n, {"table": j["table"], "col": a["col"], "via": via}))
                names.add(n)
                out.append(n)
        else:
            take = j["columns"] or [c for c in rcols if c not in pair_rights and c != "id"]
            for c in take:
                n = j["prefix"] + c
                if n in names:
                    continue
                fetched.append((n, {"table": j["table"], "col": c, "via": ["join"]}))
                names.add(n)
                out.append(n)
        joins.append({"table": j["table"], "type": j["type"], "mode": j["mode"],
                      "prefix": j["prefix"], "on": on, "columns": out})
    origin_of = dict(fetched)

    def ref(name):
        o = origin_of.get(name)
        return ({"table": o["table"], "col": o["col"]}, list(o["via"])) if o else (None, [])

    def entry(out_name, name, *tags):
        frm, via = ref(name)
        return {"col": out_name, "from": frm, "via": via + list(tags)}

    columns = []
    gb = q["group_by"]
    rename = {c["col"]: (c["as"] or c["col"]) for c in q["columns"]}
    if gb:
        for g in gb:
            out_name = rename.get(g, g)
            columns.append(entry(out_name, g, "group", *(["rename"] if out_name != g else [])))
        for a in q["aggregates"]:
            if a["col"] is None:
                columns.append({"col": agg_name(a), "from": {"table": src, "col": None}, "via": ["count"]})
            else:
                columns.append(entry(agg_name(a), a["col"], "agg:" + a["agg"]))
    elif q["columns"]:
        for c in q["columns"]:
            out_name = c["as"] or c["col"]
            columns.append(entry(out_name, c["col"], *(["rename"] if out_name != c["col"] else [])))
    else:
        columns = [entry(n, n) for n, _ in fetched]
    if "id" not in {c["col"] for c in columns}:
        columns.insert(0, {"col": "id", "from": None, "via": ["synthetic"]})

    where = []
    for w in q["filter"]["where"]:
        frm, _via = ref(str(w.get("col") or ""))
        where.append({"col": w.get("col"), "op": w.get("op"), "value": w.get("value"), "from": frm})
    return {"source": src, "joins": joins,
            "filter": {"q": q["filter"]["q"], "where": where},
            "group_by": [{"col": g, "from": ref(g)[0]} for g in gb],
            "columns": columns}


def trace_column(root, col, lineage):
    """Follow one column of ``root`` upstream through ``lineage`` ({derived id:
    column_lineage(...)}) until a non-derived table (or a generated column):
    [{node, col, via}] from the root down; the last step has no ``via`` when it
    is a real table column."""
    chain = []
    node = root
    while True:
        step = {"node": node, "col": col}
        rows = lineage.get(node)
        if rows is None:                           # a base table: the end
            chain.append(step)
            return chain
        rec = next((c for c in rows["columns"] if c["col"] == col), None)
        if rec is None:                            # unknown column (the definition changed)
            chain.append(step)
            return chain
        step["via"] = rec["via"]
        chain.append(step)
        if rec["from"] is None or len(chain) > MAX_DEPTH + 2:
            return chain
        node, col = rec["from"]["table"], rec["from"]["col"]
        if col is None:                            # a row count: stop at the counted table
            chain.append({"node": node, "col": None})
            return chain
