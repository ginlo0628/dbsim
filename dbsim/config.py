"""Settings: everything comes from the environment (``.env`` next to the
project root is read once; it is git-ignored and holds the DB credentials)."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    p = ROOT / ".env"
    if not p.is_file():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


_load_dotenv()

DB_HOST = os.environ.get("DBSIM_DB_HOST", "127.0.0.1")
DB_PORT = int(os.environ.get("DBSIM_DB_PORT", "3307"))
DB_NAME = os.environ.get("DBSIM_DB_NAME", "dbsim")
DB_USER = os.environ.get("DBSIM_DB_USER", "dbsim")
DB_PASSWORD = os.environ.get("DBSIM_DB_PASSWORD", "")
DB_ROOT_PASSWORD = os.environ.get("DBSIM_DB_ROOT_PASSWORD", "")
# the planning date; the synthetic presets are generated around 2026-10-08
TODAY = os.environ.get("DBSIM_TODAY", "2026-10-08")
PORT = int(os.environ.get("DBSIM_PORT", "8030"))
