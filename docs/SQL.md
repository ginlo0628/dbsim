# 怎麼查 DbSim 的 MariaDB

連線：`127.0.0.1:3307`，database `dbsim`，帳號 `dbsim`（密碼在 `C:\Users\ginlo\dbsim\.env` 的 `DBSIM_DB_PASSWORD`）。
root 密碼在 `C:\Users\ginlo\mariadb\.rootpw`。只聽本機，外網連不到。

## 三種工具

| 工具 | 怎麼開 | 適合 |
|---|---|---|
| **Adminer**（網頁） | `powershell -File C:\Users\ginlo\adminer\run_adminer.ps1` → http://127.0.0.1:8081 ；登入頁 System=MySQL、Server=`127.0.0.1:3307`、Username=`dbsim`、Database=`dbsim` | 點表看資料、下 SQL、匯出 CSV |
| **mariadb 命令列** | `C:\Users\ginlo\mariadb\mariadb-11.8.9-winx64\bin\mariadb.exe -h127.0.0.1 -P3307 -udbsim -p dbsim` | 腳本、大查詢 |
| **Python** | `from dbconn import db, query`；`with db() as c: query(c, "SELECT …")` | 寫工具 |

Adminer 只在本機 8081，沒有掛到 Cloudflare；要從外面查得先開 Cloudflare Access 再掛，別直接公開一個資料庫管理頁。

## 表在哪裡（§72）

| 要看什麼 | 表 |
|---|---|
| 基準資料（載入當下的 Store） | `Part`、`BillOfMaterial`、`IndependentDemand`、`ScheduledReceipt`、`OnHand`、`ForecastDetail`、`SNPtoJDPtoCASDP`、`PartSource`、`ProductGroup`、`SupplyType`… 共 48 張；`idx` 是列號，`_types` 每格一個型別字母 |
| 哪些世代、情境 | `loads`、`scenarios` |
| 每一次改格／分支／commit／需求轉換 | `events`（payload 是 JSON）、`audit` |
| 情境現在蓋了哪些格 | `scenario_delta`（kind = cell／added／deleted，value 是 JSON） |
| 規劃結果與歷史 | `plan_run` → `plan_node`、`plan_order`（計畫單）、`plan_event`（供需事件） |
| 使用者、工作簿、控制表快照、衍生表 | `files`（name 像 `users.json`、`workbooks.json`、`control.json`，body 是 JSON 文字） |

## 常用查詢

```sql
-- 現在是哪個世代、有哪些情境
SELECT l.id load_id, l.preset, l.loaded_at, s.sid, s.name, s.status, s.changes
FROM loads l JOIN scenarios s ON s.load_id = l.id
WHERE l.id = (SELECT value FROM settings WHERE `key` = 'last_load_id');

-- 某情境改過哪些格（真相：事件）
SELECT ts, `user`, JSON_VALUE(payload, '$.table') tbl, JSON_VALUE(payload, '$.key') `key`,
       JSON_VALUE(payload, '$.col') col, JSON_VALUE(payload, '$.before') `before`, JSON_VALUE(payload, '$.after') `after`
FROM events WHERE load_id = 3 AND sid = 's1' AND kind IN ('change','demand') ORDER BY ts;

-- 同一件事的鏡像（可直接 join 基準表）
SELECT d.tbl, d.idx, d.col, d.value, p.id, p.Name
FROM scenario_delta d LEFT JOIN Part p ON d.tbl = 'Part' AND p.idx = d.idx
WHERE d.load_id = 3 AND d.sid = 's1';

-- 規劃歷史：每次重算
SELECT id, sid, mode, `trigger`, recomputed, total_nodes, planned, late, max_late_days, ms, ts, status
FROM plan_run WHERE load_id = 3 ORDER BY id DESC LIMIT 50;

-- 某個 run 寫了哪些節點的計畫單（遲交的）
SELECT o.node, o.receipt_date, o.qty, o.late_days, o.exception
FROM plan_order o WHERE o.run_id = 12 AND o.late_days > 0 ORDER BY o.late_days DESC LIMIT 100;

-- 一個節點的歷史：每次被重算時的計畫單數與遲交
SELECT r.id run_id, r.sid, r.ts, r.`trigger`, n.n_planned, n.planned_qty, n.late_days
FROM plan_node n JOIN plan_run r ON r.id = n.run_id
WHERE n.node = 'CASDP-0001@CORP' ORDER BY r.id;

-- 基準表直接算：每個料號各月訂單量（Quantity 存成 DOUBLE，可直接 SUM）
SELECT PartName, DATE_FORMAT(DueDate, '%Y-%m') m, SUM(Quantity) qty
FROM IndependentDemand GROUP BY PartName, m ORDER BY PartName, m;

-- 使用者清單（files 表裡的 JSON）
SELECT JSON_VALUE(j.value, '$.username') username, JSON_VALUE(j.value, '$.role') role
FROM files f, JSON_TABLE(f.body, '$.users[*]' COLUMNS (value JSON PATH '$')) j
WHERE f.name = 'users.json';
```

「某情境此刻的計畫」不是一張表，是「每個節點沿鏈取最新 run」：用 API `GET /api/admin/plan/{sid}/orders`（admin token）或 Python `dbplan.current_nodes(load_id, sid)`；要在純 SQL 裡算，照 `dbplan._chain_clauses` 的規則寫 `MAX(run_id) … GROUP BY node`。
