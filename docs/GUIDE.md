# DbSim 完整指南

> DbSim 是 DeltaSim（供應鏈模擬引擎：in-memory 欄式儲存 ＋ scenario delta ＋ 增量重算）的**資料庫版**：
> 畫面、API、引擎與 DeltaSim 相同，資料、情境 delta、事件、設定與規劃結果全部落在 MariaDB。
> 這份指南從零開始，涵蓋安裝、設定、載入資料、日常操作、查資料庫、上線、備份、測試、疑難排解。
> 架構圖見 `docs/ARCHITECTURE-C4.md`，規格見 `CONTRACTS.md`（§72 是資料庫版），交接見 `HANDOFF.md`。

## 目錄

1. [系統需求](#1-系統需求)
2. [安裝](#2-安裝)
3. [設定檔](#3-設定檔)
4. [第一次啟動](#4-第一次啟動)
5. [載入資料](#5-載入資料)
6. [日常操作（畫面）](#6-日常操作畫面)
7. [資料在 MariaDB 裡長什麼樣](#7-資料在-mariadb-裡長什麼樣)
8. [查資料庫：Adminer、命令列、SQL 範例](#8-查資料庫adminer命令列sql-範例)
9. [API 速查](#9-api-速查)
10. [上線（Cloudflare Tunnel）與開機自啟動](#10-上線cloudflare-tunnel與開機自啟動)
11. [備份、還原、升級](#11-備份還原升級)
12. [測試](#12-測試)
13. [疑難排解](#13-疑難排解)
14. [設計要點：為什麼引擎還在記憶體裡](#14-設計要點為什麼引擎還在記憶體裡)

---

## 1. 系統需求

| 項目 | 需求 | 備註 |
|---|---|---|
| 作業系統 | Windows 10/11（腳本是 PowerShell）；Linux/macOS 也能跑，指令自行對應 | 開發機是 Windows 11，16 GB RAM |
| Python | 3.12 | `requirements.txt`：fastapi、uvicorn、pydantic、PyMySQL、openpyxl、pytest |
| MariaDB | 10.6 以上（開發用 11.8.9 LTS） | 需要 window function、JSON_VALUE、`utf8mb4`；可攜式 zip 不用管理員 |
| Node.js | 20 以上，只有要重新 build 前端時才需要 | `web/dist` 不進 git，第一次要 build |
| 記憶體 | 合成資料 medium 約 300 MB；真實資料（15,790 節點）約 1.5 GB | 引擎在記憶體裡算 |
| 磁碟 | MariaDB 資料目錄：medium 約 150 MB（含規劃歷史） | 歷史會隨重算次數成長 |

## 2. 安裝

### 2.1 取得程式

```powershell
git clone https://github.com/ginlo0628/dbsim.git C:\Users\<you>\dbsim
cd C:\Users\<you>\dbsim
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

### 2.2 MariaDB（可攜式，不用管理員）

1. 到 <https://mariadb.org/download/> 下載 Windows **ZIP**（例如 `mariadb-11.8.9-winx64.zip`），解壓到 `C:\Users\<you>\mariadb\mariadb-11.8.9-winx64`。
2. 建 `C:\Users\<you>\mariadb\my.ini`：

```ini
[mysqld]
basedir=C:/Users/<you>/mariadb/mariadb-11.8.9-winx64
datadir=C:/Users/<you>/mariadb/data
port=3307
bind-address=127.0.0.1
character-set-server=utf8mb4
collation-server=utf8mb4_unicode_ci
innodb_buffer_pool_size=256M
innodb_log_file_size=128M
max_connections=50
log_error=C:/Users/<you>/mariadb/logs/error.log
skip-name-resolve
[client]
port=3307
```

3. 初始化資料目錄並設 root 密碼（密碼另存，別進 repo）：

```powershell
& "C:\Users\<you>\mariadb\mariadb-11.8.9-winx64\bin\mariadb-install-db.exe" --datadir="C:\Users\<you>\mariadb\data" --password="<root 密碼>" --port=3307 --config="C:\Users\<you>\mariadb\my.ini"
```

4. 啟停用 `run_db.ps1 start | stop | status`（檔案開頭的路徑改成你的）。它用 `Start-Process` 背景跑 `mariadbd.exe --defaults-file=my.ini`，不是 Windows 服務。
   要裝成服務（需要管理員）：`mariadbd.exe --install MariaDB --defaults-file=...`，或用 MSI 安裝版。

已經有別的 MariaDB／MySQL 8 也可以用：`.env` 改 host/port 即可（MySQL 8 未測，`JSON_VALUE`、`ON DUPLICATE KEY UPDATE … VALUES()` 語法可能要調）。

### 2.3 前端（只有要改畫面或第一次沒有 `web/dist` 時）

```powershell
cd web
npm ci
npx tsc --noEmit
npx vite build        # 產生 web/dist，app.py 從這裡提供 /app
```

## 3. 設定檔

| 檔案 | 用途 | 進 git？ |
|---|---|---|
| `.env` | DB 連線、root 密碼（只有 init_db 用）、`DELTASIM_TODAY`、`DELTASIM_AUTOLOAD`、種子帳號密碼 | 否（有 `.env.example`） |
| `data/datasets.local.json` | 真實資料集登錄：名稱 → 匯出資料夾路徑、資料日 `today`、`demand` 規則、TM32 資料夾 | 否（有 `data/datasets.example.json`） |
| `data/knobs_catalog.json` | 633 條開關目錄（名稱、型別、可選值） | 是 |
| `data/users.json`、`data/workbooks.json`、`data/control.json` | **種子**：第一次讀到 DB 裡沒有同名文件時種進 `files` 表；之後真相在 DB | 否（control.json 範例跟著 preset） |
| `data/scenario_seeds.py`／`data/scenario_seeds_local.py` | 資料集附帶的 what-if 情境；真實資料的種子（含訂單號）放 `_local`，不進 git | 前者是，後者否 |
| `C:\Users\<you>\.cloudflared\dbsim.yml` | Cloudflare tunnel ingress | 否 |

環境變數優先於 `.env`（`dbconn.py` 用 `setdefault`）。

## 4. 第一次啟動

```powershell
.\run_db.ps1 start                      # MariaDB 起來（3307）
copy .env.example .env                  # 填密碼
.venv\Scripts\python tools\init_db.py   # 建 database dbsim、帳號 dbsim、固定表（loads/scenarios/events/audit/settings/files/store_*/scenario_delta/plan_*）
.\run.ps1                               # 前景跑 uvicorn :8030；-bg 背景、-today 覆寫規劃日
```

打開 <http://127.0.0.1:8030/app>，用 `admin / admin123` 登入（種子帳號：admin、planner、am、buod；密碼可在 `.env` 用 `DELTASIM_*_PASSWORD` 覆寫，登入後也能改）。
第一次沒有資料：管理後台 → 資料集 → 載入（見下一節）。之後每次啟動會自動從 MariaDB 還原上一個世代（`DELTASIM_AUTOLOAD=1`）。

## 5. 載入資料

### 5.1 合成資料（內建）

管理後台 → 資料集 → `small`（261 料號，冒煙）、`medium`（2,604 料號，示範）、`large`（13,000 料號，對齊真實量級）。或：

```powershell
# 取得 token 後
curl -X POST http://127.0.0.1:8030/api/load -H "Authorization: Bearer <token>" -H "Content-Type: application/json" -d "{\"preset\":\"medium\"}"
```

### 5.2 真實資料（Maestro 工作簿匯出 ／ TM32×BOP 資料夾 ／ 自製 plain 資料夾）

1. 把匯出的 xlsx 放在一個資料夾（格式見 `CONTRACTS.md` §66、§69、§70）。
2. `data/datasets.local.json`：

```json
{
  "my0723": { "path": "D:/exports/0723", "label": "Export 0723", "today": "2026-07-23",
              "demand": "booked_future", "tm32": ["D:/exports/TM32"] }
}
```

3. 重啟服務，管理後台 → 資料集會出現 `my0723`；載入前把 `DELTASIM_TODAY` 設成該資料集的 `today`（`run.ps1 -today 2026-07-23`），畫面會提示不一致。
4. 載入時發生什麼（§72.2）：舊世代的情境標 `archived` → 開新世代 `loads` → Store 的每張表寫成 MariaDB 同名表（`dbstore.save_store`）→ 全網規劃 → 寫 `plan_run`（full）→ 衍生表發布 → 資料集附帶的 what-if 種子。
5. 重啟後**不會再讀 xlsx**：Store 從 MariaDB 讀回，逐格含型別相同。

### 5.3 世代（generation）概念

每次「載入」開一個世代（`loads` 一列）。同一個 preset 再按一次載入，預設走 **restore**（同世代、重播事件）；要重新產生請在 API 帶 `"restore": false`。只有當前世代的基準表留在 MariaDB；所有世代的 `events`、`scenarios`、`audit`、`plan_*` 都留著。

## 6. 日常操作（畫面）

路徑和 Kinaxis RapidResponse 的心智模型一樣：

1. **登入** `/app/login`。
2. **首頁**：目前情境的 KPI（遲交計畫單／遲交節點／缺料節點／超額需求）、最嚴重遲交、我的情境、最近的工作簿。
3. **情境**：頁首的情境切換器是全域狀態。`s0`＝基準資料，不能直接改；**開分支**（名稱＋用途）後自動切換過去。分支可以再分支。
4. **工作簿 → 工作表 → 改值**：表格工作表是 AG-Grid；在分支裡、來源是 input 層的表，雙擊格子改值 → 進「待套用清單」（黃底、頁籤掛筆數）→ **套用**才送出；套用後引擎只重算被波及的節點，KPI 立刻更新。待套用清單依「工作簿×情境」保留在瀏覽器裡。
5. **commit／discard**：分支改完可 commit 回父情境（覆寫格併入），或 discard 丟掉。
6. **BOM × BOP**、**儀表板**、**需求轉換**（CASD）、**供需平衡**、**階層供需**：各頁說明見 `README.md` 第 0 節之後的 DeltaSim 原文與 `CONTRACTS.md` §57、§69。
7. **管理後台**（admin）：引擎（開關目錄）、記憶體、資料集、使用者、控制表（儲存＝寫 `files` 裡的 `control.<資料集>.json`）、稽核與變更查詢、衍生表、工作簿管理。

每一次改格、分支、commit、discard、需求轉換、CASD 發布都是一個 **事件**（`events`），重啟時依序重播；同時 `scenario_delta` 鏡像該情境現在蓋了哪些格，`plan_run` 記錄這次重算的結果。

## 7. 資料在 MariaDB 裡長什麼樣

| 群 | 表 | 一列是 |
|---|---|---|
| 世代與情境 | `loads`、`scenarios`、`settings`（`last_load_id`） | 一次載入；一個情境（含狀態） |
| 事件與稽核 | `events`（payload JSON）、`audit` | 一次改動；一筆操作紀錄 |
| 基準資料 | `Part`、`PartSource`、`BillOfMaterial`、`IndependentDemand`、`ForecastDetail`、`ScheduledReceipt`、`OnHand`、`Calendar`、`Site`、`Customer`、`SNPtoJDPtoCASDP`、`YieldValue`、`ProductGroup`、`SupplyType`、`BopPolicy`、`SiteMap`… 共 48 張 ＋ `store_tables`（欄位對應）、`store_meta` | Store 的一列（`idx` 列號、`_types` 型別字母） |
| 情境 delta | `scenario_delta` | 一個被蓋的格／新增列／刪除列 |
| 規劃結果（歷史） | `plan_run` → `plan_node`、`plan_order`、`plan_event` | 一次重算 → 一個節點 → 一張計畫單／一筆事件 |
| 文件 | `files` | users.json、.secret、workbooks.json、control*.json、derived* |

關聯圖與欄位說明：`docs/ARCHITECTURE-C4.md` 第 4 節。型別：整欄都是整數 → BIGINT，整欄是數字 → DOUBLE，其餘 TEXT；`_types` 每格一個字母（n/s/i/f/b/j），讀回時精確還原。

「某情境此刻的計畫單」= 每個節點沿情境鏈取最新 run：自己的 run，再往上取父情境在分支標記之前的 run。API：`GET /api/admin/plan/{sid}/orders`；Python：`dbplan.current_nodes(load_id, sid, at_run)`。

## 8. 查資料庫：Adminer、命令列、SQL 範例

**Adminer**（網頁）：`C:\Users\<you>\adminer\adminer.php`（<https://www.adminer.org/>，單檔）＋ 可攜式 PHP（<https://windows.php.net/download/>，NTS x64 zip，`php.ini` 啟用 `extension=mysqli`）。

```powershell
C:\Users\<you>\php\php.exe -S 127.0.0.1:8081 C:\Users\<you>\adminer\adminer.php
```

登入頁：System `MySQL`、Server `127.0.0.1:3307`、Username `dbsim`、Password（`.env`）、Database `dbsim`。只開在本機；要從外面查請先加 Cloudflare Access。

**命令列**：`mariadb.exe -h127.0.0.1 -P3307 -udbsim -p dbsim`

**SQL 範例**（更多在 `docs/SQL.md`）：

```sql
-- 目前世代與情境
SELECT l.id, l.preset, s.sid, s.name, s.status, s.changes FROM loads l JOIN scenarios s ON s.load_id = l.id
WHERE l.id = (SELECT value FROM settings WHERE `key`='last_load_id');
-- 某情境改過哪些格
SELECT ts, `user`, JSON_VALUE(payload,'$.table') tbl, JSON_VALUE(payload,'$.key') k, JSON_VALUE(payload,'$.col') col,
       JSON_VALUE(payload,'$.before') b, JSON_VALUE(payload,'$.after') a
FROM events WHERE load_id = 3 AND sid = 's1' AND kind IN ('change','demand') ORDER BY ts;
-- 規劃歷史
SELECT id, sid, mode, `trigger`, recomputed, planned, late, max_late_days, ms, ts FROM plan_run WHERE load_id = 3 ORDER BY id DESC;
-- 某 run 的遲交計畫單
SELECT node, receipt_date, qty, late_days, exception FROM plan_order WHERE run_id = 12 AND late_days > 0 ORDER BY late_days DESC;
```

## 9. API 速查

所有 `/api/*` 除 `/api/login`、`/api/health` 外需要 `Authorization: Bearer <token>`（`POST /api/login {username,password}` 取得）。`/api/admin/*`、`/api/users`、`/api/control/product-groups` 只有 admin。

| 用途 | 方法與路徑 |
|---|---|
| 健康 | `GET /api/health` → `{ok, loaded, preset}` |
| 狀態 | `GET /api/state`（today、preset、datasets、情境清單…） |
| 載入 | `POST /api/load {preset, restore?}` |
| 情境 | `POST /api/scenario {name,parent,description}`；`GET /api/scenarios`；`POST /api/scenario/{sid}/commit`；`POST /api/scenario/{sid}/discard` |
| 改格 | `POST /api/scenario/{sid}/change {table,key,col,value}`；批次 `POST /api/scenario/{sid}/changes` |
| 讀表 | `GET /api/table/{name}?sid&limit&offset&q&sort` |
| 摘要 | `GET /api/scenario/{sid}/summary`、`/balance`、`/hbalance`、`/node/{node}` |
| 工作簿 | `GET/POST /api/workbooks`、`/api/worksheets/...` |
| 控制表 | `GET /api/control/status`、`POST /api/control/save` |
| 管理 | `/api/admin/persistence`、`/api/admin/audit`、`/api/admin/changes`、`/api/admin/scenarios`、`/api/admin/memory` |
| 規劃歷史（DB 版新增） | `GET /api/admin/plan/runs?sid=`、`GET /api/admin/plan/{sid}/orders?at_run=&late_only=`、`GET /api/admin/plan/{sid}/node/{node}` |

完整清單與回傳形狀：`CONTRACTS.md`。

## 10. 上線（Cloudflare Tunnel）與開機自啟動

```powershell
cloudflared tunnel login                               # 一次
cloudflared tunnel create dbsim                        # 得到 UUID 與 credentials json
# ~\.cloudflared\dbsim.yml
#   tunnel: <UUID>
#   credentials-file: C:\Users\<you>\.cloudflared\<UUID>.json
#   ingress:
#     - hostname: dbsim.<your-domain>
#       service: http://localhost:8030
#     - service: http_status:404
cloudflared tunnel --config ~\.cloudflared\dbsim.yml route dns <UUID> dbsim.<your-domain>
cloudflared tunnel --config ~\.cloudflared\dbsim.yml run <UUID>
```

`start_all.ps1` 依序拉起 MariaDB → 8030 → tunnel → Adminer（都是冪等）。開機自啟動：把一行 `powershell -ExecutionPolicy Bypass -WindowStyle Hidden -File C:\Users\<you>\dbsim\start_all.ps1` 放進 `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\*.cmd`（不用管理員）。

公開前請：換掉種子帳號密碼（`.env` 的 `DELTASIM_*_PASSWORD`，或登入後改）、不要把 Adminer 掛到 tunnel、考慮在 Cloudflare Access 加一層登入。

## 11. 備份、還原、升級

- **備份**：`mariadb-dump.exe -h127.0.0.1 -P3307 -udbsim -p --single-transaction dbsim > dbsim-YYYYMMDD.sql`（含基準表、事件、歷史、文件）。或停機後整個 `mariadb\data` 複製。
- **還原**：`mariadb.exe … dbsim < dbsim-YYYYMMDD.sql`，重啟服務即從該世代還原。
- **只想保留事件、不要歷史**：`DELETE FROM plan_event/plan_order/plan_node/plan_run WHERE load_id < …`（歷史純粹是附加資料，刪了引擎照跑）。
- **升級程式**：`git pull` → `pip install -r requirements.txt` → 需要時 `npx vite build` → 重啟。固定表用 `CREATE TABLE IF NOT EXISTS`，新增表自動建；欄位變更會寫在 `docs/CHANGELOG.md`。
- **換 MariaDB 版本**：資料目錄可直接給新版 `mariadbd` 用（同一大版內），跨大版先 `mariadb-upgrade`。

## 12. 測試

```powershell
.venv\Scripts\python -m pytest tests -q                    # 整套（DeltaSim 的 30 個檔 ＋ test_dbplan）；跑在 dbsim_test 這個獨立 database
.venv\Scripts\python -m pytest tests\test_api_v7.py -q     # 單一模組
.venv\Scripts\python tools\smoke_db.py small               # 載入→分支改值→假裝重啟→逐格比對 Store、情境、delta、規劃摘要
```

`tests/conftest.py` 最後一段把 `dbconn.DATABASE` 指到 `dbsim_test`，每個測試模組開始時 DROP 全部表，所以永遠不會碰到 `dbsim`。
16 GB 的機器同時跑正式服務時請分批跑（整套約 900 個測試、4–8 分鐘、數百 MB）。

## 13. 疑難排解

| 症狀 | 原因與處理 |
|---|---|
| `/api/health` 回 `loaded:false` | 還沒載入或自動還原失敗：看 `logs\uvicorn8030.*.err.log` 的 `autoload … failed` 段 |
| `Table 'dbsim.part' doesn't exist` | 快照表被刪（例如手動 DROP）：重新載入該 preset（`restore:false`） |
| `Access denied for user 'dbsim'` | `.env` 密碼與 DB 不符：用 root 跑 `tools/init_db.py`（會 `CREATE USER IF NOT EXISTS`＋`GRANT`；改密碼用 `ALTER USER`） |
| 啟動很慢 | 真實資料全網規劃本來就要幾十秒；之後的改格是毫秒級。`plan_run` 的整網寫入在背景，`status=writing` 不影響操作 |
| 改格後畫面沒變 | 看 `POST …/change` 回的 `recomputed`；0 表示改動沒波及任何節點（例如改了描述欄） |
| 記憶體不夠 | 一個 what-if 約 70–90 MB（引擎每情境的索引快取）；discard 用不到的情境；§71 的管理後台「記憶體」頁可看分布 |
| Windows 上表名變小寫 | MariaDB 預設 `lower_case_table_names=1`；程式已處理，SQL 查詢時大小寫皆可 |
| 欄名 `Id_` | 規格的 `Id` 與主鍵 `id` 同表（MariaDB 欄名不分大小寫），存成 `Id_`；`store_tables` 有對應 |

## 14. 設計要點：為什麼引擎還在記憶體裡

規劃引擎（MRP 淨需求、BOM 展開、批量、前置時間、配額、替代、產能、CTP、增量重算）是逐節點逐事件的程序邏輯，和 Kinaxis RapidResponse、o9、SAP IBP 一樣跑在記憶體裡；資料庫負責落地。DbSim 的分工：

- **真相在 MariaDB**：基準資料快照、每個改動（events）、情境 delta 鏡像、每次重算的結果（plan_*）、所有設定文件。重啟不讀來源檔。
- **工作區在記憶體**：Store 一份、每情境一個 overlay（只存改過的格）、每情境一個 planner（結果物件與父情境共用，直到自己重算）。
- **改一格**：overlay 放一筆 → 依賴圖找波及節點 → 只重算那些 → 寫事件、鏡像、run。毫秒到秒。

把演算法改成 SQL（遞迴 CTE）可以做出整層重算的 MRP，但沒有「只算被改到的節點」，反應時間從毫秒變秒到分鐘，且 CTP／配額／替代等規則很難逐條對齊；MariaDB 也沒有 Python 存儲程序。詳見 `docs/ARCHITECTURE-C4.md` 與 `CONTRACTS.md` §72。
