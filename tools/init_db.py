# -*- coding: utf-8 -*-
"""Create the database, the application user and the fixed tables (persist,
dbfs, dbstore). Idempotent. Usage: python tools/init_db.py"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import dbconn  # noqa: E402

for _ in range(60):
    try:
        dbconn.raw_connect(None, user="root", password=dbconn.ROOT_PASSWORD).close()
        break
    except Exception:  # noqa: BLE001
        time.sleep(1)
dbconn.create_database()
import dbfs  # noqa: E402
import dbstore  # noqa: E402
import persist  # noqa: E402

persist.init()
with dbconn.db() as c:
    dbfs._ensure(c)
    dbstore._ensure(c)
    n = len(dbconn.query(c, "SHOW TABLES"))
print("database", dbconn.DATABASE, "ready;", n, "tables")
