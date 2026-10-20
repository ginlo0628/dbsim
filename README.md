# DbSim — DeltaSim 的「有資料庫」版本（MariaDB）

老闆看完 DeltaSim 的 in-memory + delta 之後問：能不能做一個有資料庫的版本？
這個專案就是答案的第一步：**資料、情境、delta 全部放在 MariaDB，Python 程序不留任何快取**，
先做到 Balance check，再拿同一組資料量 DeltaSim 與它的差距。

```
瀏覽器 /app ──> FastAPI (app.py, port 8030) ──每個請求開一條連線──> MariaDB 11.8 (port 3307)
                 沒有 Store、沒有 planner、沒有 cache                 base 表 + <表>_delta + scenario
```

## 怎麼跑

```powershell
cd C:\Users\ginlo\dbsim
.\run_db.ps1 start                       # 可攜式 MariaDB（C:\Users\ginlo\mariadb，不用管理員、不是服務）
.venv\Scripts\python tools\init_db.py    # 第一次：建 database／帳號／資料表（憑證在 .env，已 gitignore）
.venv\Scripts\python tools\load_synth.py medium   # 用 DeltaSim 的合成資料集灌 base（small / medium / large）
.\run.ps1                                # http://127.0.0.1:8030/app
.venv\Scripts\python -m pytest tests -q  # 6 個測試，跑在 dbsim_test 這個獨立 database
.venv\Scripts\python tools\bench.py medium 5      # 與 DeltaSim 的差距，結果寫進 meta.bench，頁面「與 DeltaSim 差距」會顯示
```

## 情境怎麼存（delta 在資料庫裡長什麼樣）

- `scenario(sid, name, parent_sid, …)`：`s0` 是基準，其他是分支；分支可以再分支（任意深度的鏈）。
- 每個輸入表 `T` 都有一個 `T_delta(sid, op, cols, …T 的所有欄…)`：分支只存**它改過的列**，
  `cols` 是 JSON，記錄哪幾欄跟父情境不同（所以能算出「幾格」）；`op = delete` 代表這條情境把那列藏起來。
- 讀取一律經過 `scenario.view_sql(table, chain)`：
  `基準裡沒被鏈上任何情境碰過的列 UNION ALL 鏈上離葉子最近的那條情境的 upsert 列`。
  Balance check 的 SQL 把這些 view 當 CTE 疊起來，用 window function 算累計平衡——整段在 MariaDB 裡算。
- 改回父情境的值 → delta 列自動消失；刪情境 → 子情境與 delta 一起刪。

## Balance check 目前算什麼（先有什麼做什麼）

- demand = IndependentDemand（依 DueDate 月）＋ ForecastDetail（依 Date 月）
- supply = ScheduledReceipt（依 DueDate 月）；期初 = OnHand 合計
- balance = 期初 ＋ 累計（supply − demand），最早的月份先算；層級 SNP／JDP／CASDP 走 `SNPtoJDPtoCASDP`
- **還沒有**：MRP 計畫單、預測消耗、前置時間、產能、各種開關。老闆說模擬不是重點，所以先停在這裡。

## 與 DeltaSim 的差距

見 `docs/BENCH.md`（同一個合成資料集、同一台機器）。一句話：讀跟算慢 10–20 倍（毫秒級 → 幾十毫秒級），
寫入要等磁碟 fsync，但 Python 程序只剩 web server，資料與情境重啟不會掉。

## 目錄

| 路徑 | 內容 |
|---|---|
| `app.py` | FastAPI：health／load／scenarios／table／edit／insert／delete／balance／storage／bench，`/app` 靜態頁 |
| `dbsim/schema.py` | 表與欄（DeltaSim 的 spec 名稱）、`T_delta` DDL、索引 |
| `dbsim/scenario.py` | 情境鏈、`view_sql`、改格／插列／刪列寫 delta、delta 統計 |
| `dbsim/balance.py` | Balance check 的 SQL 與 §57.1 形狀的輸出 |
| `dbsim/storage.py` | information_schema 的位元組：base vs delta、每個情境估算、整份複製 vs 實際 |
| `dbsim/loader.py` | 從 `../simengine` 的 `data.synth.generate` 取合成資料灌進 MariaDB |
| `static/index.html` | 單檔前端：Balance／資料（點格即改）／情境與 Delta／儲存／與 DeltaSim 差距 |
| `tools/` | `init_db.py`、`load_synth.py`、`bench.py` |
| `run_db.ps1`、`run.ps1` | MariaDB 與 web server 的啟停 |
