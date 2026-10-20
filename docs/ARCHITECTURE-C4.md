# DbSim 架構圖（C4）、資料表關聯圖、流程圖

> 2026-10-20。DbSim = DeltaSim v19.10.1 的完整複本 ＋ MariaDB 持久層（CONTRACTS §72）。
> 圖用 Mermaid 寫，GitHub 直接渲染；同一份也發佈成網頁（見 README）。

## 1. C4 第一層：系統環境（Context）

```mermaid
C4Context
  title DbSim 系統環境
  Person(planner, "規劃人員／AM／BUOD", "開分支、在工作簿改值、看 KPI 與供需平衡")
  Person(admin, "管理員", "載入資料集、控制表、使用者、稽核、記憶體")
  Person(boss, "主管／分析", "用 SQL 直接看計畫單與歷史")
  System(dbsim, "DbSim", "供應鏈模擬：in-memory 引擎 ＋ MariaDB 落地")
  System_Ext(maestro, "Maestro 匯出（xlsx）／TM32×BOP 資料夾", "載入時讀一次")
  System_Ext(cf, "Cloudflare Tunnel", "dbsim.haruannu-lab.com → 本機 8030")
  System_Ext(adminer, "Adminer（本機 8081）", "網頁 SQL 主控台")
  Rel(planner, cf, "HTTPS")
  Rel(admin, cf, "HTTPS")
  Rel(cf, dbsim, "HTTP :8030")
  Rel(dbsim, maestro, "POST /api/load 時讀取")
  Rel(boss, adminer, "瀏覽器")
  Rel(adminer, dbsim, "MariaDB 3307（同一個資料庫）")
```

## 2. C4 第二層：容器（Container）

```mermaid
C4Container
  title DbSim 容器
  Person(user, "使用者", "瀏覽器")
  System_Boundary(host, "一台 Windows 主機") {
    Container(web, "前端", "React 18 ＋ antd ＋ AG-Grid ＋ recharts（web/dist，靜態檔）", "登入、首頁 KPI、情境、工作簿、BOM×BOP、儀表板、需求轉換、供需平衡、階層供需、管理後台")
    Container(api, "應用伺服器", "Python 3.12 ＋ FastAPI ＋ uvicorn，:8030", "app.py（約 6,400 行）：所有 /api/*；auth.py token；i18n.py")
    Container(engine, "規劃引擎（記憶體）", "core/ ＋ engine/（同一個 Python 程序）", "Store 欄式表、Scenario overlay、Graph、IncrementalPlanner、compute_node、全域 pass、CTP、需求轉換、BOP")
    Container(persist, "持久層適配", "persist.py / dbstore.py / dbplan.py / dbfs.py / dbconn.py", "事件與情境、Store 快照、計畫歷史、JSON 文件 → MariaDB")
    ContainerDb(db, "MariaDB 11.8", "InnoDB，:3307，database dbsim", "loads/scenarios/events/audit/settings、48 張基準表、scenario_delta、plan_*、files")
    Container(tunnel, "cloudflared", "named tunnel dbsim", "dbsim.yml → :8030")
    Container(adminer, "Adminer 6.1", "PHP 8.4 內建伺服器，:8081（只本機）", "SQL 主控台")
  }
  Rel(user, tunnel, "HTTPS dbsim.haruannu-lab.com")
  Rel(tunnel, api, "HTTP")
  Rel(api, web, "GET /app → index.html ＋ assets")
  Rel(api, engine, "Python 呼叫（同程序）")
  Rel(api, persist, "事件、快照、計畫、文件")
  Rel(persist, db, "PyMySQL，每請求一條連線")
  Rel(adminer, db, "mysqli")
```

## 3. C4 第三層：元件（Component，應用伺服器 ＋ 引擎 ＋ 持久層）

```mermaid
C4Component
  title DbSim 元件（Python 程序內）
  Container_Boundary(api, "app.py（FastAPI）") {
    Component(routes, "路由", "FastAPI", "/api/login /api/load /api/scenario/* /api/table/* /api/workbooks /api/control/* /api/admin/*")
    Component(state, "State", "app.State", "store / base / scenarios{} / planners{} / load_id；load()、load_from_db()")
    Component(hooks, "事件鉤子", "_event / _log_change / _mirror_delta / _record_plan", "每個改動：寫事件 → 同步 delta 鏡像 → 寫計畫 run")
    Component(replay, "還原", "_autoload / load_dataset / _replay", "啟動：上一世代 → 快照 → 全網規劃 → 重播事件 → resettle")
    Component(wb, "工作簿／儀表板／Balance", "WB dict、_balance、charts", "表格、樞紐、圖表、供需平衡")
  }
  Container_Boundary(eng, "core/ ＋ engine/") {
    Component(store, "Store", "core/store.py", "欄式表，一份")
    Component(scen, "Scenario", "core/scenario.py", "overlay / added / deleted，沿父鏈讀")
    Component(graph, "Graph", "core/graph.py", "BOM 依賴圖")
    Component(ip, "IncrementalPlanner", "engine/incremental.py", "dirty → 只重算波及節點；res = PlanResult")
    Component(mrp, "compute_node ＋ Index", "engine/mrp.py", "淨需求、批量、前置時間；查表快取")
    Component(passes, "全域 pass", "engine/passes/*、ctp.py", "配額、替代、產能、CTP、需求轉換")
  }
  Container_Boundary(per, "持久層適配") {
    Component(persist, "persist", "persist.py", "loads / scenarios / events / audit / settings")
    Component(dbstore, "dbstore", "dbstore.py", "save_store / load_store / sync_delta")
    Component(dbplan, "dbplan", "dbplan.py", "record / current_nodes / orders")
    Component(dbfs, "dbfs", "dbfs.py", "DbPath → files 表")
    Component(dbconn, "dbconn", "dbconn.py", "PyMySQL 連線、.env")
  }
  ContainerDb(db, "MariaDB", "InnoDB", "")
  Rel(routes, state, "")
  Rel(routes, hooks, "")
  Rel(routes, wb, "")
  Rel(state, store, "建立／讀回")
  Rel(state, ip, "每情境一個")
  Rel(ip, scen, "sc.get / sc.set")
  Rel(scen, store, "overlay 沒有時")
  Rel(ip, graph, "")
  Rel(ip, mrp, "")
  Rel(ip, passes, "")
  Rel(hooks, persist, "add_event")
  Rel(hooks, dbstore, "sync_delta")
  Rel(hooks, dbplan, "record")
  Rel(replay, dbstore, "load_store / save_store")
  Rel(replay, persist, "events_for_load")
  Rel(wb, dbfs, "workbooks.json")
  Rel(persist, dbconn, "")
  Rel(dbstore, dbconn, "")
  Rel(dbplan, dbconn, "")
  Rel(dbfs, dbconn, "")
  Rel(dbconn, db, "3307")
```

## 4. 資料表關聯圖（ER）

```mermaid
erDiagram
  loads ||--o{ scenarios : "load_id"
  loads ||--o{ events : "load_id"
  loads ||--o{ audit : "load_id (NULL 前)"
  loads ||--o{ store_tables : "load_id"
  loads ||--o{ store_meta : "load_id"
  loads ||--o{ scenario_delta : "load_id"
  loads ||--o{ plan_run : "load_id"
  scenarios ||--o{ events : "(load_id, sid)"
  scenarios ||--o{ scenario_delta : "(load_id, sid)"
  scenarios ||--o{ plan_run : "(load_id, sid)"
  plan_run ||--o{ plan_node : "run_id"
  plan_run ||--o{ plan_order : "run_id"
  plan_run ||--o{ plan_event : "run_id"
  store_tables ||--o{ SNAPSHOT_TABLE : "tbl → 同名表"
  SNAPSHOT_TABLE ||--o{ scenario_delta : "(tbl, idx)"
  SNAPSHOT_TABLE ||--o{ plan_node : "node = Part.id"

  loads {
    int id PK
    varchar preset
    varchar loaded_at
    varchar by
  }
  scenarios {
    int id PK
    int load_id FK
    varchar sid
    varchar name
    varchar owner
    varchar parent
    text description
    varchar status "active|committed|discarded|archived"
    varchar created_at
    varchar updated_at
    varchar committed_at
    varchar discarded_at
    int changes
    varchar created_by
  }
  events {
    int id PK
    int load_id FK
    varchar ts
    varchar user
    varchar sid
    varchar kind "branch|change|demand|patch|commit|discard|demand_convert|demand_publish|casd_publish"
    longtext payload "JSON: table,key,col,before,after,recomputed"
  }
  audit {
    int id PK
    int load_id FK
    varchar ts
    varchar user
    varchar kind
    text detail
    varchar sid
  }
  settings {
    varchar key PK
    text value "last_load_id"
  }
  files {
    varchar name PK "users.json|.secret|workbooks.json|control*.json|derived*"
    longtext body
    varchar updated_at
  }
  store_tables {
    int load_id PK
    varchar tbl PK
    int cpos PK
    int tpos
    varchar col
    varchar db_col
    varchar dbtype "BIGINT|DOUBLE|TEXT"
  }
  store_meta {
    int load_id PK
    varchar key PK "saved_at|preset|counts|gen|ms"
    longtext value
  }
  SNAPSHOT_TABLE {
    int idx PK "Store 列號"
    varchar _types "每格一字母 n s i f b j"
    any columns "Part/BillOfMaterial/IndependentDemand/... 共 48 張"
  }
  scenario_delta {
    int load_id PK
    varchar sid PK
    varchar tbl PK
    int idx PK
    varchar col PK
    varchar kind PK "cell|added|deleted"
    longtext value "JSON"
  }
  plan_run {
    int id PK
    int load_id FK
    varchar sid
    varchar parent_sid
    varchar ts
    varchar mode "full|incremental|resettle|branch|restore"
    varchar trigger
    int event_id "events.id"
    int recomputed
    int total_nodes
    double ms
    int planned
    int late
    int max_late_days
    int shortage_nodes
    varchar status "writing|done"
  }
  plan_node {
    int run_id PK
    varchar node PK
    varchar part
    varchar site
    int late_days
    int n_events
    int n_planned
    double planned_qty
    double scrap
    double unmet
    varchar fence
    varchar exceptions "JSON"
  }
  plan_order {
    int run_id PK
    varchar node PK
    int seq PK
    varchar receipt_date
    varchar release_date
    varchar need_date
    double qty
    int late_days
    varchar exception
    longtext extra "JSON"
  }
  plan_event {
    int run_id PK
    varchar node PK
    int seq PK
    varchar date
    varchar kind "demand|receipt|planned|scrap|unmet"
    double qty
    varchar ref
    longtext extra "JSON"
  }
```

基準表（SNAPSHOT_TABLE）是 Store 每張表的同名表：`Part`、`PartSource`、`BillOfMaterial`、`IndependentDemand`、`ForecastDetail`、`ScheduledReceipt`、`OnHand`、`Calendar`、`Site`、`Customer`、`SNPtoJDPtoCASDP`、`YieldValue`、`ProductGroup`、`SupplyType`、`SupplyStatus`、`BopPolicy`、`SiteMap`… 欄位對應在 `store_tables`。這些表只有當前世代一份（新世代開啟時重寫）；`events`、`scenarios`、`plan_*` 保留所有世代。

## 5. 流程圖

### 5.1 改一格（工作簿雙擊 → 套用）

```mermaid
sequenceDiagram
  autonumber
  actor U as 使用者（瀏覽器）
  participant API as app.py
  participant SC as Scenario（RAM）
  participant IP as IncrementalPlanner（RAM）
  participant P as persist（MariaDB）
  participant M as dbstore.sync_delta
  participant R as dbplan.record
  U->>API: POST /api/scenario/{sid}/change {table,key,col,value}
  API->>SC: sc.set(table, idx, col, value) → overlay
  API->>IP: ip.apply_change → _seeds_for → dirty
  IP->>IP: recompute：沿依賴圖只重算波及節點，結果物件換新
  API->>P: add_event(change, payload) ＋ bump_changes
  API->>M: 重寫該情境的 scenario_delta
  API->>R: plan_run(incremental) ＋ 被算到節點的 plan_node/plan_order/plan_event
  API-->>U: {before, after, recomputed, ms, summary}
  U->>U: 格子刷新、KPI 更新
```

### 5.2 啟動／重啟（從資料庫還原）

```mermaid
flowchart TD
  A["uvicorn 啟動 → _autoload"] --> B["persist.last_load()：settings.last_load_id → loads"]
  B --> C{"dbstore.has_store(load_id)?"}
  C -- 是 --> D["State.load_from_db：讀 48 張快照表 → Store（逐格含型別）"]
  C -- 否（舊資料） --> E["State.load：重讀 xlsx／合成器 → 立刻 save_store"]
  D --> F["IncrementalPlanner.full：全網規劃（RAM）"]
  E --> F
  F --> G["_replay：events 依 (ts,id) 重做分支／改格／commit… → resettle"]
  G --> H["dbstore.sync_all：重建 scenario_delta"]
  H --> I{"plan_run 已有這個世代？"}
  I -- 否 --> J["dbplan.record(restore) 每個情境一個 run"]
  I -- 是 --> K["完成（medium 約 4–14 秒）"]
  J --> K
```

### 5.3 載入新資料集（POST /api/load）

```mermaid
flowchart TD
  A["管理後台 → 資料集 → 載入 preset"] --> B["State.load：xlsx／TM32 匯入或合成器 → Store；seed_control；套 control 文件（files）"]
  B --> C["persist.archive_load(舊世代)；new_load → load_id"]
  C --> D["dbstore.save_store：DROP/CREATE 48 張表，寫入全部列；drop_others 忘掉舊世代的帳冊"]
  D --> E["IncrementalPlanner.full → dbplan.record(full)（>3,000 節點背景寫）"]
  E --> F["_derived_after_load：衍生表發布 → 全網重算"]
  F --> G["seed_scenarios：資料集附帶的 what-if，走 change 事件 → 自動寫 delta 鏡像與 plan_run"]
  G --> H["回應 gen：counts、snapshot、seeded、plan_run"]
```

### 5.4 讀一頁工作簿（沒有任何 DB 讀取）

```mermaid
flowchart LR
  A["GET /api/table/{name}?sid&page&sort&filter"] --> B["sc.rows(name)：Store 列 ∪ added − deleted（epoch 快取）"]
  B --> C["每格 sc.get：overlay 鏈 → Store"]
  C --> D["calc 層表：從 ip.result() 的 PlanResult 取"]
  D --> E["分頁、排序、篩選 → JSON"]
```

### 5.5 情境生命週期

```mermaid
stateDiagram-v2
  [*] --> active : POST /api/scenario（branch 事件、plan_run branch 標記）
  active --> active : change / demand / patch 事件（delta 鏡像、plan_run incremental）
  active --> committed : commit（overlay 併入父情境；父情境 plan_run）
  active --> discarded : discard（overlay 清空、鏡像清空）
  active --> archived : 新世代載入
  committed --> archived : 新世代載入
```
