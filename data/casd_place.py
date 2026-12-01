"""CASD placement (CONTRACTS.md section 83).

Which stage / BOP segment of the SCM Planning BOM carries the CASD of a
planning group. A group may keep its CASD on one segment (RW), on another
(RDL), or on several at once. The setting is a maintenance and display rule:
the engine does not read it, so changing it replans nothing. A CASD quantity
is still a role=ceiling ForecastDetail row on the node it is typed on.

One document, one entry per data set, because the stage codes and the groups
come from the data that is loaded:

    {"sets": {<data set>: {"by": "family" | "tm6" | "technology" | "product_group" | null,
                           "default": [code, ...],
                           "rules": {<group id>: [code, ...]}}}}
"""
import json
from datetime import datetime, timezone

import dbfs

PLACEMENT_FILE = dbfs.DbPath("casd_placement.json")
GROUP_BYS = ("family", "tm6", "technology", "product_group")
MAX_CODES = 12
MAX_CODE_LEN = 40

_state = {"ready": False, "sets": {}}


def _codes(raw):
    """A list of stage codes: trimmed, unique (case-insensitive), order kept."""
    out, seen = [], set()
    for c in raw if isinstance(raw, (list, tuple)) else []:
        c = str(c or "").strip()
        if not c or len(c) > MAX_CODE_LEN or c.lower() in seen:
            continue
        seen.add(c.lower())
        out.append(c)
    return out[:MAX_CODES]


def normalise(raw):
    raw = raw if isinstance(raw, dict) else {}
    by = raw.get("by")
    rules = {}
    for g, codes in (raw.get("rules") or {}).items() if isinstance(raw.get("rules"), dict) else ():
        g = str(g or "").strip()
        if g and isinstance(codes, (list, tuple)):
            rules[g] = _codes(codes)     # an empty list is a rule too: "this group keeps no CASD"
    return {"by": by if by in GROUP_BYS else None, "default": _codes(raw.get("default")), "rules": rules}


def _load():
    if _state["ready"]:
        return
    _state["ready"] = True
    _state["sets"] = {}
    if not PLACEMENT_FILE.exists():
        return
    try:
        blob = json.loads(PLACEMENT_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    sets = blob.get("sets") if isinstance(blob, dict) else None
    for name, raw in (sets or {}).items():
        _state["sets"][str(name)] = normalise(raw)


def get(dataset):
    """The setting of one data set (an empty one when nothing was saved)."""
    _load()
    return _state["sets"].get(str(dataset or "")) or normalise(None)


def put(dataset, raw):
    """Replace the setting of one data set and write the document (atomic)."""
    _load()
    cfg = normalise(raw)
    _state["sets"][str(dataset or "")] = cfg
    blob = {"saved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00"), "sets": _state["sets"]}
    PLACEMENT_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = PLACEMENT_FILE.with_name(PLACEMENT_FILE.name + ".tmp")
    tmp.write_text(json.dumps(blob, ensure_ascii=False, indent=1), encoding="utf-8")
    dbfs.replace(tmp, PLACEMENT_FILE)
    return cfg


def reset():
    """Forget what was read (tests point PLACEMENT_FILE somewhere else)."""
    _state["ready"] = False
    _state["sets"] = {}
