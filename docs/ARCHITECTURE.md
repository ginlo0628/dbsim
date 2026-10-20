# DeltaSim 正式系統架構

**從 PoC 到可上線系統：架構、資料模型、前端、交付階段與風險**

> 讀者：要據此決定預算與人力的資深企業架構師。
> 立場：每一個主張都要能指回本 repo 裡量到的數字或寫好的程式；通用的企業架構建議
> （「用 Go／Java、Redis、ClickHouse、微服務」）在這份工作負載上哪裡對、哪裡錯，逐條說明。
> 介面以 [`../CONTRACTS.md`](../CONTRACTS.md) 為準（含〈追加契約 v6〉〈v7〉），設計理由在
> [`DESIGN.md`](DESIGN.md)，能力邊界在 [`../README.md`](../README.md) 第 7 節，v7 正式系統的使用者視角在 README 第 0 節。
> 本文不重複那四處，只處理「怎麼把它變成系統」。§1.7 與 §3 寫的是 v7（`1b414b8`、`89ddf2e`，2026-10-09）已經在跑的東西；
> §0 的量測數字仍是 `b1fde0b` 當時量的，引擎沒有變，所以沒有重量。

---

## 0. 數字從哪裡來

本文裡的每個數字都帶一個標記：

- **【實測】**：2026-10-09 在本機重跑的量測，repo 版本 `b1fde0b`，`large` preset、`seed=42`
  （對齊廠商 sandbox 實查量級）。機器：Intel 第 12 代桌上型 CPU（12 執行緒）、15.8 GB RAM、
  Windows 11 26200、Python 3.12.10。單執行緒，無其他負載。量測方式在文末附錄。
- **【既有】**：README／`/arch`／`/bench` 頁已經報過、本文直接引用的數字或論證。
- **【估算】**：還沒量、依量級推的數字。估算就寫估算，不混進實測裡。

| 項目 | 數值 | 標記 |
|---|---|---|
| 資料量 | Part 13,020（＝節點數）、PartSource 13,758、BillOfMaterial 84,048、IndependentDemand 19,984、ForecastDetail 9,440、ScheduledReceipt 8,000、OnHand 11,971、Site 26、Calendar 400、Customer 38、ProductToEDPart 120；合計 160,814 列（含控制表 9 列） | 實測 |
| 相依圖 | 13,020 節點、84,848 邊、0 個環被跳過 | 實測 |
| 合成載入 | 436 ms | 實測 |
| 全量計畫 `plan()` | 3.67／4.14／3.93 s（三次）；事後冷算對照 4.14 s | 實測 |
| 一份計畫的規模 | 530,180 張計畫單、128,600 張遲交、最大遲交 75 天 | 實測 |
| 增量重算（106 次改動：5 種表欄 × 6 個層級） | 中位數 28.6 ms、平均 90.1 ms、p90 216 ms、最大 916 ms；重算節點中位數 62、最大 1,915／13,020 | 實測 |
| 增量與全量等價 | 106 次改動後逐節點比對事件與計畫單：13,020 個節點 0 個不等價，summary 相等 | 實測 |
| CTP 接單試算 | 最上層 CASDP：中位 333 ms（171–473，中位 202 節點）；SNP 層：中位 377 ms（115–443，120 節點） | 實測 |
| Store 記憶體 | RSS +49 MB（`mem_bytes()` 估算給 105 MB，高估 2.1 倍） | 實測 |
| 一份全量 `PlanResult` | RSS +718 MB（tracemalloc 638 MB） | 實測 |
| `branch()`／`clone_planner()` | 0.72 µs、空分支 64 bytes／19 ms、+7.6 MB | 實測 |
| 分支改動後的記憶體 | 一個分支做 30 次改動：+78 MB（849 個節點改為分支自有）；再開 10 個各改 30 次的 planner，平均每個 +26 MB | 實測 |
| `Scenario.get()` 讀取成本 | 直讀 list 25 ns；`s0` 經 `get()` 132 ns；深度 1：164；5：325；10：460；20：810；40：1,408 ns | 實測 |
| 基底快照（stdlib JSON） | 17.1 MB；`dumps` 100 ms；`loads` 70 ms；重建 `Store` 31 ms | 實測 |
| overlay | 106 格 7.1 KB；log 一筆 JSON 約 205 bytes | 實測 |
| 樞紐端點 `/pivot` | 200 列 week 92 ms（95 KB、19 桶）；month 86 ms（57 KB、7 桶）；1,000 列 544 ms（530 KB）；`q=TM32` 50 ms；`/pivot/compare` 200 列 127 ms（188 KB）；有事件的節點 11,869 | 實測 |
| 一次 what-if 樣本 | `TM32-00858@F22` 主來源 `FixedLeadTime` 54 → 84：重算 28 節點、15.7 ms | 實測 |
| 全量計畫的熱點（cProfile，含剖析開銷 7.73 s、1,832 萬次呼叫） | `compute_node` 46.4% tottime；`round()` 306 萬次 15.0%；`list.append` 541 萬次 7.4%；`dict.get` 345 萬次 6.0%；`list.sort` 4.9%；`Scenario.get` 49.5 萬次、0.19 s、2.5% | 實測 |
| 測試 | `pytest tests/ -q`：257 passed in 15.26 s | 實測 |
| 前端建置 | `web/dist` 2.0 MB（ag-grid 1,139 KB、antd 677 KB、react 139 KB、應用 31 KB、CSS 7 KB）；`index.html` 只引用 `/app/assets/*`；`tsc --noEmit` 無錯誤 | 實測 |
| 訂單到達率 | 每日約 2,000 張 ≈ 每 43 秒一張 | 既有（量級論證，非量測） |

兩個數字值得先放在心上，因為它們會貫穿整份文件：**資料本身只有 49 MB，但一份算出來的計畫有 718 MB**；
**改一格的中位成本是 29 ms，但最壞的一格（最上層 CASDP 的前置時間）要 0.9 s 並牽動 1,915 個節點**。
前者決定記憶體與持久化怎麼設計，後者決定併發模型怎麼設計。

---

## 1. 系統架構圖與技術棧

### 1.1 架構圖

```mermaid
flowchart LR
  subgraph Client["瀏覽器（內網）"]
    UI["React 18 + AG-Grid Community + AntD<br/>web/dist，由 FastAPI 在 /app 送出<br/>執行期零 CDN"]
  end

  subgraph Engine["引擎行程（單一 Python 行程 · 模組化單體）"]
    API["介面層 FastAPI<br/>app.py 路由 · Pydantic 驗證"]
    AUTH["Auth 模組<br/>OIDC 身分 · 情境 ACL · 每情境鎖"]
    SCN["Scenario Service<br/>core/scenario.py · 樹與 overlay · commit／傳遞"]
    PLAN["Planning Engine<br/>engine/mrp.py · incremental.py · ctp.py · demand.py · core/graph.py"]
    QRY["Workbook／Query Service<br/>pivot · calc_tables · worksheet/run · table"]
    STORE[("In-memory Store<br/>core/store.py 欄式 list")]
  end

  subgraph Durable["耐久層（本機磁碟）"]
    SNAP["基底快照<br/>欄式（Parquet／JSON）"]
    LOG["Overlay log<br/>append-only JSONL · 以 id 定址"]
    CTL[("SQLite<br/>control · workbooks · users · audit · schema_version")]
  end

  subgraph Ingest["整合行程（第二行程）"]
    ING["Integration Service<br/>fetch → staging → validate → diff → transaction batch"]
  end

  FEED["TSMC 上游系統<br/>FTP 落檔／內部 API（41 張規格表）"]
  CH[("ClickHouse 或既有 DW<br/>計畫歷史 · KPI 趨勢 · 稽核分析（選配）")]
  REDIS[("Redis<br/>session · 短期快取（選配）")]

  UI -->|"JSON /api/*"| API
  API --> AUTH
  AUTH --> SCN
  AUTH --> QRY
  SCN --> STORE
  PLAN --> SCN
  QRY --> PLAN
  SCN -->|"每次 set／insert／delete／commit"| LOG
  STORE -->|"DataUpdate 後 · 排程"| SNAP
  API --> CTL
  FEED --> ING
  ING -->|"transaction batch（與 log 同格式）"| API
  PLAN -.->|"計畫快照 · 遲交 KPI"| CH
  API -.->|"session"| REDIS
```

### 1.2 分層說明

**瀏覽器層。** 一個 React 18 + AG-Grid Community 36 + Ant Design 5（v7 加 react-router 6 與 recharts 2）的單頁應用，
Vite 建置成靜態檔，由同一個 FastAPI 行程在 `/app/` 送出（`app.py::spa`：路徑限制在 `web/dist` 底下，找不到的路徑回
`index.html`，`.html` 不快取、帶 hash 的資產一年 immutable；`GET /` 302 到 `/app/`）。v6 的建置結果 2.0 MB、五個檔案，
`index.html` 只引用 `/app/assets/*`【實測】；v7 的建置大小在 §3.5。所有 fetch 走同源 `/api/*`，執行期不載任何 CDN、
字型或外部腳本——這是內網部署的硬條件，也是既有十頁 PoC 頁面一直遵守的規則。細節在第 3 節。

**介面層（FastAPI）。** 唯一的 HTTP 邊界：Pydantic 驗證參數、把請求轉成模組呼叫、把結果轉成 JSON。
它不該持有邏輯——但目前 `app.py` 有 2,335 行（v6 時 1,599），情境登錄簿（`State`）、commit 傳遞、workbook 存取、
樞紐查詢、KPI、稽核與變更紀錄都寫在裡面，認證拆出去成了 `auth.py`（229 行），這是 PoC 的便宜做法；
正式系統第一件要做的事就是把這些拆進 §1.4 的模組，`app.py` 只留路由。

**引擎層（行程內、同一位址空間）。** 這是整個系統的理由所在：`Store`（欄式 list）、`Scenario` 樹（overlay dict）、
每個情境一個暖的 `IncrementalPlanner`（持有 `PlanResult` 與相依需求快取），全部住在同一個 Python 行程裡，
以指標互相引用。**量到的中位數 29 ms、平均 90 ms 的增量重算之所以存在，是因為這中間沒有任何序列化邊界**——
一次全量計畫在 cProfile 下有 1,832 萬次函式呼叫、49.5 萬次 `Scenario.get()`，每次 164 ns【實測】。
任何把資料搬到行程外的設計，都是在這個數字上乘以三個數量級（§1.3）。

**耐久層。** PoC 完全沒有（README §7 第 10 項）。正式系統三種東西三種存法：基底資料用欄式快照、
情境改動用 append-only log、我們自己維護的設定與稽核用 SQLite。重啟後什麼回得來、什麼回不來，寫在 §1.5。

**整合層。** 唯一值得獨立成第二個行程的地方：從上游取檔、落地 staging、驗證、與現行基底 diff、
產出交易批次，交給引擎行程套用。批次格式與 overlay log 同一個，所以引擎只有一條寫入路徑（§1.6）。

**選配的外部儲存。** Redis 與 ClickHouse 在圖上以虛線相連，而且都標了「選配」——它們各有正確的用途，
但都不在計畫資料的路徑上。理由在下一節。

### 1.3 對通用處方逐條表態

原始需求給的技術棧是「Go／Java、Redis、ClickHouse、微服務」。這是一份對大多數企業系統都合理的清單，
但這個工作負載不是大多數企業系統：它是**一個租戶、49 MB 的資料、一張 13,020 節點的圖，
要在百毫秒內回答「改這一格會怎樣」**。下面每一條都拿量到的數字講。

#### Redis 當 in-memory DB —— 在運算路徑上是錯的；當 session／快取是對的

一次增量重算的內部結構是：沿拓樸序逐節點呼叫 `compute_node`，每個節點讀自己的參數、合併上游傳下來的
相依需求、跑 running balance、展開給子件。這些讀取是**相依的**：下一步讀什麼取決於上一步算出什麼，
所以不能 pipeline、不能批次預取。

- 行程內一次 `Scenario.get()`：164 ns（深度 1）【實測】；直接讀 list：25 ns【實測】。
- 區網上一次 Redis 往返：常見量級 100–300 µs【估算，業界常見量測】。
- 一次全量計畫有 494,545 次 `Scenario.get()`【實測】。換到 Redis：494,545 × 0.2 ms ≈ **99 s**，
  對照行程內 0.19 s。這還沒算 345 萬次 `dict.get` 與 541 萬次 `list.append`——它們現在是 Python 物件操作，
  搬到 Redis 就全部變成網路往返加序列化。
- 一次中位數的增量重算（62 個節點、29 ms）大約兩千次讀取；換到 Redis 是 0.4–0.6 s。
  「秒級 what-if」會變成「十秒級 what-if」。

而且 Redis 在這裡**沒有買到任何東西**：資料只有 49 MB、單一租戶、單一寫入行程，不需要跨行程共享、
不需要它的資料結構、不需要它的持久化（§1.5 的快照＋log 做得更對）。

Redis 正確的位置：使用者 session、SSO token 快取、樞紐查詢結果的短期快取（`/pivot` 200 列 92 ms，
快取可以把重複翻頁壓到個位數 ms）。這些都在 API 層，不在引擎層。沒有它系統也能跑；有它更舒服。

#### ClickHouse —— 當歷史與分析庫是對的；當規劃儲存是錯的

ClickHouse 擅長的是 append 大量列、對幾億列做彙總。這個系統正好會產生這種資料：
每次 DataUpdate 後的一份 `PlannedOrder` 有 530,180 列【實測】，每天留一份就是每年近 2 億列；
加上 overlay log（誰在什麼時候改了哪一格）、遲交 KPI 的時間序列。
「這個料號過去九十天的計畫怎麼變」「哪位規劃員的情境最常被 commit」是 ClickHouse 的題目。
如果公司已有資料倉儲，它可以取代 ClickHouse 的位置——這一層是選配，而且是**事後匯出**，不是引擎讀寫它。

它不能當規劃儲存，因為規劃儲存要的是另一組東西：以 `(表, 欄, 列)` 定址到**一格**的覆寫、
沿母鏈往上找的讀取語意、每次改動後的局部重算。ClickHouse 的 mutation 是非同步的重寫、點讀不是它的設計、
而且它和 Redis 一樣，會在運算路徑上放一個序列化邊界。

#### 微服務 —— 對單租戶 in-memory 規劃器是有害的；要的是模組化單體

微服務的前提是服務之間可以用資料拷貝或訊息交換來解耦。這個系統的核心資料不能拷貝：
`Store`（49 MB）、每個情境的 overlay、每個暖 planner 的 `PlanResult`（**718 MB**【實測】）
與相依需求快取，必須**同住一個位址空間**，因為計畫是這些東西互相指來指去算出來的。
把「Scenario Service」與「Planning Engine」切成兩個服務，等於每次重算都要把 overlay 送過去、
把 718 MB 的結果送回來，或者退化成逐節點的遠端呼叫——兩者都把 29 ms 變成秒。
commit 時的 parent-wins 傳遞（`app.py` 第 247–279 行：commit → 對母情境與全部子孫的 planner
`invalidate` → `recompute`）會變成跨服務的分散式交易。

推薦的形狀是**模組化單體**：一個行程、五個邊界明確的模組（§1.4），邊界用 Python 套件與公開介面守，
而不是用網路守。行程邊界只開在兩個地方：**瀏覽器**（它本來就是另一個行程）與**整合擷取**（§1.4 末段）。

#### Go／Java 寫引擎 —— 給一條誠實的判斷規則，而不是語言偏好

先把現況講清楚【實測】：

- 13,020 節點全量計畫 3.7–4.1 s；增量中位數 29 ms、p90 216 ms、最壞 0.9 s；CTP 0.11–0.47 s。
- 每日 2,000 張訂單 ≈ 每 43 s 一張【既有】。拿最壞的 CTP（0.47 s）算，佇列佔用率約 1%。
  二十位規劃員每人每分鐘一次 what-if、每次取平均 90 ms，佔用率 3%。
- 全部這些 CPU 工作在一個行程裡被 GIL **序列化**：FastAPI 的同步端點會丟到執行緒池，
  但 CPU 密集的重算實際上一個接一個跑。感覺得到的不是平均，是突發：十個人同一秒按下重算，
  第十個人等 0.3 s（都是中位數）到 9 s（都是最壞）。

**判斷規則：Python 在量到的尺度上成立。** 它成立的理由不是「Python 夠快」，而是「絕大多數節點不必重算」
（README §2 的主張，這次用 106 次改動、0 個不等價節點再驗證了一次）。
當一次改動中位數只動 62 個節點，語言的常數項不是瓶頸；瓶頸會先出現在記憶體（718 MB 的 `PlanResult`）
與突發併發，而這兩個都不是換語言能解的。

**有界的逃生門：把熱迴圈移植到 Rust（PyO3），介面不變。** cProfile 說得很清楚熱點在哪：
`compute_node` 的逐事件迴圈（本身佔 46% tottime，加上它呼叫的 `round()` 306 萬次、`list.append` 541 萬次、
`dict.get` 345 萬次、`list.sort` 1.3 萬次，合計超過 80%），**不是** overlay 的鏈式讀取
（`Scenario.get` 只佔剖析時間的 2.5%）。所以移植的對象是 `engine/mrp.py::compute_node` 與
`IncrementalPlanner.recompute` 的圖走訪，簽名照 `CONTRACTS.md` §4–5 不動；`Store`／`Scenario` 留在 Python。
這件事之所以**可以晚一點做而且做得安全**，是因為 `tests/test_incremental.py` 與
`tests/test_casd_equivalence.py` 的差分測試把 Python 版 `plan()` 當 oracle
（`tests/conftest.py::assert_plans_equal`，逐節點比對排序後的事件、計畫單與 summary）：
Rust 版只要在同一條測試下逐欄位相等就算對。**移植後 Python 版 `plan()` 也不刪**——它永遠是慢的、笨的、
正確的參考實作，正式環境每晚拿它對一次（§1.8）。

**觸發移植的量測（任一成立就排進去，否則不做）：**

1. 真實資料上的全量計畫 > 30 s（現在 3.7–4.1 s；真實 BOM 的事件密度可能比合成高 3–5 倍【估算】）。
2. 真實改動分布下的增量 p90 > 1 s，或最壞 > 5 s（現在 0.22 s／0.9 s）。
3. 尖峰時段的佇列等待 p95 > 2 s（要先有 §1.8 的指標才量得到）。
4. 引擎行程記憶體超過預算的一半——但這一條先用下面更便宜的方法解。

**比 Rust 便宜、該先做的事：** `PlanResult` 現在是「每個事件一個 dict」（`engine/mrp.py` 的 `NodeResult.events`
與 `planned` 都是 list of dict），一份 718 MB【實測】——是資料本身的 15 倍。改成每節點的欄式陣列
（日期、量、種類、peg 各一條）或 `__slots__` 物件，記憶體預期降到 150–250 MB【估算】，
且迴圈本身會變快。這是 Phase 6 的第一步，Rust 是第二步，兩步共用同一條等價測試。

為什麼不是整個引擎用 Go／Java 重寫？因為那會丟掉 257 個測試與這個 oracle，從零重建正確性；
而我們量到的瓶頸不在語言。重寫是在沒有量測的情況下花最多錢的選項。

### 1.4 模組邊界：五個模組、一個行程、一個例外

| 模組 | 現有程式 | 正式系統要補的 | 對外介面（行程內 Python 呼叫） |
|---|---|---|---|
| **Scenario Service** | `core/store.py`、`core/scenario.py`、`app.py` 的 `State`／commit 傳遞 | 情境登錄簿搬出 `app.py`；每情境鎖；寫入同時 append 到 overlay log；commit／DataUpdate 的傳遞成為一個可呼叫的 `propagate(touched, from_sc)` | `branch／commit／discard／set／insert／delete／get／rows／touched_nodes` |
| **Planning Engine** | `engine/mrp.py`、`incremental.py`、`ctp.py`、`demand.py`、`core/graph.py` | 介面不動；`PlanResult` 欄式化；日後 Rust 熱迴圈 | `plan／compute_node／IncrementalPlanner／ctp／convert／consume／casd` |
| **Workbook／Query Service** | `engine/calc_tables.py`、`app.py` 的 `_pivot_rows`／`_cells_for`／`_fetch`／`worksheet_run`／`api_table` | 搬出 `app.py`；查詢結果的短期快取；匯出（CSV）；一條查詢路徑的原則不變（DESIGN §7） | `pivot／compare／materialize／run_worksheet／table_page` |
| **Integration Service** | 無（`data/synth.py` 是現在的「餵檔」） | 第二行程：fetch → staging → validate → diff → transaction batch；引擎側一個 `apply_transaction(batch)` | `apply_transaction`（引擎側）；批次格式見 §2.3 |
| **Auth** | `auth.py`（本機帳號、pbkdf2、HMAC token）、`app.py` 的 `AuthMiddleware`／`user_of`／`require_admin`／`require_owner`、記憶體內 `AUDIT`／`CHANGE_LOG`（§1.7） | OIDC 身分、情境 ACL（可讀名單、approver）、每情境鎖與樂觀並發檢查、稽核落檔 | 現有：純 ASGI middleware ＋ `user_of(request)／require_admin／require_owner`；要補：`scenario_lock(sid)` |

邊界怎麼守：每個模組是一個 Python 套件，只能 import 其他模組的公開介面（可以用 import 規則檢查工具
在 CI 擋反向依賴；工具名不重要，規則重要）。`Planning Engine` 不得 import `Auth` 與 `Integration`；
`Workbook／Query` 只讀不寫。這些規則現在在 `app.py` 裡是混在一起的，拆開是 Phase 2 的第一項工作。

**唯一值得第二個行程的地方：整合擷取與大型重算。** 理由有兩個：擷取是 I/O 與驗證密集、會失敗重試、
不該佔用引擎的 GIL；而一次全量重算 3.7–4.1 s【實測】會把所有人的請求擋住。做法與交接方式：

- **擷取行程**產出的是一個**交易批次檔**（JSONL，格式與 overlay log 完全相同，見 §2.3），
  不是資料本體。引擎行程收到後在全域鎖下套用到 `s0`，接著走與 commit 一樣的傳遞路徑。
  交接的是「要改哪些格」，而不是 49 MB 的資料或 718 MB 的結果——這是整個設計裡最重要的一個選擇。
- **全量重算**先不做成第二行程。觸發條件是「這批交易弄髒的節點超過閾值（例如 30%）」，
  此時引擎行程把狀態標成 `replanning`、直接 `ip.full()`（3.7–4.1 s）、UI 顯示進度。
  等到真實資料上的全量超過 10 s，或需要零停機重載，再上藍綠雙行程：新行程載快照＋重播 log＋暖身，
  健康檢查過了才由前面的反向代理切流量，舊行程排空後退出。這個時候「結果怎麼交回來」的答案是
  **不交，交角色**——新行程接手服務，而不是把 718 MB 的結果搬回舊行程。

### 1.5 持久化設計

現在會落檔的只有 `data/control.json`、`data/workbooks.json` 與 v7 加的 `data/users.json`（加一把 `data/.secret`），
三者都整份覆寫、沒有版本、沒有稽核（DESIGN §5 第三點、§8 第 6 項；v7 的稽核事件與變更紀錄只在記憶體裡，§1.7）。正式系統分三種東西、三種存法，原則沿用 README §3 的一句話：
**只有我們自己維護的東西需要真正的資料庫；上游餵進來的只需要快照；算出來的不存。**

| 層 | 內容 | 存法 | 寫入時機 | 大小／成本 |
|---|---|---|---|---|
| 基底快照 | `s0` 的 11 張輸入表（含 `s0.overlay` 已壓實進 list） | 欄式檔：每表一檔。首選 Parquet（有型別、有 schema、壓縮）；stdlib JSON 已可用 | 每次 DataUpdate 套用完成後；或排程 | JSON 17.1 MB、寫 100 ms、讀 70 ms＋重建 31 ms【實測】；Parquet 預估 3–6 MB【估算，pyarrow 未裝未量】 |
| Overlay log | 每一次 `set／insert／delete／branch／commit／discard`，含 sid、user、ts、`before` | append-only JSONL，一個快照 epoch 一個 segment，批次 fsync | 每次寫入（與記憶體寫入同一個函式） | 約 205 bytes／筆【實測】；一個 106 格的 what-if 約 22 KB；十萬筆約 20 MB |
| 控制與設定 | `PartType／DemandType／BOMType`、workbooks／worksheets、users／roles／ACL、稽核彙總、`schema_version` | **SQLite**（stdlib、單檔、交易、WAL） | 每次儲存（取代整份覆寫），每列帶版本與 `changed_by／changed_at`，保留歷史表 | 幾 MB【估算】 |
| 計算層 | `PlanResult`、`Graph`、planner 快取 | **不存**，重算 | — | 重建成本＝全量 3.7–4.1 s／情境【實測】 |

**記錄用 `id` 定址，不用 `idx`。** 記憶體內的 overlay 以 `(表, 欄) → {row idx: 值}` 定址（§2.2），
但 row idx 是這一次載入的位置，快照壓實或上游刪列之後會變。所以 log 裡寫的是 `key: "PS0002121"`，
重播時經 `id_index` 換回 idx；scenario 新增的列（idx ≥ 1,000,000）在重播時重新配號。

**壓實（compaction）。** `Scenario.commit()` 是把子情境的 overlay 併進**母情境的 overlay**
（`core/scenario.py` 第 200–221 行），所以 commit 到 `s0` 之後，基底的值其實住在 `s0.overlay` 裡，
每次讀基底都要先查一次 dict 再落到 list（`s0` 經 `get()` 讀是 132 ns，直讀 list 是 25 ns【實測】）。
寫快照時順手把 `s0.overlay` 用 `Table.set()` 折進 list、清空 overlay、開新的 log segment，
舊 segment 可以歸檔到 ClickHouse／DW。子情境的 overlay 很小（7.1 KB／106 格【實測】），
留在 log 裡重播即可；單一情境的 log 超過幾 MB 時才為它寫一份 overlay 快照。

**重啟後回得來的與回不來的：**

| 回得來 | 怎麼回 | 代價 |
|---|---|---|
| 輸入層基底資料 | 讀最新快照 | 0.1–0.5 s【實測 JSON 路徑】 |
| 情境樹（sid、名稱、owner、parent） | 重播 log 的 `branch／discard` 記錄 | ms 級 |
| 每個情境的 overlay、新增與刪除列 | 重播 `set／insert／delete` | 每筆 µs 級；十萬筆數秒【估算】 |
| 控制層、workbook、使用者、ACL | SQLite | ms 級 |
| 稽核軌跡 | log 本身就是；SQLite 存彙總 | — |

| 回不來（刻意） | 為什麼 | 怎麼補 |
|---|---|---|
| `PlanResult`、相依需求快取、`Graph` | 是輸入的函數，存一份就要維護第二套失效機制（DESIGN §5） | `s0` 在啟動時全量一次（3.7–4.1 s）；子情境**第一次被碰到時**才 `clone_planner`（19 ms）＋重算其 overlay 牽涉的節點 |
| CTP 的暫時分支 | `keep=False` 本來就是用完即丟 | 不補 |
| 處理中的請求 | 單行程 | 客端重試；API 設計成冪等（`change` 帶 `expect_before`） |

**Schema 版本與遷移。** `data/schema.py` 的 `SCHEMA` 下一次改欄名時，快照要能認出舊版並轉換。
最先會壞的是 `workbooks.json`——它存的是欄名字串（DESIGN §6 第四點），所以 SQLite 裡的 workbook 表要帶
`schema_version`，載入時跑遷移函式。這是本專案第一個需要 migration 的資料，Phase 2 要連測試一起交。

### 1.6 整合：TSMC 內網 FTP／API 餵檔

上游是公司內部系統，餵檔形式是 FTP 落檔（CSV／XLSX）或內部 API，規格就是當初交給廠商的那 41 張表
（README §3）；引擎讀其中 11 張，其餘 30 張載進來供顯示與追溯。流程照 Kinaxis 的 DataUpdate 模式：
**資料更新套用到 Enterprise Data（`s0`），所有子情境自動看到新值，除非自己蓋過那一格**——
這正是 `app.py` commit 端點已經在做的 parent-wins 傳遞，整合只是把觸發者從「某位規劃員 commit」
換成「上游來了一批資料」。

```
上游 FTP／API ──fetch──▶ staging/<date>/<Table>.csv（原樣落地，保留 90 天）
                        │
                        ├─ validate：schema 欄位齊、型別可轉、列舉值在 registry.ENUMS、
                        │            參照完整（BOM 兩端在 Part、TransferPartSite 在 Site、
                        │            ProductToEDPart 對得到 Part）、產品無對應者列出（convert() 已會做）
                        │            → validation report（阻擋／警告）
                        ├─ diff：與現行基底快照以 id 逐表比對 → set／insert／delete 三種操作
                        └─ emit：transaction batch（JSONL，與 overlay log 同格式，user="integration"）
                                   │
                        引擎行程 apply_transaction(batch)：
                           全域鎖 → 逐筆套到 s0（Table.set／append／deleted）→ bump epoch
                           → touched = 批次牽涉的節點 ∪（控制表有動則全部）
                           → s0 planner invalidate → recompute（或 touched > 30% 時 full）
                           → 對每個子孫 planner invalidate(touched) → recompute   ← 與 commit 同一段程式
                           → append log → 寫快照（若為當日最後一批）→ 回報每個情境重算了幾個節點、幾 ms
```

幾個要先決定、而且會影響成本的事：

- **頻率與延遲。** 每夜一次全量（快照重寫）加日間若干次增量，是最省事的起點。從檔案落地到所有情境
  看到新值，目標 15 分鐘內【估算】——瓶頸不在引擎（套用萬筆級 diff 是秒級），在驗證與人工處理被擋下的批次。
- **刪除語意。** 上游少了一列是「刪除」還是「這次沒給」？要在規格層講清楚（全量檔 vs 增量檔）。
  引擎已有 `deleted` 集合，缺的是上游的約定。
- **衝突。** 上游改了某格，而某個子情境自己也蓋過那格——子情境贏（parent-wins 的反面是 child-override），
  這是正確語意，但 UI 要把「你的值與新基底不同」標出來，否則規劃員不會知道基底變了。
- **第二行程的理由**在這裡最清楚：fetch 失敗重試、XLSX 解析、幾十萬列的驗證，都不該在引擎行程的 GIL 下跑。
  它與引擎的唯一介面是那個批次檔，加一個 `POST /api/admin/transaction`（或檔案目錄的輪詢）。

### 1.7 身分驗證與多使用者

v7（`1b414b8`，2026-10-09）把這一節從「要補的四件事」變成「補了一半的四件事」。先講已經在跑的，再講還沒有的。
量級上這是整個系統裡最便宜的一層：`auth.py` 229 行、`app.py` 裡的 middleware 與擁有者檢查約 80 行，零外部相依。

**已實作（`auth.py`、`app.py::AuthMiddleware`；契約 §34–§35、§39）**

1. **身分：本機帳號，不是 SSO。** `data/users.json` 存 `{username, name, role, salt, hash, created_at}`，
   pbkdf2_hmac-sha256 十萬次、每人一個 salt；檔案不存在或空時種入 `admin/admin123` 與 `planner/planner123`
   （`DELTASIM_ADMIN_PASSWORD`／`DELTASIM_PLANNER_PASSWORD` 覆寫初始密碼）。session token 是
   `base64url(json{"u","exp"}) + "." + hmac_sha256(secret)`，secret 在 `data/.secret`（首次自動產生），12 小時有效。
   `POST /api/login` 同時回 `token` 與 `Set-Cookie: ds_session`（HttpOnly、SameSite=Lax）：React 端把 token 放
   `localStorage["ds.token"]` 當 `Authorization: Bearer`，PoC 靜態頁靠 cookie。兩個檔都 git-ignore；
   使用者檔以 mtime 快取，手改檔案即生效。
2. **守門：一個純 ASGI middleware。** `/api/*` 除 `/api/health`、`/api/login`、`/api/logout` 外一律要登入（401「未登入」）；
   `/api/users*`、`/api/admin/*`、`POST /api/load`／`/api/benchmark`／`/api/concurrent/demo`／`/api/control/save` 要 `admin`
   （403「需要管理員權限」）。解析出的使用者放在 `scope["state"]`，端點用 `user_of(request)` 拿。
   選純 ASGI 而不是 `BaseHTTPMiddleware`，是為了不碰 `FileResponse` 與串流。
3. **角色與擁有者規則，取代了「只是標籤」的 owner。** 兩個角色：`planner`／`admin`。情境的 `owner` 現在是建立者的登入帳號
   （管理員可代填）；`PATCH`／`DELETE`／`commit` 走 `require_owner`——擁有者或管理員，否則 403；丟棄會連子情境一起刪。
   工作簿／工作表：新建時 owner＝登入者，**修改與刪除都要 owner 或 admin**（種子的 owner 是 `system`，規劃人員只能讀與「另存為我的副本」）。
   控制表的格子（`POST /api/table/{control 表}/cell`）與落地只有管理員。`POST /api/scenario/{sid}/changes`（v7 UI 的「執行模擬」）
   對 `s0` 回 400「基準資料不可直接修改，請先開分支」——Enterprise Data 的語意現在由 API 守，不只靠 UI。
4. **稽核與變更紀錄，記憶體內。** `_audit()` 把 login／load／branch／change／commit／discard／control／user 八種事件寫進一個
   `deque(maxlen=5000)`（`GET /api/admin/audit`，管理後台「稽核」頁籤，資料集重載不清）；每個情境另有 `CHANGE_LOG[sid]`
   （上限 5,000 筆，`GET /api/scenario/{sid}/changes`，情境記錄頁「變更紀錄」），每筆帶 `ts／user／table／key／col／before／after／recomputed`。
   情境中繼資料 `SCEN_META[sid]`（`description／status／created_at／updated_at／changes`）隨資料集重載而重設，與情境本身同命。
   這些都**不落檔**：§1.5 的 overlay log 才是會留下來的稽核，這裡是它在記憶體裡的雛形，欄位刻意對齊（`user／sid／table／key／col／before`），
   日後把 `_log_change()` 多寫一行 JSONL 就是 log 的起點。
5. **前端的對應。** `AuthProvider` 啟動先問 `GET /api/me`，解出來前不渲染任何頁（深連結不會閃登入頁）；`RequireAuth` 包住整個外殼、
   `RequireAdmin` 包住 `/admin/*`；任何一個 401 由 `api/client.ts` 丟出 `ds:unauthorized` 事件，使用者被送回 `/login` 並記住原本要去的頁。
   測試：`tests/test_api_v7.py` 23 個，涵蓋開放端點、401／403、cookie 與 Bearer、擁有者規則、`s0` 拒絕、使用者 CRUD
   （不可刪自己、不可刪最後一個管理員）。

**還沒有的（依 §4 Phase 4 的順序）**

1. **SSO。** 本機帳號是過渡：對接公司 IdP（OIDC／SAML）時，`auth.verify()` 換成 token 驗證、`users.json` 退化成角色對照表，
   middleware 與擁有者規則不動。
2. **情境 ACL。** 現在只有「擁有者或管理員」一條規則：沒有可讀名單（所有登入者看得到所有情境）、沒有 approver 角色、
   commit 到 `s0` 不需要審核。CTP 的暫時分支本來就 `discard`，不在此列。
3. **鎖——那個已承認的缺口仍然在。** `/arch` 頁那句「共用的 `Store`／`Scenario`／planner **沒有任何鎖**，兩個請求同時改同一個情境的
   行為是未定義的」在 v7 之後**仍然成立**；登入只決定誰能按，不決定兩個人同時按會怎樣。要補的內容不變，而且因為 GIL 已經把 CPU 工作
   序列化，鎖的目的是**正確性不是吞吐**：
   - 每情境一把寫鎖：`change／changes／commit／ctp` 排隊；中位數 29 ms 的工作，排隊成本可忽略。
   - 讀取（`pivot／node／diff／table／worksheet/run`）取共享鎖：`recompute` 會就地替換 `res.nodes[node]`
     （`engine/incremental.py`），讀者在重算中途讀到一半新一半舊是現在真實存在的風險——v7 的儀表板一次打七、八個查詢，碰到的機率只會更高。
   - `commit` 到 `s0` 與 `apply_transaction` 取全域鎖（它們會碰所有子孫的 planner）。
   - 樂觀並發：`changes` 的每一筆帶 `expect_before`（`/change` 已回傳 `before`，`CHANGE_LOG` 也記了），不符回 409，UI 提示「別人剛改過這格」。
4. **多情境的記憶體預算**是多使用者真正的成本，登入讓「五十個人各開幾個情境」變成會發生的事，而 §0 量到的數字沒變：
   每個暖 planner 共享基底的 `NodeResult`（`clone_planner` 只複製外層 dict，+7.6 MB），但每重算一個節點就多一份自己的——
   一個分支做 30 次改動後 +78 MB；再開 10 個各改 30 次的 planner，平均每個 +26 MB【實測】。五十個活躍情境、每個改過幾十格，
   就是 1–4 GB【估算】。所以要有 planner 的 LRU 淘汰：閒置的情境放掉 planner，下次碰到再 clone＋重算。這也是 §1.3「先欄式化 `PlanResult`」的另一個理由。
5. **兩個已知的寬鬆處**，寫在這裡免得被當成功能：PoC 靜態頁的 HTML 本身不擋人（資料靠 `/api/*` 的 cookie，所以沒登入只看得到空殼）；
   `POST /api/scenario/{sid}/change`（PoC 情境頁用的單格端點）對 `s0` 仍然放行，任何登入者都打得到——v7 介面不用它，
   但關掉它會讓 `/scenarios` 診斷頁失效，所以留著，等 ACL 一起收。

### 1.8 可觀測性

引擎已經在每個回應裡回報 `recomputed／ms／dirty／total_nodes`；正式系統把這些從回應搬成指標與結構化日誌：

- **指標**（行程內 Prometheus exporter）：`recompute_ms` histogram（標籤：表、欄、節點層級）、`recomputed_nodes`、
  `queue_wait_ms`（每情境鎖）、`pivot_ms`、`rss_bytes`、`planners_warm`、`planresult_bytes`、`log_seq`／`snapshot_age`、
  `transaction_apply_ms`、`validation_rejects`。有了 `queue_wait_ms` 才能回答 §1.3 的觸發條件 3。
- **結構化日誌**：每個請求一行 JSON：request id、user、sid、op、表／鍵／欄、dirty、recomputed、ms。
  overlay log 記錄帶同一個 request id，UI → API → log 三段可以串。
- **等價金絲雀**：每晚對 `s0`（與抽樣幾個活躍情境）跑一次 Python 版 `plan()`，與暖 planner 的 `result()` 逐欄位比對，
  不等價就告警。這是把 `tests/conftest.py::assert_plans_equal` 搬進正式環境——測試裡的 oracle 變成運維的健康檢查。
  本文 §0 那個「106 次改動後 0 個不等價節點」就是用同一種比對做的。Rust 熱迴圈上線後這一條變成必要而非選配。
- **健康端點**：`/api/health` 加上快照時間、log seq、RSS、暖 planner 數、最近一次 DataUpdate 結果。
- **容量基線**：把本文第 0 節那張表做成 CI 裡的量測腳本（Phase 1 交付；本次用的是未進 repo 的臨時腳本，附錄有步驟），
  每次合併都重跑 `large`，數字退化超過 20% 就擋——否則「3.7 s」這種數字會在半年後悄悄變成 10 s 而沒人知道。

---

## 2. 情境模擬資料模型

這一節寫的是**真的在跑的模型**（`core/store.py`、`core/scenario.py`），不是概念圖。

### 2.1 欄式 Store

一張表是一組平行的 list，一列的身分是它在 list 裡的整數索引，主鍵字串經 `id_index` 映射到索引：

```python
# core/store.py — one Table
Table.name      = "PartSource"
Table.colnames  = ["id", "PartName", "Site", ..., "FixedLeadTime", ..., "Yield", ...]
Table.cols      = {"id": [...], "PartName": [...], "FixedLeadTime": [...], ...}   # 每欄一條 list
Table.n         = 13758                       # 已提交列數（基底）
Table.id_index  = {"PS0002121": 2120, ...}    # 主鍵 → row idx
Store.alloc_idx()  # 情境新增列的全域計數器，從 INSERT_BASE = 1_000_000 起跳
```

值型別只有 `str／int／float／None`，日期是 ISO 字串。這個形狀買到兩件事（DESIGN §1）：記憶體密度
（13,758 條來源是十七條 list，不是 13,758 個 dict；整個 Store RSS 49 MB【實測】），以及**一格可以用三元組
`(表, 欄, idx)` 精確定址**——這是下一節的前提。

### 2.2 Scenario overlay

```python
# core/scenario.py — what one Scenario actually holds
sid: str                     # "s0" 是基底；其餘 "s1", "s2", ...
parent: Scenario | None
owner: str
overlay: dict[tuple[str, str], dict[int, object]]   # (表, 欄) → {row idx: 值}
added:   dict[str, list[int]]                       # 表 → 本情境新增的 idx（≥ 1_000_000）
deleted: dict[str, set[int]]                        # 表 → 本情境刪掉的 idx
epoch:  int   # 結構 epoch：insert／delete，或改到 KEY_COLS 的欄位時 +1 → 重建索引與圖
fepoch: int   # 輕量 epoch：ForecastDetail／ProductToEDPart／三張控制表 → 只重建預測與控制快取
```

**讀取**：`get(table, idx, col)` 從自己開始沿 `parent` 鏈往上，第一個在 `overlay[(table, col)]` 裡有這個 idx 的就是答案；
都沒有就落到 `store.tables[table].cols[col][idx]`。成本是 O(深度) 次 dict 查詢：164 ns（深度 1）到 1,408 ns（深度 40）【實測】。

**寫入**：`set` 就是 `overlay[(table, col)][idx] = val`——一格一個 dict entry，與表有多大無關
（寫到不存在的欄位會 `KeyError`，這是 `b318baf` 之後的嚴格檢查）。
`insert` 配一個全域新 idx、把該列每一欄都寫進 overlay、記進 `added`；`delete` 記進 `deleted`。

**兩個 epoch 為什麼分開**：改一筆預測不該讓 84,048 列的 BOM 索引重建，反之改一筆需求量也不該讓預測天花板重算。
`KEY_COLS`（`PartName／Site／AssemblyName／ComponentName／TransferPart*／Type／Priority／...`）是「會改變列被索引到哪個節點」的欄，
改到它們才 bump 結構 epoch。`IncrementalPlanner._resync_graph` 看到 epoch 變了才重建 `Graph`；
`engine/mrp.py::get_index` 以 `chain_epoch()` 為鍵快取結構索引、以 `chain_fepoch()` 為鍵快取預測與控制快取。

**`rows(table)`**：基底 `range(n)` 扣掉鏈上所有 `deleted`，加上鏈上所有 `added`（排序），結果以 `(chain_epoch, chain_fepoch)` 為鍵快取。

**`touched_nodes()`**：把 overlay 裡每個 `(表, idx)` 經 `node_key_for` 映成 `料號@廠區`——這就是 dirty 種子。
控制表的改動映不到單一節點，`touched_control()` 讓呼叫端把 dirty 放大到該類別（`IncrementalPlanner._control_nodes`）。

### 2.3 JSON 範例：基底列、子情境 overlay、持久化形式

**(a) 基底的一列**（`PartSource`，row idx 2120；合成資料，形狀是規格的，值是 `large` preset 真的產出來的）：

```json
{
  "id": "PS0002121", "PartName": "TM32-00001", "Site": "F12",
  "SupplierId": "INTERNAL", "SourceId": "PS0002121", "Type": "Make",
  "TransferPartName": null, "TransferPartSite": null, "Priority": 1,
  "FixedLeadTime": 70, "DockToStockLeadTime": 0,
  "MinimumQty": 25, "MultipleQty": 25, "Yield": 0.8544, "OrderPolicy": "LotForLot",
  "EffectiveInDate": null, "EffectiveOutDate": null
}
```

記憶體裡它不是一個 dict，是 `cols["FixedLeadTime"][2120] == 70` 這十七個位置。

**(b) 子情境 `s7`「拉長晶圓前置、加安全庫存、試插一張單、拿掉一張在途」的全部狀態**：

```python
s7.parent.sid == "s0";  s7.owner == "planner-a"
s7.overlay == {
  ("PartSource", "FixedLeadTime"): {2120: 86.0},       # 70 → 86：一格
  ("Part", "SafetyStock"):         {4321: 100.0},      # 50 → 100：一格
  # 試插的訂單：新列的每一欄都住在 overlay（基底 list 沒有這個 idx）
  ("IndependentDemand", "id"):       {1000001: "CTP-00042"},
  ("IndependentDemand", "PartName"): {1000001: "TM32-00001"},
  ("IndependentDemand", "Site"):     {1000001: "F12"},
  ("IndependentDemand", "DueDate"):  {1000001: "2026-12-20"},
  ("IndependentDemand", "Quantity"): {1000001: 50000.0},
  # ...其餘七欄同理
}
s7.added   == {"IndependentDemand": [1000001]}
s7.deleted == {"ScheduledReceipt": {777}}
s7.epoch   == 2      # insert、delete 各 bump 一次；兩個 set 都不是 KEY_COLS，不 bump
s7.fepoch  == 0
s7.delta_cells() == 14;  s7.mem_bytes() ≈ 1.5 KB
```

讀 `s7.get("PartSource", 2120, "FixedLeadTime")` 得到 86；讀同一列的 `Yield` 在 `s7.overlay` 查不到，落到基底的 0.8544。
`s7` 的兄弟 `s8` 讀同一格得到 70——這就是隔離（`tests/test_scenario.py::test_sibling_isolation_across_many_cells`、
`tests/test_concurrent.py` 前四個測試）。

**(c) 持久化形式——overlay log（JSONL，一行一筆，以 `id` 定址）**：

```json
{"seq":1024,"ts":"2026-10-09T03:12:44Z","rid":"7f3a…","user":"planner-a","sid":"s7","op":"branch","parent":"s0","name":"拉長晶圓前置","owner":"planner-a"}
{"seq":1025,"ts":"2026-10-09T03:13:02Z","rid":"81c0…","user":"planner-a","sid":"s7","op":"set","table":"PartSource","key":"PS0002121","col":"FixedLeadTime","value":86.0,"before":70}
{"seq":1026,"ts":"2026-10-09T03:13:09Z","rid":"81c1…","user":"planner-a","sid":"s7","op":"set","table":"Part","key":"TM32-00001@F12","col":"SafetyStock","value":100.0,"before":50}
{"seq":1027,"ts":"2026-10-09T03:14:30Z","rid":"9a02…","user":"planner-a","sid":"s7","op":"insert","table":"IndependentDemand","row":{"id":"CTP-00042","PartName":"TM32-00001","Site":"F12","DueDate":"2026-12-20","Quantity":50000.0,"OrderType":"Order","Status":"Quote"}}
{"seq":1028,"ts":"2026-10-09T03:14:41Z","rid":"9a03…","user":"planner-a","sid":"s7","op":"delete","table":"ScheduledReceipt","key":"SUP0000778"}
{"seq":1031,"ts":"2026-10-09T05:02:10Z","rid":"c4d7…","user":"approver-b","sid":"s7","op":"commit","into":"s0","cells":14,"rows":2,"propagated":[{"sid":"s9","recomputed":61,"ms":27.4}]}
{"seq":1032,"ts":"2026-10-09T05:02:11Z","rid":"c4d7…","user":"approver-b","sid":"s0","op":"snapshot","epoch":42,"path":"snapshots/base-000042/"}
```

一筆 `set` 記錄約 205 bytes【實測】。`before` 讓 log 可以反向重播（復原一個 commit），也讓稽核直接可讀。
整合行程產出的交易批次就是同一格式、`user="integration"`、`sid="s0"`。

**(d) 持久化形式——基底快照與 manifest**：

```
snapshots/base-000042/
  manifest.json      {"epoch":42,"schema_version":6,"written":"2026-10-09T05:02:11Z",
                      "tables":{"Part":{"rows":13020,"file":"Part.parquet"}, ...},
                      "log_segment":"log/overlay-000042.jsonl",
                      "scenarios":[{"sid":"s9","parent":"s0","owner":"planner-c","name":"…","created":"…"}]}
  Part.parquet       欄式；每欄一個 column chunk；id_index 載入時由 id 欄重建（31 ms【實測，JSON 路徑】）
  PartSource.parquet
  ...
```

### 2.4 commit 與 parent-wins 傳遞

兩個方向、兩個規則，`CONTRACTS.md` §2 與 §11 寫得很精確：

- **commit 時子的值上去。** `Scenario.commit()` 把自己的 `overlay／added／deleted` 併進母情境
  （`parent.overlay.setdefault(key, {}).update(d)`），清空自己，母情境兩個 epoch 都 bump。
- **傳遞時母贏，除非子蓋過。** 子孫情境讀不到自己的值時本來就往上拿，所以母情境一變，所有沒蓋過那格的子孫
  **立刻**看到新值——資料層不需要做任何事。要做事的是 planner：`app.py` commit 端點在 commit 前先取 `touched_nodes()`
  （控制表有動則放大到整張圖），commit 後對母情境與它**所有子孫**的 planner `invalidate(touched)` → `recompute()`，
  把每一個情境重算了幾個節點、幾 ms 回報在 `propagated` 裡。
  `tests/test_concurrent.py::test_child_own_value_beats_the_parent_change` 驗證
  「子自己蓋過的那格不被母的新值覆蓋，但沒碰過的欄位仍讀到母的新值」。

### 2.5 一次 what-if 花多少

把一個完整的 what-if 拆開算【實測】：

| 步驟 | 做了什麼 | 成本 |
|---|---|---|
| `branch()` | 建一個空 Scenario、掛到母的 children | 0.72 µs、64 bytes |
| `clone_planner()` | 複製母 planner 的 `nodes` dict 與 `dep` 外層 dict（NodeResult 共享引用） | 19 ms、+7.6 MB |
| `set()` 一格 | 一個 dict entry | µs 級、約 70 bytes 記憶體（7.1 KB／106 格）、205 bytes log |
| `touched_nodes()` | 把那格映成一個節點 | µs 級 |
| `recompute()` | 該節點與其下游、剪枝 | 中位 29 ms（62 節點）；最壞 0.9 s（1,915 節點） |
| `pivot` 重抓 | 200 列 × 19 桶 | 92 ms、95 KB |
| `discard()` | 從母的 children 拔掉 | µs 級 |

所以「一格」的真實成本是：**資料側一個 dict entry，計算側取決於那格在圖上的位置**。
後者的分布（§0 表、下表）比平均值重要。

### 2.6 操作成本表

| 操作 | 漸近 | 量到的（large） | 備註 |
|---|---|---|---|
| `Scenario.get` | O(深度) | 164 ns @1 → 1,408 ns @40；`s0` 132 ns；直讀 list 25 ns | 鏈深是唯一變數 |
| `Scenario.set` | O(1) | µs | 改到 `KEY_COLS` 會 bump epoch → 下次用圖時重建 |
| `insert` | O(欄數) | µs | 全域 idx；bump 結構 epoch |
| `delete` | O(1) | µs | bump 結構 epoch；`rows()` 快取失效 |
| `rows(table)` | O(n) 一次／epoch | ms 級（84k 列） | 之後快取命中 O(1) |
| `branch` | O(1) | 0.72 µs | — |
| `commit` | O(格數) ＋ Σ 子孫重算 | 格數 µs 級；重算見下 | 傳遞成本＝每個子孫各一次增量 |
| `touched_nodes` | O(格數) | µs–ms | — |
| `Graph.build` ＋ 拓樸排序 | O(V+E) | 含在全量 3.7–4.1 s 內 | 只在結構 epoch 變時重建 |
| `plan()` 全量 | O(Σ 事件) | 3.67–4.14 s；結果 +718 MB | 13,020 節點 |
| 增量：`Part.SafetyStock` | O(受影響錐) | RAW 1 節點 0.8 ms；STAGE 27／12.5 ms；WAFER 55／26 ms；SNP 66／31 ms；JDP 289／144 ms；CASDP 316／151 ms（中位數） | 同一種改動，位置決定成本 |
| 增量：`PartSource.FixedLeadTime` | 同上 | RAW 1／0.9 ms；STAGE 12／5.8 ms；WAFER 29／14 ms；SNP 121／54 ms；JDP 358／235 ms；**CASDP 1,714／834 ms（最壞 1,915／916 ms）** | 最上層的前置時間是最貴的格：整棵子樹的日期都移 |
| 增量：`IndependentDemand.Quantity` | 同上 | SNP 64／40 ms；CASDP 972／502 ms（最壞 1,224／609 ms） | 最上層客戶訂單次貴 |
| 增量：`BillOfMaterial.OptionRatio` | 同上 | JDP 92／43 ms；CASDP 212／111 ms（最壞 438／216 ms） | 配比改動波及整個子樹 |
| 增量：`OnHand.Quantity` | 同上 | RAW 1／0.8 ms；STAGE 26／13 ms；WAFER 52／28 ms；SNP 120／63 ms | — |
| `ctp()` | 增量 ＋ branch ＋ discard | CASDP 層 333 ms 中位（202 節點）；SNP 層 377 ms（120 節點） | 含 `clone_planner` 的 19 ms |
| `clone_planner` | O(V ＋ Σdep) | 19 ms、+7.6 MB | 共享 NodeResult 引用 |
| `/pivot` 200 列 | O(頁 × 桶) ＋ O(有事件的節點) 篩選 | 92 ms（week）、86 ms（month）；1,000 列 544 ms | 篩選那段每次掃 11,869 個節點，是可快取的 |
| `/pivot/compare` 200 列 | 同上 × 2 | 127 ms | 兩份 `PlanResult` 各算一次 `node_table` |

### 2.7 與 Kinaxis VNL 版本鏈的對照

Maestro 的結構（DESIGN §1 查證過的來源）：每筆記錄一條版本鏈，每次變更是鏈上一個**整列拷貝**；
情境只存「可見版本集合」（VNL），讀取沿鏈從新往舊走、取第一個可見的；載入記憶體後把可見性轉成 bit-array、
版本數上限 8,192、引擎持續 collapse 舊版本。這些機制服務的是上千租戶、TB 級資料、單一引擎上千 plan 併發。

我們的模型與它的差異是三件事，而每一件都有量到的代價與收益：

| | Maestro 版本鏈 | DeltaSim overlay | 在 13k 節點、單租戶上 |
|---|---|---|---|
| delta 粒度 | 整列拷貝 | **一格** | 改一格 205 bytes log vs 一列幾百 bytes；106 格 7.1 KB |
| 讀取 | 一次指標跳轉到可見版本 | O(深度) 次 dict 查詢 | 深度 1–5 時 164–325 ns；深度 40 慢 8.6 倍 |
| 可見性 | bit-array 位元測試 | 沿 parent 鏈 | 情境個位數到幾十個時不需要 |
| 版本回收 | 8,192 上限、collapse | 無上限、commit 即合併、快照時壓實 | 版本號空間用不完 |
| 程式量 | 商用引擎 | `core/` 三個檔 538 行 | 同語意、少兩個數量級的程式 |

**何時不夠用，而且會怎麼壞：**

1. **情境鏈變深。** 「開暫時分支 → 算 → 丟掉」的 CTP 模式不會堆深度（它每次都從同一個母情境分出來），
   但「情境的情境的情境」會。量到的曲線接近線性：深度 20 時每次讀 810 ns、深度 40 時 1,408 ns，
   全量計畫的 49.5 萬次讀取從 0.08 s 變成 0.70 s——還不致命，但再深就該在中間層放「合併視圖快取」
   （把鏈上所有 overlay 疊成一本 dict），那就是往 Maestro 的方向走回半步。
2. **情境數上千。** overlay 本身小（KB 級），問題是**每個暖 planner 的 `PlanResult`**：基底一份 718 MB，
   每個活躍情境再加它自己重算過的節點（30 次改動 +26 到 +78 MB）。上千情境要靠 planner 淘汰與 `PlanResult` 欄式化，
   不是靠改 overlay 設計。
3. **多租戶。** 完全沒有隔離設計；一個租戶一個行程是唯一誠實的答案，而且在這個資料量（49 MB）下是合理的。
4. **TB 級資料。** 冷熱分層、磁碟結構與記憶體 overlay 分離——這些是 Maestro 複雜度的來源，我們沒有也不需要。
   資料超過單機記憶體的那一天（估算在現行形狀的 20–50 倍），這份設計要整個重想，而不是修補。

---

## 3. 前端核心 UI 元件

這一節寫的是 v7 真的在跑的前端（`web/src/`，契約 §40），不是 v6 那個「規劃工作區」——那一版整個搬到 `web/legacy_src/` 供參考，
不再建置、不再送出。兩版的差別不是換皮：v6 是一張樞紐網格加一個 what-if 抽屜，給看得懂引擎的人用；
v7 是登入、角色、工作簿、儀表板、管理後台五件事，給規劃人員用，而且**引擎的機制與數字一律不出現在使用者頁面**（§3.4）。
技術棧不變：React 18、AG-Grid Community 36（Theming API）、Ant Design 5，加上 react-router-dom 6 與 recharts 2；
Vite 建置、FastAPI 在 `/app/` 送出、執行期零 CDN。

### 3.1 路由與外殼（依實際程式）

```
/app/                              BrowserRouter basename="/app"；所有頁面 React.lazy（登入頁不載 AG-Grid 與 recharts）
├── /login                         Login.tsx：置中卡片；登入後回 location.state.from
└── <RequireAuth><AppShell/>       未登入 → /login
    ├── GlobalHeader               品牌「DeltaSim 供應規劃」· 全域搜尋（Enter → /workbooks?q=）· 情境切換器 chip
    │                              · 通知 · 說明（四步教學）· 頭像選單（姓名／角色標章、變更密碼、管理後台〔admin〕、登出）
    ├── AppNav                     「供應規劃」· 首頁／情境／工作簿／儀表板 · 管理後台（admin 才有，靠右）
    ├── 未載入橫幅                 state.loaded=false 時整個外殼只說一次：「請到管理後台→資料集載入」／「請聯絡管理員」
    └── <Outlet/>
        ├── /                      Home：四個 KPI（vs 基準資料）· 目前情境 · 最嚴重遲交 · 我的情境 · 最近使用
        ├── /scenarios             ScenarioList：List View（名稱、狀態、擁有者、父情境、改動數、更新時間；搜尋、新增）
        ├── /scenarios/:sid        ScenarioRecord：Highlights ＋ 頁籤〔摘要 KPI／變更紀錄／工作簿〕＋ 子情境、說明卡
        │                          動作：設為目前情境、開分支、提交、丟棄、編輯（後三者 owner 或 admin）
        ├── /workbooks             WorkbookList
        ├── /workbooks/:id?sheet=  WorkbookPage：工作表頁籤（TableSheet／PivotSheet）· SimulateBar · SheetEditor 抽屜 · 另存
        ├── /dashboards            DashboardList
        ├── /dashboards/:id        DashboardPage：12 欄磚塊（KpiWidget／ChartWidget／TableWidget／PivotSheet compact）· 編輯版面
        └── /admin/*               <RequireAdmin>AdminPage：頁籤即網址 /admin/{engine|dataset|scenarios|users|control|audit|perf|diag}
```

兩個 Provider 就是全部的跨頁狀態：

- **`AuthProvider`**（`app/auth.tsx`）：啟動先 `GET /api/me`，解出來前只畫 spinner；`login()` 存 token、`logout()` 清；
  監聽 `api/client.ts` 在任何 401 丟出的 `ds:unauthorized`。
- **`ScenarioProvider`**（`app/scenario.tsx`）：「目前情境」`sid`（`localStorage["ds.sid"]`，預設 `s0`；被丟棄或資料集重載時自動退回基準）、
  `GET /api/state` 的情境清單、`isBase`、`loaded`，以及一個 **`version` 計數器**——模擬、提交、丟棄之後 `bump()`，
  所有網格與磚塊的取數 effect 都把 `version` 列在依賴裡，所以它們重抓，卻不必知道發生了什麼。這是 v6 `reloadKey` 的同一招，只是搬到全域。
  `scenarioLabel()` 把 `parent === null` 的情境一律印成「基準資料」——`s0` 這兩個字不出現在使用者頁面。

共用元件只有一個檔（`components/index.tsx`）：`PageHeader`（36px 彩色物件圖示＋物件名／標題／meta／動作群／Highlights）、
`Card`、`KpiTile`、`StatusBadge`、`Lamp`、`ListView`（AntD Table 套 Lightning list-view 的表頭與分隔線）、`EmptyState`。

### 3.2 資料流：待套用改動 → 執行模擬 → KPI

v6 是「改一格、立刻 `POST /change`、立刻重抓」。v7 改成**先收集、再一次套用**：規劃人員的一次 what-if 通常不只一格，
而且他要的回饋是「模擬完成、KPI 變了」，不是每一格一次毫秒數。

```mermaid
sequenceDiagram
  participant TS as TableSheet（AG-Grid）
  participant WB as WorkbookPage（pending map）
  participant SB as SimulateBar
  participant A as FastAPI /api
  participant P as IncrementalPlanner s7
  participant D as Dashboard／Home（version）

  TS->>TS: 雙擊 IndependentDemand 某列 Quantity，1200 → 1500（cellValueChanged）
  TS->>WB: onPending("IndependentDemand|D000123|Quantity", {table,key,col,before:1200,after:1500})
  Note over TS,WB: 格子黃底（ds-cell-pending）· 頁籤 Badge 1 · 右上「待套用 1 筆」。沒有任何 API 呼叫。
  SB->>A: POST /api/scenario/s7/changes {changes:[{table,key,col,value:1500}]}
  A->>P: _apply_one → ip.apply_change(...)  逐筆；一筆失敗進 failed，其餘照套
  A-->>SB: {applied:1, failed:[], kpis:{late_orders,…,vs:null,top_late}, ms:130}
  Note over SB: message.success("模擬完成：已套用 1 筆")；failed 的 key 留在 pending；ms 丟掉不顯示
  SB->>D: bump()（version+1）＋ refresh()（/api/state：changes、updated_at）
  D->>A: GET /api/scenario/s7/kpis?vs=s0 · POST /api/worksheet/run ×N · GET /api/table、/pivot
  A-->>D: 四個 KPI 磚與所有工作表更新
```

- **待套用是前端狀態**（`WorkbookPage` 的 `pending: Record<"表|鍵|欄", {before, after}>`），同一本工作簿的所有工作表共用；
  `TableSheet` 把它疊在伺服器那一頁上顯示（`rowData = 伺服器列 ⊕ pending`），所以翻頁、排序、換工作表再回來，改過的格子還在。
  待套用清單以「工作簿×情境」為鍵存在模組層級，離開頁面再回來、或切到別的情境再切回，都還在；
  只有關分頁會丟（有待套用時 `beforeunload` 會攔一次）。
- **哪些格子能改**由後端說：`GET /api/tables` 每張表帶 `whatif`（input 層＝true），`TableSheet` 的 `canEdit = whatif && !isBase`。
  在基準資料上開 input 表會看到「基準資料不可直接修改。要做 what-if，請先開分支」加一顆「開分支」；calculated 層永遠唯讀；
  control 層只有管理員在管理後台改。
- **一次套用、逐筆失敗**：`POST /changes` 逐筆走與 v6 `/change` 同一個 `_apply_one()`（表名、鍵、欄位、型別檢查），
  失敗的筆帶 `error` 回來，UI 用 notification 列出並保留在待套用清單，成功的從清單移除。回應裡就夾著 §37 的 KPI，省一趟。
  對 `s0` 直接 400。
- **瀏覽器裡量到的**【實測，2026-10-09，`medium` preset，同一台機器的瀏覽器】：改一格 `IndependentDemand.Quantity` → 執行模擬 →
  `/changes` 伺服器端約 130 ms（這個數字只有管理後台看得到）→ 儀表板「規劃總覽」四個 KPI 磚在 **0.45 s** 內更新完成。
  這是 §4 Phase 1 那條「端到端 < 500 ms」的門第一次在瀏覽器裡被量到；注意它是 `medium`（約 2,600 料號），`large` 尚未量。

兩段真正負責這條流程的程式，照抄：

```ts
// web/src/pages/workbooks/TableSheet.tsx — an edit never calls the API; it becomes a pending change
const onCellValueChanged = useCallback((e: CellValueChangedEvent<Rec>) => {
  const col = e.colDef.field;
  if (!col || !e.data) return;
  const server = serverMap.get(e.data.__id);          // the untouched server value, not AG-Grid's oldValue
  const before = server ? server[col] : e.oldValue;
  let after: unknown = e.newValue;
  if (typeof after === "string") {
    const s = after.trim();
    after = numeric.has(col) && s !== "" && Number.isFinite(Number(s)) ? Number(s) : s;
  }
  const k = pendingKey(source, e.data.__key, col);    // "表|鍵|欄"
  onPending(k, same(before, after) ? null : { table: source, key: e.data.__key, col, before, after });
}, [serverMap, numeric, source, onPending]);

// web/src/pages/workbooks/SimulateBar.tsx — one batch, then only "模擬完成" and a version bump
const out = await api.simulate(sid, changes);        // POST /api/scenario/{sid}/changes
const failedKeys = new Set(out.failed.map((f) => pendingKey(f.table, f.key, f.col)));
onKeep(failedKeys);                                  // rejected edits stay pending, with their reason
message.success(`模擬完成：已套用 ${out.applied} 筆`);
bump();                                              // every grid and tile refetches; nobody is told why
void refresh();
```

### 3.3 工作簿／工作表／儀表板的設定模型

一個設定物件、兩種容器、兩種工作表（契約 §38）。全部存在 `data/workbooks.json`，**每一次 upsert／delete 都自動落地**
（舊的 `POST /api/workbooks/save` 留給 PoC 頁，已經沒有「忘了存」這回事）：

```
Workbook  { id:"wb#", kind:"workbook",  name, description, owner, shared, sheets:["ws#",…] }   ← 工作表以頁籤排列
Dashboard { id:"wb#", kind:"dashboard", name, description, owner, shared,
            tiles:[{worksheet:"ws#", w:1..12, h:1..6, title?}] }                              ← 12 欄格線，依序排
Worksheet { id:"ws#", name, kind:"table",  source:<registry 表>, columns, filter:{q, where:[{col,op,value}]},
            sort:{col,desc}, limit, viz:"table"|"bar"|"line"|"kpi", group_by?, measure?, agg? }
Worksheet { id:"ws#", name, kind:"pivot",  pivot:{measure, bucket, q, type, site, only_late} }  ← 直接打 §31 /pivot
```

- **同一張工作表，兩種長相。** 放在工作簿頁籤裡永遠是可編輯的表格（`TableSheet`，`GET /api/table` 分頁取數）；
  放到儀表板磚塊裡才依 `viz` 顯示：`kpi` → `KpiWidget`、`bar`／`line` → `ChartWidget`（recharts）、`table` → `TableWidget`，
  三者共用 `useRun()` 打 `POST /api/worksheet/run {sid, worksheet}`——送整份設定、不是 id，所以沒存檔的設定也能預覽（DESIGN §7 的原則不變）。
  `kind=pivot` 的工作表在兩邊都是 `PivotSheet`（磚塊裡 `compact`），直接打 `/pivot`，從不經過 `worksheet/run`；
  v6 的那張樞紐網格（列＝料號×廠區、欄＝時間桶、凍結欄群、比對模式 `{a,b,d}`、伺服器端分頁排序）原樣活在這個元件裡。
- **後端對彙總做的事只有一件：看整個篩選後的集合，不是頁。** `_fetch()` 取整表（calculated 層 `materialize(limit=None)` 一次物化——
  這一改讓 105k 列的 KPI 磚從 20 s 降到 0.1 s）、套 `where`、排序；`viz != table` 時按 `group_by` 分組、對 `measure` 做
  `sum／count／avg／max／min／distinct`，最多 30 組。沒有公式、沒有自訂欄位、沒有跨磚連動——README §4「它刻意不是什麼」一字未改。
- **預設種子**（`_seed_workbooks()`，owner=`system`，檔案不存在或空時建立）：三本工作簿「供需總覽」（時間分段表、獨立需求、建議計畫單、遲交節點）、
  「主檔維護」（料號、供應來源、用料結構、現有庫存、在途供給）、「需求轉換」（預測明細、天花板沖銷、產品對應）；
  一個儀表板「規劃總覽」（遲交計畫單／遲交節點／缺料節點／超額數量四個 KPI 磚 ＋ 各廠區遲交節點數 ＋ 最嚴重遲交 ＋ 各月超額需求）。
  `tests/test_api_v7.py::test_dashboard_tiles_agree_with_kpis` 守著「儀表板磚算出來的數字 == `/kpis` 的數字」——一條查詢路徑、一個答案。
- **編輯器不知道任何欄名。** `SheetEditor` 抽屜的來源下拉來自 `GET /api/tables`（依三層分組、顯示中文名與 `whatif`），
  欄位／篩選／排序／分組／量值下拉來自該表的 `columns`。這是 v5 那條「欄名改了畫面不用改」規則的延續，
  也是 workbook 存欄名字串這個風險（§5 第 10 項）唯一的緩解。
- **擁有者。** 新建的工作簿／工作表 owner＝登入者；修改與刪除都要 owner 或 admin（種子 owner＝`system`，規劃人員看到的是
  唯讀＋「另存為我的副本」）；
  「另存工作簿」會先複製每張工作表再建新工作簿，兩本工作簿不共用、也不會互刪工作表。

### 3.4 引擎數字出現的地方，與不出現的地方

這是 v7 最重要的一條設計規則（契約 §34），而且是用程式結構守的，不是用提醒：

| 出現在 | 什麼 | 為什麼可以 |
|---|---|---|
| `/admin/engine`（`EngineTab`） | 載入／全量 ms、基準 MB、節點數、相依圖統計、每個情境的 `delta_cells／mem_kb／last_recompute` | 檔頭第一行就寫「the one place engine facts may appear」 |
| `/admin/perf`（`PerfTab`） | `POST /api/benchmark` 的全量 vs 增量、記憶體曲線 | 管理員要據此決定 preset 與容量 |
| `/admin/scenarios`、`/admin/diag` | 情境總覽的記憶體欄；十個 PoC 診斷頁的連結 | 同上；診斷頁在新分頁開、靠 cookie |
| **任何使用者頁面** | **不出現**：`SimulateBar` 只說「模擬完成：已套用 N 筆」，`ms` 丟掉；`Scenario` 型別裡的 `delta_cells／mem_kb／last_recompute` 在 `pages/` 底下只有 `admin/` 讀（grep 可驗）；`GlobalHeader` 檔頭：「Engine facts never appear here」 | 使用者要的回饋是 KPI 變了，不是重算了 62 個節點 |

使用者頁面的回饋語言只有三種：KPI 磚（四個數字＋較基準／較父情境的差；`KpiTile` 預設「越低越好」，降是 good、升是 bad）、
狀態標章（`StatusBadge`：進行中／已提交／基準資料／待套用／管理員／規劃人員／輸入資料／控制設定／計算結果）、
遲交燈（`Lamp`：0 綠、1–7 橘、>7 紅；樞紐比對模式下 `late_days_b` 不同時顯示「88 ←0」）。

### 3.5 建置、送出、零 CDN、主題

- **建置**：`cd web && npm ci && npm run build` → `web/dist/`（根目錄 `.gitignore` 忽略）。`vite.config.ts` 的 `manualChunks` 拆三個 vendor chunk，
  每個頁面 `React.lazy` 各成一個 chunk。2026-10-09 14:39 的建置【實測，`ls web/dist/assets`】：ag-grid 1,166 KB、antd 907 KB、react 194 KB、
  應用入口 21 KB＋10 KB CSS、`DashboardPage` 377 KB（recharts 打在這裡，只有開儀表板才下載）、`WorkbookPage` 32 KB、`AdminPage` 28 KB，
  合計約 2.7 MB、19 個檔；`index.html` 只引用 `/app/assets/*` 與一個 `data:` favicon。§0 那行「2.0 MB、五個檔案」是 v6 的數字，照規矩不動。
- **送出**：`GET /app` 與 `GET /app/{path}`（`app.py::spa`）：`relative_to(WEB_DIST)` 防穿越，找不到的路徑回 `index.html`（SPA 路由），
  `.html` `no-store`、帶 hash 的資產 `max-age=31536000, immutable`；`web/dist` 不存在回 503 並印出建置指令。`GET /` 302 到 `/app/`。
  開發時 `vite dev`（5173）把 `/api`、`/static` 與十個 PoC 路徑 proxy 到 8020。
- **零外部資源**：所有依賴打進 bundle，AntD `zh_TW` locale 一起打包；字型 `"Segoe UI","Noto Sans TC","Microsoft JhengHei",system-ui`；
  `<meta name="color-scheme" content="light">`。CSP `default-src 'self'` 下應零被擋請求——建置產物已只引用同源，但這一條還沒在瀏覽器裡驗（§4）。
- **主題：只做亮色，Lightning 的長相，不用它的程式。** 色票一份寫兩處並刻意同步：`styles/slds.css` 的 `--ds-*` 變數給自己的 markup，
  `app/theme.ts` 的 `slds` 物件給 AntD `ConfigProvider`（`colorPrimary #0176D3`、`borderRadius 4`、`fontSize 13`、`motion:false`）
  與 AG-Grid `themeQuartz.withParams`（白底、表頭 `#FAFAF9`、邊線 `#E5E5E5`、accent 品牌藍、列高 30、表頭 32）。
  v6 的亮暗切換與 `deltasim.theme` localStorage key 一併移除；PoC 診斷頁保留自己的 `_theme.js`，兩邊互不影響。

---

## 4. 分階段交付計畫

每一階段的驗收門是**一個量測或一條測試**，不是一份簡報。工期與人力都是【估算】，給的是量級，不是承諾。

### Phase 0 —— PoC 已經證明的（完成）

- 三個機制（欄式儲存、overlay delta、增量重算）可自建、可量測：13,020 節點全量 3.7–4.1 s、增量中位 29 ms、CTP 0.11–0.47 s【實測】。
- 增量與全量等價：257 個測試、106 次大規模改動 0 個不等價節點【實測】。
- 併行規劃的隔離與 parent-wins 傳遞（`tests/test_concurrent.py`）。
- 輸入層就是交給廠商的 Data Spec 形狀（11／41 表）；三層分類與控制層；config 拼貼的 workbook。
- 樞紐端點、`/app` 送出（`b1fde0b`），以及 `web/` 的 React 工作區（v6；現在在 `web/legacy_src/`）。
- **沒證明的**：持久化、整合、多使用者、真實資料、README §7 那十項規劃語意；前端的端到端延遲與瀏覽器內效能也還沒量。

### Phase 1 —— 正式前端與使用者流程（**完成，2026-10-09**；`1b414b8`、`89ddf2e`）

原本的題目是「v6 工作區收尾＋量測基線」；實際做的是把前端整個翻成 v7 正式系統（契約 §34–§40），範圍比原估的大、工期比原估的短。
交付了什麼、哪幾道門過了、哪幾道挪到 Phase 2，逐條對：

- 交付：登入與兩種角色（§1.7）；首頁／情境清單與記錄頁／工作簿（可編輯 AG-Grid 工作表、時間分段樞紐、待套用改動、執行模擬、工作表設定抽屜）
  ／儀表板（KPI、長條、折線、表格磚；版面編輯）／管理後台八個頁籤（§3）；後端的情境記錄、批次 `/changes`、`/kpis`、工作簿 v2、管理端點、
  `materialize(limit=None)`（105k 列的 KPI 磚從 20 s 降到 0.1 s）；v6 工作區移到 `web/legacy_src/`。
- 驗收門：
  - **端到端 < 500 ms——過了，但只在 `medium`**：瀏覽器裡改一格 `IndependentDemand.Quantity` → 執行模擬（伺服器端約 130 ms）→
    儀表板四個 KPI 磚更新完成 0.45 s【實測，2026-10-09，`medium` 約 2,600 料號】。`large` 上還沒量，而 §0 的最壞格（CASDP 層前置時間 0.9 s）
    保證在 `large` 上有些改動會超過這道門——UI 對此的回應是 loading 狀態，不是假裝即時。
  - **測試全綠——過了**：257 → **280**（新增 `tests/test_api_v7.py` 23 個：401／403、cookie 與 Bearer、擁有者規則、`s0` 拒絕、批次模擬與變更紀錄、
    KPI、工作簿種子與自動落地、儀表板磚與 `/kpis` 一致、管理端點、使用者 CRUD），17.6 s。
  - **`/pivot` 伺服器端門——沒有重量**：端點與引擎沒改，§0 的 92／544／127 ms 仍是現值；v7 多的是上層呼叫方式，不是查詢路徑。
  - **CSP `default-src 'self'`——沒驗**：建置產物只引用 `/app/assets/*` 與一個 `data:` favicon（§3.5），但沒在瀏覽器裡用 CSP 跑過。挪到 Phase 2。
  - **CI 量測腳本——沒做**：本文附錄的步驟仍是未進 repo 的臨時腳本。挪到 Phase 2 的第一項，理由不變（§1.8 末段）。
- 順帶記下的：登入頁不載 AG-Grid 與 recharts（每頁 `React.lazy`），recharts 只在開儀表板時下載（§3.5）。

### Phase 2 —— 服務拆層與持久化（估 6–8 週；1–2 後端）

- 交付：CI 量測腳本與 CSP 驗證（從 Phase 1 挪來）；`app.py` 拆成 §1.4 五模組；overlay log（以 `id` 定址；`_log_change()` 已經是它的記憶體雛形）；基底快照；SQLite 取代三個 JSON 檔（control、workbooks、users）；壓實；schema 版本與第一個 migration（workbook 欄名）；每情境鎖與樂觀並發。
- 驗收門：
  - **殺掉重啟測試**：在 5 個情境上做 N 次隨機改動（用 `tests/test_incremental.py` 的 mutation 產生器）→ `kill -9` → 重啟重播 →
    每個情境的 `plan()` 與重啟前逐欄位相等（差分測試）；情境樹、owner、控制層、workbook 完整。
  - `large` 重啟到可服務 ≤ 10 s（快照 0.5 s ＋ 全量 4 s ＋ 重播；估算）。
  - 併發測試：50 個執行緒對同一情境交錯改動 → 結果仍等於冷算；無未定義狀態。
  - 日誌每筆有 user；SQLite 控制表有歷史。

### Phase 3 —— 整合：真實資料第一次進引擎（估 6–10 週；1 後端 ＋ 資料擁有者）

- 交付：擷取行程（§1.6）；41 表的 staging 與驗證；diff → 交易批次；引擎側 `apply_transaction` 與傳遞；validation report 頁。
- 驗收門：
  - 一天的真實餵檔走完全程；validation report 列出所有被擋與警告（含 unmapped 產品）。
  - **真實資料上的等價**：套用批次後的增量結果 == 對 `s0` 冷跑 `plan()`，0 個不等價節點。
  - 真實資料上重新量 §0 表：全量、增量分布、`PlanResult` 大小、圖的環數（`Graph.cycles`——合成資料是 0，真實資料不會是 0）。
    這一步的數字決定 §1.3 的觸發條件有沒有被碰到。
  - 落檔到所有情境看到新值 ≤ 15 分鐘（估算目標）。

### Phase 4 —— 多使用者、權限、稽核（估 4–6 週；1 後端 ＋ 0.5 前端）

- 交付：OIDC 對接；角色與情境 ACL；commit 到 `s0` 的審核；planner LRU 淘汰；指標與等價金絲雀上線。
- 驗收門：ACL 測試矩陣全過；稽核列數 == 操作數；二十位使用者的負載測試下 `queue_wait_ms` p95 < 1 s、RSS 在預算內；等價金絲雀連續 7 天 0 告警。

### Phase 5 —— 規劃語意（長期；1–2 引擎開發 ＋ 0.5 規劃領域專家）

這是 README §7 那張表，也是真正決定「自建划不划算」的那一段。順序依「越晚補越貴」與「會不會動到剪枝假設」排：

1. **工作日曆**（第 8 項）——所有既有測試的期望日期都建立在「每天都是工作日」上，越晚改越多測試要改。
2. **生效日期**（第 3 項）——圖的邊變成帶時間；`Graph.build` 與拓樸序要能按期別切片。
3. **效期與批次分層**（第 4 項）——資料結構已經是 `OnHand` 表，只改淨算。
4. **優先序與雙日期**（有欄位沒行為那張表的 `OrderPriority／RequestDate`）。
5. **跨期沖銷與時間柵欄**（第 6 項）——增量要理解非本地效應。
6. **替代料與多來源**（第 2 項）——展開不再是純函式，逐筆比對要重定義。
7. **配量與公平分配**（第 7 項）、**多階搜尋**（第 5 項）——各自是獨立的求解器。
8. **有限產能**（第 1 項）——會打破「下游傳播即可」的剪枝假設，是最後一項，而且要重新評估增量架構。

每一項的驗收門相同：先寫差分測試（有該語意的全量 vs 增量），再實作；加上規劃人員在真實資料上的業務驗收。
每一項的工期在做之前都是未知的，README §7 每一列後面那句「要補大概得做什麼」是成本下限，不是估算。

### Phase 6 —— 效能跑道（只在觸發條件成立時；估 4–8 週）

- 第一步：`PlanResult` 欄式化。驗收：`large` 全量後 RSS 從 +718 MB 降到 < 250 MB（估算目標），等價測試全綠。
- 第二步（僅在 §1.3 的四個觸發之一成立時）：`compute_node` 與圖走訪移植到 Rust／PyO3，介面照 `CONTRACTS.md` §4–5。
  驗收：以 Python `plan()` 為 oracle 的等價測試全綠；全量實測加速 ≥ 5 倍；Python 版保留為金絲雀。

### 總量（估算）

到 Phase 4 為止——一個有正式前端、會持久化、接得上真實資料、有權限與稽核、但**規劃語意仍是 PoC 那一套**的系統——
約 6–9 個月、核心團隊 2 後端（一位專注引擎）、1 前端、1 整合／資料、0.5 規劃領域專家、0.5 維運。
Phase 5 是開放式的，它的長度取決於業務決定要哪幾項；那是買與建討論真正該聚焦的地方。

---

## 5. 風險

依「會先出事」排。每一條都說它是量到的、既有頁面承認的、還是推的。

1. **規劃語意的長尾才是成本所在，而且現在一項都沒有。**【既有】README §7 的十項與〈有欄位、沒行為〉那張表。
   引擎核心在幾天內量出來了，不代表商用引擎幾十年累積的語意能在幾個月內補齊。Phase 5 的工期沒人能現在估。
   緩解：先選業務真的每天在用的三到五項做，用真實資料驗收，不追全表。

2. **`PlanResult` 是 718 MB，不是資料。**【實測】資料 49 MB、一份計畫 718 MB、每個活躍情境再加幾十 MB。
   這是多使用者的真正記憶體成本，也是任何「多開幾個情境」的需求第一個撞到的牆。
   緩解：planner LRU 淘汰（Phase 4）、`PlanResult` 欄式化（Phase 6 第一步）。在那之前，用 RSS 指標守住。

3. **單行程、GIL、無鎖。**【既有頁面承認；本文量了分布】平均佔用率 1–3%，但突發時第十個人等 0.3–9 s；
   兩個請求同時改同一情境是未定義行為，讀者在重算中途可能讀到半新半舊。緩解：每情境鎖（Phase 2）、佇列等待指標（Phase 4）、
   全量重算的狀態旗標；藍綠雙行程只在全量 > 10 s 時引入。

4. **高 fan-in 與高層改動讓 dirty 集合爆開。**【實測】同樣改一格 `FixedLeadTime`，RAW 層 1 個節點 0.9 ms、CASDP 層 1,915 個節點 916 ms；
   同樣改 `SafetyStock`，RAW 0.8 ms、CASDP 151 ms。報平均值（90 ms）會掩蓋這個分布（DESIGN §8 第 2 項）。
   真實 BOM 的扇入可能比合成更極端。緩解：真實資料上重量（Phase 3 驗收）；UI 對最上層改動顯示進度而不是假裝即時。

5. **持久化從未在真實條件下跑過。**【既有】PoC 只有兩個設定檔整份覆寫；快照格式、重播、壓實、遷移全是紙上設計。
   JSON 路徑的數字（17 MB、0.2 s）是量到的，但 log 重播十萬筆、壓實正確性、schema 遷移都還沒有測試。
   這是 DESIGN §8 說的「最大的那段未知」。緩解：Phase 2 的殺掉重啟差分測試是整個計畫裡最重要的一道門。

6. **真實資料從未進過引擎。**【既有】規格是真的、每一列都是合成的。真實資料會有環（`Graph` 現在只是跳過回邊、語意未定義）、
   有髒值、有規格沒寫的例外。Phase 3 之前所有效能數字都帶「合成」兩個字。

7. **日曆是假的，而且長在測試裡。**【既有】`FixedLeadTime` 直接減日曆日；補工作日曆時所有測試期望值要改。
   這是 Phase 5 排第一的理由，也是它比看起來貴的理由。

8. **情境樹深度與讀取成本線性。**【實測】深度 40 慢 8.6 倍。目前的使用模式（從 `s0` 分出、用完 commit 或丟掉）不會變深，
   但「情境的情境」的業務需求一出現就要加合併視圖快取。

9. **`mem_bytes()` 估算高估基底 2.1 倍、完全不含 `PlanResult`。**【實測】`/state` 回報的 `base_mem_mb` 不能當容量規劃用。
   緩解：Phase 1 的量測腳本改用 RSS。

10. **workbook 設定存欄名字串。**【既有】下一次規格改欄名，程式不會壞、存檔會壞。Phase 2 的第一個 migration。

11. **前端在瀏覽器裡只量了一條、只在 `medium`。**【實測的邊界】v7 量到「改一格 → 執行模擬 → 四個 KPI 磚更新」0.45 s，
    但那是 `medium`；`/pivot` 的 ms 仍是 FastAPI 量的，AG-Grid 在 1,000 列 × 27 欄下的繪製、比對模式的 renderer 成本、
    一個儀表板七個磚塊同時取數（其中計算層的磚各做一次整表物化）的伺服器與瀏覽器成本，都還沒在 `large` 上量。

12. **單機、無容錯。** 一台機器一個行程。重啟代價估得出來（≤ 10 s），但硬體故障就是停機到換機器。
    對一個內部規劃工具這可能可以接受，但要寫進 SLA 而不是假裝沒有。藍綠雙行程是零停機重載的路，不是高可用的路。

13. **人與知識集中。**【推論】三千多行引擎、257 個測試、三份設計文件，目前是一到兩個人寫的。
    自建的隱含承諾是「我們之後也養得起這套」。Phase 1 的量測腳本與 CI 等價門，是讓第三個人敢改引擎的前提。

---

## 附錄：本文數字的量測方式

量測是兩支臨時腳本（未進 repo；Phase 1 要把它們做成 CI 腳本），在 `simengine/` 根目錄下以
`C:/Users/ginlo/supplynet/.venv/Scripts/python.exe` 執行。做法可以照下面重現：

1. `Store()` → `create_tables` → `generate(preset="large", seed=42)` → `seed_control` → `Scenario(store)`；
   記 RSS（Windows 用 `K32GetProcessMemoryInfo`，要先把 `GetCurrentProcess.restype` 設成 `HANDLE`，否則回 0）。
2. `IncrementalPlanner(base).full()` 三次取 `last["ms"]`；再記 RSS；`tracemalloc` 包一次 `plan()` 看結果大小。
3. `base.branch()` → `clone_planner()`；對 5 種改動（`Part.SafetyStock`、`PartSource.FixedLeadTime`、`IndependentDemand.Quantity`、
   `OnHand.Quantity`、`BillOfMaterial.OptionRatio`）× 6 個層級（RAW／STAGE／WAFER／SNP／JDP／CASDP，依料號前綴分）各 4–6 次
   呼叫 `apply_change`（`random.Random(1234)`），記 `recomputed／ms`，共 106 次。
4. 全部改動後對同一情境冷跑 `plan()`，逐節點比對排序後的事件（日期、種類、`round(qty, 6)`、peg）與計畫單。
5. `ctp()` 對 CASDP 與 SNP 層各 8 次，`base_planner=ip`，交期 2026-12-15。
6. 連續 `branch()` 40 層，在深度 1／5／10／20／40 各讀 20 萬次 `get()`；另量 `s0.get()` 與直讀 list。
7. `cProfile` 包一次 `plan()`，依 `tottime` 排序。
8. `json.dumps` 全部 `Table.cols` 量快照大小與時間；`json.loads` 後重建 `Store` 與 `id_index` 量還原時間。
9. `import app`；`ST.load("large")`；直接呼叫 `api_pivot／api_pivot_compare` 五次取中位數；
   `new_scenario` 開一個分支、`change` 一格 `FixedLeadTime` 當 what-if 樣本。
10. 記憶體曲線另一支腳本：RSS 在 baseline／Store／full／clone／30 次改動／再 10 個 planner 各 30 次改動 之後各記一次。
11. 前端：`cd web && npm run typecheck`；`ls dist/assets`；檢查 `dist/index.html` 的 `src／href` 是否只指向 `/app/assets` 與 `data:`。

同一台機器、同一 seed，數字應在 ±15% 內重現；不同機器看相對值，不看絕對值。
