# -*- coding: utf-8 -*-
"""Create the database, the application user and the tables. Idempotent.
Usage: python tools/init_db.py [--reset]   (--reset drops the tables first)"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dbsim import admin, config, db  # noqa: E402
from dbsim.scenario import ensure_base  # noqa: E402

admin.wait_for_server(60)
admin.create_database()
with db.conn() as c:
    if "--reset" in sys.argv:
        admin.drop_tables(c)
    admin.create_tables(c)
    ensure_base(c)
    print("db", config.DB_NAME, "ready;", "tables:", len(admin.counts(c)))
