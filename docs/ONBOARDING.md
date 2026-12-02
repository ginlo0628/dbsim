# DbSim 新手導讀（接手用）

> 寫給要接手這個專案的人。照順序讀完約 30 分鐘，讀完就知道系統是什麼、怎麼跑起來、要改東西時從哪裡下手、哪些事不能做。
> 這份只講「路怎麼走」，細節都在別的文件裡，每一段最後會告訴你去哪裡查。
> 最後更新：2026-12-02（v86）。內容和程式不一致時，以 `CONTRACTS.md` 和程式為準，並請順手改這份。

## 目錄

1. [這套系統是什麼](#1-這套系統是什麼)
2. [現在的狀態](#2-現在的狀態)
3. [第一天：在自己的機器跑起來](#3-第一天在自己的機器跑起來)
4. [逛一圈畫面](#4-逛一圈畫面)
5. [程式放在哪裡](#5-程式放在哪裡)
6. [一定要懂的八個觀念](#6-一定要懂的八個觀念)
7. [改東西的標準流程](#7-改東西的標準流程)
8. [維運：線上那一台怎麼顧](#8-維運線上那一台怎麼顧)
9. [不可以做的事](#9-不可以做的事)
10. [已知的坑](#10-已知的坑)
11. [還沒做完、等決定的事](#11-還沒做完等決定的事)
12. [文件索引與名詞](#12-文件索引與名詞)
13. [交接檢查表](#13-交接檢查表)

---

## 1. 這套系統是什麼

DbSim 是一套供應鏈規劃系統：把料號、BOM、訂單、在途、在手載進來，算出每個料在每個時間點的供需，讓規劃人員開「情境」做 what-if，再用工作簿和儀表板看結果。

三件事記住就好：

- **計算在記憶體裡做。** Python 程序把整份資料放在記憶體，改一格只重算被波及的節點。
- **真相在 MariaDB。** 基準資料、每一次改動、每次重算的結果、使用者和工作簿都存在資料庫。服務重啟時從資料庫還原，不再讀原始檔。
- **畫面由設定決定。** 工作簿、工作表、儀表板、自建表都是設定出來的，不用改程式。

```mermaid
flowchart LR
  U[瀏覽器] -->|HTTPS| T[Cloudflare Tunnel]
  T --> A["FastAPI app.py<br/>port 8030"]
  A --> E["規劃引擎<br/>engine/（記憶體）"]
  A <--> D[("MariaDB port 3307<br/>dbsim：基準、事件、歷史、文件<br/>dbsim_app：自建表")]
  A --> W["前端 web/dist<br/>React + Ant Design + AG-Grid"]
  M["MCP server<br/>mcp/dbsim_mcp.py"] --> A
```

| 元件 | 技術 | 位置 |
|---|---|---|
| API 與靜態檔 | FastAPI，單一檔案 `app.py`（約 8,800 行、146 個端點） | port 8030 |
| 引擎 | 純 Python | `core/`、`engine/` |
| 資料庫 | MariaDB 11.8（可攜式，不用安裝服務） | port 3307 |
| 前端 | React 18、Ant Design 5、AG-Grid、React Flow | `web/`，建置後在 `web/dist` |
| AI 工具接口 | MCP（口述建表、寫 SQL、建工作簿） | `mcp/` |

想看更完整的架構圖：`docs/ARCHITECTURE-C4.md`（10 分鐘）。

## 2. 現在的狀態

| 項目 | 現況（2026-12-02） |
|---|---|
| 程式庫 | <https://github.com/ginlo0628/dbsim>（私有，要請擁有者加你為協作者） |
| 主線 | `main`。`ui-antd` 分支已併入 `main`，保留不刪 |
| 版本 | v86（`CONTRACTS.md` 寫到 §86） |
| 線上網址 | <https://dbsim.haruannu-lab.com/app>（舊網址 `deltasim.haruannu-lab.com` 也指到同一台） |
| 線上資料 | 一份真實資料集（15,790 個節點），**不在 git 裡**，也不可以放進 git |
| 測試 | 1,077 個；在開發機一次跑完約 10 分半。v84 整套跑過、全部通過；v85、v86 只跑了和改動有關的測試，整套還沒重跑（見 §13 的清單） |
| 介面 | 預設是 Ant Design 風格（左側選單）；網址加 `?ui=ledger` 可切回舊的風格 |
| 語言 | 右上角切換中文／英文。CD to JD 頁目前只有英文 |

最近幾版做了什麼（細節在 `CONTRACTS.md` 對應的節，摘要在 `docs/CHANGELOG.md`）：

| 版本 | 內容 | 規格 |
|---|---|---|
| v80 | 往上算（由下往上推可交日）、釘對；CD to JD 工作區 | §78–§80 |
| v81 | 前端改成 Ant Design 風格 | §81 |
| v82 | 工作表的資料來源追溯；深色側欄；產品名稱改為 SCM 2.0 Platform | §82 |
| v83 | 畫面只留一層 SCM Planning BOM；CASD 擺在哪一段由每個規劃群組決定 | §83 |
| v84 | Planning BOM Explorer 看得出每一顆在哪一段吃 CASD | §84 |
| v85 | 從 SCM Planning BOM 進來時只看項目、不分 site | §85 |
| v86 | Admin 多一個「資料庫表」分頁：每張 MariaDB 表的用途與 DDL，可以直接複製 | §86 |

## 3. 第一天：在自己的機器跑起來

**不要直接在線上那一台開發。** 先在自己的機器用內建的假資料跑起來。完整步驟在 `docs/GUIDE.md` 第 1–5 節，下面是最短路徑。

需要：Windows 10/11、Python 3.12、Node.js 20 以上、MariaDB 10.6 以上（可攜式 zip 即可）、16 GB 記憶體。

```powershell
git clone https://github.com/ginlo0628/dbsim.git
cd dbsim
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt

# MariaDB：照 docs/GUIDE.md §2.2 解壓並設定，然後
.\run_db.ps1 start                       # 3307。注意：這支腳本寫死了原開發機的路徑，要先改 $base

copy .env.example .env                   # 填資料庫密碼，並改掉預設的帳號密碼
.venv\Scripts\python tools\init_db.py    # 建資料庫、帳號、固定表（可重複執行）

cd web; npm ci; npm run build; cd ..     # 產生 web/dist；沒有它 /app 會是 404

.\run.ps1                                # 前景執行；-bg 是背景，-today 指定規劃日
```

打開 <http://127.0.0.1:8030/app> 登入（種子帳號見 `docs/GUIDE.md` §4），到 **Admin → 資料集** 載入 `small`（261 個料號）。之後每次啟動會自動從資料庫還原。

確認環境是好的：

```powershell
.venv\Scripts\python -m pytest tests\test_casd_place.py tests\test_bop.py -q   # 幾秒鐘
.venv\Scripts\python tools\smoke_db.py small                                    # 載入→改值→假裝重啟→逐格比對
```

## 4. 逛一圈畫面

登入後照這個順序點一遍，每一頁花兩三分鐘，知道它在做什麼就好。

| 選單 | 用途 | 規格 | 前端程式 |
|---|---|---|---|
| Home | 入口與最近用過的東西 | §40 | `web/src/pages/Home.tsx` |
| Scenarios | 開分支、比較、提交或丟棄情境 | §36 | `pages/scenarios` |
| Workbooks | 工作簿＝一組工作表。工作表有八種：表格、交叉表、樞紐、網路圖、BOM、供需平衡、維護表格、SQL | §38、§43、§77 | `pages/workbooks` |
| Planning BOM Explorer | 一顆料的 BOM 樹、製程段流程圖、每一顆在哪一段吃 CASD；從 SCM Planning BOM 進來只看項目、不分 site | §69、§83–§85 | `pages/bop` |
| Dashboards | 把工作表排成 12 欄的磚 | §38 | `pages/dashboards` |
| Demand to Support → CD to JD | 客戶需求換算成 JD：對照、依比例拆、換算片數、審核、分版送出 | §80 | `pages/cdjd` |
| Demand to Support → Balance Check | 逐月供需；在 CASD 點輸入 CASD 並發布 | §57、§60、§83 | `pages/balance`、`pages/workbooks/BalanceSheet.tsx` |
| Demand to Support → Hierarchy Balance Check | 同一份數字沿 SCM Planning BOM 逐層展開 | §69.14、§83 | `pages/hbalance` |
| Admin | 資料集、使用者、控制表（開關）、資料更新、稽核、記憶體、資料庫表（每張表的用途與 DDL） | §39、§47、§61、§73、§86 | `pages/admin` |

兩頁目前不在選單上，但網址還能進：`/app/demand`（舊的需求轉換）和 `/app/promise`（可交日與釘對）。

每個角色看到的選單不同：`admin` 全部看得到；`planner` 除了 Admin 以外都有，另外多一頁衍生表；`am` 多一個 CD to JD；`buod` 和 `ppd` 多兩個 Balance 頁。規則在 `web/src/shell/AppNav.tsx`。

在工作簿裡值得特別看的一個功能：分頁列右邊的 **Data lineage**。工作表不一定直接讀一張表，可能 join 了別的表、讀衍生表、或是一句 SQL；這個按鈕會把整條資料來源畫出來（§82）。

## 5. 程式放在哪裡

```
app.py            所有 API。很長，不要整檔讀：用搜尋找 @app.get("/api/...") 或 def 名稱
core/             Store（欄式資料）、Scenario（情境 overlay）、依賴圖
engine/           規劃引擎：mrp.py（主流程）、incremental.py（增量重算）、passes/（各個計算步驟）
data/             表的定義（schema.py、registry.py）、開關登記（knobs.py）、匯入器、合成資料、CASD 擺放設定（casd_place.py）
persist.py dbstore.py dbplan.py dbfs.py dbconn.py   資料庫這一層
dbcatalog.py      資料庫裡每一張表的用途與 DDL（Admin 的「資料庫表」分頁；加固定表要在這裡寫用途）
usertables.py     自建表（另一個資料庫 dbsim_app）
auth.py i18n.py   登入與角色、後端訊息（中英）
web/src/          前端：pages/（每頁一個資料夾）、api/（呼叫與型別）、i18n/{zh,en}/（字典）、shell/（選單與外框）
tests/            pytest；每個功能一個檔，斷言都是手算的數字
tools/            init_db、smoke_db 等一次性工具
mcp/              MCP server
docs/             說明文件
CONTRACTS.md      規格。API 的形狀、每個功能的規則都在這裡
```

更細的檔案地圖和「常見任務怎麼做」在 `AGENTS.md` 第 4、6 節。那份原本是寫給 AI 助理看的，但對人一樣有用，而且你用 AI 助理寫程式時它會自動讀。

用 AI 助理（包括公司內部的 AI）協助維護時，先讓它讀 `docs/AI_CONTEXT.md`：那一份把專案的全貌、每個階段為什麼這樣做、哪些名字和文件是舊的寫在一起，開頭有可以直接貼的開場提示詞，第 13 節有五個問題可以確認 AI 讀懂了沒。AI 不懂業務名詞時，再給它 `docs/SUPPLY_CHAIN_PRIMER.md`（供應鏈規劃新人導讀的 AI 版）。

## 6. 一定要懂的八個觀念

1. **節點＝料號@廠區。** 引擎的計算單位，也是依賴圖的頂點。
2. **情境是一層薄薄的改動。** `s0` 是基準資料；分支只存它改過的格子，其餘沿父情境往上讀。基準資料只有管理員能改，一般人要先開分支。
3. **增量重算必須等於全部重算。** 改一格只重算受影響的節點，結果必須和整個重算一模一樣。這是測試在把關的鐵則（`tests/test_incremental.py`）。
4. **新功能的預設值不能改變既有結果。** 任何新開關，預設都要是「跟上一版一樣」。黃金摘要（`tests/golden/`）會擋下來。
5. **開關都是資料。** 規劃行為的差異寫在控制表（Admin 裡可以改），引擎一律經 `engine/policy.py` 讀，並登記在 `data/knobs.py`。
6. **世代。** 每次「載入資料」開一個世代。重啟會還原上一個世代並重播所有改動，所以改動不會因為重啟而消失。
7. **自建表和引擎是分開的。** 使用者自己建的表在另一個資料庫，不影響規劃；要讀規劃資料時用 `ref_<表名>` 的唯讀複本（§77）。
8. **SCM Planning BOM 與 CASD 擺放。** 畫面上只有一層規劃用的 BOM，叫 SCM Planning BOM（資料表裡仍叫 SNP；舊的 JDP、CASDP 兩層已從畫面拿掉）。CASD 擺在這條 BOM 的哪一段，由每個規劃群組自己設定，可以擺多段。這個設定只決定 CASD 在哪裡輸入、顯示、檢查，引擎不讀它（§83、§84）。

## 7. 改東西的標準流程

順序固定，不要跳：

1. **先改規格。** 在 `CONTRACTS.md` 找到對應的節（搜尋 API 路徑或功能名稱），把要改的行為寫上去；新功能就加一節。
2. **寫測試。** 放在 `tests/` 對應的檔；用小資料、手算出期望值。
3. **改後端**（`app.py` 或 `engine/`）。回傳的形狀有變，就同步改 `web/src/api/types.ts`。
4. **改前端**（`web/src/pages/...`）。畫面文字一律放字典，`i18n/zh` 和 `i18n/en` 兩份的 key 要一致。
5. **檢查。**
   ```powershell
   .venv\Scripts\python -m pytest tests\<相關的檔> -q
   cd web; npx tsc --noEmit; npm run build; cd ..
   ```
   動到引擎時再加跑 `tests\test_pipeline_golden.py tests\test_incremental.py`。
6. **看畫面。** 只改前端：重新整理瀏覽器就看得到（`web/dist` 是直接從磁碟提供的）。改了 `app.py` 或任何 Python：要重啟服務。
7. **要 commit 前跑整套測試**，並在 `docs/CHANGELOG.md` 加一段。
8. **commit。** 訊息用繁體中文，第一行是「vNN：一句話」，下面條列改了什麼。

三個適合拿來熟悉流程的練習（都在自己的機器、用 `small` 資料做）：

- 改一個畫面上的字：兩份字典都改、建置、看結果。
- 照第 4 節的表，挑一頁，從畫面一路追到 API、再追到 `CONTRACTS.md` 的那一節。
- 讀 §83，在 Balance Check 按 **CASD placement** 設定一個群組，然後到 Planning BOM Explorer 看標記出現在哪裡。

## 8. 維運：線上那一台怎麼顧

線上那一台目前跑在原開發者的 Windows 機器上，路徑是 `C:\Users\ginlo\dbsim`。

| 要做的事 | 怎麼做 |
|---|---|
| 全部拉起來（開機後） | `start_all.ps1`：MariaDB → 8030 → tunnel → Adminer，可重複執行 |
| 只重啟服務 | 停掉命令列含 `uvicorn app:app` 和 `8030` 的 python 程序，再跑 `.\run.ps1 -bg -today 2026-07-23` |
| 重啟要多久 | 半分鐘到兩分鐘（從資料庫還原 15,790 個節點）。期間網頁連不上，**先告知使用者** |
| 看記錄 | `logs\uvicorn8030.<時間>.err.log`；啟動時那行 `delta mirror after restore skipped` 是已知訊息，可忽略 |
| 確認活著 | `http://127.0.0.1:8030/api/health` 回 `{"ok":true,"loaded":true,...}` |
| 資料庫 | `.\run_db.ps1 start|stop|status`；查資料用本機的 Adminer（<http://127.0.0.1:8081>，不要對外） |
| 換資料集 | Admin → 資料集。規劃日（`-today`）要和資料集一致 |
| 對外網址 | Cloudflare named tunnel，設定檔 `~\.cloudflared\dbsim.yml` |
| 備份 | `mariadb-dump --single-transaction dbsim`（`docs/GUIDE.md` §11）。**目前沒有排程，要補** |

設定存在哪裡（都不在 git 裡）：

- `.env`：資料庫連線、帳號密碼。
- `data/datasets.local.json`：真實資料集的路徑與規劃日。
- 使用者、工作簿、控制表、衍生表、CASD 擺放設定：在 MariaDB 的 `files` 表。`data/` 底下同名的 json 只是第一次的種子，之後改檔案不會生效。

## 9. 不可以做的事

- **不要把真實資料放進 git**：料號、客戶代號、訂單號、匯出檔、截圖都不行。真實資料的情境種子放在被忽略的 `data/scenario_seeds_local.py`。
- **不要 commit `.env`**，也不要把密碼寫進任何文件或程式。
- **不要直接改資料庫裡的資料或 `data/*.db`**；要改資料一律走 API 或畫面。
- **不要在 8030 之外再開一個指向同一個資料庫的服務。** 兩個程序會互相覆寫。
- **不要用正式資料庫跑測試。** `tests/conftest.py` 會自動切到 `dbsim_test`，不要繞過它。
- **不要為了讓測試過而更新黃金摘要。** 黃金值變了代表既有行為被改了，要先確認是不是真的要改。
- **不要改了 API 形狀卻沒改 `CONTRACTS.md` 和 `types.ts`。** 這三個地方要一起動。
- **不要在別人正在用的時候無預警重啟線上服務。**

## 10. 已知的坑

- `web/dist` 不進 git。剛 clone 下來沒有建置，`/app` 是 404。
- 整套測試不要和重啟 8030 同時進行，會出現偶發的失敗（兩者搶同一個 MariaDB）。
- 測試檔一定要放在 `tests/` 底下。放在別處吃不到 `tests/conftest.py`，測試就會去連正式資料庫；2026-12-01 發生過一次，small 蓋掉了真實資料（已還原，經過在 `CONTRACTS.md` §85.4）。現在連線層會直接擋下來，看到 `a test tried to open the configured database` 就是這個原因。
- `run_db.ps1`、`start_all.ps1` 裡寫死了原開發機的路徑，換機器要改。
- `app.py` 很長。找東西用搜尋，註解裡的 `§NN` 就是 `CONTRACTS.md` 的節號。
- Windows 上工作目錄的檔案是 CRLF（git 的 autocrlf）。用腳本批次改檔時要注意換行，不然會比對不到。
- 用 Git Bash 下 `curl` 時，參數裡以 `/` 開頭的字串會被轉成 Windows 路徑；加 `MSYS_NO_PATHCONV=1`，或改用 PowerShell。
- 真實資料載入要兩分鐘左右，程序約 1.2 GB；每開一個情境多 70–90 MB。
- 規劃結果的歷史（`plan_*` 表）每次整網重算約多 380 MB，目前沒有自動清理。
- 資料表名稱和 API 參數裡還看得到 `SNP`、`JDP`、`CASDP`。這是刻意保留的（只改畫面），不要順手改掉，會動到匯入器和大量測試。

## 11. 還沒做完、等決定的事

需要業務面決定的：

- **擺在中間段的 CASD，引擎沒有新規則。** 現在它只是那個節點的上限，下游成品的訂單不會沖銷它，而且會和下游展開下來的需求相加。多段同時擺時量怎麼對也還沒定（§83.6）。
- **舊資料裡掛在 CASDP 料上的 CASD 沒有搬移**，新畫面看不到。
- **規劃群組怎麼分**：目前可選舊的對應、TM6、技術、產品群組；正式要用哪一種還沒定。
- **部署到哪裡**：現在在個人機器上，正式環境未定。

工程面該補的：

- 種子帳號的預設密碼要換掉；備份要排程；`plan_*` 歷史要有保留規則（`HANDOFF.md` §0.1 的 A 組）。
- 在分支情境的畫面上實際輸入並發布 CASD 這一段，只有自動測試驗過，還沒有人在瀏覽器裡走過一遍。
- 舊的介面風格（`?ui=ledger`）在 v81 之後沒有再檢查過。
- 還留著舊名稱的地方：預設工作表「Balance (CASDP)」、工作簿「CD to JD Conversion」裡五張工作表的名稱、Hierarchy Balance Check 頁面內的標題。
- CD to JD 頁只有英文；之後要接流程引擎時，引擎只需要經 `/api/ut/*` 寫那幾張自建表（§80）。
- 更早排著的引擎與資料庫待辦：`HANDOFF.md` §0.1 的 B、C 組與 §13。

## 12. 文件索引與名詞

| 想知道 | 讀這份 |
|---|---|
| 某個功能的規則、API 的形狀 | `CONTRACTS.md`（搜尋路徑或功能名；到 §86） |
| 從安裝到上線的每一步 | `docs/GUIDE.md` |
| 架構圖、資料表關聯圖、流程 | `docs/ARCHITECTURE-C4.md` |
| 引擎每個步驟怎麼算（有範例） | `docs/ALGORITHMS.html` |
| 檔案地圖、常見任務的做法、給 AI 助理的規則 | `AGENTS.md` |
| 讓 AI 讀懂整個專案：全貌、歷史緣由、舊名字對照、還沒定的事 | `docs/AI_CONTEXT.md` |
| 讓 AI 讀懂業務：供應鏈規劃的三段、名詞、算法、還在討論的事 | `docs/SUPPLY_CHAIN_PRIMER.md` |
| 歷史脈絡與待辦 | `HANDOFF.md` |
| 每一版改了什麼 | `docs/CHANGELOG.md` |
| 資料庫有哪些表、每張的用途、建表的 DDL | 畫面上的 **Admin → 資料庫表**（規格在 `CONTRACTS.md` §86） |
| 直接查資料庫的 SQL 範例 | `docs/SQL.md` |
| 用 AI 工具口述建表、建工作簿 | `mcp/README.md` |
| 舊介面風格的設計規範 | `docs/UI-STYLE.md` |

| 名詞 | 意思 |
|---|---|
| 節點 | 料號@廠區 |
| 情境、分支、what-if | 在基準資料上疊一層改動來試算 |
| 世代 | 一次載入資料 |
| 控制表、開關 | 決定規劃行為的設定列，Admin 裡可改 |
| SCM Planning BOM | 規劃用的那一層 BOM；資料表與舊文件裡叫 SNP |
| 項目（item） | SCM Planning BOM 上的一個料 |
| TM32、來源料號 | 產品資料管理系統匯出的實際料號；多個來源料號歸到一個項目 |
| BOP、段 | 製程段規則；段別代碼如 WF、BP、RW/RDL、CoW、CP、AS、FT |
| CASD | 每月的支援量上限；訂單會消耗它 |
| CASD 點 | 規劃群組擺放 CASD 的那個項目 |
| 規劃群組 | 決定 CASD 擺在哪幾段的分群 |
| CD、JD | 客戶需求、評估後的需求 |
| 工作表、工作簿、儀表板 | 設定出來的畫面，不用寫程式 |
| 衍生表 | 存起來的查詢，可以再被別的表或工作表讀 |
| 自建表 | 使用者自己建的維護表，和引擎分開 |

## 13. 交接檢查表

交出去的人要做：

- [ ] 把接手的人加進 GitHub 私有 repo 的協作者。
- [ ] 用安全的方式交付（不要用聊天訊息或 email 明文）：`.env`、MariaDB 的 root 密碼檔、Cloudflare tunnel 的憑證、系統管理員帳號。
- [ ] 說明真實資料集的檔案放在哪裡，以及誰可以看。
- [ ] 決定接手的人是用原本那台機器，還是另外架一台。
- [ ] 把第 11 節「需要業務面決定的」逐項講過一遍。

接手的人要做：

- [ ] 在自己的機器照第 3 節跑起來，兩個確認指令都通過。
- [ ] 照第 4 節把每一頁點過。
- [ ] 讀完 `AGENTS.md`、`docs/AI_CONTEXT.md` 和 `docs/ARCHITECTURE-C4.md`。
- [ ] 做完第 7 節的三個練習。
- [ ] 換掉自己環境的預設密碼。
- [ ] 跑一次整套測試，確認是 1,077 個通過（v85 之後還沒有整套跑完過）。
- [ ] 第一次要重啟線上服務時，找原開發者在旁邊看一次。
