# AGENTS.md — 給 AI 助理（Claude Code／Copilot／Cursor／公司內部 agent）的專案說明

> **第一次接觸這個專案的 AI：先讀 `docs/AI_CONTEXT.md`**（專案全貌、歷史緣由、哪些名字和文件是舊的），再回來讀這份。
> 這一份是給「要在這個 repo 裡寫 code 的 AI」看的。人類請先讀 `docs/ONBOARDING.md`（新手導讀），再看 `README.md`。
> 讀完這份（約 5 分鐘）就能開工；要查細節時照第 9 節的「讀取順序」去翻，不要整個 repo 掃一遍。
> 每一條都是事實，不是建議；與下面文件衝突時以 `CONTRACTS.md` 為準。

## 1. 這是什麼（30 秒版）

**DbSim** = 供應鏈模擬規劃系統（類 Kinaxis RapidResponse 的縮小版）：
- **引擎**在 Python 程序記憶體裡算：欄式 Store（基準資料一份）＋ 情境 overlay（只存改過的格）＋ 增量重算（只算被波及的節點）＋ 全域 pass（產能／替代／配額／MLS）＋ ATP/CTP。
- **真相在 MariaDB**：基準資料快照、每一次改動事件、情境 delta 鏡像、每次重算的結果（有歷史）、使用者／工作簿／控制表文件。重啟從 DB 還原，不讀來源檔。
- **前端** React 18 ＋ antd ＋ AG-Grid（`web/`），**API** FastAPI（`app.py`），**DB** MariaDB 11.8（port 3307），**服務** port 8030。
- 它是 DeltaSim（純 in-memory 版）的完整複本＋持久層替換；DeltaSim 已退役，所有開發在這個 repo。

## 2. 四條不可違反的規則

1. **預設 = 上一版行為。** 任何新開關的預設值必須讓計畫結果一模一樣；`tests/test_pipeline_golden.py` 的黃金摘要（`tests/golden/`）把關，黃金值不可隨手更新。
2. **增量 = 冷啟動。** 改動後 `IncrementalPlanner` 的結果必須等於 `plan()` 重算（`tests/test_incremental.py`、`conftest.assert_plans_equal`）。
3. **決策即資料。** 全域 pass 不改計畫，只寫 `ConstraintDeferral／SubstitutionDecision／AllocationDecision／MlsDecision` 表；節點 pass 讀表。這四張表不進 commit、不可被 what-if 編輯。
4. **開關一律走 `engine/policy.py:resolve()`。** 任何 pass 不得直接讀控制表。新開關先登記在 `data/knobs.py`。

加上三條工程規則：
- **不要寫 `data/*.db`、不要 commit `.env`、不要把真實料號／客戶單號／供應商文件放進 repo**（真實資料的 what-if 種子在 git-ignored 的 `data/scenario_seeds_local.py`）。
- **測試一律跑在 `dbsim_test` 資料庫**（`tests/conftest.py` 自動切換），不要用 `TestClient(app)` 碰正式 `dbsim`。
- **畫面與 API 的形狀是合約**：改回傳欄位或路徑要同步改 `CONTRACTS.md`、`web/src/api/types.ts`、對應測試。

## 3. 怎麼跑（Windows，PowerShell）

```powershell
.\run_db.ps1 start                              # 可攜式 MariaDB :3307（docs/GUIDE.md §2.2 有安裝法）
copy .env.example .env                          # 填 DB 密碼
.venv\Scripts\python tools\init_db.py           # 建 database／帳號／固定表（冪等）
.\run.ps1 -today 2026-07-23                     # :8030，啟動時從 DB 還原上一世代（DELTASIM_AUTOLOAD=1）
.venv\Scripts\python -m pytest tests -q         # 1,077 個測試，一次跑完約 10 分半；不要和重啟 8030 同時進行（見 §8）
.venv\Scripts\python tools\smoke_db.py small    # 載入→改值→假裝重啟→逐格比對
cd web; npx tsc --noEmit; npx vite build        # 前端（web/dist 不進 git）
```

Python 用 repo 內 `.venv`（3.12）。環境變數：`DELTASIM_TODAY`（規劃日，合成資料 2026-10-08、sample0723 2026-07-23）、`DELTASIM_AUTOLOAD`、`DBSIM_DB_*`（見 `.env.example`）。

## 4. 檔案地圖（只列會改到的）

```
app.py              FastAPI，約 8,900 行、147 個端點。區段：State／scenario meta／events 鉤子／load_dataset／
                    _replay／tables & cell edit／scenario ops／demand conversion／balance／workbooks／
                    control／derived／admin queries／static。搜尋 "# ----" 分段註解。
auth.py             登入、角色（admin / planner / am / buod / ppd）、token；users 文件在 DB
persist.py          loads / scenarios / events / audit / settings（MariaDB）
dbconn.py           連線、.env、DATABASE 可切換（測試用）
dbcatalog.py        §86 每張 MariaDB 表的用途與 DDL（Admin「資料庫表」分頁）；新增固定表要在 FIXED 寫用途
dbstore.py          Store ⇄ MariaDB 快照（save_store / load_store）、scenario_delta 鏡像
dbplan.py           規劃結果歷史 plan_run / plan_node / plan_order / plan_event、沿情境鏈解析
dbfs.py             DbPath：users.json / workbooks.json / control*.json / derived* 存在 files 表
usertables.py       §77 自建表（獨立 DB `dbsim_app`）：DDL、批次寫入／匯入匯出／復原、SQL 守門、ref_ 參考複本
mcp/dbsim_mcp.py    §77.7 標準庫 stdio MCP server（Claude Code／Cowork 口述建表、SQL、workbook、dashboard）
i18n.py             後端訊息 zh/en（msg()、label()）
core/store.py       Store / Table：欄式表，idx 是列號
core/scenario.py    Scenario：overlay / added / deleted、epoch、branch / commit / discard
core/graph.py       BOM 依賴圖、拓撲序
core/memstat.py     記憶體量測（§71）
engine/mrp.py       plan()、compute_node()、Index、PlanResult / NodeResult、pegging、summary
engine/incremental.py  IncrementalPlanner：seeds → dirty → cone → replan → settle
engine/passes/      prepare / shape / net / explode（節點 pass）；global_*（產能／替代／配額／MLS）；promise（ATP/CTP）
engine/policy.py    resolve()：五層開關解析
engine/demand.py    預測消耗、CASD；engine/conversion.py 需求轉換；engine/bop.py BOP 拆細
engine/calc_tables.py 計算表物化；engine/charts.py 圖表
data/schema.py      輸入表欄位（vendor spec 名稱）；data/registry.py 三層表註冊、控制表 schema、seed_control
data/knobs.py       ★ 開關註冊表（208 條 KnobSpec：已實作 155、planned 53）；data/knobs_catalog.json 目錄
data/casd_place.py  §83 CASD 擺放設定（文件 casd_placement.json，每個資料集一份；引擎不讀）
data/synth.py       合成資料 small / medium / large；data/import_*.py 真實資料匯入；data/scenario_seeds.py what-if 種子
web/src/            App.tsx（路由）、shell/（導覽）、app/（auth / scenario / theme）、api/（client、index、types）、
                    pages/（admin, balance, bop, dashboards, demand, hbalance, scenarios, workbooks…）、i18n/{zh,en}/
tests/              conftest.py（builders、assert_plans_equal、DB fixture）；test_api_v7..v13（API 各版）；
                    test_wave1..3（§62–§64 演算法）；test_mrp / incremental / ctp / demand / bop；test_dbplan；golden/
tools/              init_db、smoke_db、algo_examples、sim_scenarios、build_knobs_catalog
docs/               GUIDE（安裝到上線）、ARCHITECTURE-C4（C4／ER／流程）、ALGORITHMS.html、SQL、CHANGELOG、BENCH
CONTRACTS.md        ★ 規格（到 §86）：§1 schema、§46 事件重播、§57 balance、§61–§64 四波演算法、§69 BOP、§72 DB 版、
                    §77 自建表與 SQL、§80 CD to JD、§82 資料來源追溯、§83–§85 SCM Planning BOM 與 CASD 擺放、§86 資料庫表的用途與 DDL
HANDOFF.md          現況、硬規則、待辦清單（§0.1）
docs/AI_CONTEXT.md  給 AI 讀的專案全貌與歷史緣由；每一版做完要跟著更新（它的第 14 節）
docs/SUPPLY_CHAIN_PRIMER.md  給 AI 讀的供應鏈規劃導讀（業務名詞與流程；不講這個專案）
```

## 5. 資料模型（記住這幾個就夠）

- **節點** = `Part.Name@Site`，依賴圖的頂點。計畫結果 `PlanResult.nodes[節點] = NodeResult(events, planned, explode, casd, …)`。
- **事件** `{date, kind(demand|receipt|planned|scrap|unmet), qty, ref, peg}`；**計畫單** `{receipt_date, release_date, qty, late_days, exception, peg}`。
- **情境** `s0` 是基準；分支 `sN` 的 overlay `{(表, 欄): {列號: 值}}` 沿父鏈讀。列號 ≥ 1,000,000 是情境新增列。
- **世代** `loads` 一列 = 一次載入；`events` 是重播真相；`scenarios` 中繼資料；`plan_run` 歷史。
- **自建表（§77）**：另一個 database `dbsim_app`（測試 `dbsim_test_app`），與引擎無關；SQL 工作表用唯讀帳號 `dbsim_ro` 讀它，DbSim 資料以 `ref_<表>` 複本進來。
- **MariaDB 表**：`loads / scenarios / events / audit / settings`、約 50 張基準快照表（張數依資料集；同 Store 表名，`idx` 主鍵、`_types` 型別字母）、`store_tables / store_meta`、`scenario_delta`、`plan_run / plan_node / plan_order / plan_event`、`files`。ER 圖：`docs/ARCHITECTURE-C4.md` §4。

## 6. 常見任務的做法（照這個順序改，少走冤枉路）

**加一個引擎開關**
1. `data/knobs.py` 登記 KnobSpec（名稱、家族、型別、可選值、預設＝舊行為、讀取者、波次）。
2. 在對應 pass（`engine/passes/*.py`）用 `resolve(knob, node=..., part_row=...)` 讀；不要直接讀表。
3. 測試放 `tests/test_waveN.py` 風格：手做小 store（`conftest.build_scn`、`mk_part`…）→ `plan()` → 斷言手算數字；再跑 `test_pipeline_golden.py` 確認預設不動。
4. `CONTRACTS.md` 對應節加條文；`docs/CHANGELOG.md` 加一行；`tools/build_knobs_catalog.py` 重產目錄。

**加一個 API 端點**：`app.py` 對應區段加 `@app.get/post`，用 `need_loaded()`／`require_admin(request)`；回傳形狀寫進 `CONTRACTS.md`；`web/src/api/types.ts` 加型別、`web/src/api/index.ts` 加呼叫；測試加在 `tests/test_api_v13.py`（用 `admin / planner / loaded` fixtures）。admin-only 路徑前綴 `/api/admin/`、`/api/users`。

**加一個畫面**：`web/src/pages/<area>/XPage.tsx` → `App.tsx` 加 route → `shell/AppNav.tsx` 加導覽 → `i18n/zh/pages.ts` 與 `i18n/en/pages.ts` 都加字串（key 一樣）→ `npx tsc --noEmit && npx vite build`。管理後台頁籤改 `pages/admin/AdminPage.tsx` 的 TABS。

**改資料表欄位**：`data/schema.py` → `data/registry.py`（層級／鍵）→ 匯入器 `data/import_*.py` 與 `data/synth.py` → `dbstore` 不用改（快照依 Store 欄位動態建表）→ `CONTRACTS.md` §1。

**新東西要落地到 DB**：JSON 文件 → `dbfs.DbPath("name.json")`；結構化資料 → 在 `dbstore.py` 或新模組加表，DDL 用 `CREATE TABLE IF NOT EXISTS`，`_ensure(c)` 樣式；寫入掛在 `app.py` 的 `_event()` 之後（參考 `_mirror_delta` / `_record_plan`），**失敗只能 warning，不能讓改格失敗**。

**驗證一個改動沒弄壞引擎**：`pytest tests/test_pipeline_golden.py tests/test_incremental.py tests/test_wave1.py -q`，再 `tools/smoke_db.py small`。

## 7. 讀程式時的慣例

- 註解裡的 `§NN` / `section NN` 指 `CONTRACTS.md` 的節；`v13`、`wave 2` 是版本／波次。
- `_fnum()`、`_num()` 把格子轉數字；格子只會是 str / int / float / None。
- 日期都是 ISO 字串 `YYYY-MM-DD`；月是 `YYYY-MM`；`TODAY` 是程序常數（`engine/mrp.py`，由 `DELTASIM_TODAY` 決定）。
- `sc.get(table, idx, col)` / `sc.rows(table)` 是讀資料的唯一方式；`sc.set` 只在 API 層或 `IncrementalPlanner.apply_change` 內呼叫。
- 重播中（`_REPLAY["on"]`）不寫 DB；`_db_on()` 判斷。
- i18n：後端 `msg("key", _lang="en", **kw)`；前端 `t("page.key")`，zh／en 兩份 key 必須一致。
- 測試命名 `test_<行為>_<條件>`，斷言手算數字，不用快照比對（黃金摘要除外）。

## 8. 已知的坑

- 整套 pytest 在目前的開發機可以一次跑完（1,077 個、約 10 分半），但不要和重啟 8030 同時進行（搶同一個 MariaDB，會偶發失敗）。記憶體不夠的機器分三批：`test_api_v7 v7_hardening derived knobs` / `test_api_v8..v13 control memory_api` / 其餘。
- Windows MariaDB 表名小寫（`information_schema` 回小寫）、欄名不分大小寫（spec 的 `Id` 與主鍵 `id` 同表時快照存成 `Id_`）。
- 載入真實資料 15,790 節點：匯入 64 秒、全網規劃 5 秒、快照寫入約 60 秒；程序 1.2 GB；每個 what-if 多 70–90 MB。
- `plan_*` 歷史每次整網 run 約 380 MB，沒有自動清理（HANDOFF §0.1 第 3 條）。
- `web/dist` 不進 git；沒有它 `/app` 是 404。
- 種子檔 `data/users.json` 等只在 DB 沒有時種入一次，之後改檔案不生效（真相在 `files` 表）。
- `app.py` 很長：用 grep 找 `def <endpoint>` 或 `@app.get("/api/...")`，不要整檔讀。

## 9. 讀取順序（照這個讀，不要全掃）

1. `docs/AI_CONTEXT.md`（全貌與歷史緣由），然後這份 `AGENTS.md`（人類接手：先讀 `docs/ONBOARDING.md`）。
2. `docs/ARCHITECTURE-C4.md`（10 分鐘：三張 C4 圖、ER、五張流程）。
3. 要改引擎 → `docs/ALGORITHMS.html` 對應節 → `engine/passes/<pass>.py` 的模組 docstring（每個 pass 開頭都有完整規則）→ `CONTRACTS.md` 對應 §。
4. 要改 API／畫面 → `CONTRACTS.md` 對應 §（搜尋端點路徑）→ `app.py` 該端點 → `web/src/pages/...`。
5. 要改持久層 → `CONTRACTS.md` §72 → `dbstore.py` / `dbplan.py` / `persist.py` 的模組 docstring。
6. 接手整個專案 → `HANDOFF.md`（現況＋待辦）。

## 10. 名詞對照

| 詞 | 意思 |
|---|---|
| Part / Site / 節點 | 料號、廠區、料號@廠區 |
| SCM Planning BOM（SNP） | 規劃用的那一層 BOM。畫面一律寫 SCM Planning BOM；資料表、欄名、舊 API 仍叫 SNP。舊的 JDP／CASDP 兩層只留在資料（對照表 `SNPtoJDPtoCASDP`）與舊 API，**畫面文字不可再出現**（§83） |
| CASD 點 / 規劃群組 | 規劃群組把 CASD 擺在 SCM Planning BOM 的哪幾段（§83）；落在那幾段的項目就是 CASD 點 |
| TM32 / BOP | PDM 的 BOM 匯出 / 製程段規則（BopRule / BopSegment），拆細節點 `{料}_{段}` |
| CASD / 天花板 | 月預測上限，訂單消耗它，剩餘成預測需求（`engine/demand.py`） |
| what-if / 分支 / delta | 情境、它的 overlay、改過的格 |
| 世代 / load | 一次 `/api/load`；舊世代的情境標 archived |
| PTF / DTF | 計畫時間柵欄 / 需求時間柵欄 |
| peg / pegging | 計畫單釘到頂層需求的鏈 |
| 控制表 / 開關 / knob | ProductGroup、PartType、OrderPolicy… 的列；它們的欄位就是開關 |
