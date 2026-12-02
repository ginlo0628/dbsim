# -*- coding: utf-8 -*-
"""Every MariaDB table this system uses: what it is for and its DDL
(CONTRACTS.md §86).

There are two databases: the main one (``dbconn.DATABASE``) and the user-table
one next to it (``dbconn.app_database()``). A table is either *fixed* -- its
DDL is a constant in the module that owns it and it is created the first time
that module runs -- or *generated*: its columns follow the data (the snapshot
tables of the loaded generation, stage_ / hist_ of the master refresh, the
user tables, the ref_ copies).

``catalog()`` reads information_schema and SHOW CREATE TABLE, so the DDL it
returns is what the database really has; a fixed table that does not exist yet
falls back to the constant in the code. The purpose text of a fixed table and
of every family lives here; a snapshot table takes its text from the registry
and a user table from its own meta row. tests/test_dbschema.py fails when a
module defines a fixed table that has no purpose here, so a table cannot be
added without saying what it is for.

Nothing here writes, and no row of any table is read except the bookkeeping
that names the tables (store_tables, settings, _tables, _refs).
"""
from __future__ import annotations

import json
import re

import pymysql

import dbconn
from i18n import label as L

MAIN, APP = "main", "app"

_AUTO = L("Created by the program the first time it is needed (CREATE TABLE IF NOT EXISTS); "
          "tools/init_db.py creates it too.",
          "程式第一次用到時自己建（CREATE TABLE IF NOT EXISTS）；tools/init_db.py 也會建。")
_AUTO_FIRST = L("Created by the program the first time the feature is used (CREATE TABLE IF NOT EXISTS).",
                "第一次用到這個功能時程式自己建（CREATE TABLE IF NOT EXISTS）。")

# display order: per database the fixed families first, then the generated ones; a "generated"
# family has a naming rule and a template instead of one fixed DDL
GROUPS = [
    {"key": "gen", "db": MAIN, "module": "persist.py", "generated": False,
     "label": L("Generations, scenarios and logs", "世代、情境與紀錄"),
     "desc": L("Which data set is loaded, the scenarios of each generation, the replayable event log, "
               "the audit trail and the system's own settings.",
               "載入了哪個資料集、每個世代有哪些情境、可重播的事件紀錄、稽核紀錄，以及系統自己的設定。"),
     "created": _AUTO},
    {"key": "docs", "db": MAIN, "module": "dbfs.py", "generated": False,
     "label": L("JSON documents", "JSON 文件"),
     "desc": L("What the file edition kept as JSON files, one document per row.",
               "原本存成 JSON 檔的東西，一份文件一列。"),
     "created": _AUTO},
    {"key": "store", "db": MAIN, "module": "dbstore.py", "generated": False,
     "label": L("Snapshot bookkeeping", "快照的登記"),
     "desc": L("What makes the snapshot tables readable: their columns, the facts of each generation, "
               "and every scenario's delta as plain rows.",
               "讓快照表讀得回來的登記：欄位對照、每個世代的附帶資訊，以及每個情境的差異鏡像。"),
     "created": _AUTO},
    {"key": "plan", "db": MAIN, "module": "dbplan.py", "generated": False,
     "label": L("Plan result history", "計畫結果的歷史"),
     "desc": L("What the planner computed, one run per recompute. Rows are only added, never changed, "
               "so the tables are a history.",
               "引擎算出來的結果，每次重算寫一個 run。只增不改，所以整組表就是歷史。"),
     "created": _AUTO_FIRST},
    {"key": "master", "db": MAIN, "module": "master.py", "generated": False,
     "label": L("Master-data refresh", "主資料更新的版本"),
     "desc": L("The versions of the base data, what each version changed, and how long history is kept.",
               "基礎資料的版本、每一版改了什麼，以及歷史保留多久。"),
     "created": _AUTO_FIRST},
    {"key": "snapshot", "db": MAIN, "module": "dbstore.py · save_store", "generated": True,
     "name_rule": "<Table>",
     "label": L("Base data snapshot", "基礎資料快照表"),
     "desc": L("The base data of the current generation: one physical table per Store table, one row per "
               "row. idx is the row order, _types keeps one letter per cell for its original type. "
               "The column types follow the data (all integers BIGINT, all numbers DOUBLE, anything else "
               "TEXT), so the DDL can differ after another data set is loaded.",
               "目前世代的基礎資料：一張 Store 表一張實體表、一列對一列。idx 是列序，_types 每格一個字母記原本的型別。"
               "欄位型別由資料決定（全整數 BIGINT、全數字 DOUBLE、其他 TEXT），所以換資料集後 DDL 可能不同。"),
     "created": L("Dropped and created again every time a data set is loaded (dbstore.save_store). "
                  "Not something to create by hand: load the data set instead.",
                  "每次載入資料集都 DROP 再 CREATE（dbstore.save_store）。不用手動建，載入資料集就會有。"),
     "template": "CREATE TABLE `<Table>` (\n  idx INT NOT NULL PRIMARY KEY,\n  `_types` VARCHAR(2048) NOT NULL,\n"
                 "  `<column>` BIGINT | DOUBLE | TEXT NULL   -- one per column of the table\n) ENGINE=InnoDB;"},
    {"key": "stage", "db": MAIN, "module": "master.py · ensure_stage", "generated": True,
     "name_rule": "stage_<Table>",
     "label": L("Staging tables", "暫存表 stage_"),
     "desc": L("Where an outside job puts new master data, one table per input table. Same column names "
               "as the schema, all TEXT; _batch is a free label, _row the insert order. Applying a refresh "
               "reads these.",
               "外部工作把新的主資料放進來的地方，一張輸入表一張。欄名跟 schema 一樣、全部 TEXT；"
               "_batch 是自訂標籤、_row 是寫入順序。套用更新時讀這些表。"),
     "created": L("Created from the Refresh tab of the admin console (master.ensure_stage); a column the "
                  "schema gained later is added with ALTER TABLE.",
                  "在 admin 的「資料更新」分頁建立（master.ensure_stage）；schema 之後多出來的欄位用 ALTER TABLE 補上。"),
     "template": "CREATE TABLE `stage_<Table>` (\n  `_row` INT AUTO_INCREMENT PRIMARY KEY,\n  `_batch` VARCHAR(64) NULL,\n"
                 "  `<column>` TEXT NULL   -- one per column of the schema table\n) ENGINE=InnoDB;"},
    {"key": "hist", "db": MAIN, "module": "master.py · dump_history", "generated": True,
     "name_rule": "hist_<Table>",
     "label": L("History tables", "歷史表 hist_"),
     "desc": L("The content a base table had before a refresh changed it, tagged with the version that "
               "content belonged to. Same columns as the snapshot table.",
               "基礎資料表在某次更新之前的內容，標上那份內容屬於哪一版。欄位跟快照表一樣。"),
     "created": L("Created by the first refresh that touches the table (master.dump_history).",
                  "第一次有更新動到那張表時建（master.dump_history）。"),
     "template": "CREATE TABLE `hist_<Table>` (\n  load_id INT NOT NULL,\n  ver INT NOT NULL,\n  idx INT NOT NULL,\n"
                 "  `_types` VARCHAR(2048) NOT NULL,\n  `<column>` <type of the snapshot column> NULL,\n"
                 "  PRIMARY KEY (load_id, ver, idx)\n) ENGINE=InnoDB;"},
    {"key": "ut_meta", "db": APP, "module": "usertables.py", "generated": False,
     "label": L("User-table bookkeeping", "自建表的登記與寫入紀錄"),
     "desc": L("The definitions of the user tables, every write batch with the rows it touched, and the "
               "register of the ref_ copies.",
               "自建表的定義、每一次寫入批次與它動到的列，以及 ref_ 複本的登記。"),
     "created": _AUTO_FIRST},
    {"key": "usertable", "db": APP, "module": "usertables.py · create_table", "generated": True,
     "name_rule": "<name>",
     "label": L("User tables", "自建表"),
     "desc": L("Tables a user (or Claude through the DbSim MCP) created, outside the planning engine. "
               "Each has _id (surrogate key), _updated_at and _updated_by; the declared business key is "
               "the UNIQUE index uk_key.",
               "使用者（或透過 DbSim MCP 的 Claude）建的資料表，在規劃引擎之外。"
               "每張都有 _id（代理主鍵）、_updated_at、_updated_by；宣告的 business key 是 UNIQUE 索引 uk_key。"),
     "created": L("Created when someone creates the table (usertables.create_table); changed with ALTER TABLE.",
                  "有人建表時建（usertables.create_table）；之後改欄位用 ALTER TABLE。"),
     "template": "CREATE TABLE `<name>` (\n  `_id` BIGINT AUTO_INCREMENT PRIMARY KEY,\n"
                 "  `<column>` VARCHAR(255) | TEXT | BIGINT | DOUBLE | DATE | CHAR(7) | TINYINT(1) | DATETIME NULL,\n"
                 "  `_updated_at` VARCHAR(32) NULL,\n  `_updated_by` VARCHAR(64) NULL,\n"
                 "  UNIQUE KEY `uk_key` (<business key columns>)\n"
                 ") ENGINE=InnoDB CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"},
    {"key": "ref", "db": APP, "module": "usertables.py · ensure_refs", "generated": True,
     "name_rule": "ref_<Table>",
     "label": L("Reference copies ref_", "參照複本 ref_"),
     "desc": L("The base-scenario (s0) rows of a DbSim table, copied here so SQL worksheets can read them "
               "with the read-only account. Copied again only when the SQL mentions the table and the data "
               "changed. Safe to drop: the next use rebuilds it.",
               "DbSim 表在基礎情境 s0 的列，複製到這裡讓 SQL 工作表用唯讀帳號讀。"
               "SQL 提到那張表而且資料變了才重新複製。可以整張刪掉，下次用到會重建。"),
     "created": L("Created the first time an SQL worksheet mentions ref_<Table> (usertables.ensure_refs); "
                  "the column types follow the data and up to six columns get an index.",
                  "SQL 工作表第一次提到 ref_<表> 時建（usertables.ensure_refs）；欄位型別由資料決定，最多六欄加索引。"),
     "template": "CREATE TABLE `ref_<Table>` (\n  `<column>` BIGINT | DOUBLE | VARCHAR(255) | MEDIUMTEXT NULL,\n"
                 "  KEY `ix_<column>` (`<column>`)   -- the key column and the usual join columns\n"
                 ") ENGINE=InnoDB CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"},
    {"key": "other", "db": None, "module": "", "generated": False,
     "label": L("Not in the catalogue", "沒有登記的表"),
     "desc": L("Tables found in the database that no module of this system creates.",
               "資料庫裡有、但這套系統沒有任何模組會建的表。"),
     "created": L("Unknown.", "不明。")},
]

# fixed tables in display order (a referenced table before the ones that point at it)
FIXED = {
    # ---- main database
    "loads": ("gen", L(
        "Load generations: one row each time a data set is loaded (id, data set, time, who). "
        "The load_id of every other table points here.",
        "載入世代：每載入一次資料集多一列（id、資料集名稱、時間、誰載入）。其他表的 load_id 都指到這裡。")),
    "scenarios": ("gen", L(
        "The scenarios of each generation: name, owner, parent scenario, status "
        "(active / committed / discarded / archived), number of changes, and which master-data version "
        "it reads (base_ver).",
        "每個世代的情境清單：名稱、擁有者、父情境、狀態（active／committed／discarded／archived）、"
        "改了幾筆、讀的是哪一版主資料（base_ver）。")),
    "events": ("gen", L(
        "The replayable event log: every branch, change, commit and discard (payload is JSON). After a "
        "restart the scenarios are rebuilt from this table; it is the only source of what a scenario holds.",
        "可重播的事件紀錄：每一次分支、改值、提交、放棄（payload 是 JSON）。"
        "重啟後照這張表把情境重建回來，是情境內容的唯一來源。")),
    "audit": ("gen", L(
        "Audit trail: who did what and when (sign-in, load, settings, accounts). The Audit tab reads it.",
        "稽核紀錄：誰在什麼時候做了什麼（登入、載入、改設定、建帳號）。admin 的「稽核」分頁讀這張。")),
    "settings": ("gen", L(
        "The system's own key/value settings. last_load_id decides which generation a restart restores; "
        "scenario_limit is the cap on scenarios.",
        "系統自己的 key/value 設定。last_load_id 決定重啟時還原哪個世代；scenario_limit 是情境數量上限。")),
    "files": ("docs", L(
        "Replaces the JSON files: one document per row, name is the file name and body its content. Holds "
        "the accounts (users.json), workbook and dashboard definitions (workbooks.json), saved control "
        "tables (control*.json), derived-table definitions and snapshots (derived.json, derived/...), the "
        "CASD placement (casd_placement.json) and the sign-in signing key (.secret). It contains password "
        "hashes and that key: treat an export of this table as confidential.",
        "取代原本的 JSON 檔：一份文件一列，name 是檔名、body 是內容。放帳號（users.json）、"
        "工作簿與 dashboard 定義（workbooks.json）、控制表存檔（control*.json）、"
        "衍生表定義與快照（derived.json、derived/…）、CASD 擺放設定（casd_placement.json）、"
        "登入簽章用的金鑰（.secret）。裡面有密碼雜湊和那把金鑰，匯出這張表要當機密處理。")),
    "store_tables": ("store", L(
        "The columns of the snapshot tables: per generation, table and column, the original column name "
        "(col), the name in the database (db_col: a name that only differs by case gets a trailing "
        "underscore), the type and the order. Restoring a generation maps the names back with it.",
        "快照表的欄位對照：每個世代、每張表、每一欄的原始欄名（col）、資料庫裡的欄名"
        "（db_col：只差大小寫的欄名後面加底線）、型別與順序。還原世代時靠它把欄名對回去。")),
    "store_meta": ("store", L(
        "Facts of each generation's snapshot (key/value): when it was saved, the data set, the row count "
        "of every table, the control-table format and the generation parameters. A generation with rows "
        "here is one that can be restored.",
        "每個世代快照的附帶資訊（key/value）：存檔時間、資料集名稱、各表列數、控制表格式版本、產生參數。"
        "這張表有資料的世代，才是「有快照可以還原」的世代。")),
    "scenario_delta": ("store", L(
        "A mirror of each scenario's difference from the base data: changed cells, added rows, deleted "
        "rows, rewritten after every event. It only exists so the delta can be read with SQL; replay uses "
        "events. A scenario above 50,000 cells is not mirrored.",
        "每個情境相對於基礎資料的差異鏡像：改的格、加的列、刪的列，每次事件後重寫。"
        "只是方便用 SQL 查；重播用的是 events。超過 50,000 格的情境不鏡像。")),
    "plan_run": ("plan", L(
        "One row per recompute: generation, scenario, mode (full / incremental / resettle / branch / "
        "restore), what triggered it, how many nodes were recomputed, how long it took, the summary KPIs "
        "and the status (writing / done).",
        "每次重算一列：哪個世代、哪個情境、模式（full／incremental／resettle／branch／restore）、"
        "被什麼觸發、重算了幾個節點、花多久、摘要指標、狀態（writing／done）。")),
    "plan_node": ("plan", L(
        "Per run and node: late days, number of events and planned receipts, planned quantity, unmet "
        "quantity and exceptions.",
        "某次重算裡每個節點的結果摘要：延遲天數、事件數、計畫單數、計畫量、未滿足量、例外。")),
    "plan_order": ("plan", L(
        "Per run and node, every planned receipt: receipt date, release date, need date, quantity, late days.",
        "某次重算裡每個節點的每一張計畫收料：收料日、開立日、需求日、數量、延遲天數。")),
    "plan_event": ("plan", L(
        "Per run and node, every supply or demand event: date, kind, quantity and what it refers to.",
        "某次重算裡每個節點的每一筆供給／需求事件：日期、種類、數量、對應的來源。")),
    "master_version": ("master", L(
        "The versions of the base data in the current generation: version 0 is the load itself, every "
        "applied refresh adds one (time, who, note, cells changed, rows added and deleted, duration).",
        "目前世代的主資料版本：第 0 版是載入本身，每套用一次更新加一版"
        "（時間、誰、備註、改了幾格、加刪幾列、花多久）。")),
    "master_change": ("master", L(
        "What a version changed: cell by cell (old / new) and row by row (added / deleted, the whole row "
        "as JSON). A scenario that has not updated is pinned to the old values through it.",
        "某一版改了什麼：逐格（舊值／新值）與逐列（新增／刪除，整列 JSON）。還沒更新的情境靠它釘住舊值。")),
    "master_retention": ("master", L(
        "Per table: how a refresh is applied (replace / upsert) and how many versions and days of history "
        "to keep. The purge after every refresh follows it.",
        "每張表的更新方式（replace／upsert），以及歷史保留幾版、幾天。每次更新後照它清理。")),
    # ---- user-table database
    "_tables": ("ut_meta", L(
        "The definitions of the user tables: one row per table, body is JSON (label, description, columns "
        "and types, business key, who may edit, owner).",
        "自建表的定義：一張表一列，body 是 JSON（顯示名稱、說明、欄位與型別、business key、誰可以改、擁有者）。")),
    "_batches": ("ut_meta", L(
        "Every write batch on a user table: table, kind, who, when, note, rows inserted / updated / "
        "deleted, and whether it undoes another batch.",
        "自建表的每一次寫入批次：哪張表、種類、誰、時間、備註、新增／更新／刪除幾列、是不是在復原別的批次。")),
    "_changes": ("ut_meta", L(
        "Every row a batch touched, before and after (whole row as JSON). Undo works from it.",
        "每個批次動到的每一列：改之前與改之後的整列（JSON）。復原靠它。")),
    "_refs": ("ut_meta", L(
        "The register of the ref_ copies: source table, data stamp, rows, columns, when it was last "
        "copied and how long that took. A copy is skipped while the stamp is unchanged.",
        "ref_ 複本的登記：來源表、資料指紋（stamp）、列數、欄位、上次複製的時間與耗時。指紋沒變就不重新複製。")),
}
_GROUP = {g["key"]: g for g in GROUPS}
_CREATE_RE = re.compile(r"CREATE TABLE IF NOT EXISTS\s+`?(\w+)`?", re.I)
_ALTER_RE = re.compile(r"ALTER TABLE\s+`?(\w+)`?", re.I)
_AUTOINC_RE = re.compile(r"\s+AUTO_INCREMENT=\d+")


def _q(name):
    return "`" + str(name).replace("`", "``") + "`"


def _tidy(stmt):
    """A DDL constant as the modules write it -> first line flush left, the body indented by two."""
    lines = [ln.rstrip() for ln in stmt.strip().splitlines()]
    out = [lines[0]]
    for ln in lines[1:]:
        s = ln.strip()
        out.append(s if s.startswith(")") else "  " + s)
    return "\n".join(out)


def code_ddl():
    """{lower table name: (database role, DDL)} of every fixed table, from the
    constants of the modules that own them (an ALTER the module runs after the
    CREATE is appended, so the text builds the table as the code leaves it)."""
    import dbfs
    import dbplan
    import dbstore
    import master
    import persist
    import usertables

    out = {}
    for role, stmts in ((MAIN, persist.SCHEMA), (MAIN, [dbfs._DDL]), (MAIN, dbstore._DDL),
                        (MAIN, dbplan._DDL), (MAIN, master._DDL), (APP, usertables._META_DDL)):
        for s in stmts:
            m = _CREATE_RE.match(s.strip())
            if m:
                out[m.group(1).lower()] = (role, _tidy(s) + ";")
                continue
            m = _ALTER_RE.match(s.strip())
            if m and m.group(1).lower() in out:
                role0, ddl = out[m.group(1).lower()]
                out[m.group(1).lower()] = (role0, ddl + "\n" + _tidy(s) + ";")
    return out


def setup_sql():
    """The statements tools/init_db.py runs as root, with the passwords left as
    placeholders (they live in .env and never leave the server)."""
    d, a, u, ro = dbconn.DATABASE, dbconn.app_database(), dbconn.USER, dbconn.RO_USER

    def build(c1, c2, c3, c4):
        lines = [f"-- {c1}",
                 f"CREATE DATABASE IF NOT EXISTS {_q(d)} CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;",
                 f"CREATE DATABASE IF NOT EXISTS {_q(a)} CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;",
                 "", f"-- {c2}"]
        for host in ("127.0.0.1", "localhost"):
            lines += [f"CREATE USER IF NOT EXISTS '{u}'@'{host}' IDENTIFIED BY '<DBSIM_DB_PASSWORD>';",
                      f"GRANT ALL PRIVILEGES ON {_q(d)}.* TO '{u}'@'{host}';",
                      f"GRANT ALL PRIVILEGES ON {_q(a)}.* TO '{u}'@'{host}';"]
        lines += ["", f"-- {c3}"]
        for host in ("127.0.0.1", "localhost"):
            lines += [f"CREATE USER IF NOT EXISTS '{ro}'@'{host}' IDENTIFIED BY '<DBSIM_DB_RO_PASSWORD>';",
                      f"GRANT SELECT ON {_q(a)}.* TO '{ro}'@'{host}';"]
        lines += ["FLUSH PRIVILEGES;", "", f"-- {c4}"]
        return "\n".join(lines)

    return L(build("1. the two databases",
                   "2. the application account (its password is DBSIM_DB_PASSWORD in .env)",
                   "3. the read-only account of SQL worksheets (DBSIM_DB_RO_PASSWORD; when .env does not set it, "
                   "tools/init_db.py derives one from the application password)",
                   "4. the tables: paste the DDL below, or start the server and let it create them"),
             build("1. 兩個資料庫",
                   "2. 應用程式帳號（密碼是 .env 的 DBSIM_DB_PASSWORD）",
                   "3. SQL 工作表用的唯讀帳號（DBSIM_DB_RO_PASSWORD；.env 沒設時 tools/init_db.py 會用應用程式密碼推導一組）",
                   "4. 資料表：貼下面的 DDL，或直接啟動程式讓它自己建"))


def _live_ddl(c, phys, canon):
    r = dbconn.one(c, f"SHOW CREATE TABLE {_q(phys)}")
    ddl = r.get("Create Table") or [v for k, v in r.items() if k != "Table"][0]
    ddl = _AUTOINC_RE.sub("", ddl)
    head = "CREATE TABLE " + _q(phys)
    if canon != phys and ddl.startswith(head):       # a Windows server folds table names to lower case
        ddl = "CREATE TABLE " + _q(canon) + ddl[len(head):]
    return ddl + ";"


def _registry():
    from data.registry import LAYERS, TABLES

    return {n.lower(): (n, t) for n, t in TABLES.items()}, LAYERS


def _base_label(canon, reg):
    hit = reg.get(canon.lower())
    return (hit[1]["en"], hit[1]["zh"]) if hit else (canon, canon)


def _classify_main(low, snap, reg, layers, cur_load):
    """(group, canonical name, purpose, note) of a physical table of the main database."""
    if low in FIXED and _GROUP[FIXED[low][0]]["db"] == MAIN:
        return FIXED[low][0], low, FIXED[low][1], None
    for prefix, group in (("stage_", "stage"), ("hist_", "hist")):
        if low.startswith(prefix):
            base = low[len(prefix):]
            canon = (snap.get(base) or {}).get("name") or (reg.get(base) or (base,))[0]
            en, zh = _base_label(canon, reg)
            if group == "stage":
                p = L(f"Staging table of {canon} ({en}): an outside job fills it, applying a refresh reads it.",
                      f"{canon}（{zh}）的暫存表：外部工作把新資料放進來，套用更新時讀它。")
            else:
                p = L(f"What {canon} ({en}) held before each refresh, by version.",
                      f"{canon}（{zh}）在每次更新之前的內容，依版本保存。")
            return group, prefix + canon, p, None
    s = snap.get(low)
    hit = reg.get(low)
    if s is None and hit is None:
        return "other", low, L(
            "No module of this system creates a table with this name. Find out who made it before dropping it.",
            "這套系統沒有任何模組會建這個名字的表。刪之前先確認是誰建的。"), None
    canon = s["name"] if s else hit[0]
    if hit:
        t = hit[1]
        lay = layers.get(t["layer"], {})
        p = L(f"{t['en']}: {t['desc_en'].rstrip('. ')}. {lay.get('en', t['layer'])} layer.",
              f"{t['zh']}：{t['desc'].rstrip('。 ')}。{lay.get('zh', t['layer'])}。")
    else:
        p = L("A table that came with the loaded data set; the registry has no description for it.",
              "跟著載入的資料集進來的表，registry 沒有它的說明。")
    note = None
    if s is None:
        note = L("Not listed in store_tables: a snapshot table whose bookkeeping is gone.",
                 "store_tables 裡沒有它：快照表還在，但登記已經不在了。")
    elif cur_load is not None and cur_load not in s["loads"]:
        note = L(f"Left over from generation {max(s['loads'])}; the current generation ({cur_load}) does not have it.",
                 f"是第 {max(s['loads'])} 個世代留下來的；目前的世代（{cur_load}）沒有這張表。")
    return "snapshot", canon, p, note


def _classify_app(low, ut, refs, reg):
    """The same for a physical table of the user-table database."""
    if low in FIXED and _GROUP[FIXED[low][0]]["db"] == APP:
        return FIXED[low][0], low, FIXED[low][1], None
    if low.startswith("ref_"):
        r = refs.get(low)
        if r is None:
            if low.endswith(("__new", "__old")):
                return "ref", low, L("A copy in the middle of being rebuilt; it disappears when the swap finishes.",
                                     "重建到一半的複本，換表完成後就會消失。"), None
            return "ref", low, L("A ref_ copy that is not in the _refs register.",
                                 "不在 _refs 登記裡的 ref_ 複本。"), None
        src = r.get("source") or r["name"][4:]
        en, zh = _base_label(src, reg)
        return "ref", r["name"], L(f"Copy of the s0 rows of {src} ({en}) for SQL worksheets.",
                                   f"{src}（{zh}）在 s0 的複本，給 SQL 工作表讀。"), None
    m = ut.get(low)
    if m is None:
        return "other", low, L(
            "Neither a registered user table nor a table this system creates. Find out who made it before dropping it.",
            "不是登記過的自建表，也不是這套系統會建的表。刪之前先確認是誰建的。"), None
    text = " — ".join(x for x in (str(m.get("label") or "").strip(), str(m.get("description") or "").strip())
                      if x and x != m["name"])
    key = ", ".join(str(k) for k in (m.get("key") or []))
    purpose = L(text) if text else L("A user table without a description.", "沒有填說明的自建表。")
    return "usertable", m["name"], purpose, (L(f"Business key: {key}", f"business key：{key}") if key else None)


def _scan(dbname, role):
    """Physical tables of one database -> (database info, [table records],
    server facts); a database that cannot be opened is reported, not raised."""
    reg, layers = _registry()
    info = {"name": dbname, "role": role, "exists": True, "charset": None, "collation": None, "error": None}
    tx = dbconn.db(dbname)
    try:
        c = tx.__enter__()
    except pymysql.err.MySQLError as e:
        info.update(exists=False, error=str(e.args[-1]) if e.args else str(e))
        return info, [], {}
    try:
        srv = dbconn.one(c, "SELECT VERSION() AS version, @@lower_case_table_names AS lower_case_table_names")
        sch = dbconn.one(c, "SELECT default_character_set_name AS cs, default_collation_name AS co "
                            "FROM information_schema.schemata WHERE schema_name = %s", (dbname,))
        if sch:
            info["charset"], info["collation"] = sch["cs"], sch["co"]
        phys = dbconn.query(
            c, "SELECT table_name AS name, table_rows AS rows_est, data_length + index_length AS bytes, "
               "create_time AS created FROM information_schema.tables "
               "WHERE table_schema = %s AND table_type = 'BASE TABLE' ORDER BY table_name", (dbname,))
        ncols = {r["name"]: int(r["n"]) for r in dbconn.query(
            c, "SELECT table_name AS name, COUNT(*) AS n FROM information_schema.columns "
               "WHERE table_schema = %s GROUP BY table_name", (dbname,))}
        have = {r["name"].lower() for r in phys}
        snap, ut, refs, cur_load = {}, {}, {}, None
        if role == MAIN:
            if "store_tables" in have:
                for r in dbconn.query(c, "SELECT DISTINCT load_id, tbl FROM store_tables ORDER BY load_id"):
                    e = snap.setdefault(r["tbl"].lower(), {"name": r["tbl"], "loads": []})
                    e["name"] = r["tbl"]
                    e["loads"].append(int(r["load_id"]))
            if "settings" in have:
                r = dbconn.one(c, "SELECT value FROM settings WHERE `key` = 'last_load_id'")
                try:
                    cur_load = int(r["value"]) if r and r["value"] is not None else None
                except (TypeError, ValueError):
                    cur_load = None
        else:
            if "_tables" in have:
                for r in dbconn.query(c, "SELECT name, body FROM `_tables`"):
                    try:
                        m = json.loads(r["body"])
                    except (TypeError, ValueError):
                        m = {}
                    m["name"] = r["name"]
                    ut[r["name"].lower()] = m
            if "_refs" in have:
                for r in dbconn.query(c, "SELECT name, source FROM `_refs`"):
                    refs[r["name"].lower()] = r
        out = []
        for r in phys:
            low = r["name"].lower()
            group, canon, purpose, note = (_classify_main(low, snap, reg, layers, cur_load) if role == MAIN
                                           else _classify_app(low, ut, refs, reg))
            out.append({"db": dbname, "role": role, "name": canon, "group": group,
                        "fixed": group != "other" and not _GROUP[group]["generated"], "exists": True,
                        "purpose": purpose, "note": note,
                        "rows": int(r["rows_est"]) if r["rows_est"] is not None else None,
                        "bytes": int(r["bytes"]) if r["bytes"] is not None else None,
                        "columns": ncols.get(r["name"], 0),
                        "created_at": r["created"].isoformat(sep=" ", timespec="seconds") if r["created"] else None,
                        "ddl": _live_ddl(c, r["name"], canon), "source": "database"})
        return info, out, srv
    finally:
        tx.__exit__(None, None, None)


def catalog():
    """The whole picture for the admin page: the server, the two databases,
    the families and every table with its purpose and DDL."""
    code = code_ddl()
    order = {g["key"]: i for i, g in enumerate(GROUPS)}
    fixed_pos = {n: i for i, n in enumerate(FIXED)}
    dbs, tables, server = [], [], {}
    for role, dbname in ((MAIN, dbconn.DATABASE), (APP, dbconn.app_database())):
        info, rows, srv = _scan(dbname, role)
        server = server or srv
        have = {t["name"].lower() for t in rows}
        for name, (group, purpose) in FIXED.items():           # fixed tables the database does not have yet
            if _GROUP[group]["db"] == role and name not in have:
                rows.append({"db": dbname, "role": role, "name": name, "group": group, "fixed": True,
                             "exists": False, "purpose": purpose,
                             "note": L("Not created yet: this is the DDL from the code.",
                                       "資料庫裡還沒有這張表：這是程式裡的 DDL。"),
                             "rows": None, "bytes": None, "columns": None, "created_at": None,
                             "ddl": code[name][1] if name in code else "", "source": "code"})
        info["tables"] = sum(1 for t in rows if t["exists"])
        dbs.append(info)
        tables += rows
    tables.sort(key=lambda t: (0 if t["role"] == MAIN else 1, order.get(t["group"], 99),
                               fixed_pos.get(t["name"].lower(), 999) if t["fixed"] else 999, t["name"].lower()))
    groups = []
    for g in GROUPS:
        mine = [t for t in tables if t["group"] == g["key"]]
        if g["key"] == "other" and not mine:
            continue
        role = g["db"]
        groups.append({"key": g["key"], "role": role,
                       "db": None if role is None else (dbconn.DATABASE if role == MAIN else dbconn.app_database()),
                       "module": g["module"], "generated": g["generated"], "name_rule": g.get("name_rule"),
                       "label": g["label"], "desc": g["desc"], "created": g["created"],
                       "template": g.get("template"), "tables": sum(1 for t in mine if t["exists"])})
    return {"server": {"version": server.get("version"),
                       "lower_case_table_names": server.get("lower_case_table_names")},
            "databases": dbs, "groups": groups, "tables": tables, "setup_sql": setup_sql(),
            "counts": {"tables": sum(1 for t in tables if t["exists"]),
                       "fixed": sum(1 for t in tables if t["exists"] and t["fixed"]),
                       "generated": sum(1 for t in tables if t["exists"] and not t["fixed"] and t["group"] != "other"),
                       "missing": sum(1 for t in tables if not t["exists"]),
                       "other": sum(1 for t in tables if t["group"] == "other")}}
