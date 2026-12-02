# DeltaSim 版本與 Git 節點對照

整理日 2026-10-19。來源：`git log --all`（44 個 commit）、`CONTRACTS.md` 各版追加契約、`HANDOFF.md`。
所有 commit 都在本機 repo `C:\Users\ginlo\simengine`，沒有 remote。

## 分支與標籤

| 名稱 | 指向 | 說明 |
|---|---|---|
| `main` | `189992b`（v13） | v1–v13，36 個 commit |
| `feature/algorithms` | `bc6246d`（v17）＋未 commit 的 v18 | v14–v17 的 8 個 commit，是目前工作分支，**尚未合回 main** |
| `feature/demand-conversion` | 與 main 同 | 沒有獨有 commit，可刪 |
| tag `baseline-v11` | `5068e81` | i18n 完成的基線 |
| tag `baseline-v13` | `189992b` | 演算法工作開始前的基線；黃金摘要 `tests/golden/v13_plan_digests.json` 以它為準 |

## 版本總表

| 版本 | 日期 | Commit | 契約章節 | 一句話 |
|---|---|---|---|---|
| v1 | 10-08 | `424a26e` `eae9113` `fdced0d` | §1–9 | in-memory 欄式儲存＋delta 情境＋MRP／增量／CTP 的 PoC，掛上 cloudflared |
| v2 | 10-08 | `2e14933` `f07e941` `be21907` `7149771` `cf32a95` `f2e9e18` | §10–13 | 併行規劃：情境擁有者、parent-wins 傳遞、技術架構頁 |
| v3 | 10-08 | `36527c5` `6aa9f4b` `cc447d2` `2f26d2f` | §14–20 | 客戶需求落地、CASD 天花板、實單沖銷、需求轉換頁（189 tests） |
| v4 | 10-08 | `ea750a0` `0dc9952` `7780e4d` | §21–25 | 輸入／控制／計算三層資料分類、常駐 Control 層、資料瀏覽頁 |
| v5 | 10-08 | `f155637` `750b1ce` `b318baf` `e2a077c` `d5b1f14` | §26–30 | 輸入模型對齊廠商 Data Spec、Workbook／Worksheet 儀表板、專業化外觀（257 tests） |
| v6 | 10-09 | `b1fde0b` `d9b4734` `3ba7ca6` | §31–33 | React＋AG-Grid 工作區、多維樞紐端點、What-If 比對 |
| v7 | 10-09 | `1b414b8` `89ddf2e` `1cb9596` | §34–40 | 正式系統：Salesforce 式前端、登入與五種角色、工作簿驅動模擬、管理後台 |
| v8 | 10-09 | `c9f7817` `3554db6` | §41–45 | 供應網路圖、工作表 join、樞紐分析（crosstab） |
| v9 | 10-09 | `ce87e37` | §46–48 | SQLite 事件日誌持久化、重啟自動還原、歷史查詢 |
| v10 | 10-09 | `d7dccbd` `2cfced4` | §49–51 | 進階 join（一對多／彙總、預覽）、BOM 檢視 |
| v11 | 10-09 | `5068e81` ★tag | §52–53 | 英文預設、繁中可切（前後端 i18n） |
| v12 | 10-10 | `5167275` `a783f64` | §54–59 | Demand Conversion（AM）與 Balance Check／CASD（BUOD） |
| v13 | 10-10 | `189992b` ★tag | §60 | Product Group balance profiles；main 的現況 |
| v14 | 10-10 | `1a5f0ea` `b431958` `7f591f1` `fded91d` `27f1273` | §61 | 演算法骨架：pass 管線、五層政策解析器、179 個開關登錄簿 |
| v15 | 10-10 | `a13f1ea` | §62 | 第一波：節點內規則（前置時間、安全庫存、批量、預測消耗…） |
| v16 | 10-10 | `bb97e70` | §63 | 第二波：產能、替代料、聯副產品、效期 |
| v17 | 10-12 | `bc6246d` | §64 | 第三波：ATP／CTP、優先序分配、配額池、全階 pegging、簡化 MLS、看板（830 tests） |
| v18 | 10-19 | `0f20637` `8063653` `c9ee153` ★tag | §67–68 ＋ docs | 真實資料匯入、資料集登錄、TODAY 可覆寫、衍生表、19 種圖表（884 tests） |
| v18.1／18.2 | 10-19 | `6df447f` `40cce10` | §67–68 補遺 | 衍生表一對多取第一筆、單筆端點、planner `/derived`；圖表尺寸與中文代碼修正 |
| v19 | 10-20 | （見 git log） | §69 | TM32 × BOP：BopRule／BopSegment／TM32Bom、Part 7 欄、BopPolicy／SiteMap 控制表、TM32 匯入器、拆細展開器、每資料集控制檔、`/bop` BOM × BOP 結構頁（896 tests） |
| v19.5 | 10-20 | （見 git log） | §70 | 三個模擬情境：plain 資料集匯入器、SupplyType.LeadTimeRule 實作 ＋ SupplyStatus.LeadTimeFactor、共用料／共用機台／WIP cycle time 三個世界與 what-if（908 tests） |
| v19.6 | 10-20 | （見 git log） | §70.6 | 資料集附帶 what-if 情境：切換到 sim 世界時自動長出 S1/S2/S3 情境，sample0723 的產能 what-if 也登錄為種子（909 tests） |
| v19.7 | 10-20 | （見 git log） | §70.7 | 情境比對頁：任選兩情境看指標差、設定淨差異（誰改的）、三張決策表逐列對齊（910 tests） |
| v19.8 | 10-20 | （見 git log） | §70.8 | 8020 切回 sample0723；what-if 情境改做在真實列上（產能×2、前置、良率、需求），種子鍵可用業務鍵（911 tests） |
| v19.9 | 10-20 | （見 git log） | §57.3 | 供需平衡：預設「需求／供給」四列並排、orders 計所有廠區、sample0723 計畫單不算供給 |
| v19.10 | 10-20 | （見 git log） | §71 | 記憶體分布儀表板（管理後台「記憶體」頁籤）：基準一份、每情境只多 delta／自算節點／指標表／快取，整份複製 vs 實際；揭露索引快取仍是每情境一份（4 tests 新增） |
| v20-db | 10-20 | （見 git log） | §72 | DbSim：DeltaSim 完整搬到 MariaDB（persist／Store 快照／delta 鏡像／JSON 文件表），畫面與操作不變 |

## 各版內容

### v1 PoC（2026-10-08）
- `424a26e` 31 檔 9,451 行：`core/store.py`（dict-of-lists 欄式表、`id_index`）、`core/scenario.py`（overlay 以 (table, col) → {idx: value}、三種 epoch）、
  `core/graph.py`（BOM＋Transfer 相依圖與拓樸序）、`engine/mrp.py`（單節點淨算、全量計畫）、`engine/incremental.py`（髒節點錐體重算，增量＝冷啟動）、
  `engine/ctp.py`、`data/synth.py` 三種 preset、FastAPI API、靜態頁。
- `eae9113` CTP 先建基線再插單；`fdced0d` cloudflared（deltasim.haruannu-lab.com）。

### v2 併行規劃
- 情境擁有者、母情境變動往下傳（parent-wins）、併行演練端點、`/api/arch`；UI：併行規劃頁、技術架構頁（分層／what-if 生命週期／三機制／限制）。

### v3 客戶需求與 CASD
- 新增 CustomerDemand／ProductToEDPart 兩張輸入表、`engine/demand.py` 轉換與沖銷、CASD 天花板、需求轉換頁；agent 獨立寫的 39 項等價性測試，總數 189。

### v4 三層資料
- 表分三層：input（上游餵）、control（常駐可調、驅動引擎）、calculated（引擎算出、當表查）；資料瀏覽頁可搜尋排序翻頁、控制表線上編輯。

### v5 對齊規格與工作簿
- `data/schema.py` 改成廠商 Data Spec 的表名與欄名（27 檔）；Calculated 加 DependentDemand；registry 加規格對照；
  Workbook／Worksheet 可拼貼儀表板；春日藍調色盤、密集格線；測試遷移完成 257。

### v6 React 工作區
- `/api/scenario/{sid}/pivot`（料號×廠區 列 × 時間桶 欄）與 compare；`web/` Vite＋React 18＋AG-Grid；`docs/ARCHITECTURE.md`。

### v7 正式系統
- `1b414b8` 76 檔：登入（token＋cookie）、角色 admin／planner／am／buod／ppd、情境記錄頁、四個 KPI、工作簿／工作表／儀表板 v2、管理後台端點、前端重寫。
- `1cb9596` 審查確認的七項缺陷修正。

### v8–v10 工作表能力
- v8 供應網路（上下 N 階）、工作表 join、crosstab；v9 `data/deltasim.db` 事件日誌、重啟還原、稽核／變更歷史查詢；v10 進階 join（first／expand／aggregate、預覽、建議）、BOM 檢視。

### v11 國際化
- 英文為預設、`Accept-Language` 含 zh 切繁中；後端 `i18n.py` 訊息目錄、前端 i18next；種子名稱一次性改英文。tag `baseline-v11`。

### v12–v13 公司流程第一步
- v12：詞彙與階層（SNP／JDP／CASDP／TM6／CPN）、CustomerDemand → DemandAllocation 轉換（AM）、Balance Check／CASD 表（BUOD）、角色導覽。
- v13：Product Group balance profiles（每群一組 forecast categories／FE types／on-hand types 等），`default` 列保證行為不變。tag `baseline-v13`。

### v14–v17 演算法三波（分支 `feature/algorithms`）
- v14 `27f1273` 35 檔 9,947 行：`engine/passes/`（prepare／shape／net／explode／global）、`engine/policy.py` 五層 resolve、`data/knobs.py` 179 個開關、
  Algorithms 頁；四條不變量：預設重現前版（黃金摘要）、增量＝冷啟動、決策即資料、所有開關走 resolve。
- v15 第一波：節點內規則（lead time、安全庫存政策、批量、預測消耗、時間柵欄、時相良率／前置）。
- v16 第二波：產能（Constraint／ConstraintAvailable／SourceConstraint，LoadOnly／Constrained 推遲）、替代料、聯副產品、效期。
- v17 第三波：ATP／CTP 承諾、優先序分配、配額池、全階 pegging、簡化 MLS、看板；`HANDOFF.md` 交接文件。開關 116 implemented／63 planned。

### v18（2026-10-19，工作樹，未 commit：27 檔修改＋11 檔新增）
- 真實資料：`data/import_xlsx.py` 讀 Maestro 工作簿匯出（每筆跳過都有原因）、`data/datasets.py` 資料集登錄（`datasets.local.json`，gitignore）、
  `DELTASIM_TODAY` 覆寫規劃日、管理後台資料集頁多「真實資料」選項。Sample 0723 已載入線上。
- §67 衍生表：`data/derived.py`＋app 端點八支，join／過濾／聚合存成新表、可疊、auto／manual 更新、可見性、publish 進輸入表；前端 DerivedTab。
- §68 圖表：`engine/charts.py` 純函式，19 種 viz，Excel 資料形狀；前端 ChartWidget 分派、SheetEditor 圖形設定。
- 文件：`docs/PLAN-v18-TM32-BOP.md`（下一步計畫書）、CONTRACTS §67–68、HANDOFF §10–12。測試 884。

## 待決定
- `feature/algorithms` 何時合回 `main` 並打 tag（HANDOFF §7 第 6 點，需使用者決定）。
- v18 的 commit 切法建議分三個：真實資料匯入、衍生表、圖表，各自可回溯。

### v19 TM32 × BOP（2026-10-20，CONTRACTS §69）
- 資料：`BopRule`／`BopSegment`（BOP.csv）、`TM32Bom`（PDM 匯出原樣 47 欄）、`Part` 新增 ServiceStage／BopSegment／BopRule／Technology／MaterialCategory／CompType／EndPart；
  控制表 `BopPolicy`（split_level／alt_rule／alt_default）、`SiteMap`（site_type → 廠區）。
- 匯入：`data/import_tm32.py`（資料夾含 `end_part_id` 的 xlsx ＋ `bop_rule` 的 csv 即為 TM32 資料集；finished goods 列只標 EndPart；Non-TSMC Made → Buy；
  qty 0 INT → Inactive；父 EA ← 子 WF 除以 gross_die；WF 段落在 wf_fab_code；每筆跳過都計數）。
- 展開：`engine/bop.py`（`chain()` 依 BOP 層級產生段鏈並合併相鄰重複；`expand()` 把 L1 段節點改成 L2／L3 鏈、子件掛第一子段、消費者接最後子段）。
- 控制檔：每個資料集自己的 `data/control.<name>.json`；重載先讀 SiteMap／BopPolicy 給匯入器。
- API：`/api/bop/endparts`、`/api/scenario/{sid}/bop/tree`（`split` 預覽）、`/api/scenario/{sid}/bop/node`、`/api/bop/rules`。
- 前端：`/bop` 頁（成品搜尋、拆細層級、樹、節點卡、BOP 規則段鏈、來源／產能／良率／前置、原始列）。
- 樣本事實：527 節點／34 成品／18 條規則；BOM 引用而 csv 缺的規則 2 條；TMVY70 的 L1 與 csv 不一致。

### v19.1 TM32 ↔ SNP 合併（2026-10-20，CONTRACTS §69.8）
- `SrcPartMappingToSNP` 成為輸入表；資料集可登錄 `tm32` 資料夾，載入時以合併模式疊在 Maestro 匯出上（同名料號沿用匯出廠區、只補屬性；已有的邊不重複）。
- `data/merge_tm32.py`：層級判定（CASDP／JDP／SNP／TM32／Buy）與補欄（ServiceStage 由 SNP 名推、BopSegment 由後綴、EndPart 為 TM32 子圖的 AS／FT 根）。
- BOM × BOP 頁：根節點種類（成品／SNP／JDP／CASDP）、層級籤、SNP 底下列出對應的 TM32 來源料號（連結邊，只顯示不規劃）、節點卡的主幹對應區。
- sample0723 現在登錄了 TM32 樣本資料夾，是預設的合併資料集。

### v19.2 BOP 流程圖（2026-10-20，CONTRACTS §69.10）
- `GET /api/scenario/{sid}/bop/flow`：從 BOM 樹推出「一材料一泳道」的流程圖資料（泳道、方塊欄位、合流邊、買進料掛在方塊上），`split` 與樹同義。
- BOM × BOP 頁下方新增 SVG 流程圖：方塊＝service stage／BOP 段、合流箭頭＝子材料在該段被疊上、廠區在方塊下、拆細層級共用。

### v19.3 需求讀法、種子修復、產能樣本（2026-10-20，CONTRACTS §69.11–69.13）
- sample0723 以 `booked_future` 讀需求（5,622 張單），儀表板 KPI 與計畫單有數字了；過期預測不載。
- 網路／BOM 種子資料驅動並自我修復（只修合成資料殘留與換資料集的情況）。
- TM32 資料夾的 Capacity.xlsx：key tool、速率、負載係數、需求、來源主資料；流程圖泳道顯示 material category 1／2／3。
- 產能 what-if 情境「CoW 貼合機降載 → 受限規劃」以事件種入正式資料庫（重啟重播）；Capacity 工作簿多了使用率熱力圖與順延表，總覽儀表板多一塊熱力圖。

### v19.4 階層供需報表（2026-10-20，CONTRACTS §69.14）
- `GET /api/scenario/{sid}/hbalance`：CASDP → JDP → SNP 巢狀的供需平衡，數字與 /balance 同層相同，每節點帶單位。
- 新頁 `/hbalance`「階層供需」：根節點種類／搜尋、月數、量值切換、元素列開關；各層單位籤。

### v19.5 三個模擬情境（2026-10-20）
- `data/import_plain.py`：schema 表名當工作表名的 plain 資料集；`State.load` 多一個分支。
- `SupplyType.LeadTimeRule` 由 planned 改 implemented（shape pass 的 `receipt_date`）；新開關 `SupplyStatus.LeadTimeFactor`；probe 網路加一筆 WIPX 在途單。
- `tools/sim_scenarios.py`：三個世界（共用基板、CP tester 共用、WIP 急件等級）的資料、控制檔、what-if 種子與報表；`tests/test_sim_scenarios.py` 5 tests。
- 投影片：三個情境的支援方式與最佳化（截圖來自 8021 驗證副本）。

### v19.6 資料集附帶 what-if 情境（2026-10-20，CONTRACTS §70.6）

- `data/scenario_seeds.py`：三個模擬世界的 what-if（S1-a/b/c、S2-a/b/c、S3-a/b）與 sample0723 的 §69.13 產能 what-if 搬到一張表。
- `load_dataset()` 開新世代時自動建這些情境（走 live cell path、記事件），所以管理後台切換資料集就能直接 demo；同資料集重啟仍是事件重播。
- `tools/sim_scenarios.py seed` 變成 `load_dataset(restore=False)` 的薄包裝。測試 909。

### v19.7 情境比對（2026-10-20，CONTRACTS §70.7）

- `/api/scenario/{a}/diff?vs={b}` 擴充：雙向淨差異 cells（side a／b／both）、KPI a／b／delta、PlannedOrder／Allocation／ConstraintDeferral 以鍵對齊的差異。
- 新頁 `/app/scenarios/compare`，情境清單與紀錄頁加「比對」入口。測試 910。

### v19.8 真實資料上的 what-if 種子（2026-10-20，CONTRACTS §70.8）

- 8020 從 sim_share_component 切回 sample0723（世代 9 → 10），三個模擬世界仍可在管理後台切。
- `SEEDS["sample0723"]` 五個情境：CoW 降載受限、受限＋加班、封測前置 14 天、重佈線良率 0.9、7/28 booking ＋20%。
- `app._seed_key` 支援業務鍵 `SR:`／`D:`／`PS:<Part>@<Site>[:<Type>]`，種子不再綁匯入時的列 id。測試 911。

### v19.9 真實資料上的供需平衡（2026-10-20，CONTRACTS §57.3）

- Balance 頁預設量值改為「需求／供給」：每節點四列（需求／供給／計畫單／結餘），合計列同。
- `orders` 欄計料號所有廠區的訂單；`data/control.sample0723.json` 讓 0723 的計畫單不算供給。

### v19.10 記憶體分布儀表板（2026-10-20，CONTRACTS §71）

- `core/memstat.py` ＋ `GET /api/admin/memory`（admin）：每情境拆成資料 delta／自算節點（與父情境不同物件的 NodeResult）／指標表／索引快取／相依圖；程序 RSS；整份複製的反事實。
- 管理後台新頁籤 `/app/admin/memory`：KPI、組成橫條、每情境堆疊條與明細、整份複製 vs 實際、資料表前 10 大、量測方法；5 秒自動更新。
- sample0723 實測（精確值）：資料 delta 每情境約 1 KB、規劃結果 0.5–3 MB，但引擎索引每情境 56–77 MB——頁面如實顯示，列為下一個優化。估算先回、精確值背景補。`tests/test_memory_api.py` 4 tests。

### v20-db 資料庫版（2026-10-20，CONTRACTS §72）

- `persist.py` 改寫成 MariaDB（函式與回傳不變）；`dbconn.py` 連線與 `.env` 憑證。
- `dbstore.py`：載入時把 Store 每張表寫成 MariaDB 表（`idx`、`_types` 保證逐格還原），重啟只從 DB 讀；`scenario_delta` 鏡像情境 overlay。
- `dbfs.py`：users／.secret／workbooks／control／derived 文件改存 `files` 表，模組程式碼只換常數。
- `tools/smoke_db.py`、`tools/init_db.py`、`run_db.ps1`（可攜式 MariaDB 11.8.9，port 3307）、`run.ps1`（port 8030）。
- v20-db.1：路線 A 規劃結果落地（§72.3）：`dbplan.py`、`_record_plan` 鉤子、`/api/admin/plan/*`、`tests/test_dbplan.py` 3 tests。
- v20-db.2：private repo（github.com/ginlo0628/dbsim）：docs/GUIDE.md 完整指南、docs/ARCHITECTURE-C4.md（C4／ER／流程）、.env.example；真實資料集的 what-if 種子移到 git-ignored 的 data/scenario_seeds_local.py，文件中的真實料號改成占位。
- v20-db.3：AGENTS.md（給 AI 助理的專案說明：硬規則、檔案地圖、常見任務做法、讀取順序、名詞對照）、CLAUDE.md、.github/copilot-instructions.md；docs/ALGORITHMS.html；8030 載 sample0723；8020 退役。
- v20-db.4：§56.4 CD→JD 轉換規則（engine/cdjd.py）：客戶 In/Out、前置位移、尾端推月（固定／SNP LT）、Actualization、發布按天拆、RHJD 複寫；8 個 ConversionPolicy 開關預設 Off；Customer.InOut 欄；tests/test_cdjd.py。
- **v20-db.6**（2026-10-22）衍生表資料來源追溯：`GET /api/derived/{id}/lineage`（§67.8，定義層、欄到欄）、`DerivedLineage.tsx` 關聯圖（點欄位亮整條鏈＋底部路徑條）；儀表板圖表套 achromatic ledger（方角長條、直線無點、只留基線、序列色改為資料藍＋墨色＋灰、KPI 26px/400）；8030 上建了三層範例鏈 dv_demo_*。
- v20-db.5：前端改版（CONTRACTS §40.2、docs/UI-STYLE.md）：taste-skill「achromatic ledger」風格；介面去色、主要按鈕近黑、KPI 改分格條、頁首去卡片與圖示方塊、全站無靜止陰影、內文 14px、手機版頁首與導覽收合；tools/ui_inspect.py 可登入後跑檢查器。只動 web/，引擎與 API 不變。

### v77 自建表、SQL 工作表與 MCP（2026-11-04，CONTRACTS §77）

- `usertables.py`：自建表放在獨立資料庫 `dbsim_app`（不碰引擎）；建表／改欄／刪表、業務主鍵＝UNIQUE、`_id` 實體主鍵；
  批次寫入（整批驗證、一格錯整批不寫、樂觀鎖、主鍵看最終狀態並排寫入順序、lookup 檢查）、整批改（設值／加減／乘／清空）、
  xlsx／csv 匯入（UTF-8／cp950、`_delete` 欄）與 xlsx 匯出、批次紀錄與復原（被改過拒絕）。
- SQL 工作表 kind `sql`：只能一句 SELECT（守門＋唯讀帳號 `dbsim_ro`＋READ ONLY 交易＋20 秒＋5 萬列）；DbSim 資料以 `ref_<表>`
  參考複本讀（s0、資料戳記變才重抄）；表格／§68 圖表／KPI／§43 pivot，pivot 值宣告 `edit` 且維度＝目標表主鍵、每格 1 列時可寫回。
- 維護表格 kind `datagrid`；`/api/ut/*`、`/api/ut-batches/*`、`/api/sql/*`、`/api/sqlsheet/run|write`。
- `dbconn.create_database` 一併建 `<DB>_app` 與唯讀帳號（`tools/init_db.py` 重跑一次即可）。
- `mcp/dbsim_mcp.py`：標準庫 stdio MCP（23 個工具，含一次建好整個小系統的 `apply_app_spec`），接 Claude Code 與 Cowork。
- `app.py` 小重構：`_fetch` 的篩選排序抽成 `_filter_sort`、crosstab 計算抽成 `_crosstab_compute`（行為不變，v7–v13 測試全綠）。
- 測試：`tests/test_usertables.py` 36、`tests/test_mcp.py` 7。

### v78／v79 往上算與釘對（2026-11-09，CONTRACTS §78、§79）

- §78：Transfer 來源規則；淨算之後由下往上推每張單的可交日（`engine/available.py`，不改計畫）；依 owner 篩選的全階釘對；`/promise` 頁。
- §79：改期的在途單、往上算裡的產能、拆段與公平分、準時重分配；母情境的改動帶到子情境。
- 測試：`tests/test_available.py`。

### v80 CD to JD 工作區（2026-12-01，CONTRACTS §80）

- `/cdjd`：客戶需求換算成 JD（對照、依比例拆、換算片數、審核、分版送出），只用 §77 的自建表 `cdjd_*`，後端沒有新增端點。
- 換算邏輯在瀏覽器端 `web/src/pages/cdjd/logic.ts`，沒有自動測試（`tests/test_cdjd.py` 測的是 §56.4 的 `engine/cdjd.py`，不是這一頁）。

### v81 前端 Ant Design 風格（2026-12-01，CONTRACTS §81）

- 介面風格可切換：`antd`（預設，左側選單）與 `ledger`（原本的風格）；`web/src/app/ui.ts`，網址 `?ui=antd|ledger`。

### v82 工作表資料來源追溯、深色側欄、品牌名稱（2026-12-01，CONTRACTS §82）

- `GET /api/worksheets/{id}/lineage`、`GET /api/worksheet-lineage`：只讀定義，推出工作表背後的每一層（表、衍生表、SQL 的各段）。
- 工作簿分頁列的「Data lineage」抽屜（`SheetLineage.tsx`）。
- 側欄可切換深淺色；產品名稱改為 SCM 2.0 Platform；「BOM × BOP」改名 Planning BOM Explorer；選單分組 Demand to Support。

### v83 只留 SCM Planning BOM、CASD 擺放位置（2026-12-01，CONTRACTS §83）

- 畫面上 SNP 改叫 SCM Planning BOM，JDP／CASDP 兩層拿掉（資料表、欄名、舊 API 不變）。
- CASD 擺放設定（`data/casd_place.py`，文件 `casd_placement.json`）：每個規劃群組把 CASD 擺在哪幾段，可多段；引擎不讀。
- `GET/PUT /api/casd/placement`；`balance?level=CASD|PBOM`；`hbalance?kind=pbom`；樹與流程圖的 CASD 標記。
- 測試：`tests/test_casd_place.py`。

### v84 Planning BOM Explorer 看得出每一顆在哪一段吃 CASD（2026-12-01，CONTRACTS §84）

- 來源料號讀它所屬項目的 CASD；`/bop/tree` 回應多 `casd` 摘要；`/api/bop/endparts` 每筆帶 `casd`／`pgroup`，支援 `casd=with|without`、`stats=true`。
- 頁面：樹上方的摘要、根節點下拉的 CASD 標示、最下方「每一顆在哪一段吃 CASD」清單。
- 新手導讀：`docs/ONBOARDING.md`。

### v85 從 SCM Planning BOM 進來時只看項目、不分 site（2026-12-01，CONTRACTS §85）

- `/bop/tree`、`/bop/flow` 多 `view=items`：沒有 BOM 的列取生產它的那一列的 BOM（沿 transfer），不掛來源料號，項目帶段名。
- 同一顆料在別的 site 的列算同一個項目，CASD 標記、段別、群組都跟著；`kind=pbom` 的清單改用同一套走法。
- 流程圖的項目檢視：一種料一條泳道、箭頭上標用量、支線從上游排起；End part 入口不變。
- `dbconn` 在 pytest 執行中拒絕連到設定的資料庫（當天有一支放錯位置的測試把 small 載進正式資料庫，已還原）。

### v86 Admin 多一個「資料庫表」分頁（2026-12-02，CONTRACTS §86）

- `/admin/dbschema`：兩個資料庫的每一張 MariaDB 表——用途、哪支程式什麼時候建、資料庫現在的 DDL；可以複製單張、複製篩選到的整批，或複製建資料庫與帳號的語句。
- 新模組 `dbcatalog.py`：固定表的用途寫在 `FIXED`；依資料產生的表（快照、`stage_`、`hist_`、自建表、`ref_`）給命名規則與樣板，用途取自 registry 或自建表自己的說明。
- `GET /api/admin/dbschema`（admin）。DDL 來自 `SHOW CREATE TABLE`，表名換回程式用的大小寫；密碼只給佔位字。
- 新增一張固定表而沒有寫用途，測試會不過。

### v86.1 給 AI 讀的專案全貌與歷史緣由（2026-12-02）

- 新文件 `docs/AI_CONTEXT.md`：現在是什麼、怎麼運作、七個階段各自為什麼做與留下的痕跡、20 條刻意的決策與理由、
  同一件事有兩套的地方、每份文件是哪個年代寫的、舊名字對照、依任務該讀什麼（含 `CONTRACTS.md` 節號地圖）、
  使用者決定過的與開發時的假設、驗證到哪裡、確認 AI 讀懂的五個問題。不寫公司名稱、真實資料與密碼。
- `README.md`、`AGENTS.md`、`CLAUDE.md`、`.github/copilot-instructions.md`、`docs/ONBOARDING.md`、`HANDOFF.md` 指向它。
- `AGENTS.md` 過時的數字改掉：`app.py` 約 8,900 行、147 個端點；開關 208 條；快照表約 50 張。
- 只有文件，程式沒有動。

### v86.2 給 AI 讀的供應鏈規劃導讀（2026-12-02）

- 新文件 `docs/SUPPLY_CHAIN_PRIMER.md`：把 2026-11 的新人導讀投影片（三堂、十章、69 頁）改寫成文字。圖改成表格和文字；
  每一節標明來源（口述、整理、通用、示範）；另外收了買車比喻對照、算法彙整、已是共識／還在討論／等確認、名詞表、
  確認 AI 讀懂的題目與答案。數字都是示範；不寫公司名稱、真實資料與系統架構。
- `docs/AI_CONTEXT.md` 第 9 節加「業務導讀和這個專案的對照」：導讀的章對到哪幾節規格、規格裡沒有的東西、
  同一個字在兩邊意思不同的地方（MPS、Netting）。
- 第一段的正式名稱確認是 Demand to Support（投影片上的 Demand to Supply 是聽寫時記錯的），導讀已照改。
- `README.md`、`AGENTS.md`、`docs/ONBOARDING.md` 指向它。只有文件，程式沒有動。
