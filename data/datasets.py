"""Registry of real data sets: folders of Maestro worksheet exports.

The synthetic presets live in ``data.synth.PRESETS`` and are pinned by the
golden tests, so real data is registered separately and never appears in
``PRESETS``. ``DATASETS`` maps a name -> {"path", "label", "today"}.

Sources, later entries win:
  1. ``data/datasets.local.json`` (git-ignored; machine-specific paths), or the
     file named by ``DELTASIM_DATASETS_FILE``;
  2. ``DELTASIM_DATASETS`` = ``name=path[;name=path...]``.

``today`` is the planning date the data set should be planned at (the
export's data date). The engine's TODAY is still a process-wide constant
(``DELTASIM_TODAY``); ``today_for()`` tells the caller what it ought to be so
the mismatch can be shown, not silently planned through.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

_log = logging.getLogger("deltasim.datasets")
ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FILE = ROOT / "data" / "datasets.local.json"


def _from_file(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        blob = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        _log.warning("datasets file %s unreadable: %s", path, e)
        return {}
    out = {}
    for name, spec in (blob.items() if isinstance(blob, dict) else ()):
        if isinstance(spec, str):
            spec = {"path": spec}
        if not isinstance(spec, dict) or not spec.get("path"):
            continue
        out[str(name)] = {"path": str(spec["path"]), "label": str(spec.get("label") or name),
                          "label_zh": str(spec.get("label_zh") or spec.get("label") or name),
                          "today": spec.get("today"),
                          # section 69.11: how IndependentDemand quantities are read
                          "demand": str(spec.get("demand") or "open"),
                          # section 69.8: TM32 x BOP folder(s) merged on top of the export
                          "tm32": [str(x) for x in (spec.get("tm32") if isinstance(spec.get("tm32"), list)
                                                   else [spec.get("tm32")]) if x]}
    return out


def _from_env() -> dict:
    raw = os.environ.get("DELTASIM_DATASETS", "")
    out = {}
    for item in filter(None, (s.strip() for s in raw.split(";"))):
        if "=" not in item:
            continue
        name, path = item.split("=", 1)
        out[name.strip()] = {"path": path.strip(), "label": name.strip(), "today": None, "tm32": [],
                             "demand": "open"}
    return out


def load_registry() -> dict:
    file = Path(os.environ.get("DELTASIM_DATASETS_FILE") or DEFAULT_FILE)
    reg = {}
    reg.update(_from_file(file))
    reg.update(_from_env())
    for name, spec in reg.items():
        if not Path(spec["path"]).is_dir():
            _log.warning("dataset %s: folder missing: %s", name, spec["path"])
    return reg


DATASETS = load_registry()


def refresh() -> dict:
    DATASETS.clear()
    DATASETS.update(load_registry())
    return DATASETS


def demand_rule(name) -> str:
    """Section 69.11: ``open`` (default) or ``booked_future``."""
    return str((DATASETS.get(name) or {}).get("demand") or "open")


def tm32_folders(name) -> list:
    """Section 69.8: TM32 x BOP folders merged on top of the data set."""
    spec = DATASETS.get(name) or {}
    return list(spec.get("tm32") or [])


def today_for(name) -> str | None:
    spec = DATASETS.get(name)
    return (spec or {}).get("today")


def labels(lang: str | None = "en") -> dict:
    """{name: label} in ``lang`` ("zh" -> label_zh, anything else -> label).
    Labels are user-facing text, so they follow the request language like
    every other payload."""
    key = "label_zh" if (lang or "").lower().startswith("zh") else "label"
    return {n: s.get(key) or s["label"] for n, s in DATASETS.items()}
