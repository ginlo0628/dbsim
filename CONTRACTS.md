# DeltaSim — 模組契約（實作前先讀）

自建模擬引擎 PoC：**in-memory 欄式儲存 ＋ scenario delta 疊加 ＋ 增量重算**。
Python 3.12，零外部相依（除 fastapi/uvicorn）。所有模組介面以本文件為準。

---

## 1. `core/store.py` — 基礎欄式儲存

```python
class Store:
    tables: dict[str, "Table"]          # 表名 -> Table
    def add_table(self, name: str, cols: list[str]) -> "Table"
    def table(self, name: str) -> "Table"
    def table_names(self) -> list[str]

class Table:
    name: str
    cols: dict[str, list]               # 欄名 -> 值 list（索引 = row idx）
    colnames: list[str]
    n: int                              # 已提交列數
    id_index: dict[str, int]            # 主鍵字串 -> row idx
    def append(self, row: dict) -> int  # 回傳 row idx；未給的欄位填 None
    def get(self, idx: int, col: str)
    def set(self, idx: int, col: str, val)   # 只動 base layer（載入用，非 scenario 路徑）
    def idx_of(self, key: str) -> int | None
    def key_of(self, idx: int) -> str
    def rows(self) -> range                  # range(self.n)
    def mem_bytes(self) -> int
```

- 主鍵欄一律叫 `id`（字串）。`append` 會自動維護 `id_index`。
- 值型別只用 str / float / int / None。日期一律 **ISO 字串 `YYYY-MM-DD`**。

### 表結構（`data/schema.py` 的 `SCHEMA` 常數，照廠商 Data Spec 命名精神）

```python
SCHEMA = {
  "Part":        ["id","part","site","type","lead_time","yield","min_qty","multiple_qty","safety_stock","onhand","uom","family"],
  "PartSource":  ["id","part","site","source_type","source_site","lead_time","yield","priority"],
  "BOM":         ["id","parent","parent_site","component","component_site","qty_per","bom_type","option_ratio","scrap"],
  "Demand":      ["id","part","site","qty","due_date","priority","demand_type","customer"],
  "Supply":      ["id","part","site","qty","due_date","supply_type"],
  "Calendar":    ["id","date","workday"],
}
```
- `Part.id` = `f"{part}@{site}"`，也就是「節點」的鍵。
- `Part.type`：`Make` | `Buy` | `Transfer` | `Config`（Config = CASDP/JDP 規劃層）
- `BOM.bom_type`：`Normal` | `Planning`（Planning 走 `option_ratio` 比例展開）
- `PartSource.source_type`：`Make` | `Buy` | `Transfer`（Transfer 時 `source_site` 有值）

---

## 2. `core/scenario.py` — Scenario 樹與 delta 疊加

```python
class Scenario:
    sid: str                 # "s0" 為 base（Enterprise Data），其餘 "s1","s2"...
    name: str
    parent: "Scenario | None"
    store: Store             # 全樹共用同一個 Store
    overlay: dict[tuple[str,str], dict[int, object]]   # (table,col) -> {idx: value}
    added: dict[str, list[int]]      # table -> 本 scenario 新增的 row idx
    deleted: dict[str, set[int]]     # table -> 刪除的 row idx
    children: list["Scenario"]

    # 讀寫（讀會沿 parent 鏈往上找）
    def get(self, table: str, idx: int, col: str)
    def set(self, table: str, idx: int, col: str, val) -> None
    def insert(self, table: str, row: dict) -> int     # 配發全域新 idx
    def delete(self, table: str, idx: int) -> None
    def rows(self, table: str) -> list[int]            # base + 鏈上 added - deleted
    def row_dict(self, table: str, idx: int) -> dict

    # 分支管理
    def branch(self, name: str) -> "Scenario"
    def commit(self) -> dict        # 把自己的 overlay 併進 parent，回傳 {"cells":n,"rows":n}
    def discard(self) -> None       # 從 parent.children 移除

    # 統計
    def delta_cells(self) -> int    # overlay 內的 cell 總數
    def mem_bytes(self) -> int      # 本 scenario delta 的估計位元組
    def touched_nodes(self) -> set[str]   # 本 scenario 改動牽涉到的 "part@site" 節點鍵
```

規則：
- **新增列的 idx 由 Store 全域計數器配發**（`store.alloc_idx()`），永遠大於 base 的 `n`，值存在 overlay 裡。
- `commit()` 是 **parent-wins 的反面**：子 commit 時覆寫 parent（與 Maestro 一致：propagation 時 parent 贏，commit 時子的值上去）。PoC 採「commit 寫入 parent」。
- `rows()` 要穩定排序（base idx 升冪，再 added 升冪）。

---

## 3. `core/graph.py` — 相依圖

```python
class Graph:
    nodes: list[str]                  # "part@site"
    index: dict[str,int]
    edges_down: dict[str, list[str]]  # 消費端 -> 供應端（母件->子件、目的站->來源站）
    edges_up: dict[str, list[str]]
    topo: list[str]                   # 拓樸序：消費端在前、供應端在後
    def build(sc: "Scenario") -> "Graph"      # @staticmethod
    def descendants(self, seeds: set[str]) -> set[str]
    def topo_subset(self, nodes: set[str]) -> list[str]
```

- 邊來源：`BOM`（parent@parent_site → component@component_site）、`PartSource` 當 `source_type=="Transfer"`（part@site → part@source_site）。
- 有環時以 DFS 灰名單偵測並**跳過回邊**，`Graph.cycles: list[tuple]` 記錄之（PoC 不中止）。

---

## 4. `engine/mrp.py` — 單節點淨算與全量計畫

```python
TODAY = "2026-10-08"   # 固定基準日，可由 plan(today=...) 覆寫

@dataclass
class NodeResult:
    node: str
    events: list[dict]      # {"date","kind","qty","ref","peg"} kind: demand|receipt|planned
    planned: list[dict]     # {"node","qty","receipt_date","release_date","late_days","peg","ref"}
    explode: dict[str, list[dict]]   # 子節點 -> 要加到子節點的 dependent demand events

@dataclass
class PlanResult:
    today: str
    nodes: dict[str, NodeResult]
    def summary(self) -> dict        # {"planned":n,"late":n,"max_late_days":d,"shortage_nodes":[..]}
    def pegging(self) -> dict        # peg(需求 id) -> {"late_days":d,"nodes":[..],"qty":q}
    def node_table(self, node, bucket="week") -> list[dict]
        # [{"bucket","demand","sched_receipt","planned_receipt","projected"}]

def compute_node(sc, node: str, dep_demand: list[dict], today: str) -> NodeResult
def plan(sc, graph=None, today=TODAY) -> PlanResult      # 全量
```

演算法（務必照此，增量版要與之逐筆等價）：
1. 事件 = 本節點 `Demand`（kind=demand, peg=Demand.id）＋ 傳入的 `dep_demand`（peg 沿用上游）＋ `Supply`（kind=receipt）。
2. 依 `date` 升冪、同日 demand 在 receipt 之後結算（先收後扣）。
3. 逐期跑 running balance，起始 = `Part.onhand`；目標水位 = `Part.safety_stock`。
4. balance < safety_stock → 開 planned order：`need = safety_stock - balance`，
   lot size：`qty = max(need, min_qty)`；若 `multiple_qty>0` 則向上取整到倍數。
5. `receipt_date` = 短缺當日；`release_date` = receipt_date − `lead_time` 日曆日；
   若 release_date < today → 夾到 today，`late_days` = (today − release_date).days。
6. `Make` 節點：對每條 `BOM`（parent = 本節點）展開子件需求
   `qty_child = qty / max(yield,1e-9) * qty_per * (1+scrap)`，`bom_type=="Planning"` 時再乘 `option_ratio/100`；日期 = release_date。
7. `Transfer` 節點：對 `PartSource.source_type=="Transfer"` 產生來源站需求，qty 同量、日期 = release_date。
8. 數量一律 `round(x, 6)` 再比較，避免浮點雜訊。

---

## 5. `engine/incremental.py` — 增量重算

```python
class IncrementalPlanner:
    def __init__(self, sc: "Scenario", today: str = TODAY)
    def full(self) -> PlanResult                     # 全量，並建立快取
    def invalidate(self, nodes: set[str]) -> None    # 標記 dirty
    def recompute(self) -> dict
        # 只重算 dirty 及其下游；回傳
        # {"recomputed": n, "ms": float, "nodes": [..], "skipped": n}
    def result(self) -> PlanResult
```

快取結構：`dep_demand[target_node][source_node] = list[event]`。
重算流程：
1. `frontier = dirty`；依 **全域拓樸序** 掃過 `graph.descendants(dirty) ∪ dirty`。
2. 每個節點以 `dep_demand[node]` 全部來源合併後 `compute_node`。
3. 新展開結果與快取逐筆比對（`round(qty,6)` + date + peg）；**有變才把子節點加入 dirty**，沒變就剪枝。
4. 回寫快取、更新 `PlanResult.nodes`。

**正確性要求**：任意改動序列下，`IncrementalPlanner.recompute()` 後的 `result()` 必須與
對同一 scenario 跑 `plan()` 的結果**逐欄位相等**（事件排序後比較）。這是驗收主軸。

---

## 6. `engine/ctp.py` — 接單可承諾

```python
def ctp(sc, part: str, site: str, qty: float, due_date: str,
        today: str = TODAY, keep: bool = False) -> dict
```
做法：`sc.branch("ctp-tmp")` → `insert` 一張 Demand → `IncrementalPlanner` 增量重算 → 讀答案 → `discard()`（`keep=True` 則保留）。
回傳：
```python
{"promise_date": "YYYY-MM-DD", "late_days": int, "feasible": bool,
 "bottlenecks": [{"node":str,"late_days":int,"qty":float}],
 "nodes_recomputed": int, "ms": float, "scenario": sid|None}
```
`promise_date` = due_date + max(late_days)；`bottlenecks` 取 late_days 最大的前 5 個節點。

---

## 7. `data/synth.py` — 合成資料產生器

```python
PRESETS = {"small": {...}, "medium": {...}, "large": {...}}
def generate(store: Store, preset: str = "medium", seed: int = 42) -> dict
    # 回傳 {"parts":n,"boms":n,"demands":n,"supplies":n,"sources":n,"ms":float}
```
形狀照 TSMC：`CASDP-* (Config)` → `JDP-* (Config)` → `SNP-* (Make)` → `TM32-* 晶圓 (Make)`
→ 製程站別 `*-SORT / *-BUMP / *-ASSY / *-TEST (Make)` → `RAW-* (Buy)`；跨站 `Transfer`。
- CASDP→JDP→SNP 之間用 `bom_type="Planning"` + `option_ratio`（同一母件的子件比例總和 = 100）。
- 其餘用 `Normal`。晶圓→顆的換算用 `qty_per = 1/GDPW`，`yield` 放在 `Part.yield`。
- `large` preset 目標量級：**parts ≈ 13,000、BOM ≈ 84,000、Demand ≈ 28,000**（對齊 sandbox 實查）。
- `medium` ≈ 1/5，`small` ≈ 1/50。必須 **deterministic**（同 seed 同結果）。

---

## 8. `app.py` — FastAPI JSON API（前端只准用這些）

| Method | Path | Body / Query | Response |
|---|---|---|---|
| GET | `/api/state` | – | `{"today":str,"preset":str,"counts":{表名:n},"scenarios":[Scen],"base_mem_mb":float}` |
| POST | `/api/load` | `{"preset":"small\|medium\|large"}` | `{"counts":{..},"load_ms":float,"full_ms":float,"nodes":int}` |
| POST | `/api/scenario` | `{"name":str,"parent":sid}` | `Scen` |
| DELETE | `/api/scenario/{sid}` | – | `{"ok":true}` |
| POST | `/api/scenario/{sid}/commit` | – | `{"cells":n,"rows":n}` |
| GET | `/api/scenario/{sid}/summary` | – | `{"planned":n,"late":n,"max_late_days":n,"delta_cells":n,"mem_kb":f,"last_recompute":{..}}` |
| POST | `/api/scenario/{sid}/change` | `{"table":str,"key":str,"col":str,"value":any}` | `{"dirty":[node],"recomputed":n,"ms":f,"summary":{..}}` |
| GET | `/api/scenario/{sid}/node` | `?node=part@site&bucket=week` | `{"node":str,"rows":[..],"planned":[..],"part":{..}}` |
| GET | `/api/scenario/{sid}/diff` | `?vs=sid` | `{"cells":[{"table","key","col","base","mine"}],"late_delta":n}` |
| POST | `/api/ctp` | `{"sid":str,"part":str,"site":str,"qty":f,"due_date":str}` | ctp() 的回傳 |
| GET | `/api/parts` | `?q=&limit=50` | `[{"id","part","site","type","family"}]` |
| GET | `/api/network` | `?root=part@site&depth=3` | `{"nodes":[{"id","type","level"}],"links":[{"source","target","qty_per"}]}` |
| POST | `/api/benchmark` | `{"preset":str,"mutations":int}` | `{"preset","load_ms","full_ms","nodes","incr":[{"mutation","dirty","recomputed","ms"}],"speedup":f,"scenarios_mem":[{"n","mb"}]}` |
| GET | `/api/health` | – | `{"ok":true,"loaded":bool}` |

`Scen` = `{"sid","name","parent","delta_cells","mem_kb","children":[sid]}`

靜態頁：`GET /` → 302 到 `/app/`（v7 起；PoC 總覽改為 `/overview`）；`/bench` → `static/bench.html`；`/ctp` → `static/ctp.html`；
`/scenarios` → `static/scenarios.html`；`/network` → `static/network.html`。
全部用 `FileResponse(..., headers={"Cache-Control":"no-store"})`。

---

## 9. 共同約定

- 繁體中文（臺灣用語）UI 文案；程式註解用英文。
- 色盤（與既有站台一致，莫蘭迪淺色）：
  `--bg:#f5f5f3 --card:#fff --line:#d9d9d4 --text:#2c2c2a --muted:#8a8a84 --accent:#c9655c --accent2:#b14c44 --soft:#faedeb --blue:#55688c --green:#5f8f66`
- 字型 `"Noto Sans TC","Microsoft JhengHei",sans-serif`。
- 前端純原生 HTML/CSS/JS，**不載任何外部資源**（含字型與 CDN），SVG 自己畫。
- 執行：`python -m uvicorn app:app --port 8020`。
- 測試：`pytest tests/ -q`，必須全綠。

---

# 追加契約 v2 — 併行規劃（concurrent planning）與技術架構頁

## 10. Scenario 增加「擁有者」

`Scenario` 多一個 `owner: str`（預設 `""`）。`info()` 回傳多一個 `"owner"` 欄位。
`branch(name, owner="")` 可帶入擁有者。

## 11. 母情境變動要往下傳（parent-wins propagation）

子情境讀不到自己的值時會往上拿母情境的值，所以**母情境一變，所有子孫都要跟著變，
除非子孫自己蓋過那一格**。這是 Maestro 的 parent-wins 語意。
`POST /api/scenario/{sid}/commit` 之後，伺服器必須把受影響節點標記到
**所有子孫 scenario 的 planner** 上並重算，回傳多一個欄位：

```python
"propagated": [{"sid": str, "owner": str, "recomputed": int, "ms": float}]
```

## 12. 新 API

| Method | Path | Body / Query | Response |
|---|---|---|---|
| POST | `/api/scenario` | 多一個 `"owner": str` | `Scen`（多 `owner`） |
| GET | `/api/planners` | – | `[{"owner":str,"scenarios":[Scen],"delta_cells":n,"mem_kb":f}]` |
| POST | `/api/concurrent/demo` | `{"planners":int 2-8,"edits":int 1-6}` | 見下 |
| GET | `/api/arch` | – | 見下 |

`/api/concurrent/demo` 回傳（伺服器端跑一輪多人輪流改動的演練）：
```python
{
 "base": {"nodes":n,"full_ms":f,"planned":n,"late":n},
 "runs": [{"owner":str,"sid":str,"intent":str,
           "edits":[{"table","key","col","value","recomputed","ms"}],
           "planned":n,"late":n,"delta_cells":n,"mem_kb":f,
           "isolated":bool,"saw_others":int}],
 "rounds": [{"round":int,"owner":str,"ms":f,"recomputed":int}],   # 交錯執行的時序
 "total_delta_mem_kb": f, "base_mem_mb": f,
 "base_unchanged": bool, "wall_ms": f, "sum_incr_ms": f, "full_if_serial_ms": f
}
```
`isolated` = 這位規劃員看到的資料，除了自己改的格子之外，與 base 完全一致
（亦即看不到別人的改動）。`full_if_serial_ms` = 若每個人每次改動都全量重算要花多久。

`/api/arch` 回傳（讓架構頁顯示真實數字而非寫死）：
```python
{
 "modules": [{"layer":str,"name":str,"path":str,"loc":int,"role":str}],
 "totals": {"python_loc":n,"html_loc":n,"tests":n},
 "runtime": {"python":str,"today":str,"port":8020,"deps":["fastapi","uvicorn"]},
 "counts": {表名:n}, "loaded": bool
}
```

## 13. 新靜態頁

- `GET /concurrent` → `static/concurrent.html`（併行規劃）
- `GET /arch` → `static/arch.html`（技術架構）

兩頁都要加進既有五頁的導覽列（順序：總覽 · 情境模擬 · **併行規劃** · 接單試算 · 效能實測 · 供應網路 · **技術架構**）。

---

# 追加契約 v3 — 客戶需求落地、CASD 天花板與沖銷

依 TSMC 內部規則確認：客戶需求只有「客戶／產品／月份／數量」四個維度（無分廠、無優先序）；
產品對應到唯一一個最終料號 EDPart；EDPart 往下的配比可由 user 調整（baseline 50/50，
模擬時改 60/40）；**超出天花板的量只標示超額，不擋單**；現行交期是各段 cycle time 疊加。

因此：不做配額（allotment）、不做訂單間競爭、不做硬性拒單。沖銷是**同一節點內**的運算，
不新增圖的邊，`core/graph.py` 與剪枝假設維持不變。

## 14. 新增兩張 Input 表

```python
"CustomerDemand": ["id","customer","product","month","qty"],   # month = "YYYY-MM"
"ProductMap":     ["id","product","ed_part","ed_site"],        # 產品 → EDPart，一對一
```
- `CustomerDemand` 是**天花板的來源**，不是訂單。
- 實單仍放既有 `Demand` 表，以 `demand_type` 區分：`"Order"` ＝ 真實訂單，其餘視為一般需求。
- EDPart 往下的配比沿用既有 `BOM`（`bom_type="Planning"` ＋ `option_ratio`），不另立表。

## 15. `engine/demand.py` — 轉換與沖銷

```python
MONTH_DUE = "end"      # 月需求掛在當月最後一天（可由 convert(..., due="start") 改）

def convert(sc, ix=None) -> dict
    # (node) -> {month: ceiling_qty}；把 CustomerDemand 經 ProductMap 落到 ed_part@ed_site
    # 查不到對應的 product 要收進 result 的 "unmapped" 清單，不可靜默丟掉

def consume(ceiling_by_month, order_events) -> dict
    # 單一節點的沖銷。回傳
    # {"rows":[{"month","ceiling","orders","consumed","remaining","over"}],
    #  "events":[event...]}
    # 規則：consumed = min(ceiling, orders)；remaining = ceiling - consumed；
    #       over = max(0, orders - ceiling)
    #       送進 MRP 的有效需求 = 實單事件原樣保留 ＋ 一筆剩餘預測事件
    #       （日期 = 當月 MONTH_DUE，peg = f"FC:{node}:{month}"）
    #       亦即該月總需求 = max(ceiling, orders)，不會重複計算

def casd(sc, ix=None) -> list[dict]
    # 整份 CASD 表（可查詢的計算結果）
    # [{"node","product","ed_part","site","month","ceiling","orders",
    #   "consumed","remaining","over"}]，依 node、month 排序
```

## 16. 併入 `engine/mrp.py`

- `Index` 增加 `forecast: dict[node, dict[month, qty]]`（由 `convert()` 建）與
  `product_of: dict[node, str]`。
- `compute_node` 取得本節點事件時：若 `ix.forecast` 有這個節點，**先把該節點的實單事件
  依月分組跑 `consume()`**，再把回傳的 events 當成獨立需求；沒有預測的節點行為完全不變。
- `NodeResult` 增加 `casd: list[dict]`（本節點的沖銷列，供報表用），預設空 list。
- **等價性要求不變**：增量重算後的結果仍必須與 `plan()` 逐欄位相等。

## 17. 髒節點對應

`Scenario.node_key_for` 要能處理新表：
- `ProductMap` → `ed_part@ed_site`
- `CustomerDemand` → 先查 `ProductMap` 取得 `ed_part@ed_site`；查不到回 `None`

## 18. 新 API

| Method | Path | Query / Body | Response |
|---|---|---|---|
| GET | `/api/scenario/{sid}/casd` | `?month=&over_only=false&limit=200` | `{"rows":[casd 列],"totals":{"ceiling","orders","consumed","remaining","over","over_nodes":n},"months":[...]}` |
| GET | `/api/scenario/{sid}/demand-chain` | `?product=` | `{"product","customer_rows":[...],"ed_part","explode":[{"node","month","qty"}],"unmapped":bool}` |
| POST | `/api/scenario/{sid}/customer-demand` | `{"customer","product","month","qty"}` | 新增一列客戶需求並增量重算，回傳與 `/change` 同形狀 |

`/api/load` 的回傳 `counts` 會自動多出兩張新表。

## 19. 合成資料

`data/synth.py` 要同時產生 `ProductMap`（每個 EDPart 一個客戶面產品代號）與
`CustomerDemand`（客戶 × 產品 × 月，涵蓋未來 6 個月），並讓**部分月份的實單刻意超過天花板**，
讓超額報表一載入就有東西可看。維持 deterministic。

## 20. 新靜態頁

`GET /demand` → `static/demand.html`（需求轉換與天花板）。導覽列插在「情境模擬」之前，
順序：總覽 · **需求轉換** · 情境模擬 · 併行規劃 · 接單試算 · 效能實測 · 供應網路 · 技術架構。

---

# 追加契約 v4 — 三層資料分類、Control 層與資料瀏覽器

需求：(1) 要能看到記憶體裡現在存了什麼；(2) 效法 Input／Control／Calculated 的分層——
**我們自己要在系統裡調整的設定常駐保存，上游餵進來的 master data 只放記憶體**；
(3) 不管怎麼分層，都要有可視化的表讓大家看得到資料。

## 21. 表的三層分類

`data/registry.py` 定義 `TABLES`，每張表一筆 metadata：

```python
TABLES = {
  "<name>": {
     "layer": "input" | "control" | "calculated",
     "zh":    "中文名",
     "desc":  "一句話說明",
     "source": "上游系統" | "系統內維護" | "引擎計算",
     "editable": bool,      # UI 能不能改
     "persisted": bool,     # 重啟後還在不在
     "key": "主鍵欄名",
  }, ...
}
LAYERS = {"input": {...}, "control": {...}, "calculated": {...}}   # 各層的中文名與說明
def layer_of(name) -> str
def tables_in(layer) -> list[str]
```

- **input**：Part／PartSource／BOM／Demand／Supply／Calendar／CustomerDemand／ProductMap。
  來源是上游，`editable=False`、`persisted=False`（只放記憶體，重載就重來）。
- **control**：見 §22。`editable=True`、`persisted=True`。
- **calculated**：見 §23。`editable=False`、`persisted=False`。

## 22. Control 層（常駐、可調、驅動引擎行為）

```python
CONTROL_SCHEMA = {
  "PartType":   ["id","value","processing_rule","explode_rule","safety_stock_rule","description"],
  "DemandType": ["id","value","consumes_ceiling","description"],
  "BOMType":    ["id","value","ratio_rule","description"],
}
```
- `PartType.value` 對應 `Part.type`；`processing_rule` ∈ {MRP, MPS, MPSConfig, Ignore}
  （**Ignore ＝ 這類料不開計畫單**）；`explode_rule` ∈ {Always, Never}；
  `safety_stock_rule` ∈ {Always, Ignore}。
- `DemandType.value` 對應 `Demand.demand_type`；`consumes_ceiling` ∈ {Y, N}
  （取代目前寫死的 `demand_type == "Order"`）。
- `BOMType.value` 對應 `BOM.bom_type`；`ratio_rule` ∈ {OptionRatio, Full}
  （取代目前寫死的 `bom_type == "Planning"`）。

**相容性要求（最重要）**：查不到對應的 control 列時，一律回退成**現行行為**
（explode 看有沒有 BOM 列、safety stock 照用、`Order` 沖銷、`Planning` 吃配比）。
因此既有 189 個測試必須在不修改的情況下全數通過。

**持久化**：`data/control.json`。`POST /api/control/save` 把 base 情境目前的 control 列寫入；
`POST /api/load` 產生合成資料後，若該檔存在則覆蓋預設值。子情境改 control 表走一般 delta，
不落檔；要落檔得先 commit 到 base 再 save。

## 23. Calculated 層（引擎算出來的，當表查）

由 `PlanResult` 即時物化，不存進 Store：

| 表 | 欄位 |
|---|---|
| `PlannedOrder` | node, part, site, qty, receipt_date, release_date, late_days, peg, ref |
| `NodePlan` | node, bucket, demand, sched_receipt, planned_receipt, projected |
| `CASD` | node, product, ed_part, site, month, ceiling, orders, consumed, remaining, over, in_casd |
| `Shortage` | node, part, site, late_days, orders（遲交的計畫單數）；part／site 由 node 拆出（v7 起，供儀表板依廠區分組） |

`engine/calc_tables.py` 提供 `materialize(sc, ip, name, limit, offset, q) -> (rows, total)`。

## 24. 新 API

| Method | Path | Query / Body | Response |
|---|---|---|---|
| GET | `/api/tables` | `?sid=s0` | `{"layers":{...},"tables":[{...metadata, "rows":n}]}` |
| GET | `/api/table/{name}` | `?sid=&offset=0&limit=50&q=&sort=&desc=false` | `{"name","layer","columns":[...],"rows":[[...]],"total":n,"offset","limit","editable","key"}` |
| POST | `/api/table/{name}/cell` | `{"sid","key","col","value"}` | 與 `/change` 同形狀（只允許 control 表） |
| POST | `/api/control/save` | – | `{"saved":n,"path":str}` |
| GET | `/api/control/status` | – | `{"exists":bool,"path":str,"saved_at":str\|None,"rows":n}` |

`rows` 一律回**二維陣列**（不是 dict 陣列）以省頻寬，欄名在 `columns`。

## 25. 新靜態頁

`GET /data` → `static/data.html`（資料瀏覽器）。導覽列插在「技術架構」之前：
總覽 · 需求轉換 · 情境模擬 · 併行規劃 · 接單試算 · 效能實測 · 供應網路 · **資料瀏覽** · 技術架構。

---

# 追加契約 v5 — 對齊廠商 Input 規格、Workbook／Worksheet、專業化介面

依當初交給廠商的 Data Spec（41 張表）重整資料模型：**我們有的資料就是那份規格**。
欄名一律採用規格的 PascalCase 欄位名（去掉空白），表名採用規格表名的去命名空間形式，
registry 另記完整的 `spec` 名稱（如 `Mfg::ScheduledReceipt`）供介面顯示。

## 26. 新 Input schema（`data/schema.py`）

```python
SCHEMA = {
 "Site":             ["id","Value","Description","Region","Type"],
 "Calendar":         ["id","Name","Date","Workday"],
 "Part":             ["id","Name","Site","Description","Type","UnitOfMeasure",
                      "ProductFamily","ProductGroup1","TM6","StageSegmentL1",
                      "GrossDiePerWafer","AdjustedGrossDiePerWafer","SafetyStock"],
 "PartSource":       ["id","PartName","Site","SupplierId","SourceId","Type",
                      "TransferPartName","TransferPartSite","Priority","FixedLeadTime",
                      "DockToStockLeadTime","MinimumQty","MultipleQty","Yield",
                      "OrderPolicy","EffectiveInDate","EffectiveOutDate"],
 "BillOfMaterial":   ["id","AssemblyName","AssemblySiteValue","ComponentName",
                      "ComponentSiteValue","QuantityPer","Scrap","Type","OptionRatio",
                      "Alternate","EffectiveInDate","EffectiveOutDate"],
 "Customer":         ["id","Id","Name","Site","Region","Group"],
 "IndependentDemand":["id","Id","Line","Site","PartName","Customer","OrderType",
                      "OrderPriority","DueDate","RequestDate","Quantity","Status"],
 "ForecastDetail":   ["id","Category","CustomerId","CustomerSite","PartName","PartSite",
                      "Date","Quantity","DemandType"],
 "ScheduledReceipt": ["id","Id","Line","Site","Type","PartName","Status","Supplier",
                      "StartDate","DueDate","Quantity"],
 "OnHand":           ["id","PartName","Site","Type","Location","Quantity","ExpiryDate"],
 "ProductToEDPart":  ["id","Product","EDPartName","EDPartSite"],
}
```

重大語意變更（都是向規格靠攏，不是權宜）：
- **前置時間、良率、最小／倍數批量移到 `PartSource`**（`FixedLeadTime`／`Yield`／
  `MinimumQty`／`MultipleQty`）。節點取 `Priority` 最小的那條來源當主來源；沒有來源就視為
  前置 0、良率 1、無批量限制。
- **庫存獨立成 `OnHand` 表**，一個節點可有多列（型別／儲位／效期）；節點的期初庫存＝該節點
  所有 `OnHand.Quantity` 之和。`Part` 不再有 `onhand` 欄。
- **需求拆兩張**：`IndependentDemand` ＝ 實際訂單（原 `demand_type="Order"`）；
  `ForecastDetail` ＝ 預測，含客戶維度與日期。**CASD 月天花板 = `ForecastDetail` 依
  (PartName@PartSite, 月) 彙總**，原 `CustomerDemand` 表取消。
- `BOM` → `BillOfMaterial`，`Supply` → `ScheduledReceipt`，`ProductMap` → `ProductToEDPart`。
- 新增 `Site`、`Customer` 兩張主檔。

Control 層表名與欄位不變（§22），但 `DemandType.value` 現在對應 `ForecastDetail.DemandType`
與 `IndependentDemand.OrderType`。

## 27. Calculated 層新增 `DependentDemand`

欄位 `["node","source_node","date","qty","peg","ref"]`，由 `PlanResult.dep` 物化——
這正是規格裡 `DependentDemand` 的角色（引擎展開出來的相依需求），所以它屬於計算層。

## 28. registry 增加規格對照

`TABLES[name]` 多兩個欄位：`"spec": "Mfg::ScheduledReceipt"`（無對應者為 `None`，例如
計算層與自訂表）、`"note": "一句話說明與規格的差異"`（沒差異則 `None`）。

## 29. Workbook／Worksheet（可自由拼貼的儀表板）

這是 Maestro 的 workbook/worksheet 概念的對應物：**一個 worksheet 是一份「資料來源＋欄位＋
篩選＋呈現方式」的設定，一個 workbook 是把若干 worksheet 排在格線上的版面**。全部由 config 決定，
不寫程式。存成 `data/workbooks.json`（與 control 同屬「我們自己維護、常駐保存」）。

```python
WORKSHEET = {
  "id": str, "name": str,
  "source": "<表名>",                 # 任何 input／control／calculated 表
  "columns": [str],                   # 空＝全部
  "filter": {"q": str, "where": [{"col":str,"op":"=|!=|>|>=|<|<=|contains","value":any}]},
  "sort": {"col": str, "desc": bool},
  "limit": int,
  "viz": "table" | "stat" | "bar" | "line" | "pie",
  "group_by": str | None,             # viz != table 時用
  "measure": str | None,              # 要彙總的數值欄
  "agg": "sum" | "count" | "avg" | "max" | "min",
}
WORKBOOK = {"id": str, "name": str, "owner": str,
            "tiles": [{"worksheet": "<worksheet id>", "x": int, "y": int, "w": int, "h": int}]}
```
版面是 12 欄格線；`w`／`h` 以格為單位（`h` 一格 = 80px）。

| Method | Path | Body / Query | Response |
|---|---|---|---|
| GET | `/api/workbooks` | – | `{"workbooks":[WORKBOOK],"worksheets":[WORKSHEET]}` |
| POST | `/api/workbooks` | `WORKBOOK`（無 id 則新建） | `WORKBOOK` |
| DELETE | `/api/workbooks/{id}` | – | `{"ok":true}` |
| POST | `/api/worksheets` | `WORKSHEET`（無 id 則新建） | `WORKSHEET` |
| DELETE | `/api/worksheets/{id}` | – | `{"ok":true}` |
| POST | `/api/worksheet/run` | `{"sid":str, "worksheet":WORKSHEET}` | `{"columns":[str],"rows":[[...]],"total":n,"series":[{"label":str,"value":num}],"ms":float}` |
| POST | `/api/workbooks/save` | – | `{"saved":n,"path":str}` |

`/api/worksheet/run` 接**整份 worksheet 設定**（不是 id），這樣編輯時可以即時預覽未存檔的設定。
`series` 只在 `viz != "table"` 時有值，由 `group_by`／`measure`／`agg` 算出，最多 30 組。

## 30. 新靜態頁

- `GET /workbook` → `static/workbook.html`（儀表板：左側 workbook 清單、格線拼貼、
  worksheet 設定面板、即時預覽）。導覽列排在「總覽」之後、「需求轉換」之前。
- 全站套用共同的「應用程式外殼」（app shell）：固定頂列（產品名、情境選擇器、資料集狀態）、
  左側主導覽、內容區。外觀要像專業供應鏈軟體：資訊密度高、資料格線為主、少用大段文案。

---

# 追加契約 v6 — 正式前端（React + AG-Grid）與多維度樞紐端點

PoC 階段的十頁原生 HTML 保留為「說明與驗證」用；正式操作介面改為 `web/` 的 React 應用，
仿 Kinaxis RapidResponse 的工作區：多頁籤、情境列、Prompts 篩選列、以 AG-Grid 為核心的
多維度網格。**建置後的靜態檔由 FastAPI 在 `/app` 送出，執行期不載任何 CDN。**

## 31. 樞紐端點（網格的資料來源）

Kinaxis 的「Summary (By Part)」工作表＝列是料號×廠區、欄是時間桶、格子是某個量值。

```
GET /api/scenario/{sid}/pivot
    ?measure=projected|demand|sched_receipt|planned_receipt   （預設 projected）
    &bucket=week|month                                        （預設 week）
    &q=<子字串，比對 node/part/site/type/family>
    &type=<Part.Type 篩選，可空>
    &site=<Site 篩選，可空>
    &only_late=false
    &sort=node|late_days|onhand                               （預設 node）
    &desc=false
    &offset=0&limit=200                                       （limit 上限 1000）
→ {
  "measure": str, "bucket": str,
  "columns": [ "2026-10-05", "2026-10-12", ... ],             （桶起始日，升冪；含 "past"）
  "rows": [ { "node": "TM32-00001@F12", "part": "TM32-00001", "site": "F12",
              "type": "Make", "family": "N5", "uom": "WF",
              "onhand": 1200.0, "late_days": 0, "planned_orders": 7,
              "cells": { "past": 0.0, "2026-10-05": 123.0, ... } } ],
  "total": int, "offset": int, "limit": int, "ms": float
}
```
- `past` 桶＝基準日之前的所有事件合計。
- `projected` 是**期末結存**（running balance），其餘三個是該桶的量。
- 沒有事件的節點不出現在 rows（total 以有事件者計）。

## 32. 多量值一次拿（What-If 比對用）

```
GET /api/scenario/{sid}/pivot/compare?vs=s0&measure=projected&bucket=week&q=&limit=200
→ 同上，但 rows[*].cells 的值為 {"a": <本情境>, "b": <vs 情境>, "d": a−b}
```
前端用 `d` 上色：負值紅、正值綠、零不上色。

## 33. `web/` 專案

```
web/
  package.json        react 18 · react-dom · typescript · vite · ag-grid-community · ag-grid-react · antd
  vite.config.ts      base: "/app/"；dev proxy "/api" → http://127.0.0.1:8020
  src/
    main.tsx          AntD ConfigProvider（zhTW）＋ App
    App.tsx           Workspace：頂列（品牌、情境列、主題切換）＋ Prompts 列 ＋ 多頁籤區
    api.ts            型別化的 fetch 包裝，全部打 /api/*
    theme.ts          春日 Spring 色票：AntD token 與 AG-Grid 主題變數，亮／暗兩套
    components/
      ScenarioBar.tsx   情境選單（GET /api/state）、開分支、提交、丟棄、「比對 vs 基準」切換
      PromptsBar.tsx    Part / Site / Type / 只看遲交 / 時間桶 / 量值
      PlanningGrid.tsx  AG-Grid：左側凍結欄（node/part/site/type/onhand/late_days），
                        右側時間桶欄群組；cells 依量值著色；比對模式顯示 a/b/d
      WhatIfPanel.tsx   側欄：選一列 → 列出可改的參數（PartSource.FixedLeadTime/Yield、
                        Part.SafetyStock、OnHand.Quantity）→ 改 → POST /api/scenario/{sid}/change
                        → 顯示重算節點數與 ms → 網格重抓
      Tabs.tsx          多頁籤：規劃表 / 工作簿 / 資料瀏覽（後兩者以 iframe 嵌既有頁面）
  dist/               vite build 輸出（git 忽略）
```
- 建置：`npm ci && npm run build` → `web/dist/`。
- 送出：`GET /app` 與 `GET /app/{path}` 由 FastAPI 送 `web/dist`；找不到的路徑回 `index.html`。
- 色系：沿用 §v5 的春日藍；AG-Grid 用 `ag-theme-quartz` 並以 CSS 變數覆蓋成同一組色票，
  亮暗以 `data-theme` 切換、與 `_theme.js` 共用 localStorage key `deltasim.theme`。
- 狀態燈：`late_days` 0 綠、1–7 黃、>7 紅；`projected` 負值紅底。


---

# 追加契約 v7 — 正式系統：Salesforce 式前端、角色、工作簿／儀表板驅動的模擬

> 這一版的前提改變了：**不是在 PoC 上加功能，而是把前端整個翻修成可以交給規劃人員使用的系統。**
> 使用者的心智模型與 Kinaxis RapidResponse 一致：登入 → 選情境 → 在工作簿／工作表裡改值 →
> 執行模擬 → 在儀表板看結果，而且工作表與儀表板都可以自己調整。
> 引擎的機制（delta、增量重算、毫秒數、記憶體）**一律不出現在使用者頁面**，只在管理後台。

## 34. 角色與可見範圍

| 角色 | 代號 | 看得到 | 看不到 |
|---|---|---|---|
| 規劃人員 | `planner` | 首頁、情境、工作簿、儀表板；開分支、改值、執行模擬、提交／丟棄自己的情境 | 管理後台、資料集載入、控制表、效能數字、記憶體、PoC 診斷頁 |
| 管理員 | `admin` | 以上全部 ＋ 管理後台（引擎狀態、資料集、情境總覽、使用者、控制表、稽核、效能、舊版診斷頁） | — |

- 任何頁面都不顯示「重算 N 節點／ms」。使用者端的回饋只有：**「模擬完成」＋ KPI 變化**。
- 基準情境 `s0` 對使用者顯示為「**基準資料**」，不可直接編輯；要改值必須先開分支（和 Kinaxis 的
  Enterprise Data 一樣）。提交（commit）會把分支的改動寫回父情境。
- 字詞對照（UI 一律用左欄）：情境＝scenario、基準資料＝s0、工作簿＝workbook、工作表＝worksheet、
  儀表板＝dashboard、執行模擬＝apply pending changes + recompute、提交＝commit、丟棄＝discard。

## 35. 身分驗證

```
POST /api/login    {"username","password"} → 200 {"token": str, "user": {"username","name","role"}}
                                             並 Set-Cookie: ds_session=<token>; HttpOnly; SameSite=Lax; Path=/
                                             401 {"detail": "帳號或密碼錯誤"}
POST /api/logout   → {"ok": true}（清 cookie）
GET  /api/me       → {"username","name","role"} ／ 401
POST /api/me/password {"old","new"} → {"ok": true}
```
- 除 `/api/health`、`/api/login` 外，**所有 `/api/*` 都要登入**：接受 `Authorization: Bearer <token>`
  或 cookie `ds_session`（PoC 靜態頁靠 cookie 繼續可用，因此只有登入後的管理員會去開它們）。
  未登入回 `401 {"detail": "未登入"}`；權限不足回 `403 {"detail": "需要管理員權限"}`。
- token ＝ `base64url(json{"u": username, "exp": epoch}) + "." + hmac_sha256(secret)`；
  secret 存 `data/.secret`（第一次啟動自動產生、git 忽略）；有效 12 小時。
- 使用者檔 `data/users.json`（git 忽略）：
  `{"users":[{"username","name","role","salt","hash","created_at"}]}`，pbkdf2_hmac-sha256 100k 次。
  檔案不存在時自動種入兩個帳號：`admin / admin123`（管理員）、`planner / planner123`（規劃人員）；
  環境變數 `DELTASIM_ADMIN_PASSWORD`、`DELTASIM_PLANNER_PASSWORD` 可覆寫初始密碼。
- 管理員限定（403）：`POST /api/load`、`/api/users*`、`POST /api/benchmark`、`POST /api/concurrent/demo`、
  `POST /api/control/save`、`POST /api/table/{control 表}/cell`、`GET /api/admin/*`、
  刪除／提交**別人**的情境。
- `GET /` 改為 302 到 `/app/`；PoC 頁路徑不變（只從管理後台連過去）。

## 36. 情境記錄（Scenario record）

`/api/state`、`POST /api/scenario`、`GET /api/scenario/{sid}` 回的情境物件擴充為：
```
{ "sid", "name", "owner",              // owner ＝ 建立者 username（s0 為 ""）
  "parent", "children": [],
  "description": str,                  // 新增：用途說明
  "status": "active"|"committed",     // 提交後仍可繼續用，但標記 committed；丟棄＝刪除
  "created_at", "updated_at": iso,     // UTC
  "changes": int,                      // 累計改過幾格（含已提交）
  "delta_cells", "mem_kb", "last_recompute"   // 仍回傳，但只有管理後台會顯示
}
```
```
POST /api/scenario           {"name","parent":"s0","description":""}   owner 取自登入者
GET  /api/scenario/{sid}     → 上述物件
PATCH /api/scenario/{sid}    {"name"?, "description"?} → 物件（owner 或 admin）
GET  /api/scenario/{sid}/changes?limit=200
     → {"changes": [ {"ts","user","table","key","col","before","after","recomputed"} ... ]}  新→舊
POST /api/scenario/{sid}/changes      // 「執行模擬」：一次套用工作表裡所有待套用的改動
     {"changes": [ {"table","key","col","value"} ... ]}
     → {"applied": int, "failed": [ {"i": int, "table","key","col","error": str} ],
        "kpis": <§37 物件>, "ms": float}
     規則：逐筆走 IncrementalPlanner.apply_change（同既有 /change）；一筆失敗不影響其他筆；
           s0 回 400 「基準資料不可直接修改，請先開分支」；每筆成功都寫入 changes 紀錄。
```
- 既有 `POST /api/scenario/{sid}/change`、`/commit`、`DELETE` 行為不變，但要寫 changes 紀錄／更新
  `updated_at`，並套用 §35 的擁有者規則。
- 情境中繼資料存在 `app.py` 的 `SCEN_META[sid]`（記憶體；重載資料集即重置，與情境本身一致）。

## 37. KPI（使用者看得懂的四個數字）

```
GET /api/scenario/{sid}/kpis?vs=<sid, 可空>
→ { "late_orders": int,        // summary.late：遲交的計畫單數
    "late_nodes": int,         // late_days>0 的節點數
    "max_late_days": int,
    "shortage_nodes": int,     // 有計畫單（需要補貨）的節點數＝summary.shortage_nodes 長度
    "planned_orders": int,     // summary.planned
    "over_ceiling_rows": int,  // CASD 中 in_casd 且 over>0 的 (node, month) 數
    "over_ceiling_qty": float, // 其 over 加總
    "unforecast_nodes": int,   // 有訂單但沒有任何天花板的節點數
    "total_nodes": int,
    "vs": { 同上各欄位的 vs 情境值 } | null,
    "top_late": [ {"node","part","site","late_days","orders"} ... ≤10 ] }
```

## 38. 工作簿／工作表／儀表板 v2

一個設定物件、兩種「容器」。`kind` 決定它是工作簿（工作表以頁籤排列）還是儀表板（磚塊拼貼）：
```
Workbook  { "id": "wb#", "kind": "workbook",  "name", "description", "owner", "shared": true,
            "sheets": [ "ws#", ... ],                         // 頁籤順序
            "created_at", "updated_at" }
Dashboard { "id": "wb#", "kind": "dashboard", "name", "description", "owner", "shared": true,
            "tiles": [ {"worksheet": "ws#", "w": 1..12, "h": 1..6, "title"?: str} ... ],  // 12 欄格線，依序排
            "created_at", "updated_at" }
Worksheet { "id": "ws#", "name", "kind": "table"|"pivot",
            // kind=table：
            "source": <registry 表名>, "columns": [..], "filter": {"q": "", "where": [{"col","op","value"}]},
            "sort": {"col","desc"}, "limit": 200,
            "viz": "table"|"bar"|"line"|"kpi", "group_by"?, "measure"?, "agg"?: "sum"|"count"|"avg"|"max"|"min",
            // kind=pivot（時間分段表，前端直接打 §31 /pivot）：
            "pivot": {"measure": "projected"|"demand"|"sched_receipt"|"planned_receipt", "bucket": "week"|"month",
                      "q": "", "type": "", "site": "", "only_late": false},
            "owner", "updated_at" }
```
```
GET    /api/workbooks            → {"workbooks": [workbook|dashboard...], "worksheets": [...]}
POST   /api/workbooks            upsert（缺 id 則新建；owner 取自登入者；**自動落地** data/workbooks.json）
DELETE /api/workbooks/{id}       owner 或 admin
POST   /api/worksheets           upsert，自動落地
DELETE /api/worksheets/{id}      並從所有 sheets／tiles 移除
POST   /api/worksheet/run        不變（§29），但 kind=pivot 的工作表前端不呼叫它
```
- 可編輯性：工作表在 **非 s0 情境** 且 `source` 是 input 層表 → 格子可改（what-if）；control 層表只有
  管理員在 s0 可改（走既有 `/api/table/{name}/cell`，並 `/api/control/save` 落地）；calculated 層永遠唯讀。
  後端在 `GET /api/tables` 每張表加 `"whatif": bool`（input 層＝true）。
- **擁有權**：修改既有工作簿／工作表也需 owner 或 admin；共用（shared）的別人物件只能讀與「另存」。
- **預設種子**（`data/workbooks.json` 不存在或空時由後端建立；owner="system", shared=true）：
  - 工作簿「供需總覽」：時間分段表(pivot projected/week)、獨立需求(IndependentDemand)、建議計畫單(PlannedOrder)、
    遲交節點(Shortage)
  - 工作簿「主檔維護」：料號主檔(Part)、供應來源(PartSource)、用料結構(BillOfMaterial)、現有庫存(OnHand)、在途供給(ScheduledReceipt)
  - 工作簿「需求轉換」：預測明細(ForecastDetail)、天花板沖銷(CASD)、產品對應(ProductToEDPart)
  - 儀表板「規劃總覽」：四個 KPI 磚（遲交計畫單／遲交節點／缺料節點／超額需求）＋
    長條「各廠區遲交節點數」(Shortage group_by site count) ＋ 表「最嚴重遲交」(Shortage sort late_days desc, 20)
    ＋ 長條「各月超額需求」(CASD group_by month sum over)

## 39. 管理後台端點

```
GET  /api/admin/engine   → {"loaded","preset","presets","counts","today","nodes","base_mem_mb",
                            "load_ms","full_ms","graph": {...},
                            "scenarios": [ 情境物件 ＋ "mem_kb","delta_cells","last_recompute" ],
                            "control": <GET /api/control/status>,
                            "workbooks_file": {"exists","path","saved_at"} }
GET  /api/admin/audit?limit=200 → {"events": [ {"ts","user","kind": "login"|"load"|"change"|"commit"|"discard"|"branch"|"control"|"user", "detail": str, "sid"?: str} ]}  新→舊
GET  /api/users                 → {"users": [ {"username","name","role","created_at"} ]}
POST /api/users                 {"username","name","role","password"} → 使用者
DELETE /api/users/{username}    不可刪自己、不可刪最後一個 admin
POST /api/users/{username}/password {"new"} → {"ok": true}
```
- 既有 `/api/state`、`/api/planners`、`/api/benchmark`、`/api/load`、`/api/control/*` 不變，只加權限。

## 40. 前端（web/ 重寫）：路由、檔案、視覺規範

### 40.1 路由（react-router-dom v6，base `/app/`）
```
/login                       登入頁（置中卡片）
/                            首頁：問候、目前情境 KPI（含 vs 基準資料的差）、我的情境、最近工作簿／儀表板、快速動作
/scenarios                   情境清單（List View：名稱、擁有者、父情境、狀態、改動數、更新時間；搜尋、新增）
/scenarios/:sid              情境記錄頁：Highlights ＋ 頁籤〔摘要 KPI／變更紀錄／工作簿捷徑〕＋ 動作〔設為目前情境、開分支、提交、丟棄、編輯〕
/workbooks                   工作簿清單
/workbooks/:id?sheet=ws#     工作簿：工作表頁籤；表格工作表＝可編輯 AG-Grid；時間分段工作表＝樞紐網格；
                             待套用改動以黃底標示、右上「執行模擬 (N)」；工作表設定抽屜（來源、欄位、篩選、排序、呈現）；
                             「新增工作表」「另存工作簿」
/dashboards                  儀表板清單
/dashboards/:id              儀表板：12 欄磚塊；KPI／長條／折線／表格；「編輯版面」模式可加磚、調寬高、刪磚、改綁定的工作表
/admin                       管理後台（admin）：頁籤〔引擎／資料集／情境總覽／使用者／控制表／稽核／效能／診斷頁〕
```
- 「目前情境」是全域狀態（header 的情境切換器；localStorage `ds.sid`；預設 s0）。所有工作簿／儀表板都以目前情境取數。
- 未登入一律導到 `/login`；非 admin 進 `/admin` 導回首頁。

### 40.2 視覺規範（2026-10-21 改版：achromatic ledger；細節見 docs/UI-STYLE.md）
- 原則：**介面本身不帶顏色，顏色只給資料與狀態**。主要按鈕近黑 `#1D1F20`；資料色（圖表主序列、網路根節點、join 欄）用 `#0176D3`、連結 `#0B5CAB`；
  成功 `#247B50`／淡底 `#DCFAE5`、警告 `#B45309`／淡底 `#FFFBEB`、錯誤 `#C4242A`／淡底 `#FFEDEA`，標章一律「淡底＋同色深字」。
- 地面 `#F2F4F7`（藍灰帳本底）；卡片白底、邊框 `#E6E8EB`、列線 `#F0F1F3`、控制項邊框 `#CFD3D9`、圓角 8（卡）／6（控制項）／4（標章）；**靜止元件不帶陰影**，只有選單／對話框浮起。
- 文字 `#111`／次要 `#5F6368`／弱化 `#686C72`（都 ≥ 4.5:1）；字型 `"Segoe UI","Noto Sans TC","Microsoft JhengHei",system-ui,sans-serif`，內文 14px／20px，AG-Grid 13px。**不接外網字型／CDN。**
- 全域頁首（地面色、高 48px、無底線）：左 Δ 線條標誌＋「DeltaSim」；中央搜尋 36px；右側情境切換器（白底 6px 圓角）、通知、說明、頭像。
- App 導覽列（地面色、高 40px、一條底線）：啟用項目黑字 600 ＋ 2px 黑底線；手機版自動換行。
- 頁首（Page Header）：直接放在地面上，不是卡片、沒有圖示方塊：灰字物件名＋「/」＋ 24px/600 的 h1，下方一句灰色 meta；右側動作按鈕。
- KPI：不是一張張卡片，是**一個白色容器用 1px 直線分格**；數值 26px/400、標籤 14px 灰。管理後台的 `.ds-stats` 同款。
- 清單（List View）：表頭無底色、13px/500 灰、數字靠右；列線 `#F0F1F3`；第一欄是連結。
- 狀態標章：active＝灰底、committed＝綠淡底、base＝描邊、pending＝黃淡底；遲交燈 0 綠／1–7 橘／>7 紅。
- 只做亮色主題。AntD 只用 ConfigProvider 把 token 調成上述色票；AG-Grid Quartz 以 `withParams` 對齊（白底白表頭、列高 32、表頭 36、accent 近黑）。
- 檢查：`python tools/ui_inspect.py`（登入後跑 taste-skill 檢查器；`docs/UI-STYLE.md`）。

### 40.3 檔案配置與擁有者（三個並行工作，不互踩）
```
web/src/
  main.tsx  App.tsx（Router＋Providers＋路由表）        ← 主導者（lead）
  api/client.ts（fetch＋token＋401 導登入） api/types.ts api/index.ts      ← lead
  app/auth.tsx（AuthProvider/useAuth/RequireAuth/RequireAdmin） app/scenario.tsx（目前情境） app/theme.ts  ← lead
  styles/slds.css（token、全域、版面）                                    ← lead
  shell/GlobalHeader.tsx shell/AppNav.tsx shell/AppShell.tsx                 ← lead
  components/PageHeader.tsx Card.tsx KpiTile.tsx StatusBadge.tsx Lamp.tsx ListView.tsx EmptyState.tsx  ← lead
  pages/Login.tsx pages/Home.tsx                                             ← Agent B
  pages/scenarios/ScenarioList.tsx ScenarioRecord.tsx NewScenarioModal.tsx   ← Agent B
  pages/admin/AdminPage.tsx ＋ tabs/*.tsx                                     ← Agent B
  pages/workbooks/WorkbookList.tsx WorkbookPage.tsx TableSheet.tsx PivotSheet.tsx SheetEditor.tsx SimulateBar.tsx  ← Agent C
  pages/dashboards/DashboardList.tsx DashboardPage.tsx DashboardEditor.tsx widgets/{KpiWidget,ChartWidget,TableWidget}.tsx  ← Agent C
```
- 每個頁面模組 `export default function Page()`；`App.tsx` 用 `React.lazy` 以上述路徑引入。
- 相依套件（npm，皆打包、零 CDN）：`react-router-dom@6`、`recharts@2`（儀表板圖表）；其餘沿用 §33。


---

# 追加契約 v8 — 供應網路圖、工作表 join、樞紐分析

> 三個新能力都以「工作表 kind」呈現，因此自然能放進工作簿頁籤，也能當儀表板磚塊。
> 使用者端一樣不出現引擎字眼；配置全部走 §38 的 worksheet 物件。

## 41. 供應網路（Supply Network）

方向慣例（UI 與 API 一致）：**上游＝供應我的（元件／轉撥來源）**，**下游＝用到我的（成品／where-used）**。
物料由上游流向下游；圖的邊也照物料流向畫：`source`＝元件（供應者）、`target`＝組件（消費者）。
（`core/graph.py` 的 `edges_down[n]` 是 n 的元件，也就是這裡的「上游」。）

```
GET /api/scenario/{sid}/network?part=<PartName>&site=<Site,可空>&up=2&down=2
   part 必填；site 空時取該料號 Part 列中第一個廠區。up／down 各 0..6，預設 2。
→ { "root": "TM32-00157@F12", "up": 2, "down": 2,
    "nodes": [ { "node", "part", "site", "type", "family",
                 "level": int,            // 負＝上游（供應端），0＝root，正＝下游（需求端）
                 "onhand": float, "late_days": int, "planned_orders": int,
                 "demand": float, "sched_receipt": float, "planned_receipt": float,   // 基準日起的規劃期總量
                 "projected_min": float,  // 期末結存最低點（負＝缺）
                 "lead_time": float|null, "yield": float|null,
                 "shortage": bool } ],    // late_days>0 或 projected_min<0
    "edges": [ { "source": "<上游 node>", "target": "<下游 node>", "kind": "bom"|"transfer",
                 "qty_per": float|null, "ratio": float|null } ],
    "truncated": bool,                    // 超過 300 節點時截斷
    "ms": float }
```
- 404：料號不存在；節點數上限 300（廣度優先，先近後遠），超過即 `truncated: true`。
- 數量來自 `PlanResult.node_table(node)`（與 §31 同一來源），只累計基準日之後的桶。

工作表 kind `network`：
```
{ "kind": "network", "name": "供應網路",
  "network": { "part": "TM32-00157", "site": "", "up": 2, "down": 2 } }
```

## 42. 工作表 join（kind=table 的擴充）

```
Worksheet(kind=table) 新增：
  "joins": [ { "table": "PartSource",                     // 任一 registry 表（input／control／calculated）
               "on": [ ["PartName","PartName"], ["Site","Site"] ],   // [左欄(主表或前一個 join 的欄), 右欄]
               "columns": ["FixedLeadTime","Yield"],       // 要帶出的右表欄（空＝全部）
               "prefix": "PartSource." } ]                 // 帶出欄名＝prefix+欄名；預設 "<table>."
```
- **左外連接、取第一筆符合的右表列**（右表多筆時只取第一筆，不展開；這點要在編輯器提示）。
- 連接後的欄可出現在 `columns`、`filter.where`、`sort`、`group_by`、`measure`（圖表／KPI 也能用）。
- 連接欄永遠唯讀；可編輯的只有主表的欄（且主表是 input 層、情境非 s0）。

`POST /api/worksheet/run` 擴充（§29 的回應仍相容）：
```
{ "sid", "worksheet", "offset": 0 }                       // 分頁：offset 配 worksheet.limit（1..1000）
→ { "columns": [...], "rows": [...], "total", "offset", "limit", "series", "ms",
    "key": "<主表鍵欄名>",                                // 列的識別鍵（主表的 key）
    "editable_columns": [ ... ] }                          // 主表可改的欄（input 層且 sid≠s0 才非空；否則 []）
```
- `sort.col` 可以是連接欄；`filter.where` 的 `col` 也可以。
- 前端的 `TableSheet` 改為一律打 `/api/worksheet/run`（才有 join、where、分頁三者一致）；`/api/table` 保留給管理後台控制表。

## 43. 樞紐分析（crosstab）

```
Worksheet kind "crosstab"：
{ "kind": "crosstab", "name": "各廠區各月需求", "source": "IndependentDemand", "joins": [...可選...],
  "filter": { "q": "", "where": [] },
  "crosstab": { "rows": ["Site", "PartName"],          // 1..3 個列維度（順序＝階層）
                "cols": ["DueDate:month"],             // 0..1 個欄維度；日期欄可加桶：":year" ":month" ":week"
                "values": [ { "col": "Quantity", "agg": "sum" } ],   // 1..4 個；agg 同 §29 ＋ "distinct"
                "totals": true, "limit": 500 } }       // 列上限（依列鍵排序後截斷）、欄上限 60
```
```
POST /api/worksheet/crosstab   { "sid", "worksheet" }
→ { "rows": ["Site","PartName"],
    "cols": ["2026-10","2026-11", ...],                 // 無欄維度時 = ["（全部）"]
    "values": [ { "col":"Quantity", "agg":"sum", "label":"Quantity 加總" } ],
    "data": [ { "keys": ["F12","SNP-00007"], "cells": { "2026-10": [v...], ... }, "total": [v...] } ],
    "col_totals": { "2026-10": [v...], ... }, "grand_total": [v...],
    "total_rows": int, "truncated": bool, "ms": float }
```
- `cells[col]` 與 `total` 的陣列順序＝`values` 順序；沒有資料的格不出現（前端補「–」）。
- 日期桶：`":month"` → `YYYY-MM`、`":week"` → 該週一 `YYYY-MM-DD`、`":year"` → `YYYY`；非日期欄忽略桶後綴。

## 44. 前端（延伸 §40）

- `SheetEditor` 的 kind：表格／時間分段表／樞紐分析／供應網路。
  - 表格：新增「連接資料表」區塊（＋ 連接：表、對應欄對、帶出欄、前綴；提示「取第一筆符合的列」）；
    欄位／篩選／排序的下拉要把連接欄（`prefix+欄`）一併列入。
  - 樞紐分析：列維度（有序多選）、欄維度（單選＋日期桶）、值（欄＋彙總，可多個）、顯示合計、列上限。
  - 供應網路：料號（可搜尋 `GET /api/table/Part?q=`）、廠區、上游層數、下游層數。
- `TableSheet`：資料來源改 `/api/worksheet/run`（offset／limit／sort／where／joins），可編輯欄＝`editable_columns`。
- `CrosstabSheet`：AG-Grid，列維度欄凍結在左，每個欄鍵一個欄群組、群組內每個值一欄，右側「合計」欄凍結，
  底部釘一列「總計」（`totals` 為 true 時）；數字右對齊、0 顯示「–」；工作表列上的快速篩選與「設定」。
- `NetworkSheet`：`@xyflow/react`（React Flow 12）＋ `@dagrejs/dagre` 由左（上游）到右（下游）排版。
  節點卡片：料號、廠區、類型標章、遲交燈、在手／需求／供給三個小數字；`shortage` 為 true 紅邊；root 加粗藍邊；
  邊上標 `qty_per`（transfer 標「轉撥」）。工作簿裡：工作表列有料號搜尋、廠區、上游／下游層數；點節點＝以它為新 root。
  儀表板磚：緊湊模式（無工具列、fitView、只保留縮放），點節點不換 root。
- 儀表板磚對 `crosstab`、`network` 兩種 kind 分別用緊湊版的 `CrosstabSheet`／`NetworkSheet`。
- 零 CDN 不變：兩個新套件走 npm 打包，版本釘死在 package.json。

## 45. 預設種子（v8 追加；只在 workbooks.json 缺少這些 id 時補）

- 「供需總覽」加兩張：`供應網路`（kind network，part＝基準資料中遲交最嚴重的 TM32 料號、up 2／down 2）、
  `各廠區各月需求`（crosstab：IndependentDemand，rows [Site]，cols [DueDate:month]，values [Quantity sum]）。
- 「主檔維護」加一張：`料號與供應來源`（table：Part join PartSource on [Name,PartName],[Site,Site]——`Part` 的料號欄叫 `Name`，
  columns Name／Site／Type／ProductFamily／SafetyStock／PartSource.FixedLeadTime／PartSource.Yield／PartSource.MinimumQty）。
- 種子 id 用具名的 `ws_network`／`ws_site_month_demand`／`ws_part_source`，不佔 `ws<N>` 序號；既有檔案升級時
  只在「id 不存在、所屬工作簿存在、且沒有同名工作表」才補，磚塊跟著工作表一起補。
- 「規劃總覽」儀表板加兩磚：供應網路 6×3、各廠區各月需求 6×3。


---

# 追加契約 v9 — 持久化（SQLite 事件日誌）與管理後台查詢

> 目標：**重啟不丟**——情境、改動、稽核全部落地；伺服器重啟後自動載回上次的資料集並重放每個情境；
> 管理員能查全部歷史（含已丟棄的情境）、能匯出。合成資料是確定性的（`generate(seed=42)`），
> 所以「重載同一個 preset ＋ 重放事件」就等於還原。

## 46. 持久化層：`data/deltasim.db`（SQLite，WAL；git 忽略）

四張表（`persist.py`，啟動時建表；所有時間 UTC ISO-8601）：
```
loads     (id PK, preset, loaded_at, by)                      -- 每次 /api/load 一筆＝一個「載入世代」
scenarios (id PK, load_id FK, sid, name, owner, parent, description,
           status 'active'|'committed'|'discarded'|'archived',
           created_at, updated_at, committed_at, discarded_at, changes INT, created_by)
events    (id PK, load_id FK, ts, user, sid, kind, payload JSON)   -- 可重放的日誌
audit     (id PK, load_id FK NULL, ts, user, kind, detail, sid NULL)  -- §39 的稽核，改落地
settings  (key PK, value)                                       -- last_load_id、autoload
```
`events.kind` 與 payload：
- `branch`   `{name, owner, parent, description}`（sid 在欄位上；還原時**沿用原 sid**，`Scenario.branch` 需能指定 sid）
- `change`   `{table, key, col, before, after, recomputed}`（單格；/change 與 /changes 的每一筆成功項）
- `demand`   `{customer, product, month, qty, row_id, node}`（/customer-demand 的插入）
- `patch`    `{name?, description?}`
- `commit`   `{cells, rows, touched_nodes}`
- `discard`  `{}`
- 記憶體內的 `SCEN_META`／`CHANGE_LOG`／`AUDIT` 改為**從 DB 讀寫**（可保留快取，但 DB 是事實來源）。
- 失敗的改動（400、引擎還原）**不寫 events**（只寫 audit 的 change 統計）。

### 載入世代與還原
- `POST /api/load {"preset", "restore": bool|null}`：
  - `restore` 省略 → 「preset 等於上一代的 preset」時視為 true。
  - `restore=true`（且 preset 相同）：重載資料，**不開新世代**，依 `events.ts` 順序重放上一代的事件
    （branch→change／demand→patch→commit；`discard` 的情境不重建、其 events 跳過），重放時不再寫 events／audit，
    只寫一筆 audit `kind:"restore"`（detail：還原 N 個情境、M 筆事件、耗時）。
  - `restore=false` 或 preset 不同：開新世代；上一代仍 active／committed 的 scenarios 標成 `archived`。
  - 回應多 `"restored": {"scenarios": int, "events": int, "ms": float} | null`。
- **啟動自動載回**：環境變數 `DELTASIM_AUTOLOAD`（預設 `1`）為 1 時，啟動即載入 `settings.last_load_id` 的 preset 並 restore；
  測試環境設 `0`（conftest／tests 自行設定），`pytest` 不得觸發。
- 還原的保真度：重放用與線上同一條 `_apply_one` 路徑；重放完成後每個情境的 `changes` 與 DB 一致。

## 47. 管理後台查詢端點（admin）

```
GET /api/admin/audit?limit=100&offset=0&user=&kind=&sid=&q=&since=&until=&load=current|all&format=json|csv
→ {"events": [ {id, ts, user, kind, detail, sid, load_id} ], "total": int}      // 新→舊；csv 時回 text/csv 附檔
GET /api/admin/changes?limit=100&offset=0&user=&sid=&table=&key=&col=&q=&since=&until=&load=current|all&format=json|csv
→ {"changes": [ {id, ts, user, sid, scenario, scenario_status, kind:"change"|"demand", table, key, col, before, after, recomputed, load_id} ], "total": int}
GET /api/admin/scenarios?status=all|active|committed|discarded|archived&load=current|all
→ {"scenarios": [ {id, load_id, preset, sid, name, owner, parent, description, status, created_at, updated_at,
                   committed_at, discarded_at, changes, in_memory: bool} ]}
GET /api/admin/persistence
→ {"path", "size_bytes", "journal_mode", "counts": {"loads","scenarios","events","audit"},
   "last_load": {id, preset, loaded_at, by} | null, "autoload": bool, "db_ok": bool}
```
- `since`／`until` 為 ISO 日期或日期時間（UTC）；`q` 對 detail／key／col／before／after 做子字串比對。
- `limit` 上限 1000；csv 匯出不分頁（上限 50,000 列）、UTF-8 with BOM（Excel 直接開中文不亂碼）。
- 既有 `GET /api/scenario/{sid}/changes`、`GET /api/admin/audit`（舊參數）形狀不變，改從 DB 取。
- `/api/admin/engine` 多 `"persistence": <同 /api/admin/persistence>`。

## 48. 前端（管理後台）

- **引擎**：新增「持久化」卡片（檔案、大小、四個計數、上次載入、自動載回）。
- **資料集**：載入對話框多「還原現有情境」勾選（preset 相同時預設勾；說明：勾＝重載後把上一代的情境與改動重放回來；
  不勾＝開新世代，舊情境封存但歷史仍可查）。載入結果顯示還原了幾個情境。
- **稽核**：篩選列（時間範圍、使用者、類別、情境、關鍵字）、伺服器分頁、「匯出 CSV」。
- **變更歷史**（新頁籤 `/admin/changes`）：全部情境（含已丟棄／封存）的每一格改動；篩選（時間、使用者、情境、資料表、鍵／欄位、關鍵字）、
  分頁、匯出 CSV；列顯示情境名稱與狀態標章。
- **情境總覽**：狀態篩選（全部／進行中／已提交／已丟棄／已封存）與「本次載入／全部世代」；不在記憶體的列灰字並標「已不在記憶體」。
- 使用者端不變；差別是重啟後情境還在。


---

# 追加契約 v10 — 進階 join（取代 §42 的單一語意）與 BOM 檢視

> 使用者實際試 join 的結果：API 有算對，但畫面上連接欄排在 13 個主表欄之後、預設把右表 17 欄全帶（含重複的 id／PartName／Site），
> 看起來像「沒反應」。v10 把 join 做成看得見、有預覽、有統計、有一對多與彙總語意；另外加一個單純看 BOM 的檢視。

## 49. 進階 join

```
Join {
  "table": "PartSource",
  "on": [ ["Name","PartName"], ["Site","Site"] ],
  "type": "left" | "inner",                 // 預設 left；inner＝沒對應的主表列剔除
  "mode": "first" | "expand" | "aggregate", // 預設 first
  "order": { "col": "Priority", "desc": false } | null,   // mode=first 時「第一筆」怎麼選（預設右表原順序）
  "columns": [ ... ],                       // 帶出欄；省略或空＝右表全部欄 **扣掉** 對應欄與 id
  "aggregates": [ { "col": "MinimumQty", "agg": "sum"|"count"|"avg"|"max"|"min"|"distinct"|"first", "as": "sum_min" } ],  // mode=aggregate
  "prefix": "PartSource."                   // 預設 "<table>."
}
```
- `first`：每個主表列一列，帶出第一筆符合的右表列（`order` 指定時先排序）。
- `expand`：一對多展開——主表列 × 右表 N 筆；沒對應時 type=left 留一列（右欄空）、inner 剔除。
  展開後列的識別鍵為 `主鍵|右表 id`，整張工作表 **唯讀**（`editable_columns: []`）。
- `aggregate`：每個主表列一列，每個 aggregates 產生一欄 `prefix + (as 或 "<agg>_<col>")`；`count` 可不給 col。
- 多個 join 依序套用；後面的 join 可用前面 join 帶出的欄當左欄。連接值以字串比對（`1.0` 等於 `"1"`）。
- 驗證錯誤一律 400 中文：`「PartSource」沒有欄位 X`、`對應欄「Name」不在主表或前面的連接欄裡`、`mode=aggregate 至少要一個 aggregates`。

`POST /api/worksheet/run` 回應新增：
```
"joins": [ { "table", "mode", "type", "prefix", "matched": int, "unmatched": int, "rows_out": int } ],  // 以整個篩選後集合計
"column_groups": [ { "name": "Part", "label": "料號主檔", "columns": [...] },
                   { "name": "PartSource", "label": "供應來源", "columns": [...] } ]
```
`GET /api/join/suggest?left=<表或 "ws:" + 主表+前面 join 的欄名清單>&right=<表>`：
```
GET /api/join/suggest?right=PartSource&left_cols=id,Name,Site,Type,...
→ { "pairs": [ ["Name","PartName"], ["Site","Site"] ], "reason": "依欄名對應" }
```
規則（依序）：同名欄（排除 id／Type／Description 這類泛用欄）；`Name`↔`PartName`／`PartName`↔`Name`；`<X>Name`↔`Name`；
`Site`↔`Site`／`AssemblySiteValue`／`ComponentSiteValue`／`TransferPartSite`；`AssemblyName`／`ComponentName`↔`Name`／`PartName`。

## 50. BOM 檢視（kind `bom`）

```
GET /api/scenario/{sid}/bom?part=&site=&direction=down|up&levels=8&as_of=<YYYY-MM-DD, 預設今天>&include_expired=true
→ { "root": { "node", "part", "site", "type", "family" }, "direction", "levels", "as_of",
    "rows": [ { "id": "r12", "parent_id": "r3"|null, "level": int,
                "node", "part", "site", "type", "family",
                "qty_per", "scrap", "bom_type", "option_ratio", "alternate",
                "effective_in", "effective_out", "effective": bool,       // as_of 落在區間內（null＝不限）
                "cum_qty": float,                                        // root 一單位的累計用量：Π qty_per×(1+scrap)／yield(該邊的組件端，與引擎展開一致)，Planning 另乘 ratio/100
                "lead_time", "yield", "onhand", "late_days", "shortage": bool,
                "children": int } ],                                     // 深度優先、含 parent_id，前端可組樹
    "total": int, "truncated": bool, "ms": float }
```
- `down`＝展開元件（AssemblyName=root → ComponentName…）；`up`＝反查用途（ComponentName=root → AssemblyName…），
  此時 `qty_per` 是 root 在該父件裡的用量，`cum_qty` 同樣沿路相乘。
- 同一料號在不同分支重複出現各算一列；環路切斷（標 `cycle: true`）；上限 2,000 列。
- `include_expired=false` 時排除 as_of 不在生效區間的列。

工作表 kind `bom`：`{ "bom": { "part": "", "site": "", "direction": "down", "levels": 8, "include_expired": true } }`。

## 51. 前端

- **Join 編輯器 v2**（SheetEditor 的連接區塊）：
  - 選了右表就打 `/api/join/suggest` 自動填對應欄（可改），顯示「已依欄名建議：Name＝PartName、Site＝Site」。
  - 帶出欄預設＝右表非對應欄、非 id（照後端預設；顯示實際會帶出的欄名清單）。
  - 連接方式（left／inner）、模式（first／expand／aggregate）、first 的排序欄、aggregate 的彙總列表。
  - **預覽卡**：設定一有變動（去抖 500 ms）就以 `limit: 5` 跑 `/api/worksheet/run`，顯示
    「主表 2,604 列 · 對應 2,604（100%）· 輸出 2,604 列」與 5 列預覽（連接欄有底色）；錯誤以紅字顯示。
- **TableSheet**：用 `column_groups` 做表頭群組（主表名 ＋ 每個連接表名，連接群組表頭有底色）；
  連接欄緊接在主表欄之後（照 run 回的順序）；工作表列顯示每個 join 的統計「＋供應來源（first）2,604／2,604」；
  expand 模式顯示「一對多展開：唯讀」。
- **BomSheet**（kind bom）：antd Table 樹狀（expandable，預設展開兩層），欄：料號／廠區／類型／用量／累計用量／
  損耗／良率／BOM 類型／Option 比例／替代／生效起訖／前置時間／在手／遲交燈；失效列灰字；工作表列：料號搜尋、廠區、
  方向（展開元件／反查用途）、層數、「含失效」開關、快速搜尋、「設定」；點料號可「以此為中心」；儀表板緊湊模式。
- 種子：「主檔維護」加一張 `BOM 檢視`（bom，part 同 ws_network）；既有 `料號與供應來源` 改用明確的 `columns` 與 `order: {Priority}`。


---

# 追加契約 v11 — 國際化：英文為預設語言，繁中可切換

> 使用者要求：所有頁面預設英文、不出現中文。做法：前端全部字串進字典（en 為預設、zh-TW 保留可切換），
> 後端送到使用者眼前的文字（錯誤訊息、標籤、種子名稱、稽核摘要）依 `Accept-Language` 回 en／zh，預設 en。

## 52. 前端 i18n

- 套件：`i18next` ＋ `react-i18next`（npm 打包，零 CDN）。`web/src/i18n/index.ts` 初始化：
  `lng` 來自 `localStorage["ds.lang"]`，預設 `"en"`；`fallbackLng: "en"`；`escapeValue: false`。
- 字典依區域分檔，**各自只動自己的檔**：
  ```
  web/src/i18n/en/common.ts     web/src/i18n/zh/common.ts     ← 主導者：shell、components、auth、Login、scenario、client
  web/src/i18n/en/pages.ts      web/src/i18n/zh/pages.ts      ← Agent B：Home、scenarios/*、admin/*
  web/src/i18n/en/workbooks.ts  web/src/i18n/zh/workbooks.ts  ← Agent C：workbooks/*、dashboards/*
  ```
  namespace 名＝檔名（`common`／`pages`／`workbooks`）。元件用 `const { t } = useTranslation("pages")`，
  key 用點分層（`home.greeting.morning`、`admin.tabs.engine`），插值 `{{name}}`，複數用 i18next 的 `_one`／`_other`。
- **規則**：JSX 與訊息裡不留任何中文字面值；`message.success(...)`、`Modal.confirm` 文案、placeholder、tooltip、
  aria-label、表頭、空狀態、按鈕全部走 `t()`。數字用 `Intl.NumberFormat(lang === "zh" ? "zh-TW" : "en-US")`，
  日期時間用同一 locale（`fmtTime` 改讀語言）。AntD `ConfigProvider locale` 依語言切 `enUS`／`zhTW`。
- 語言切換：頭像選單裡「Language: English／繁體中文」，切換寫 `ds.lang` 並 `i18n.changeLanguage`，不需重新整理；
  `api/client.ts` 每個請求帶 `Accept-Language: en` 或 `zh-TW`。
- 後端回的 **label 物件**一律形如 `{ "en": "...", "zh": "..." }`（見 §53）；前端用 `pickLabel(obj)` 取目前語言。
- `index.html` 的 `<title>`＝`DeltaSim Supply Planning`，`lang="en"`。
- PoC 靜態頁（/overview、/scenarios…）屬管理員診斷頁，保持原樣，不在本次範圍；診斷頁籤要標示「Legacy diagnostic pages (Chinese)」。

## 53. 後端 i18n

- `i18n.py`：`MSG = { "key": {"en": "...", "zh": "..."} }` 與 `msg(request, key, **kw)`；語言取自 `Accept-Language`
  （含 `zh` → zh，否則 en）。**所有** `HTTPException(detail=...)`、`message.*` 類回應、`failed[].error`、
  `restored`／audit 的 `detail` 都改走 `msg()`；audit 的 `detail` 存英文（DB 裡的歷史列維持原樣）。
- 標籤改雙語物件：`GET /api/tables` 的 `zh` 保留、新增 `label: {en, zh}` 與 `desc: {en, zh}`、`layers[*].label/desc`；
  `/api/worksheet/run` 的 `column_groups[].label` → `{en, zh}`；`/api/worksheet/crosstab` 的 `values[].label` → `{en, zh}`；
  `GET /api/scenario/{sid}/network`／`/bom` 不含中文；`/api/admin/engine` 的任何中文說明改英文或雙語。
- `data/registry.py`：每張表與層加 `en` 名稱與說明（`Part`→`Parts`、`PartSource`→`Part Sources`、
  `BillOfMaterial`→`Bill of Materials`、`IndependentDemand`→`Independent Demand (Orders)`、`ForecastDetail`→`Forecast Detail`、
  `ScheduledReceipt`→`Scheduled Receipts`、`OnHand`→`On Hand`、`ProductToEDPart`→`Product to ED Part`、`Site`→`Sites`、
  `Calendar`→`Calendars`、`Customer`→`Customers`、`PartType`→`Part Types`、`DemandType`→`Demand Types`、`BOMType`→`BOM Types`、
  `PlannedOrder`→`Planned Orders`、`NodePlan`→`Node Plan`、`CASD`→`CASD Ceiling`、`Shortage`→`Shortages`、`DependentDemand`→`Dependent Demand`）。
- **種子改英文**：workbooks `Supply & Demand Overview`／`Master Data`／`Demand Conversion`、dashboard `Planning Overview`；
  worksheets `Time-Phased Plan`、`Independent Demand`、`Planned Orders`、`Shortages`、`Parts`、`Part Sources`、
  `Bill of Materials`、`On Hand`、`Scheduled Receipts`、`Forecast Detail`、`CASD Ceiling`、`Product Map`、
  `Late Orders`、`Late Nodes`、`Short Nodes`、`Over-Ceiling Qty`、`Late Nodes by Site`、`Worst Lateness`、`Over-Ceiling by Month`、
  `Supply Network`、`Demand by Site and Month`、`Parts with Sources`、`BOM Viewer`；描述同樣英文。
  既有 `data/workbooks.json` 的 **system 種子**（owner＝system 且名稱仍是原中文）在啟動升級時改成英文名稱／描述；使用者自己的物件不動。
- 基準情境名稱 `Enterprise Data` 不變；`description` 種子改英文。使用者帳號的 `name`（管理員／規劃人員）改為 `Administrator`／`Planner`
  （只在 users.json 由系統種入且仍是原中文時改）。
- 測試：既有斷言中文訊息的測試改成斷言 key 對應的英文（或用 `Accept-Language: zh-TW` 斷言中文，各挑一處驗證雙語）。


---

# 追加契約 v12 — 公司流程第一步：Demand Conversion（AM）與 Balance Check／CASD（BUOD）

> 依 TSMC Data Spec v1.17 與團隊筆記設計；正式資料長相下週一才有，所以凡是不確定的規則都做成**設定**（control 表或 policy），
> 並在報告裡列成問題。分支：`feature/demand-conversion`。語言照 §52／§53（英文預設）。

## 54. 詞彙與階層（照 spec）

- **SNP**＝planning 最小單位（`Part.Type=T_MPS`，MRP 真正展開的料）；多個 SNP 群組成 **JDP**（`T_Config`，需求載體殼）；
  JDP 再收斂成 **CASDP**（`T_Config`，供需維護的層級）。對應表 `SNPtoJDPtoCASDP`（TM6／SNP／JDP／CASDP）。
- **Customer Product**（CPN）＝客戶看得到的料號；`ProductToEDPart` 在本系統扮演 CPN→JDP 的對應（spec 是 `Part.ReferencePart`）。
- **TM6**＝六碼代表號（同 TM6 共用一個 GrossDiePerWafer）。
- **前段（WF 段）**＝`Part.StageSegmentL1 == "WF"` 的料；對後段而言前段需求就是供給（`ScheduledReceipt.Type` 以 `FE` 開頭：FECASD／FEJD／FERHJD／FENonBookedCASD）。
- **需求站點**：客戶需求與 CASD 掛在 `DummyDC`（synthetic 用 `DummyDC`）；本系統仍沿用既有 Site 表，增加一列 `DummyDC`。

## 55. 新增／擴充的資料表（input 層，除非另註）

```
CustomerDemand        id, CustomerId, CustomerSite, Product, Category(JD|RHJD|BASECASD|CD), Month(YYYY-MM),
                      InputUoM(EA|WF|MEA), Quantity, Version(yyyymmdd), Status(New|Converted|Published), ReceivedAt
SNPtoJDPtoCASDP       id, TM6, SNP, JDP, CASDP
YieldValue            id, PartName, Site, YieldItem(SortM|AS_Test|CP_Test|FT_Test|Line|OUE), EffectiveDate, YieldValue(0..1)
DemandAllocation      id, CustomerDemandId, CustomerId, Product, JDP, CASDP, SNP, TM6, Month,
                      RequestedQty(EA), RequestedWafers, AllocatedQty(EA), AllocatedWafers, AllocMonth, Note, Status(Draft|Published), UpdatedBy
                      ← 由轉換產生、AM 可改 AllocatedQty／AllocMonth／Note（whatif 欄只有這三個）
ForecastCategory      (control) id=Category, role(demand|ceiling|ignore), consumes(Y|N), zh/en desc
                      種子：JD_Current=demand、RHJD_Current=demand、BASECASD_Current=ceiling、CD_Current=demand、JD_Original=ignore
ConversionPolicy      (control，單列 id="default") rounding(Up|Down|Nearest)=Up, use_yield(Y|N)=Y,
                      yield_items="AS_Test,SortM", gdpw_field(GrossDiePerWafer|AdjustedGrossDiePerWafer)=AdjustedGrossDiePerWafer,
                      split_rule(PlanningBOM|Equal)=PlanningBOM, publish_category=JD_Current, publish_site=DummyDC,
                      month_anchor(first|28th)=first
```
- `Part` 加欄 `ReferencePart`（CPN→JDP；synthetic 可空）、`Users.role` 擴充為 `admin|planner|am|buod|ppd`
  （am／buod／ppd 對情境／工作簿的權限＝planner，另多各自的工作區）。種子帳號 `am/am123`、`buod/buod123`（name "Account Manager"／"BUOD Planner"）。
- `ScheduledReceipt.Type` 在 synthetic 補 `FECASD`／`WIP`／`Incoming` 三種（既有列視為 Incoming）；`OnHand.Type` 補 `Nettable`。
- synthetic：CustomerDemand 依 Customer × CPN(=ProductToEDPart.Product) × 未來 6 個月產生（EA），Version=今天；SNPtoJDPtoCASDP 從現有
  CASDP→(Planning BOM)→SNP 關係反推；YieldValue 給每個 SNP end part SortM 0.93–0.99、AS_Test 0.90–0.98；WF 段：把每個 SNP 鏈最上游的
  Buy 料標成 `StageSegmentL1="WF"`、`UnitOfMeasure="WF"`、給 GDPW（同 TM6 同值 300–800）；FECASD 收料掛在這些 WF 料。

## 56. Demand Conversion（AM）

### 56.1 轉換演算（`engine/conversion.py`，純函式，可測）
對每筆 `CustomerDemand`（Status≠Published 或強制重算）：
1. **CPN→JDP**：`ProductToEDPart.Product == Product` → `EDPartName`（＝JDP）；找不到 → 該列 `error="no JDP mapping"`。
2. **JDP→CASDP／SNP**：`SNPtoJDPtoCASDP` 取該 JDP 的 SNP 清單與 CASDP；**比例**＝JDP→SNP 的 Planning BOM `OptionRatio`（sum 100），沒有 BOM 時依
   `ConversionPolicy.split_rule`（Equal＝平均）。
3. **單位換算**：客戶單位 `EA`（die）→ 每個 SNP 的 `RequestedQty = Quantity × ratio/100`（EA）；
   `wafers = RequestedQty ÷ (GDPW(TM6 of SNP) × Π yield(yield_items, 以 Month 生效的 YieldValue))`，依 `rounding` 取整；
   `InputUoM=WF` 則反向（EA = WF × GDPW × yield）；`MEA` ×1e6。GDPW 取 `gdpw_field`；缺 GDPW → wafers=null、`warning`。
4. 產出 `DemandAllocation` 列（key＝CustomerDemandId＋SNP）：`AllocatedQty` 預設＝RequestedQty、`AllocMonth`＝Month；
   **重算時保留 AM 已改過的 AllocatedQty／AllocMonth／Note**（以 key 對回，記 `UpdatedBy` 非空者）。
5. 回傳 `{rows, warnings:[{id, text}], stats:{demands, allocations, wafers_total}}`。

### 56.2 API
```
POST /api/scenario/{sid}/demand/convert   {"version"?: str, "force": false}
→ {"converted": int, "allocations": int, "kept_edits": int, "warnings": [...], "ms"}        // 寫入 DemandAllocation（input 表）、CustomerDemand.Status=Converted；記 change 事件（table DemandAllocation）
GET  /api/scenario/{sid}/demand/summary?version=&customer=&product=&month=
→ {"rows": [ {customer, product, jdp, casdp, month, requested, allocated, cut_pct, shifted, wafers_req, wafers_alloc, published: bool} ],
   "totals": {requested, allocated, cut_pct, wafers_req, wafers_alloc, customers, products}, "unmapped": [...] }
POST /api/scenario/{sid}/demand/publish   {"version"?: str}
→ {"published": int, "forecast_rows": int, "recomputed": int, "ms"}
   規則：把 DemandAllocation（Status=Draft）彙總成 ForecastDetail 列：Category=policy.publish_category、PartName=JDP、PartSite=policy.publish_site、
   CustomerId、Date=AllocMonth 的 month_anchor、InputUoM=EA、Quantity=Σ AllocatedQty、UoMQuantity=Σ AllocatedWafers；
   同 (Category, CustomerId, PartName, PartSite, Date) 的舊列先刪再寫；AllocMonth 落在過去→400；
   之後 invalidate 受影響節點並 recompute；DemandAllocation.Status=Published、CustomerDemand.Status=Published；change 事件＋audit。
```
- 既有 `engine/demand.py` 的天花板來源改為「`ForecastDetail` 中 Category 在 `ForecastCategory.role=ceiling`」；`role=demand` 的列進需求（獨立需求化：
  在 mrp 索引裡視同 IndependentDemand 事件，DueDate＝Date），`ignore` 不進引擎。查不到 Category 的列維持舊行為（全部當天花板）——相容規則。

### 56.4 CD → JD 轉換規則（v20-db.4，2026-10-21；`engine/cdjd.py`）
Maestro sandbox 的 `90 Non-C651 Calculator and Converter` 在 §56.1 之上做的業務規則，全部做成 `ConversionPolicy` 開關，預設 Off（§56.1 結果不變）。
轉換時依序套在 DemandAllocation 列上（AM 改過的列 UpdatedBy 非空者，規則 2、4 不動）：

| # | 開關 | 規則 | Maestro 工作表 |
|---|---|---|---|
| 1 | `CustomerFilter = InOnly` | `Customer.InOut == "Out"` 的客戶整筆不轉換，warning `customer_out` | `0.4 LKP:Customer` |
| 2 | `LeadShiftRule = FixedLT` | `AllocMonth` = （Month 的 1 日 − JDP 的 PartSource 最長 FixedLeadTime 天）所在月；Note `lead_shift -Nd` | `0.5 ForecastDetail_CD to JD`（Date = Original Date − FixedLT） |
| 3 | `TailExtendRule = LastMonth`（`TailExtendMonths` N）／`SNPLeadTime`（N = ceil(max(SNP, JDP) FixedLeadTime ÷ 30)） | 每個 (客戶, SNP, JDP) 最後一個月的列往後複製到還沒有分配的 N 個月；id `<原 id>|+k`，Note `tail_extend +k` | `Push MaxJD to Absent Months`、`Push MaxJD as per SNP MaxLT` |
| 4 | `ActualizeRule = Cutoff`（`ActualizeCutoff`，空白＝今天） | 月底早於截止日的月份：同 (SNP, 月) 的 AllocatedQty 依原比例縮放成該 SNP 該月的 IndependentDemand 總量（沒有訂單 → 0）；RequestedQty 不動；Note `actualized a -> b` | `JDCurrent Actualization`（FD Quantity → ID Quantity） |

發布時（§56.2 之後、寫 ForecastDetail 之前）：

| # | 開關 | 規則 | Maestro 工作表 |
|---|---|---|---|
| 5 | `DaySplitRule = Daily` | 每月一列拆成當月每天一列：Quantity 平均（最後一天吸收餘數）、UoMQuantity 整數平均；id `-D<dd>`、Date 當天 | `0.9 FD: Date Split` … `0.12 CMP:DailyWFSplit` |
| 6 | `RhjdCategory`（非空） | 同一批列再寫一份到該類別（id 前綴換類別）；該類別要在 `ForecastCategory` 有列（種子 `RHJD_Current` 是 demand 角色），由 ProductGroup.forecast_categories 決定哪個類別進規劃，避免重複計算 | `JD to RHJD` |

沒有對應物（已有等價機制）：Simulate Delta（情境 overlay）、Archive CD & JD（`loads`／`events`／`plan_run`）、Changelog（`events`／`audit`）、CD_Wrong 清理（轉換錯誤列表 `errors`）。
`convert` 的回傳多 `stats.rules = {customer_out, lead_shifted, tail_rows, actualized}`；`publish` 的回傳多 `expand = {day_rows, rhjd_rows}`。
測試 `tests/test_cdjd.py`。研讀紀錄 `docs/MAESTRO-CD-TO-JD.md`。

### 56.3 前端 `/demand`（AM 工作區；nav「Demand」，角色 am／planner／admin 可見）
- 頁首：Demand Conversion；KPI：Requested／Allocated／Cut %／Wafers；動作：**Convert**（跑 56.2 convert）、**Publish to plan**、Refresh。
- 頁籤 **Inbox**：CustomerDemand 表（客戶、產品、類別、月份、單位、數量、版本、狀態）；**Allocation**：DemandAllocation AG-Grid，
  可編輯 AllocatedQty／AllocMonth／Note（走既有待套用＋Simulate 機制：pending → `/changes` 批次），Requested 與 Allocated 差異上色、
  cut% 欄、`AllocMonth≠Month` 顯示 shifted 標章；**Summary**：customer × product × month 的 requested／allocated／cut％（crosstab 視圖）。
- 只有分支情境可改（基準資料唯讀，與其他表一致）。

## 57. Balance Check／CASD（BUOD）

### 57.1 API
```
GET /api/scenario/{sid}/balance?level=CASDP|JDP|SNP&months=12&from=YYYY-MM&q=&only_short=false
→ {"level", "months": ["2026-10", ...],
   "rows": [ { "node", "part", "site", "type", "tm6", "stage", "fe": bool,
               "cells": { "2026-10": { "demand": float, "orders": float, "forecast": float,
                                       "supply": float, "onhand": float, "sr": float, "fe_supply": float, "wip": float, "planned": float,
                                       "balance": float,        // 累計供給 − 累計需求（含期初在手）
                                       "casd": float|null,      // 目前天花板（role=ceiling 的 ForecastDetail）
                                       "short": bool } },
               "shortage_total": float, "late_days": int } ],
   "totals": { per month: demand/supply/balance/short_nodes }, "ms" }
   來源：需求＝role=demand 的 ForecastDetail ＋ IndependentDemand（以 DueDate 月）；供給＝OnHand（Nettable）期初、ScheduledReceipt 依 Type
   分組（FE*＝fe_supply、WIP＝wip、其餘＝sr）、MRP 計畫收料＝planned；level=CASDP／JDP 時把其下 SNP 的量依 SNPtoJDPtoCASDP 彙總。
POST /api/scenario/{sid}/balance/casd   {"rows": [ {"node": "CASDP-…@DummyDC", "month": "2026-11", "qty": 1234} ], "category": "BASECASD_Current"}
→ {"written": int, "recomputed": int, "ms"}
   把 CASD（天花板）寫成 ForecastDetail（Category=BASECASD_Current、PartName=node 的 part、PartSite=site、Date=month 首日、Quantity=qty），
   **同 (node, month) 的所有 ceiling-role 列（不分 Category：種子的 CASD、先前的 BASECASD_Current）一律取代**；role=demand 的列不動；
   recompute；change 事件＋audit。理由：引擎把 ceiling 各 Category 加總當該月天花板，若只換同 Category，使用者打 123,456 會看到
   「種子 + 123,456」。（待確認：真實資料裡 BASECASD／CASD 多個 Category 並存時的優先規則。）
```
### 57.2 前端 `/balance`（BUOD 工作區；nav「Balance」，角色 buod／planner／admin）
- 工具列：Level（CASDP／JDP／SNP）、月數、起始月、只看缺料、搜尋、Measure 切換（Demand／Supply／Balance／CASD／Shortage）。
- 網格：列＝節點、欄＝月份，格子顯示選定量值；Balance<0 紅底、`fe` 列標 "FE" 標章（前段：需求＝供給）；點格子展開該節點該月的明細
  （orders／forecast／onhand／sr／fe_supply／wip／planned）。
- **CASD 列可編輯**：Measure=CASD 時格子可改（待套用→「Publish CASD」一次寫入 57.1）；預設值＝目前天花板，沒有則＝min(demand, supply)（顯示為建議值、灰字）。
- KPI：Short nodes、Shortage total、Coverage %（supply/demand）。
- 工作表 kind `balance`（`{"balance": {"level","months","measure","only_short"}}`）可放工作簿與儀表板（緊湊版）。


### 57.3 真實資料上的供需平衡（v19.9，2026-10-20）

使用者 2026-10-20：「為什麼都沒資料」→ 不是沒資料，是每格 Balance 都是 0：sample0723 所有 PartSource 前置為 0、無產能限制，
引擎每筆需求都立刻以計畫單補滿，供給恆等於需求。三個修正：

1. `orders` 欄：改計該料號**所有廠區節點**的 IndependentDemand（真實匯出把訂單掛在 DummyDC 的 Transfer 列，平衡列卻取工廠的 Make 列），
   `demand` 不變（仍是引擎事件）。
2. 量值新增 `both`（需求／供給，**預設**）：每個節點展成四列 需求／供給／計畫單／結餘，左側欄位只印在第一列，合計列也四列；
   結餘列粗體、負值紅底；計畫單列斜體灰字。工作表 `balance.measure` 多一個值 `both`。
3. `data/control.sample0723.json`：三個群組（default／TSMC Made／Non-TSMC Made）`planned_count = N`，計畫單仍回報但不算供給，
   Balance ＝ 在手 ＋ 在途 − 需求。在 0723 上 SNP 層供給全為 0（在手與在途只落在 wafer 層與 BE／FE 收料），缺口 ＝ 需求，這是資料的實況。

## 58. 角色與導覽
- `role` 增加 `am`／`buod`／`ppd`；`/api/me`、使用者管理頁的角色下拉含三者；`require_owner` 等規則對這三種與 planner 相同。
- **擁有權訊息**：非擁有者（非 admin）對別人的情境做任何寫入（change／changes／commit／discard／patch／demand convert／publish／balance casd）
  → 403 `auth.owner_required`（"Only the scenario owner or an administrator can change this scenario; branch your own copy"）；
  改別人的工作簿／工作表 → 403 `auth.object_owner_required`。不再回 `auth.admin_required`（那句只留給真正的 admin-only 端點）。
- 前端 `useScenario()` 多 `canEdit: boolean` 與 `lockedBy: string`（別人的情境時＝擁有者帳號）：TableSheet／BalanceSheet 的格子唯讀並顯示
  「This scenario belongs to {owner}… Branch」提示、SimulateBar 的 Simulate 停用（tooltip 同句）並出現 Branch、Demand 頁的 Convert／Publish 停用；
  Balance 頁標題列出現 Branch。分支（BranchModal）以目前情境為母情境，建立後自動切換，所以 BUOD 對 AM 的情境按 Branch 就得到自己可寫的副本。
- 導覽：Home／Scenarios／Workbooks／Dashboards／**Demand**（am、planner、admin）／**Balance**（buod、planner、admin）／Admin。
- 字典：新 namespace `planning`（`web/src/i18n/{en,zh}/planning.ts`），由做這兩頁的 agent 擁有。

## 59. 預設種子
- 工作簿 `Demand Conversion`（sheets：Customer Demand／Allocation／Allocation by Month(crosstab customer×month allocated)）、
  工作簿 `Balance Check`（sheets：Balance (kind balance, CASDP, 12 months)／Forecast Detail／Scheduled Receipts）、
  儀表板 `Planning Overview` 加磚 `Balance (CASDP)` 12×3。

## 60. Product Group balance profiles（v13）
使用者的公司依製程把產品分群（CoWoS-S、CoWoS-L、SoIC、MI450、SAGGITA、SOTRA…），每群的 balance check 口徑不同
（有的不看訂單、有的訂單與材料都看、有的不看前段）。v13 把「哪些需求／供給元素要算」做成**每群一列的控制表**，
引擎與 Balance 端點都依節點所屬群組讀設定。**預設列與種子一律重現 v12 行為**（既有 334 個測試零修改通過）。

### 60.1 群組鍵與歸屬
- 群組鍵＝`Part.ProductGroup1`（spec 的 MaterialCategory1；synth 以前拿它放 Type，改掉）。
- `engine.mrp.Index.group_of(node)`：(1) `Part.ProductGroup1` 若是控制表裡存在的群組 id → 用它；
  (2) 否則沿 `SNPtoJDPtoCASDP`：SNP→其 JDP→其 CASDP，取第一個有群組的；(3) 否則 where-used（BOM 的 AssemblyName@AssemblySiteValue）
  往上最多 6 層取第一個有群組的；(4) 都沒有 → `"default"`。(1) 每次直接讀 Part（不快取，what-if 改 ProductGroup1 立即生效），
  (2) 的 SNP→JDP→CASDP 名稱對應在 `_attach_light` 建（**light epoch**：`SNPtoJDPtoCASDP` 是 PLANNING_TABLE，只 bump fepoch）；
  (3) 的 where-used 在 `build_index` 建（structural epoch）。
- synth：六個群組名 `CoWoS-S, CoWoS-L, SoIC, MI450, SAGGITA, SOTRA`；每個 CASDP 產品依 rng 指派一群，JDP／SNP／TM32 晶圓
  沿鏈繼承寫進 `Part.ProductGroup1`；RAW 原料留空（歸 default）。`data/synth.py` 的 `ProductGroup1` 不再＝Type。

### 60.2 控制表 `ProductGroup`（CONTROL_SCHEMA 第六張；`core.scenario.CONTROL_TABLES` 要加進去）
欄位（key＝id＝value＝群組名；一定有一列 `default`，不可刪）：
```
id, value, description,
orders_count        Y|N   實單（IndependentDemand）計入需求（N＝整個丟掉，不消耗天花板也不加總）   預設 Y
orders_consume      Y|N   實單沖銷天花板；N＝不論 DemandType.consumes_ceiling，一律當 plain 加在天花板之上   預設 Y
forecast_categories text  逗號清單；非空時只有清單內且 ForecastCategory.role=demand 的類別算需求，其餘當 ignore   預設 ""
ceiling_categories  text  逗號清單；非空時只有清單內且 role=ceiling 的類別算天花板，其餘當 ignore              預設 ""
onhand_types        text  逗號清單；非空時 OnHand 只加 Type 在清單內的列                                        預設 ""
fe_types            text  逗號清單；非空時 Type 以 FE 開頭的 ScheduledReceipt 只算清單內的（擇一版本，避免 FECASD／FEJD／FENonBookedCASD 重複）預設 ""
wip_types           text  逗號清單；Balance 分桶到 wip 的 ScheduledReceipt.Type；**欄位缺＝"WIP"，欄位存在但空白＝不分桶到 wip** 預設 "WIP"
sr_ignore_types     text  逗號清單；這些 Type 的 ScheduledReceipt 完全不算（引擎與 Balance 都不算）              預設 ""
planned_count       Y|N   Balance 的 supply 是否含 MRP 計畫收料（N＝只看實際供給；引擎照常規劃，只影響 Balance 顯示與 short）預設 Y
horizon_months      int   該群 Balance 預設看幾個月                                                               預設 12
```
ENUMS：orders_count／orders_consume／planned_count ∈ {Y, N}。清單欄位比對不分大小寫、去空白。
種子（`seed_control`）：`default` 一列＋資料裡出現的每個 `Part.ProductGroup1` 各一列，**值全部等於 default**（行為不變）；
`description` 寫 "Example group; decide per group"。`data/control.json` 存檔／還原走既有 `CONTROL_SCHEMA` 迴圈即可。
`GOVERNS["ProductGroup"] = [("Part", "ProductGroup1")]`。

### 60.3 引擎語意（`engine/mrp.py`、`engine/demand.py`、`engine/incremental.py`）
- `build_control` 多讀 `ProductGroup`；`ix.profile_of(node)` ＝ `ctl["ProductGroup"].get(group_of(node)) or ctl["ProductGroup"]["default"] or {}`，
  缺欄位一律用 60.2 的預設（查不到＝今天的行為）。
- `_plan_node`：`orders_count=N` → 跳過該節點所有 IndependentDemand 事件；`orders_consume=N` → 全進 `plain`；
  ScheduledReceipt：Type 在 `sr_ignore_types` → 跳過；Type 以 FE 開頭且 `fe_types` 非空且不在清單 → 跳過。
- `OnHandBalance.get(node)`：`onhand_types` 非空時只加 Type 在清單內的列（讀 `OnHand.Type`）。
- `engine.demand.convert(sc, ix, ctl)`：角色解析改成 per node：role=demand 但群組 `forecast_categories` 非空且不含該類別 → 當 ignore；
  role=ceiling 但 `ceiling_categories` 非空且不含 → 當 ignore。`convert` 已拿到 `ix`，用 `ix.group_of`。
- `incremental._control_nodes("ProductGroup", …)` → 整張圖（同 ForecastCategory）；`Part.ProductGroup1` 的 what-if 改動 → 該節點 dirty（既有 `_seeds_for` 行為）。
- 等價性：`ProductGroup` 任一格改動後的增量重算 ＝ 冷啟動全量（加進 `tests/test_control.py` 的既有 property 測試型式）。
- **群組歸屬會因 what-if 改變的三種改動都要把受影響節點標 dirty**（否則增量≠冷啟動）：`Part.ProductGroup1` 改動 → 該節點＋BOM 子孫＋
  經對應表歸到它的 JDP／SNP 節點（反向對應）及其子孫；`BillOfMaterial` 改動（格子／新增／刪除）且存在非 default 的群組列 → 元件的
  graph 子孫一併 dirty；`SNPtoJDPtoCASDP` 改動 → 改動前後 SNP／JDP／CASDP 名稱對應的節點、**經其他對應列掛在同一個 JDP／CASDP 下的 SNP／JDP 節點**（反向對應）及其子孫。
- `_balance` 彙總 CASDP／JDP 列時，**每個成員 SNP 用自己的 profile 分桶**（與引擎 compute_node 一致）；列的 `group` 標籤才用該 CASDP／JDP 節點的 group_of。

### 60.4 Balance 端點（`app.py::_balance`）
- 每列多 `"group": str`；`GET /api/scenario/{sid}/balance?group=CoWoS-S` 只回該群的列（`group=` 空＝全部）。
- 分桶依該節點 profile：`sr_ignore_types` 不算；FE 類型依 `fe_types` 擇一；`wip_types` 進 `wip`；`planned_count=N` → `planned` 仍回報但
  **不計入 `supply`／`balance`／`short`**；`orders_count=N` → `orders` 與 `demand` 都不含實單（引擎已不含）。
- 回應多 `"groups": [{"id": str, "nodes": int, "short_nodes": int}]`（本次查詢範圍內）與 `"profiles": {group: row}`。
- CASDP／JDP 層的彙總列群組＝該 CASDP／JDP 節點自己的 `group_of`。

### 60.5 管理端點（admin）
```
GET    /api/control/product-groups            → {"rows":[row…], "columns":[…], "enums":{col:[…]},
                                                 "choices": {"forecast_categories":[…role=demand…], "ceiling_categories":[…role=ceiling…],
                                                             "onhand_types":[distinct OnHand.Type], "sr_types":[distinct ScheduledReceipt.Type]},
                                                 "node_counts": {group: n}, "example": {group: row}}
POST   /api/control/product-groups            {"id": "SoIC-X", "copy_from": "CoWoS-S"|null}  → row（新列值＝copy_from 或 default）
DELETE /api/control/product-groups/{id}       default 不可刪（400）；刪後該群節點歸 default
POST   /api/control/product-groups/example    把 `example` 的六群範例值寫進對應列（不存在的列新建）→ {"written": n}
PATCH  /api/control/product-groups/{id}       {col: value, …} 多格一次改（逐格走 ip.apply_change 同一條路，含 ENUMS 驗證）
```
群組 id 規則：`^[A-Za-z0-9][A-Za-z0-9 _.\-]{0,63}$`、不可為 `example`／`default` 以外的保留字、重複 → 400 `groups.bad_id`／`groups.exists`。
`horizon_months` 非有限數字（含 inf）→ 400。泛用 `POST /api/table/ProductGroup/cell` 對這張表：`id`／`value` 欄拒改（`groups.col_locked`），
其餘欄位走同一套 `_group_value` 驗證。`data/control.json` 對 `ProductGroup` 是**權威來源**：還原時存檔裡沒有的群組列要刪掉
（default 除外），所以管理員刪掉的群組重啟後不會因 seed 復活。
全部只限 admin（`_needs_admin` 路徑清單加 `/api/control/product-groups`）；每個寫入：改 s0、`ip.apply_change`／新增刪除列後
`invalidate(全圖)+recompute`、`_audit(kind="control")`、`_propagate` 既有子情境（與既有控制表格子編輯一致）。
`example`（六群）＝文件第 8 節矩陣的可執行子集：
```
CoWoS-S : orders_count Y, orders_consume Y, forecast_categories "JD_Current", fe_types "FENonBookedCASD", planned_count N
CoWoS-L : orders_count Y, orders_consume Y, forecast_categories "JD_Current,RHJD_Current", fe_types "FECASD", planned_count Y
SoIC    : orders_count Y, orders_consume Y, forecast_categories "JD_Current", fe_types "", sr_ignore_types "FECASD,FEJD,FERHJD,FENonBookedCASD", planned_count Y
MI450   : 同 CoWoS-S
SAGGITA : orders_count N, forecast_categories "JD_Current", fe_types "FECASD", planned_count N
SOTRA   : orders_count N, forecast_categories "JD_Current", fe_types "", sr_ignore_types "FECASD,FEJD,FERHJD,FENonBookedCASD", planned_count Y
```
（其餘欄位＝default。）後端 i18n 訊息 key：`groups.default_locked`、`groups.exists`、`groups.not_found`、`groups.bad_list`。

### 60.6 前端
- 管理後台新分頁 **Product groups**（`admin.tabs.groups`，排在 Control tables 之後；`web/src/pages/admin/tabs/GroupsTab.tsx`）：
  **矩陣編輯器**：欄＝群組（default 第一欄、唯讀標示「fallback」）、列＝60.2 的每個開關／參數；格子依型別：Y/N→Select、
  清單→Select mode=tags（選項來自 `choices`）、horizon→InputNumber、description→Input；改一格就 PATCH 並顯示重算筆數；
  工具列：Add group（名稱＋copy from）、Delete group（Popconfirm，default 停用）、Load example（Popconfirm：會覆寫六群）、
  Save to disk（既有 `controlSave`）、每欄標題下顯示 node 數。
- Balance 工作區／工作表：工具列多 **Group** 下拉（選項＝回應 `groups`，含「All」）；網格多 `Group` 欄（釘左，Node 之後）；
  選了某群時工具列下方一行摘要（該群 profile：訂單計入／沖銷／FE 擇一／planned 計入／天花板類別），並把 Months 預設改為
  `horizon_months`；dashboard 緊湊版只多 Group 欄。`BalanceConfig` 多 `group?: string`（工作表設定可存）。前端 Months 上限與後端一致＝36。矩陣格子 PATCH 失敗時要回復成伺服器的值。
- 字典 en／zh：`admin.groups.*`、`balance.group`、`balance.groupAll`、`balance.profile.*`；全部先英文。
- 使用者文件第 8 節的矩陣＝這個分頁的樣子；文件維持「範例，由各群組自行決定」。

## 61. 演算法骨架（v14）：pass 管線、政策解析器、開關登錄簿
目標：把 Maestro 的 42 個演算法分三波補進來之前，先把引擎改成**可插拔的 pass 管線**、把設定改成**三層解析**、
把每個開關登錄成資料。本節只做骨架，**行為零改變**：三個 preset 的全量計畫結果與 v13 逐筆相同（61.6 的黃金摘要測試）。

### 61.1 Pass 管線（`engine/passes/`）
`engine/mrp.py::compute_node` 的內容拆成固定順序的七段，每段一個模組、一個純函式；`compute_node` 變成串接器：
```
prepare   engine/passes/prepare.py   節點上下文：主來源（source_for(node, date) 先回傳既有單一主來源）、lead/yield/min/multiple、
                                     safety、profile_of(node)、日曆函式（先回傳日曆日相減）
shape     engine/passes/shape.py     需求事件：IndependentDemand、role=demand 的 ForecastDetail、天花板沖銷（demand.consume）
                                     → orders / plain / ceiling events（現行 561-598 行的邏輯）
net       engine/passes/net.py       逐日淨算迴圈 + 計畫單開立（現行 621-653）；lot_size 由 policy 取得的 lot rule 分派（先只有 min+multiple）
explode   engine/passes/explode.py   BOM 展開 + Transfer 展開（現行 659-694）
global    engine/passes/global_.py   全域 pass 掛鉤：`GLOBAL_PASSES: list[GlobalPass]`，v14 為空清單；介面
                                     `GlobalPass.cone(ctx, dirty) -> set[node]`、`run(ctx, nodes) -> Decisions`、
                                     `equal(before, after) -> bool`；Decisions 以表列寫回 scenario（v15 起用）
promise   engine/passes/promise.py   CTP 入口（現行 engine/ctp.py 內容搬過來，ctp.py 保留 re-export）
publish   engine/calc_tables.py      不動
```
- `plan()` 與 `IncrementalPlanner.recompute()` 在節點 pass 跑完後呼叫 `global_.run_all(ctx, dirty)`；清單為空時什麼都不做。
- 每段的輸入只能是 `NodeContext`（節點自己的資料＋dep_demand＋policy），輸出是事件／計畫單／展開；**不得讀其他節點的結果**。
  這是增量等價性的前提，寫進 `engine/passes/__init__.py` 的 docstring。
- 檔案搬動後 `engine/mrp.py` 剩：Index／build_index／build_control／_attach_light／get_index／PlanResult／plan／lot_size（lot_size 移到 net.py 並在 mrp.py re-export，舊 import 不壞）。

### 61.2 政策解析器（`engine/policy.py`）
```
resolve(knob: str, *, node=None, part_row=None, source_row=None, order_row=None, bom_row=None, ctx) -> value
```
解析順序（先命中先用）：(1) 列級欄位（Part／PartSource／IndependentDemand／BillOfMaterial 上與 knob 綁定的欄）→
(2) ProductGroup profile 欄 → (3) 政策控制列（以 GOVERNS 的治理值查該控制表）→ (4) `GlobalSetting` 單列 → (5) 登錄簿的 built-in 預設。
每個 knob 的 built-in 預設＝v13 行為。`resolve` 的結果在 `NodeContext.policy` 上快取（節點內一次）。
現有讀法全部改走 resolve：`PartType.processing_rule`／`explode_rule`／`safety_stock_rule`、`DemandType.consumes_ceiling`、
`BOMType.ratio_rule`、`ForecastCategory.role`／`consumes`、ProductGroup 的十個欄位、`ConversionPolicy.*`。

### 61.3 開關登錄簿（`data/knobs.py`）
```python
KnobSpec(name, maestro, family, scope, kind, values, default, table, column, read_by, status, en, zh, wave)
  name     我們的 key，與 Maestro 名稱一致：如 "PartType.ProcessingRule"、"OrderPolicy.MinimumUsage"、"Part.BeforeForecastInterval"
  maestro  目錄裡的原名（kinaxis_agent/km/claims/algo_config_knobs.json 的 mechanism），一樣就留同字
  family   二十個家族之一（61.4）
  scope    global | part | partsource | order | bom | group | customer
  kind     enum | yn | int | number | text | list | date
  values   enum/yn 的允許值；int 的 (min, max)
  default  built-in 預設（＝v13 行為）
  table/column  值住在哪張表哪一欄（控制表或 input 表）
  read_by  prepare | shape | net | explode | global | promise | conversion | balance
  status   implemented | partial | planned
  wave     0 | 1 | 2 | 3
```
- v14 登錄：**所有既有開關**（status=implemented）＋ **第一到三波預計的開關**（status=planned，表／欄先建好但引擎不讀）。
  已知的 Maestro 20 家族、42 演算法、633 條裡，先登錄每家族最關鍵的開關（第一波約 40 條、第二波約 30 條、第三波約 30 條），
  其餘保留 `maestro` 名稱對照清單在 `data/knobs_catalog.json`（由 kinaxis_agent 那份 JSON 擷取 name/family/kind/values，不含原文頁碼）。
- `CONTROL_SCHEMA`、`ENUMS`、`GOVERNS`、seed 的欄位預設一律**由登錄簿生成**（registry.py 讀 knobs.py），控制表因此多出：
  `OrderPolicy`（治理 PartSource.OrderPolicy）、`SupplyType`（ScheduledReceipt.Type）、`SupplyStatus`（ScheduledReceipt.Status）、
  `SafetyStockPolicy`（Part.SafetyStockPolicy，Part 加此欄，synth 填 "Default"）、`OrderPriority`（IndependentDemand.OrderPriority）、
  `GlobalSetting`（單列 id="default"）。v14 只建表、種子、登錄、UI；引擎只讀 `GlobalSetting.max_planned_orders`（0＝不限＝今天）。
- 測試 `tests/test_knobs.py`：每條 KnobSpec 的 table/column 存在、enum 預設在 values 內、implemented 的 knob 都有 `read_by`、
  status=implemented 的 knob 改成非預設值必須改變至少一個測試網路的計畫（否則是假的 implemented）、planned 的 knob 改任何值都不改變計畫。

### 61.4 家族（固定清單，供登錄簿與 UI 分群）
lead_time, netting, order_policy, safety_stock, sourcing, mps_consumption, scheduling, promising, pegging, priority_allocation,
capacity, substitution, coproducts, expiry, effectivity, pooling, mls, forecasting, optimization, global（20 個）。

### 61.5 API 與前端
```
GET /api/knobs            → {"families":[{"id","en","zh","knobs":[KnobSpec + "current": 目前值摘要（控制列值表或「per part」）]}],
                              "counts":{"implemented","partial","planned"}}
GET /api/knobs/catalog    → data/knobs_catalog.json（633 條對照，只有 name/family/kind/values/our_knob 或 null）
```
寫入沿用既有端點（`POST /api/table/{control}/cell`、`/api/control/product-groups`、`/api/control/save`）。
前端管理後台新分頁 **Algorithms**（`admin.tabs.algorithms`，放在 Control tables 之前；Control tables 與 Product groups 分頁保留）：
左欄 20 個家族（含 implemented/partial/planned 計數），右側該家族的開關卡片：Maestro 名稱、scope、說明（en/zh）、狀態徽章、
目前值（控制列 scope 直接內嵌 Select/Input 編輯，呼叫既有 cell 端點；part/order scope 顯示「per part」並連到對應工作表）、
「第 N 波」標籤；頂部搜尋（名稱／Maestro 名／說明）；「Catalog」切換顯示 633 條對照（只讀）。字典 en/zh。

### 61.6 驗收
- 黃金摘要：`tests/test_pipeline_golden.py` 對 small／medium／large 三個 preset 計算 `PlanResult` 的 digest（所有 planned 的
  (node, qty, receipt_date, release_date, late_days, peg) 排序後 sha256）並與 `tests/golden/v13_plan_digests.json` 比對；
  **digests 在重構前先從 v13 程式碼產生並提交**。
- 既有 374 個測試零修改通過；`assert_plans_equal` 的增量＝冷啟動 property 測試全部保留。
- CONTRACTS §4–§6、§22 提到 `compute_node` 的地方加註「v14 起為 passes 串接」。

## 62. 第一波演算法（v15）：AM 與 BUOD 立刻用得到的節點內規則
前提：§61 骨架已落地（passes／policy／knobs）。本節每個開關都是 A 或 B 類：只讀自己節點的資料，`incremental == cold plan`
的 property 測試對每個開關都要成立；**所有預設值＝v14 行為**（黃金摘要不變）。每個開關在 `data/knobs.py` 登錄，status 改 implemented。

### 62.1 需求整形（shape pass）
| 開關 | 表.欄位 | 值 | 語意 |
|---|---|---|---|
| DemandType.ProcessingRule | DemandType.processing_rule | Regular（預設）／SalesActual／SalesForecast／Ignore | Regular＝今天（進需求，是否沖銷看 consumes_ceiling）；SalesActual＝進需求且一定沖銷；SalesForecast＝該 IndependentDemand 列不當實單，改加進該節點該月的天花板；Ignore＝整筆丟掉 |
| Part.BeforeForecastInterval／AfterForecastInterval | Part 新欄，int 月數，預設 0／0 | 0..12 | 實單可往前／往後幾個月沖銷天花板；0/0＝只沖同月（今天） |
| PartType.ForecastConsumptionOrder | PartType.consumption_order | Normal（預設）／Backward／Forward | 視窗內沖銷順序：Normal＝本月→往前→往後；Backward＝本月→往前；Forward＝本月→往後 |
| PartType.DTFRule ＋ Part.DemandTimeFence | PartType.dtf_rule；Part 新欄 int 天，預設 0 | Ignore（預設）／DropForecast／MoveForecast | 需求時間圍籬內（today＋天數）的剩餘預測：丟掉或搬到圍籬日 |
| OrderPriority.PlanningPriority ＋ PartType.CommitLevel | OrderPriority.planning_priority（int，種子 100）；PartType.commit_level | Low（預設）／High | High 時同一天的需求事件依 priority 小者先排（影響 peg 與沖銷順序）；Low＝今天（只依 ref） |
`engine/demand.consume()` 改成帶視窗：對每個月的實單，先吃本月天花板，再依 consumption_order 吃相鄰月份；剩餘預測仍落在各月的 due 日。
`casd()` 的 consumed／remaining／over 用同一套邏輯（放進 engine/passes/shape.py 共用）。

### 62.2 淨算（net pass）
| 開關 | 表.欄位 | 值 | 語意 |
|---|---|---|---|
| PartType.ProcessingRule | 既有 | MRP／MPS／MPSConfig／Ignore | **MPS 真正分家**：MPS＝PTF 圍籬內（today＋PartSource.PlanningTimeFence 天）不開新計畫單，缺口記成 `exception="frozen"` 並以第一個圍籬後的日期補；MRP／MPSConfig＝今天 |
| OrderPolicy.OrderGenerationRule ＋ PTFRule ＋ PartSource.PlanningTimeFence | OrderPolicy.order_generation_rule／ptf_rule；PartSource 欄（已有則用，否則新增，int 天，預設 0） | AnyTime（預設）／AfterPTF／NoOrders；Fence（預設）／Lead | AfterPTF＝計畫單收料日 ≥ PTFDate（Fence：today＋fence；Lead：today＋lead）；NoOrders＝永不開單（缺口全記例外）；AnyTime＝今天 |
| OrderPolicy.MinimumUsage／MultipleUsage／MaximumUsage ＋ PartSource.MaximumQty | OrderPolicy 三欄；PartSource 新欄 MaximumQty（預設 0） | Use（預設）／Ignore；RoundMult（預設）／Ignore；Ignore（預設）／Use | Use/RoundMult＝今天；MaximumUsage=Use 且 MaximumQty>0 → 單張超過就拆成多張（最後一張依 LotSizeLastOrder） |
| OrderPolicy.LotSizeLastOrder | OrderPolicy.lot_size_last_order | Y（預設）／N | N＝最後一張只補剛好的量，不湊整 |
| OrderPolicy.DaysSupply | OrderPolicy.days_supply（int 天，預設 0） | 0..90 | >0 時把未來 N 天內的缺口併成一張單，收料日＝第一個缺口日 |
| OrderPolicy.YieldUsage | OrderPolicy.yield_usage | YieldFraction（預設）／Ignore | Ignore＝展開時不除以 PartSource.Yield |
| OrderPolicy.UseTimePhasedYield | OrderPolicy.use_time_phased_yield | N（預設）／Y | Y＝良率改讀 YieldValue 表（PartName、Site、EffectiveDate≤計畫單 release_date 的最新一列，YieldItem 全部相乘） |
| SafetyStockPolicy.SafetyStockRule／QuantityRule／DateRule | SafetyStockPolicy 三欄；Part 新欄 SafetyStockDays、SafetyStockPercent（預設 0） | Always（預設）／Ignore／IfDemand；FixedQuantity（預設）／RangeOfCoverage／PercentOfDemand；Always（預設）／LeadTime／FirstDemand | IfDemand＝只有未來 90 天內有需求的節點才維持安庫；RangeOfCoverage＝安庫＝未來 SafetyStockDays 天的需求量；PercentOfDemand＝未來 SafetyStockDays 天需求 × SafetyStockPercent%；DateRule LeadTime＝today＋lead 之前不維持；FirstDemand＝第一筆需求日之前不維持 |
| Part.SafetyLeadTime ＋ PartType.UseSafetyLeadTime | Part 新欄 int 天（預設 0）；PartType.use_safety_lead_time | N（預設）／Y | Y＝計畫單 release_date 再提早 SafetyLeadTime 天（late_days 一併計） |
| GlobalSetting.LeadTimeCalendar ＋ Site.Calendar | GlobalSetting.lead_time_calendar（text，預設 ""）；Site 新欄 Calendar（預設 ""） | Calendar.Name | 非空時前置時間以該日曆的工作日倒推（Site.Calendar 覆蓋全域）；""＝日曆日（今天） |
| PartSourceType.UseTimePhasedLeadTime | GlobalSetting.use_time_phased_lead_time | N（預設）／Y | Y＝前置時間改讀新表 SNPTimePhasedLeadTimeValue（PartName、Site、EffectiveDate、LeadTime），取 release_date 前最新一列 |
| GlobalSetting.MaxPlannedOrders | 既有 | 0（預設）／N | 每節點每日最多 N 張計畫單，撞到上限最後一張吞下剩餘 |

### 62.3 展開與來源（explode／prepare pass）
| 開關 | 表.欄位 | 值 | 語意 |
|---|---|---|---|
| BOMType.EffectivityRule ＋ DateRule | BOMType.effectivity_rule／date_rule | Never（預設）／Always；StartDate（預設）／DueDate | Always＝展開時略過 EffectiveInDate ≤ 比對日 < EffectiveOutDate 不成立的 BOM 列；比對日＝計畫單 release_date（StartDate）或 receipt_date（DueDate） |
| GlobalSetting.SourceEffectivity | GlobalSetting.source_effectivity | N（預設）／Y | Y＝`source_for(node, date)` 只在 EffectiveInDate/OutDate 內的 PartSource 中取 Priority 最小者 |
| SupplyType.ProcessingRule ＋ Bucket | SupplyType.processing_rule／bucket | Use（預設）／Ignore；sr（預設）／fe_supply／wip／intransit | Ignore＝該 Type 的 ScheduledReceipt 不算供給；bucket＝Balance 分桶（種子：Type 以 FE 開頭→fe_supply、WIP→wip，其餘 sr，與 v13 字串規則相同）；ProductGroup 的 fe_types／wip_types／sr_ignore_types 仍是群組層覆蓋 |
| SupplyStatus.ProcessingRule | SupplyStatus.processing_rule | Use（預設）／Ignore | Ignore＝該 Status 的在途單不算 |
| DemandType.SafetyLeadTimeRule | DemandType.safety_lead_time_rule | Use（預設）／Ignore | Ignore＝這類需求不套 SafetyLeadTime |

### 62.4 資料與種子
- `data/schema.py`：Part 加 BeforeForecastInterval、AfterForecastInterval、DemandTimeFence、SafetyStockDays、SafetyStockPercent、
  SafetyLeadTime；PartSource 加 MaximumQty、PlanningTimeFence（已有則不加）；Site 加 Calendar；新表 SNPTimePhasedLeadTimeValue。
  synth 全部填行為不變的值（0／""），既有欄位與列數不變（黃金摘要不變）。Calendar 表加一本 "Workday"（週一到週五）供測試用。
- 控制表欄位由 `data/knobs.py` 生成；種子值＝預設；`ENUMS` 由 KnobSpec.values 生成。
- `engine/incremental._control_nodes`：OrderPolicy→帶該 OrderPolicy 的 PartSource 節點；SafetyStockPolicy→Part.SafetyStockPolicy＝該值的節點；
  SupplyType／SupplyStatus→帶該 Type／Status 的 ScheduledReceipt 節點；OrderPriority→帶該優先序的需求節點；GlobalSetting、Calendar→整圖。
- `KEY_COLS`／LIGHT 規則：新 Part／PartSource／Site 欄位的 what-if 改動 → 該節點 dirty（讀穿，不快取）；Calendar、SNPTimePhasedLeadTimeValue、
  YieldValue 加進 LIGHT_TABLES，查表建在 `_attach_light`。

### 62.5 輸出
- `PlannedOrder` 計算表加 `exception`（""／frozen／no_orders／max_orders）與 `safety_target`；`NodePlan` 加 `safety` 列。
- `/api/scenario/{sid}/balance` 不變；明細抽屜多顯示 PTF 日期與例外計數（前端小改）。
- 管理後台 Algorithms 頁：這些開關 status=implemented，wave=1，可直接編輯控制列。

### 62.6 驗收
- 每個開關一個「翻開關→計畫改變」測試＋納入 `tests/test_control.py` 的 property（隨機翻 20 個開關，增量＝冷啟動）。
- 三個 preset 的黃金摘要在預設值下不變。
- 既有測試零修改（§61 允許的 schema 清單除外）。

### 62.7 落地備註（v15 審查後）
- 62.3 的 `GlobalSetting.SourceEffectivity = Y`：`source_for(node, date)` 的 date ＝ **計畫單的收料日（due date）**。
  prepare 以今天解析的主來源只供批量規則（MinimumQty／MultipleQty／MaximumQty）、OrderPolicy 開關與 PTF 圍籬使用；
  每張計畫單的前置時間（net 的 schedule）、良率（explode 的 1/yield）與 Transfer 目的地（explode 只推送收料日落在該列
  生效區間內的計畫單）依**收料日當天有效**的 PartSource（Priority 最小者；當天沒有任何有效來源＝lead 0／yield 1）。
  N 時路徑與 v14 逐位元相同（黃金摘要不變）。`NodeContext.source_on(iso)` 是這個每單視角的掛鉤，結果按收料日快取。
- §8 `/api/scenario/{sid}/change`／`/changes` 的輸入層驗證：登錄簿登在 input 表上的開關欄位依 KnobSpec.kind 驗證——
  int 必須是 (min, max) 內的整數、enum／yn 必須是允許值（不分大小寫）；62.4 新增的數值欄（Part.BeforeForecastInterval／
  AfterForecastInterval／DemandTimeFence／SafetyStockDays／SafetyStockPercent／SafetyLeadTime、PartSource.MaximumQty／
  PlanningTimeFence、SNPTimePhasedLeadTimeValue.LeadTime）一律要是有限數字；壞值回 400、不進 overlay、不記 change log。

## 63. 第二波演算法（v16）：產能、替代料、聯副產品、效期
前提：§61 的 `GLOBAL_PASSES` 掛鉤與 §62 的開關已落地。本節第一次用到 C 類全域 pass，通用規則：
- **決策即資料**：全域 pass 不直接改計畫，而是把決策寫成 PLANNING_TABLE 列（`ConstraintDeferral`、`SubstitutionDecision`），
  節點 pass 把這些列當輸入；因此 `plan()`＝「節點 pass → 全域 pass → 有新決策就重跑受影響錐，最多 5 輪」，而增量＝同樣的迴圈只跑 dirty ∪ cone。
- `GlobalPass.cone(ctx, dirty)` 回傳要重看的節點（同資源／同替代群的所有節點及其子孫）；`equal(before, after)` 比較該 pass 的輸出表，
  相等才停止傳播；每個 pass 都是計畫結果的決定性函數，`tests/conftest.assert_plans_equal` 仍是驗收軸。
- 所有預設＝v15 行為；黃金摘要在預設下不變。

### 63.1 產能（`engine/passes/global_capacity.py`）
輸入表（spec 名）：`Constraint`(id, Name, Site, Type, Calendar)、`ConstraintAvailable`(id, ConstraintName, Site, Date, Rate)、
`SourceConstraint`(id, PartName, Site, ConstraintName, ConstraintSite, ConstraintFactor, FixedConstraintFactor)。
控制表 `ConstraintType`（治理 Constraint.Type）：`processing_rule` ∈ {Unconstrained（預設）, LoadOnly, Constrained}、`bucket` ∈ {week（預設）, month}；
`GlobalSetting.constraint_iterations`（int，預設 5）。
- **LoadOnly（B 類）**：pass 把每張計畫單依 SourceConstraint 換成負載（qty×ConstraintFactor＋FixedConstraintFactor），落在 release_date 所屬桶；
  輸出計算表 `CapacityLoad`(constraint, site, bucket, available, load, utilization, overload)，`PlannedOrder` 加 `constraint` 欄；不改計畫。
- **Constrained（C 類）**：桶依時間順序處理，超載的桶把計畫單往後推到第一個有餘量的桶（推遲順序：需求 priority 大者先推，同 priority 則
  receipt_date 晚者先推）；決策寫成 `ConstraintDeferral`(id, po_ref, node, constraint, from_bucket, to_bucket, qty)；net pass 讀到自己節點的
  deferral 時把該計畫單的 receipt_date 改成 to_bucket 首日（late_days 以原需求日算）；最多 `constraint_iterations` 輪，仍超載的記在
  `CapacityLoad.overload`。
- `_control_nodes("ConstraintType")`＝掛在該 Type 限制上的所有 PartName@Site 及其子孫；`SourceConstraint`／`ConstraintAvailable` 的 what-if → 同上。
- 種子工作簿 `Capacity`（sheets：Capacity Load（table，sort overload desc）、Load by Week（crosstab constraint×bucket, load/available））
  與儀表板磚「Overloaded constraints」（KPI）。synth：每個後段廠區兩個限制（BOND、TEST），Type=LoadOnly，Rate 取該廠月需求的 1.2 倍。

### 63.2 替代料（`engine/passes/global_substitution.py`）
輸入表：`AlternatePart`(id, PrimaryPartName, PrimaryPartSite, SubstitutePartName, SubstitutePartSite, Sequence, Type, EffectiveInDate, EffectiveOutDate)、
`SubstituteGroup`(id, Value, Site, Type)；`BillOfMaterial` 加 SubstituteGroup、SubstitutionSequence、Target。
控制表 `AlternatePartType`（治理 AlternatePart.Type）：`processing_rule` ∈ {Ignore（預設）, Substitute, Interchangeable}；
`SubstituteGroupType`（治理 SubstituteGroup.Type）：`processing_rule` ∈ {Ignore（預設）, OptionRatio, Substitute}；
`PartType.substitution_preference` ∈ {Primary（預設）, OnHand}；`PartType.excess_rule` ∈ {Ignore（預設）, Fence}＋`Part.ExcessFence`（int 天，預設 0）。
- **BOM 層 OptionRatio（A 類，explode pass）**：同一 SubstituteGroup 的 BOM 列依 Target% 拆相依需求（Target 全空＝全給 Sequence 最小者）。
- **全域 Substitute／Interchangeable（C 類）**：pass 找 primary 節點有計畫單（缺口）而 substitute 節點在同日有多餘投影結存者，把缺口量
  （不超過 substitute 多餘量；ExcessRule=Fence 時只借 today＋ExcessFence 天內的多餘）搬到 substitute：決策 `SubstitutionDecision`(id, demand_ref,
  from_node, to_node, date, qty)；shape pass 讀決策：from_node 少這筆需求、to_node 多一筆（ref 帶 "SUB:" 前綴，peg 沿用）。Interchangeable＝雙向皆可借；
  Substitute＝只能 primary 借 substitute。`substitution_preference=OnHand` 時只借在手，不借計畫中的供給。
- `_control_nodes`：AlternatePartType／SubstituteGroupType → 群內所有節點及其子孫（where-used 一層）。
- synth：每個 TM32 晶圓給一個 `-ALT` 替代晶圓節點（AlternatePart Type="ALT"，種子 processing_rule=Ignore → 行為不變）。

### 63.3 聯產品／副產品（A 類，explode pass）
`BOMType.product_type` ∈ {Normal（預設）, CoProduct, ByProduct}；該 Type 的 BOM 列允許負 QuantityPer：母件每張計畫單在 component 節點產生
`kind="receipt"` 事件（qty＝|QuantityPer|×母件量×ratio，日期＝母件 receipt_date，ref 帶 "CO:" 前綴）。`BOMType.explode_negatives` ∈ {N（預設）, Y}
（N＝負用量列照今天被跳過）。

### 63.4 效期（A 類，net pass）
`OnHandBalance` 改回傳 lot layers `[(expiry_date|None, qty)]`；`PartType.expiry_rule` ∈ {Ignore（預設）, Use}；Use 時：淨算依 FEFO 扣帳、
到期當天產生 `kind="scrap"` 事件並從結存移除；`Part.MinimumShelfLife`（int 天，預設 0）＝需求只能吃到期日 ≥ 需求日＋N 的層；
`ScheduledReceipt` 加 `ExpiryDate` 欄（新層）。`NodePlan`／Balance 明細多 `scrap` 量值；計算表 `Shortage` 多 `scrap` 欄。
`OnHand.ExpiryDate`、`ScheduledReceipt.ExpiryDate` 進 KEY_COLS（改動 bump）。

### 63.5 驗收
- 每個開關「翻開關→計畫改變」測試；LoadOnly 的負載與手算相等；Constrained 的推遲決定性且 ≤ 迭代上限；替代決策不超過多餘量；
  效期 FEFO 與報廢手算相等；增量＝冷啟動（含決策表）property 測試各 20 次隨機翻動；三個 preset 黃金摘要在預設下不變。

### 63.6 落地備註（v16 實作後）
- **決策列的歸屬**：`ConstraintDeferral`／`SubstitutionDecision` 是 schema／registry 的 input 層表（來源「系統內維護（自訂表）」，
  因 test_registry 要求無 spec 的 input 表如此標示），列住在情境的 overlay，但 `Scenario.rows()` 只回傳**自己**的決策列（子情境看不到母情境的），
  走獨立的 `depoch`（不碰 forecast／結構 epoch），不計入 `delta_cells`／`touched_nodes`，`commit()` 不帶上去；每次 `plan()` 先清空再重寫，
  結果相同時不 bump。`clone_planner`（新情境／CTP 分支）把母情境的決策列複製到分支，因為分支繼承的是帶決策算出的暖計畫。
  資料瀏覽器可列出這兩張表；通用 what-if 端點（`/change`／`/changes`）對它們回 **400**（`data.engine_output`：引擎輸出、每次規劃重算），
  `/api/table/{name}/cell` 因 editable=false 回 403，工作表的 `editable_columns` 為空，`/api/tables` 另帶 `engine_output=true`
  （`whatif` 仍＝layer==input，test_api_v7 釘住）；`GET /api/scenario/{sid}/diff` 不把決策列當成對 s0 的編輯。
- **增量錐**（`global_.cone`）：dirty ∪ 子孫，再對「同一 Constrained 限制的節點」「同一有效替代配對的兩端」與「**帶決策的祖先**」
  取傳遞閉包（各自連同子孫）。帶決策的祖先一定要進錐：冷啟動在第一輪把它們當無決策重算，錐內節點的輸入才會與冷啟動逐輪相同；
  迭代上限綁住時（synth 的 LoadOnly→Constrained 就是）結果取決於逐輪順序，少了這一步增量≠冷啟動。錐內帶決策的節點先清決策、強制重算，
  再跑 `settle()`；沒有 Constrained／替代的網路，錐＝今天的 dirty ∪ 子孫，recomputed 計數不變。
- **產能語意**：`ConstraintAvailable.Rate` 是**每日**可用量，自 `Date` 起生效到下一列；桶可用量＝桶內各日 Rate 加總（週桶＝週一起 7 天，月桶＝整月）。
  負載落在計畫單 **release_date** 的桶（63.1 原文）；推遲時把 **release 移到 to_bucket 首日**、receipt＝release＋前置（＋安全前置，依日曆），
  late_days 以原需求日（`need_date`）算——前置 0 時即原文的「receipt_date 改成 to_bucket 首日」，前置 >0 時負載才會真的落在 to_bucket，否則永不收斂。
  推遲順序：釘住需求的 `OrderPriority.PlanningPriority` 大者先（非 IndependentDemand 的 peg 視為 100），同值則 receipt_date 晚者、再 ref 大者；
  只往後推、最多往後掃 120 桶，任何桶都容不下的單留在原桶成為 overload；決策逐輪累積（再次推遲只改 to_bucket，from_bucket 保留最初值），
  一個 (constraint, po_ref) 一列，net pass 取最晚的 to_bucket。`CapacityLoad` 只列**有人負載**的限制，桶自第一個到最後一個負載桶連續列出，
  available 0 時 utilization 為空；`PlannedOrder.constraint` 是該節點所有 SourceConstraint 限制的逗號清單。
- **產能種子工作簿與儀表板磚未加**：test_api_v7／v8 釘住 6 本工作簿／29 張工作表／10 片磚，加種子會破既有測試；`CapacityLoad` 已可在資料瀏覽器
  與工作表 table 來源使用，工作簿「Capacity」交給前端／下一版種子升級。
- **synth**：小型 preset 的 261 個節點被黃金摘要、test_knobs、test_api_v12 釘住，所以**不新增 "-ALT" Part 列**；每片 TM32 晶圓的 AlternatePart
  改指向同廠的下一片晶圓（循環），Type "ALT" 種子 Ignore。「Make SNP parts」解讀為後段廠區的 Make 製程料（BUMP／ASSY→BOND，TEST→TEST），
  因為 SNP 住在 Fab；Rate＝該廠 WO 在途量換算成月量的 1.2 倍 ÷ 30（每日），下限 25、取 25 的倍數；LoadOnly 不改計畫，黃金摘要不變。
- **替代語意**：出借方的「多餘」＝自需求日起（含）往後每一天「投影結存 − 安全目標」的最小值，**不算計畫供給**（Primary）或連在途也不算（OnHand），
  且不低於 0；偏好讀借入方的 PartType，`ExcessRule=Fence` 與 `Part.ExcessFence` 讀**出借方**（被借的是它的多餘），只借給需求日 ≤ 今天＋Fence 的缺口。
  搬動量＝min(該計畫單的原始缺口 `need`、多餘、借入方當日需求)，從當日需求事件**由後往前**拿，`SUB:` 事件不再外借；一列對應 (借入, 出借, 日期, demand_ref)
  並帶 peg；借入方原始需求（ref／日期／量）已不存在的舊決策在下一輪丟棄。`AlternatePart.EffectiveInDate/OutDate` 以缺口日判斷。
- **BOM 層群組**：`SubstituteGroupType=Substitute` ＝ SubstitutionSequence 最小者拿全部需求，群內其他子件成為它的單向替代料（進全域 pass）；
  OptionRatio 依 Target／100 拆，Target 0 與空白同義（整組皆空才全給最小順序者）；順序同值依列序；群組主檔先查 (Value, 母件 Site) 再查 (Value, 空)，
  沒有主檔列或型別沒有控制列＝Ignore。`BillOfMaterial.SubstituteGroup` 於展開時逐列讀取（不進索引）。
- **聯副產品**：負用量列要**同時**滿足 `product_type ∈ {CoProduct, ByProduct}` 與 `explode_negatives=Y` 才產生收料，否則照舊跳過；本波 CoProduct 與
  ByProduct 行為相同；量＝|QuantityPer|×母件量×OptionRatio 配比（×群組 share），不除良率、不加損耗，BOM 生效日照常過濾。
  `BOMType.ExplodeNegatives` 從第一波 planned 改為第二波 implemented，家族移到 coproducts。
- **效期**：`OnHandBalance.get()` 仍回傳總量（app／prepare 既有呼叫不變），新增 `layers()` 回傳 `[(expiry|None, qty)]`；報廢日＝max(到期日, 今天)
  （已過期的在手今天報廢），計畫供給的層永不到期；一層一旦不符最小效期就永遠不符，所以缺口以「當日可用層總量 − 未滿足需求」計算；
  Balance 檢視的 cell 形狀被 test_api_v12 釘住，`scrap` 放在 `NodePlan`、`Shortage` 與 `/api/scenario/{sid}/node` 的 `scrap` 欄位。
  `KEY_COLS` 以欄名集合運作，加入 "ExpiryDate" 同時涵蓋 OnHand 與 ScheduledReceipt。
- **第一波審查修正**：(1) NoOrders 在 MaxPlannedOrders 之前判斷，NoOrders 的缺口列不受上限吞併；(2) `GlobalSetting.MaxPlannedOrders` 是**每節點整個期間**
  的上限（62.2 表格「每日」是筆誤，行為未改）；(3) MaximumQty 拆單改拆**批量化後**的總量，整張單＝MaximumQty 向下取到 MultipleQty 的倍數，最後一張依
  LotSizeLastOrder 套 MinimumQty（倍數已自然滿足）——test_wave1 該測試的期望值隨之從 100+100+60 改成 90+90+90，這是審查後刻意的行為修正；
  (4) 吞併時凍結列保留 "frozen"（exception 欄只容一值），改以 `swallowed` 計數，`exceptions()` 同時回報 frozen 與 max_orders；(5) `NodeResult.fence`
  ／`/node` 的 `ptf_date` 只回報**有約束力**的圍籬（MPS 或 AfterPTF），無約束的 PTF 日期為空；(6) `SupplyType.Bucket` 移除 "auto"，預設 sr，
  種子逐型別套 v13 規則中**與群組無關**的那一半（FE*→fe_supply、其餘 sr）；wip 在 v13 由群組 `wip_types` 決定（空白＝沒有東西是 wip，
  test_api_v13 釘住），所以不逐型別種 "wip"，群組 `wip_types` 仍把型別歸入 wip，管理者仍可明示設 wip；FE 優先於 wip（v12 順序）；
  沒有控制列或空白格仍走 v13 規則；test_knobs 的種子＝預設測試對這一欄改比對逐值種子；(7) `apply_saved_control.stale()` 另擋 int（非整數／越界／布林）、number（NaN／inf）
  與 text／list（非字串）；(8) 62.2 每一列的開關 `read_by` 統一為消費它的 pass（net／explode），test_knobs 有逐群斷言；(9) test_knobs 以
  `plan_net = …` 重新綁定（第一波包第 v14 網路、第二波再包第一波）擴充探針網路，是 62.7 允許的擴充方式——62.7 本文不動，於此記錄。
- **登錄簿**：為維持 planned ≥ 60 的誠實計數，另登錄兩條確實存在於 Maestro 且引擎未讀的第二波開關 `ConstraintType.SchedulingRule`、`Constraint.Calendar`
  （皆 inert）；`PartType.ExpiryRule`／`SubstitutionPreference`／`ExcessRule` 的值清單縮為 63 節釘住的集合；`resolve()` 多了 `constraint_row`／`alt_row`／
  `sg_row` 參數；`GLOBAL_PASSES` 的釘住測試改為 `["capacity", "substitution"]`；test_registry 的 INPUT_TABLES／CONTROL_COLS／CALC_COLS 與 test_api_v7 的
  Shortage 欄位清單同步更新；`data/knobs_catalog.json` 以 tools/build_knobs_catalog.py 重新產生（新 maestro 名稱對上）。
- **整合修正（例外種類 deferred）**：被產能 pass 推遲的計畫單（net pass 設 `deferred_from`）在 `NodeResult.exceptions()` 另計一筆 `"deferred"`，
  `PlannedOrder.exception` 欄不動（仍只容 62.5 的 ""／frozen／no_orders／max_orders）；`/api/scenario/{sid}/node` 的 `exceptions` 因此多出
  `deferred` 鍵，Balance 明細抽屜列出的四種例外（frozen／no orders／max orders／deferred）才對得上後端。無推遲時字典不變。
- **第二波審查修正**（tests/test_wave2.py 末段逐條回歸）：
  (1) **出借方第一個事件日之前的安全目標**：`NodeResult.safety` 只有事件日，替代 pass 對早於出借方第一個事件的缺口日原本讀到 0，
  多餘被高估整個安庫、出借後出借方自己開單。net pass 現另發布 `NodeResult.safety_pre = [(起日, 目標)]`（第一個事件日之前有效的階梯：
  FixedQuantity 精確；RangeOfCoverage／PercentOfDemand 取第一個事件前一日的視窗（最大值，寧少借）；DateRule=LeadTime 自 today＋lead 起、
  之前為 0；FirstDemand／IfDemand 視借入的需求為會把安庫打開的那筆需求），`_excess_fn.safety_at(d)` 在 d 早於第一個事件日時改讀它。
  (2) **SourceConstraint 搬移／刪除的增量錐**：`_row_nodes("SourceConstraint")` 併入該列所指限制（ConstraintName@ConstraintSite）的所有
  負載節點及其子孫——寫入前以舊限制、寫入後以新限制各算一次，`apply_delete` 在刪除前取種子——否則仍掛在舊限制上的節點保留以
  已離開的負載算出的推遲，增量≠冷啟動。
  (3) **`res.capacity` 的清理**：`CapacityPass.run`／`report` 結尾刪掉型別已非 LoadOnly／Constrained、或已無人負載的限制；增量路徑
  原本只重寫錐內節點負載的限制，CapacityLoad 會一直顯示計畫已不理會的負載。test_wave2 的增量迴圈同時比對 `capacity`。
  (4) **母件＋子件同桶同限制的推遲（BUMP／ASSY→BOND 型）**：推遲候選單連同**同桶內被它相依需求驅動的子件計畫單**（子件節點在
  `explode` 裡、need_date 落在該單 release 日，遞移）一起找落點，目的桶要容得下整條鏈；跟隨的子件不另寫 `ConstraintDeferral`
  （它的 net pass 會隨搬走的需求重排日期）。原本只推母件，子件跟進目的桶、同樣的超載在那裡重現，每輪只把母件推晚一桶直到迭代上限
  （探針：母件 141 天遲、超載不減）。現在整條鏈容不下就留在原桶成為 overload（＝LoadOnly 的報告），而單獨容得下的子件單仍可依
  原順序被推遲——母件準時、子件對母件 release 遲到，超載歸零；CP／CC／CX 的跨桶串接測試（子件在另一桶）行為不變。
  (5) `GET /api/scenario/{sid}/diff` 跳過 DECISION_TABLES（新分支的 overlay 帶母情境複製來的決策列，原本 500 格上限被決策格塞滿、真正的編輯被遮住）。
  (6) 決策表的 what-if 編輯改回 400（見上「決策列的歸屬」）；`whatif` 旗標維持 layer 推導（test_api_v7 釘住），另加 `engine_output`
  供前端去掉「可在情境中編輯」提示。
  (7) 62.7 的有限數字規則延伸到第二波數值欄：`ConstraintAvailable.Rate`、`SourceConstraint.ConstraintFactor`／`FixedConstraintFactor`、
  `BillOfMaterial.Target`（NUMERIC_COLS；Target 同時是 kind=number 的開關，`validate_value` 對 number 開關一律 `_finite`）、
  `AlternatePart.Sequence`（INT_COLS，0..999 整數）；壞值 400、不進 overlay、不記 change log。

### 61.7 落地備註（v14 實作後）
- §4／§5／§22 提到的 `engine.mrp.compute_node` 自 v14 起是 `engine/passes/` 七段的串接器；語意不變，黃金摘要已證明三個 preset 逐筆相同。
- 61.2 的例外：控制列**存在但格子空白**時，v13 以 `.get() == 值` 讀（空白＝不等於任何值），v14 的 resolve 以「空白＝登錄簿預設」讀；
  種子與黃金摘要沒有空白格，所以結果相同，但這是刻意的語意（空白＝預設），不是 bug。
- 61.5 的 `GET /api/knobs/catalog` 實際回 `{"source", "fields", "count", "mapped", "entries":[{name, family, kind, values|null, our_knob|null}]}`；
  `family` 是廠商演算法的家族，`our_knob` 非空時前端以登錄簿的家族顯示。part／order scope 的開關卡片連到 `/data#t=<table>` 資料瀏覽器。
- ProductGroup 的八個清單／balance 欄位由 `profile_of()` 正規化後讀取（resolve 的第二層就是它），不逐欄走 resolve。

## 64. 第三波演算法（v17）：承諾（ATP／CTP）、優先序分配、配額池、全階 pegging、簡化 MLS、看板
前提：§61–§63 落地。PPD 的訂單流程（訂單類型、交期與要求日、狀態、桶、近期產能）由 PPD 提供後補成 §65；本節先做與流程無關的演算法。
通用規則同 §63（決策即資料、cone／equal、預設＝前一版行為、黃金摘要不變）。

### 64.1 承諾（promise pass，`engine/passes/promise.py`）
| 開關 | 表.欄位 | 值 | 語意 |
|---|---|---|---|
| PartType.ATPCTPRule | PartType.atp_ctp_rule | Earliest（預設）／Latest | ATP 剩料：把未被需求配走的供給從最早（預設）或最晚端挑出來當可承諾量 |
| Part.IncrementalRule | Part 新欄 incremental_rule（On／Off，預設 Off） | | On＝CTP 允許一張單分批可得（回傳多段 (date, qty)），Off＝整張單一個承諾日 |
| SupplyStatus.AvailableDateLimit | SupplyStatus.available_date_limit | CalcStart（預設）／Now／Due | 承諾可用日最早能多早：Now＝今天、CalcStart＝計畫開工日、Due＝只到到期日 |
| OrderPriority.TwoDatePlanningRule | OrderPriority.two_date_rule | Ignore（預設）／UseRequestDate | 雙日期：UseRequestDate 時以 IndependentDemand.RequestDate 當目標、DueDate 當上限，late_days 對 RequestDate 另回一組 |
- 新端點 `POST /api/scenario/{sid}/atp {node, qty, date}` → `{available, by_date:[{date, qty}], source:[…]}`（不改情境）；
  `POST /api/scenario/{sid}/ctp` 既有，回傳多 `segments`（IncrementalRule=On）與 `request_late_days`。
- 計算表 `ATP`(node, date, available, consumed, remaining)。

### 64.2 優先序分配與公平分（global pass `global_allocation.py`）
| 開關 | 表.欄位 | 值 | 語意 |
|---|---|---|---|
| OrderPriority.AllocationType | OrderPriority.allocation_type | FirstComeFirstServed（預設）／FairShare／EqualShare | 同一節點同一桶供給不夠時：先到先得（＝今天：依日期）、按需求量比例分、平均分 |
| PlanningCalendars.AllocationCalendar | GlobalSetting.allocation_bucket | week（預設）／month | 分配的桶 |
| PartType.SupplyShareRule ＋ Part.SupplyShareFence | PartType.supply_share_rule（Use／Ignore，預設 Ignore）；Part 新欄 int 天 | | Use＝這類料參加分配；Fence＝只在 today＋N 天內分配，之後照舊 |
- 決策表 `AllocationDecision`(id, node, bucket, demand_ref, allocated_qty, short_qty)；shape pass 讀到決策時把該需求事件的數量改成 allocated，短缺量記成
  `kind="unmet"` 事件（不開計畫單、不展開），計算表 `Allocation`(node, bucket, demand_ref, customer, priority, requested, allocated, short)。
- cone＝同節點的所有需求來源母件及其子孫。

### 64.3 配額與客戶池（A＋C 類）
| 開關 | 表.欄位 | 值 | 語意 |
|---|---|---|---|
| Allotment（新 input 表） | `Allotment`(id, PartName, Site, CustomerId, Bucket, Quantity) | | 該客戶在該桶可拿的上限（配額） |
| PartType.AllotmentRule | PartType.allotment_rule | Ignore（預設）／Cap／Reserve | Cap＝客戶需求超過配額的部分記 unmet；Reserve＝配額先保留給該客戶，其他客戶只能分剩餘 |
| MUEPoolNettingType.PoolRule ＋ Part.Pool | PartType.pool_rule（Ignore（預設）／Net）；Part／IndependentDemand／OnHand／ScheduledReceipt 新欄 Pool（預設 ""） | | Net＝同料同池的供需各自淨算（池＝客戶／合約），空池＝公共池；`PoolFlowToCommon` ∈ {Ignore（預設）, Net}＝池不夠時可吃公共池 |
- 池在 prepare pass 把節點拆成「node#pool」子淨算（A 類，仍是節點內）；配額在 allocation pass 套用（C 類）。

### 64.4 全階 pegging（A 類，publish）
- `PlanResult.pegging()` 改成逐段分配：每張計畫單／在途按日期順序被需求事件消耗，記錄 (supply_ref, demand_ref, qty)；沿 explode 的 peg 串到頂層需求。
- 計算表 `WhereUsedDemand`(top_demand, node, supply_ref, qty, level)、`WhereUsedSupply`(supply_ref, node, top_demand, qty)；
  `GlobalSetting.pegging_depth`（int，預設 0＝不算全階，只保留今天的單一 peg）。

### 64.5 簡化 MLS（global pass `global_mls.py`，`MultiLevelSearchRule.ProcessingRule` ∈ {Ignore（預設）, Use}）
- 對 `processing_rule=Use` 的頂層需求：若其計畫遲交，列舉候選（提前 release 到最早可行日、改用替代料（§63.2 的替代決策）、改來源（PartSource 第二順位）），
  每個候選用 CTP 樣式的分支試算，取 late_days 最小者，寫成 `MlsDecision`(id, demand_ref, node, action, param, before_late, after_late)；
  `MultiLevelSearchRule.SynchronizationRule` ∈ {PlanToDueDate（預設）, PlanToAvailableDate}＝遲交的建議單要不要把到期日改成可得日。
- 上限：`GlobalSetting.mls_candidates`（int，預設 6）、`mls_max_demands`（預設 200）；超過只記例外。

### 64.6 看板與 DaysSupply 併單（A 類，net pass）
- `OrderPolicy.MaximumUsage` 加值 `Kanban`：`PartSource` 新欄 KanbanBinQty、KanbanBins；每張計畫單＝BinQty，在途＋計畫總量不超過 BinQty×Bins；
  `DaysSupplyPolicy.DaysSupplyRule` ∈ {FromDemand（預設，＝§62 的 DaysSupply）, ByPeriod}＝併單對齊到期日或桶首日。

### 64.7 驗收
- 每個開關翻開關測試；分配決策總和＝供給且不超過需求；配額 Cap／Reserve 手算；pegging 總量守恆；MLS 候選數受限且決定性；
  增量＝冷啟動（含三張決策表）；黃金摘要在預設下不變。

### 64.8 落地備註（v17 前端，web/src）
- **承諾端點的現況**：v16 後端只有 `POST /api/ctp`（sid 在 body），64.1 寫的 `POST /api/scenario/{sid}/ctp` 並不「既有」。前端 `api.ctp()`
  先打 64.1 的情境路徑，404／405 時退回 `/api/ctp`（sid 進 body）；body 同時帶 `node`、`part`、`site`、`qty`、`date`、`due_date`
  （聯集），兩種後端都吃得下。`POST /api/scenario/{sid}/atp` 不存在時，Quote 視窗的 ATP 半邊顯示「這個後端不提供 ATP」，CTP 半邊照常回答；
  兩個呼叫並行、各自回報錯誤。回傳形狀依 64.1 編碼（`available`／`by_date`／`source`；`promise_date`／`late_days`／`bottlenecks`／
  `segments`／`request_late_days`），**尚未對真正的 v17 後端驗證**，只以 tsc／build 與 v16 的 `/api/ctp` 實測（`segments`、`request_late_days`
  的畫面未在線上看過）。
- **Quote 的入口**：Balance 頁頂部按鈕（角色 admin／buod／planner；am／ppd 不顯示）與明細抽屜的「試算這個節點」（帶入節點）。兩個呼叫都不改情境，
  所以基準資料也可試算。節點挑選用 `GET /api/parts?q=`（`id` 即 `PART@SITE`）；預設日期＝規劃日＋14 天、數量 100。
- **抽屜的 64 欄位讀法（全部選讀；後端沒給就不顯示、不報錯）**：
  - 未滿足：`events` 裡 `kind="unmet"` 且 `date` 落在該月者的 `qty` 加總（64.2 的 unmet 事件）；沒有任何 unmet 事件時改讀 `rows`（NodePlan）
    的 `unmet` 欄（依 `bucket` 月份加總）；再沒有則讀節點層 `unmet` 或 `allocation.unmet`。
  - 分配：`allocations`（或 `allocation` 為清單）的 Allocation／AllocationDecision 列，依 `bucket`（或 `date`）月份加總 `requested`、
    `allocated|allocated_qty`、`short|short_qty`（沒有 bucket 的列每月都算；有列但該月沒有＝分配 0／短缺 0）；或 `allocation` 為
    `{requested, allocated, short}` 摘要物件原樣顯示。
  - MLS：`mls_decisions`／`mls_actions`／`mls`（清單或 `{decisions|actions|rows}`），只列有 `action` 的項目，最多 10 條；已知動作名
    （release_early／early_release、substitute／substitution、alt_source／source／alternate_source）給中英標籤，其他照 wire 名顯示；
    欄位存在但為空時顯示「沒有動作」。這些鍵名是前端的猜測——後端出貨時請用其中一種拼法，否則抽屜只是不顯示。
  - 抽屜改為每次開啟都打 `/api/scenario/{sid}/node`（原本 payload 自帶 ptf／exceptions／scrap 時會省略這一次呼叫；64 的欄位只住在 `/node`）。
- **Algorithms 分頁**：「決策」徽章改為 `read_by="global"` **且** `status="implemented"` 才顯示（目前 7 條：ConstraintType.ProcessingRule／Bucket、
  GlobalSetting.ConstraintIterations、PartType.SubstitutionPreference／ExcessRule、Part.ExcessFence、AlternatePartType.ProcessingRule）；
  18 條 planned 的全域開關（第三波的分配／釘對／池／MLS 與第二波 inert 的）在後端把狀態翻成 implemented 之前沒有徽章。徽章提示文字補上分配／
  多階搜尋與 AllocationDecision／MlsDecision。`CONTROL_FALLBACK` 加 `MultiLevelSearchRule`、`DaysSupplyPolicy`（64.5／64.6 的控制表）。
- **例外提示文字**：依 63.6 (2) 把「每日單數上限」改成「該節點整個期間的計畫單數上限（GlobalSetting.MaxPlannedOrders）」（en／zh 同步）。
- **標籤與型別**：`api/types.ts` 新增 `DECISION_TABLES`（四張）、`WAVE3_CALC_TABLES`、CapacityLoad／ATP／Allocation／AllocationDecision／
  WhereUsedDemand／WhereUsedSupply／MlsDecision 的列型別與 ATP／CTP 的 in／out 型別；`widgets.cols` 補齊這些表的欄名（KPI 磚的量值標籤）；
  表格工作表對 `engine_output` 表的圖層提示改為「引擎決策：每次規劃重寫，唯讀」。種子工作簿 Capacity／Promising 的 table／crosstab 工作表
  走既有 TableSheet／CrosstabSheet，表名與欄名標籤來自後端 registry，前端不需要另一份對照——v16 沒有這兩本種子，所以未能在線上看到它們。
- **驗證**：tsc／vite build 乾淨；en／zh 字典鍵集相等（1,462 鍵）；CJK 掃描 `web/src` 排除 `i18n/zh` 只剩兩處既有且刻意的：`app/auth.tsx`
  的 CJK 字元範圍正規式（頭像縮寫）與 `shell/GlobalHeader.tsx` 語言選單的「繁體中文」自稱。線上檢查在 8021（狀態檔全導向 scratchpad、
  `DELTASIM_AUTOLOAD=0`、small preset）：Quote 兩種語言皆正確、抽屜以攔截注入的 64 欄位驗證逐月篩選與未知動作名的回退、Algorithms 7 枚徽章。

### 64.9 落地備註（v17 後端）
第三波後端由一個在 review 之前就中斷的 agent 完成，後續由四個分檔案的修正 agent 收尾；以下是與 §64 原文不同或原文沒寫明的決定。
- **路徑與鍵名**：`POST /api/scenario/{sid}/atp`、`POST /api/scenario/{sid}/ctp` 都真的存在（舊的 `POST /api/ctp` 保留），
  `/api/scenario/{sid}/node` 實際送出 `allocations`、`mls_decisions`、`unmet` 三個鍵——與 §64.8 前端的猜測一致，前端的退回邏輯用不到但無害。
- **pegging 的 depth 0＝關閉**（§64.4）：`PlanResult.where_used(depth)` 對 `depth <= 0` 直接回 `[]`。先前 depth 只當遞迴停止條件，
  depth 0 仍會吐出所有第 0 層的 peg 列（synth small 上 43,636 列），違反「預設＝前一版行為」。
- **pegging 向上串接依身分而非比例**（§64.4）：子件某張供給佔用該需求消耗區間的 `[o, o+q)`，映射到母單自己 FIFO 配置序列的同一相對區間，
  再與母件各需求求交集後遞迴。原本的實作把子件供給按比例平均攤到母單服務的所有頂層需求，兩張頂層需求各拿 75／25 而不是 100／50。
  代價：memo 改以區間為鍵，最壞工作量從「節點×深度」變成「區段×深度」。預設 depth 0 完全不執行，但若在 large 上把 PeggingDepth 開到上限 20
  會明顯變慢，目前沒有測試涵蓋這點。
- **配額的桶粒度比對**（§64.3，原文未寫）：`Allotment.Bucket` 寫成日或週（長度 ≥ 10）時正規化到分配桶；寫成月（`YYYY-MM`）時不正規化，
  而是對該月內的**每一個**分配桶都生效。所以週桶下一筆「2026-11」配額 50 的意思是「11 月每一週各最多 50」，不是「整個 11 月合計 50」。
  **這一條需要使用者確認是否符合台積的實際算法。**
- **看板溢出列**（§64.6）：在途＋計畫超過 `KanbanBinQty × KanbanBins` 時，不足的量開成一張帶 `exception="kanban"` 的缺口列，不展開 BOM。
- **測試端的三處修正**（`tests/test_wave3.py`，原作者的算式與自己的前提衝突）：池淨算的節點對帳期望值 70 改 50
  （150 已含那筆 20 的在途，不能再加一次）；池別排序把空池正規化成 `""`（`None` 與 `str` 無法比較）；看板的增量迴圈補回
  `("KanbanBins", 4)` 這一步（迴圈把上限留在 2，最後一條斷言卻以 4 格手算）。斷言本身都沒有放寬。
- **承諾端點的輸入驗證**（§64.1）：`date`／`due_date` 缺漏或空白回 400 `promise.date_required`（新 i18n 鍵，en／zh 皆有），
  無法解析的日期回 400 `value.not_date`，節點不存在回 404 `net.node_not_found`，`qty` 非數值回 400 `promise.qty_positive`
  （先前是 pydantic 的 422）。先前 `validate_value("date", ...)` 只對欄名以 `Date` 結尾的欄位做日期檢查，所以 `"nope"` 會原封不動
  傳進 promise pass，再以字串比大小勝過所有 ISO 日期，端點因此回 200 說「全部可承諾」。
- **產能超載磚塊的斷言**（§63.1 的遺留問題）：`data/synth.py` 的 `ConstraintAvailable.Rate` 是用未結工單推估的，比計畫實際負載小 15–90 倍
  （small preset 上 10 個限制全部超載，162 列 CapacityLoad 有 150 列 overload > 0）。原本 wave-3 的斷言要求「合成資料不該有超載」，
  但 `tests/test_wave2.py` 已 commit 的斷言要求「切成 Constrained 必須產生 ConstraintDeferral」——同一份資料不可能同時成立。
  因此該斷言改為拿磚塊的值去對它所讀的 `CapacityLoad` 表（distinct 超載限制數），校正 Rate 列為待辦（見 `HANDOFF.md` 第 7 節）。
  校正時要注意：用平均負載的 1.2 倍仍會留下 1–3 個超載桶，且超載永遠落在包含今天的那個部分週（過期與立即釋放堆在那裡），
  要歸零得改用尖峰桶定價或排除第一個部分桶，而且不能讓 wave-2 的 Constrained 斷言失效。

# 追加契約 v18 — 衍生表（中間層資料表）與 Excel 式圖表類型

## 67. 衍生表（Derived Tables）

### 67.1 目的與定位
使用者把原始輸入表 join、過濾、聚合之後**存成一張新表**，之後的工作表、儀表板、其他衍生表都能把它當素材；
可以設定**看不看得到**、**要不要跟著資料更新**、以及要不要**灌回某張輸入表**讓引擎吃到。
它是 registry 的第四個層級 `derived`（輸入／控制／計算之外），**不是** SCHEMA 的一部分：what-if 不能改它的格、
增量規劃不認它（`node_key_for` 回 None），它只在讀取時物化。

### 67.2 定義檔
`data/derived.json`（gitignore；原子寫入，同 `_save_workbooks` 模式）：`{"saved_at", "derived": [定義…]}`。
手動快照另存 `data/derived/<id>.json`（gitignore）。

一筆定義：
```
id            dv_[a-z0-9_]{1,40}；建立後不可改；就是 Store 裡的表名
name, description, owner, created_at, updated_at, version(int，每次儲存 +1)
query: {
  source      輸入／控制／計算表名，或另一張衍生表的 id
  joins       同 §49 的 join 清單（table 可以是衍生表）
  filter      {q, where[]}（同工作表）
  columns     [{col, as}]；空＝全部欄位、不改名。group_by 非空時只對 group_by 欄生效（改名）
  group_by    [欄名…]；非空＝每個不重複組合一列，輸出＝group_by 欄 + aggregates
  aggregates  [{col, agg(sum|count|avg|max|min|distinct|first), as}]；group_by 為空時忽略
}
key           輸出欄名；分頁與 join 以它為鍵；空＝第一個輸出欄
visible       bool，預設 true
refresh       "auto" | "manual"
publish       null | {table, mode:"replace", map:{目的欄: 來源欄}}
```

### 67.3 物化與快取
- 物化＝對 `query` 跑一次 `_fetch`（來源列＋joins＋filter），再做 group_by／aggregates／選欄改名。
  若無 `id` 欄，輸出時補一欄 `id` = 列序號字串，放最前面；`key` 預設為第一個**非 id** 欄。
- **auto**：每個情境各自有快取 `sc._derived[id] = {version, stamp, cols, rows, computed_at, ms}`，
  `stamp = (定義 version, sc.chain_epoch(), sc.chain_fepoch(), sc.depoch, 計算表來源時的 id(planner.res))`。
  stamp 不同就重算。所以 what-if 改了來源的格，衍生表在下一次被讀到時自動跟上；基準情境不受子情境影響。
- **manual**：快照。建立時、以及按「重算」時算一次（在 s0 算），列存到磁碟並**跨重載、跨情境**沿用同一份；
  `status.stale` 仍會算出來給人看（來源 stamp 變了），但不自動重算。這就是「這張資料要不要跟著資料更新」的開關。
- 衍生表可以用衍生表當來源或 join 對象，形成 DAG；儲存時驗證**無環**且深度 ≤ 10，違反回 400 `derived.cycle`。
  物化依相依順序遞迴（來源衍生表先物化，走同一套快取）。

### 67.4 可見性與 publish
- `visible=false`：不出現在 planner／am／buod／ppd 的 `/api/tables` 與工作表來源選單；admin 看得到並帶 `visible:false` 旗標。
  不可見的表仍可被其他衍生表引用（純中間層），既有引用它的工作表也照常跑。
- `publish`（**只有 admin 能設與執行**）：把衍生表（manual 用快照；auto 在 s0 現算）的列**整表取代**寫進目的輸入表的
  基準 Store（不是情境覆蓋層），欄位依 `map` 對應、沒列在 map 的同名欄直接對上，目的表的 `id` 欄若沒對應就補
  `<衍生表 id>:<序號>`。目的表必須是 input 層且不是決策表，否則 400 `derived.publish_dest_invalid`。
  執行時機：(1) 資料集載入完成後（`load_dataset` 末端，依 DAG 順序全部 publish 完再做**一次** `ip.full()`）；
  (2) `POST /api/derived/{id}/publish`。每次寫 audit `derived.publish`（表名、列數）。
  第一個用例：`Part.ReferencePart` → `ProductToEDPart`，讓 Demand Conversion 在真實資料上有產品對應。

### 67.5 端點（都要登入；建／改／刪 planner 以上；publish 設定與執行 admin）
```
GET    /api/derived?sid=s0            {derived:[{…定義, status:{rows, computed_at, ms, stale, snapshot}}]}
POST   /api/derived                   建立（沒給 id 就由 name 產生 dv_…）→ 定義
PUT    /api/derived/{id}              修改 → 定義（version+1；auto 的快取失效）
DELETE /api/derived/{id}              被其他衍生表引用時 409 derived.in_use（回依賴者清單）；被工作表引用只警告
POST   /api/derived/preview           {sid, query, limit=50} → {columns, rows, total, ms}（不存）
POST   /api/derived/{id}/recompute    {sid} → status（manual：重寫快照；auto：丟快取）
POST   /api/derived/{id}/publish      → {table, published_rows, replanned_ms}
GET    /api/derived/graph             {nodes:[{id,kind:"table"|"derived"|"worksheet"}], edges:[[from,to]]}
```
i18n 鍵（en／zh 皆要）：`derived.not_found`、`derived.bad_id`、`derived.name_required`、`derived.unknown_source`、
`derived.cycle`、`derived.in_use`、`derived.publish_admin`、`derived.publish_dest_invalid`、`derived.depth`。

### 67.6 與既有表機制的接法
- 新 helper `_table_meta(name)`：registry 的 meta，或衍生表合成的 meta
  `{layer:"derived", zh:name, en:name, desc, desc_en, key, editable:False, persisted:(refresh=="manual"),
    source:"衍生表", source_en:"Derived table", visible, refresh, publish, whatif_columns:None}`。
  `_table_rows`、`worksheet_run`、`worksheet_crosstab`、`api_table`、`api_tables` 改用它；`_apply_joins` 透過
  `_table_rows` 自然支援。`/api/tables` 多回一個 layer `derived`（LAYERS 加一項，含 zh／en／desc／persist）。
- `/api/table/{name}` 對衍生表：q／sort／分頁在物化結果上做（沿用 `_table_rows_input` 的邏輯，改成對 cols/rows）。
- 前端：管理後台新頁籤「衍生表」（admin 與 planner 都看得到；publish 區塊只有 admin）：清單（列數、算了多久、是否過期、
  可見、更新模式、publish 目的表）、表單式編輯（來源、joins、條件、欄位與改名、group_by、聚合、key、可見、更新模式、
  publish）、預覽前 50 列、重算、刪除、相依圖（文字清單即可）。工作表編輯器的來源選單把可見衍生表列進去。

### 67.7 驗收（tests/test_derived.py）
input 來源＋join＋filter 物化正確；group_by＋aggregates 正確；衍生表當另一張衍生表來源；環被拒；
`visible=false` planner 看不到、admin 看得到且仍能被引用；auto 在子情境改一格後重算而 s0 不變；
manual 改一格後不變、重載後仍是同一份快照；publish 把 `Part.ReferencePart` 寫進 `ProductToEDPart` 並觸發重規劃；
被引用時刪除回 409；工作表 run／crosstab 以衍生表為來源可跑；英文模式 payload 無中文；黃金摘要與全套測試不變。

補述（v18 收尾）：
- 多一支 `GET /api/derived/{id}?sid=` 回單筆定義與 status（宣告在 `/api/derived/graph` 之後，字面路徑優先）。
- `DELETE` 的 409 `derived.in_use` 回 `detail = {message, dependents:[衍生表 id…]}`；引用它的工作表只以 `worksheets` 清單警告，不阻擋。
- 「planner 以上」＝ admin 與 planner；am／buod／ppd 對建／改／刪回 403 `derived.planner_required`。
- 前端：`/admin` 路由只給 admin，所以另開 `/derived` 路由（planner 導覽列多一個「衍生表」入口），內容與管理後台的衍生表頁相同；
  publish 區塊仍只有 admin 看得到。join 編輯器支援 mode=first 的排序欄（`order`）。
- `auto` 的失效判斷除契約的 stamp 外，再加情境覆蓋層的簽章（sid、表、欄、格數、crc32），因為一般欄位的 what-if 不動 epoch。

### 67.8 資料來源追溯（lineage，v20-db.6）
使用者要能從結果表的任一欄位一路往回看到它是哪張表的哪一欄算出來的。這是**定義層**的推導（不物化、不碰列資料），
所以任何資料量都在毫秒內回。

```
GET /api/derived/{id}/lineage     （要登入；不可見的表對 am／buod／ppd 回 404，同 GET /api/derived/{id}）
→ {
  root:    id,
  nodes:   [{id, kind:"derived"|"table", layer, name(衍生表名；表為 null), visible?, refresh?, columns:[欄名…]}],
           衍生表依相依順序（上游先），再接所有讀到的非衍生表
  edges:   [{from, to, role:"source"} | {from, to, role:"join", type, mode, prefix, on:[{left, right, left_from:{table,col}|null}], columns:[帶進的欄名…]}],
  lineage: {衍生表 id: {source, joins, filter:{q, where:[{col, op, value, from}]}, group_by:[{col, from}],
                        columns:[{col, from:{table, col}|null, via:[tag…]}]}},
  trace:   {root 的每個輸出欄: [{node, col, via?}, …]}   從 root 往上游走到非衍生表（或自動產生的欄）為止
}
```
- `from` 是**緊鄰上游**那張表的欄；`col` 為 null 表示「那張表的列」（count）。`via` 依發生順序列出：
  `join`（join 帶進）、`agg:<agg>`（join aggregate 或 group_by 的聚合）、`group`（分組鍵）、`rename`、`count`、
  `synthetic`（物化時補的 `id`）；原樣帶過的來源欄是 `[]`。
- 推導只看定義：來源表欄位用 `_table_columns_hint`，上游衍生表的欄位用它自己的 lineage 輸出（所以沒選欄、沒 group_by
  的衍生表也含 join 欄）。join 預設（prefix `<表>.`、columns 空＝右表非鍵非 id 欄、同名略過）在 `data/derived.py`
  `_join_defaults` 鏡射 `_norm_joins`，兩邊要一起改。
- 純函式：`dvt.column_lineage(query, cols_of)`、`dvt.trace_column(root, col, lineage)`；端點只負責組 nodes／edges。
- 前端：衍生表清單每列多「追溯」按鈕、相依關係卡的名稱可點，開 `DerivedLineage.tsx`（抽屜，React Flow＋dagre 由左到右）：
  每張表一個節點、欄位一列一列、欄到欄的連線；預設只列「下游有用到」的欄（其餘摺成「另有 N 欄」），可切「全部欄位」；
  衍生表節點上方列 recipe（來源、join on、where、group by）；點一欄＝上下游整條鏈變黑、其餘淡化、連線標 via，
  下方條列出「欄 ← 怎麼來 ← 上游欄 … ← 基礎表的欄」。節點、連線顏色只有墨色與灰（docs/UI-STYLE.md）。
- 驗收（tests/test_derived.py `test_lineage_traces_columns_back_to_source_tables`）：三層鏈（join＋改名 → where＋group_by＋
  聚合 → 再 join）的 nodes／edges／每層 columns／trace 全部對；隱藏表對 am 404；中間層也能查。
- 範例鏈（在正式 8030 上用 API 建，不進 git）：`dv_demo_demand_lines`（IndependentDemand ⨝ Part ⨝ Customer）→
  `dv_demo_open_demand`（Quantity>0、DueDate≥規劃日，依 PartName/Site/ProductFamily 彙總）→ `dv_demo_demand_supply`
  （⨝ OnHand sum ⨝ PartSource first by Priority）。

## 68. 圖表類型（參考 Excel 圖形與其資料形狀）

### 68.1 工作表（table kind）新增 `chart` 設定，舊欄位相容
```
viz    table | kpi | bar | barh | line | area | pie | donut | scatter | bubble | combo | waterfall |
       funnel | treemap | histogram | radar | gauge | heatmap | sparkline
chart: {
  category    類別欄（X 軸／切片／樹的葉）
  series_by   第二分組欄 → 多序列（長格式）；treemap 時是父節點；heatmap 時是欄維度
  measures    [{col, agg, as}]；多個 measure → 寬格式多序列；空＝筆數
  x, y, size  scatter／bubble 的列層級欄（不聚合）
  bins        histogram 分箱數，預設 10（等寬）
  top_n       類別上限，預設 30；時間型標籤（YYYY-MM…）照標籤排序不截；其餘依值排序取前 n
  sort        "value" | "label"
  stacked     "none" | "stack" | "percent"
  cumulative  bool（折線／面積累計）
  target      number | null（kpi／gauge 的目標）
  secondary   [序列名…] 放副軸（combo／line）
  line_series [序列名…] combo 裡畫成折線的序列
}
```
`chart` 缺席時由舊的 `group_by`／`measure`／`agg` 推出 `{category: group_by, measures:[{col: measure, agg}]}`；
`series` 舊欄位照舊回第一個序列，既有磚塊不變。`bar` 維持直條（相容），`barh` 才是橫條。

### 68.2 伺服器端輸出（`worksheet_run` 回 `chart`，在整個過濾後的列集上算）
```
chart: {
  type, categories:[…], series:[{name, values:[…], axis:"primary"|"secondary", kind:"bar"|"line"|"area"}],
  points:[{x, y, size, label}]（scatter／bubble；上限 2,000 列，超過回 truncated:true）,
  bins:[{from, to, count}]（histogram）,
  steps:[{label, delta, start, end}]（waterfall：含起點與累計）,
  tree:[{name, parent, value}]（treemap）,
  matrix:{rows:[…], cols:[…], values:[[…]]}（heatmap）,
  total, target, truncated
}
```
上限：類別 ≤ 200、序列 ≤ 12、點 ≤ 2,000；percent 堆疊每個類別的序列和＝100（空類別為 0）。
純函式放 `engine/charts.py`（`build_chart(cols, rows, chart_cfg, viz) -> dict`），`worksheet_run` 只負責接線。

### 68.3 前端
- `ChartWidget` 改成依 `viz` 分派的 recharts 畫法：Bar／Column（含 stack／percent）、Line、Area、Pie／Donut、
  Scatter／Bubble、Composed（combo＋副軸）、waterfall（堆疊條＋透明基底）、Funnel、Treemap、Radar、histogram（條）、
  gauge（RadialBar＋目標）、heatmap（自繪 SVG 格子，序列色用 slds 的單色漸層）、sparkline（無軸折線）。
  序列色用 `CATEGORICAL`，多序列顯示圖例，tooltip 用 `fmt`。
- `SheetEditor` 的圖形選單分組（Excel 的類別：長條／折線面積／圓餅／散佈／階層／統計／指標），依 `viz` 顯示對應欄位。
- 儀表板分派：所有圖形 viz 走 `ChartWidget`，`kpi` 仍走 `KpiWidget`（可帶 `target` 顯示達成率）。
- i18n：`editor.viz.*` 補齊全部類型（zh／en），`editor.chart.*` 欄位標籤。

### 68.4 驗收（tests/test_charts.py）
長格式多序列、寬格式多 measure、percent 堆疊和為 100、waterfall 累計正確、histogram 箱數與總數、scatter 上限與 truncated、
treemap 父子、heatmap 矩陣、legacy viz 的 `series` 不變、類別與序列上限；前端 tsc 與 build 通過。

補述（v18 收尾）：
- `series_by` 搭多個 measure 時只畫 `measures[0]`（長格式優先）；寬格式的序列名＝`as` 或欄名，重名改成 `agg(col)`。
- histogram 分箱的欄位是 `measures[0].col`；前端儲存時同時鏡射到 `chart.x`，兩種讀法都成立。
- waterfall 預設 `sort="label"`；`cumulative` 先於 `percent` 套用；時間型標籤不受 `top_n` 截斷、上限 200。
- 舊 `series` 唯一的行為差異：時間型標籤改照標籤排序（前端原本就這樣畫）。

## 69. TM32 × BOP：以 TM32 為底的 BOM、BOP 製程段、拆細展開與結構檢視（v19）

取代 `docs/PLAN-v18-TM32-BOP.md` §2–§4 的命名與資料表設計；該文件其餘段落（規模閘門、產能、風險）仍有效。
2026-10-19 以使用者提供的 TM32 BOM 樣本（1,979 列、34 個成品）與 BOP.csv（18 條規則、53 段）對過。

### 69.1 事實與原則

1. PDM 的 TM32 BOM 本身就是「一段一個料號」：每個 service stage（WF、WF Bank、BP Bank、BP、CP、AS、FT）是獨立料號，
   以 `comp_type = SRC`、qty 1、UoM WF 串成鏈。**Part／BillOfMaterial／PartSource 原樣沿用，節點 id 仍是 `{Name}@{Site}`。**
2. BOP 第一層（L1）已在 BOM 裡：`{段料號}_{L1 段碼}` 節點帶 `bop_rule` 與 `segment_seq`，子件掛在被消耗的那一段底下。
   所以**不需要** `ConsumedAtBopCode`，也不需要 ProductRoute。
3. 命名：Level 1（service stage）不加後綴，就是 PDM 的料號；BOP 段用 `_` 疊在料號後面，一層一個 `_`。
   段碼 = BOP 標籤去掉空白（`C4 Bump` → `C4Bump`）。解析靠查表（BopSegment），不靠切字串。
4. 預設值重現舊版：合成 preset 不載任何 BOP 表，黃金摘要不變。

### 69.2 新表

| 表 | 層 | 欄位 | 來源 |
|---|---|---|---|
| `BopRule` | input | `id`（= bop_rule 字串）, `Technology`, `ServiceStage`, `BsmIncluded`(Y/N), `Resolution`(Service Stage／TF1／TM6), `Value`, `Status` | BOP.csv 的規則頭，一條規則一列 |
| `BopSegment` | input | `id`(`{rule}#{seq}#{route}`), `Rule`, `Seq`, `L1`, `L2`, `L3`, `Code1`, `Code2`, `Code3`, `SiteType`(All／Inhouse／OSAT), `SiteValue`, `Route`(All／BSM Inhouse／BSM OSAT…) | BOP.csv 一列一段；同 seq 不同 Route 是替代途程 |
| `TM32Bom` | input | `id`(`{end}#{child}#{parent}`) ＋ 匯出的 47 欄原名 | TM32 BOM 原樣，給衍生表與工作表 join 用，引擎不讀 |
| `BopPolicy` | control | `id`(= 規則 id), `value`, `split_level`(1–3, 預設 1), `alt_rule`(Default／Ratio, 預設 Default), `alt_default`(文字，預設空 = 第一條 Route), `description` | 每條規則一列，`seed_control` 依 BopRule 自動長 |
| `SiteMap` | control | `id`(= SiteType), `value`, `site`(文字), `description` | 每個 SiteType 一列；預設 Inhouse→`INHOUSE`、OSAT→`OSAT`、All→`INHOUSE`，使用者之後給真實廠區 |

`Part` 新增 7 欄：`ServiceStage`, `BopSegment`(L1 段碼或空), `BopRule`, `Technology`, `MaterialCategory`(material_category_1), `CompType`, `EndPart`(Y／空)。

### 69.3 匯入器 `data/import_tm32.py`

`load_folder(store, folder, site_map=None, policy=None)`：資料夾內 `*.xlsx` 第一張表含 `end_part_id` 欄＝TM32 BOM；`*.csv` 含 `bop_rule` 欄＝BOP。
報表形狀同 `import_xlsx`（每表 read／loaded／skipped[原因]）。

| 規則 | 結果 |
|---|---|
| parent = `finished goods` 的列 | 不建 BOM 邊；該子件 `Part.EndPart = Y` |
| 每個 `new_src_part_id` 第一次出現 | 一列 Part；`Type`：Non-TSMC Made → Buy；`sum_src_qty = 0` 且 comp_type INT → Inactive（不規劃）；其餘 Make |
| 廠區 | WF／WF Bank 段且有 `wf_fab_code` → 該 fab；有 BopRule 的段節點 → SiteMap[主途程 SiteType]；其餘 TSMC Made → SiteMap[All]；Buy → 消耗它的父件廠區 |
| 每列（child, parent） | 一列 BillOfMaterial：Assembly=parent、Component=child、`QuantityPer = sum_src_qty`；父 UoM=EA 且子 UoM=WF 時 `QuantityPer = sum_src_qty ÷ gross_die`（gross_die 缺則保留原值並計 skipped `gross_die_missing`）；`Type = comp_type` |
| Make 節點 | 一列 PartSource Type=Make（Priority 1；LeadTime／Yield 空，等主資料） |
| Buy 節點 | 一列 PartSource Type=Buy，`SupplierId = vendor_name` |
| BOM 引用的規則 csv 沒有 | 計 skipped `rule_missing`，節點照載；`Part.BopRule` 仍填原字串 |
| 同一 (child, parent) 重複 | 只建一邊（樣本 0 筆不一致） |

### 69.4 拆細展開 `engine/bop.py`

`chain(rule_segments, level, route=None)` → 依 seq 升冪取主途程（`Route == "All"` 或等於 `alt_default`；兩者皆無則最小 Route 字串），
每段後綴 = `_` + 以 `_` 串接的段碼路徑，取到第 `level` 層、相鄰重複的層省略（L1=L2=L3 只留一個）；**相鄰段後綴相同者合併為一個節點**。
`level = 1` 的結果必須等於 PDM 給的 L1 節點。2026-10-19 樣本對照：兩份檔案共有且有 `_` 節點的規則 4 條，DJ／TMWE84／TMUJ89 相符，`CoWoS-S-BP-Y-TM6-TMVY70` 不符（BOM 的 seq 1 寫 BP、csv 寫 CoW，要問 PDM）；BOM 引用而 csv 沒有的規則 2 條（`CoWoS-S-AS-N-TM6-TMUX48`、`CoWoS-L-AS-N-TM6-TMWE84`，csv 只有 Y 版）。

`expand(store, rule_id, level)`：把 `BopRule == rule_id` 的 L1 節點換成 `level` 層節點——
子件移到該 L1 群組**第一個**子節點，段的消費者接到整條鏈**最後一個**子節點，子節點之間 BOM 邊 qty 1、Type SRC，每個子節點一列 PartSource Make 複製自原 L1 節點。
匯入時依 `BopPolicy.split_level` 執行；`split_level = 1` 不動資料。

主資料解析（規劃中，v19 不實作）：子段節點 → L1 節點 → service stage 料號 → BopRule 預設 → 全域。

### 69.5 API

全部 `need_loaded()`，任何角色可讀。

- `GET /api/bop/endparts?sid=&q=&limit=200` → `{"endparts": [{"node","part","site","technology","customer","rows"}], "total"}`。`EndPart == Y` 的 Part，`q` 對 part 子字串不分大小寫。
- `GET /api/scenario/{sid}/bop/tree?part=&site=&levels=12&split=0` → `{"root": Node, "total", "truncated", "split", "ms"}`。
  `Node = {"id","part","site","type","uom","service_stage","segment","rule","technology","material_category","comp_type","end_part","qty_per","cum_qty","level","children_count","children":[Node],"virtual","late_days","onhand","lead_time","yield"}`。
  `split > 0`：只在回應裡把有規則的段節點依 `chain(rule, split)` 展開成 `virtual = true` 的子節點（不改資料）；`split = 0` 照資料。
  同一節點在路徑上重複出現時只回一次並停止展開（`cycle` 省略，與 §50 同語意）。上限 `_BOM_CAP` 列，超過 `truncated = true`。
- `GET /api/scenario/{sid}/bop/node?node=` → `{"node": Node(無 children), "part_row": {...Part}, "raw": {...TM32Bom} | null,
  "rule": {"id","technology","service_stage","bsm","resolution","value","segments":[{"seq","l1","l2","l3","code","site_type","route","current"}]} | null,
  "policy": {"split_level","alt_rule","alt_default"} | null, "sources": [PartSource 列], "constraints": [SourceConstraint 列],
  "yields": [YieldValue 列], "lead_times": [SNPTimePhasedLeadTimeValue 列], "parents": [{"node","qty_per"}],
  "plan": {"onhand","demand","sched_receipt","planned_receipt","projected_min","late_days","planned_orders"}}`。
- `GET /api/bop/rules?sid=` → `{"rules": [rule 同上含 segments], "policy": {rule_id: {...}}, "site_map": {site_type: site}}`。

### 69.6 前端

- 新頁 `/bop`「BOM × BOP 結構」（AppNav 所有角色可見，位在工作簿之後）。左：成品搜尋（`/api/bop/endparts`）、拆細層級 Segmented（照資料／L1／L2／L3）、樹（antd Tree）；
  節點標題 = 料號 ＋ 段別色籤（WF 藍、BP 紫、CP 青、AS 綠、Bank 灰、Buy 橙、Inactive 淡）＋ `×qty UoM` ＋ 段碼籤（有 BOP 段者）；virtual 節點虛線框。
- 右：節點卡（屬性兩欄）、BOP 規則段鏈（橫向步驟條，目前段高亮，替代途程另列）、來源／產能／良率／前置四張小表、規劃數字一列、父件清單。
- 樹節點點選 → 右側載入 `/bop/node`；雙擊成品切換 root。
- i18n 鍵在 `pages.ts` 的 `bop.*`；型別在 `api/types.ts`（`BopNode`、`BopTreeOut`、`BopNodeOut`、`BopRulesOut`、`BopEndPartsOut`）。

### 69.7 測試

`tests/test_bop.py`（9 條）：`chain()` 的合併、去空白、主途程與 alt_default；自建小資料夾的匯入形狀（EndPart、Buy／Inactive、fab 廠區、EA←WF 除以 gross_die、finished goods 不成邊、rule_missing）、SiteMap 與 BopPolicy 種子、`expand()` level 2 的改接線與可規劃、level 1 不動；樣本資料夾存在才跑的事實測試（527 節點、34 成品、2 條缺規則、L1 鏈相符數）。黃金摘要不變（合成 preset 不載 BOP 表）。
**控制表持久化（§69.2 附帶）**：每個登錄的資料集有自己的 `data/control.<name>.json`（gitignored）；`/api/control/save`／`status` 依目前資料集選檔；重載時先讀該檔的 SiteMap／BopPolicy 給匯入器，再 seed 控制表、再整檔覆蓋。合成 preset 仍用 `data/control.json`。這同時解決 HANDOFF §13 第 11 項。

### 69.8 與 Maestro 匯出合併：TM32 ↔ SNP 主幹（v19.1，2026-10-20）

事實（Sample 0723）：匯出本身已含整套 TM32 BOM（8,801 顆，全部在 `Temp` 廠區，含 `_CoW`／`_RW` 段節點），與 PDM 樣本重疊的 7 個成品子樹完全一致；
SNP 主幹是 `CASDP → SNP`、`JDP → SNP` 的 Planning 邊加 `SNP → SNP` 階段鏈；TM32 與 SNP 之間唯一的橋是 `SrcPartMappingToSNP`（8,885 個來源料號 → 1,341 個 SNP）。

1. 新輸入表 `SrcPartMappingToSNP`（`id` = `SrcPartID`，`SrcPartID`，`SNPName`），由 Maestro 匯出載入，不再列為 no_target。
2. 資料集登錄可帶 `"tm32": [資料夾…]`；載入順序：匯出 → 每個 TM32 資料夾以**合併模式**疊上 → `merge_tm32.enrich()` → 控制表種子 → 該資料集的控制檔覆蓋。
3. 合併模式（store 已有 Part 列時自動啟用）：同名料號**沿用匯出的廠區與列**，只補 §69.2 的七欄與空白的 UoM／TM6／GDPW；匯出已有的邊不再加（計 `already_in_export`）；
   匯出沒有的料號落在匯出放 TM32 料號的那個廠區（SiteMap 未指定 All 時取同名料號的多數廠區，0723 是 `Temp`）。
4. `enrich()`：對 TM32 層級的料號，`ServiceStage` 空的從對應 SNP 名的中段補（只認 WF／WF Bank／BP／BP Bank／CP／AS／FT）；`BopSegment` 空的從 `_` 後綴補；
   AS／FT 段、無任何 BOM 父件、無 `_` 的料號標 `EndPart = Y`。
5. 層級（tier）判定（`merge_tm32.Tiers`，每次請求建）：`CASDP-`／`JDP-` 前綴；名字在 SNPtoJDPtoCASDP.SNP 或 SrcPartMappingToSNP.SNPName 為 SNP；
   名字在 SrcPartID、TM32Bom 或有 ServiceStage 為 TM32（Type=Buy 則 Buy）；其餘 other。
6. API：`Node` 加 `tier`、`link`（`SrcPartMappingToSNP` 或 null）。樹在 SNP 節點底下，除 BOM 子件外再列出它收納的 TM32 來源料號（`link` 節點，`qty_per = null`，`cum_qty` 不變）——
   **只顯示，不進規劃**；要讓需求從 SNP 流到 TM32，之後由政策把對應發布成 Planning BOM（§69.9 待定）。
   `/api/bop/endparts` 加 `kind=end|snp|jdp|casdp`，每筆加 `tier`／`snp`／`jdp`／`casdp`；`/api/bop/node` 加 `mapping {snp, jdp, casdp, tm6, src_parts?}`，`parents[]` 加 `link`。
7. 合併後的 0723：TM32 9,050、SNP 6,577、JDP 14、CASDP 9；成品 5,693；CASDP 樹 1,692 節點 37 ms。

### 69.10 BOP 流程圖（process flow，v19.2）

以 BOP 為主的視圖：一種材料一條泳道，泳道上依序是它走過的 service stage（或拆細後的 BOP 段），子材料在父材料的哪一段被疊上去就畫一條合流邊。
資料從 §69.5 的樹推出來，不另存表。

- `GET /api/scenario/{sid}/bop/flow?part=&site=&split=0&levels=14` →
  `{"root": node id, "split", "lanes": [Lane], "edges": [Edge], "columns": int, "ms"}`
- `Lane = {"id", "material"（prod body／TM6，沒有就料號去掉段碼）, "label"（material + 料件分類3）, "tier", "uom", "feeds": block id | null, "qty": number | null, "blocks": [Block]}`，
  第一條泳道是根材料，之後依深度優先；`feeds` 是這條材料最後一塊流進哪個方塊。
- `Block = {"id"（節點 id，virtual 子段為 `{name}@{site}`）, "part", "stage"（ServiceStage）, "segment", "site", "uom", "type", "tier", "virtual", "col", "buys": [{"part","qty","uom","supplier"}]}`，
  `col` 是版面欄位：根泳道最後一塊在最右欄，往上游每塊減一；子泳道最後一塊在它流入方塊的左一欄。`buys` 是在這一塊被疊上的買進料（不另開泳道）。
- `Edge = {"from": block id, "to": block id, "qty", "uom", "comp_type"}`：子泳道末塊 → 父泳道方塊。
- 泳道判定：子節點 `CompType = SRC`（或 split 產生的 virtual 子段）＝同一材料的上一段，接在同一條泳道；`ADD／INT／CARRIER` 另開泳道；`Type = Buy` 收進 `buys`。
  0723 沒有 CompType 的料號用啟發式：子料號前 8 碼等於父料號前 8 碼（prod body ＋ 版本字母）視為同材料。
- `split` 與樹的語意相同：有規則的段節點換成 chain(rule, split) 的子段，成為泳道上連續的方塊（virtual）。
- 前端：BOM × BOP 頁樹的下方新增「BOP 流程圖」區塊，SVG 版面：x = col、y = 泳道序；方塊標題 = stage（或段碼），下一行料號縮寫，再下一行廠區；合流邊由子泳道末塊右緣畫到目標方塊；
  方塊可點 → 右側節點卡（同 `/bop/node`）；拆細層級共用頁面上方的 Segmented。

### 69.11 需求讀法（v19.3）

資料集登錄的 `"demand"`：`open`（預設；開放量 = Quantity，否則 TotalBookedQty − ShippedQty，零者跳過）或 `booked_future`
（Sample 0723 的 ShippedQty 永遠等於 TotalBookedQty：到期日 ≥ 資料日的訂單以 TotalBookedQty 載入，更早的計 `shipped_history`；
資料日之前的 ForecastDetail 計 `forecast_history`）。sample0723 用 `booked_future`：5,622 張單、2026-07／08 到期、全部同一 TM6 的 SNP。

### 69.12 網路／BOM 種子自我修復（v19.3）

`_default_network_part()` 改成資料驅動：最遲交且底下有 BOM 的節點，依「成品 > TM32- 前綴 > Make」排序；沒有遲交就第一個成品／Make。
`_fill_network_seed()` 只在「存的節點不在資料裡」且（該表記錄的 preset 與目前不同，或沒記錄而節點長得像合成資料 `TM32-00157`）時重指；
使用者自己填的目標即使解析不到也保留（§45）。填入時在 network／bom 區塊記 `preset`。

### 69.13 TM32 資料夾的 Capacity.xlsx（v19.3）

TM32 資料夾裡含工作表 `Constraint` 的 xlsx 視為產能／主資料樣本，欄名直接用 schema 欄名；`Site` 空白 ＝ 料號所在廠區：
`Constraint`（Name／Site／Type）、`ConstraintAvailable`（ConstraintName／Date／Rate）、`SourceConstraint`（PartName／ConstraintName／ConstraintFactor／FixedConstraintFactor）、
`IndependentDemand`（Id／PartName／Customer／OrderType／OrderPriority／DueDate／Quantity）、`PartSource`（只更新 BOM 匯入建的 Make 來源：FixedLeadTime／Yield／Min／Multiple／MaximumQty／OrderPolicy）。
樣本：<一條成品鏈> 這條鏈上三個 key tool（CoW-Bonder-01 20 機時／日、RW-Litho-01 40、AS-Mold-01 30），16 週需求（400／560 高峰／320），
RW／CoW 來源 OrderPolicy=Lot5、MaximumQty=5。產能 what-if 情境（事件重播）：Lot5.maximum_usage=Use、CoW-Bonder-01 Rate 20→8、ConstraintType LoadOnly→Constrained → 9 筆順延。

### 69.14 階層供需報表（hierarchical balance，v19.4）

使用者 2026-10-20 決定：樹從有承載需求／供給的層開始（CASDP → JDP → SNP），TM32 之後再加；各層用各層的單位並標示；桶先用月、元素全列。

- `GET /api/scenario/{sid}/hbalance?root=&kind=casdp|jdp|snp&months=12&from=&q=` →
  `{"months": [...], "from", "kind", "root", "tree": [Node], "total", "ms"}`。
- `Node = {"node","part","site","tier"(CASDP／JDP／SNP),"uom"(Part.UnitOfMeasure),"group","tm6","cells": {month: §57.1 cell},"shortage_total","late_days","children":[Node]}`。
  數字與 `/balance` 同層同節點完全相同（同一個 `_balance`）：CASDP／JDP 的格子是其下 SNP 的彙總，`onhand` 是期初，`balance` 累計。
- `root` 給一個節點（或料號）只回那棵；不給則依 `kind` 列全部根；`q` 保留名字或 TM6 含關鍵字的節點與其祖先。
- 前端 `/hbalance`「階層供需」：左欄樹（節點 ＋ 層級籤 ＋ 單位籤），右邊每月欄；量值切換 demand／supply／balance；「元素列」開關在每個節點下插入 orders／forecast／onhand／sr／fe_supply／wip／planned／casd 列；短缺格標紅。

## 70. 三個模擬情境：共用料、共用機台、WIP cycle time（v19.5，2026-10-20）

使用者 2026-10-20 要求：「Share component 不同產品用同樣物料」「share resource 同一 service stage（CP）多人共用機台」
「線上 WIP 依急件等級有不同 lead time／cycle time（一般 10、hot 7、super hot 5 天）」——三個情境分開做測試資料、真的用系統走一遍、做投影片。

### 70.1 Plain 資料集 `data/import_plain.py`

- 資料夾裡的 .xlsx 以 **schema 表名為工作表名、schema 欄名為表頭**（Capacity.xlsx §69.13 的格式推廣到所有輸入表）。
  有一張 `Part` 工作表（含 Name／Site）即視為 plain 資料集；`State.load` 的判斷順序：TM32 資料夾 → plain → Maestro 匯出。
- 空白 `id`：Part ＝ `Name@Site`，其餘 `<前綴><5 位序號>`（PS／B／D／SUP／OH／C／CAV／SC／AL／MAP）；日期格轉 ISO；
  schema 沒有的欄記在 `import.unknown_columns`；Part 用到但沒宣告的廠區補進 `Site`。
- 用途：手做的情境世界、小型測試世界。真實資料仍走 `import_xlsx`／`import_tm32`。

### 70.2 情境一：共用料（`sim_share_component`）

- 世界：PROD-A、PROD-B（Make，EA，前置 10）都 1:1 用 SUBSTRATE-X（Buy，前置 60，OrderPolicy PTF60：PlanningTimeFence 60、OrderGenerationRule AfterPTF）。
  基板供給：在手 300 ＋ PO 200（8/5）；需求 8/3 起四週 A 150／週（CUST-A，P2）、B 100／週（CUST-B，P1），合計 1,000 對 500。
  Allotment：CUST-A 每月 100（AllotmentRule 不開時無作用）。
- 支援（基準）：BOM 同一子件掛兩個父件即可共用；淨算依需求日先到先得；柵內開不了新單，500 片的補貨凍結到 9/21（遲 38–52 天），Allocation 表為空。
- 最佳化（三個 what-if，都先把 PartType Buy.SupplyShareRule ＝ Use）：
  - S1-a FairShare：OrderPriority P1／P2 AllocationType ＝ FairShare → 7/27 週剩 50 片分 30／20，8/3 週 200 片分 120／80，8/10 週起全缺。
  - S1-b 優先序：P1 PlanningPriority 1、P2 2 → B 先吃飽（7/27 週 B 50／A 0，8/3 週 B 100／A 100）。
  - S1-c 配額 Reserve：PartType Buy.AllotmentRule ＝ Reserve → A 先保留 100／月（7/27 週 A 50／B 0），其餘公平分（8/3 週 A 133.3／B 66.7）。
- 口徑：分配模式下缺口記在 `Allocation`（requested／allocated／short）與 unmet 事件，不再開遲交的計畫單；KPI 的 late_orders 因此歸零、shortage_nodes 仍計。

### 70.3 情境二：共用機台（`sim_share_resource`）

- 世界：PROD-A／B／C（Make，WF，CP 段，前置 7）各吃自己的 WAFER-*（在手 5,000）；一台 CP-TESTER-01（Type KeyTool）
  每日 60 機時（420 h／週），SourceConstraint 係數 A 1.0／B 1.2／C 0.8 h／片。需求每週 50 片一張單：八月五週 A 4／B 3／C 2 張（460 h，110%），
  九月 A 2／B 2／C 1（260 h），十月各 1（150 h）。控制檔：ConstraintType KeyTool ＝ LoadOnly／week，OrderPriority P1／P2／P3 ＝ 1／2／3。
- 支援（基準 LoadOnly）：CapacityLoad 八月五個桶 460／420、overload 40，無順延、無遲交。
- 最佳化：
  - S2-a Constrained：五筆 ConstraintDeferral 全是 PROD-C（PlanningPriority 最大 ＝ 最不急），推到 8/31–9/14 的週；八月降到 380 h；C 遲 35 天。
  - S2-b 加班 60 → 70 h／日（490 h／週）：八月 460 h 放得下，沒有順延。
  - S2-c P3 PlanningPriority 3 → 0：換成 PROD-B 被推遲（B 的單 150 h 一包，要等到 9/28 以後才有整包空間）——批量大小決定能塞進哪個桶。

### 70.4 情境三：WIP 依急件等級的 cycle time（`sim_wip_leadtime`）

- 新開關：`SupplyType.LeadTimeRule`（原 planned → implemented，shape pass）＝ Override 時，在途單到貨日改算
  `StartDate ＋ round(節點來源前置 × SupplyStatus.LeadTimeFactor)`；沒有 StartDate 的列仍用 DueDate。
  `SupplyStatus.LeadTimeFactor`（number，預設 1.0；新）＝ 該狀態的前置倍數（1 一般、0.7 hot、0.5 super hot）。預設值不改任何數字（黃金摘要不動）。
- 世界：PROD-X（Make，WF，CP 段，前置 10）；八批 WIP（ScheduledReceipt Type WIP，各 25 片，Status Normal／Hot／SuperHot，StartDate 7/14–7/23，
  DueDate ＝ StartDate ＋ 10，即餵檔系統的寫法）；需求 7/27 75、7/31 100、8/5 起每週 50。
- 支援（基準）：到貨照餵檔日期 → 7/27 缺 25、7/31 再缺 25，計畫單 7/23 下、8/2 到，遲 6／2 天（late_orders 2）。
- 最佳化：
  - S3-a WIP.LeadTimeRule ＝ Override、Hot 0.7、SuperHot 0.5 → L03（hot）7/25 到、L05（super hot）7/26 到；只剩 7/31 一張遲 2 天。
  - S3-b 再把 WIP-L06（一般，7/22 開工）改 Hot → 7/29 到貨，遲交歸零：「該把哪批升急件」可以直接試。

### 70.5 工具、測試、資料登錄

- `tools/sim_scenarios.py make|seed|report`：產生三個資料夾（`C:/Users/ginlo/Downloads/SimScenarios/<name>/tables.xlsx` ＋ README）、
  各自的 `data/control.<name>.json`、登錄到 `data/datasets.local.json`（today 2026-07-23，與 8020 的 DELTASIM_TODAY 一致）；
  `seed` 開新世代並以 `_replay_change` 建 what-if 情境（事件重播可還原）；`report` 輸出各情境 KPI 與決策表。
- `tests/test_sim_scenarios.py`（5 tests）：plain 匯入／偵測、控制檔種子、三個世界的基準與 what-if 數字（上面各節的數字即測試斷言）。
- 三個世界在 8021 驗證副本上走過並截圖；v19.6 起 8020 可直接在管理後台切換（見 §70.6）。

### 70.6 資料集附帶的 what-if 情境（v19.6，2026-10-20）

- `data/scenario_seeds.py` `SEEDS[preset] = [(名稱, 說明, [(table, key, col, value), …]), …]`：一個資料集「出廠就帶」的 what-if 情境。
  鍵 `SR:<Id>` 以 Id 指 ScheduledReceipt（列 id 在匯入時才決定）。目前登錄：三個模擬世界（§70.2–70.4）與 sample0723 的 §69.13 產能 what-if。
- `app.seed_scenarios(preset, by, owner)`：在目前 base 上分支、複製規劃器、每格改動走 `_replay_change` 並 `_log_change`（事件 `branch` 帶 `seed: true`），
  回傳 `[{sid, name, changes}]`；某格失敗只停那個情境（log），不影響載入。
- `load_dataset()`：開**新世代**時（第一次載入、管理後台切換到別的資料集、`restore=False`）在衍生表發布後呼叫 `seed_scenarios`，結果放 `generate.seeded`；
  同資料集重啟是事件重播（`restore`），`seeded` 為空，不會重複。§46 的世代語意不變：切走時舊世代的情境封存，切回來是新世代＋重新種子。
- `tools/sim_scenarios.py seed` 改為 `load_dataset(preset, restore=False)` 的薄包裝；`SCENARIOS` 名稱保留（指向 SEEDS 的三個 sim 鍵）。
- 測試：`tests/test_sim_scenarios.py::test_load_dataset_seeds_shipped_scenarios`（新世代種子、同資料集 restore 不重複、切換後封存＋新種子）。

### 70.7 情境比對（v19.7，2026-10-20）

- `GET /api/scenario/{a}/diff?vs={b}&decisions=1`（b 預設 s0）回傳：
  - `cells`：**淨差異**。兩邊 overlay 的 (table, row, col) 聯集中，A、B 讀到值不同的格；`side` = a／b／both（哪一邊持有 overlay）。
    同一格改幾次只算一筆；A 改回與 B 相同不列；§63 決策表不算設定。上限 500 筆（`truncated`）。舊欄位 `mine`／`base` 保留。
  - `kpis`：`{a, b, delta}`，各為 §37 `_kpi_numbers`（late_orders、late_nodes、max_late_days、shortage_nodes、planned_orders、over_ceiling_rows…），delta = a − b。
  - `decisions`：`_DIFF_DECISIONS` 三張表以鍵欄對齊——PlannedOrder 用 `ref`、Allocation 用 (node, bucket, demand_ref)、ConstraintDeferral 用 `id`；
    每張 `{key, columns, total_a, total_b, same, only_a, only_b, changed[{key, a, b, cols}]}`，各清單上限 200（`truncated`）。
  - `labels`：出現的表的中英文名；`late_delta`／`planned_delta`／`max_late_delta` 給舊呼叫端。
- 前端 `/app/scenarios/compare?a=&b=`（`pages/scenarios/ScenarioCompare.tsx`）：A／B 下拉（可互換）、指標表、設定淨差異表（誰改的標籤）、
  決策差異分頁（值不同／只在 A／只在 B）。入口：情境清單的「比對」按鈕（目前情境 vs 父情境）與每列的「比對」連結、情境紀錄頁的「比對」動作。
- 測試：`tests/test_sim_scenarios.py::test_diff_compares_two_sibling_scenarios`（S2-b vs S2-a、反向、both、自比）。

### 70.8 真實資料上的 what-if 種子（v19.8，2026-10-20）

使用者 2026-10-20：「資料幫我都弄回來，我要你用原本的資料作情境，你現在用假資料都不見 USER 無感」。8020 切回 sample0723；
三個模擬世界留著可切，但 demo 用的情境改做在真實匯出的列上。

- 種子鍵可以是業務鍵（`app._seed_key`）：`SR:<Id>`（ScheduledReceipt.Id）、`D:<Id>`（IndependentDemand.Id）、
  `PS:<PartName>@<Site>[:<Type>]`（該料在該廠區的 PartSource，可指定來源型別）；其餘視為列 id。事件日誌記的是解析後的列 id，重播不受影響。
- `SEEDS["sample0723"]` 五個情境（數字來自 8021 驗證副本，基準 late 12／planned 63,301）：
  1. 產能：CoW-Bonder-01 20 → 8 機時／日 ＋ Lot5 ＋ Constrained → 9 筆順延、late 21。
  2. 產能＋加班：同上但 8 → 12 → 順延 0、late 12（週 84 機時 ≥ 11 月高峰 70.5）。
  3. 前置：<AS 成品料號> 三個封測廠 Make 來源 FixedLeadTime 0 → 14 → 7/28 的 51,662 顆遲 9 天，late 18、遲交節點 4。
  4. 良率：<RW/RDL 段料號>@DummyMFG Yield 1.0 → 0.9 → KPI 不動，200＋ 張上游計畫單量變。
  5. 需求：<AS 成品料號> 7/28 四張 208 顆的 booking → 250 → 114 張計畫單變，late 不動。
- sample0723 做不出來的兩個主題（資料欄位不夠，不是機制不夠）：共用料分配——5,638 張單只有一個客戶（U337）、一種優先序（High），
  且 horizon 內沒有供給短缺（前置全為 0、計畫單無限制），分配不會發生；WIP cycle time——在途單沒有 Type=WIP、沒有 StartDate。
  要在真實資料上看這兩個，訂單要帶客戶／優先序，WIP 要帶 StartDate 與急件等級（§70.4）。
- 基準資料的已知粗糙處（不改資料）：所有 PartSource FixedLeadTime 0；<TM6>@DummyMFG 的 12 張遲交計畫單是 2024 年的過期需求（late 907 天）；
  AS 段以下的 QuantityPer 連乘讓 AP5_AS 的用料需求到十億級——情境都挑在數字可讀的層（CoW／wafer／成品）。

## 71. 記憶體分布儀表板（v19.10，2026-10-20）

使用者 2026-10-20：「我想要有儀表板看各個 scenario 目前使用 memory 的分布，讓老闆知道真的是 in memory + delta」。
管理後台頁籤 `/app/admin/memory`（引擎事實只出現在管理後台，§40），API `GET /api/admin/memory`（admin，唯讀）。數字是 `sys.getsizeof` 遞迴走訪、
以物件 id 去重（同一個日期字串被幾萬筆事件共用只算一次；-5..256 的整數是直譯器單例算 0）。第一次回答用取樣估算
（頂層 400 個節點、每個節點內完整走訪、其餘節點以「後 1/4 樣本的邊際成本」外推；其他容器每層 160 項），毫秒級；同時把
精確走訪排進背景執行緒（一次一個情境，large preset 的基準約 12 s），算完且情境簽章沒變才替換，頁面在那之前掛「精確值計算中」。
取樣估算會高估 15–40%（跨節點共用的字串），精確值與程序 RSS 對得起來（large：基準 992 MB、RSS 959 MB，差距是資料表的欄平均抽樣）。

### 71.1 量什麼（`core/memstat.py`）

| 層 | 怎麼算 | 基準 | 分支 |
|---|---|---|---|
| 資料表（store） | `Store.mem_bytes()` 欄式表 | 一份 | 0（永遠不複製） |
| 資料 delta | `Scenario.mem_bytes()`：overlay／added／deleted | 0 | 改過的格子（KB 級） |
| 規劃結果 | `PlanResult.nodes` 裡的 NodeResult 物件 | 全部 | 只算分支自己重算的節點：`clone_planner` 複製的是外層 dict，`parent.res.nodes[n] is not child.res.nodes[n]` 才是新物件；加上它重建的 dep 事件串 |
| 指標表 | `res.nodes`／`res.dep`／`res.capacity`／`planner._out` 的 dict／set 外殼（不含被指向的物件） | 一份 | 每個分支一份（15,790 節點約 6 MB） |
| 索引／快取 | Scenario 物件上所有 `_` 開頭的快取：`_mrp_index`（engine Index）、`_fc_cache`（需求轉換）、`_rows_cache`、`_dec_cache` | 一份 | **目前每個情境各建一份** |
| 相依圖 | `planner.graph`；分支與父情境是同一個物件就記 `graph_shared`，有結構改動才自己一份 | 一份 | 多半共用 |
| 程序 RSS | Windows `K32GetProcessMemoryInfo`、Linux `/proc/self/status`、否則 `resource` | — | — |

`report()` 回 `{measured_at, ms, process{rss_bytes,pid,python}, base{store_bytes,tables[{name,rows,bytes}],result_bytes,pointer_bytes,
cache_bytes,graph_bytes,nodes,bytes}, scenarios[{sid,name,parent,owner,is_base,status,changes,updated_at,delta_cells,delta_bytes,
total_nodes,own_nodes,result_bytes,pointer_bytes,cache_bytes,graph_bytes,graph_shared,bytes,pct_of_base}], totals{branches,base_bytes,
branch_bytes,accounted_bytes,other_bytes,full_copy_bytes,saving_x,…}}`。每個情境的量測以（結果物件 id、節點數、last recompute、delta_cells、
epoch、各快取 id）為簽章快取，沒變就不重走；估算與精確各一份快取，`totals.exact`／`pending` 說現在看到的是哪一種。

### 71.2 sample0723 的實測（8021 驗證副本，精確值，2026-10-20）

- 程序 RSS 1,632 MB；算得出來的 1,397 MB（其餘 235 MB 是 Python 直譯器、程式碼、網頁伺服器與暫存）。
- 基準 686 MB：資料表 392 MB（YieldValue 189、BillOfMaterial 72、SNPTimePhasedLeadTimeValue 53、PartSource 34、Part 23）、
  規劃結果 173 MB（15,790 節點；最大節點是 SPIL_AS 的材料，5,630 筆事件）、指標表 13 MB、索引／快取 87 MB、相依圖 20 MB。
- 五個 what-if 分支：資料 delta 每個 0.5–1.5 KB（1–4 格）；自算節點 37–115／15,790、規劃結果 0.5–3.4 MB；指標表 12.9 MB；
  **索引／快取 56–77 MB**。合計每分支 71–93 MB、占基準 10–14%。六個分支合計 710 MB；若每個情境整份複製要 4,119 MB，省 5.8 倍。
- 結論給老闆：資料層確實是 in-memory ＋ delta（KB 對 GB）；規劃層也是 delta（只重算受影響的節點，MB 級）；真正沒做成 delta 的是
  引擎索引——`Index.onhand`、`yields`、`tp_lead`、`where_used` 加 `_fc_cache`、`_rows_cache`，每個情境各建一份、各 56–77 MB，
  佔了分支的八成以上。這是頁面上最醒目的一段，也是下一個最值得做的優化（分支沒碰到的表直接共用父情境的索引段）。
- 改控制表的情境（ProductGroup 之類）會讓 `_control_nodes` 標整張圖為 dirty → 自算節點 15,790／15,790、規劃結果 182 MB，
  合計 273 MB、占基準 40%——那是重算的代價，不是複製。

### 71.3 前端 `/admin/memory`

六個 KPI（程序 RSS、基準、分支數、分支合計、若整份複製、省下倍數）、組成橫條（基準三段 ＋ 分支五段 ＋ 其他）、每情境堆疊條 ＋ 明細表
（改動格子／資料 delta／自算節點 own／total／規劃結果／指標表／索引快取／相依圖共用／合計／占基準 %）、「整份複製 vs 實際」兩柱、
基準資料表前 10 大、量測方法說明。「每 5 秒更新」開關預設開，另一個分頁改格子時這頁的 delta 會跟著長。

## 72. 資料庫版（DbSim，2026-10-20）

> DeltaSim 的完整複本（`C:\Users\ginlo\dbsim`），§1–§71 的每一條都不變；這一節只定義「資料落在 MariaDB」的合約。

### 72.1 落腳處

| 內容 | 原本 | 現在 |
|---|---|---|
| 世代／情境／事件／稽核／設定（§46–§47） | `data/deltasim.db` | MariaDB `loads`、`scenarios`、`events`（payload 為 JSON 文字）、`audit`、`settings`；`persist.py` 的函式與回傳形狀不變，`stats().journal_mode` 回 `InnoDB (版本)` |
| 基準資料（Store） | 每次啟動重讀來源 | 世代開啟時 `dbstore.save_store`：每張 Store 表一張同名表（`idx` 主鍵 = Store 列號、`_types` 每格一個型別字母、欄型別 BIGINT／DOUBLE／TEXT 依整欄決定），`store_tables` 記欄位對應，`store_meta` 記 saved_at／preset／counts／gen。重啟時 `State.load_from_db` 只讀 DB，逐格（含型別）等於原本的 Store |
| 情境 delta | 記憶體 overlay ＋ 事件重播 | 不變，另加 `scenario_delta(load_id, sid, tbl, idx, col, kind, value)` 鏡像：每個事件後重寫該情境的列（commit 連父情境、discard 清空、restore 後整批重建） |
| 使用者、token 密鑰、工作簿、控制表、衍生表定義與快照 | `data/*.json` | `files(name, body, updated_at)`；程式透過 `dbfs.DbPath` 用原本的 pathlib 呼叫；文件不存在時從 `data/<name>` 種入一次 |

### 72.2 行為保證

- 同一個 preset 的 restore（§46）：Store 來自快照，不來自來源檔；事件重播與 resettle 與 §46 相同，所以情境、delta、計畫摘要與重啟前一致（`tools/smoke_db.py` 驗）。
- 新世代：先 `archive_load` 舊世代、`new_load`、`save_store`、`drop_others`（只留當前世代的快照表），再登記 s0、種子情境，順序與 §70.6 相同。
- 快照寫入失敗會讓 `/api/load` 失敗（不會留下沒有快照的世代）；鏡像寫入失敗只記 warning，不影響操作。
- 測試：整套 suite 跑在 `dbsim_test`，每個測試模組開始時 DROP 全部表；檔案常數仍可被 monkeypatch 成真實路徑。

### 72.3 規劃結果落地（路線 A，有歷史）

引擎仍在記憶體裡算；每次重算之後，被算到的節點結果寫成一個 **run**，從不覆寫，所以是歷史。

| 表 | 一列是 | 欄 |
|---|---|---|
| `plan_run` | 一次重算 | load_id、sid、parent_sid、ts、mode（full／incremental／resettle／branch／restore）、trigger（例：`change IndependentDemand.Quantity @ D0000001`）、event_id（對應 events.id）、recomputed、total_nodes、ms、planned／late／max_late_days／shortage_nodes（當時的摘要）、status（writing→done） |
| `plan_node` | (run, node) | part、site、late_days、n_events、n_planned、planned_qty、scrap、unmet、fence、exceptions(JSON) |
| `plan_order` | (run, node, seq) | NodeResult.planned 的一列：receipt_date、release_date、need_date、qty、late_days、exception、其餘欄位放 extra(JSON) |
| `plan_event` | (run, node, seq) | NodeResult.events 的一列：date、kind（demand／receipt／planned／scrap／unmet…）、qty、ref、其餘放 extra |

- 寫入時機（`app._record_plan`，掛在 `_event` 之後）：每個事件寫它引起的那次重算（`ip.last_recomputed` 的節點）；`branch` 事件寫一個 0 節點的標記 run；`commit` 另外寫父情境的重算；`discard` 不寫。新世代的全網規劃寫一個 `full` run（`load_dataset`）；restore 只在該世代還沒有任何 run 時寫 `restore` run（重播不改變計畫）。
- 超過 3,000 節點的整批寫入在背景執行緒進行，`status = writing` 直到寫完；寫入失敗只記 warning，不影響操作。
- 「某情境此刻（或某個 run 當下）的計畫」= 每個節點取鏈上最新的一列：自己的 run，然後父情境**在分支標記 run 之前**的 run，再往上。這和 `clone_planner` 在記憶體裡的繼承規則一致（分支只帶走分支當時父情境的結果）。`dbplan.current_nodes(load_id, sid, at_run)` 回 {node: run_id}。
- 讀取 API（admin，不進畫面）：`GET /api/admin/plan/runs?sid=`、`GET /api/admin/plan/{sid}/orders?at_run=&late_only=`、`GET /api/admin/plan/{sid}/node/{node}?at_run=`。
- 測試：`tests/test_dbplan.py`（載入寫 full、改格只寫被算到的節點、分支鏈解析、as-of 歷史、DB 列等於規劃器）。

## 73. 主資料更新、版本與情境釘住（2026-10-26）

> 使用者：「我會定時從外面把資料倒進去（MariaDB），要有一個地方設定哪張表保留多久，實際 dump 到 history 帶版本；每人最多開 20 個情境；要知道情境和最新版差多少；可以手動把異動覆蓋下來，知道哪些是我改的、哪些是 enterprise data 改的，像 git conflict。」
> 操作版說明在 `docs/REFRESH.md`。

### 73.1 暫存區（外部作業的落點）

- 每張輸入表（`data/schema.py` 的 SCHEMA 扣掉 §63 決策表）一張 **`stage_<表名>`**，欄＝輸入表欄名、全部 `TEXT NULL`，另有 `_row`（AUTO_INCREMENT，順序）與 `_batch VARCHAR(64)`；欄名因 MariaDB 不分大小寫而撞名時加底線（`Id`→`Id_`，`master.stage_cols`）。
- `POST /api/admin/refresh/stage/init` 建表（已存在則補欄）；`POST …/stage/clear {tables?}` 清空；`POST …/stage/load {preset, tables?, batch?}` 把登錄的資料集用 `app._import_store`（State.load 的匯入半段，不碰線上基準）整包倒進暫存；CLI `tools/stage_from_folder.py <preset|folder> [--tables] [--batch] [--clear]` 同義。
- 值的轉換（`master.coerce`）：依基準欄位第一個非空值的 Python 型別（int／float／str）轉；空字串＝None；`*Date` 取前 10 碼；數字欄給非數字 → 該列跳過並記進 `warnings`。
- 列身分＝`id`：暫存空 id 時 `Part` 組 `Name@Site`，其他表 `<prefix>v<ver>-<n>`。

### 73.2 套用＝新版本

`POST /api/admin/refresh/apply {note?, tables?, keep_stage?}`（admin；`GET …/preview` 只算不寫）。`app._refresh_apply`，在 `_REFRESH_LOCK` 下：
1. `_stage_diff`：只看有列的暫存表；每張表對 s0 的視角（`base.get`，含已提交進 s0 的 overlay）比對 → `cells (idx, id, col, old, new)`／`added (row)`／`deleted (idx, row)`；`deleted` 只在該表模式為 `replace`（`upsert` 不刪）。全部沒差 → 400 `refresh.no_change`；暫存全空 → 400 `refresh.nothing`。
2. 新增列先配 idx（`t.n + k`，超過 `INSERT_BASE` 拒絕）；對 **s0 的每個直接子情境** `Scenario.apply_pins(pins)`（§73.4），讓它們的資料一格都不動。
3. 歷史：被動到的表、`keep_versions > 0` 者，把快照表整張 `INSERT … SELECT` 進 **`hist_<表名>`**（欄同快照表＋`load_id, ver, idx`，PK (load_id, ver, idx)），`ver`＝那份內容所屬的版本（＝套用前的 `master_ver`）。
4. 基準就地改：Store 欄位陣列直接寫（`idx < t.n`），同時 pop 掉 s0.overlay 同格（提交進來的值被新版取代）；新增列 `Table.append`（id_index 同步）；刪除列進 `s0.deleted`。`base._bump()`＋`_bump_forecast()`。
5. 基準重算：節點 seeds＝每個被動列（改前、改後）的 `ip._row_nodes`；碰到 CONTROL／LOOKUP／Site 或 seeds 超過三成節點 → `ip.full()`，否則 `invalidate`＋`recompute`（失敗退回 full）。釘住的情境資料沒變，不重算。
6. 落地：`master_version(load_id, ver, ts, by, note, cells, added, deleted, tables JSON, ms)`、`master_change(load_id, ver, tbl, idx, rid, col, kind cell|added|deleted, old JSON, new JSON)`（新增／刪除列整列）、被動到的表重寫快照（`dbstore.save_table`）、`master.purge` 依保留規則清歷史、`ST.master_ver = ver`、暫存表清空（除非 `keep_stage`）、事件 `refresh`（sid s0，payload {ver, cells, added, deleted, tables}）、audit、plan_run（trigger `refresh`）。
- 第 0 版＝載入：新世代在 `load_dataset` 寫 `master_version(ver 0)`；§73 之前開的世代在 restore 時回填。
- 回應：`{ver, cells, added, deleted, tables{表: {cells, added, deleted, staged, history_rows}}, pinned[{sid, cells, hidden, kept}], history, snapshots, purged, plan, warnings, ms, summary, overview}`。

### 73.3 保留設定與情境上限

- `master_retention(tbl PK, mode replace|upsert, keep_versions, keep_days, updated_at)`；預設 replace／5 版／90 天。`PUT /api/admin/refresh/retention {rows[{table, mode, keep_versions, keep_days}], scenario_limit?}`；`POST …/purge` 立即清；`GET …/history/{table}?ver=` 看某版內容。
- 清理規則：每張 hist 表、每個世代，保留最新 `keep_versions` 版，且版本時間（`master_version.ts`）在 `keep_days` 內；其餘整版刪除。
- `settings.scenario_limit`（預設 20）：`POST /api/scenario` 時擁有者名下 active／committed 的情境達上限 → 400 `scenario.limit`（admin 也算，可調上限）。`/api/state` 多 `master_ver`、`scenario_limit`。

### 73.4 情境釘在自己的版本（git branch 語意）

- `Scenario.base_ver`（分支時＝父是 s0 → `ST.master_ver`，否則父的 `base_ver`；存 `scenarios.base_ver`、branch 事件 payload）。`scen_info` 多 `base_ver`（深層情境回最上層祖先的）、`master_ver`、`stale`（父是 s0 且 base_ver < master_ver）、`behind {versions, cells, added, deleted, conflicts} | null`。
- 釘住的實作（`Scenario.apply_pins`）：舊值寫進 overlay 但記在 `pin_cells`（不算 `delta_cells`、不進 commit、`set()`／`unset()` 會解除標記）；新版新增的列進 `deleted` 並記 `pin_hidden`；新版刪掉的列記 `pin_kept`，`rows()` 走鏈時 `dead -= pin_kept`（根到自己）。情境讀到的每一格都和釘住前相同，所以不重算。
- `master.pins_between(load_id, v_from, v_to)` 把 (v_from, v_to] 的 change log 折疊成該情境該持有的 pins（同格多次只取最早的 old；v_from 之後才新增的列其格不算；先增後刪的列不保留）；`app._pins_for` 以 (load_id, v_from, master_ver) 快取。
- 比對頁 `_diff_cells` 每格多 `origin: "mine"|"enterprise"`（持有 overlay 的那邊若只是 pin → enterprise）。
- 落後的情境 **不能提交**（400 `scenario.stale_commit`）；子情境跟著父情境（只有 s0 的直接子情境能更新）。

### 73.5 手動更新（rebase）

- `GET /api/scenario/{sid}/update` 預覽：`{base_ver, master_ver, stale, incoming{cells, added, deleted}, conflicts[{kind cell|row_deleted, table, key, col, base, mine, theirs}], changes[≤200], changes_total, truncated, versions[], labels}`。衝突＝我自己蓋過（非 pin）而企業在同格也改了；`row_deleted`＝企業刪了我改過的列。
- `POST /api/scenario/{sid}/update {resolve{"table|key|col": "mine"|"theirs"}, default?}`（owner／admin）：有衝突沒選 → 409 `update.unresolved`；`row_deleted` 一律 theirs（列已不在，我在該列的格子一併移除）。`Scenario.drop_pins(theirs)`：pins 全拆（基準透出來）、隱藏列恢復、保留列消失、theirs 的格子 unset；`base_ver = master_ver`；重算：被動列改前／改後的 `_row_nodes`（寬表則 full），本情境與所有子孫。事件 `update`（payload {from_ver, to_ver, cells, added, deleted, theirs[[t,key,col]], mine[[…]]}）、audit、`scenarios.base_ver`。
- 畫面：情境清單多「主資料版本」欄（`vN`＋「落後 N 版 · M 格 · K 格衝突」）與「更新」鈕（擁有者／admin）；紀錄頁 highlight＋「更新到最新」；`UpdateModal`（期間版本、衝突逐格 mine/theirs、全部用我的／企業的、會套用的異動）；比對頁「誰改的」旁標「基準舊值（尚未更新）」；管理後台新分頁「資料更新」（`/admin/refresh`：暫存區、預覽、套用、版本紀錄＋看異動、保留設定＋每人上限、歷史內容、情境版本、外部作業接法）。

### 73.6 重啟還原（§46）

- 快照表已是更新後的基準；重播 `refresh` 事件時 `_refresh_enforce(ver)` 只補快照帶不動的：pop 掉提交進 s0 的同格 overlay、刪除列重新進 `s0.deleted`、新增列只在快照寫失敗時補 append，然後基準 `full()`。重播 `update` 事件：theirs 的格子 unset、`base_ver` 設回。
- 重播完：每個 `base_ver < master_ver` 的直接子情境重新 `apply_pins`（在它自己的改動之後，所以我的值贏）；若重播過任何 refresh，s0 以外的 planner 全部丟掉、首次使用時 `full()`（重播前複製的計畫已過期）。
- 已知限制：歷史與快照存的是 Store（不含提交進 s0 的 overlay）；`row_deleted` 衝突不能選 mine；深層情境不能單獨更新；一次套用在 0723 規模若動到寬表會整網重算（約 5 秒）＋每個落後情境更新時各自重算。
- 測試：`tests/test_refresh.py`（10 個：暫存／預覽／套用釘住／衝突 409／mine／配額／歷史與保留／upsert／重啟還原仍釘住且可一次更新到最新）。

## 74. 屬性規劃 ABP（Attribute-Based Planning，2026-10-29）

目的：同一料號的供給依「屬性」限制能給哪些需求。半導體的典型例子：某客戶只收某幾座廠（Fab）做的晶片、某客戶只收某速度等級的料。
對照 Maestro 第 39 章的 supply allotment、forecast consumption 兩項；forecast adjustment（S&OP 共識預測的調整）本系統沒有共識預測，不做。
通用規則同 §61–§64：預設＝前一版行為（沒有啟用的 AttributeMap 列時引擎完全不走新路徑，黃金摘要不變）、開關進登錄簿、增量＝冷啟動。

### 74.1 資料
| 物件 | 欄位 | 語意 |
|---|---|---|
| `AttributeMap`（新 input 表，LOOKUP_TABLES） | id, Type, FromAttributeName, FromAttributeValue, ToAttributeName, ToAttributeValue, Enabled, Weight | 一條規則：需求屬性 From＝值的需求，只能用供給屬性 To 符合 ToAttributeValue 的供給 |
| `AttributeMapType`（新控制表，governs AttributeMap.Type） | supply_selection（Y 預設）、forecast_consumption（N 預設） | 規則用在供給分配、預測沖銷或兩者 |
| PartType | attribute_rule（Ignore 預設／Net）、attribute_excess_rule（Ignore 預設／Use）、attribute_flow_to_common（Ignore 預設／Forecast） | 料件層開關（Maestro 在 MUEPoolNettingType；本系統的池開關也在 PartType，照放） |
| 屬性欄 | IndependentDemand、ForecastDetail、OnHand、ScheduledReceipt、PartSource 各加 `Attribute1`、`Attribute2` | 通用屬性欄；規則也可直接指名既有欄位（例：IndependentDemand.Customer、ScheduledReceipt.Supplier、PartSource.SupplierId、OnHand.Location） |

- 屬性名解析：去掉 `ns::` 前綴；比對欄名不分大小寫；別名 `Customer` 在 ForecastDetail 讀 `CustomerId`、`Supplier` 在 PartSource 讀 `SupplierId`。表上沒有該欄＝該屬性沒在這張表啟用。
- 規則啟用：Enabled 為 Y 或空白；ToAttributeValue 語法錯（範圍兩端不是同型別等）的規則不用，錯誤由 `GET /api/attributes/rules` 回報。
- ToAttributeValue 語法：單值；`a, b, c`（任一）；`<>a, b`（皆非）；`<`、`<=`、`>`、`>=`（數字或 ISO 日期）；`a..b`（含兩端的範圍）。空白＝通用比對（供給值必須等於需求的 From 值）。字串比對去頭尾空白、區分大小寫。
- FromAttributeValue 空白＝凡有此屬性值的需求都適用（搭配空白 To 即「同值才配」）。

### 74.2 需求的屬性與要求
- 需求的屬性簽章＝它在所有已啟用規則的 From 名稱上的非空值，排序後串成 `名=值; 名=值`。只有被至少一條 supply_selection 規則限制的需求才把簽章帶在事件上（`attr`）；不受限的需求不帶，所以只有規則真的限制到的節點（與其下層）才走屬性路徑，其餘節點維持原本的逐日淨算。預測沖銷用的子簽章另帶 `fcattr`。
- 來源：IndependentDemand、ForecastDetail（demand 角色）的列本身；相依需求沿用母件計畫單的 `attr`（Maestro「屬性往下傳」）。在途單被需求用掉時不往下傳（本系統的在途不展開子件）。
- 要求＝簽章套到 supply_selection 規則上得到的條件清單（AND）。權重＝各條規則權重相加：Weight 非 0 用 Weight；否則單值或空白 1.0、清單 1/n、比較或範圍 0.5、`<>` 0.25（最後一項是我們的決定，Maestro 文件該格缺）。

### 74.3 淨算（net pass 的屬性路徑）
啟用條件：節點 PartType.AttributeRule＝Net，**或**節點有帶 `attr` 的需求事件（中間層 Ignore 的料也要分類開單，屬性才傳得下去；Ignore 只是不檢查資格）。
1. 供給批：每列 OnHand 一批（日期＝最早）、每張在途一批（日期＝到貨日），各帶自己的供給屬性值。
2. 需求依序處理：鍵＝(CommitLevel＝High 時的規劃優先序, −權重, 日期, ref)。權重高（選擇少）的先拿。
3. 一筆需求從「到貨日 ≤ 需求日、資格符合」的批裡拿，**最晚到的先拿**（保留早到的給日期更早、權重較低的需求）；資格＝每條要求都成立，供給值空白或表上沒有該欄一律符合（Maestro 規則）。Ignore 節點不檢查資格。
4. 不夠的量在需求日開計畫單：依 Priority（再依 id）找第一個屬性符合的 PartSource；主來源符合就照原本的前置／良率／批量，非主來源用該來源的前置、良率與最小／倍數批量，列上記 `source`。沒有任何來源符合 → 例外 `attribute`（不是供給、不展開，記在 GAP_EXCEPTIONS）。
5. 批量多出來的量成為新批：AttributeExcessRule＝Ignore 只給同簽章的需求；Use 給供給屬性（＝所用來源的屬性）符合的任何需求。
6. 一筆需求一張計畫單（peg＝該需求，`attr`＝其簽章）；安全庫存在所有需求處理完後以總結存逐日檢查，不足開不受限的單（peg 空白）。
7. 計畫單列帶 `attr`、`source`（非主來源時）；explode 時相依需求帶 `attr`；`source` 指到 Transfer 來源時只推到那一列的供應站點，指到非 Transfer 來源時不推任何轉撥。
8. 屬性路徑不支援、直接略過的：庫存池（PoolRule）、效期批（ExpiryRule）、看板、DaysSupply 併單、MaximumQty 拆單、MLS 的 PlanToAvailableDate。MaxPlannedOrders 上限照常（超過後最後一張單吸收缺口）。產能推遲（ConstraintDeferral）照常套用在計畫單上。這些組合在 Maestro 也大多標成「不建議」。

### 74.4 預測沖銷（forecast_consumption＝Y 的規則）
- 只在節點 AttributeRule＝Net 時生效。天花板依 ForecastDetail 列（與 SalesForecast 型的 IndependentDemand 列）的簽章分組；實單依自己的簽章（只取 forecast_consumption 規則的 From 名稱）分組。
- 每組實單先沖同簽章的天花板；AttributeFlowToCommon＝Forecast 時剩下的再沖公共（空簽章）天花板；空簽章實單只沖公共天花板。
- 剩下的預測需求事件 ref 為 `FC:{node}:{月}` 加 `#{簽章}`（公共組不加），帶該組簽章的 `attr`，所以剩餘預測也受供給資格限制。CASD 列依月份加總各組。

### 74.5 輸出與 API
- 計算表 `AttributeAllotment`(node, demand_ref, attr, supply_ref, supply_kind onhand|receipt|planned, date, qty)：屬性路徑把哪批供給給了哪筆需求。
- `GET /api/attributes/rules`：每條規則的解析結果 {id, type, from, from_value, to, to_value, enabled, weight, errors[]}。
- 增量：AttributeMap 任一列改動＝全網 dirty（規則是全域的）；AttributeMapType／PartType 的新欄走既有的控制表 dirty 規則。

### 74.6 驗收（tests/test_abp.py）
- 無規則或規則停用＝計畫與 v73 一致；Maestro 例 1（四個客戶、三座 Fab 的元件 Z）手算；權重改變處理順序；ExcessRule Ignore／Use 的多餘量去向；沒有符合來源 → `attribute` 例外；
  屬性經 Ignore 的中間層傳到下層；預測沖銷分組與 FlowToCommon；增量＝冷啟動；AttributeAllotment 守恆（每筆需求拿到的量＋計畫單量＝需求量）。

## 75. 多層搜尋 MLS 第二階段（2026-10-29）

§64.5 的簡化 MLS 只在「最晚的瓶頸」試三種動作、而且只試第二順位來源。本節補上：多個候選來源與 Maestro 的來源排序、往下一層一層找的連續搜尋、部分規劃（放棄太晚的需求）、搜尋紀錄、全域開關。
預設值全部重現 §64.5 的行為（既有 MLS 測試不改）。

| 開關 | 值 | 語意 |
|---|---|---|
| GlobalSetting.MultiLevelSearchRule | PerPart（預設）／Use／Ignore | PerPart＝看每個料件的 MultiLevelSearchRule；Use＝每個有頂層需求的料件都搜；Ignore＝全部不搜 |
| GlobalSetting.MlsDepth（新） | 1（預設）–10 | 連續搜尋幾輪：每輪在「目前最晚的瓶頸」選最佳動作，寫入後重新看這筆需求，還遲就再往下一個瓶頸找 |
| GlobalSetting.MLSPartSourceLimit | 0（預設＝不限） | 每個瓶頸最多列幾個替代來源候選（仍受 MlsCandidates 總數限制） |
| PartSource.SecondaryPriority、PartSource.MLSPreTargetSequence（新欄） | int | 候選來源排序：Priority → MLSPreTargetSequence → SecondaryPriority → EffectiveInDate → id（Maestro 的 Target 分攤本系統沒有，略過） |
| MultiLevelSearchRule.SourceEffectivityRule | DueDate（預設）／DueDateAndLater／PlannedAvailableDate／AvailableDate | DueDate＝候選來源必須在瓶頸的需求日有效；其餘三個值＝也接受需求日之後才生效的來源（試算會反映遲交） |
| MultiLevelSearchRule.FutureAvailability | Plan（預設）／Ignore | Ignore＝只用既有供給：不列替代來源（新計畫單）候選 |
| DemandType.PlanningRule ＋ GlobalSetting.MlsLatenessTolerance（新） | Full（預設）／Partial；天數（預設 0） | Partial＝搜尋完仍遲交超過容忍天數的頂層需求放棄（MlsDecision action `unsatisfied`），shape pass 把它改成 unmet 事件，不再佔用供給與產能 |
| MultiLevelSearchRule.LoggingRule | None（預設）／UnsatisfiedDemand | UnsatisfiedDemand＝決策列多記 `trials`（每個候選的動作、參數、試算遲交天數），計算表 `MLSActivity` 攤開 |

- MlsDecision 加欄 `level`（第幾輪，從 1 起）、`trials`（JSON 字串，LoggingRule 開啟時才有）；id 不變（`MLS:{ref}:{node}:{action}`），同一需求多輪各一列。
- 計算表 `MLSActivity`(demand_ref, level, node, action, param, late_days, chosen)。
- `unsatisfied` 列：node＝頂層需求的節點，param 空白，after_late＝放棄前的遲交天數；cone＝頂層節點（generic 規則補子孫）。
- 不做（仍 planned）：ShortTermExcess、ScheduledSupplyRule、MLSAllocationRule（Fairshare）、GlobalSetting.MLSSynchronizationRule。
- 控制檔格式（2026-10-29 補）：`POST /api/control/save` 寫 `"format": 2`。沒有 format 的舊檔（§75 之前存的）裡 `GlobalSetting.multi_level_search_rule = Ignore` 是當時只供參考的種子值，載入時略過（保持 PerPart），否則會把所有料件的 MLS 一起關掉；舊檔裡的 Use 照用。MariaDB 快照同理：`store_meta.control_format`（新快照寫 2）缺或小於 2 時，`load_from_db` 把 Ignore 改回 PerPart（`dbstore.migrate_controls`），之後的事件照常重播。
- 驗收（tests/test_mls2.py）：預設＝§64.5 結果；三個來源依排序挑到最好的；MLSPartSourceLimit 截斷；FutureAvailability Ignore 不列來源；SourceEffectivityRule；兩層網路需要第二輪才準時；Partial＋容忍天數放棄需求、其供給轉給別筆；LoggingRule 寫 trials 與 MLSActivity；全域 Use／Ignore；增量＝冷啟動。


## 76. 情境整列新增與 MLS 展示資料（2026-10-29）

### 76.1 `POST /api/scenario/{sid}/rows`
- body `{"rows": [{"table": T, "row": {...}}, ...]}`；一次新增多列到情境（基準 s0 一律 400 `scenario.base_readonly`）。
- 權限：情境擁有者或管理員；控制表（layer control）的列只有管理員能加（403）。
- 驗證（任一失敗整批不寫）：表要在登錄表且是 input 或 control 層，引擎輸出表（DECISION_TABLES、計算表）400；每列要有 `id`；欄名必須是該表的欄；同一批或情境裡已有同 id → 409 `rows.duplicate`。
- 控制表的列先用 `registry.policy_row(表, value 或 id)` 補齊預設值，再蓋上給的欄；輸入表沒給的欄＝None。
- 全部插入後只重算一次（各列 `_seeds_for` 的聯集）；任何例外把已插入的列全部刪回並重算。
- 回傳 `{inserted: {表: 列數}, recomputed, total_nodes, ms, summary}`。
- 事件：kind `rows`，payload `{table:"*", col:"rows", after: 列數, rows:[{table,row}]}`；§46 還原時照原順序重新插入；`rows` 算在變更紀錄（CHANGE_KINDS）裡。

### 76.2 MLS 展示資料（tools/mls_demo.py）
- 全部是 mockup：料件 `MD-*`、站點 `MD1`、客戶 `MDCUST`，自己的控制列 `MultiLevelSearchRule.MDSearch`、`DemandType.MDOrder`／`MDPartial`、`OrderPolicy.MDFrz`（AfterPTF），日期由載入資料的 TODAY 往後推。
- 情境樹：「0 資料」（插入整組列、MLS 關）→「1 開啟 MLS」→ 2–10 各改一個設定（步驟 10 另插入一條 BOP 製程段 WF→CP→AS→FT ＋在 AS 消耗的 BOM 元件鏈 MD-S-*，深度 5、記錄試算）；GlobalSetting 的改動在情境內，也會作用到該情境裡其他會搜的料件。
- 驗收（tests/test_rows_api.py，small 資料集）：各步驟的 MlsDecision 列與遲交天數固定；深度 3 的鏈 MD-B ← MD-B1 ← MD-B2 依「最晚的瓶頸先處理」由下往上修（35→20→10→4）；部分規劃把 MD-DH 改成 unmet 100；全域 Ignore 清空決策；基準看不到任何 MD 列；`rows` 事件可還原。


## 77. 自建表、SQL 工作表與 MCP（2026-11-04）

User 常要 IT 開一個「維護資料」或「看報表（多半是 pivot）」的畫面。本節讓 Claude（Claude Code／Cowork，透過 `mcp/dbsim_mcp.py`）
用口述直接在 DbSim 長出：MariaDB 新表、SQL 邏輯、Workbook／Dashboard。設計理由見
`docs/superpowers/specs/2026-11-04-dbsim-mcp-app-builder-design.md`。規劃引擎（Store、情境、事件重播、黃金摘要）完全不碰。

### 77.1 資料庫與帳號
- 自建表放在 `<DATABASE>_app`（正式 `dbsim_app`、測試 `dbsim_test_app`），`dbconn.app_database()`。
- `dbconn.create_database()`（`tools/init_db.py`、pytest session fixture，root 執行）一併建 `<DB>_app`、把它的 ALL 給應用帳號、
  建唯讀帳號 `DBSIM_DB_RO_USER`（預設 `dbsim_ro`）並只給 `<DB>_app.*` 的 SELECT。密碼 `DBSIM_DB_RO_PASSWORD`，沒設時
  ＝ HMAC-SHA256(應用密碼, "dbsim-ro") 前 32 字（不用多管一個密鑰）。
- app 資料庫裡的系統表：`_tables`（name、body＝表定義 JSON）、`_batches`、`_changes`（每列改前改後 JSON）、`_refs`（ref_ 複本的戳記）。
- 資料庫不存在時所有 §77 端點回 503 `ut.no_database`（提示執行 `tools/init_db.py`）。

### 77.2 自建表（user table）
```
Column { "name": /^[A-Za-z][A-Za-z0-9_]{0,63}$/, "label"?: str, "type": "text"|"long_text"|"int"|"number"|"date"|"month"|"bool"|"datetime",
         "required"?: bool, "default"?: 值, "min"?/"max"?: 數字（int/number）, "choices"?: [值], "lookup"?: {"table": 自建表或 ref_X, "column"},
         "description"?: str }
Table  { "name": /^[A-Za-z][A-Za-z0-9_]{0,47}$/ 且不以 ref_ 開頭, "label", "description", "columns": [Column]（1–120）,
         "key": [欄名]（0–4，業務主鍵＝UNIQUE uk_key；主鍵欄自動 required；long_text 不能當主鍵）,
         "edit_roles": [角色]（預設 ["admin","planner"]；admin 一律可寫）, "owner", "created_at", "updated_at", "rows"(讀取時) }
```
- 實體欄：`_id` BIGINT AUTO_INCREMENT 主鍵、使用者欄（text＝VARCHAR(255)、long_text＝TEXT、int＝BIGINT、number＝DOUBLE、date＝DATE、
  month＝CHAR(7) `YYYY-MM`、bool＝TINYINT(1)、datetime＝DATETIME）、`_updated_at`、`_updated_by`。DDL 不設 NOT NULL／DEFAULT：
  必填與預設由程式檢查（新增欄位到既有表時才不會失敗）。
- 值的轉換（`usertables.coerce`）：空字串＝None；數字可帶千分位；date 收 date 物件、`YYYY-MM-DD`、`YYYY/MM/DD`、`YYYYMMDD`；
  month 收 `YYYY-MM`、`YYYY/MM`、`YYYYMM` 或任何日期；bool 收 true/false/1/0/yes/no/是/否；然後檢查 min／max／choices。

| 方法 | 路徑 | 權限 | 說明 |
|---|---|---|---|
| GET | `/api/ut` | 登入 | `{tables: [Table], types: [...], database}` |
| POST | `/api/ut` | admin | 建表，回 Table（409 同名） |
| GET | `/api/ut/{name}` | 登入 | Table |
| PATCH | `/api/ut/{name}` | admin | `{add_columns?, drop_columns?, update_columns?: [{name, ...要改的}], key?, label?, description?, edit_roles?}`；改型別前檢查每個既有值（`ut.type_change_bad`）；主鍵欄不能刪；換主鍵前檢查重複 |
| DELETE | `/api/ut/{name}?confirm={name}` | admin | 刪表＋它的批次紀錄 |
| POST | `/api/ut/{name}/query` | 登入 | `{q, where:[{col,op,value}], sort, desc, offset, limit≤50000, ids?}` → `{table, key, columns, meta, rows:[{_id, 欄..., _updated_at, _updated_by}], total, offset, limit, can_edit}`；op：`= != > >= < <= contains starts in empty not_empty`；預設依主鍵排序 |
| GET | `/api/ut/{name}/options/{col}?q=&limit=` | 登入 | `{column, values, source}`：choices 或 lookup 欄的不重複值 |

### 77.3 批次寫入（一次操作＝一個批次）
```
POST /api/ut/{name}/batch  {"ops": [Op], "dry_run": true(預設), "note"}
Op = {"op":"insert","row":{...}} | {"op":"update","_id"|"key":{...},"set":{...},"old"?:{...}}
   | {"op":"upsert","row":{...},"old"?:{...}}      // row 有 _id 用 _id；否則用主鍵找；找不到就新增
   | {"op":"delete","_id"|"key":{...}}
→ BatchOut {table, dry_run, ok, batch_id|null, inserted, updated, deleted, unchanged,
            errors:[{i: op 序號|null, col|null, message}], error_count, preview:[{op,_id,key,before,after}]（前 100）, ms}
```
- 先驗證整批（所有 op 依序套在記憶體裡的表上），**任何一格錯就整批不寫**（ok=false、batch_id=null）；dry_run 只回預覽。
- `old`＝樂觀鎖：給了就比對現值，不同 → `ut.conflict`（列不存在而 old 有值也算）。
- 主鍵唯一性看**最終狀態**（批次中途可以互相穿過）；寫入順序：刪除 → 更新（依「目標主鍵的現任持有者先讓位」排序，互換＝循環 → `ut.key_swap`）→ 新增。
- lookup 欄的值要在對照表找得到（`ut.v_lookup`）；寫入權限看 `edit_roles`（403 `ut.no_edit_permission`）。
- 寫入時整張表 `SELECT … FOR UPDATE`；`_batches` 記 kind（edit／bulk／import／pivot／undo）、user、ts、note、筆數；`_changes` 記每列 before／after。

| 方法 | 路徑 | 說明 |
|---|---|---|
| POST | `/api/ut/{name}/bulk` | `{set: {欄: {op:"set"|"add"|"mul"|"clear", value, round?} | 值}, q, where, ids?, dry_run, note}` → BatchOut＋`matched`；add／mul 只限數字欄 |
| POST | `/api/ut/{name}/import?filename=x.xlsx&dry_run=true&note=` | body＝檔案原始位元組（不用 multipart）；.xlsx 讀第一個工作表，.csv／.tsv 先試 UTF-8 再試 cp950；標題對欄名（不分大小寫）或顯示名稱；有 `_id` 用 `_id` 對，否則主鍵；`_delete` 欄為真值＝刪除；→ BatchOut＋`rows_read`、`ignored_columns` |
| GET | `/api/ut/{name}/export?q=&where=JSON&sort=&desc=` | xlsx：`data` 工作表（`_id`＋欄位）＋`columns` 工作表（欄位說明）；改完可原檔上傳 |
| GET | `/api/ut-batches?table=&limit=` | 最近的批次 |
| GET | `/api/ut-batches/{id}` | `{batch, changes:[{_id, op, before, after}]}` |
| POST | `/api/ut-batches/{id}/undo` | `{dry_run}`；反向寫成新批次（kind undo、undo_of），原批次記 undone_by；任何一列在之後被改過 → ok=false、`conflicts`；已復原過 → 409 |

### 77.4 SQL 工作表（worksheet kind `sql`）
```
{ "kind": "sql", "name", "description"?, "sql": "SELECT …",
  "filter": {"q", "where"}, "sort": {"col","desc"}, "columns": [...], "limit": 1..1000(200),
  // 擇一：
  "viz": "table" | §68 圖表 | "kpi", "chart": {...§68...},
  "crosstab": { §43 的 rows/cols/values/totals/limit，values 每個可再帶
                "label"?: str, "edit"?: {"table": 自建表, "column": 欄, "keys"?: {維度: 主鍵欄}} } }
```
- SQL 守門（`usertables.scan_sql`）：只能一句 SELECT 或 WITH…SELECT；尾端 `;` 可以；字串與註解裡的 `;`、關鍵字不算；
  拒絕 `/*! */` 可執行註解與 `INTO OUTFILE/DUMPFILE`。存工作表時就檢查（400）。
- 執行：唯讀帳號、`SET SESSION TRANSACTION READ ONLY`、`max_statement_time=20`、`sql_select_limit=50001`（最多 5 萬列，多的標 `source_truncated`）。
  唯讀帳號讀不到 `dbsim` 本庫（`files` 有帳號與 token 密鑰）。
- `POST /api/sqlsheet/run {id? | worksheet?, offset, limit, q}`：存過的工作表用 id（任何登入者）；未存的 inline 工作表只限 admin／planner。
  - 沒有 crosstab：回與 `/api/worksheet/run` 相同的形狀（columns、rows、total、offset、limit、key=null、editable_columns=[]、series、chart）＋`layout`（table|chart）、`refs`、`source_truncated`、`sql_ms`。
  - 有 crosstab：回 §43 的形狀＋`layout:"pivot"`、`editable: [ {table, column, keys:{維度: 主鍵欄}} | null ]`（每個值一個）、`editable_reason: [str|null]`。
- **可寫回條件**（`_edit_target`）：值宣告了 edit；維度都不帶日期桶；目標表存在、欄存在且不是主鍵；列維度＋欄維度對到的欄（`edit.keys`，預設同名，不分大小寫）剛好等於目標表主鍵；
  使用者角色在 edit_roles；而且這次結果裡**每一格最多只加總了 1 列**（join 把列放大時自動變唯讀，理由 `ut.edit_grain`）。
- `POST /api/sqlsheet/write {id, changes:[{keys:[列維度值], col: 欄鍵, vi: 值序號, old, new}], dry_run, note}`：每格變成目標表的 upsert（old→樂觀鎖），
  每張表一個批次（kind pivot）；所有表都先 dry-run 通過才真的寫。欄鍵是（全部）／（空白）→ 400。回 `{ok, dry_run, batches:[BatchOut]}`。
- `POST /api/sql/run {sql, limit}`（admin／planner）：給作者（MCP）試跑，回 `{columns, rows, total, truncated, ms, refs}`。

### 77.5 DbSim 資料的參考複本 `ref_<表>`
- SQL 裡出現 `ref_<表名>`（不分大小寫；登錄表或衍生表 id）時，執行前把**引擎 s0** 的那張表（`_table_rows`，含提交進 s0 的 overlay；計算表當場物化）
  複製成 `<DB>_app.ref_<表>`。戳記＝[load_id, master_ver, chain_epoch, chain_fepoch, depoch, 計算表時的規劃結果 id, overlay 簽章]（衍生表用 §67.3 戳記），
  SHA1 後存 `_refs`；戳記沒變就不重抄。先寫 `ref_X__new` 再 `RENAME TABLE` 換上，查詢中途不會讀到半張表。
- 欄名不分大小寫衝突（`id`／`Id`）時後者補 `_`（`Id_`）；型別依值推（全整數 BIGINT、全數字 DOUBLE、否則 VARCHAR(255)／MEDIUMTEXT）；
  主鍵欄與常見 join 欄（Name、PartName、Site、Part、Product…）加索引。
- **限制**：只有 s0（基準），看不到 what-if 情境；第一次讀大表（例如 YieldValue）要幾秒。
- `GET /api/sql/refs` → `{available:[{name, ref, layer, label}], copies:[{name, source, rows, columns, refreshed_at, ms}]}`；
  `POST /api/sql/refs/{name}/refresh`（admin／planner）強制重抄。

### 77.6 維護表格（worksheet kind `datagrid`）
```
{ "kind": "datagrid", "name", "table": 自建表, "columns": [...](空＝全部), "filter": {"q","where"},
  "sort": {"col","desc"}, "limit": 1..5000(500), "readonly": bool }
```
- 畫面（`DataGridSheet.tsx`）：可編輯格（依型別；choices／lookup 是下拉）、新增列、刪除勾選列、從 Excel 貼上一整塊（從焦點格開始，超出的列＝新增）、
  改過的格先標色暫存 → 「儲存」送一個批次（錯誤標回格子）；「整批改」對話框（篩選中的列或勾選的列，設值／加減／乘比例／清空）先預覽再寫；
  下載 xlsx、上傳 xlsx 先預覽再寫；「批次紀錄」可復原。
- SQL pivot（`SqlSheet.tsx`）：可寫回的值格可直接改（暫存→儲存）；「整批改」選一個可寫值＋欄鍵範圍＋篩選中的列，設值／加減／乘／複製前一欄。
- 儀表板磚：datagrid 顯示唯讀精簡表；sql 依 layout 用 TableWidget／ChartWidget／KpiWidget（資料來自 `/api/sqlsheet/run`）或精簡 pivot。

### 77.7 MCP（`mcp/dbsim_mcp.py`）
- Python 標準庫寫的 stdio MCP server（JSON-RPC 2.0、protocol 2025-06-18），只呼叫上面的 HTTP API；設定 `DBSIM_URL`、`DBSIM_USER`、`DBSIM_PASSWORD`
  （或 `DBSIM_MCP_ENV` 指向一個 env 檔）。工具清單與用法見 `mcp/README.md`。
- 寫入類工具（寫資料、整批改、匯入、復原）預設 dry_run，Claude 先把預覽給人看再送 `dry_run:false`。

### 77.8 驗收（tests/test_usertables.py）
建表與 UNIQUE 主鍵、壞規格六種、改欄（型別檢查／主鍵欄不能刪／換主鍵查重複）、dry-run 不寫、一格錯整批不寫、upsert 依主鍵＋unchanged 計數、
樂觀鎖衝突、主鍵重複與互換、整批乘 1.1＋復原＋不能復原兩次、被改過不能復原、刪除復原回原 _id、edit_roles、lookup、xlsx 匯入（顯示名稱標題、_delete、忽略欄）、
匯出再匯入、CSV UTF-8／cp950、SQL 守門五種、唯讀帳號讀不到本庫也寫不了、列上限、ref_ 戳記不變不重抄、API：DDL 只限 admin、存檔驗 SQL、
pivot 可寫回與樂觀鎖、join 放大／維度不等於主鍵 → 唯讀、圖表工作表、inline 只限作者、HTTP 匯入匯出、真實 ref_Part 列數。

## 78. 往上算（Maestro 的 CTP）、owner 篩選的全階釘對、Transfer 來源規則（2026-11-09）
起因：老闆的「四大能力」投影片（Backward／Forward 兩輪接力、全階 pegging、Concurrent Planning、案例 HBM 卡關）。對照後發現三個缺口：
(1) 只有往回推（淨算），沒有「從最底層的料一層層往上算出可用日」的第二輪；(2) 全階 pegging（§64.4）一次串整個網路，0723 上吃到 9–10 GB 仍算不完；
(3) 一個節點有多列 Transfer 來源時，計畫單把全量推給每一列（需求被乘倍）。本節照廠商文件（RR_DataModel 第 18 章 Capable-to-Promise calculations；
RR_Author p.482–484 owner reference）補齊，三者皆不改計畫本身的預設結果。

### 78.1 Transfer 來源規則（`GlobalSetting.TransferSourceRule`，explode pass）
- All（預設＝78 之前的行為）：計畫單把全量推給節點上每一列 Transfer。Primary：只推給供應這張單的來源——節點的主來源（Priority 最小，同值取第一列；
  SourceEffectivity ＝ Y 時取到期日有效者）；主來源不是 Transfer（例如 Make）就不推。§74 帶名來源的單照舊只推給該來源。
- 0723 的 DC→3 個 AS 廠、AS 廠→4 個 BP 廠全是同 Priority 的 Transfer，All 下需求最多被乘 12 倍；建議在 0723 設 Primary（目前只在案例情境裡開）。

### 78.2 往上算（`engine/available.py`，淨算之後、不改計畫）
- 順序：每個節點在它取用的所有子件之後（由實際的相依需求事件建圖，含替代 `SUB:` 與分配 unmet）。
- 供給段：在手（今天可用；扣掉報廢）、在途／聯產品收料（其日期）、計畫單。計畫單自己的日子＝max(receipt_date, need_date＋late_days)——圍籬、
  今天的開工夾擠、產能推遲都已在這兩欄。有子件的計畫單依子件到料拆段：前 x 顆要等每個子件都交了 x 顆份（各子件累計曲線取最小），再加前置時間，
  且不早於自己的日子；子件補不到的份為 None（沒有供給）。
- 分配（第 18 章 Allocation of supply to demand）：供給依可用日由晚到早；需求兩串——依交期、依優先序，皆由晚／低到早／高。最晚的供給給最晚交期的需求，
  若對它會遲交：還有多餘供給就先算成多餘，否則給優先序最低、最晚的需求。需求多於供給時先從優先序串頂端（最低優先、最晚）切掉，那部分沒有可用日。
  `PartType.ATPCTPRule` ＝ Latest 先把最晚的供給切成多餘；Earliest（預設）讓晚到的供給先落到多餘。優先序＝`OrderPriority.PlanningPriority`（越小越重要；
  非 IndependentDemand 為 100），相依需求帶它所屬頂層需求的優先序。
- 需求的可用日＝分到的供給中最晚者；準時量＝交期前到的量；一張計畫單內先湊齊料的那幾顆先完成（不另開關，等同廠商的 incremental availability）。
- 卡關料（GatingPart）：每個供給段記住是誰的日子決定了它——自己的日子（fence／capacity／lead_time／receipt／onhand／plan）或綁住它的子件的卡關料；
  遲交的頂層需求取最晚那段的卡關料；原因是 capacity 時另給 GatingConstraint（推遲單的 constraint）。
- 計算表（不存檔、隨計畫重算；結果快取在 PlanResult 上，以節點結果物件的身分為鍵）：`CTPDemand`（每筆獨立需求的可用日、準時量、遲交量與天數、卡關料）、
  `CTPPlannedOrder`（每張計畫單的可用日與準時量）、`SupplyDemand`（每節點單階分配）。

### 78.3 owner 篩選的全階釘對
- `WhereConsumedForDemand`（owner＝IndependentDemand）：由指定需求往下，每一層用到哪些供給、需要日、可用日、是否晚到；
  `LateSupply`（同 owner）：其中可用日晚於需要日者（第 18 章 Late supply calculations）；`WhereConsumed`（owner＝Part@Site）：該節點每批供給最後服務哪些頂層需求、各多少。
- 釘對沿 78.2 的分配走：一張計畫單的第 k 顆對到各子件分配的第 k 顆（依可用日排序的位置），身分對應、不按比例攤。
- 沒有 owner 就什麼都不算（API 回 note 說明 owner 要給什麼）；`/api/table/{name}?owner=` 為逗號分隔的需求 id 或節點。
- 整網表 `WhereUsedDemand`／`WhereUsedSupply`（§64.4）在節點數 > `FULL_PEG_NODE_LIMIT`（5,000）時拒算，回 400 `pegging.too_large` 指向上面三張表。

### 78.4 API 與畫面
- `GET /api/scenario/{sid}/available?demands=&q=&late_only=&limit=` → `{rows: CTPDemand＋segments, total, demands, late_demands, ms}`；
  `GET /api/scenario/{sid}/available/demand?id=` → `{demand, consumed, late}`；`GET /api/scenario/{sid}/available/supply?node=&supply=` → `{node, supplies, rows}`。
- 前端 `/app/promise`「可用日與釘對」（nav 與 Balance 同角色）：需求清單（可用日、準時量、遲交天數、卡關料與原因、分批可交）→ 點一列看逐層用料、遲到的供給 →
  點「這批影響誰」看由料往上的 WhereConsumed。

### 78.5 與廠商的差異（未做）
SplitLateSupply 與「重新分配晚到供給以提高準時量」、CTP 內的公平分配、在往上算裡重新排產能（產能仍是淨算時的推遲 §63.1，往上算只承接推遲後的日期）、
DataDate、VMI、分配覆寫（allotment overrides）。

### 78.6 驗收（tests/test_available.py）
廠商文件第 18 章的 AAA/BBB/CCC 例（AAA 11-22 可用、卡關 CCC、CCC 與 AAA 兩筆 LateSupply、多餘的 50 個 CCC 不服務任何需求）；投影片案例
（A 375 準時＋25 個 2/8、B 600 個 2/8、卡關 HBM（圍籬）、各層可用日 12/05→12/15→12/20 與 1/24→2/3→2/8、釘對 3,000＋200／4,800、由料往上 25＋600、
計畫不動；S1 圍籬 12/1 → 12/30、S2 12/20 → 1/18）；owner 表沒有 owner 為空；Transfer 規則 All／Primary。test_knobs 探針網路加第二列 Transfer（PS-MOV3）。

## 79. 往上算對齊 Maestro：改期的在途單、往上算裡的產能、IncrementalRule、公平分與準時重分配；母情境改動帶到子情境（2026-11-09）
起因：78.5 列的差異與「四大能力」案例裡找到的兩個問題。照廠商文件 RR_DataModel 第 14 章（netting 的 Supply：Reschedulable／RecommendOnly）、
第 18 章（Incremental availability、Allocating limited supplies、Improve on-time quantity by reallocating late supply）、第 29 章（Constraint Analysis）補齊。
預設值下計畫（淨算結果）不變；往上算的預設改了一處：`Part.IncrementalRule` 預設 Off，計畫單不再自動拆段（78.2 是一律拆），要拆的料件設 On（0723 有 15,573 顆是 On）。

### 79.1 改期的在途單（`SupplyStatus.RescheduleRule`，shape＋net pass）
- Reschedulable／RecommendOnly：在途單不在到期日加進庫存；淨算掃到缺口時（計畫單之前）依到期日順序整張拿來用，用在那天（RecommendedDate）；
  沒有缺口用到的在途單不算供給。往上算的可用日：Reschedulable ＝ 建議日，RecommendOnly ＝ 自己的到期日（ATP 同）。其他規則照到期日。
- 池（Pool）、效期批、屬性規劃（PartType.AttributeRule ＝ Net）的料件照舊用到期日。
- 計算表 `RescheduleRecommendation`（ref、node、rule、qty、due_date、recommended_date、resched_date；沒被用到的兩個日期為空）。

### 79.2 往上算裡的產能（ConstraintType.ProcessingRule ＝ Constrained）
- 有受限產能的來源，計畫單依 `PlanningPriority`（所屬頂層需求）→ 計算開工日 → ref 排隊，從 max(湊齊料日, 計算開工日) 那桶起吃產能（週／月桶，
  `ConstraintType.Bucket`；桶容量＝`ConstraintAvailable` 每日 Rate 加總，所有節點共用一本帳）；每顆在拿到產能的桶開始日＋前置時間可用，且不早於到期日。
  計算開工日＝release_date；淨算推遲過的單（deferred_from）改用 max(今天, 需要日−前置)，到期日改回需要日——推遲由往上算重新排，不再疊加。
- 最多往後掃 120 桶，掃不到的份沒有可用日。卡關原因 capacity、GatingConstraint ＝ 決定那份的產能。計算表 `CTPCapacity`（constraint、bucket、available、used、remaining）；
  `CTPPlannedOrder` 加 `gating_constraint`。
- 淨算的產能 pass（§63.1）照舊整張推遲；往上算的產能是另一本帳，只影響可用日。
- 差異：同一條產能被幾個節點共用時，節點依往上算的順序（子件先）吃產能，優先序只在同一節點的單之間排；廠商是全部吃這條產能的供給一起依優先序排。

### 79.3 拆段、公平分、準時重分配
- `Part.IncrementalRule` ＝ On：計畫單依子件到料拆段（78.2 的做法）；Off：整張等最後一個子件，一段。
- 公平分（`PartType.SupplyShareRule` ＝ Use 的料件）：同一優先序、同一 `GlobalSetting.AllocationBucket` 區間、`OrderPriority.AllocationType` 為 FairShare／EqualShare 的需求，
  把分到的供給由早到晚重新攤：FairShare 依需求量比例、EqualShare 平均，各自總量不變。
- `PartType.OnTimeAllocationRule` ＝ ImproveWithTolerance：分配後把晚於需求容許日的供給收回（容許日＝到期日所在 `GlobalSetting.ForecastCalendar` 區間〔Everyday／Week（預設）／Month〕
  的最後一天，再加 `Part.UnsatisfiedDemandTolerance` 個區間），未滿足的需求依標準順序（CommitLevel High 依優先序、否則依交期）先拿容許日內最晚的空供給，再拿最早的空供給。
- 淨算留下的 unmet（分配 pass 的短缺、Partial 需求型別）在往上算仍是需求，晚到或多餘的供給仍會分給它（78.2 是直接當沒有可用日）。

### 79.4 CTP 試算走往上算
`promise.ctp(..., forward=True)` 在試算分支上跑往上算，回 `ctp: {available_date, on_time_qty, late_qty, late_days, gating_part, gating_node, gating_reason,
gating_constraint, segments, ms}`；`POST /api/scenario/{sid}/ctp` 預設開（body `forward: false` 可關），`/api/ctp` 與 MLS 不跑。

### 79.5 母情境改動帶到子情境
母情境改一格（`/change`、`/changes`、`/api/table/{name}/cell`）或整列新增（`/rows`）後，底下每個情境（子、孫）重算同一批節點（`_propagate_down`，失敗則整網重算），
回應多 `propagated: [{sid, recomputed, ms}]`；§46 重播同樣帶下去。之前子情境讀得到新值但計畫不動，要等別的改動弄髒那些節點。

### 79.6 情境比對的天文數字（不是程式問題）
0723 TM32 的 BOM 在 B2／DummyMFG 一帶有近乎互為子件的兩列（晶圓 ×7128 AS、AS ×0.000287 晶圓），計畫量乘到 1e21–1e40（s0 有 580 個節點 > 1e9）。
要從資料端修（或在 import 時擋），引擎照資料算。

### 79.7 驗收
tests/test_available.py：改期（Scheduled 要開單／Reschedulable 拉到 11-20 準時、多的那張不算供給／RecommendOnly 仍 12-01 可用）；IncrementalRule Off 整張 2/8；
投影片 S3（CoW 每週 250：A 250＠12-20、125＠12-22、25＠12-30，B 225＠12-30、250＠1-05、125＠1-12，B 卡 CoW 產能 CW）；公平分／平均分各半；unmet 收到 11-25 的晚到供給；
CTP 試算的 ctp 區塊；API：母情境改 Part 與 PartType 後子、孫情境等於整網重算。test_knobs：探針網路加 OTA（ImproveWithTolerance）、計畫觀察值加往上算結果。

## 80. CD to JD 工作區（自建表，照 Temporal demo；2026-12-01）

和 §56 無關（§56 是照 Kinaxis 的做法，寫 DemandAllocation／ForecastDetail）。這裡只用 §77 的自建表與既有 API，不讀寫引擎表，後端沒有新增端點。

- 表（`dbsim_app`）：`cdjd_batch`（Batch；Customer、Version、UnmappedAction Wait|Skip|Reject）、`cdjd_cd`（Batch＋Line；CPN、Month、Qty）、
  `cdjd_cpn_map`（CPN→JDP）、`cdjd_pbom`（JDP＋SNP；Pct、TM6）、`cdjd_tm6`（GDPW、AS_Test、SortM）、
  `cdjd_jd_version`（Batch＋JDVersion；Status Draft|Submitted|Rejected、SubmittedBy、Note）、
  `cdjd_edit`（Batch＋JDVersion＋Line＋SNP；Die、Month、Note）、`cdjd_jd`（同 key；送出時凍結的列＋FrozenAt）。
- 換算（`web/src/pages/cdjd/logic.ts`，瀏覽器端）：CPN→JDP；顆數依 Planning BOM 比例拆 SNP（最大餘數法，同餘數時 SNP 名稱小的先）；
  片數＝顆數 ÷（GDPW×AS_Test×SortM）無條件進位；某版本套用「JDVersion ≤ 該版本」中最新的那一列修改（整列取代）。
- 階段不存：沒有 CD→Waiting for CD；有對不到的列且 Wait→Mapping decision、Reject→Rejected；最新版本 Draft→AM review（已有送出版本則 AM revising）；
  Submitted→Submitted。JD Current＝對照已過關的批次裡最高的 Submitted 版本。之後套 workflow 引擎時，引擎只要經 `/api/ut/*` 寫這幾欄。
- 送出（Submit）：先把該版本的列 upsert 進 `cdjd_jd`，再把版本設成 Submitted；兩次寫入不是同一個交易，第二步失敗時重按即可（upsert）。
- 畫面 `/app/cdjd`（總覽：KPI、五段各有幾批、JD Current 片數×月、最近送出、批次清單）與 `/app/cdjd/:batch`（五段 path、對照決定、
  配量可直接改、計算過程、版本歷史與兩版比較）。導覽「CD to JD」對 admin／planner／am 顯示。頁面文字目前只有英文。
- 另有通用 workbook「CD to JD Conversion」（主檔維護用）；在 workbook 裡直接把版本改成 Submitted 不會凍結，要跑 `cdjd/dbsim_freeze.py`。

## §81 Interface style: Ant Design (branch ui-antd)

- `web/src/app/ui.ts` holds the interface style: `antd` (default on this branch) or `ledger` (the earlier achromatic style). It is read once at load from `?ui=antd|ledger`, then `localStorage["dbsim.ui"]`; the user menu has "Interface style", which reloads the page.
- `app/theme.ts` keeps two palettes under the same names (`slds`, `CATEGORICAL`, `antdConfig`, `agTheme`), so Ant Design, AG-Grid and charts follow the style. `styles/slds.css` sets the same `--ds-*` variables under `:root[data-ui="antd"]`; the ledger-only overrides of Ant Design classes are scoped to `:root[data-ui="ledger"]`.
- Shell: in the Ant Design style `AppShell` is an Ant Design `Layout` with a collapsible side `Menu` (`useNavItems()` in `shell/AppNav.tsx` is the one list of entries for both styles) and a white header. `StatusBadge` renders an Ant Design `Tag`, `EmptyState` an Ant Design `Empty`.
- `pages/cdjd` is built from Ant Design components in both styles (Card, Statistic, Steps, Table with summary, Segmented, Alert, Tag, List, Form, InputNumber). Logic (`logic.ts`) and the user tables are unchanged.
- No backend change.

## §82 工作表的資料來源追溯、側欄深淺色、品牌名稱（2026-12-01，分支 ui-antd）

### 82.1 目的
工作表不一定是把一張存著的表原樣呈現：可能 join 了別的表、讀衍生表（衍生表又讀衍生表）、或是一句 SQL 讀好幾張自建表與 `ref_` 複本。
這些都是設定出來的，operation 人員要看得到「這張工作表的數字從哪裡來，整條路」。推導只讀定義，不執行、不物化。

### 82.2 API
| 方法 | 路徑 | 權限 | 說明 |
|---|---|---|---|
| GET | `/api/worksheets/{id}/lineage` | 登入 | 一張工作表的完整路徑（404 `ws.not_found`） |
| GET | `/api/worksheet-lineage` | 登入 | `{worksheets: {id: {mode, depth, sources, intermediates}}}`，每張工作表一筆摘要（後三者是數字） |

```
LineageOut { sheet: {id, name, kind}, root: "ws:<id>",
  mode: "direct" | "calculated" | "engine" | "composed",
  depth: int,                       // root 的 level
  sources: [node id],               // 讀得到的最上游（沒有再往上的節點），排序
  intermediates: [node id],         // 路上的衍生表，排序
  nodes: [Node],                    // 依 level 由小到大，工作表最後
  edges: [{from, to, role: "source"|"join"|"sql"|"engine"|"writeback", ref?: bool}],
  sql: str | null,                  // SQL 工作表的原文
  writes: [{table, column|null}] }  // 這張工作表會寫回的自建表（datagrid＝整張表；SQL pivot 的 edit 值）
Node { id, kind: "table"|"usertable"|"derived"|"worksheet"|"engine"|"unknown", layer, name, columns, ops: [Op], level,
       // usertable: table, key   derived: refresh, visible, publish   worksheet: sheet_kind }
Op = {op:"source", table} | {op:"join", table, type, mode, on:[[左,右]], columns, aggregates}
   | {op:"filter", q, where:[{col, op, value}]} | {op:"group", by, aggregates:[{col, agg, as}]}
   | {op:"select", columns:[{col, as}]} | {op:"sql", tables, ctes:[{name, reads}], final:[名稱]}
   | {op:"pivot", rows, cols, values:[{col, agg}]} | {op:"chart", viz} | {op:"engine", view}
```
- 節點 id：登錄表與衍生表用表名；自建表 `ut:<name>`；找不到的名稱 `?:<name>`（kind unknown）；引擎 `engine`；工作表 `ws:<id>`。
- `level`＝從最上游走到這個節點最長的讀取路徑長度（寫回的邊不算）；儲存的表是 0。
- `mode`：pivot／network／bom／balance＝`engine`；只讀一張登錄表或自建表、而且沒有 join／彙總／SQL／樞紐＝`direct`
  （那張表是計算層時＝`calculated`）；其餘＝`composed`。SQL 工作表一律 composed（邏輯在 SQL 裡）。
- 衍生表節點的 ops 來自它的 `query`（§67.2），並往上展開到非衍生表為止。
- SQL 工作表：用 `usertables.scan_sql` 的識別字比對自建表名與 `ref_<表>`（`ref_` 的邊帶 `ref: true`，衍生表的 `ref_` 會繼續往上展開）。
  `ctes` 是 `WITH` 的每一段和它讀的名稱（表或前面的段），`final` 是最後那句 SELECT 讀的名稱；字串與註解先去掉。
  認不出 `WITH` 形狀時 `ctes` 為空。CTE 名稱與自建表同名時會被當成自建表（已知限制）。
- 欄位層級的追溯仍只有衍生表有（§67.8）；本節是表層級＋每層的設定。

### 82.3 畫面
- `web/src/pages/workbooks/SheetLineage.tsx`：工作簿頁分頁列右側「Data lineage／資料來源」按鈕與模式標籤（Direct／Composed · layers: n…）。
  抽屜內：摘要（模式、儲存來源數、中間表數、層數、寫回目標）、路徑圖（React Flow＋dagre，左上游右工作表）、儲存來源清單、
  逐步說明（每一層的 ops 用白話寫出，SQL 可展開原文與內部各段）。文字在 `workbooks` 字典的 `lineage.*`。

### 82.4 側欄與品牌
- Ant Design 風格的側欄預設深色（偏灰的深藍 `#263347`，選中 `#3A4C68`），側欄底部可切換淺色；記在 `localStorage["dbsim.siderTheme"]`（`dark`｜`light`）。
- 品牌：`app.brand`＝「SCM 2.0」、`app.product`＝「Platform」、網頁標題「SCM 2.0 Platform」（中英相同）。
- 選單與頁面標題「BOM × BOP」改為「Planning BOM Explorer」（路徑仍是 `/bop`）。

### 82.5 驗收
`tests/test_usertables.py::test_worksheet_lineage_walks_every_layer_up_to_stored_tables`：直接呈現、衍生表套衍生表再 join（3 層）、
SQL（自建表＋衍生表的 ref_ 複本＋WITH＋寫回）、datagrid、引擎檢視、計算表、摘要端點、404。

## §83 只留 SCM Planning BOM 一層、CASD 擺放位置由使用者決定（2026-12-01，分支 ui-antd）

### 83.1 目的
使用者 2026-12-01：畫面上還是 SNP → JDP → CASDP 三層；未來只剩 SNP，而且改叫 **SCM Planning BOM**。
JDP、CASDP 兩層從畫面拿掉。原本「CASD 掛在 CASDP 料上」改成：**每個規劃群組自己決定 CASD 擺在 SCM Planning BOM 的哪一段**
（這一群擺 RW、那一群擺 RDL），而且同一群可以同時擺好幾段。

範圍：只改畫面呈現與 CASD 擺放；資料表、欄名、引擎與舊 API 都不動（`SNPtoJDPtoCASDP`、`level=CASDP|JDP|SNP`、`kind=casdp|jdp|snp` 照舊可用，既有測試不變）。

### 83.2 名詞
- **SCM Planning BOM 項目**（item）：資料有 SNP 層時＝SNP 層的料（`SNPtoJDPtoCASDP.SNP` ∪ `SrcPartMappingToSNP.SNPName`）；
  沒有 SNP 層的資料集（例如只有 TM32 樣本）＝TM32 層的料；兩者都沒有＝所有料。一律排除 `Type` 為 Buy／Inactive 的料，每個料號取一個節點
  （工廠列優先於 Transfer 列，和 §57 的挑法相同）。回應裡的 `item_tier` ＝ `SNP`｜`TM32`｜`Make`。
- **段別代碼**（stage code）：`Part.BopSegment`，沒有就用 `Part.StageSegmentL1`，再沒有用 `Part.ServiceStage`。
  一個節點除了自己的代碼，也回應：(1) 代碼含 `/` 時拆開的每一段（`RW/RDL` 也算 RW、也算 RDL）；
  (2) 有 `BopSegment` 與 `BopRule` 時，該規則裡 `Code1` 等於它的那些列的 `Code2`／`Code3`（RW 段裡面的 RDL）。比對不分大小寫。
- **規劃群組**（planning group）：決定 CASD 擺放的分群，分群依據 `by` 四選一：
  `family`（`SNPtoJDPtoCASDP` 的 CASDP 值，顯示時去掉 `CASDP-` 前綴）、`tm6`（`Part.TM6`）、`technology`（`Part.Technology`）、
  `product_group`（§60 的 `group_of`）。節點自己沒有值時，沿 where-used 往上最多 8 層取第一個有值的（上游項目跟著它流向的產品）。
  沒存 `by` 時自動取資料有的第一個：family → technology → tm6 → product_group。
- **CASD 點**：項目的段別代碼（含上面兩種別名）落在它所屬群組的擺放清單裡。

### 83.3 設定檔 `data/casd_placement.json`（`data/casd_place.py`；DB 版存在 dbfs；git 忽略）
```
{"saved_at", "sets": {<資料集名稱>: {"by": "family"|"tm6"|"technology"|"product_group"|null,
                                      "default": [code…], "rules": {<群組 id>: [code…]}}}}
```
- 一個資料集一份（段別代碼與群組都來自載入的資料）。群組有自己的 `rules` 就用它（**空清單＝這一群不擺 CASD**），沒有就用 `default`。
- 每個清單最多 12 個代碼、每個代碼最多 40 字；重複（不分大小寫）去掉、順序保留。
- **不是情境資料**：所有情境讀同一份；儲存不觸發重算、不寫引擎表。引擎完全不讀這份設定。

### 83.4 API
| 方法 | 路徑 | 權限 | 說明 |
|---|---|---|---|
| GET | `/api/casd/placement?sid=s0&by=` | 登入 | 目前設定＋資料提供的群組與段別。`by` 給值＝預覽另一種分群（不存檔，群組規則從空開始） |
| PUT | `/api/casd/placement?sid=s0` | admin／planner／buod（其餘 403 `casd.place_role`） | `{by, default, rules}` 整份取代目前資料集的設定；`by` 不合法 400 `casd.place_by`；寫 audit（kind=control） |

```
PlacementOut { dataset, by, by_options: [by…], item_tier, items: int, default: [code],
  groups: [{id, label, items, matched, own: bool, points: [code]}],   // matched＝該群的 CASD 點數；points＝生效的清單
  choices: [{code, nodes, within: [code]}],                            // within 非空＝這個代碼是別的段裡面的子段／別名
  points: int, can_edit: bool }
```
- `GET /api/scenario/{sid}/balance`：`level` 多兩個值 —— `PBOM`（每個 SCM Planning BOM 項目一列）、`CASD`（只有 CASD 點）。
  這兩層的列多 `casd_at: [code]`、`pgroup`、`pgroup_label`，`stage` 改為項目的段別代碼；回應多
  `pgroups: [{id, label, nodes}]`、`placement: {by, item_tier, configured}`、`idle_hidden`。
  新參數 `pgroup=`（只留一個規劃群組）、`idle=false`（`PBOM` 而且沒有 `q` 時，把視窗內需求／供給／在手／CASD 全為 0 且不是 CASD 點的列拿掉，數量記在 `idle_hidden`）。
  其餘欄位與數字和 §57.1 相同（同一個 `_balance`）。`balance` 工作表的 `level` 也可存這兩個值。
- `GET /api/scenario/{sid}/hbalance?kind=pbom`：SCM Planning BOM 項目依自己的 BOM 巢狀（項目掛在它流向的項目底下，以料號比對，Transfer 列視為同一項目）。
  根＝沒有被其他項目消耗的項目；沒有 `q` 時，整支都沒有動靜也沒有 CASD 點的分支不列。節點多 `stage`／`casd_at`／`pgroup`／`pgroup_label`，`tier` 一律 `PBOM`。
  上限 4,000 個節點，超過回 `truncated: true`。
- `/bop/tree`、`/bop/node` 的 Node 與 `/bop/flow` 的 Block 多 `casd: [code]`；`/bop/node` 另有 `pgroup`。
  `split > 0` 的虛擬子段：群組擺放的代碼等於某個子段自己的代碼就標在那個子段，否則留在最後一個子段（面向消費端的那一段）。
- `/api/bop/endparts?kind=pbom`：SCM Planning BOM 項目（每個料號一筆）。
- CASD 數量仍然用 §57.1 的 `POST /balance/casd` 寫成該節點的 role=ceiling ForecastDetail，後端不檢查節點是不是 CASD 點（畫面只讓 CASD 點可編輯）。

### 83.5 畫面
- 用詞：SNP 一律顯示為「SCM Planning BOM」（密集的標籤用「Planning BOM」）；JDP、CASDP 不再出現在選單、層級切換、樹、對應卡與父件清單。
- **Balance Check**（`BalanceSheet.tsx`）：層級切換改成「CASD points｜All items」（預設 CASD points；舊工作表存的 CASDP／JDP／SNP 開啟時當成 All items）。
  工具列多「CASD placement」按鈕與「Planning group」篩選；原本的 Group 改名「Balance profile」（§60 的口徑群組）。
  段別欄有紅色 CASD 標記的列才是 CASD 點，**只有這些列的 CASD 格子可以改**，建議值（灰字）也只出現在這些列。沒存任何擺放時顯示提示與「Show all items」。
  All items 預設不列沒有動靜的項目，頁尾可切換。
- **CASD placement 視窗**（`CasdPlacement.tsx`）：分群依據、預設擺放、每個群組一列（項目數、是否自訂、擺在哪幾段（多選）、CASD 點數）。存檔後所有開著的頁面重讀。
- **Hierarchy Balance Check**：只有一種結構（SCM Planning BOM），每個節點顯示段別籤、單位與 CASD 標記。
- **Planning BOM Explorer**：根節點種類只剩「End part｜SCM Planning BOM」；樹的節點與流程圖的方塊標出 CASD；節點卡的對應只列 TM6 與 SCM Planning BOM；父件清單不列 CASDP／JDP 料。
- **CD to JD**：JDP 欄改叫 Product、SNP 改叫 SCM Planning BOM（自建表的欄名不變）。Demand 頁（已不在選單）只改字典。

### 83.6 還沒做／要決定的規則
- 引擎對擺在中間段的 CASD 沒有新語意：它就是那個節點上的天花板（那個節點自己的實單才會沖銷它，下游成品的實單不會），
  而且和下游展開下來的相依需求相加。下游實單要不要沖銷上游的 CASD、多段同時擺時量怎麼對，都還沒有規則。
- 既有資料裡掛在 CASDP 料上的 CASD（ForecastDetail）不搬移；新畫面看不到那些列。
- 同一個項目被兩個群組的產品共用時，群組取 where-used 排序後的第一個。

### 83.7 驗收
`tests/test_casd_place.py::test_casd_placement_per_group_and_multi_stage`：一群擺 RW、另一群擺 RDL＋AS（兩段）；`RW/RDL` 同時回應 RW 與 RDL；
預設值與空規則；`CASD`／`PBOM` 兩層的列與群組篩選；在 CASD 點發布 CASD；樹／節點／階層的標記；改用 TM6 分群；權限與錯誤碼。

## §84 Planning BOM Explorer：每一顆在哪一段吃 CASD（2026-12-01，分支 ui-antd）

使用者 2026-12-01：「可以設 CASD 了，但我希望在 BOM explorer 下面看得出來每一顆現在在哪一段吃 CASD。」
§83 只在 SCM Planning BOM 項目自己身上標記；從成品（TM32）進去看整條鏈時看不到，因為鏈上的節點是項目的來源料號。

### 84.1 來源料號讀它所屬項目的 CASD
- `_CasdPlace.item_of(node)`：節點自己是項目就回自己；否則經 `SrcPartMappingToSNP` 找到它所屬的項目；都不是回 None。
- `_CasdPlace.mark(node)` → `(codes, via)`：結構檢視上要顯示的 CASD 代碼；代碼來自所屬項目時 `via`＝那個項目的節點。
  Balance／階層頁仍然只認項目本身（`at()` 不變），所以 CASD 點的數量不變。
- `/bop/tree`、`/bop/node` 的 Node 多 `casd_via`（項目料號或 null）；`casd` 對來源料號也會有值。`/bop/flow` 的 Block 的 `casd` 同步。
  `/bop/node` 的 `pgroup` 對來源料號＝它所屬項目的規劃群組。
- `split > 0` 的虛擬子段沿用 §83.4 的規則，群組取所屬項目的。

### 84.2 這一顆的 CASD 擺在哪
- `GET /api/scenario/{sid}/bop/tree` 回應多 `casd`：
  ```
  { by, configured: bool, group, group_label, rule: [code],     // 根節點的規劃群組與它生效的擺放清單
    stages: [stage], points: [{id, part, stage, codes, via, level}] }   // 樹上每個有標記的節點各一筆（深度優先，下游在前），最多 60 筆
  ```
  `stage`＝該節點所屬項目的段別代碼（虛擬子段取自己的代碼）。
- `_CasdPlace.chain_stages(node)`：節點底下整條 BOM（含自己）有標記的段別，依顯示順序排序；每個請求每個節點只走一次（memo）。
- `GET /api/bop/endparts`：每筆多 `casd: [stage]`（空＝鏈上沒有任何一段擺 CASD）與 `pgroup`。
  新參數 `casd=with|without`（只留有／沒有的）、`stats=true`（回應多
  `casd_counts: {with, without, combos: [{stages, parts}]}`，範圍是符合 `q` 的全部候選，不受 `casd` 與 `limit` 影響）。
  沒帶這兩個參數時只對回傳的那幾筆計算。

### 84.3 畫面（Planning BOM Explorer）
- 樹的上方一條摘要：「這一顆的 CASD 擺在 [段] 料號 …」（上游在前，點了會選到那個節點），右側是規劃群組與規則；鏈上沒有就明講，沒存設定也明講。
- 樹節點與流程方塊：來源料號也有紅色 CASD 標記，提示文字註明是透過哪個 SCM Planning BOM 項目。節點卡多一行規劃群組與是否擺 CASD。
- 根節點下拉：每個候選後面帶「CASD: RW/RDL + CoW」或「CASD: none」。
- 流程圖下方新卡「每一顆在哪一段吃 CASD」（`CasdByPart.tsx`）：依目前的根節點種類列出每一顆（料號、廠區、規劃群組、CASD 擺在哪幾段），
  上方是全部候選依段別組合的統計與「全部／有 CASD／沒有」篩選（伺服器端），可搜尋；一次最多載 2,000 列；點料號就在上面打開它。

### 84.4 驗收
`tests/test_casd_place.py::test_structure_views_show_where_each_part_keeps_casd`：項目自己當根、同群但鏈上沒有、把子件設成來源料號後出現 `via` 標記
（樹、節點、流程圖）、候選清單的 `casd`／`pgroup`、`stats` 與兩種篩選。

## §85 從 SCM Planning BOM 進來時只看項目、不分 site（2026-12-01）

### 85.1 目的
這個階段的規劃人員看 SCM Planning BOM 不看 site。原本從項目進 Planning BOM Explorer，樹照 BOM 列上的 site 走：
一顆料在某個 site 的那一列沒有 BOM（BOM 掛在生產它的 site，中間是 transfer），樹就停在那裡；再往上是靠「對應的來源料號」
接出來的 TM32 鏈，而且對應到幾顆來源料號就重複畫幾次。sample0723 的一個 AS 項目原本是 49 條泳道、162 個方塊，其中只有 3 個是項目。
本節讓這個入口只畫項目，同一顆料不管在哪個 site 都是同一顆。

### 85.2 規則
- `GET /api/scenario/{sid}/bop/tree` 與 `/bop/flow` 多參數 `view`＝`items`｜`parts`（預設 `parts`，其他值當 `parts`），回應帶 `view`。
  前端在根節點種類是 `pbom` 時送 `items`，其餘不送。
- 項目檢視（`items`）：
  1. 節點自己那一列沒有 BOM 列時，取這顆料被生產的那一列的 BOM：沿 `PartSource` 的 Transfer（`TransferPartSite`）往來源 site 找，最多 6 步；
     找不到時取同料號第一個有 BOM 列的列，都沒有就沒有子件（`_CasdPlace.bom_node`、`kids(node, items=True)`）。
  2. 不掛對應的來源料號（§69.8 的 link 子節點不出現）。
  3. 項目沒有 `ServiceStage` 時，`service_stage` 回它的段別代碼（§83.2），樹和流程方塊因此都有段名。
- 同一顆料在別的 site 的列是同一個項目（兩種檢視都適用）：`_CasdPlace.item_of(node)` 依序比節點、料號名稱、來源料號對應。
  同名的列都帶項目的 CASD 標記、段別與規劃群組；`mark()` 的 `via` 只有在標記來自另一顆料時才有值。
- `chain_stages(node, items=True)` 用同一套走法；`/api/bop/endparts?kind=pbom` 的 `casd` 改用它，清單、樹上方摘要、流程圖三處一致。
- 流程圖（`_bop_flow(view="items")`）：
  - 同一條泳道＝料號第一個 `-` 前的代碼相同（`material`）；`label` 仍是泳道最後一顆的完整料號。買進料收進方塊的 `buys`。
  - Block 多 `qty`：這一顆對同泳道下一顆的用量（泳道最後一顆是 null，它的用量在合流邊上）。兩種檢視都有這個欄位，只有項目檢視畫出來。
  - 併進同一條泳道的支線，從最上游那個方塊的先排，往上併的直線不會穿過別的方塊（`parts` 檢視維持原本的順序）。
- 已知限制：同一顆料在不同 site 的 BOM 內容不同時，只看得到其中一份（transfer 來源那一份，或第一份），不偵測也不提示。

### 85.3 畫面
- Planning BOM Explorer 種類選「SCM Planning BOM」：樹只有項目；流程圖方塊較寬（184×46），上排段名、下排料號、不顯示 site；
  泳道內每個箭頭標用量（`fmtQty` 由 4 位小數改為 6 位）；沒有段的方塊上排寫「（沒有段）」；泳道標籤只留料的代碼；下方清單不顯示廠區欄。
- 種類選「End part」：不變。

### 85.4 測試不會連到設定的資料庫
`dbconn.raw_connect` 在 pytest 執行中（環境變數 `PYTEST_CURRENT_TEST`）拒絕連到程序設定的資料庫（`dbsim` 與 `dbsim_app`），
丟 `RuntimeError: a test tried to open the configured database`。
起因：2026-12-01 一支放在 `tests/` 以外的測試檔沒有吃到 `tests/conftest.py`，`loaded` fixture 把 small 載進正式資料庫，
蓋掉了 sample0723 的快照。當天已還原：`settings.last_load_id` 指回原世代、該世代的情境狀態改回 active、重啟後由來源資料夾
重新匯入並重放 20 筆事件；還原後各頁的筆數與事前記錄一致。

### 85.5 驗收
- `tests/test_casd_place.py::test_item_view_leaves_the_site_out`：transfer 過去的列在兩種檢視下的子件、不掛來源料號、同料異 site 的 CASD 與段名、
  清單的 `casd`、流程圖的 `qty` 與支線順序、`parts` 檢視不變。
- `tests/test_casd_place.py::test_a_test_cannot_open_the_configured_database`。
- sample0723 同一個 AS 項目的項目檢視：15 條泳道、53 個方塊（全是項目）、14 條合流邊；樹 59 列。

## §86 Admin 的「資料庫表」分頁：每張 MariaDB 表的用途與 DDL（2026-12-02）

### 86.1 目的
接手的人要知道這套系統在 MariaDB 裡用了哪些表、每張是做什麼的、哪支程式在什麼時候建的，並且能直接複製 DDL，在別的環境建出一樣的表。
程式第一次用到時都會自己建表，所以這一頁是「看得到、搬得走」，不是日常要操作的步驟。只讀，不寫任何東西；
除了登記表名的那幾張（`store_tables`、`settings`、`_tables`、`_refs`）以外不讀任何表的資料列。

### 86.2 API
| 方法 | 路徑 | 權限 | 說明 |
|---|---|---|---|
| GET | `/api/admin/dbschema` | admin | 兩個資料庫的所有表；不需要先載入資料集 |

```
DbSchemaOut { server: {version, lower_case_table_names},
  databases: [{name, role: "main"|"app", exists, charset, collation, error, tables}],
  groups: [{key, role, db, module, generated, name_rule, label, desc, created, template, tables}],
  tables: [{db, role, name, group, fixed, exists, purpose, note, rows, bytes, columns, created_at,
            ddl, source: "database"|"code"}],
  setup_sql: {en, zh},
  counts: {tables, fixed, generated, missing, other} }
```
- `label`／`desc`／`created`／`purpose`／`note`／`setup_sql` 都是 `{en, zh}`。
- `tables` 的順序：主庫在前；每個資料庫內固定的種類在前，照 `dbcatalog.FIXED` 的宣告順序（被參照的表排在參照它的表前面），
  再來是依資料產生的種類，照表名。
- `ddl`：`SHOW CREATE TABLE` 的結果，拿掉 `AUTO_INCREMENT=n`、結尾加分號，表名換回程式用的大小寫。
  Windows 的 MariaDB（`lower_case_table_names=1`）把表名一律存成小寫；原名在 `store_tables.tbl`（快照表）、
  `_tables.name`（自建表）、`_refs.name`（複本）。資料庫還沒有的固定表（`exists=false`）改給程式裡的常數
  （`source="code"`，連同模組之後會跑的 `ALTER`）。
- `rows` 是 InnoDB 的估計值（`information_schema.tables.table_rows`），不是精確列數；`bytes` 是資料加索引。
- `setup_sql`：`tools/init_db.py` 以 root 執行的那些語句（兩個資料庫、應用程式帳號、唯讀帳號與授權）。
  密碼一律是佔位字 `<DBSIM_DB_PASSWORD>`、`<DBSIM_DB_RO_PASSWORD>`；回應裡不會有真的密碼。
- 資料庫打不開時 `databases[i].exists=false`、`error` 是原因，那個資料庫只列程式定義的固定表。

### 86.3 種類（`dbcatalog.GROUPS`）
| key | 資料庫 | 表 | 建表的程式 | 固定 |
|---|---|---|---|---|
| `gen` | 主庫 | `loads`、`scenarios`、`events`、`audit`、`settings` | `persist.py` | 是 |
| `docs` | 主庫 | `files` | `dbfs.py` | 是 |
| `store` | 主庫 | `store_tables`、`store_meta`、`scenario_delta` | `dbstore.py` | 是 |
| `plan` | 主庫 | `plan_run`、`plan_node`、`plan_order`、`plan_event` | `dbplan.py` | 是 |
| `master` | 主庫 | `master_version`、`master_change`、`master_retention` | `master.py` | 是 |
| `snapshot` | 主庫 | `<Table>`：目前世代每張 Store 表一張 | `dbstore.save_store` | 否 |
| `stage` | 主庫 | `stage_<Table>` | `master.ensure_stage` | 否 |
| `hist` | 主庫 | `hist_<Table>` | `master.dump_history` | 否 |
| `ut_meta` | 自建表庫 | `_tables`、`_batches`、`_changes`、`_refs` | `usertables.py` | 是 |
| `usertable` | 自建表庫 | 使用者建的表 | `usertables.create_table` | 否 |
| `ref` | 自建表庫 | `ref_<Table>` | `usertables.ensure_refs` | 否 |
| `other` | — | 資料庫裡有、但沒有任何模組會建的表（有才出現） | — | — |

- 固定的表：DDL 是模組裡的常數，用途文字寫在 `dbcatalog.FIXED`。在某個模組新增一張固定表時，要在 `FIXED` 補上它的種類與用途，
  否則 `test_every_fixed_table_says_what_it_is_for` 不過。
- 依資料產生的種類：欄位跟著資料或使用者的定義走，所以給的是命名規則（`name_rule`）和那一類的樣板（`template`），
  實際欄位以每張表的 `ddl` 為準。用途的來源：快照表取 registry 的名稱、說明與層別；`stage_`／`hist_` 帶來源表的名稱；
  自建表取它自己的顯示名稱與說明（`note` 是 business key）；`ref_` 帶來源表的名稱。
- 快照表列在 `store_tables` 裡、但不屬於目前世代（`settings.last_load_id`）時，`note` 說明它是哪個世代留下來的。
- `files` 的用途特別註明：裡面有密碼雜湊與登入簽章的金鑰，匯出這張表要當機密處理。

### 86.4 畫面
Admin →「資料庫表／Database tables」（`/admin/dbschema`，`web/src/pages/admin/tabs/DbSchemaTab.tsx`）：
- 五個數字：資料庫、資料表、固定的表、依資料產生的表、MariaDB 版本。
- 「建資料庫與帳號」：`setup_sql` 與複製鈕。
- 「表的種類」：每一類的說明、資料庫、張數、建表的程式、什麼時候建；依資料產生的種類可以展開看樣板；點種類名稱，下面的清單就只看那一類。
- 「資料表」：搜尋（比對表名、用途、DDL 內文，所以可以用欄位名找表）、資料庫與種類的篩選；每一列有用途、列數（約）、大小、欄位數與「複製 DDL」，
  展開看 DDL 和它的來源。「複製清單內的 DDL（n 張）」把目前篩選到的表組成一份腳本：每個資料庫先 `USE`、前後 `SET FOREIGN_KEY_CHECKS`，
  每張表前面一行 `-- 表名: 用途`。
- 複製用 `navigator.clipboard`；瀏覽器不允許時退回選取後複製，再不行就提示手動選取。

### 86.5 驗收
`tests/test_dbschema.py`（5 個）：
- 模組裡每一張固定表都在 `FIXED`、有中英文用途，種類與資料庫對得上；`scenarios` 的 DDL 含模組後來加的 `base_ver`。
- 回應列出兩個資料庫的每一張實體表各一次；快照表用 Store 的原名並帶 registry 的說明；自建表帶自己的名稱、說明與 business key；
  回應裡沒有密碼，建庫語句用佔位字。
- 複製出來的 DDL 換個表名實際拿去建表，欄位與原表完全一樣（有外鍵的三張除外，外鍵名稱在同一個資料庫不能重複）。
- `stage_` 表、不認得的表（歸到 `other`）、被刪掉的固定表（改給程式裡的 DDL）。
- 沒登入 401、planner 403。

sample0723 上線檢查：109 張（主庫 66＝固定 16＋快照 50；自建表庫 43＝登記 4＋自建表 12＋複本 27），沒有不認得的表；
API 約 0.2 秒、回應約 120 KB。畫面中英文各檢查一次：109 列沒有文字溢出，展開、篩選、三種複製都正常。
