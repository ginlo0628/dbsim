# HANDOFF — DbSim（DeltaSim 資料庫版）交接

> **2026-12-01：新接手的人請先讀 `docs/ONBOARDING.md`（新手導讀）；AI 助理先讀 `docs/AI_CONTEXT.md`（全貌與歷史緣由，裡面說明這份 HANDOFF 哪些段落已經過時）。** 這份 HANDOFF 是歷史脈絡與待辦清單，寫到 v77；
> v78–v86 的內容在 `docs/CHANGELOG.md` 與 `CONTRACTS.md` §78–§86。remote 是 <https://github.com/ginlo0628/dbsim>（私有），主線 `main`。

> 2026-10-20 起這個 repo（`C:\Users\ginlo\dbsim`，本地 git，無 remote）是 DeltaSim v19.10.1 的完整複本＋MariaDB 持久層。
> 先讀這一段，再讀下面 DeltaSim 原本的 HANDOFF（路徑與 port 要換：專案 `C:\Users\ginlo\dbsim`、Python `.venv\Scripts\python.exe`、服務 port **8030**、DB port **3307**）。

## 0. DB 版現況

- **做了什麼**：README §0 的表。`persist.py` 重寫成 MariaDB；`dbstore.py` 把 Store 快照成表、`scenario_delta` 鏡像 overlay；`dbfs.py` 把 JSON 文件放進 `files` 表；`app.py` 只動 `State.load_from_db`、`load_dataset`、`_event`／`_mirror_delta`、`_replay` 尾端、三個檔案常數與四個 `os.replace`。
- **驗證**：`tools/smoke_db.py small` 逐格比對通過（4,361 列 48 表，型別含）；DeltaSim 測試 `test_api_v7/v8/v9/v10/v11/v12/v13`、`test_v7_hardening`、`test_derived`、`test_knobs`、`test_control`、`test_memory_api` 在 MariaDB 上全綠（`test_api_v9` 原本斷言 SQLite 的 `journal_mode == "wal"`，改成也接受 InnoDB）。整套 suite 沒有一次跑完：機器只有 16 GB，8020 在跑時剩不到 1 GB，請分批跑。
- **線上**：8030 自 2026-10-21 起跑 **sample0723 ＋ TM32×BOP**（`run.ps1 -bg -today 2026-07-23`，`start_all.ps1` 已改）：15,790 節點、BOM 91,951、TM32Bom 1,979、BopRule 18／BopSegment 53、YieldValue 416,801；載入 124 秒（匯入 64 秒、全網規劃 5.4 秒、快照 48+ 張表），程序約 1.05 GB。8020 同時還在跑 1.4 GB，靠 Windows 記憶體壓縮撐著；記憶體不夠時先停 8020。
- **環境**：MariaDB 11.8.9 可攜式在 `C:\Users\ginlo\mariadb`（`run_db.ps1 start/stop`，root 密碼在該目錄 `.rootpw`）；應用憑證在 `.env`；database `dbsim`（正式）、`dbsim_test`（pytest）。Windows 的 MariaDB 表名不分大小寫（information_schema 回小寫），欄名也不分（spec 的 `Id` 與主鍵 `id` 同表時 dbstore 存成 `Id_`，`store_tables` 記對應）。
- **硬規則延續**：（8020 已於 2026-10-21 下線）`data/` 裡的 `users.json`、`workbooks.json`、`control*.json` 只是種子（第一次讀時進 DB），之後真相在 MariaDB 的 `files` 表。

- **路線 A 已做（§72.3）**：`dbplan.py` 把每次重算寫成 `plan_run / plan_node / plan_order / plan_event`，有歷史、可 as-of 查；讀取走 `/api/admin/plan/*`，畫面沒加（要一模一樣）。

- **上線（2026-10-20 晚）**：專屬 named tunnel `dbsim`（`C:/Users/ginlo/.cloudflared/dbsim.yml`，UUID 7b1ab419…）→ https://dbsim.haruannu-lab.com/app ；和 8020 的 kinaxis tunnel 分開，重啟互不影響。開機自啟動：Startup 資料夾的 `ai-agents-startup.cmd` 多一行呼叫 `start_all.ps1`（MariaDB → 8030 → tunnel → Adminer）。
- **查 DB**：Adminer 6.1.2 單檔在 `C:/Users/ginlo/adminer`，PHP 8.4.26 可攜式在 `C:/Users/ginlo/php`，`run_adminer.ps1` 起在 http://127.0.0.1:8081（只本機）。查詢範例在 `docs/SQL.md`。

- **2026-10-21 DeltaSim 8020 下線**：使用者決定以 DbSim 架構為主。8020 的 uvicorn 已停、開機不再啟動；`deltasim.haruannu-lab.com` 的 DNS 改指 dbsim tunnel（`dbsim.yml` 第二條 ingress → 8030），舊網址繼續可用，看到的是 DB 版。`C:/Users/ginlo/simengine` 只留作歷史（最後 commit v19.10.1），之後的開發都在這個 repo。

- **2026-10-26 主資料更新（CONTRACTS §73，`master.py`）**：外部作業把資料倒進同庫的 `stage_<表名>`，管理後台「資料更新」分頁預覽／套用成新版本（`master_version`／`master_change`、舊內容進 `hist_<表名>` 帶版號、每表保留版數／天數、每人情境上限 20）。既有情境釘在自己開分支時的版本（`Scenario.pin_cells / pin_hidden / pin_kept`、`base_ver`），清單上看得到落後幾版幾格幾個衝突，按「更新」逐格選 mine／theirs；落後的情境不能提交。重啟還原靠 `refresh`／`update` 事件重播＋重新 apply_pins。操作版說明 `docs/REFRESH.md`，CLI `tools/stage_from_folder.py`，測試 `tests/test_refresh.py`。

- **2026-10-29 屬性規劃 ABP（CONTRACTS §74）＋ MLS 第二階段（§75）**：新輸入表 `AttributeMap`、控制表 `AttributeMapType`、PartType 三欄（attribute_rule／attribute_excess_rule／attribute_flow_to_common）、五張表加 `Attribute1/2`；引擎 `engine/passes/attributes.py`（規則解析、權重、資格、屬性路徑淨算、依屬性沖銷預測），net pass 遇到受限需求或 AttributeRule＝Net 的節點改走屬性路徑；計算表 `AttributeAllotment`、`MLSActivity`；`GET /api/attributes/rules`。MLS：全域開關 PerPart／Use／Ignore、替代來源依 Priority→MLSPreTargetSequence→SecondaryPriority 排序並受 MLSPartSourceLimit 截斷、SourceEffectivityRule、FutureAvailability、MlsDepth 多輪（提高深度會接著搜、降低會丟掉多的輪次）、DemandType.PlanningRule＝Partial＋MlsLatenessTolerance 放棄需求（action `unsatisfied`→shape 轉 unmet）、LoggingRule 記 trials。開關總帳 206 條、150 已實作。測試 `tests/test_abp.py`（10）、`tests/test_mls2.py`（8），test_knobs 探針網路第 12 節。MLS 仍 planned：ShortTermExcess、ScheduledSupplyRule、MLSAllocationRule（Fairshare）、GlobalSetting.MLSSynchronizationRule。ABP 未做：forecast adjustment（沒有共識預測）、PartSource／ScheduledReceipt 上的需求屬性優先、屬性路徑下的池／效期／看板／DaysSupply／MaximumQty。快照缺新表時 `dbstore.reconcile_columns` 補建空表。

- **2026-10-29 情境整列新增＋MLS 展示（CONTRACTS §76）**：`POST /api/scenario/{sid}/rows`（輸入表／控制表整列，控制表限管理員，事件 kind `rows` 可還原）；`tools/mls_demo.py` 建 10 個「MLS展示」情境（mockup MD-* / MD1），8030 上是 s6–s15。**修了 §75 的回歸**：舊控制檔與舊 MariaDB 快照的 `GlobalSetting.multi_level_search_rule = Ignore` 是 §75 前的參考用種子值，§75 起變成真開關會把 MLS 全關；現在控制檔寫 `format: 2`、快照寫 `store_meta.control_format = 2`，較舊的載入時把 Ignore 改回 PerPart（`dbstore.migrate_controls`）。

- **2026-11-04 自建表、SQL 工作表與 MCP（CONTRACTS §77，v77）**：`usertables.py`＋`/api/ut*`、`/api/sql*`、`/api/sqlsheet/*`；worksheet kind `datagrid`（維護表格）與 `sql`（表格／圖表／KPI／可寫回 pivot）；自建表在獨立 DB `dbsim_app`，SQL 用唯讀帳號 `dbsim_ro`，DbSim 資料以 `ref_<表>` 複本讀（只有 s0）。`mcp/dbsim_mcp.py` 標準庫 stdio MCP，23 個工具，接 Claude Code（user scope）與 Cowork（`claude_desktop_config.json`）；帳號在 git-ignored 的 `mcp/.env.mcp`。新機器要先跑一次 `tools/init_db.py`（root）建 `dbsim_app` 與唯讀帳號。已知限制：參考表看不到 what-if 情境；pivot 改合計攤回明細（spreading）未做；`/api/ut/{name}/batch` 寫入時鎖整張表（自建表規模夠用）。設計理由 `docs/superpowers/specs/2026-11-04-dbsim-mcp-app-builder-design.md`。

## 0.1 待辦清單（2026-10-21 盤點，取代原「DB 版還沒做」）

**A. 營運／安全（先做）**
1. 種子帳號密碼仍是預設（admin123 等），網址已對外：改 `.env` 的 `DELTASIM_*_PASSWORD` 或登入後改密碼；考慮 Cloudflare Access 再加一層。
2. 備份：還沒有排程。`mariadb-dump --single-transaction dbsim > dbsim-YYYYMMDD.sql` 排進工作排程器（每天一次），並把 `C:/Users/ginlo/mariadb/data` 整目錄週備份。
3. `plan_*` 歷史無限成長：sample0723 一次整網 run ≈ 1,078,623 筆事件、約 380 MB；每次新世代或第一次 restore 都會再寫一份。要訂保留規則（例如只留當前世代＋最近 N 個 run）並做成工具。
4. `kinaxis.yml` 裡 `deltasim.haruannu-lab.com → 8020` 那條 ingress 已無效（DNS 改指 dbsim tunnel），下次重啟 kinaxis tunnel 時順手拿掉。
5. Adminer 只在本機 8081，沒有密碼以外的保護；不要掛到 tunnel。
6. 部署去向未定：公司 IT 的 VM（64 GB 足夠）或 GCP 彰化；資料是公司內部 BOM／訂單，先問合規。

**B. DB 版本身**
6b. §73 已知限制：歷史與快照存的是 Store（不含提交進 s0 的 overlay）；`row_deleted` 衝突只能 theirs；深層情境不能單獨更新；MariaDB `ALTER TABLE … ADD COLUMN IF NOT EXISTS`（scenarios.base_ver）在 MySQL 8 不存在。
7. `scenario_delta` 是鏡像不是真相（真相是 `events` 重播）；overlay 超過 5 萬格的情境不鏡像。要讓鏡像成為真相得改 restore 走鏡像，並補 commit／discard 的交易語意。
8. 舊世代的快照表在新世代開啟時被覆寫（表名共用）；要保留歷史快照得讓表名帶 load_id（`dbstore.save_store`／`drop_others`）。
9. 管理後台「記憶體」頁（§71）只算 Python 程序；MariaDB 這邊的位元組（`dbstore.storage_report`、`dbplan.stats`）還沒接到畫面（畫面要一模一樣所以沒加，要加就是新的管理頁籤）。
10. 整套 pytest 沒有在一次執行裡跑完過（16 GB 機器分三批跑過，共 904 ＋ 3 個全綠）；在 32 GB 以上的機器跑一次全套。
11. MySQL 8 相容性未測（`JSON_VALUE`、`ON DUPLICATE KEY UPDATE … VALUES()`）；只驗過 MariaDB 11.8。
12. `web/dist` 不進 git；clone 後要 `npm ci && npx vite build`。要改成附 build 產物就拿掉 `.gitignore` 的 `web/dist/`。
13. docs/ALGORITHMS.html 的第 5、10、13 節（需求轉換、MLS、BOP 拆細）只有示意，沒有引擎實跑的範例；補進 `tools/algo_examples.py`。
14. 從 DeltaSim 帶過來的種子檔 `data/control.json`、`users.json`、`workbooks.json` 只在 DB 沒有同名文件時種入一次；之後改了檔案不會再進 DB（真相在 `files` 表）。

**C. 引擎與資料（DeltaSim 時期就排著的，見下方 §13）**
15. §71.2 量到的弱點：`_mrp_index`／`_fc_cache`／`_rows_cache` 每情境各一份（56–77 MB／情境）；優化方向是和父情境共用沒被改到的索引段。
16. §69.9 SNP→TM32 發布、SiteMap 真實對照、BopPolicy AltRule=Ratio。
17. 產能儀表板、OrderPriority 層級的前置時間因子、ConstraintAllocationRule=FairShare、分配日曆。
18. sample0723 做不出共用料／WIP what-if 的兩個主題（資料欄位不夠，不是機制不夠）：要新的匯出欄位。
19. 真實資料的 PartSource FixedLeadTime 全 0、12 張 2024 年過期需求（late 907 天）：資料面議題，不改資料。

---

# HANDOFF — DeltaSim v17（第三波演算法）交接

> 寫給下一個接手的 session（可能是另一個模型）。讀這份就能接著做，不必回頭翻對話。
> 最後更新：2026-10-12。權威規格永遠是 `CONTRACTS.md`；這份只講「現在在哪、接下來做什麼」。

## 1. 現況一句話

`feature/algorithms` 分支上，第零到第三波演算法（`CONTRACTS.md` §61–§64）都已落地：
**830 個測試全綠、前端 tsc 與 vite build 乾淨、v13 黃金摘要未移動**。
第四波是 PPD 訂單流程（§65），規格要等使用者本週提供。

**還沒做的只有兩件事：線上用瀏覽器實測 v17 的新畫面，以及更新那兩份對外交付物。** 詳見第 7 節。

## 2. 怎麼跑這個專案

| 事項 | 指令／位置 |
|---|---|
| 專案根目錄 | `C:\Users\ginlo\simengine`（只有本地 git，**沒有** remote，不要嘗試 push） |
| Python | `C:\Users\ginlo\supplynet\.venv\Scripts\python.exe`（系統 python 沒有 fastapi，一定要用這個） |
| 全部測試 | `cd C:\Users\ginlo\simengine; & "C:\Users\ginlo\supplynet\.venv\Scripts\python.exe" -m pytest -q`（約 3–4 分鐘） |
| 前端檢查 | `cd web; npx tsc --noEmit; npx vite build` |
| 啟動線上服務 | `& "C:\Users\ginlo\supplynet\.venv\Scripts\python.exe" -m uvicorn app:app --host 127.0.0.1 --port 8020` |
| 對外網址 | <https://deltasim.haruannu-lab.com/app>（cloudflared 轉 8020） |
| 健康檢查 | `GET http://127.0.0.1:8020/api/health` → `{"ok":true,"loaded":true,"preset":"medium"}` |

## 3. 硬規則（破了會弄壞使用者的線上系統）

1. **不要在 8020 開第二個 server。** 8020 是使用者對外示範用的，改完 code 要重啟時先確認舊的已經停掉。
2. **不要寫 `data/deltasim.db`、`data/control.json`、`data/users.json`、`data/workbooks.json`。**
   這四個是線上的實際狀態。曾經有 agent 在這裡產生一份 small 資料集，污染了使用者的示範環境，要用 sqlite 手動修回來。
3. **任何需要真的起服務的檢查都走 8021**，並且把每一個狀態檔都導到暫存目錄，寫法照 `tests/test_api_v7.py::env` 的 fixture，
   外加 `DELTASIM_AUTOLOAD=0`。不要在那些 fixture 之外自己 `TestClient(app)`。
4. **機密資料不進對話也不進 repo**：供應商規格檔、PDF、爬下來的內容、租戶憑證都不可以進公開 repo；
   `.env` 已經 gitignore，不要 commit。`data/knobs_catalog.json` 只放開關名稱／型別／可選值／家族／對應我方開關，
   **不放**供應商的說明文字、用途敘述或頁碼。
5. 派子 agent 做事時，上面 1–4 要原封不動寫進每一個 prompt。先前有 agent 沒收到這些規則就出事了。

## 4. 架構地圖（只列接手必須知道的）

```
app.py            FastAPI，約 5,000 行。所有 /api 端點、工作簿、權限（require_owner）
auth.py           登入與角色（admin / am / buod / ppd / planner）
persist.py        SQLite data/deltasim.db（WAL）：loads / scenarios / events / audit
core/scenario.py  情境疊加（overlay delta）與三種 epoch：結構 chain_epoch、輕量 fepoch、決策 depoch
data/registry.py  三層資料表（input / control / calculated）；控制表 schema 由 data/knobs.py 生成
data/knobs.py     ★ 開關註冊表：179 條 KnobSpec（名稱、家族、型別、可選值、預設、讀取者、狀態、中英文、波次）
data/synth.py     合成資料（small / medium / large，seed 42）
engine/mrp.py     Index 建立、plan() 主流程（節點 pass → settle）、pegging / where_used
engine/policy.py  resolve()：五層開關解析（列欄位 → 產品群 profile → 政策控制列 → 單列全域設定 → 註冊表預設）
engine/passes/    prepare / shape / net / explode / global_（capacity・substitution・allocation・mls）/ promise
engine/incremental.py  增量規劃：髒種子 → cone → settle。不變量：增量結果 == 冷啟動結果
engine/calc_tables.py  計算表的物化（PlannedOrder、NodePlan、Allocation、ATP、WhereUsed*…）
web/src/          前端（Vite + React 18 + TS + antd 5 + ag-grid 36 + i18next，零 CDN）
tests/            約 830 個測試；golden/v13_plan_digests.json 是「預設不改變行為」的護欄
```

四個不可動搖的不變量，改引擎時每一次都要重新驗證：

1. **預設＝上一版行為。** 新開關的預設值必須讓計畫結果一模一樣，由 `tests/test_pipeline_golden.py` 的黃金摘要把關。
2. **增量＝冷啟動。** 任何改動後 `IncrementalPlanner` 的結果要等於重算，含三張決策表。
3. **決策即資料。** `ConstraintDeferral`、`SubstitutionDecision`、`AllocationDecision`、`MlsDecision`
   是每個情境的規劃產物，每次 plan 重寫，不進 commit，不可被 what-if 編輯，`/diff` 會跳過。
4. **開關五層解析。** 新開關一定走 `engine/policy.py:resolve()`，不要在 pass 裡直接讀表。

## 5. 第三波（§64）落地狀況

`CONTRACTS.md` §64 的六個主題全部實作完成，對應 24 個開關已從 planned 翻成 implemented：

| 主題 | 檔案 | 開關 |
|---|---|---|
| 承諾 ATP／CTP | `engine/passes/promise.py` | PartType.ATPCTPRule、Part.IncrementalRule、SupplyStatus.AvailableDateLimit、OrderPriority.TwoDatePlanningRule、IndependentDemand.RequestDate |
| 優先序分配 | `engine/passes/global_allocation.py` | OrderPriority.AllocationType、GlobalSetting.AllocationBucket、PartType.SupplyShareRule、Part.SupplyShareFence |
| 配額與客戶池 | `global_allocation.py`＋`prepare.py` | PartType.AllotmentRule、PartType.PoolRule、PartType.PoolFlowToCommon、Part/IndependentDemand/OnHand/ScheduledReceipt.Pool |
| 全階 pegging | `engine/mrp.py` | GlobalSetting.PeggingDepth |
| 簡化 MLS | `engine/passes/global_mls.py` | MultiLevelSearchRule.ProcessingRule／SynchronizationRule、GlobalSetting.MlsCandidates／MlsMaxDemands |
| 看板 | `engine/passes/net.py` | PartSource.KanbanBinQty／KanbanBins、OrderPolicy.DaysSupplyRule |

新端點與新表：`POST /api/scenario/{sid}/atp`、`POST /api/scenario/{sid}/ctp`（舊的 `POST /api/ctp` 保留），
輸入表 `Allotment`，決策表 `AllocationDecision`／`MlsDecision`，計算表 `ATP`／`Allocation`／`WhereUsedDemand`／`WhereUsedSupply`。

**開關總帳：179 條，116 已實作，63 仍是 planned。** 這 63 條不是漏做，是註冊表裡先登記、留給後面波次的：
第一波剩 15 條（前置時間細節、重排程規則、預測消耗日規則…）、第二波剩 17 條（產能排程細則、替代料 BlowThrough、
共產品、效期過期處理）、第三波剩 31 條（分配細則 10、MLS 細則 10、pegging 兩個上限、承諾四條…）。
在 Algorithms 分頁上它們顯示為 planned、沒有決策徽章，使用者看得到但不能期待它生效。
要知道確切清單就跑：

```powershell
& "C:\Users\ginlo\supplynet\.venv\Scripts\python.exe" -c "import data.knobs as K; [print(k.wave, k.family, k.name) for k in K.KNOBS.values() if k.status != 'implemented']"
```

## 6. 已知缺口與尚未驗證的部分

1. **前端的 wave-3 畫面沒有對真後端做過瀏覽器驗證。** `CONTRACTS.md` §64.8 是前端 agent 在後端還沒出貨時寫的，
   裡面對回傳鍵名是「猜的」。後來核對結果：`/api/scenario/{sid}/node` 實際送出 `allocations`、`mls_decisions`、`unmet`，
   和前端猜的一致；`/api/scenario/{sid}/atp`、`/api/scenario/{sid}/ctp` 兩條路徑也都真的存在，所以前端的退回邏輯用不到但無害。
   **還是要實際開瀏覽器看一次** Quote 視窗、明細抽屜的分配／MLS 區塊、Algorithms 分頁的徽章數。
2. **合成資料的產能速率沒校正。** `data/synth.py` 的 `ConstraintAvailable.Rate` 是用未結工單推估的，比計畫實際負載小 15–90 倍
   （small preset 上 10 個限制全部超載）。目前 ConstraintType 預設 LoadOnly 所以不影響計畫，但畫面上的數字很醜。
   校正前先讀 §64.9 最後一段：單純用平均負載的 1.2 倍還是會留下超載桶，而且不能讓 `tests/test_wave2.py` 的
   Constrained 斷言失效（它需要有桶超載才會產生 ConstraintDeferral）。
3. **Capacity／Promising 兩本種子工作簿還沒在線上看過**（v16 時還不存在）。
4. **第一、二波留下的 16 個次要 review 意見**已經在 §62.7／§63.6 記著，沒有一條是 blocker。

## 7. 下一步 task（建議順序）

1. **線上驗收 v17。** 重啟 8020、開 <https://deltasim.haruannu-lab.com/app>，確認：Quote 視窗（ATP 半邊與 CTP 半邊）、
   Balance 明細抽屜的分配與 MLS 區塊、Algorithms 分頁的 planned／implemented 與決策徽章、Capacity 與 Promising 兩本工作簿打得開。
2. **更新兩份對外交付物**（內容已過期，只停在第二波）：
   - 使用者說明文件（Claude Doc）<https://claude.ai/code/artifact/d998a68c-01d6-41ab-b5ac-3601c488d889>：補第三波的新功能章節與截圖。
   - 給老闆的投影片 <https://claude.ai/artifact/Y1LEGsdMri28b8YXiwRibv>：更新 status 與 roadmap 兩頁。
   截圖要用 Playwright，**先讀** `C:\Users\ginlo\.claude\projects\C--Users-ginlo-kinaxis-agent\memory\playwright-mcp-pitfalls.md`，
   那裡記了滑鼠與鍵盤事件會死掉（要改走 React fiber 的 grid api＋native setter）、截圖尺寸陷阱、以及 Claude Docs 的嵌圖流程。
3. **向使用者回報判斷題。** `CONTRACTS.md` §64.9 完整列了第三波自己決定的事項，其中**最需要使用者確認**的是：
   寫成月份的配額（`Allotment.Bucket = "2026-11"`）在週桶下，解讀成「11 月每一週各最多 50」而不是「整個 11 月合計 50」。
   其餘三條較安全但也該提：pegging 向上串接依母單身分而非按比例攤、看板溢出列不展開 BOM、
   承諾端點的輸入驗證改回 400（`qty` 非數值原本是 pydantic 的 422）。
4. **校正 `data/synth.py` 的產能速率**（見上節第 2 點）。
5. **PPD 流程（§65）**：使用者本週會提供訂單類型、交期與要求日、狀態、桶、近期產能的規則。
   先照前三波的做法寫 `CONTRACTS.md` §65，再動 code。
6. **要不要把 `feature/algorithms` 合回 `main` 並打 tag**——這要問使用者，不要自己決定。

## 8. 交付流程（前三波證明有效的做法，建議照用）

1. 先把這一波的規格寫進 `CONTRACTS.md` 成為一節（開關表格、決策表、cone 定義、驗收條件），**然後才寫 code**。
2. 用 Workflow 平行開工：後端與前端各一個 implementer，**檔案所有權切乾淨**（同一個檔案不要兩個 agent 改）。
3. 兩個互相獨立的懷疑型 reviewer（用 schema 回報 findings），blocker／major 再派 fixer，最後一個 verifier。
4. 自己跑完整測試＋tsc＋build，重啟 8020，瀏覽器實測，才 commit。
5. commit 訊息用 `[IO.File]::WriteAllText(path, msg, (New-Object System.Text.UTF8Encoding $false))` 寫檔再 `git commit -F`。
   PowerShell 的 here-string 配 `Set-Content -Encoding UTF8` 會塞進 BOM，標題會多出亂碼。

## 9. 使用者是誰、在意什麼

台積電 IT，正在評估 Kinaxis Maestro，DeltaSim 是自建的對照方案，要拿去跟老闆與使用者（AM／BUOD／PPD 三個組織）說明。
所以：**畫面與文件的說服力和引擎正確性一樣重要**，中文（繁體）是對外語言，術語要對齊 Maestro 的開關名稱，
每一個演算法都要能用 config 開關關掉並回到原本行為。

## 10. 真實資料（Maestro 工作簿匯出）怎麼載入（v18 前置，2026-10-19）

- 匯入器：`data/import_xlsx.py`（`load_folder(store, folder)`）。讀一個資料夾裡每張表一本 .xlsx 的 Maestro 匯出，
  欄名自動去掉 `Mfg::/Core::/Tsmc::` 命名空間與 `.Value`。每一筆被跳過的列都計在 `import.tables[表].skipped[原因]`，不會默默丟。
- 登錄：`data/datasets.local.json`（已 gitignore；範例在 `datasets.example.json`），或環境變數 `DELTASIM_DATASETS=name=path;...`。
  登錄的名字會出現在管理後台「資料集」頁，和合成 preset 分開列（黃金測試釘住 `presets` 只能是 small/medium/large）。
- 資料日：引擎的 `TODAY` 是程序常數，用 `DELTASIM_TODAY=YYYY-MM-DD` 在啟動時覆寫；`/api/state` 的 `dataset_today` 與前端的提示會顯示資料日與引擎日不一致。
  目前線上 8020 以 `DELTASIM_TODAY=2026-07-23` 啟動（Sample 0723 的資料日）。
- 判斷規則（要跟資料負責人確認）：Part.Type `T_MPS→Make、T_Buy→Buy、T_Config→Config、T_Inactive→Inactive`；
  PartSource `Type=Disable` 不載入；IndependentDemand 的開放量 = `TotalBookedQty − ShippedQty`，開放量 0 的列不載入；
  OnHand.ExpiryDate `Future` = 無效期；SNPTimePhasedLeadTimeValue 只取 `Normal_Manuf_CT`。
- Sample 0723 的兩個資料事實：30 萬筆已訂需求全部已出貨（開放量 0），前瞻需求只有 ForecastDetail 1,796 列；
  圖裡 2,610 條回邊全部是「同料件、兩廠區互相移轉」的雙向移轉通道（180 個節點），拓樸排序跳過其中一個方向。
- 控制表照資料裡出現的值自動建列；`data/control.json` 的覆寫只套用在合成 preset（它的 ProductGroup 清單會把真實群組刪掉）。
- 還沒接的匯出表（有資料但無目標表）：Supplier、Source、PartCustomer、HistoricalDemand*、ShiftMonth、SrcPartMappingToSNP、
  Time Phased Yield／TimePhased PartSource Lead Time（Mfg 版）、SNPBOMTree（這張是 BOP 的種子，見 `docs/PLAN-v18-TM32-BOP.md`）。

## 11. 衍生表（§67，v18，2026-10-19）

- 規格：`CONTRACTS.md` §67。純邏輯在 `data/derived.py`（定義檔 `data/derived.json`、快照 `data/derived/<id>.json`，兩者都 gitignore；
  驗證、DAG、`shape_rows`、`publish_rows`、`page_rows`），接線在 `app.py` 的「derived tables (§67)」區段（`_table_meta`、
  `_derived_materialize`、八個 `/api/derived*` 端點、`_derived_after_load`）。registry 的 `LAYERS` 多了 `derived`；i18n 多了 `derived.*`。
- 物化：`_fetch`（來源＋joins＋filter）→ `shape_rows`（group_by／aggregates 或選欄改名，無 `id` 就補列序號）。
  **auto** 快取在 `sc._derived[id]`，stamp 除了契約寫的（epochs、depoch、`id(planner.res)`）還多一段 **overlay 簽章**：
  因為 what-if 改一般數值欄不會動任何 epoch、增量重算也不換 `res` 物件，沒有這段子情境的衍生表不會跟上。
  **manual** 在 s0 算一次存快照，跨情境、跨重載沿用；`status.stale` 只給人看。
- publish（admin）：整表取代基準 Store 的目的輸入表 → `ST.base._bump()`（讓每個情境的 rows cache 失效）→ 丟掉子情境 planner → 基準 `ip.full()` 一次。
  `load_dataset` 末端會依 DAG 順序把所有有 publish 的衍生表灌一遍再 full 一次（回傳 `generate.derived_published`）。
  合成的 `id` 欄不會被當成目的表 `id` 的對應來源，目的 `id` 補 `<衍生表 id>:<序號>`。
- 角色：建／改／刪／重算限 admin 與 planner（am/buod/ppd 403 `derived.planner_required`）；publish 設定與執行限 admin。
  `GET /api/derived` 對 am/buod/ppd 只回 visible 的；`/api/tables` 同樣，admin 看得到並帶 `visible:false`。
- 測試：`tests/test_derived.py`（16 個，沿用 `test_api_v7` 的 fixture；`denv` fixture 把定義檔與快照目錄導到暫存目錄並重設記憶體 registry）。
  跑法：`& "C:\Users\ginlo\supplynet\.venv\Scripts\python.exe" -m pytest tests/test_derived.py -q`。
- 前端（管理後台「衍生表」頁籤、工作表來源選單列入可見衍生表）由另一位 agent 接 `web/`，本節只到 API。

## 12. 圖表類型（§68，2026-10-19）

- 純函式在 `engine/charts.py`：`normalize_viz`、`normalize_chart(ws)`、`build_chart(cols, rows, cfg, viz, default_label=)`、`legacy_series(chart)`。
  `app.py` 的 `worksheet_run` 只接線：在整個過濾後的列集上 `build_chart`，回 `chart`（§68.2 形狀），`series` 仍回舊的第一序列
  （舊磚塊不變；唯一差別是時間型標籤改照標籤排序，前端本來就這樣畫）。`_norm_ws` 儲存時把 `viz` 正規化、`chart` 填預設值。
- 19 種 viz：table、kpi、bar（直）、barh（橫）、line、area、pie、donut、scatter、bubble、combo、waterfall、funnel、treemap、
  histogram、radar、gauge、heatmap、sparkline。資料形狀見 CONTRACTS §68.1；上限：類別 200、序列 12、點 2,000。
- 前端：`ChartWidget.tsx` 依 viz 分派 recharts；`SheetEditor` 的圖形選單分組（Excel 類別），依 viz 顯示 category／series_by／
  measures／x／y／size／bins／stacked／cumulative／top_n／sort／target／secondary／line_series；儀表板所有圖形 viz 走 ChartWidget。
- 測試：`tests/test_charts.py`（純函式 24 條）、`tests/test_charts_api.py`（接線 9 條）。
- 判斷：histogram 的分箱欄位用 `chart.measures[0].col`（前端同時鏡射到 `chart.x`）；series_by 搭多個 measure 時只畫第一個 measure；
  waterfall 預設照標籤排序。

## 13. 未完成項目總表（2026-10-19 盤點，取代 §6／§7 的零散清單）

**A. 版控與交付**
1. v18 工作樹未 commit（27 檔修改＋11 檔新增）。建議三刀：真實資料匯入、衍生表、圖表。
2. `feature/algorithms`（v14–v17＋v18）尚未合回 `main`、未打 tag；`feature/demand-conversion` 無獨有 commit 可刪。**要使用者決定。**
3. 兩份對外交付物停在第二波：使用者說明文件（Claude Doc）、老闆投影片。
4. 瀏覽器實際驗收沒做：v17 的 Quote 視窗、Balance 抽屜分配／MLS 區塊、Algorithms 徽章、Capacity／Promising 工作簿；v18 的衍生表頁籤、19 種圖形、資料集頁。

**B. 真實資料（Sample 0723）**
5. 種子工作表寫死合成節點（Supply Network、BOM Viewer 回 404；`_default_network_part` 只找 `TM32` 前綴）→ 改成資料驅動並在載入時重設。
6. 需求來源待確認：30 萬筆已訂需求開放量全為 0。要不要以 Forecast 當需求、要不要把 TotalBookedQty 載成歷史顯示。
7. 線上尚未建立 `Part.ReferencePart → ProductToEDPart` 的衍生表（只在隔離環境驗過）。
8. 14 張匯出表沒有目標表：Supplier、Source、PartCustomer、HistoricalDemandCategory／Header、DemandType／OrderPolicy／PlanningCalendars 的控制值、
   ShiftMonth、SrcPartMappingToSNP、Mfg 版 TimePhasedYield／TimePhasedPartSourceLeadTime、SNPBOMTree（BOP 種子）、Calendar 主檔。
9. 2,610 條「同料件兩廠區雙向移轉」回邊：拓樸排序跳過一個方向，要定政策。
10. 延遲 907 天的來源沒查：4,848 筆到期日早於資料日的在途、633 筆過期 Forecast、dummy 站點。
11. `data/control.json` 覆寫只套合成 preset；真實資料上改的控制表重載即丟，需要 per-dataset 持久化。
12. TODAY 仍是程序常數（`DELTASIM_TODAY`），切換資料集不會自動換規劃日。
13. 匯入只有整份載入，沒有增刪改／差異更新（計畫書 Phase 4）。
14. 對廠商／sandbox 的三個待確認：要一份 sandbox 現況匯出、0723 匯出的來源、為何 sandbox 的 Planning Sheet 現在只有 OnHand。

**C. 計畫 v18 TM32／BOP（`docs/PLAN-v18-TM32-BOP.md`）尚未開始**
15. Phase 0：等 TM32、BOM、BOP 階層、key tool 範例資料與四個規模數字，回答 Q1–Q7（子件消耗段、規劃顆粒度、節點數、tool 群、產能單位、SNP 退役、良率歸屬）。
16. Phase 1–5：BopStage／ProductRoute 表與資料驅動的段、TM32 主幹翻底、key tool 產能與儀表板、驗證式匯入、效能壓縮。

**D. 引擎與演算法**
17. 63 個 planned 開關：第一波 15（lead_time 4、netting 5、mps_consumption 2…）、第二波 17（產能 8、聯副產品 3、替代 3、效期 2、消耗 1）、
    第三波 31（MLS 10、優先序分配 10、承諾 4、pegging 2、order_policy 2、pooling 1、safety_stock 1、scheduling 1）。
18. 合成資料 `ConstraintAvailable.Rate` 校正（比實際負載小 15–90 倍）。
19. §64.9 四個判斷題待確認（月配額在週桶的解讀、pegging 依身分串接、看板溢出列、承諾端點 400）。
20. PPD 流程 §65，等使用者給規則。
21. 效能：計畫訂單 1,728 B/筆（dict＋現組 ref 字串）→ `__slots__`／欄式可壓 5–8 倍；規劃期間凍結 GC；無並行；5M 節點約 355 GB／50 分鐘。
    基準腳本 bench_scale／bench_warm／bench_delta 還在 scratchpad，未入 `tools/`。
22. 16 個次要 review 意見（§62.7／§63.6），無 blocker。

**E. 衍生表與圖表的後續**
23. 管理後台路由只給 admin，planner 進不了衍生表頁（§67.6 寫 planner 也要）。
24. 衍生表 join 編輯器不支援 mode=first 的排序欄；沒有 `GET /api/derived/{id}`；409 依賴者 payload 形狀未入契約。
25. 圖表：series_by 搭多個 measure 只畫第一個；histogram 分箱欄雙鏡射（measures[0] 與 x）；前端各圖形未在瀏覽器實看。

## 14. TM32 × BOP（§69，v19，2026-10-20）

- 使用者 2026-10-19 給了 TM32 BOM 樣本（`TMSAMPLE_MOCKUP.xlsx`，1,979 列、34 成品）與 `BOP.csv`（18 規則／53 段），放在 `C:/Users/ginlo/Downloads/TM32Sample/`，
  登錄為資料集 `tm32_sample`（`data/datasets.local.json`）。**之後的主資料（良率／前置／產能／需求／供給）都以 TM32 ＋ BOP 段節點名為鍵。**
- 已拍板：廠區先用 SiteMap（使用者之後給對應）；缺規則退回 Service Stage 層級；替代途程第一版走預設（之後加比例分攤）；qty 0 的 INT 為不規劃節點；
  段碼去空白；需求主幹維持現狀，SNP 之後可能退役、TM32 往上收縮成 JDP／CASDP 的對應會由外部給（像現在的 SNPtoJDPtoCASDP）。
- 樣本待問 PDM：`CoWoS-S-BP-Y-TM6-TMVY70` 的 BOM seq 1 寫 BP、csv 寫 CoW；`CoWoS-S-AS-N-TM6-TMUX48`、`CoWoS-L-AS-N-TM6-TMWE84` csv 沒有（只有 Y 版）；
  end part 列的 Technology 為空（AS 規則不在 csv）。
- 還沒做：BopPolicy.AltRule=Ratio（比例分攤）；主資料解析順序（子段 → L1 → 服務段料號 → 規則預設）；BOM 檢視工作表加段別欄；
  SiteMap 真實廠區；TM32 版本（version_no）差異更新；把 TM32 樣本的規模換算到正式量（每成品約 15.5 節點，L2 約 ×1.3）。
- §13 的第 11 項（控制表覆寫只套合成資料）已由每資料集控制檔解決；第 5、6、7、12、13 項仍開著。

### 14.1 與 0723 合併（v19.1）
- 0723 匯出本身就有整套 TM32 BOM（8,801 顆在 `Temp`），橋是 `SrcPartMappingToSNP`；`sample0723` 的登錄多了 `"tm32": [TM32Sample]`，載入即合併（§69.8）。
- SNP → TM32 的對應在樹上是「連結邊」，**不進規劃**。要讓需求從 SNP 流到 TM32（或 SNP 退役後直接 JDP／CASDP → TM32），要再做一個政策把對應發布成 Planning BOM（含比例），這是 §69.9 的題目。
- 0723 的 TM32 料號沒有 PDM 的 47 欄屬性（只有樣本的 527 顆有）；`enrich()` 只補得了 ServiceStage／BopSegment／EndPart。要全量屬性得請 PDM 給整份 TM32 BOM 匯出。

### 14.2 BOP 流程圖（v19.2）
- 使用者給了兩張參考圖（Part vs Site Mapping 的 GB100／Sagitta／Mariana 泳道圖、MI450 cycle time 圖）。流程圖資料全部從樹推出（`_bop_flow`），沒有另存表。
- 同材料判定：PDM 列有 CompType（SRC＝同鏈）；0723 的 TM32 沒有 CompType，用「前 8 碼相同且子件 UoM=WF」的啟發式，之後要改成讀 SNPBOMTree 的 CompType 或請 PDM 給全量 BOM。
- 參考圖上的廠區規則（WF→fab code、BP／CP→DummyMFG、BP-CoW→inhouse BP 站、AS→inhouse／OSAT AS 站）還沒變成 SiteMap 的規則，等使用者給對應表。

### 14.3 產能樣本與 what-if（v19.3）
- 種子腳本在 scratchpad（`seed_capacity_scenario.py`）：載入資料集 → 開新 generation → branch ＋三個 change 事件 → 存 workbooks。要重做就再跑一次（會把舊 generation 歸檔）。
- 順延要看得到，計畫單得切得開：MaximumQty 只有在 OrderPolicy.maximum_usage=Use 時生效（Lot5 政策列）。
- 已知：Constrained 只往「後面有空的桶」推，整段高峰超載又後面沒空就留在 overload 欄；§63.1 的語意。

### 14.4 階層供需報表（v19.4）
- 使用者的三個決定：樹從 CASDP／JDP／SNP 開始（TM32 之後再加、先不給數字）、各層用各層單位並標示、桶先用月。
- 現況事實（dim_probe 2026-10-20）：需求與供給全在 SNP 類；FE／BE 在途有一半掛在不在 SNPtoJDPtoCASDP 對照表的料號（另一產品線的 SoC／CD／PnP 產品碼、帶空格的 SNP 名），往上彙總接不上。
- 要把 TM32 接進來：§69.9（SNP → TM32 分攤）先定。

### 14.5 三個模擬情境（§70，v19.5）
- 使用者要的三個情境各有自己的資料夾（`Downloads/SimScenarios/sim_*`）、控制檔與 what-if；重做：`python tools/sim_scenarios.py make`，
  要在某台機器上看：`DS_ROOT=<copy> python tools/sim_scenarios.py seed <preset>` 再啟動（autoload 會還原情境）。
- v19.6（§70.6）：what-if 種子在 `data/scenario_seeds.py`，`load_dataset` 開新世代時自動建；8020 的管理後台「資料集」切到 sim_* 就會長出
  S1/S2/S3 情境，切回 sample0723 也會重建它的產能 what-if。切換會封存舊世代的手動情境（§46 語意），demo 前先講。
- v19.7（§70.7）：「情境比對」頁 `/app/scenarios/compare?a=&b=`，使用者問「我到底改了哪些」就帶去這頁；差異是淨值不是流水帳，
  決策表用 PlannedOrder.ref／Allocation (node,bucket,demand_ref)／ConstraintDeferral.id 對齊。
- v19.8（§70.8）：使用者要「原本的資料」——8020 載 sample0723，demo 情境做在真實列上（`SEEDS["sample0723"]` 五個：產能×2、前置、良率、需求）。
  種子鍵用業務鍵（`PS:<Part>@<Site>:<Type>`、`D:<Id>`、`SR:<Id>`）。共用料分配與 WIP cycle time 在 0723 做不出來（單一客戶／優先序、無 WIP 列），
  要先補欄位；不要再拿 sim 世界當 demo 主菜，使用者對假資料無感。
- v19.9（§57.3）：Balance 頁在 0723 上「都是 0」是因為前置 0 ＋ 無產能，計畫單補滿一切；現在預設「需求／供給」四列並排，
  0723 的控制檔把 planned_count 設 N（計畫單不算供給）。真實資料的訂單掛在 DC 的 Transfer 列，平衡列是工廠列——orders 欄已改計所有廠區。
- v19.10（§71）：管理後台「記憶體」頁籤 `/app/admin/memory` 給老闆看「in-memory ＋ delta」。數字會誠實地露出弱點：資料 delta 是 KB，但 `sc._mrp_index`／`_fc_cache`／
  `_rows_cache` 每個情境各一份（0723 上每分支 56–77 MB，佔分支八成），所以省的是 5–6 倍不是千倍。要再往下省，先做「分支沒碰到的表
  共用父情境的索引段」（`Index.onhand`、`yields` 最肥）。控制表改動會標整張圖 dirty，那種情境的規劃結果 182 MB（重算的代價，不是複製）。
  量測是「估算先回、精確值背景補」：取樣估算會高估，看到「精確值計算中」要等 10–20 秒再唸數字。
- 情境三的開關是新的（SupplyType.LeadTimeRule ＋ SupplyStatus.LeadTimeFactor）；真實資料要用，WIP 在途單得帶 StartDate 與急件等級（Status）。
- 分配模式的缺口不會出現在 late_orders（只在 Allocation／unmet），KPI 口徑要跟使用者講清楚。
