# DbSim 交接

> 接手先讀這份，再讀 README.md。DeltaSim（`C:\Users\ginlo\simengine`）是這個專案的對照組，
> 它的 HANDOFF.md／CONTRACTS.md 不需要為了這裡重讀，只有 §57（Balance）與 §71（記憶體）有關。

## 1. 為什麼有這個專案（2026-10-20）

老闆看完 DeltaSim 的記憶體分布頁覺得還行，但問「能不能做一個有資料庫的版本」。
他也說**未來模擬不是重點**，所以這裡只做到 Balance check，不做演算法與開關；要的是「可以看一下差距」。

## 2. 環境

| 項目 | 值 |
|---|---|
| MariaDB | 11.8.9 LTS，可攜式 zip 解在 `C:\Users\ginlo\mariadb\mariadb-11.8.9-winx64`；data 在 `C:\Users\ginlo\mariadb\data`；`my.ini` 在 `C:\Users\ginlo\mariadb`；port **3307**，只聽 127.0.0.1；不是 Windows 服務（不用管理員），用 `run_db.ps1 start/stop` |
| root 密碼 | `C:\Users\ginlo\mariadb\.rootpw`（不在 repo）；應用帳號／密碼在 `C:\Users\ginlo\dbsim\.env`（gitignore） |
| database | `dbsim`（正式）、`dbsim_test`（pytest 自己建、自己清） |
| Python | `C:\Users\ginlo\dbsim\.venv`（3.12；fastapi／uvicorn／PyMySQL／pytest／httpx） |
| web | port **8030**，`run.ps1`；目前只在本機，**沒有登入、沒有對外**（要公開前先加 auth） |
| 對照組 | DeltaSim 8020 完全不動；bench 只在本程序 import 它的 synth／engine，不碰它的 data/*.db |

Windows 的 MariaDB 預設 `lower_case_table_names=1`，information_schema 回來的表名是小寫；`storage.py` 已處理。
另外 MariaDB 欄名不分大小寫，spec 的 `Id` 與主鍵 `id` 衝突，存成 `OrderId`（IndependentDemand／ScheduledReceipt）
與 `CustomerCode`（Customer），`schema.SOURCE_NAME` 對回原名。

## 3. 設計決定

1. **列級 delta，不是格級**：`T_delta` 存整列＋`cols`（改了哪幾欄）。查詢簡單（一個 UNION ALL），
   「幾列／幾格」都能報；代價是一列多存幾個沒改的欄，對 Balance 的表（十幾欄）無所謂。
2. **沒有物化、沒有快取**：每次 balance 都是一條 SQL。要快可以之後加 `balance_cache(sid, level, month, …)` 在 edit 時失效，
   但那就開始往 in-memory 的方向走，先不做，差距要先量出來。
3. **鏈用 FIELD() 排序**取離葉子最近的 delta；深度 1 的情境（最常見）退化成一個 NOT EXISTS。
4. 基準 `s0` 的編輯直接寫 base 表（和 DeltaSim 一樣是「Enterprise Data 可改」）。

## 4. 已量到的差距（medium：32,747 列，同機；完整表在 docs/BENCH.md 與頁面「與 DeltaSim 差距」）

| 動作 | DeltaSim | DbSim | 說明 |
|---|---|---|---|
| 載入資料集 | 1,547 ms | 1,339 ms | DeltaSim 載入時做全網 MRP；DbSim 只是 INSERT |
| 開分支 | 1.3 ms | ~35 ms | DB 是一次 INSERT＋commit（fsync） |
| 改一格＋結果就緒 | ~9 ms | ~29 ms | DeltaSim 增量重算；DbSim 只寫 delta，查時才算 |
| Balance CASDP 12 月 | ~20 ms | ~210–290 ms | 一條 SQL vs 從規劃結果彙總（10–17 倍） |
| 佔用 | 程序 +174 MB | Python 36 MB，MariaDB 資料＋索引 8.5 MB | DeltaSim 的 174 MB 含規劃結果與索引 |

要讓寫入快：`innodb_flush_log_at_trx_commit=2`（每秒 fsync 一次，當機可能丟 1 秒）；demo 用可以，正式別。

## 5. 下一步（都沒做）

- 真實資料：把 DeltaSim 的 sample0723 匯進來（它的 import_* 走 Store，`loader.generate_rows` 可以照樣讀 Store）。
- 登入／角色（DeltaSim auth.py 可以搬）；才能放到 cloudflared 外網。
- 記憶體對照：DbSim 這邊沒有「每情境快取」的問題，但要給老闆看的是 **大資料時** MariaDB 的 buffer pool vs DeltaSim 的 RSS，要跑 large／真實資料才有意義。
- Balance 之外（MRP／CTP／開關）老闆說不是重點，不排。
