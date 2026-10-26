# -*- coding: utf-8 -*-
"""Stage a data set for a master refresh (CONTRACTS.md section 73) from the
command line, without the web server: imports a registered data set / preset
(or a folder) exactly the way /api/load does, then writes the rows into the
stage_<Table> tables of the configured MariaDB database.

  .venv\\Scripts\\python.exe tools\\stage_from_folder.py sample0723
  .venv\\Scripts\\python.exe tools\\stage_from_folder.py C:/exports/2026-10-26 --tables IndependentDemand,ScheduledReceipt
  .venv\\Scripts\\python.exe tools\\stage_from_folder.py small --batch weekly --clear

Afterwards press "Apply as new version" on /app/admin/refresh, or call
POST /api/admin/refresh/apply with an admin token. Set DBSIM_DB_NAME to aim
at another database (the tests use dbsim_test).
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from time import perf_counter

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DELTASIM_AUTOLOAD", "0")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", help="a registered data set / preset name, or a folder of exports")
    ap.add_argument("--tables", default="", help="comma-separated input tables (default: every input table)")
    ap.add_argument("--batch", default="", help="label written into stage_<Table>._batch")
    ap.add_argument("--clear", action="store_true", help="empty the staging tables first")
    args = ap.parse_args()

    import master
    from data.datasets import DATASETS, refresh as refresh_datasets
    from data.synth import PRESETS
    import app as appmod

    t0 = perf_counter()
    src = args.source
    if src not in PRESETS and src not in DATASETS:
        folder = Path(src)
        if not folder.is_dir():
            sys.exit(f"unknown data set and not a folder: {src}")
        # an unregistered folder: register it for this process only
        DATASETS[src] = {"path": str(folder), "label": folder.name, "today": None}
        refresh_datasets()
    tables = appmod._input_tables()
    want = set(t for t in args.tables.split(",") if t) or set(tables)
    unknown = want - set(tables)
    if unknown:
        sys.exit(f"not input tables: {', '.join(sorted(unknown))}")
    if args.clear:
        print(f"cleared {master.clear_stage(sorted(want))} staging tables")
    store, _gen = appmod._import_store(src)
    written = master.stage_from_store(store, want, args.batch or f"{src} cli")
    for name, n in written.items():
        print(f"  {name:28s} {n:>8,} rows")
    print(f"staged {sum(written.values()):,} rows in {len(written)} tables ({perf_counter() - t0:.1f}s) "
          f"into {master.STAGE_PREFIX}* of database {os.environ.get('DBSIM_DB_NAME', 'dbsim')}")


if __name__ == "__main__":
    main()
