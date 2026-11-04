# DbSim MCP 與自建表（App Builder）設計

> 2026-11-04 起草，邊做邊寫。規格條文以 `CONTRACTS.md` §77 為準；這份記「為什麼」與「誰決定的」。

## 1. 要解決什麼

User 很常要 IT 開發一個 UI：不是要**維護一批資料**，就是要**看一張報表**（大多是 pivot）。每次都要寫前端、建表、寫 SQL。

目標：IT（之後可能是 user 自己）在 Claude Code 或 Claude Cowork 裡**口述**需求，Claude 透過 MCP 在 DbSim 裡直接長出：

1. **Schema**：MariaDB 裡的新表。
2. **邏輯變成 SQL**：看得到、能改的 SELECT，可以 join DbSim 既有資料。
3. **Workbook／Dashboard**：維護用可編輯表格、報表用 pivot，頁籤與磚塊版面可以編排。

## 2. 使用者決定的事（對話 2026-11-04）

| 題目 | 決定 |
|---|---|
| 平台 | 都是 DbSim（8030，MariaDB）；DeltaSim 8020 已下線 |
| 誰口述 | 先 IT 自己；以後可能開給 user，先做給自己用 |
| 主要形態 | Pivot table 居多；維護資料與看報表兩種都要 |
| 邏輯 | 要「長出 SQL」，版面也要能編排 |
| Pivot 能不能改 | 有可能，要能寫回 |
| Join DbSim 既有資料 | 會 |
| 大量維護 | 必須能一口氣維護多筆 |
| 流程 | 直接做，留下設計文件，邊做邊寫 |

## 3. 我（Claude）做的決定

以下是我的判斷，使用者沒有明確說過，可以推翻：

- **MCP 用 Python 標準庫寫**（stdio、JSON-RPC 自己處理），不裝 `mcp` 套件：避免動到 DbSim `.venv` 的 FastAPI／pydantic 版本，也讓 Cowork、Claude Code 用系統 Python 就能跑。
- **MCP 只打 DbSim 的 HTTP API**，不直接連 MariaDB：權限、稽核、驗證都在 DbSim 一處。
- **自建表放在獨立 database `<DB>_app`**（正式 `dbsim_app`、測試 `dbsim_test_app`），跟規劃引擎完全分開；引擎記憶體、情境、事件重播都不碰它。
- **SQL 只能讀**：只接受一句 SELECT／WITH；用另一個 MariaDB 帳號 `dbsim_ro` 執行，它只有 `dbsim_app.*` 的 SELECT 權限，讀不到 `dbsim.files`（帳號、token 密鑰）；每句限時、限列數。
- **Join DbSim 資料走「參考表」`ref_<表名>`**：SQL 裡寫到 `ref_Part`，執行前把引擎 s0 的那張表（含已提交的 overlay、計算表）複製進 `dbsim_app.ref_Part`；用與衍生表同一套資料戳記判斷要不要重抄。原因：MariaDB 裡的基準快照不含提交進 s0 的改動（HANDOFF §0.1 6b），計算表（PlannedOrder 等）也不在 DB。
- **限制**：參考表只有 s0（基準）的值，看不到 what-if 情境。
- **每張自建表都有實體主鍵 `_id`**（自動遞增），業務主鍵（例如料號＋月份）是 UNIQUE；另有 `_updated_at`／`_updated_by`。這樣改業務主鍵欄也不用換主鍵，上傳／貼上用業務主鍵比對。
- **每次寫入都是一個批次**：全部檢查過才寫（任何一格錯就整批不寫並列出錯處），每列記改前改後，可以整批復原；復原時若資料已被別人改過就拒絕並列出衝突。
- **上傳只新增與修改**；要刪除必須在 `_delete` 欄明確標記。
- **Pivot 可寫回的條件**：該值宣告 `edit: {table, column}`，且列維度＋欄維度（不帶日期桶）剛好等於目標表的業務主鍵；其他格（合計、join、運算）唯讀。改合計攤回明細（spreading）第二版再做。
- **DDL（建表、改欄、刪表）只限管理員**；寫資料預設 admin／planner，可在表定義的 `edit_roles` 改。

## 4. 架構

```
Claude Code / Cowork
   │ stdio (MCP, JSON-RPC 2.0)
mcp/dbsim_mcp.py  ──HTTP(Bearer token)──▶  DbSim FastAPI :8030
                                             ├─ usertables.py：DDL、批次寫入、匯入匯出、復原、SQL 守門、參考表
                                             ├─ 既有 /api/workbooks、/api/worksheets（新增 kind：datagrid、sql）
                                             └─ MariaDB
                                                  ├─ dbsim      （規劃引擎，不動）
                                                  └─ dbsim_app  （自建表、ref_*、_tables/_batches/_changes）
                                                         ▲ SELECT only
                                                     dbsim_ro（SQL 工作表執行帳號）
```

## 5. 一次口述會長出什麼

以「每月預測維護」為例：

| 口述的話 | 長出來的東西 |
|---|---|
| 每顆料每個月填一個預測量 | 自建表 `forecast`：Part（料號）、Month（month 型別）、Qty；主鍵（Part, Month） |
| 要能一口氣改很多筆 | 維護表格 `datagrid`：從 Excel 貼上、整批改（×1.1、設值）、下載 xlsx 改完上傳、批次紀錄與復原 |
| 旁邊看實際出貨和差異 | SQL 工作表：`forecast` LEFT JOIN `ref_IndependentDemand`（依月加總），pivot 料號 × 月份，值＝預測（可寫回）、實際、差異 |
| 預測直接在 pivot 上改 | pivot 的「預測」值宣告 `edit: {table: forecast, column: Qty}`；維度（Part, Month）＝主鍵 → 格子可改，存檔＝一個批次 |
| 再給我一個 dashboard | 12 欄磚塊：KPI（總預測）、長條（各月預測）、pivot |

Claude 用 `apply_app_spec` 一次送出整份規格，先 dry_run 給人看，再正式建立。之後改口述就改規格重套，物件用名稱比對，會更新而不是重複建。

## 6. 進度

- [x] 後端 `usertables.py`＋API（§77.1–77.6），`tests/test_usertables.py` 36 個測試全過；既有 v7–v13 API 測試 599 個全過（重構了 `_filter_sort`、`_crosstab_compute`）。
- [x] MCP `mcp/dbsim_mcp.py`（23 個工具），`tests/test_mcp.py` 7 個測試（含 stdio 子程序）全過。
- [ ] 前端：DataGridSheet、SqlSheet（可寫回 pivot）、SheetEditor 兩種新 kind、儀表板磚。
- [ ] 上線：`tools/init_db.py` 建 `dbsim_app`、重啟 8030、前端 build、接上 Claude Code 與 Cowork、用 MCP 實際建一個示範系統。

## 7. 之後可以做

- 改合計自動攤回明細（spreading），先預覽動到幾列。
- 參考表支援情境（目前只有 s0）。
- 開給 user 口述時：每張表更細的權限（欄位層級、資料列層級）、DDL 需要 IT 審核的流程。
- 大表批次寫入改成不鎖整張表。
