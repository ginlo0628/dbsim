# v18 計畫書：TM32 為底、BOP 製程階層、key tool 產能

狀態：**草案，等使用者確認**。確認後搬成 `CONTRACTS.md` §66（§65 留給 PPD 流程）。
寫給接手實作的人看，不是給使用者看的簡報。

---

## 0. 一句話結論

**要的形狀，引擎現在就是這個形狀。** 不是重寫，是把三個寫死的地方改成吃資料。

`data/synth.py:13-17` 現在已經這樣長：

```
L4   TM32-*              wafer item
L5   TM32-*-SORT         process stages, wafer units
L6   TM32-*-BUMP
L7   TM32-*-ASSY
L8   TM32-*-TEST
```

也就是「**一個製程段就是一個料件節點**」，段與段之間用 BOM 串起來，產能掛在段節點上。
這正是 BOM × BOP 要的結構，而且已經有 830 個測試和黃金摘要釘住它的行為。

缺的是三件事：

1. 那四段（SORT/BUMP/ASSY/TEST）是**寫死的**，要變成資料驅動的 BOP 階層，層數不限。
2. 需求與產品主幹目前是 **SNP** 為底（`TM6 → SNP → JDP → CASDP`），要翻成 TM32 為底。
3. 產能目前是**每個後段廠區兩個限制、全部 LoadOnly**，要變成**每個 MPS 段的 key tool**，並補儀表板。

---

## 1. 已驗證的現況（不要重新假設，這些都查過了）

| 事實 | 位置 |
|---|---|
| 節點 id 就是 `Part.id`，格式 `{Name}@{Site}` | `core/graph.py:30-33` |
| BOM 邊：`AssemblyName@AssemblySiteValue` → `ComponentName@ComponentSiteValue` | `core/graph.py:42-47` |
| 跨廠移轉邊：`PartSource.Type == "Transfer"` | `core/graph.py:49-58` |
| 製程段已用料號後綴表示，共四段，寫死在 `stage_specs` | `data/synth.py:13-17, 556-559` |
| `Part.StageSegmentL1` 目前只當前段／後段旗標用（`== "WF"`），不是階層 | `app.py:1797`、`CONTRACTS.md:1191` |
| 現行產品階層是 `TM6 → SNP → JDP → CASDP`，對應表 `SNPtoJDPtoCASDP` | `CONTRACTS.md:1188-1199` |
| 產能四張表：`Constraint`／`ConstraintAvailable`／`SourceConstraint`／`ConstraintDeferral` | `data/schema.py` |
| 產能 pass 338 行，LoadOnly 與 Constrained 兩種模式都實作完 | `engine/passes/global_capacity.py` |
| 產能開關 11 個，已實作 3（ProcessingRule／Bucket／ConstraintIterations） | `data/knobs.py` |
| 效能：每 100 萬節點約 71 GB、冷啟動約 10 分鐘；改一格 25–30 ms 且與模型大小無關 | 2026-10-19 實測 |

---

## 2. 命名與識別契約（這段最重要，定了就不要改）

節點 id 是 `{Name}@{Site}`，`@` 已經被廠區用掉了，所以製程維度只能放在 Name 裡。

**規則：**

```
TM32-00001                 材料本身（無段，晶圓／base）
TM32-00001-BP              service stage（BOP Level 1）
TM32-00001-BP_02           MPS stage（BOP Level 2）
TM32-00001-BP_02_A         更細（BOP Level 3，站點方向）
```

- `-`（第一個）分隔**材料**與**製程**。
- `_` 分隔 **BOP 層級**，想分多細就加幾層，不需要改 code。
- 這直接滿足「如果我 BP 想要基於製程分更細，你就要能夠幫我分得更細」。

**解析規則**：`part.split("-", 1)` 取材料碼，右半以 `_` split 得到 BOP 路徑。
不要用正規表示式比對段名，段名是資料。

---

## 3. 新增資料表

### 3.1 `BopStage` — BOP 製程階層主檔

| 欄位 | 說明 |
|---|---|
| `id` | `{Code}` |
| `Code` | 段代碼，例如 `BP`、`BP_02`、`BP_02_A` |
| `ParentCode` | 上一層的 Code，Level 1 為空 |
| `Level` | 1、2、3…（不限 3 層） |
| `ServiceStage` | 這一段收斂到哪個 service stage（即 Level 1 的 Code） |
| `Grain` | `service` / `mps` / `station`。**哪一層是規劃最小單位由這一欄決定，不是寫死 Level 2** |
| `Seq` | 同一個父層下的順序 |
| `Name` / `Description` | 給人看 |

為什麼要 `Grain` 而不是全域設一個 `PlanningLevel`：使用者說 PDM 只維護到 service stage，而站點資訊是從最細往上收斂的。
不同 service stage 的規劃細度**不會一致**，有些段到 Level 2 就夠，有些要到 Level 3。寫成每段一個值才裝得下。

### 3.2 `ProductRoute` — 一個 TM32 走哪些段、什麼順序

| 欄位 | 說明 |
|---|---|
| `id` | `{TM32}:{BopCode}` |
| `TM32` | 料件代碼。留空＋填 `TM6` 或 `ProductGroup` 時當**預設途程**用 |
| `BopCode` | 對到 `BopStage.Code` |
| `Seq` | 途程順序 |
| `Site` | 這一段在哪個廠區做 |
| `FixedLeadTime` / `Yield` / `QuantityPer` | 這一段的前置、良率、單位用量 |

**這張表就是使用者說的「把 BOM 跟 BOP 連接在一起」。** 它取代 `data/synth.py` 寫死的 `stage_specs`。

### 3.3 `BillOfMaterial` 要加一欄

| 新欄位 | 說明 |
|---|---|
| `ConsumedAtBopCode` | 子件在父件途程的**哪一段**被吃掉。留空＝第一段 |

**這是最關鍵的設計問題**，也是我在看到 BOM sample data 之前不能自己決定的事（見 §8 開放問題 Q1）。
疊片不會都發生在第一段，填錯的話整條鏈的時間軸會錯一整段的前置時間。

### 3.4 產能：**不需要新表**

`Constraint`（key tool）＋ `ConstraintAvailable`（每日速率）＋ `SourceConstraint`（哪個段節點吃哪個 tool、係數）
已經夠用。段就是料件，所以「段的產能」就是普通的料件產能，不需要任何特殊功能旗標。

---

## 4. 推導規則：從 BOM × BOP 長出節點與邊

```
for 每個 TM32 m:
    route = ProductRoute(m) 或其 TM6／ProductGroup 的預設途程，依 Seq 排序
    for 每個 stage s in route:
        建 Part 列：Name = f"{m}-{s.BopCode}"（第一段若無段則為 m 本身）, Site = s.Site
        設 StageSegmentL1 = s.ServiceStage      ← 這一欄的語意從「WF 旗標」擴充成「service stage」
    for 相鄰的 (s_prev, s_next):
        建 BOM 列：Assembly = s_next 的節點, Component = s_prev 的節點,
                   QuantityPer = 1 / s_next.Yield, 跨廠則改走 PartSource Type=Transfer
for 每筆疊片 BOM (parent_m, child_m, qty):
    at = ConsumedAtBopCode 或 parent 的第一段
    建 BOM 列：Assembly = f"{parent_m}-{at}" 的節點, Component = child_m 的**最後一段**節點
```

兩個要寫進驗收的性質：

- **材料圖仍然無環。** 段與段是一條鏈，所以同一片 TM32 在 `BP_01` 和 `BP_03` 回到同一台 key tool 也**不會變成環**：迴圈在製程維度，不在材料維度，共用的只是 constraint。
  這點值得記著，因為 Maestro 把遞迴當成資料錯誤，唯一的逃生門是標成不規劃；我們這個結構天生不會撞到。
- **再進站、重工、同機台多次進站**都用「不同段、同 constraint」表達，不需要假料號。

---

## 5. 產能：key tool 模型，以及 Maestro 怎麼做

### 5.1 我們要做的

| 概念 | 落在哪裡 |
|---|---|
| key tool（瓶頸機台） | `Constraint` 一列，`Name` = tool 或 tool group，`Site` = 廠區 |
| 可用產能 | `ConstraintAvailable.Rate`，**每日**可用量，自 `Date` 起生效到下一列 |
| 誰吃產能 | `SourceConstraint`：段節點 → tool，`ConstraintFactor` = 每單位負載（例如每片工時），`FixedConstraintFactor` = 固定／換線 |
| 模式 | `ConstraintType.ProcessingRule`：`Unconstrained` / `LoadOnly` / `Constrained` |
| 桶 | `ConstraintType.Bucket`：`week` / `month` |
| 推遲回合數 | `GlobalSetting.ConstraintIterations`（1–20） |

LoadOnly 只算負載與使用率、不動計畫；Constrained 會把超載桶裡最不急的訂單往後推，產生 `ConstraintDeferral`，
並且**連帶把同桶的下游元件一起帶走**，否則推父階只會把超載往後挪一桶。這些都已經實作完並有測試。

### 5.2 Maestro 怎麼做，以及它的限制（來源：廠商文件與支援知識庫）

同樣是 `Constraint` / `ConstraintAvailable` / `SourceConstraint` 三張表、桶層級的負載與推遲。
我們這四張表本來就是照它的語意做的。**它是桶層級的有限產能，不是機台排程。**

它的限制，對我們這個需求特別關鍵：

- **CRP 變動前置時間**（也就是操作層級的週期時間，最接近我們的 MPS 段）一旦開啟：
  LoadOnly 以外的產能處理規則會被自動關掉；對屬於多階搜尋族群的料件整個自動關閉；
  增量可用量自動關閉；跨不同操作的元件不支援 BOM 替代。
- **Campaign planning**（爐批／批次）每個 campaign 只支援**一個**受限限制，而且公平分攤與 takt time 被強制關閉。
- **最適化模組**裡，所有公平分攤邏輯、天數供應、安全前置時間、生產規劃、庫存移轉、配額覆寫、手動供應配置都不支援，
  約 24 張控制表有明列的限制清單。

**結論：在 Maestro 裡，「用操作顆粒度規劃」和「在那個顆粒度上限制產能」幾乎是互斥的。**
我們用「段即料件」繞過整個問題：段是料件，所以段的產能就是料件產能，不觸發任何特殊功能旗標，
也不會跟替代料、多階搜尋互相關掉。這是這次自建決定在技術上最站得住的一點。

### 5.3 產能儀表板

`CapacityLoad` 計算表已經有 `constraint, site, bucket, available, load, utilization, overload`，
儀表板也已經有「超載限制數」磚塊。要補的是：

1. **熱力圖**：縱軸 key tool、橫軸桶、顏色是使用率，超載用另一種亮度而不是只用顏色。
2. **瓶頸排行**：依最大使用率或超載總量排序的前 N 個 tool。
3. **單一 tool 下鑽**：可用、負載、超載的時間序列，加上該桶的載入訂單明細（哪個 TM32 的哪一段）。
4. **推遲影響**：Constrained 模式下，被推遲的訂單筆數與造成的延遲天數分布。

---

## 6. 規模閘門（在寫 code 之前先算）

節點數 = Σ(每個 TM32 的段數 × 該段的廠區數)。2026-10-19 實測的換算率：

| 指標 | 每 100 萬節點 |
|---|---|
| 記憶體 | 約 71 GB |
| 冷啟動規劃 | 約 10 分鐘（單執行緒） |
| 計畫訂單 | 約 4,070 萬筆 |

**段的顆粒度直接乘上節點數，所以這是整個計畫最大的風險。**
10,000 個 TM32 × 20 段 × 1.5 個廠區 = 30 萬節點 → 約 21 GB、3 分鐘，沒問題。
10,000 × 200 段 = 200 萬節點 → 約 142 GB、20 分鐘，要先做 §9 Phase 5 的壓縮。

所以 Phase 0 一定要先拿到 §8 的四個數字。

---

## 7. 必須遵守的既有不變量（這個 repo 的硬規則）

1. **預設值要重現舊版本**：黃金摘要 `tests/golden/v13_plan_digests.json`。
   新的 `BopStage` / `ProductRoute` 在預設 preset 下**必須產生與現在完全相同的四段結構**，否則摘要會破。
   做法：把現在寫死的 `stage_specs` 原封不動寫成預設種子資料。
2. **增量結果 == 冷啟動結果**：94 處 `assert_plans_equal`。新表要納入 `chain_epoch` 的失效判斷。
3. **決策即資料**：`ConstraintDeferral` 這類決策列每次規劃重寫，what-if 拒絕寫入（400），`/diff` 跳過。
4. **所有開關走五層 resolve**：不要在 pass 裡直接讀表。
5. 先寫契約，再動 code。

---

## 8. 開放問題（我不能自己決定，要看資料或要你回答）

| # | 問題 | 為什麼卡 |
|---|---|---|
| Q1 | BOM 裡有沒有「子件在父件的哪一段被消耗」這一欄？ | 決定 `ConsumedAtBopCode`。沒有的話要用什麼規則推 |
| Q2 | 每個 service stage 的規劃顆粒度是 Level 2 還是 Level 3，會不會各段不同？ | 決定 `BopStage.Grain` 怎麼填，也決定節點數 |
| Q3 | 四個數字：TM32 筆數、平均段數、平均廠區數、需求行數與規劃水平 | 規模閘門，見 §6 |
| Q4 | key tool 是單一機台還是機台群（同型多台共用產能）？ | 決定要不要加 `ConstraintGroup`。初版假設是機台群當一個 Constraint |
| Q5 | 產能的單位是什麼（片數／工時／機台小時）？換線時間要不要算？ | 決定 `ConstraintFactor` 與 `FixedConstraintFactor` 的語意 |
| Q6 | TM32 翻底之後，`SNPtoJDPtoCASDP` 與現有 Demand Conversion（§56）要保留、並行、還是退役？ | 這是最大的範圍問題，影響 Phase 2 |
| Q7 | 良率是掛在段上還是掛在 TM32 上？ | 段上比較自然（`ProductRoute.Yield`），但要跟現行 `yield_items` 對齊 |

---

## 9. 分階段計畫

使用者提的順序是「先做 BOM＋BOP、再 model constraint、再餵真實資料」。我只加一個 Phase 0，
因為模型形狀取決於 Q1，而能不能用「段即料件」取決於 Q3。

### Phase 0 — 資料契約與規模（不寫 code）

- 收 §10 的 sample data，回答 Q1–Q7。
- 用 §6 的換算率算出目標節點數與記憶體、時間。
- 產出：`CONTRACTS.md` §66 正式版、一張規模試算表。
- 驗收：Q1、Q2、Q3 有答案；節點數落在可行範圍，或已決定要先做 Phase 5。

### Phase 1 — BOP 階層與途程（BOM × BOP）

- 新增 `BopStage`、`ProductRoute`，`BillOfMaterial` 加 `ConsumedAtBopCode`。
- `data/synth.py` 的 `stage_specs` 改成讀 `ProductRoute`，預設種子填現在那四段。
- `data/registry.py` 註冊新表（input 層），`data/schema.py` 補欄位。
- §2 的命名解析改成資料驅動，`part_level()` 改成查 `BopStage.Level`。
- 驗收：黃金摘要不變；新增測試涵蓋「三層 BOP」、「同段不同廠區」、「子件在非第一段被消耗」、
  「同一 TM32 兩段共用同一 constraint 不產生環」。

### Phase 2 — TM32 主幹

- 需求與產品主幹從 SNP 改成 TM32（依 Q6 的答案決定保留或退役 `SNPtoJDPtoCASDP`）。
- `Part.StageSegmentL1` 語意從 WF 旗標擴充成 service stage，前段判斷改成查 `BopStage`。
- 驗收：Demand Conversion 與 Balance Check 在 TM32 底下跑得通；舊的 SNP 路徑若保留則兩條都綠。

### Phase 3 — key tool 產能與儀表板

- `Constraint` 改成 key tool 顆粒度，`SourceConstraint` 掛到段節點。
- 校正 `ConstraintAvailable.Rate`（現在用未結工單推估，比實際負載小 15–90 倍，見 `HANDOFF.md` §6.2）。
- 補 §5.3 的四張儀表板元件。
- 可選：把 `OrderPriority.ConstraintAllocationRule`（FairShare／FCFS）從 planned 做成 implemented，
  因為現在推遲順序是寫死的「優先序加日期」。
- 驗收：Constrained 模式下有桶超載、有推遲列、推遲鏈會收斂；儀表板數字與 `CapacityLoad` 表逐欄一致。

### Phase 4 — 真實資料匯入

- 寫驗證式匯入：相依順序、參照完整性前置檢查、增刪改記帳。
- **這是目前完全空白的能力**，而且是 39 張表那條路線也要的東西，所以投資不會白花。
- 驗收：真實資料載得進去、資料完整性報告乾淨、冷啟動跑得完並產出合理的產能熱力圖。

### Phase 5 — 效能（看 Phase 0 的結果決定要不要提前）

- 計畫訂單記錄結構：現在每筆 1,728 bytes（11 鍵 dict ＋ 每筆現組的 `ref` 字串），
  換成 `__slots__` 或欄式陣列、`ref` 改成需要時才算，預期壓 5–8 倍。
- 規劃期間凍結 GC。
- 獨立子圖平行化（全域 pass 要分階段，難的是這裡）。
- 驗收：同一份資料結果逐欄相同，記憶體降幅達標。

---

## 10. 我需要的 sample data

每一項給 20–50 列就夠，欄位齊全比列數多重要。**不要含機密內容，料號可以雜湊或改名，只要關係結構保留。**

1. **BOM**：父 TM32、子 TM32、單位用量、報廢或良率、生效起迄、**以及有沒有段／操作欄位**（Q1）。
2. **BOP 階層**：Level 1/2/3 的代碼、父子關係、名稱，以及哪一層是規劃最小單位（Q2）。
3. **產品 → service stage**：產品或 TM32 對到 service stage 的清單與順序。
4. **key tool**：tool 代碼、廠區、服務哪些段、產能單位與速率、日曆（Q4、Q5）。
5. **四個規模數字**（Q3）。
6. 需求：一小段真實形狀的需求行（客戶、產品、月／日、數量、要求日）。

---

## 11. 風險

| 風險 | 嚴重度 | 處理 |
|---|---|---|
| 段顆粒度把節點數乘爆 | 高 | Phase 0 規模閘門；必要時先做 Phase 5，或讓部分段只到 Level 2 |
| Q1 答錯，子件消耗點錯一段 | 高 | 時間軸會整段偏移。要用真實資料對一條鏈逐段驗 |
| TM32 翻底牽動 §56 Demand Conversion | 中高 | Q6 先決定範圍，不要邊做邊改 |
| 黃金摘要被新表破壞 | 中 | 預設種子必須重現現有四段，列入 Phase 1 驗收 |
| 真實產能速率校正不出來 | 中 | 先用 LoadOnly 上線，Constrained 等速率可信再開 |
| 人員依賴 | 高 | 契約先寫、測試先行；這份文件就是為了讓第二個人接得住 |

---

## 12. 不在這個計畫裡的事

- 預測、最適化、多階庫存最適。這三類仍然是自建補不上的部分。
- 執行、派工、回報。留在既有系統。
- 39 張表的 Maestro 餵資料管線。Phase 4 的匯入層是我們自己的，不是餵它的。
