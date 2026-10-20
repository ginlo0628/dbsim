# -*- coding: utf-8 -*-
"""Excel-style chart shapes for table worksheets (CONTRACTS.md §68).

Pure functions, no FastAPI / app imports. ``app.py`` only wires them:

* ``_norm_ws``      stores ``normalize_chart(ws)`` as the worksheet's ``chart``
                    block (§68.1, defaults filled, legacy group_by/measure/agg
                    fallback, ``None`` for ``viz == "table"``).
* ``worksheet_run`` calls ``build_chart(cols, rows, cfg, viz)`` on the whole
                    filtered row set and returns the result as ``chart`` (§68.2);
                    ``legacy_series(chart)`` reproduces the old ``series`` field
                    so existing tiles keep working.

Aggregation semantics are those of ``app._reduce_values``: count/distinct
ignore ``None``; the numeric aggs skip anything ``float()`` rejects; sum/avg are
rounded to 6 decimals; ``first`` is the first value seen in row order.

Resolved ambiguities (documented here so the integrator can see them):
* ``series_by`` + several measures: only ``measures[0]`` is plotted (long format
  wins); wide format needs ``series_by`` empty.
* ``sort == "label"`` with ``top_n``: the ``top_n`` largest categories are kept
  and then shown in label order (Excel's "top N, alphabetical").
* waterfall defaults to ``sort == "label"`` (``normalize_chart`` knows the viz).
* Time-like category sets (every label matches ``YYYY-MM``) are label-sorted
  ascending and only capped at 200 (the earliest 200 are kept).
* ``cumulative`` is applied before ``percent`` when both are set.
* Without a ``category`` column the whole row set is one category labelled by
  the first series name (the measure col, as the legacy tile did) or
  ``default_label`` when there is no measure either.
"""

import re

VIZ_TYPES = ("table", "kpi", "bar", "barh", "line", "area", "pie", "donut",
             "scatter", "bubble", "combo", "waterfall", "funnel", "treemap",
             "histogram", "radar", "gauge", "heatmap", "sparkline")
AGGS = ("sum", "count", "avg", "max", "min", "distinct", "first")
STACKED = ("none", "stack", "percent")
MAX_CATEGORIES = 200
MAX_SERIES = 12
MAX_POINTS = 2000
LEGACY_MAX = 30

_TIME_RE = re.compile(r"^\d{4}-\d{2}")
_DEFAULTS = {"category": None, "series_by": None, "measures": [],
             "x": None, "y": None, "size": None,
             "bins": 10, "top_n": 30, "sort": "value", "stacked": "none",
             "cumulative": False, "target": None, "secondary": [], "line_series": []}


# ----------------------------------------------------------------- helpers

def normalize_viz(v):
    """Unknown viz values fall back to ``table``."""
    return v if v in VIZ_TYPES else "table"


def _str_or_none(v):
    if v is None or isinstance(v, bool):
        return None
    s = str(v).strip()
    return s or None


def _clamp_int(v, lo, hi, default):
    try:
        n = int(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _str_list(v):
    if not isinstance(v, (list, tuple)):
        return []
    return [str(x) for x in v if isinstance(x, (str, int, float)) and str(x)]


def _to_float(v):
    if isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _num(v):
    """Numeric view of a reduced cell (None / strings count as 0)."""
    f = _to_float(v)
    return f if f is not None else 0.0


def _reduce(vals, agg):
    """Same semantics as ``app._reduce_values`` plus ``first``."""
    if agg == "count":
        return sum(1 for v in vals if v is not None)
    if agg == "distinct":
        return len({v for v in vals if v is not None})
    if agg == "first":
        return vals[0] if vals else None
    nums = [f for f in (_to_float(v) for v in vals) if f is not None]
    if agg == "avg":
        return round(sum(nums) / len(nums), 6) if nums else 0.0
    if agg == "max":
        return max(nums) if nums else 0.0
    if agg == "min":
        return min(nums) if nums else 0.0
    return round(sum(nums), 6)


def _norm_measures(ms):
    out = []
    if not isinstance(ms, (list, tuple)):
        return out
    for m in ms:
        if not isinstance(m, dict):
            continue
        col = _str_or_none(m.get("col"))
        agg = m.get("agg") if m.get("agg") in AGGS else "sum"
        if col is None and agg != "count":     # a col-less measure can only count rows
            continue
        out.append({"col": col, "agg": agg, "as": _str_or_none(m.get("as"))})
    return out


def _series_names(measures):
    """Wide-format names: ``as`` or the column; collisions get ``agg(col)``."""
    names = []
    for m in measures:
        name = m["as"] or m["col"] or "count"
        if name in names:
            name = "%s(%s)" % (m["agg"], m["col"] or "*")
        while name in names:
            name += "_"
        names.append(name)
    return names


def _is_time_like(labels):
    return bool(labels) and all(_TIME_RE.match(l) for l in labels)


def _fmt_num(f):
    return str(int(f)) if float(f).is_integer() else str(round(f, 6))


# ------------------------------------------------------------ normalise

def normalize_chart(ws):
    """§68.1 ``chart`` block with defaults filled; ``None`` for a table viz.

    Bad enum values are coerced to defaults, never raised. When ``chart`` is
    absent the legacy ``group_by`` / ``measure`` / ``agg`` fields are used.
    """
    ws = ws or {}
    viz = normalize_viz(ws.get("viz", "table"))
    if viz == "table":
        return None
    ch = ws.get("chart")
    if not isinstance(ch, dict):
        ch = {"category": ws.get("group_by")}
        if _str_or_none(ws.get("measure")):
            ch["measures"] = [{"col": ws.get("measure"), "agg": ws.get("agg") or "sum"}]
    sort = ch.get("sort")
    if sort not in ("value", "label"):
        sort = "label" if viz == "waterfall" else "value"
    stacked = ch.get("stacked") if ch.get("stacked") in STACKED else "none"
    target = _to_float(ch.get("target"))
    return {"category": _str_or_none(ch.get("category")),
            "series_by": _str_or_none(ch.get("series_by")),
            "measures": _norm_measures(ch.get("measures")),
            "x": _str_or_none(ch.get("x")), "y": _str_or_none(ch.get("y")),
            "size": _str_or_none(ch.get("size")),
            "bins": _clamp_int(ch.get("bins"), 1, MAX_CATEGORIES, 10),
            "top_n": _clamp_int(ch.get("top_n"), 1, MAX_CATEGORIES, 30),
            "sort": sort, "stacked": stacked,
            "cumulative": bool(ch.get("cumulative")), "target": target,
            "secondary": _str_list(ch.get("secondary")),
            "line_series": _str_list(ch.get("line_series"))}


# ----------------------------------------------------------------- build

def build_chart(cols, rows, cfg, viz, *, default_label="total"):
    """§68.2 output over the whole filtered row set (``cols`` / ``rows``).

    Always returns type, categories, series, total, target, truncated; adds
    points / bins / steps / tree / matrix for the viz that needs them.
    """
    cfg = {**_DEFAULTS, **(cfg or {})}
    cfg["measures"] = _norm_measures(cfg["measures"])
    viz = normalize_viz(viz)
    if viz in ("scatter", "bubble"):
        return _scatter(cols, rows, cfg, viz)
    if viz == "histogram":
        return _histogram(cols, rows, cfg)

    cats, names, values, present, truncated = _aggregate(cols, rows, cfg, default_label)
    if cfg["cumulative"]:
        for n in names:
            run = 0.0
            for c in cats:
                run = round(run + _num(values[c][n]), 6)
                values[c][n] = run
    if cfg["stacked"] == "percent":
        for c in cats:
            tot = sum(_num(values[c][n]) for n in names)
            for n in names:
                values[c][n] = round(_num(values[c][n]) * 100 / tot, 6) if tot else 0.0

    series = [{"name": n, "values": [values[c][n] for c in cats],
               "axis": "secondary" if n in cfg["secondary"] else "primary",
               "kind": _kind(viz, n, cfg)} for n in names]
    total = round(sum(_num(v) for v in series[0]["values"]), 6) if series else None
    out = {"type": viz, "categories": cats, "series": series, "total": total,
           "target": cfg["target"], "truncated": truncated}

    if viz == "waterfall" and series:
        steps, run = [], 0.0
        for c, v in zip(cats, series[0]["values"]):
            d = _num(v)
            steps.append({"label": c, "delta": d, "start": run, "end": round(run + d, 6)})
            run = steps[-1]["end"]
        out["steps"] = steps
    elif viz == "treemap":
        out["tree"] = _tree(cats, names, values, present, bool(cfg["series_by"]))
    elif viz == "heatmap":
        out["matrix"] = {"rows": cats, "cols": names,
                         "values": [[values[c][n] if (c, n) in present else None
                                     for n in names] for c in cats]}
    return out


def _kind(viz, name, cfg):
    if viz == "combo":
        return "line" if name in cfg["line_series"] else "bar"
    if viz == "area":
        return "area"
    if viz in ("line", "sparkline", "radar"):
        return "line"
    return "bar"


def _aggregate(cols, rows, cfg, default_label):
    """Bucket rows per (category[, series]) and reduce.

    Returns (categories, series names, values[cat][name], present cells,
    truncated). Long format when ``series_by`` is set (first measure only),
    wide format otherwise (one series per measure, ``count`` when none).
    """
    measures = cfg["measures"] or [{"col": None, "agg": "count", "as": None}]
    ci = cols.index(cfg["category"]) if cfg["category"] in cols else None
    si = cols.index(cfg["series_by"]) if cfg["series_by"] in cols else None
    long_fmt = si is not None
    if long_fmt:
        measures = measures[:1]
        names = None                                  # discovered from the data
    else:
        names = _series_names(measures)
    idx = [cols.index(m["col"]) if m["col"] in cols else None for m in measures]

    def cell(r, k):
        if measures[k]["col"] is None:
            return 1                                  # row count
        return r[idx[k]] if idx[k] is not None else None

    buckets = {}                                      # cat -> name -> [raw values]
    for r in rows:
        cat = str(r[ci]) if ci is not None else None
        d = buckets.setdefault(cat, {})
        if long_fmt:
            d.setdefault(str(r[si]), []).append(cell(r, 0))
        else:
            for k, n in enumerate(names):
                d.setdefault(n, []).append(cell(r, k))

    truncated = False
    if long_fmt:
        agg = {None: measures[0]["agg"]}
        seen = {}
        for d in buckets.values():
            for n, vals in d.items():
                seen[n] = seen.get(n, 0.0) + _num(_reduce(vals, agg[None]))
        names = sorted(seen, key=lambda n: (-seen[n], n))
        if len(names) > MAX_SERIES:
            names, truncated = names[:MAX_SERIES], True
        aggs = {n: measures[0]["agg"] for n in names}
    else:
        if len(names) > MAX_SERIES:
            names, measures, truncated = names[:MAX_SERIES], measures[:MAX_SERIES], True
        aggs = {n: m["agg"] for n, m in zip(names, measures)}

    values, present = {}, set()
    for cat, d in buckets.items():
        values[cat] = {}
        for n in names:
            if n in d:
                present.add((cat, n))
            values[cat][n] = _reduce(d.get(n, []), aggs[n])

    if ci is None:                                    # one category for the whole set
        label = default_label if (long_fmt or not cfg["measures"]) else names[0]
        if None in values:
            values[label] = values.pop(None)
            present = {(label, n) for (_, n) in present}
        cats = [label] if label in values else []
        return cats, names, values, present, truncated

    cats = list(values)
    tot = {c: sum(_num(values[c][n]) for n in names) for c in cats}
    if _is_time_like(cats):
        cats.sort()
        cap = MAX_CATEGORIES
    else:
        cats.sort(key=lambda c: (-tot[c], c))
        cap = min(cfg["top_n"], MAX_CATEGORIES)
    if len(cats) > cap:
        cats, truncated = cats[:cap], True
    if cfg["sort"] == "label" and not _is_time_like(cats):
        cats.sort()
    return cats, names, values, present, truncated


def _tree(cats, names, values, present, has_parent):
    """Leaves are the categories; with ``series_by`` each series value is a
    parent node (value = sum of its leaves) and only present cells are leaves."""
    if not has_parent:
        return [{"name": c, "parent": None, "value": _num(values[c][names[0]])}
                for c in cats] if names else []
    tree = [{"name": n, "parent": None,
             "value": round(sum(_num(values[c][n]) for c in cats), 6)} for n in names]
    for n in names:
        tree.extend({"name": c, "parent": n, "value": _num(values[c][n])}
                    for c in cats if (c, n) in present)
    return tree


def _scatter(cols, rows, cfg, viz):
    xi = cols.index(cfg["x"]) if cfg["x"] in cols else None
    yi = cols.index(cfg["y"]) if cfg["y"] in cols else None
    zi = cols.index(cfg["size"]) if cfg["size"] in cols else None
    li = cols.index(cfg["category"]) if cfg["category"] in cols else None
    pts, truncated = [], False
    if xi is not None and yi is not None:
        for r in rows:
            x, y = _to_float(r[xi]), _to_float(r[yi])
            if x is None or y is None:
                continue
            if len(pts) >= MAX_POINTS:
                truncated = True
                break
            pts.append({"x": x, "y": y,
                        "size": _to_float(r[zi]) if zi is not None else None,
                        "label": str(r[li]) if li is not None else None})
    return {"type": viz, "categories": [], "series": [], "points": pts,
            "total": None, "target": cfg["target"], "truncated": truncated}


def _histogram(cols, rows, cfg):
    m = cfg["measures"][0] if cfg["measures"] else None
    vi = cols.index(m["col"]) if m and m["col"] in cols else None
    vals = [f for f in (_to_float(r[vi]) for r in rows) if f is not None] \
        if vi is not None else []
    bins = []
    if vals:
        lo, hi = min(vals), max(vals)
        n = 1 if lo == hi else cfg["bins"]
        width = (hi - lo) / n if n else 0.0
        counts = [0] * n
        for v in vals:
            k = int((v - lo) / width) if width else 0
            counts[min(k, n - 1)] += 1
        for k in range(n):
            a = round(lo + k * width, 6)
            b = round(hi if k == n - 1 else lo + (k + 1) * width, 6)
            bins.append({"from": a, "to": b, "count": counts[k]})
    cats = ["%s – %s" % (_fmt_num(b["from"]), _fmt_num(b["to"])) for b in bins]
    series = [{"name": "count", "values": [b["count"] for b in bins],
               "axis": "primary", "kind": "bar"}]
    return {"type": "histogram", "categories": cats, "series": series, "bins": bins,
            "total": sum(b["count"] for b in bins), "target": cfg["target"],
            "truncated": False}


# ---------------------------------------------------------------- legacy

def legacy_series(chart):
    """The pre-§68 ``series`` field: first series as [{label, value}], value
    desc (label asc for time-like labels), at most 30 entries."""
    if not chart or not chart.get("series"):
        return []
    cats = chart.get("categories") or []
    items = [{"label": c, "value": v}
             for c, v in zip(cats, chart["series"][0]["values"])]
    if _is_time_like(cats):
        items.sort(key=lambda s: s["label"])
    else:
        items.sort(key=lambda s: -_num(s["value"]))
    return items[:LEGACY_MAX]
