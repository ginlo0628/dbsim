# 主資料更新（Master refresh）— 外部作業怎麼接

> 規格在 CONTRACTS.md §73；這份是給寫 ETL／排程的人看的操作版。

## 一句話

把資料倒進同一個 MariaDB（`dbsim`）的 **`stage_<表名>`** 暫存表，然後按管理後台「資料更新 → 套用成新版本」（或打 API）。
系統會比對暫存資料和目前基準、產生一個新版本（第 N 版）、把舊內容存進 `hist_<表名>`、基準重算；既有情境停在自己開分支時的版本，使用者按「更新」才拉下來。

## 暫存表長相

- 一張輸入表一張暫存表：`stage_Part`、`stage_PartSource`、`stage_BillOfMaterial`、`stage_IndependentDemand`、`stage_ScheduledReceipt`、`stage_OnHand`、`stage_ForecastDetail` …（`GET /api/admin/refresh` 的 `stage[]` 列出全部，含欄位對應）。
- 欄位＝輸入表的欄名（`data/schema.py`），**全部 TEXT**；數字照基準欄位的型別轉換（整數欄給 `120`、小數欄給 `0.9`），日期一律 `YYYY-MM-DD`，空字串＝NULL。
- 兩個系統欄：`_row`（自動流水號，決定順序）、`_batch`（自由標籤，例如 `2026-10-26`）。
- MariaDB 欄名不分大小寫：和主鍵 `id` 撞名的規格欄 `Id` 在暫存表叫 **`Id_`**（其他撞名規則相同：加底線）。
- `id` 是列的身分（Part 是 `Name@Site`）：有同 id → 比對每一格；沒有 → 新增列；空 id → Part 自動組 `Name@Site`，其他表自動編號。
- 第一次先按「建立暫存表」（或 `POST /api/admin/refresh/stage/init`），表就會長出來。

```sql
INSERT INTO stage_IndependentDemand (_batch, id, PartName, Site, Quantity, DueDate)
VALUES ('2026-10-26', 'D0000001', 'A7K2Q9-01', 'F1', '120', '2026-11-15');
```

也可以用 CLI 把一個匯出資料夾／已登錄資料集整包倒進暫存：

```
.venv\Scripts\python.exe tools\stage_from_folder.py sample0723 --batch weekly
.venv\Scripts\python.exe tools\stage_from_folder.py C:\exports\20261026 --tables IndependentDemand,ScheduledReceipt
```

## 套用

- 畫面：管理後台 → 資料更新 → 「預覽差異」看會改幾格、「套用成新版本」。
- API：`POST /api/admin/refresh/apply {"note": "weekly feed"}`（管理員 token），回 `{ver, cells, added, deleted, tables, pinned, history, ms}`。
- 只有「有資料的暫存表」會被比對；套用後暫存表自動清空（`keep_stage: true` 可留著）。
- 每張表的**模式**在「保留設定」裡：`replace`（預設）＝暫存內容就是整張表，基準有、暫存沒有的列會被刪；`upsert`＝只覆蓋暫存有的列，其他不動。

## 歷史與保留

- 套用前，被動到的表的舊內容整張存進 `hist_<表名>`，帶 `ver`（那份內容屬於的版本）與 `load_id`。
- 「保留設定」每表可設 **保留版數** 與 **保留天數**（預設 5 版／90 天），套用後自動清理，也可按「立即清理歷史」。
- 版本紀錄：`master_version`（每版的時間、人、說明、格數）與 `master_change`（逐格 old／new、新增／刪除列整列 JSON）；畫面上「看異動」就是查這張。

## 情境怎麼跟著動

- 每個情境記得自己讀的是第幾版（`base_ver`）。套用新版本時，直接開在基準上的情境**不會被改動**：它看到的每一格都還是原版（系統把舊值釘進情境、把新增列藏起來、把被刪的列留著）。
- 情境清單／紀錄頁上看得到「落後 N 版 · M 格 · K 格衝突」。
- 擁有者按「更新」：預覽會列出會套進來的異動；**雙方都改過的格子**要逐格選「用我的／用企業的」（也有全部用我的／全部用企業的）；企業資料刪掉的列如果你改過，更新時會一併移除（會先告訴你）。
- 落後的情境不能提交（先更新）。子情境跟著父情境的版本。
- 每人最多 20 個情境（含已提交、不含已丟棄）；上限在「保留設定」旁可調。

## 排程範例（Windows 工作排程器）

```
"C:\Users\ginlo\dbsim\.venv\Scripts\python.exe" "C:\Users\ginlo\dbsim\tools\stage_from_folder.py" "C:\exports\latest" --batch nightly --clear
curl -s -H "Authorization: Bearer <admin token>" -H "Content-Type: application/json" -d "{\"note\":\"nightly\"}" http://127.0.0.1:8030/api/admin/refresh/apply
```

token 從 `POST /api/login {"username","password"}` 取得。
