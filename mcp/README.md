# DbSim MCP（App Builder）

讓 Claude Code 或 Claude Cowork（Claude Desktop）用口述在 DbSim 裡長出一個小系統：

- **自建表**：MariaDB 的新表，放在獨立資料庫 `dbsim_app`，不碰規劃引擎。
- **SQL 邏輯**：可以 join DbSim 的資料，寫法是 `ref_Part`、`ref_PlannedOrder` 這類參考表。
- **Workbook／Dashboard**：
  - 維護資料用可編輯表格，支援從 Excel 貼上、整批改、上傳下載、復原。
  - 看報表用 pivot，宣告後可以寫回。

規格見 `CONTRACTS.md` §77；設計理由見 `docs/superpowers/specs/2026-11-04-dbsim-mcp-app-builder-design.md`。

## 安裝（一次）

1. DbSim 端建 `dbsim_app` 資料庫和唯讀帳號，用 root 執行，可以重複跑：
   ```powershell
   cd C:\Users\ginlo\dbsim
   .venv\Scripts\python tools\init_db.py
   ```
2. 把 `mcp/.env.mcp.example` 複製成 `mcp/.env.mcp`（已 gitignore），填入 DbSim 帳號。
   - 建表、改欄、刪表要 admin。
   - 只維護資料的話，planner 就夠。
3. 接上 Claude：

   **Claude Code**（任何目錄都能用）：
   ```powershell
   claude mcp add dbsim --scope user -- C:\Users\ginlo\dbsim\.venv\Scripts\python.exe C:\Users\ginlo\dbsim\mcp\dbsim_mcp.py
   ```

   **Claude Cowork／Claude Desktop**：
   - 在 `%APPDATA%\Claude\claude_desktop_config.json` 加：
     ```json
     "mcpServers": {
       "dbsim": {
         "command": "C:\\Users\\ginlo\\dbsim\\.venv\\Scripts\\python.exe",
         "args": ["C:\\Users\\ginlo\\dbsim\\mcp\\dbsim_mcp.py"]
       }
     }
     ```
   - 存檔後重開 Claude Desktop。

程式只用 Python 標準庫，系統 Python 3.9 以上也能跑，不用裝套件。

## 設定（`mcp/.env.mcp` 或環境變數）

| 變數 | 預設 | 說明 |
|---|---|---|
| `DBSIM_URL` | `http://127.0.0.1:8030` | MCP 呼叫的 DbSim |
| `DBSIM_PUBLIC_URL` | 同 `DBSIM_URL` | 給使用者的連結網址，例如 `https://dbsim.haruannu-lab.com` |
| `DBSIM_USER`／`DBSIM_PASSWORD` | admin／（必填） | DbSim 帳號 |
| `DBSIM_LANG` | `zh-TW` | DbSim 錯誤訊息的語言 |
| `DBSIM_MCP_ENV` | `mcp/.env.mcp` | 另一個 env 檔路徑 |

## 工具

| 工具 | 做什麼 |
|---|---|
| `dbsim_status` | 連線、登入者、資料是否載入、現有自建表與 workbook 數 |
| `list_dbsim_tables`／`describe_dbsim_table` | DbSim 的規劃表與欄位、樣本。SQL 用 `ref_<表名>` 讀 |
| `list_user_tables`／`create_user_table`／`alter_user_table`／`drop_user_table` | 自建表的 schema |
| `query_user_table`／`write_rows`／`bulk_update`／`import_file`／`export_table` | 讀寫資料。寫入預設 dry_run，先預覽再寫 |
| `list_batches`／`undo_batch` | 批次紀錄與復原 |
| `run_sql` | 先試跑 SELECT |
| `save_worksheet`／`preview_worksheet`／`get_worksheet` | 工作表：`sql` 可以是表格、圖表、KPI 或 pivot；`datagrid` 是維護表格 |
| `save_workbook`／`save_dashboard`／`list_workbooks`／`delete_object` | 頁籤與 12 欄磚塊版面，回傳連結 |
| `apply_app_spec` | 一次建好整個小系統：表、種子資料、工作表、workbook、dashboard。用名稱比對，改了再套用會更新原物件，不會重複建 |

## 口述範例

> 幫我做一個「每月預測維護」：每顆料每個月填一個預測量，旁邊看實際出貨（`ref_IndependentDemand` 依月加總）和差異。
> 預測要能直接在 pivot 上改，也要能整批乘一個比例。再給我一個 dashboard：總預測 KPI、各月預測長條、pivot。

Claude 的做法：
1. 先查 `describe_dbsim_table IndependentDemand`。
2. 提出設計：預測表主鍵（料號, 月份）、SQL、三張工作表、一個 workbook、一個 dashboard。
3. 你說好之後，用 `apply_app_spec` 先 dry_run，再正式建立。
4. 給你連結。

## 安全

- **SQL 只能讀**：一句 SELECT，用 `dbsim_ro` 帳號執行，這個帳號只有 `dbsim_app` 的讀取權限。
- **讀不到 `dbsim` 本庫**：帳號、token 密鑰都在那裡。
- **限時限量**：每句 20 秒、最多 5 萬列。
- **寫入有保護**：
  - 每次寫入都是一個批次，一格錯就整批不寫。
  - 每列都記改前改後，可以整批復原。
- **權限**：
  - 建表、改欄、刪表只限 admin。
  - 寫資料看每張表的 `edit_roles`，預設 admin 和 planner。
