# DeltaSim（in-memory + delta）vs DbSim（MariaDB）— 同一組資料的差距

量測日 2026-10-20，同一台 16 GB 的 Windows 11 筆電，DeltaSim 8020 同時在跑（吃掉約 1.4 GB）。
兩邊都用 DeltaSim 的合成資料集（`data.synth.generate`，seed 42），所以列數完全一樣。
數字是毫秒，取 N 次的中位數；`tools/bench.py <preset> <N>` 可重跑，結果同時寫進 `meta.bench`，頁面「與 DeltaSim 差距」會顯示最後一次。

## medium（Part 2,604／BOM 16,603／Demand 4,000／共 32,747 列；N=5）

| 動作 | DeltaSim | DbSim | DB ÷ 記憶體 | 說明 |
|---|---:|---:|---:|---|
| 載入資料集 | 1,546.6 | 1,338.8 | 0.9× | DeltaSim 載入時就做全網 MRP；DbSim 只是 INSERT |
| 開一個分支 | 1.29 | 34.7 | 27× | DB 一列 INSERT＋commit（fsync） |
| 改一格需求＋結果就緒 | 9.08 | 29.18 | 3.2× | DeltaSim 增量重算受影響節點；DbSim 只 upsert 一列 delta，查時才算 |
| Balance check CASDP 12 月（基準） | 20.3 | 213.85 | 10.5× | 一條 SQL（CTE＋window SUM）vs 從規劃結果彙總 |
| Balance check SNP 12 月（基準） | 16.44 | 273.78 | 16.7× | |
| Balance check CASDP 12 月（分支） | 20.65 | 291.58 | 14.1× | DbSim 多了 delta 疊加的 NOT EXISTS／UNION ALL |

佔用：DeltaSim 載入後程序多 **174 MB**（資料＋索引＋全網規劃結果）；DbSim 的 Python 程序 **36 MB**（純 web server），
MariaDB 資料＋索引 **8.5 MB**（buffer pool 上限設 256 MB，用多少算多少）。

## small（Part 261／共 3,283 列；N=7）

| 動作 | DeltaSim | DbSim | DB ÷ 記憶體 |
|---|---:|---:|---:|
| 載入資料集 | 145.2 | 342.8 | 2.4× |
| 開一個分支 | 0.06 | 33.92 | 565× |
| 改一格需求＋結果就緒 | 2.75 | 27.04 | 9.8× |
| Balance check CASDP 12 月（基準） | 1.79 | 30.54 | 17× |
| Balance check SNP 12 月（基準） | 1.87 | 37.33 | 20× |
| Balance check CASDP 12 月（分支） | 1.83 | 37.79 | 21× |

## 怎麼讀

- **讀與算慢 10–20 倍**，但絕對值在幾十到幾百毫秒，Balance check 這種「打開頁面看一眼」的用法感覺不到。
- **寫入固定約 30 ms**，是 InnoDB 每個 commit 的 fsync；和資料量無關。`innodb_flush_log_at_trx_commit=2` 可降到幾毫秒（當機可能丟最後 1 秒）。
- **記憶體不是 DB 版的問題**：Python 程序不隨資料與情境數長大；DeltaSim 的每情境快取（§71.2 量到的 56–77 MB／情境）在這裡不存在，因為根本沒有快取。
- **數字不同是正常的**：DeltaSim 的 balance 含 MRP 計畫單、預測消耗與開關；DbSim 只有訂單＋預測 vs 在途＋庫存。這份比的是反應時間與佔用，不是答案。
- 真正要給老闆看「大資料」的差距，要灌 large（約 sandbox 量級）或真實資料集；還沒跑。
