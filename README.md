# DbSim — DeltaSim 的資料庫版（MariaDB）

> 第一次接觸這個專案：先讀 [`docs/ONBOARDING.md`（新手導讀）](docs/ONBOARDING.md)。

**Supply-chain simulation engine with an in-memory incremental planner and MariaDB as the system of record.**
DbSim is the database edition of DeltaSim: same React UI, same API, same planning engine (columnar in-memory store,
scenario deltas, incremental replan); the base data, every change event, each scenario's delta, every plan run
(with history) and all settings live in MariaDB and come back after a restart. Traditional-Chinese docs below;
start with `docs/GUIDE.md`.

> **2026-10-20 起以這個 repo 為主。** 它是 DeltaSim v19.10.1（`simengine`）的完整搬遷：前端、API、引擎、文件一字不改，
> 只把「資料落在哪裡」從檔案＋SQLite 換成 **MariaDB**，並把每次重算的結果（含歷史）也落地。第 0 節之後的內容是 DeltaSim 原文，仍然有效。

| 讀什麼 | 在哪裡 |
|---|---|
| **給 AI 讀的專案全貌與歷史緣由（AI 先讀這個）** | [`docs/AI_CONTEXT.md`](docs/AI_CONTEXT.md)：現在是什麼、七個階段的來龍去脈、刻意的決策、舊名字對照 |
| 給 AI 讀的供應鏈規劃導讀（這套系統背後的業務） | [`docs/SUPPLY_CHAIN_PRIMER.md`](docs/SUPPLY_CHAIN_PRIMER.md)：三段、十章、名詞表、算法，並標明哪些已是共識、哪些還在討論 |
| 給 AI 助理／coding agent 的規則與做法（動手前讀） | [`AGENTS.md`](AGENTS.md)（`CLAUDE.md`、`.github/copilot-instructions.md` 都指向它） |
| 從零安裝到上線的完整指南 | [`docs/GUIDE.md`](docs/GUIDE.md) |
| C4 架構圖、資料表關聯圖、流程圖 | [`docs/ARCHITECTURE-C4.md`](docs/ARCHITECTURE-C4.md) |
| 所有演算法的說明、流程圖與實算範例 | [`docs/ALGORITHMS.html`](docs/ALGORITHMS.html)（數字由 `tools/algo_examples.py` 產生） |
| 怎麼查 MariaDB（Adminer、SQL 範例） | [`docs/SQL.md`](docs/SQL.md) |
| Maestro sandbox 的 CD→JD 轉換工作簿研讀與對照 | [`docs/MAESTRO-CD-TO-JD.md`](docs/MAESTRO-CD-TO-JD.md) |
| Maestro sandbox 全部自動化／轉換工作簿的盤點與逐本註記 | [`docs/MAESTRO-AUTOMATIONS.md`](docs/MAESTRO-AUTOMATIONS.md) |
| 規格（§1–§71 DeltaSim，§72 資料庫版） | [`CONTRACTS.md`](CONTRACTS.md) |
| 交接 | [`HANDOFF.md`](HANDOFF.md) |
| 版本紀錄 | [`docs/CHANGELOG.md`](docs/CHANGELOG.md) |

```powershell
git clone https://github.com/ginlo0628/dbsim.git && cd dbsim
python -m venv .venv && .venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env                         # 填 DB 密碼
.\run_db.ps1 start                             # 可攜式 MariaDB（docs/GUIDE.md §2.2）
.venv\Scripts\python tools\init_db.py          # 建 database／帳號／固定表
cd web && npm ci && npx vite build && cd ..    # 第一次：前端 build 產物不進 git
.\run.ps1                                      # http://127.0.0.1:8030/app  admin / admin123
```

## 0. DB 版多了什麼、改了什麼

| 原本（DeltaSim） | 現在（DbSim） | 程式 |
|---|---|---|
| `data/deltasim.db`（SQLite）：世代、情境、事件、稽核、設定 | MariaDB 表 `loads / scenarios / events / audit / settings`，函式名稱與回傳形狀不變 | `persist.py`（重寫）、`dbconn.py`（新） |
| 載入時從 xlsx／合成器建 Store，重啟再讀一次來源 | 載入時 Store **每張表寫成 MariaDB 的表**（列 = Store 列，`idx` 為列號，`_types` 保型別），重啟**只從 DB 讀回**，不再碰來源檔；舊世代的表在新世代開啟時丟掉，事件與情境留著 | `dbstore.py`（新）、`app.py` `State.load_from_db`／`load_dataset` |
| 情境 delta 只在記憶體，重啟靠事件重播 | 重播照舊（§46 的真相還是 `events`），另外每個事件後把情境 overlay 同步到 `scenario_delta`（cell／added／deleted），可以用 SQL 直接看 | `dbstore.sync_delta`、`app.py` `_event` |
| `data/users.json`、`.secret`、`workbooks.json`、`control*.json`、`derived.json`、`derived/*.json` | MariaDB 表 `files(name, body)`；模組程式碼照舊用 `read_text / write_text / exists / with_name`，只是常數換成 `dbfs.DbPath`；第一次讀到不存在的文件時從 `data/` 的同名檔種進去 | `dbfs.py`（新）、`auth.py`／`data/derived.py`／`app.py` 的常數 |
| `pytest` 用暫存目錄隔離 | 同樣的 fixture，另外 `tests/conftest.py` 讓整個 suite 跑在 `dbsim_test` 資料庫，每個模組開始時清空 | `tests/conftest.py` 尾段 |

| 規劃結果只在記憶體，重啟重算 | **路線 A**：每次重算把被算到的節點寫成 `plan_run / plan_node / plan_order / plan_event`（不覆寫，有歷史；分支沿鏈解析；超過 3,000 節點的整批在背景寫） | `dbplan.py`（新）、`app.py` `_record_plan`、`/api/admin/plan/*` |

**沒有改**：`web/`（React 前端、build 產物）、`engine/`、`core/`、`data/` 的匯入器與合成器、`i18n.py`、所有 API 路徑與回傳、`CONTRACTS.md` §1–§71。
引擎還是在記憶體裡算（它是規劃引擎，不是查詢），但程式一重啟，資料、情境、delta、使用者、工作簿、控制表全部從 MariaDB 回來。

## 0.1 怎麼跑

```powershell
cd C:\Users\ginlo\dbsim
.\run_db.ps1 start                      # 可攜式 MariaDB 11.8.9，port 3307（C:\Users\ginlo\mariadb，不用管理員）
.venv\Scripts\python tools\init_db.py   # 第一次：建 database／帳號／固定表（憑證在 .env，已 gitignore）
.\run.ps1 -bg -today 2026-10-08          # http://127.0.0.1:8030/app ；啟動時從 DB 還原上一個世代
.\start_all.ps1                         # 一次拉起 MariaDB + 8030 + cloudflared（https://dbsim.haruannu-lab.com/app）+ Adminer（docs/SQL.md）
.venv\Scripts\python tools\smoke_db.py small   # 載入→分支改值→假裝重啟→逐格比對 Store、情境、delta、規劃摘要
.venv\Scripts\python -m pytest tests -q         # DeltaSim 的整套測試，跑在 dbsim_test
```

載入資料集走原本的畫面（管理後台 → 資料集）或 `POST /api/load`；載入完 MariaDB 裡就有 `Part`、`BillOfMaterial`、`IndependentDemand`… 等 48 張表。
`DELTASIM_TODAY` 跟原本一樣由環境變數決定（sample0723 用 2026-07-23，合成資料用 2026-10-08）。

## 0.2 與 in-memory 版的差距（docs/BENCH.md 是 v0.1 純 SQL 探路時量的；搬遷版的數字）

small 資料集：載入 1.65 s（其中寫 48 表 4,361 列到 MariaDB 1.19 s）；重啟還原 0.64 s（讀表 + 全網規劃 + 重播 2 個事件）。
每次改格多一次 `scenario_delta` 同步（幾毫秒）；其餘操作與原本相同，因為算的還是同一個引擎。

---

# DeltaSim

**自建供應鏈模擬引擎 PoC — in-memory 欄式儲存 ＋ scenario delta ＋ 增量重算**

A proof-of-concept supply-chain simulation engine: in-memory columnar store, scenario deltas,
incremental recompute.

---

## 0. v7 正式系統（2026-10-09）

> 這一節寫的是**現在交給規劃人員用的系統**（commit `1b414b8`，KPI 標籤微調 `89ddf2e`）。第 1–8 節是 PoC 時期的原文，
> 保留為歷史與能力邊界的紀錄：第 7 節〈未實作清單〉裡的引擎能力邊界一條都沒有變（第 9 項「多使用者」補了一半，見該節），
> v7 補的是引擎之上那一層——登入、角色、工作簿驅動的模擬、儀表板與管理後台。第 1 節那句「它不是產品」講的是引擎核心的定位，不是這一層。
> PoC 的十個診斷頁還在，但只有管理員從管理後台連得過去（見本節末段）。

### 規劃人員看到什麼、做什麼

路徑就是 Kinaxis RapidResponse 的心智模型，一步不多：

1. **登入**（`/app/login`）：置中的卡片，帳號／密碼。未登入打任何頁面都會被導回這裡，登入後回到原本要去的頁。
2. **首頁**：問候、目前情境的四個 KPI（遲交計畫單／遲交節點／缺料節點／超額需求（筆）），分支情境時每格附「較基準資料」的差；
   下面是最嚴重遲交、我的情境、最近使用的工作簿與儀表板。
3. **情境**：頁首右側的情境切換器（chip）是全域狀態——所有工作簿、儀表板、KPI 都以「目前情境」取數，
   記在瀏覽器的 `localStorage["ds.sid"]`。`s0` 對使用者一律顯示為「**基準資料**」，不可直接改；
   要做 what-if 先「開分支」（名稱＋用途說明），開完自動切換過去。
4. **工作簿 → 工作表 → 改值**：工作簿是一組工作表頁籤（預設三本：「供需總覽」「主檔維護」「需求轉換」）。
   表格工作表是一張 AG-Grid，分頁與排序都在伺服器；在分支情境裡、來源是 input 層表的工作表，**雙擊格子就能改**。
   改動不會立刻送出，而是進入這本工作簿的**待套用清單**：格子黃底、頁籤上掛筆數、右上角出現「待套用 N 筆」。
   待套用清單依「工作簿×情境」保留：離開頁面再回來、切換情境再切回都還在；只有關掉分頁會丟（瀏覽器會先問一次）。
   工作表有四種（v8 起，都能放進儀表板）：**表格**（可用 config 連接其他表：左外連接、取第一筆，連接欄唯讀）、
   **時間分段表**（料號×時間桶）、**樞紐分析**（列維度 1–3、欄維度可分年／月／週、值 1–4，含合計）、
   **供應網路**（以料號為中心畫上游元件與下游成品，節點標在手／需求／供給與遲交燈，點節點換中心）。
   設定都在工作表的「設定」抽屜；預設種子各有一張範例（「供應網路」「各廠區各月需求」「料號與供應來源」）。
5. **執行模擬**：按「執行模擬 (N)」，待套用清單一次送到 `POST /api/scenario/{sid}/changes`，
   逐筆走增量重算，一筆失敗不影響其他筆。使用者看到的只有「**模擬完成：已套用 N 筆**」
   （失敗的那幾筆留在清單裡並說明原因）。引擎重算了幾個節點、花了幾毫秒——**不顯示**。
6. **儀表板**：12 欄磚塊拼貼。預設一個「規劃總覽」：四個 KPI 磚（遲交計畫單／遲交節點／缺料節點／**超額數量**——
   這一磚是超額量的加總，首頁那格「超額需求（筆）」數的是超額的（節點, 月）筆數，兩個數字刻意不同）
   ＋各廠區遲交節點數＋最嚴重遲交＋各月超額需求。模擬一完成，所有磚塊與工作表自動重抓。
7. **提交／丟棄**：在情境記錄頁（`/app/scenarios/:sid`）。提交把分支的改動寫回父情境（父情境與它所有子孫同步重算），
   狀態變成「已提交」，情境仍可繼續用；丟棄就是刪除（連同子情境）。只有擁有者或管理員可以提交、丟棄、編輯。

工作表與儀表板都可以自己調：「新增工作表」、「設定」抽屜（來源表、欄位、快速搜尋、進階篩選、排序、列數上限、
呈現方式）、「另存工作簿」、儀表板的「編輯版面」（磚塊寬高、順序、綁定的工作表）。任何一次儲存都**自動落地**到 `data/workbooks.json`。

### 管理員看到什麼

管理員多一個「管理後台」（`/app/admin`，導覽列最右；非管理員進去會被導回首頁），八個頁籤，每個頁籤有自己的網址：

| 頁籤 | 內容 |
|---|---|
| 引擎 | 資料集、節點數、基準記憶體、載入／全量時間、各表列數、相依圖統計、每個情境的改動格數／記憶體／上次重算；控制表與工作簿檔案狀態。**引擎數字只在這裡。** |
| 資料集 | 選 preset（small／medium／large）載入或重載。載入會重設所有情境，所以會先確認。 |
| 情境總覽 | 全部情境、擁有者、狀態、改動數、記憶體、更新時間；管理員可在此丟棄別人的情境。 |
| 使用者 | 新增、重設密碼、刪除（不可刪自己、不可刪最後一個管理員）。 |
| 控制表 | 在基準資料上改 PartType／DemandType／BOMType 的格子，「儲存設定」落地到 `data/control.json`。 |
| 稽核 | 登入、載入、改值、模擬、提交、丟棄、開分支、控制表、使用者管理的事件流（記憶體內最近 5,000 筆）。 |
| 效能 | 跑 `POST /api/benchmark`：全量 vs 增量、情境記憶體曲線。 |
| 診斷頁 | 連到十個 PoC 頁（在新分頁開啟，靠登入 cookie）。 |

### 帳號與密碼

- 第一次啟動、`data/users.json` 不存在時自動種入兩個帳號：**`admin / admin123`**（管理員）、**`planner / planner123`**（規劃人員）。
  環境變數 `DELTASIM_ADMIN_PASSWORD`、`DELTASIM_PLANNER_PASSWORD` 可覆寫初始密碼（只在種入那一次生效）。
- 密碼以 pbkdf2_hmac-sha256（100,000 次、每人獨立 salt）存在 `data/users.json`；session token 是 HMAC 簽章、12 小時有效，
  簽章用的 secret 在 `data/.secret`（第一次用到時自動產生）。兩個檔都 git-ignore。
- **改自己的密碼**：頁首右上頭像 → 「變更密碼」。**管理員改別人的**：管理後台 → 使用者 → 重設密碼。
  忘記密碼沒有自助流程，找管理員。
- 要從乾淨狀態重來：刪掉 `data/users.json`（下次啟動重新種入預設帳號）；刪掉 `data/.secret` 並重啟會讓所有人的 session 失效。

### 怎麼啟動、怎麼建置

```powershell
# 啟動：uvicorn 127.0.0.1:8020 ＋ 共用的 cloudflared named tunnel
powershell -ExecutionPolicy Bypass -File run.ps1
```

- 本機 <http://localhost:8020>、公開 <https://deltasim.haruannu-lab.com>；`GET /` 302 到 `/app/`。
- 剛啟動時引擎裡沒有資料：規劃人員會看到「系統尚未載入規劃資料，請聯絡管理員」的橫幅，管理員到「管理後台 → 資料集」載入一個 preset。
- 前端是 React 建置檔，由同一個 FastAPI 行程在 `/app/` 送出；改了 `web/src` 要重建：

```bash
cd web && npm ci && npm run build      # 產出 web/dist（git 忽略）；執行期零 CDN、零外部字型
```

  `web/dist` 不存在時 `/app/` 回 503 並印出這行指令。測試：`pytest tests/ -q`，**280 個全綠**（2026-10-09 實跑，17.6 s）。

### 設定與狀態放在哪裡

| 檔案 | 內容 | 誰寫它 | 重啟後 |
|---|---|---|---|
| `data/control.json` | 控制層三張表（PartType／DemandType／BOMType） | 管理後台 → 控制表 →「儲存設定」 | 載入資料集時套回 |
| `data/workbooks.json` | 工作簿、儀表板、工作表設定 | 每一次新增／修改／刪除都自動寫 | 直接讀回；檔案不存在或空時種入預設的三本工作簿＋一個儀表板 |
| `data/users.json` | 帳號、角色、密碼 hash | 使用者管理、改密碼 | 直接讀回 |
| `data/.secret` | token 簽章金鑰 | 第一次用到時自動產生 | 直接讀回 |

其餘一切——基準資料、情境樹、每一格 what-if、變更紀錄、稽核事件——都只活在記憶體裡，`uvicorn` 一停就沒了（第 7 節第 10 項）。

### 給使用者看的 vs 不給使用者看的

| 給使用者看的 | 不給使用者看的（只在管理後台） |
|---|---|
| 情境名稱、擁有者、狀態、改動筆數、父情境 | `sid`、delta 格數、記憶體 KB、上次重算的 mode／節點數／毫秒 |
| 「模擬完成：已套用 N 筆」與 KPI 的變化 | 重算了幾個節點、花了幾毫秒、dirty 集合 |
| 四個 KPI、最嚴重遲交、各廠區遲交、各月超額 | 全量時間、載入時間、基準記憶體、相依圖統計、各表列數 |
| 工作表裡的每一格（input／control／calculated 三層各有標章） | 控制表的修改與落地（規劃人員只能看） |
| 「基準資料」這個名字 | 「s0」「Enterprise Data」「overlay」「增量重算」這些字 |
| 變更紀錄：誰、何時、哪張表哪一格、原值→新值 | 稽核事件流、資料集載入、效能測試、PoC 診斷頁 |

字詞對照（UI 一律用左邊）：情境＝scenario、基準資料＝s0、工作簿＝workbook、工作表＝worksheet、儀表板＝dashboard、
執行模擬＝套用待套用改動＋增量重算、提交＝commit、丟棄＝discard。

### PoC 診斷頁（歷史／診斷用）

`/overview`（舊首頁，也接受 `/legacy`）、`/scenarios`、`/ctp`、`/bench`、`/network`、`/concurrent`、`/arch`、`/demand`、`/data`、`/workbook`
十個頁面都還在，從「管理後台 → 診斷頁」連過去。它們的 HTML 本身不擋人，但每一筆資料都走 `/api/*`，
而 `/api/*` 除 `/api/health`、`/api/login`、`/api/logout` 外一律要登入（Bearer token 或 cookie `ds_session`），
載入資料集、效能測試、併行演練、控制表落地與使用者管理再多一道管理員檢查。
一個誠實的缺口：PoC 情境頁用的 `POST /api/scenario/{sid}/change` 對 `s0` 仍然放行（登入即可），
v7 介面不會碰它，但知道網址的人可以——`/changes` 才是會拒絕 `s0` 的那條路。

**English.** This section describes the system planners now use (commit `1b414b8`, KPI labels `89ddf2e`);
sections 1–8 below are the PoC-era text, kept as history and as the record of the engine's capability
boundary (section 7 is unchanged except item 9, which is now half done). A planner logs in (`/app/login`),
lands on a home page with four KPIs for the current scenario (late planned orders, late nodes, shortage
nodes, over-ceiling rows, each with its delta against the base when the scenario is a branch), picks the
current scenario from the header chip (global state, `localStorage["ds.sid"]`; `s0` is always shown as
基準資料 and cannot be edited — branch first), opens a workbook, double-clicks a cell in an input-layer
worksheet, and the edit joins the workbook's pending list (yellow cell, count on the tab, "待套用 N 筆").
"執行模擬" sends the whole list to `POST /api/scenario/{sid}/changes`; the user sees only "模擬完成：已套用 N 筆"
and the KPIs move — never recompute counts or milliseconds. Dashboards are 12-column tile grids that
refetch after every simulation (the seeded one shows late orders, late nodes, shortage nodes and
over-ceiling *quantity*); commit and discard live on the scenario record page and are owner-or-admin only.
Admins get an eight-tab console (engine, dataset, scenarios, users, control tables, audit, performance,
diagnostic pages) — the only place engine numbers appear. Default accounts `admin/admin123` and
`planner/planner123` are seeded on first start (`DELTASIM_ADMIN_PASSWORD` / `DELTASIM_PLANNER_PASSWORD`
override); passwords are pbkdf2 in the git-ignored `data/users.json`, tokens are HMAC-signed with the
git-ignored `data/.secret` and last 12 hours. Start with `run.ps1` (uvicorn on 127.0.0.1:8020 plus the
shared cloudflared tunnel; public URL <https://deltasim.haruannu-lab.com>; `/` redirects to `/app/`);
build the front end with `cd web && npm ci && npm run build` (zero CDN at runtime); `pytest tests/ -q`
is 280 green. Persisted config: `data/control.json`, `data/workbooks.json` (auto-saved on every change),
`data/users.json`, `data/.secret`; everything else is in memory. The ten PoC pages remain at `/overview`,
`/scenarios`, `/ctp`, `/bench`, `/network`, `/concurrent`, `/arch`, `/demand`, `/data` and `/workbook`,
reachable from the admin console's diagnostics tab and protected only by the cookie their `/api/*` calls require.

---

## 1. 這是什麼？它要回答什麼問題

DeltaSim 是一套從零寫起的供應鏈模擬引擎，引擎、API 與認證五千多行 Python（不含測試與前端），
除 FastAPI／uvicorn 外零外部相依。
它不是產品，也不打算變成產品。它存在的唯一目的，是把一個管理層問題從「廠商說」變成「我們自己量過」：

> 以台積電的資料量級（約 13,000 個料號、84,000 條 BOM、28,000 筆需求），
> 我們自己蓋一套規劃模擬引擎，技術上到底難在哪裡、哪些部分其實不難？

這個問題之所以值得認真回答，是因為買與建的討論通常停在兩種空話之間：一種說「這種引擎是幾十年的
累積，不可能自己做」；另一種說「不就是 MRP，寫一個就好了」。兩邊都沒有把話說清楚。
DeltaSim 的立場是：**核心的三個機制確實可以在幾天內自己寫出來並量測，但真正讓商用引擎昂貴的，
是核心之外那一長串規劃語意**。所以本專案同時提供兩樣東西——一個會動、可量測的引擎，
以及一份誠實到近乎掃興的〈[未實作清單](#7-未實作清單--not-implemented)〉。

後者比前者重要。一個 PoC 的可信度不是來自它能做什麼，而是來自它對自己邊界的描述有多精確。

資料模型也刻意不自己發明：輸入層的表名與欄名就是**當初交給廠商的那份 Data Spec**，
所以畫面上每一個數字都指得回規格上的某一欄（第 3 節）。畫面本身則不寫死——
儀表板是用 config 拼出來的（第 4 節）。

**English.** DeltaSim is a supply-chain simulation engine written from scratch — a few thousand
lines of Python for the engine and API, with no dependencies beyond FastAPI and uvicorn.
It is not a product and is not meant to become one. Its only purpose is to turn a management question from a vendor claim
into our own measurement: at TSMC's data scale (~13,000 parts, ~84,000 BOM lines, ~28,000 demands),
what is genuinely hard about building our own planning simulation engine, and what turns out not to
be hard at all? The buy-versus-build conversation usually stalls between two slogans — "decades of
accumulated engineering, impossible to replicate" versus "it's just MRP, write one". Neither is an
argument. DeltaSim's position is that the three core mechanisms can be written and measured in a
few days, while what actually makes a commercial engine expensive is the long tail of planning
semantics *around* that core. So this repo ships two things: an engine that runs and can be
benchmarked, and a deliberately unflattering [Not implemented](#7-未實作清單--not-implemented)
list. The second matters more than the first. A PoC earns credibility from how precisely it states
its own boundaries, not from what it can do.

---

## 2. 三個機制

DeltaSim 只示範三件事，而這三件事恰好是「模擬為什麼可以便宜」的全部理由。

**(1) In-memory 欄式儲存。** 所有資料放在 `dict[欄名] -> list[值]`，沒有物件、沒有 ORM、沒有
每列一個 dict。一列資料的身分就是它在 list 裡的索引（row idx），主鍵字串經 `id_index` 映射到索引。
好處有兩層：一是記憶體密度（13,000 個料號十幾個欄位，是十幾條 list，不是 13,000 個 Python 物件）；
二是 delta 可以用 `(表, 欄, 索引)` 這個三元組精確定位到一個 cell，這是機制 (2) 的前提。

**(2) Scenario delta — 只存改動的那幾格。** Scenario 形成一棵樹，`s0` 是 base（Enterprise Data），
子 scenario 不複製任何資料，只帶一本 `overlay: {(表, 欄): {索引: 值}}`。讀取時沿 parent 鏈往上找，
第一個有值的 overlay 就是答案；找不到就落到 base。所以「改一條供應來源的 `FixedLeadTime`」
這件事的記憶體成本是**一格**，不是一份資料副本。新增列（例如 CTP 試插一張訂單）由 Store 全域計數器配發索引，
值同樣只住在 overlay 裡。commit 就是把 overlay 併回 parent，discard 就是從 parent 的 children 拔掉。

**(3) 增量重算 — 只算受影響的節點。** 相依圖的節點是 `料號@廠區`，邊來自 `BillOfMaterial`
（母件→子件）與 `PartSource` 裡 `Type=Transfer` 的那幾條（目的站→來源站）。改一格資料 → 推出它牽涉的節點 → 標記 dirty →
沿拓樸序只重算 dirty 與其下游。關鍵的剪枝在這裡：重算一個節點後，把它新展開的子件需求與快取
逐筆比對（數量 round 到 6 位、日期、peg 都一樣就算沒變），**只有真的變了才把子節點加入 dirty**。
改一個不吃緊的參數，常常第一層就剪斷了。

這三者合起來的主張是：模擬之所以能做到「秒級回答假設性問題」，不是因為算得快，而是因為
**絕大多數節點根本不必重算**。

**English.** Three mechanisms, which together are the whole reason simulation can be cheap.
*(1) An in-memory columnar store*: data lives as `dict[column] -> list[values]`, no objects, no ORM,
no dict-per-row. A row's identity is its index in those lists, and a string primary key maps to an
index through `id_index`. This buys memory density (13,000 parts is a dozen-odd lists, not
13,000 Python objects) and, more importantly, it lets a delta address a single cell as a
`(table, column, index)` triple — which is what makes mechanism (2) possible. *(2) Scenario
deltas*: scenarios form a tree with `s0` as base; a child copies nothing and carries only an
`overlay: {(table, column): {index: value}}`. Reads walk up the parent chain and take the first
overlay that has a value, falling through to base otherwise. So changing one source's
`FixedLeadTime` costs *one cell*, not a copy of the dataset. Inserted rows (e.g. a CTP trial order) get indices from a
global counter in the Store and also live only in the overlay. Commit merges the overlay into the
parent; discard unlinks the scenario. *(3) Incremental recompute*: the dependency graph's nodes are
`part@site`, with edges from `BillOfMaterial` (assembly to component) and from the
`Type=Transfer` rows of `PartSource` (destination site to source site). A changed cell maps to the nodes it touches, those are marked dirty, and only
the dirty set plus its downstream is recomputed in topological order. The pruning is the real
mechanism: after recomputing a node, its freshly exploded component demand is compared line by line
against the cache (quantity rounded to 6 decimals, plus date and peg), and children are added to
the dirty set *only if something actually changed*. Change a non-binding parameter and propagation
often stops at the first level. The combined claim is that answering a what-if question in seconds
comes not from computing fast, but from **not having to recompute almost anything**.

---

## 3. 資料模型：規格對齊的輸入層，與 Input／Control／Calculated 三層

### 表名與欄名為什麼不是我們自己取的

DeltaSim 的輸入層不是發明出來的。表名與欄名直接採用**當初交給廠商的 Data Spec**：
那份規格有 41 張表，本 PoC 落地的是其中引擎真的會讀的十一張輸入表。欄名一律用規格的
PascalCase 寫法（`PartName`、`DueDate`、`Quantity`、`FixedLeadTime`），表名採去掉命名空間的
形式——規格上的 `Mfg::ScheduledReceipt` 在這裡就叫 `ScheduledReceipt`，完整的規格名記在
`data/registry.py` 每張表的 `spec` 欄位，介面上與中文名一起顯示。

這樣做的意思很直接：**我們手上有的資料就是那份規格。** PoC 不是跑在一個對自己方便的假想模型上，
而是跑在業務單位真的交出去、雙方都已經看過的那份資料形狀上。於是「這個數字是從哪裡來的」
這個問題有一個不需要翻譯的答案：某張規格表的某一欄。改名牽動了每一個模組、每一個頁面與每一個
測試，為什麼值得付這筆錢寫在 [`docs/DESIGN.md`](docs/DESIGN.md) 第六節。

有一件事必須先講清楚，免得這一節被讀成比它實際更強的主張：**真的是規格的是「形狀」，不是
「資料」。** 每一列仍然是 `data/synth.py` 合成的，一筆真實資料都沒有。

### 十一張輸入表

| 表（規格名去命名空間） | 一列是什麼 | 要注意的欄位 |
|---|---|---|
| `Site` | 一個廠區或規劃用站別 | `Value` 是站別代號；`Region`／`Type` 目前只有顯示用途 |
| `Calendar` | 某一本日曆的某一天 | `Name`／`Date`／`Workday`。**引擎完全沒有讀它**，前置時間一律當日曆日 |
| `Part` | 一個 `料號@廠區`，也就是相依圖的一個節點 | `Type`（Make／Buy／Transfer／Config）、`SafetyStock`、`GrossDiePerWafer`。前置時間與批量**不在這裡** |
| `PartSource` | 這顆料的一條供應來源 | `FixedLeadTime`／`Yield`／`MinimumQty`／`MultipleQty`／`Priority`；`Type=Transfer` 時 `TransferPartName`／`TransferPartSite` 構成圖上的一條邊 |
| `BillOfMaterial` | 母件到子件的一條用量 | `QuantityPer`／`Scrap`／`Type`／`OptionRatio`（`Planning` 型走配比展開） |
| `Customer` | 一個客戶 | 主檔，供追溯與顯示 |
| `IndependentDemand` | 一張實際訂單的一行 | `PartName`／`Site`／`DueDate`／`Quantity`；`OrderType` 對應控制層的 `DemandType` |
| `ForecastDetail` | 一筆預測 | `PartName`／`PartSite`／`Date`／`Quantity`。**CASD 月天花板的唯一來源** |
| `ScheduledReceipt` | 一張已經在路上的採購單／工單／轉撥 | `DueDate` 是入庫日，`Quantity` 是量 |
| `OnHand` | 一個節點在某個儲位的一筆現有庫存 | `Quantity`；同一個節點可以有很多列 |
| `ProductToEDPart` | 客戶面的產品代號對到唯一的最終料號 | `Product` → `EDPartName@EDPartSite` |

### 三處語意變更

改名只是表面，真正改掉引擎行為的有三處，而三處都是向規格靠攏、不是權宜。

**(1) 前置時間、良率、批量政策搬到 `PartSource`。** 以前這些參數掛在料號上，一個料號只有一組。
規格的分法是把它們放在**來源**上：`FixedLeadTime`／`Yield`／`MinimumQty`／`MultipleQty` 全部在
`PartSource`，所以一個節點可以有好幾條來源、各有自己的參數與 `Priority`。引擎目前的規則是
**取 `Priority` 最小的那一條當主來源**；一條來源都查不到時，就當成前置 0、良率 1、沒有批量限制。
安全庫存**沒有**跟著搬——`SafetyStock` 留在 `Part` 上，這也是規格的分法而不是我們的選擇，
而且它是合理的：補到什麼水位是料號的屬性，怎麼補是來源的屬性。這個搬遷順帶讓「多來源」
第一次有地方可以表達，但也僅僅是有地方——挑主來源以外的邏輯一條都沒有，見第 7 節。

**(2) 庫存獨立成 `OnHand` 表。** `Part` 不再有 `onhand` 欄。一個節點可以有多列庫存
（`Type`／`Location`／`ExpiryDate` 各不相同），節點的期初庫存＝該節點所有 `OnHand.Quantity`
之和。引擎現在做的就是**無條件加總**：不分儲位、不看效期、庫存不會過期。
那為什麼一張表仍然比一個純量好？因為批次分層（lot layer）是補效期唯一的實作路徑，
一個欄位長不出分層，一張表可以。資料結構已經撐得起來，缺的是淨算邏輯。

**(3) 需求拆成訂單與預測兩張表。** `IndependentDemand` 是實際訂單，`ForecastDetail` 是預測。
以前兩者同住一張 `Demand` 表、靠 `demand_type == "Order"` 這個字串比較分辨；現在這件事是
**結構上的區分**——一筆需求是實單還是預測，看它住在哪張表，不必靠某一格的值寫對
（控制層的 `DemandType.consumes_ceiling` 還在，但它只決定哪幾種訂單型別要沖銷天花板）。
隨之而來的是天花板的來源換了：
**CASD 的月天花板現在直接由 `ForecastDetail` 依（`PartName@PartSite`、月）彙總 `Quantity` 得到**，
原本的 `CustomerDemand` 表取消。這裡要誠實講一句：彙總的時候 `CustomerId`／`CustomerSite` 與
日層級的 `Date` 都被丟掉了，所以天花板只剩「料號 × 月」兩個維度，客戶層級的沖銷配對不可能做
——這不是先省略以後再補，是現在的事實。`ProductToEDPart` 的角色因此縮小了：天花板已經直接長在
料號上，它現在只負責「從客戶面的產品代號找到對應的 EDPart 節點」這條追溯路徑（`/demand` 的
需求鏈用它），不再是天花板落地的必經之路。

控制層的對應也跟著改：`DemandType.value` 現在對的是 `ForecastDetail.DemandType` 與
`IndependentDemand.OrderType`。

### 三層分類：Input／Control／Calculated

表分成三層，這個分法是向 Kinaxis 學的——學的是分層本身，不是它的欄位（理由見
[`docs/DESIGN.md`](docs/DESIGN.md) 第五節，而第六節解釋為什麼「欄位不照抄」這件事在輸入層
反過來了）。分類寫在 `data/registry.py`，`/data` 頁就是照這份分類把記憶體裡現在存了什麼
攤開給人看。

**Input：上游餵進來的 master data。** 就是上面那十一張規格表。來源在上游系統，所以在這裡一律
唯讀、也一律不落檔，只住在記憶體裡。它們佔掉絕大部分的記憶體，但沒有一格是我們維護的。

**Control：我們自己在系統裡維護的設定。** PartType／DemandType／BOMType 三張表不是參考資料，
而是直接決定引擎行為的開關：`PartType.processing_rule` 決定某一類料號到底要不要開計畫單
（`Ignore` 就是不開），另外還有要不要往下展開、要不要理安全庫存；
`DemandType.consumes_ceiling` 決定哪一種需求會沖銷月天花板；
`BOMType.ratio_rule` 決定哪一種 BOM 走 `OptionRatio` 的比例展開。後兩件事在此之前是寫死在
`engine/mrp.py` 與 `engine/demand.py` 裡的字串比較（`demand_type == "Order"`、
`bom_type == "Planning"`），前一件事以前根本沒有地方可以表達。現在它們都在資料裡，
管理員可以在管理後台的「控制表」頁籤（或 PoC 的 `/data` 頁）直接改；查不到對應的 control 列時，引擎一律回退成原本的行為。
控制層的表名與欄名沒有跟著規格改——它們是我們自己的東西，規格裡也沒有對應物。

**Calculated：引擎算出來的結果，當成表來查。** PlannedOrder／NodePlan／CASD／Shortage／
DependentDemand 五張並不存在 Store 裡，而是查詢的那一刻才由 `PlanResult` 即時物化
（`engine/calc_tables.py`）。其中 `DependentDemand` 是規格裡也有的角色——引擎展開出來的相依
需求——而它在規格上就屬於引擎產出，所以放在這一層而不是輸入層是對齊的結果，不是分類上的妥協。
計算層的欄名沿用引擎內部的小寫寫法（`node`／`source_node`／`qty`／`peg`），沒有跟著輸入層改成
PascalCase；這是一條看得見的接縫，代價與理由寫在 [`docs/DESIGN.md`](docs/DESIGN.md) 第六節。

持久化的故事只有一句話：**只有我們自己維護的東西活得過重啟。** 具體就是三個檔（加一把金鑰）：
`data/control.json`（控制層三張表，管理員按「儲存設定」→ `POST /api/control/save` 寫入）、`data/workbooks.json`
（workbook／dashboard／worksheet 設定，v7 之後每一次新增、修改、刪除都自動寫入）與 `data/users.json`
（帳號與密碼 hash，見第 0 節；`data/.secret` 是 token 簽章金鑰）。下一次 `POST /api/load`
合成完資料後，若 `data/control.json` 存在就用它覆蓋預設值。
input 層每次重載都重新合成一份（在真實系統裡，這一步換成從上游重新餵一次），
calculated 層永遠重算，兩者都不需要落檔。子情境裡改 control 表走的是一般的 scenario delta，
不會落檔——要讓一個設定變成所有人的預設值，得先 commit 回 base 再存檔。

**English.** The input layer is not our schema: table and field names come straight from the Data
Spec the business handed to the vendor. That spec has 41 tables; the eleven listed above are the
input tables the engine actually reads, named as the spec names them (PascalCase fields such as
`PartName`, `DueDate`, `Quantity`, `FixedLeadTime`; table names with the namespace dropped, so
`Mfg::ScheduledReceipt` is `ScheduledReceipt` here, with the full spec name kept in
`data/registry.py`). The point is that *the data we have is that spec*, so the PoC runs against the
shape the business really handed over rather than one invented for our own convenience, and "where
does this number come from" has an answer that needs no translation: a column of a table both sides
have already read. What is real is the *shape*, not the rows — every row is still synthesised by
`data/synth.py`. Three semantic changes came with the realignment. *Lead time, yield and lot sizing
now live on `PartSource`* (`FixedLeadTime`, `Yield`, `MinimumQty`, `MultipleQty`), so a node may
have several sources with their own parameters and `Priority`; the engine takes the lowest-`Priority`
source as primary, and a node with no source at all is treated as zero lead time, unit yield and no
lot constraint. `SafetyStock` deliberately stays on `Part` — what level to replenish to is a
property of the part, how to replenish it is a property of the source. *On-hand inventory is its own
table*: `Part` no longer has an `onhand` column, a node may have many `OnHand` rows differing by
`Type`, `Location` and `ExpiryDate`, and the opening balance is their unconditional sum — nothing
ages, nothing is kept per location. A table is still better than a scalar, because lot layers are
the only way expiry can ever be implemented and a column cannot grow layers. *Demand is split in
two*: `IndependentDemand` holds real orders and `ForecastDetail` holds forecast, so order-versus-
forecast is now which table a row lives in rather than a string comparison on
`demand_type == "Order"` (the control row `DemandType.consumes_ceiling` remains, but it only decides
*which* order types consume the ceiling). The CASD monthly ceiling
now comes from `ForecastDetail` aggregated by (`PartName@PartSite`, month), and the old
`CustomerDemand` table is gone; that aggregation discards `CustomerId`, `CustomerSite` and the
day-level `Date`, so the ceiling has exactly two dimensions and customer-level matching is not
merely unimplemented but impossible against this shape. `ProductToEDPart` therefore shrinks to a
traceability path from a customer-facing product code to its EDPart node. Tables still fall into
three layers, a split borrowed from Kinaxis — the layering, not the schema. *Input* is upstream
master data: read-only here, never written to disk, most of the memory and none of the maintenance.
*Control* is the handful of settings we maintain ourselves — PartType, DemandType and BOMType are
switches that decide what the engine does: whether a class of part releases planned orders at all
(`processing_rule = Ignore` means it does not), explodes downwards, or honours its safety stock;
which kind of demand consumes the monthly ceiling (now matched against `ForecastDetail.DemandType`
and `IndependentDemand.OrderType`); and which kind of BOM explodes by `OptionRatio`. The last two
used to be strings hardcoded in `engine/mrp.py` and `engine/demand.py` and the first could not be
expressed at all; all of them now live in data an admin can edit in the console's control-table tab
(or on the PoC `/data` page), and a missing control row falls back to exactly the old behaviour. *Calculated* tables — PlannedOrder, NodePlan, CASD,
Shortage and DependentDemand — are never stored, only materialised from `PlanResult` at query time;
`DependentDemand` is in the spec too, as engine output, so placing it here is the realignment
agreeing with us rather than a compromise. The persistence story is one sentence: only what we
maintain ourselves survives a restart — `data/control.json`, `data/workbooks.json` (auto-saved on
every change since v7) and `data/users.json` (plus the `data/.secret` signing key), and nothing
else. Input is re-synthesised on every load (in production, re-fed from upstream) and calculated
tables are always recomputed, so neither needs saving. A control edit inside a child scenario is an
ordinary scenario delta and never reaches disk; making a setting everyone's default means committing
it back to base and then saving.

---

## 4. Workbook／Worksheet：畫面由 config 決定

「我們要自己的畫面」這個需求，正確的答案不是再寫一頁。DeltaSim 的 workbook 層對應的是 Maestro
的 workbook／worksheet 概念，而且刻意只對應那個概念最素樸的部分：

- **一個 worksheet 是一份設定**——資料來源（三層裡的**任何一張表**）、要哪幾個欄位（空的就是
  全部）、篩選（一個自由文字 `q` 加一串 `{欄, 運算子, 值}` 條件，運算子有
  `=`／`!=`／`>`／`>=`／`<`／`<=`／`contains`）、排序、筆數上限，以及呈現方式 `viz`
  （`table`／`stat`／`bar`／`line`／`pie`）。非表格的呈現再用三個欄位決定怎麼彙總：
  `group_by`（分組欄）、`measure`（要彙總的數值欄）、`agg`（`sum`／`count`／`avg`／`max`／`min`），
  最多 30 組。
- **一個 workbook 是一塊版面**——12 欄格線，每個 tile 指名一個 worksheet 再加上 `x`／`y`／`w`／`h`
  （`h` 一格 = 80px）。

所以新增一個畫面的成本是**一段 JSON**，不是一次部署、也不必重啟。v7 的「工作簿」「儀表板」頁（第 0 節）
與 PoC 的 `/workbook` 診斷頁都能直接編輯並即時預覽：`POST /api/worksheet/run` 收的是**整份 worksheet 設定而不是 id**，
就是為了讓還沒存檔的設定也看得到結果。

worksheet 編輯器不知道任何一張表有哪些欄位，它是去問的——`GET /api/tables` 給表清單與分層，
`GET /api/table/{name}` 給 `columns`。這條規則在剛剛那次規格改名裡價值最高：前端沒有一處寫死
欄名，所以欄名變了畫面不用跟著改。下一次規格改版（這份規格自己也會改）同理。

**存在哪裡，為什麼。** `data/workbooks.json`，跟 `data/control.json` 放在一起，理由一字不差：
輸入層重載就重來、計算層每次重算，而 workbook 與 worksheet 是**我們自己編出來的東西**，
沒有別的地方會再生出它。第 3 節那句「只有我們自己維護的東西活得過重啟」，workbook 是它的第二個例子
——也因此一併繼承了控制層的兩個缺口：整份覆寫、沒有版本，也沒有稽核。

**它刻意不是什麼。** 這一層只負責「查出來、擺上去」，以下全部沒有，而且不是排程問題：

- **沒有公式或腳本**，worksheet 不能算東西。要算就算在引擎的計算層，那裡有等價測試守著。
- **沒有自訂計算欄位**，同上。畫面上出現的每一個數字都來自某一張表的某一欄。
- **沒有跨 worksheet 連動**——沒有選取模型、沒有參數傳遞、沒有 drill-through，
  每個 tile 就是一個互不相干的查詢。
- **權限只有擁有者一條。** `WORKBOOK.owner` 在 v7 之後是建立者的登入帳號：修改與刪除都要擁有者或管理員
  （種子的 `system` 規劃人員只能讀與「另存為我的副本」）——沒有可讀名單、沒有共享設定。
  這和第 7 節第 9 項是同一個缺口剩下的那一半。

**v7 之後多了什麼（第 0 節、`CONTRACTS.md` §38）。** 容器分成兩種 `kind`——工作簿（工作表以頁籤排列）與儀表板
（磚塊拼貼，`w` 1–12、`h` 1–6、依序排）；工作表分成兩種 `kind`——`table`（上面那種）與 `pivot`（時間分段表，直接打 `/pivot`）。
`viz` 在 v7 介面裡是 `table`／`bar`／`line`／`kpi`，`agg` 多了 `distinct`。同一張 `table` 工作表放在工作簿裡永遠是可編輯的表格，
放到儀表板才依 `viz` 呈現。每一次儲存都自動落地，檔案不存在時由後端種入三本工作簿與一個儀表板。

另外要講明白一句：config 拼貼回答的是「把現有的資料換個樣子看」，不是「給我引擎算不出來的
東西」——而後者才是現場更常見的要求。所以這一層把瓶頸從「前端排不排得進來」移到了
「計算層算不算得出來」。那是改善，不是解決。

**English.** "We want our own screens" is not answered by writing another page. A *worksheet* is one
saved config over any table in any of the three layers: source table, chosen columns (empty means
all), a filter (free-text `q` plus `{column, operator, value}` clauses with
`=`/`!=`/`>`/`>=`/`<`/`<=`/`contains`), a sort, a row limit, a presentation (`table`, `stat`, `bar`,
`line`, `pie`) and — for anything but a table — `group_by`, `measure` and `agg`
(`sum`/`count`/`avg`/`max`/`min`, at most 30 groups). A *workbook* is a 12-column grid of tiles,
each naming a worksheet plus `x`/`y`/`w`/`h` (one `h` unit is 80px). A new screen therefore costs a
block of JSON rather than a deploy, and the v7 workbook/dashboard pages (and the PoC `/workbook`
page) edit it with live preview, which is why
`POST /api/worksheet/run` takes a whole worksheet config instead of an id — unsaved settings can be
run. The editor does not know any table's columns; it asks (`GET /api/tables`,
`GET /api/table/{name}`), which is exactly what made the spec rename survive without front-end
changes. Both workbooks and worksheets persist in `data/workbooks.json`, next to
`data/control.json`, for the same reason as the control layer: input is re-fed and calculated output
is recomputed, but these we authored, so nothing else would regenerate them. What the layer
deliberately is not: no formula or scripting language, no calculated columns, no cross-worksheet
linking or drill-through (tiles are independent queries, with no selection model or parameter
passing) and access control reduced to one rule — since v7 `WORKBOOK.owner` is the creator's login
and both editing and deletion are owner-or-admin (planners get a read-only view of the `system` seeds plus "save as my copy"), with no read lists, which is
what remains of item 9 in section 7. v7 also added two container kinds (workbook with sheet tabs,
dashboard with tiles), two worksheet kinds (`table`, `pivot`), the `kpi` presentation and the
`distinct` aggregate, and auto-save on every change. And one limit worth stating plainly: composing config
answers "show the data I have a different way", not "show me something the engine does not compute",
which is the more common request. It moves the bottleneck from the UI backlog to the calculated
layer. That is an improvement, not a solution.

---

## 5. 怎麼跑（PoC 診斷頁；正式系統的啟動、建置與帳號見第 0 節）

需要 Python 3.12 與 `fastapi`、`uvicorn`。這台機器上的 interpreter 是
`C:/Users/ginlo/supplynet/.venv/Scripts/python.exe`。

```bash
cd C:/Users/ginlo/simengine
python -m uvicorn app:app --port 8020      # 或 powershell -File run.ps1（含 cloudflared，第 0 節）
```

v7 之後 <http://localhost:8020> 會轉到 `/app/` 的登入頁（第 0 節）。資料集由管理員在「管理後台 → 資料集」載入，
或在 PoC 舊首頁 `/overview` 挑一個 preset（同一個 `POST /api/load`，一樣要管理員登入）：

| preset   | 規模                                        | 用途                       |
|----------|---------------------------------------------|----------------------------|
| `small`  | 約 large 的 1/50（約 260 料號）              | 開發、看懂資料長相         |
| `medium` | 約 large 的 1/5（約 2,600 料號）             | 日常示範                   |
| `large`  | 料號 ≈ 13,000、BOM ≈ 84,000、需求 ≈ 28,000  | 對齊廠商 sandbox 實查量級  |

按下 preset 之後，引擎會合成資料（同 seed 必定同結果）並跑一次全量計畫，`/overview` 會顯示載入時間、
全量時間與節點數。接著是十個 PoC 診斷頁（**歷史／診斷用**：管理員從「管理後台 → 診斷頁」連過去；
頁面 HTML 本身不擋人，但資料全走 `/api/*`，要登入 cookie）：

- `/overview` — PoC 舊首頁（也接受 `/legacy`）：選 preset、看載入與全量指標
- `/workbook` — 第一版儀表板：左側 workbook 清單、12 欄格線拼貼、worksheet 設定面板與即時預覽（第 4 節）
- `/demand` — 預測（`ForecastDetail`）彙總成月天花板、實單（`IndependentDemand`）沖銷、超額清單，
  以及從客戶面產品沿 `ProductToEDPart` 追到 EDPart 的需求鏈
- `/scenarios` — 建分支、改一格資料、看 dirty 節點與增量重算耗時、看 delta 只佔幾 KB
- `/concurrent` — 多人同時在同一份 base 上各自規劃：誰在線上、彼此看不看得到、
  一輪交錯改動的演練，以及 parent-wins 傳遞（母情境一變，沒蓋過那格的人立刻跟著變）
- `/ctp` — 輸入料號／站別／數量／交期，問「這張單能不能接、最早何時」
- `/bench` — 全量 vs 增量的對照量測，以及 scenario 記憶體隨數量的成長曲線
- `/network` — 以某個節點為根，往下畫相依網路
- `/data` — 資料瀏覽器：依 input／control／calculated 三層列出每張表、規格名與列數、分頁翻記憶體
  裡的真實資料、改 control 表的格子（會像任何改動一樣觸發增量重算）、把設定存成 `data/control.json`
- `/arch` — 技術架構：分層、一次 what-if 的生命週期、三個機制、以及限制與邊界

十個 PoC 頁共用同一個 PoC **應用程式外殼**（`static/_shell.js`）：固定頂列（產品名、情境選擇器、資料集狀態）加左側主導覽，
內容區是資料格線與緊湊工具列。這是刻意往專業供應鏈軟體的樣子靠——資訊密度高、表格優先、
說明文字留在這份 README 與 `/arch` 頁，不佔畫面。

PoC 頁是純原生 HTML／CSS／JS，不載任何外部資源（連字型與 CDN 都沒有），SVG 自己畫；v7 正式前端是 React 建置檔，
同樣零 CDN（`docs/ARCHITECTURE.md` §3.5）。所以離線、內網、沒有出口的環境都跑得起來。

**English.** Requires Python 3.12 plus `fastapi` and `uvicorn`; on this machine the interpreter is
`C:/Users/ginlo/supplynet/.venv/Scripts/python.exe`. Run `python -m uvicorn app:app --port 8020`
(or `run.ps1`, section 0) from the repo root. Since v7 <http://localhost:8020> redirects to the
`/app/` login page; an admin loads a preset from the console's dataset tab, or from the PoC landing
page at `/overview` (same admin-only `POST /api/load`):
`small` (~1/50 of large, for reading the data), `medium` (~1/5, for demos), or `large` (~13k parts,
~84k BOM lines, ~28k demands, matching what we actually measured in the vendor sandbox). Choosing a
preset synthesises the dataset — deterministic for a given seed — and runs one full plan, reporting
load time, full-plan time and node count. The ten PoC pages that follow are kept for history and
diagnostics, reachable from the admin console: `/workbook` to compose a dashboard from
worksheet config; `/demand` to see forecast aggregated into a monthly ceiling, real orders consuming
it, and the chain from a customer-facing product down to its EDPart; `/scenarios` to
branch, edit a single cell and watch the dirty set and incremental timing; `/concurrent` for several
planners working off one base; `/ctp` to ask whether an order can be promised and when; `/bench` for
full-versus-incremental measurements and the scenario memory curve; `/network` to draw the
dependency network below a chosen node; `/data` to browse every table by layer with its spec name,
page through the rows actually held in memory, edit a control cell and save the settings to disk.
All ten PoC pages share one app shell — a fixed top bar (product name, scenario selector, dataset
status), a left nav and a content area of data grids and compact toolbars — deliberately built to
look like professional supply-chain software: dense, grid-first, with the explanatory prose kept in
this README and on `/arch` rather than in the chrome. The PoC pages are plain HTML/CSS/JS with no
external resources at all — no CDN, no web fonts, hand-drawn SVG — and the v7 React build is
equally CDN-free (`docs/ARCHITECTURE.md` §3.5), so everything runs offline and inside a closed
network.

### 跑測試

```bash
cd C:/Users/ginlo/simengine
pytest tests/ -q
```

必須全綠。測試裡最要緊的一類是**增量與全量的等價測試**：對同一個 scenario 施加一串隨機改動，
一邊走 `IncrementalPlanner.recompute()`，一邊重新跑一次 `plan()`，兩者的結果必須逐欄位相等
（事件排序後比較）。這條測試是整個專案唯一真正的正確性論證——增量重算的價值完全建立在
「它和全量算出同一個答案」之上，一旦不等價，快就毫無意義。理由寫在
[`docs/DESIGN.md`](docs/DESIGN.md)。

**English.** `pytest tests/ -q`, and it must be all green. The important family of tests is
**incremental-versus-full equivalence**: apply a sequence of random changes to a scenario, drive it
through `IncrementalPlanner.recompute()`, separately re-run `plan()` from scratch, and require the
two results to be field-for-field equal (events compared after sorting). That test is the project's
only real correctness argument — the entire value of incremental recompute rests on it producing the
same answer as the full run, and without equivalence, being fast means nothing. The reasoning is in
[`docs/DESIGN.md`](docs/DESIGN.md).

---

## 6. 檔案地圖與 API 一覽

介面以 [`CONTRACTS.md`](CONTRACTS.md) 為準；那份文件是契約，本節只是導覽。

### 檔案地圖

```
simengine/
├── CONTRACTS.md          模組契約：所有類別／函式簽名、欄位命名、JSON API 表。先讀這份
├── README.md             本文件
├── app.py                FastAPI：JSON API、登入 middleware、/app 送 React 建置檔、十個 PoC 診斷頁的路由
├── auth.py               帳號（pbkdf2）、HMAC session token、預設帳號種入（第 0 節）
├── run.ps1               啟動：uvicorn 127.0.0.1:8020 ＋ cloudflared named tunnel
├── core/
│   ├── store.py          Store / Table：欄式儲存、id_index、全域 idx 配發、記憶體估算
│   ├── scenario.py       Scenario：overlay delta、parent 鏈讀取、branch／commit／discard
│   └── graph.py          Graph：(part, site) 節點、BOM 與 Transfer 邊、拓樸序、環偵測
├── engine/
│   ├── mrp.py            compute_node（單節點淨算）、plan（全量）、PlanResult（彙總／pegging／節點表）
│   ├── incremental.py    IncrementalPlanner：dirty 標記、下游傳播、逐筆比對剪枝
│   ├── demand.py         ForecastDetail → 月天花板 → 實單沖銷（convert／consume／casd）
│   ├── calc_tables.py    Calculated 層：把 PlanResult 即時物化成可分頁查詢的表
│   └── ctp.py            ctp()：開暫時分支 → 插需求 → 增量重算 → 讀承諾日 → 丟棄分支
├── data/
│   ├── schema.py         SCHEMA 常數：對齊廠商 Data Spec 的輸入十一表（PascalCase 欄名）
│   ├── registry.py       三層分類、control 表定義、規格對照（spec／note）：
│   │                     layer／來源／可否編輯／是否常駐
│   ├── control.json      控制層三張表：管理員按下「儲存設定」後才出現（git 忽略）
│   ├── workbooks.json    工作簿／儀表板／工作表設定：第一次有人開工作簿就種入並自動存（git 忽略）
│   ├── users.json        帳號與密碼 hash：第一次啟動自動種入（git 忽略）
│   ├── .secret           token 簽章金鑰：第一次用到自動產生（git 忽略）
│   └── synth.py          合成資料產生器：PRESETS 與 generate()，deterministic
├── web/                  v7 正式前端（React 18 + AG-Grid + AntD + react-router + recharts；Vite）
│   ├── src/              App.tsx 路由表 · api/ · app/（auth、scenario、theme）· shell/ · components/ · pages/
│   ├── legacy_src/       v6 規劃工作區，僅供參考，不建置
│   └── dist/             npm run build 產出，FastAPI 在 /app/ 送出（git 忽略）
├── static/               十個 PoC 診斷頁（歷史／診斷用，管理員從管理後台連過去）
│   ├── index.html        PoC 舊首頁（/overview）：選 preset、看載入與全量指標
│   ├── workbook.html     第一版儀表板：workbook 清單、格線拼貼、worksheet 設定與即時預覽
│   ├── demand.html       需求轉換：預測彙總成天花板、實單沖銷與超額、產品需求鏈
│   ├── scenarios.html    Scenario 樹、改一格、增量重算、delta 用量
│   ├── concurrent.html   併行規劃：多人同源不同算、隔離驗證、parent-wins 傳遞
│   ├── ctp.html          接單可承諾試算
│   ├── bench.html        全量 vs 增量 benchmark、scenario 記憶體曲線
│   ├── network.html      相依網路圖（自繪 SVG）
│   ├── data.html         資料瀏覽器：三層表清單、分頁資料表、改 control 格、存設定
│   └── arch.html         技術架構：分層、what-if 生命週期、限制與邊界
├── docs/
│   ├── DESIGN.md         工程理由：為什麼這樣設計、哪裡會先壞
│   └── ARCHITECTURE.md   正式系統架構：量測數字、持久化／整合／身分驗證設計、前端、分階段計畫、風險
└── tests/                pytest（280 個）：store／scenario／graph／mrp／增量等價／ctp／synth／
                          需求轉換與 CASD 等價／併行規劃／registry／control／
                          test_api_v7（登入、角色、情境記錄、批次模擬、KPI、工作簿 v2、管理後台）
```

資料形狀刻意照台積電的規劃階層長：`CASDP-*`（Config）→ `JDP-*`（Config）→ `SNP-*`（Make）
→ `TM32-*` 晶圓（Make）→ 製程站別 `*-SORT / *-BUMP / *-ASSY / *-TEST`（Make）→ `RAW-*`（Buy），
站間有 Transfer。CASDP→JDP→SNP 之間用 `BillOfMaterial.Type="Planning"` ＋ `OptionRatio`
（同母件子件比例合計 100）做比例展開，其餘走 `Normal`；晶圓到顆的換算用
`QuantityPer = 1/GrossDiePerWafer`，良率放 `PartSource.Yield`。
這些名字是合成的，不含任何真實資料——**規格是真的，列是假的**。

**English.** Interfaces are defined by [`CONTRACTS.md`](CONTRACTS.md) — that file is the contract,
this section is only a guide. `app.py` serves the JSON API behind a login middleware, the React build
at `/app/` and ten PoC diagnostic pages; `auth.py` holds accounts and session tokens; `web/` is the
v7 front end (the v6 workspace is kept in `web/legacy_src/`); `core/` holds the
columnar store, the scenario overlay and the dependency graph; `engine/` holds single-node netting
plus the full plan, the incremental planner, forecast-ceiling conversion and consumption, the
materialiser for calculated tables, and capable-to-promise; `data/` holds the eleven-table
spec-aligned input schema, the three-layer registry with the control tables and their spec
cross-reference, the deterministic synthetic generator, and the files we persist (control
settings, workbooks, users and the signing key); `static/` holds the ten PoC pages; `tests/` covers
each module plus the equivalence property and the v7 API. The synthetic data deliberately mirrors TSMC's planning
hierarchy — `CASDP-*` and `JDP-*` config levels down through `SNP-*`, `TM32-*` wafers, the
SORT/BUMP/ASSY/TEST process stages, and purchased `RAW-*` parts, with transfers between sites.
Config levels explode proportionally via `BillOfMaterial.Type="Planning"` and `OptionRatio`
(children of one parent summing to 100); everything else is `Normal`. Wafer-to-die conversion is
`QuantityPer = 1/GrossDiePerWafer`, with yield on the source. All of these names are synthetic and
contain no real data: the schema is real, the rows are not.

### API 一覽

前端只准走這些端點，完整的 body／response 欄位見 `CONTRACTS.md` 第 8 節與〈追加契約 v2〉～〈v7〉。
除 `/api/health`、`/api/login`、`/api/logout` 外**全部要登入**（Bearer token 或 cookie `ds_session`）；標「admin」的要管理員。

| 群組       | 端點                                                                                   |
|------------|----------------------------------------------------------------------------------------|
| 認證（v7） | `POST /api/login`、`POST /api/logout`、`GET /api/me`、`POST /api/me/password`          |
| 狀態與載入 | `GET /api/state`、`POST /api/load`（admin）、`GET /api/health`                          |
| Scenario   | `POST /api/scenario`、`GET /api/scenario/{sid}`、`PATCH /api/scenario/{sid}`、`DELETE /api/scenario/{sid}`、`POST /api/scenario/{sid}/commit`（後三者：擁有者或 admin） |
| 模擬       | `POST /api/scenario/{sid}/change`（單格，PoC 頁用）、`POST /api/scenario/{sid}/changes`（v7「執行模擬」：批次套用、拒絕 s0）、`GET /api/scenario/{sid}/changes`（變更紀錄）、`GET /api/scenario/{sid}/kpis?vs=`（四個 KPI）、`GET /api/scenario/{sid}/summary` |
| 樞紐（v6） | `GET /api/scenario/{sid}/pivot`、`GET /api/scenario/{sid}/pivot/compare?vs=`            |
| 檢視       | `GET /api/scenario/{sid}/node`、`GET /api/scenario/{sid}/diff`、`GET /api/parts`、`GET /api/network` |
| 分析       | `POST /api/ctp`、`POST /api/benchmark`（admin）                                        |
| 併行規劃   | `GET /api/planners`、`POST /api/concurrent/demo`（admin）                              |
| 需求與天花板 | `GET /api/scenario/{sid}/casd`、`GET /api/scenario/{sid}/demand-chain`、`POST /api/scenario/{sid}/customer-demand`（新增一筆月預測；v5 之後落在 `ForecastDetail`） |
| 資料瀏覽   | `GET /api/tables`（三層表清單、規格名與列數，v7 每張表多 `whatif`）、`GET /api/table/{name}`（分頁／搜尋／排序，列以二維陣列回傳，欄名在 `columns`） |
| Workbook   | `GET /api/workbooks`、`POST /api/workbooks`（upsert，v7 自動落地）、`DELETE /api/workbooks/{id}`（擁有者或 admin）、`POST /api/worksheets`、`DELETE /api/worksheets/{id}`、`POST /api/worksheet/run`、`POST /api/workbooks/save`（僅供 PoC 頁） |
| 設定維護   | `POST /api/table/{name}/cell`（只接受 control 表，admin）、`POST /api/control/save`（admin）、`GET /api/control/status` |
| 管理後台（v7，admin） | `GET /api/admin/engine`、`GET /api/admin/audit`、`GET /api/users`、`POST /api/users`、`DELETE /api/users/{username}`、`POST /api/users/{username}/password` |
| 架構自述   | `GET /api/arch`（各模組真實行數，架構頁用的是實數不是寫死）                              |

`POST /api/scenario/{sid}/commit` 除了把差異併回母情境，還會把受影響的節點傳播給
**母情境與它底下所有子孫的 planner** 並各自增量重算，回傳 `propagated` 陣列——
這就是 parent-wins：沒有自己蓋過那一格的人，立刻看到新的母情境值。

`POST /api/table/{name}/cell` 的回傳與 `/change` 同形狀，因為它就是 `/change`：
改一格 control 設定和改一格 master data 走完全同一條路——推出髒節點、增量重算、回報耗時。
差別只在 input 表拒絕這個端點，而 control 表的值在 `POST /api/control/save` 之後會留下來。

`POST /api/worksheet/run` 是唯一一個收「整份設定」而不是 id 的端點，理由在第 4 節：
編輯中的 worksheet 還沒存檔也要能預覽。它和 `GET /api/table/{name}` 共用同一條查詢路徑，
所以 worksheet 看得到的數字不可能是資料瀏覽器看不到的數字——一條查詢路徑，一個答案。

**English.** The front end may use only these endpoints; exact bodies and response fields are in
section 8 of `CONTRACTS.md` and the v2–v7 addenda. Everything under `/api/*` except health, login
and logout requires a session (Bearer token or the `ds_session` cookie); the rows marked admin
require the admin role. `POST /api/worksheet/run` is the one endpoint
that takes a whole config instead of an id, so an unsaved worksheet can be previewed; it shares the
query path with `GET /api/table/{name}`, which means a worksheet cannot show a number the data
browser cannot — one query path, one answer.

---

## 7. 未實作清單 / Not implemented

**這是整份文件最重要的一節。** 下面每一項都是商用引擎有、DeltaSim 沒有的能力。
它們不是「還沒排到」的待辦事項，而是這個 PoC 的邊界；把它們列清楚，才能讓前面的量測數字
有意義——否則「我們自己做的比較快」只是在比較兩個不同的東西。
每項後面一句話說明「要補大概得做什麼」，那句話同時也是成本的下限，不是估算。

| # | 未實作 | 要補大概得做什麼 |
|---|--------|------------------|
| 1 | **有限產能／限制式排程**（finite capacity, constraint scheduling） | 目前所有 planned order 都假設產能無限、要多少有多少。要補需引入資源表與時段產能桶、把淨算從「單節點獨立」改成「跨節點競爭同一資源」，並決定超載時誰被推遲——這等於再寫一顆排程器，而且會讓節點之間產生新的相依（共用資源），破壞目前「下游傳播即可」的剪枝假設。 |
| 2 | **替代料、替代群組與多來源選擇**（alternates, substitution, multi-sourcing） | `BillOfMaterial.Alternate` 與 `PartSource` 的 `Priority`／`SupplierId`／`SourceId`／`OrderPolicy` **現在都是真的欄位，但引擎只做一件事：挑 `Priority` 最小的那一條來源**。沒有替代群組、沒有缺料回退、沒有按比例分給多個來源；`Alternate` 上寫什麼都不會改變展開結果。要補需在展開時做選料決策（優先序、比例、剩餘量回退），而選料結果會依庫存狀態改變，使同一節點的展開不再是純函式，增量比對的「逐筆相等」判定也要跟著重寫。 |
| 3 | **生效日期**（date effectivity） | `PartSource` 與 `BillOfMaterial` 都有 `EffectiveInDate`／`EffectiveOutDate`，資料載得進來、`/data` 與 workbook 上看得到，而**引擎一行都沒有讀**：`Graph.build` 照樣把每一條 BOM 當成永遠有效，一條早已失效的來源照樣會被挑成主來源。**這比缺一個欄位更糟**——缺的欄位沒人會誤會，在畫面上看得到的欄位會讓人以為這件事已經做好了。要補需讓圖的邊依需求日期決定存不存在，相依圖從靜態變成隨時間切片，`Graph.build` 與拓樸序都得按期別重算或改為帶時間維度查詢。 |
| 4 | **效期與保存期限**（expiry, shelf life） | 庫存已經是一張獨立的表（`OnHand`，一個節點可以有多列，帶 `Type`／`Location`／`ExpiryDate`），但**引擎就是把該節點所有 `Quantity` 無條件加總成一個期初數字**：不分型別、不分儲位、不看效期、不會過期。`ExpiryDate` 同樣是「有欄位、沒行為」。要補需把加總換成帶批次日期的層（lot layer）、淨算時按 FIFO／效期扣帳並處理到期報廢，running balance 從一個數字變成一組有時效的桶——好消息是資料結構已經撐得起來，壞消息是淨算得重寫。 |
| 5 | **多階搜尋**（MLS, multi-level search） | 現在是單純的逐階下推，不會為了達成某個交期回頭在多階之間搜尋可行組合。要補需在展開之上加一層搜尋（拉動／推動混合、跨階的替代與提前決策與回溯），這是獨立的一顆求解器，而不是淨算的延伸。 |
| 6 | **跨期消耗與時間柵欄**（consumption windows, time fences） | 沖銷**已經做了一半**：`ForecastDetail` 依（`PartName@PartSite`、月）彙總成月天花板，`IndependentDemand` 的實單在**同一個月桶內**沖銷它，該月總需求＝`max(天花板, 實單)`，超出的量標示為超額（見 `/demand`）。但只有這樣而已，而且規格對齊之後有一件事要說得更明白：**彙總時 `CustomerId`／`CustomerSite` 與日層級的 `Date` 就被丟掉了**，所以客戶層級的配對不是還沒做，是對著現在這個形狀做不出來。另外沒有跨期消耗（實單吃不到前一期或後一期沒用完的預測）、沒有消耗順序規則（哪張單先吃、以客戶還是以料配對）、也沒有任何時間柵欄（DTF／PTF／凍結期）；`ForecastDetail.Category` 與 `DemandType` 兩欄除了被控制層的 `DemandType` 用來判斷要不要沖銷之外，不影響任何配對。要補需把消耗從「單月配對」擴成「帶視窗、帶維度的跨期配對」，並讓增量重算理解「改一筆實單會波及鄰近期別」這種非本地效應——目前的沖銷之所以能保持單節點內運算、不動相依圖，正是因為它不跨期。 |
| 7 | **配量與公平分配**（allotments, fair-share allocation） | 供給短缺時，現在就是誰的日期早誰先拿，沒有客戶配額、沒有公平分攤。要補需在淨算外加一層分配器，按客戶／通路／優先序把有限供給切分，而分配是全域決策——它會把目前「節點各算各的」結構改成需要一次看完所有需求才能定案。 |
| 8 | **真正的日曆與班別運算**（calendar / shift arithmetic） | `FixedLeadTime` 一律當**日曆日**直接減，`Calendar` 表有載入但未參與任何日期計算，週末與假日不會跳過，班別、產能日曆、跨時區都沒有。規格對齊之後 `Calendar` 還多了 `Name`（也就是允許多本日曆），而它和 `Site` 一樣**沒有任何一欄被日期運算讀到**。另外 `PartSource.DockToStockLeadTime` 也完全不計入，前置時間從頭到尾只有 `FixedLeadTime` 一段。要補需把所有日期加減改走工作日曆函式（並為每個站別綁定它自己的日曆），這會動到 `mrp.py` 裡每一處 `release_date` 推算與所有既有測試的預期值。 |
| 9 | **多使用者與權限**（multi-user auth）——**v7 補了一半** | **有的**：登入（本機帳號、pbkdf2、HMAC token 12 小時）、兩種角色（planner／admin）、情境與工作簿的擁有者規則（提交、丟棄、刪除要擁有者或管理員）、`s0` 經 `/changes` 不可直接改、記憶體內的稽核與變更紀錄（第 0 節、`docs/ARCHITECTURE.md` §1.7）。**沒有的**：SSO／OIDC、情境可讀名單與 commit 到 base 的審核（所有登入者看得到所有情境）、任何鎖——兩個請求同時改同一個情境的行為仍是未定義、樂觀並發檢查、planner 的記憶體上限；PoC 用的單格 `/change` 對 `s0` 仍放行。要補需對接 IdP、把 ACL 掛到情境樹、每情境寫鎖與全域鎖，以及稽核落檔。 |
| 10 | **耐久保存**（durable persistence） | **只有 control 三張表、workbook／worksheet 設定與帳號會落檔**（`data/control.json` 要人按下儲存；`data/workbooks.json` 與 `data/users.json` 自動寫）。input 的 master data 與整棵 scenario 樹仍然只活在記憶體裡，`uvicorn` 一停就全部消失：**沒有 input 資料的快照／還原，也沒有 scenario 樹的快照／還原**——昨天建的分支、改的那幾格、算出來的承諾日，連 v7 的變更紀錄與稽核事件，重啟後一樣找不回來，重開就是重新合成一份資料加一棵只有 base 的樹。workbook 設定留得下來這件事不要被當成持久化解決了：那是幾 KB 的設定檔整份覆寫，和幾百 MB 的資料與一棵有狀態的樹不是同一個問題。要補需設計序列化格式（base 欄式快照 ＋ overlay 的 append-only log）、載入與重放路徑、版本相容與壓實（compaction）策略——這是把 PoC 變成系統的那一步，也是工作量最大的一步。 |

控制層本身也有一條要講明白：`PartType.processing_rule` 的四個值裡，**目前只有 `Ignore` 真的會改變
引擎行為**（不開計畫單、不往下展開）。`MRP`／`MPS`／`MPSConfig` 在資料上區分得出來，但本 PoC 只實作
了一種淨算演算法，三者算出來的結果完全相同——它們現在是標記，不是行為。真的要讓 MPS 與 MRP 分家，
得先有主排程層獨立的凍結期與批量政策，那是第 6 項與第 1 項的延伸。

### 有欄位、沒行為（規格對齊的副作用）

採用規格欄名的代價必須一次講完：有一批欄位現在**確實存在、載得進記憶體、在 `/data` 與 workbook
上看得到，但引擎從來不讀它**。一個看起來已經實作、實際上被忽略的欄位，比一個根本不存在的欄位
更會騙人——缺的東西沒人會誤會，在畫面上出現的東西會被當成功能。所以列在這裡：

| 表 | 有欄位但引擎不讀 | 後果 |
|---|---|---|
| `PartSource` | `EffectiveInDate`／`EffectiveOutDate`、`OrderPolicy`、`DockToStockLeadTime`、`SupplierId`／`SourceId` | 失效的來源照樣會被挑來用；前置時間只算 `FixedLeadTime` 一段；批量只做 `MinimumQty`／`MultipleQty` 取整，`OrderPolicy` 填什麼結果都一樣；供應商欄位只是標籤 |
| `BillOfMaterial` | `Alternate`、`EffectiveInDate`／`EffectiveOutDate` | 沒有替代料；每一條 BOM 永遠有效 |
| `OnHand` | `Type`／`Location`／`ExpiryDate` | 一律加總成一個期初數字，庫存不會過期 |
| `IndependentDemand` | `OrderPriority`、`RequestDate`、`Status`、`Line` | 短缺時仍然是日期早的先拿，優先序不影響任何結果；一律以 `DueDate` 結算而不看 `RequestDate`；不會因 `Status` 排除任何一行 |
| `ScheduledReceipt` | `StartDate`、`Status`、`Supplier`、`Type` | 一律當成 `DueDate` 當天入庫的一筆收料，不分型別、不看狀態 |
| `ForecastDetail` | `CustomerId`／`CustomerSite`、`Category`、日層級的 `Date` | 彙總到「料號 × 月」的時候就被丟掉（見上表第 6 項） |
| `Part` | `UnitOfMeasure`、`ProductGroup1`／`TM6`／`StageSegmentL1`、`AdjustedGrossDiePerWafer` | 沒有單位換算；分群欄位只用於顯示與搜尋。`GrossDiePerWafer` 是合成資料拿來推 `QuantityPer` 用的，引擎淨算時也不讀它 |
| `Site`／`Customer`／`Calendar` | 整張表 | 載進來供顯示與追溯，沒有任何引擎行為讀它們（`Calendar` 見上表第 8 項） |

這張表的用途不是道歉，是**防止誤讀**：欄位齊不等於功能齊。反過來說，這也是對齊規格真正買到的
東西——以前這些能力缺在「我們的模型裡沒有這個概念」，現在缺在「這一欄沒有人讀」。
後者是一句話就說得清楚的缺口，前者連要補什麼都要先吵一輪。

另外還有幾項不在表內但同樣要說明白：沒有 ETL／整合（資料靠 `data/synth.py` 合成，不接任何來源
系統，`data/control.json` 與 `data/workbooks.json` 也都是我們自己寫出來的而不是誰餵進來的）、
稽核軌跡只在記憶體裡（v7 記了誰在什麼時候改了哪一格、登入、載入、提交、丟棄、使用者管理，最近 5,000 筆，
管理後台看得到；但重啟即消失，而會留下來的 control 設定與 workbook 設定仍然沒有版本）、沒有例外告警與工作流、沒有樞紐分析與匯出（workbook 只能把現有的欄位擺上版面，
不能算新的數字，見第 4 節）、`Graph` 遇到環只會跳過回邊並記錄而不中止（真實環境的循環供應
需要明確語意）、數量是連續值而非整數規劃（lot size 只做 min／multiple 取整）。

**English — Not implemented.** This is the most important section in the document. Each row below
is a capability a commercial engine has and DeltaSim does not. These are not a backlog; they are the
boundary of the PoC, and stating them is what makes the measurements above meaningful — otherwise
"ours is faster" is just comparing two different things. The one-line note on each is what adding it
would involve, which is a lower bound on cost, not an estimate.

1. **Finite capacity / constraint scheduling** — every planned order currently assumes unlimited
   capacity. Adding it means resource tables and bucketed capacity, turning netting from
   per-node-independent into cross-node competition for shared resources, and deciding who gets
   pushed out when overloaded. That is a second solver, and shared resources create dependencies
   that break the current "propagate downstream only" pruning assumption.
2. **Alternates, substitution groups and multi-sourcing** — `BillOfMaterial.Alternate` and
   `PartSource.Priority` / `SupplierId` / `SourceId` / `OrderPolicy` are all real columns now, and
   the engine does exactly one thing with them: it picks the lowest-`Priority` source. No
   substitution groups, no fallback when short, no split across sources; whatever `Alternate` says
   changes nothing. Adding it means a sourcing decision during explosion (priority, ratio, fallback
   on remaining quantity), which makes a node's explosion no longer a pure function of its inputs
   and forces the incremental line-by-line comparison to be redefined.
3. **Date effectivity** — `PartSource` and `BillOfMaterial` both carry `EffectiveInDate` and
   `EffectiveOutDate`; the data loads, `/data` and the workbook show it, and **the engine never
   reads a single one of them**: `Graph.build` treats every BOM line as permanently in effect, and a
   source that expired last year is still eligible to be the primary one. That is *worse* than a
   missing column — nobody misreads an absence, while a column on screen is taken for a feature.
   Adding it means edges whose existence depends on the demand date, which turns the static
   dependency graph into something sliced by time, changing both `Graph.build` and the topological
   order.
4. **Expiry / shelf life** — inventory is its own table now (`OnHand`, many rows per node, with
   `Type`, `Location` and `ExpiryDate`), but the engine sums every `Quantity` unconditionally into
   one opening number: no types, no locations, no expiry, nothing ages. `ExpiryDate` is another
   column with no behaviour behind it. Adding it means replacing that sum with lot layers,
   FIFO/expiry-aware consumption and scrapping at expiry, so the running balance becomes a set of
   time-limited buckets rather than one number. The good news is that the data shape already
   supports it; the bad news is that netting has to be rewritten.
5. **Multi-level search (MLS)** — explosion is a plain level-by-level push; there is no search
   across levels for a feasible combination that meets a date. Adding it means a search layer above
   explosion (pull/push mixing, cross-level substitution and pull-in with backtracking), which is a
   separate solver rather than an extension of netting.
6. **Consumption windows and time fences** — consumption is half built: `ForecastDetail` aggregates
   by (`PartName@PartSite`, month) into a monthly ceiling, orders from `IndependentDemand` consume
   it *within the same month bucket*, the month's total demand is `max(ceiling, orders)` and the
   excess is flagged as over-ceiling (see `/demand`). That is all of it, and the realignment makes
   one limit sharper: the aggregation discards `CustomerId`, `CustomerSite` and the day-level
   `Date`, so customer-level matching is not pending, it is impossible against this shape. Beyond
   that there is no cross-period consumption (an order cannot eat an unused neighbouring period's
   forecast), no consumption-order rules, and no fences (DTF/PTF/frozen). Adding it means widening
   matching from one month to a window with dimensions, plus an incremental planner that understands
   a non-local effect: editing one order changes forecast in neighbouring periods. Today's
   consumption stays inside one node and leaves the graph alone precisely because it never crosses
   periods.
7. **Allotments and fair-share allocation** — when supply is short, earliest date simply wins; there
   are no customer allotments and no fair-share split. Adding it means an allocation layer over
   netting, and allocation is a global decision — it replaces today's "each node nets on its own"
   structure with one that must see all demand before committing.
8. **Real calendar / shift arithmetic** — `FixedLeadTime` is subtracted as **calendar days**; the
   `Calendar` table is loaded but participates in no date arithmetic, so weekends and holidays are
   not skipped, and shifts, capacity calendars and time zones do not exist. The realignment even
   added `Name` to `Calendar` (the spec allows several named calendars), and like `Site` it has no
   column any date computation reads; `PartSource.DockToStockLeadTime` is likewise ignored, so lead
   time is one segment only. Adding it means routing every date computation through
   working-calendar functions with per-site calendars, touching every `release_date` derivation in
   `mrp.py` and the expected values of every existing test.
9. **Multi-user auth** — *half done in v7*: local accounts (pbkdf2, HMAC tokens valid 12 h), two
   roles (planner/admin), owner-or-admin rules for committing, discarding and editing scenarios and
   for deleting workbooks, `s0` refused by the batch `/changes` endpoint, and an in-memory audit
   trail plus per-scenario change log (section 0, `docs/ARCHITECTURE.md` §1.7). Still missing:
   SSO/OIDC, read lists and approval for commits to base (every login sees every scenario), any
   locking — two requests changing one scenario concurrently remain undefined — optimistic
   concurrency, a memory budget for planners, and the PoC single-cell `/change` still accepts `s0`.
10. **Durable persistence** — **the three control tables, the workbook/worksheet config and the
    user accounts are the only things written to disk** (`data/control.json` only when someone
    presses save; `data/workbooks.json` and `data/users.json` automatically). Input master data and the
    whole scenario tree still live in memory alone and disappear when `uvicorn` stops: there is
    **no snapshot or restore of input data and none of the scenario tree**, so yesterday's branch,
    the cells edited in it, the promise dates computed from it and v7's change log and audit events
    are gone, and restarting means
    synthesising the dataset again onto a tree with nothing but base. Saved workbooks should not be
    read as persistence being solved: that is a few kilobytes of config rewritten whole, not
    hundreds of megabytes of data and a tree with state. Adding it means a
    serialisation format (a columnar base snapshot plus an append-only overlay log), load and replay
    paths, and version-compatibility and compaction strategies. This is the step from PoC to system,
    and the largest single piece of work on the list.

**Columns with no behaviour.** Adopting the spec's field names has a cost that has to be stated in
one place: a set of columns now exists, loads into memory and appears in `/data` and in workbooks
while the engine never reads it. `PartSource`: `EffectiveInDate`/`EffectiveOutDate`, `OrderPolicy`,
`DockToStockLeadTime`, `SupplierId`/`SourceId`. `BillOfMaterial`: `Alternate`,
`EffectiveInDate`/`EffectiveOutDate`. `OnHand`: `Type`, `Location`, `ExpiryDate`.
`IndependentDemand`: `OrderPriority`, `RequestDate`, `Status`, `Line`. `ScheduledReceipt`:
`StartDate`, `Status`, `Supplier`, `Type`. `ForecastDetail`: `CustomerId`/`CustomerSite`,
`Category`, the day-level `Date`. `Part`: `UnitOfMeasure`, `ProductGroup1`/`TM6`/`StageSegmentL1`,
`AdjustedGrossDiePerWafer` (and `GrossDiePerWafer`, which the generator uses to derive `QuantityPer`
but the engine never reads while planning). `Site`, `Customer` and `Calendar` are loaded whole for
display and traceability with no engine behaviour at all. A column that looks implemented and is
ignored misleads more than one that is absent, which is why the list is spelled out rather than
summarised. The flip side is what the realignment actually bought: these gaps used to be "our model
has no concept for that" and are now "nothing reads that column" — the second is a gap you can
state in one sentence.

Also outside the table but equally true: there is no ETL or integration (data comes only from
`data/synth.py`, and `data/control.json` and `data/workbooks.json` are written by us rather than fed
from anywhere), an audit
trail that lives only in memory (since v7: who changed which cell when, logins, loads, commits,
discards and user management, the last 5,000 events, visible in the admin console and gone on
restart — while the two persisted config files still have no versions), no exception alerting or workflow,
no pivot or export tooling (a workbook can place existing columns on a grid but cannot compute a new
number, see section 4), cycles in the graph are logged and the back edge skipped rather than
treated with real semantics, and quantities are continuous rather than integer-programmed (lot
sizing does min and multiple rounding only).

---

## 8. 這個 PoC 證明了什麼、沒證明什麼

**證明了：** 欄式儲存 ＋ overlay delta ＋ 增量重算這三個機制是可自建的，在本機、單租戶、
13,000 料號量級下會動，而且記憶體與時間的數字可以被量到、被複查、被質疑。
它也證明了 Kinaxis 之所以要做版本鏈、8,192 版本上限、bit-array 可見性這些複雜設計，
動機是多租戶與 TB 級規模——而不是 MRP 本身需要它們。
再加上一件規格對齊之後才成立的事：這些數字是在**我們當初交給廠商的那份輸入規格**上量出來的，
所以「你們的模型跟我們的模型不是同一回事」這個反駁，在這份 PoC 上已經沒有立足點。

**沒有證明：** 沒有證明我們應該自建。它沒有涵蓋第 7 節那十項以上的規劃語意，而那些語意
才是規劃人員每天真正在用的東西；它**跑在真的資料形狀上，但沒有跑過真實資料**——規格是真的，
每一列都是 `data/synth.py` 合成的，這兩件事不能混著講。它也沒有經過任何併發與可靠性考驗、
沒有維運歷史。它能支持的結論只有一句：**「核心引擎做不出來」這個理由不成立**；
要不要自建，取決於第 7 節那張表值不值得我們自己扛。那是另一場討論，而且應該拿著這份清單討論。

**English.** *What it shows:* the three mechanisms — columnar store, overlay deltas, incremental
recompute — are buildable in-house, they work on one machine for a single tenant at ~13k parts, and
the memory and timing numbers can be measured, re-run and challenged. It also shows that the
motivation for Kinaxis's version chains, 8,192-version ceiling and bit-array visibility is
multi-tenancy and terabyte scale, not MRP itself. And since the realignment, those numbers were
measured against the input spec the business actually handed to the vendor, so "your model is not
our model" is no longer available as an objection to this PoC. *What it does not show:* it does not
show that we should build. It covers none of the ten-plus planning semantics in section 7, which are
what planners actually use every day; it runs on the real data *shape* but has never run on real
data — the schema is real, every row is synthesised by `data/synth.py`, and the two must not be
conflated. It has faced no concurrency or reliability testing and has no operational history. The only conclusion it supports is that
"we couldn't build the core engine" is not a valid reason. Whether to build depends on whether that
table in section 7 is work we want to own — a different discussion, and one that should be held with
this list on the table.
