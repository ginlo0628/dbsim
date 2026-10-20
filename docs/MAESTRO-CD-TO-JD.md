# Maestro sandbox：CD → JD 轉換工作簿研讀（2026-10-21）

> 透過 REST API（唯讀）讀 `na1 sandbox` 的公開工作簿：只取工作表名稱、欄位、列數，沒有抄任何資料列；料號、客戶、單號一律不出現在這份文件。
> 目的：弄清楚「CD JD converter」在 Maestro 裡是怎麼用一張張工作表做轉換，對照 DbSim 已有／缺少的機制。

## 1. 找到的東西

| 名稱 | 狀態 | 內容 |
|---|---|---|
| **`90 Non-C651 Calculator and Converter`** | 公開，可讀（開整本要給變數 `DemandCategory`） | **就是 CD → JD 轉換器**：11 個分節、約 170 張工作表，編號 0.1、0.2… 是執行順序；含 Die↔Wafer 換算、CD→JD、推月、Actualization、RHJD、Delta 模擬 |
| `tsmc_Non-C651 Calculator and Converter` | 公開 | 同一套的原稿（工作表沒編號、分節較少），90 版是整理後的命令版 |
| `90 C651 Calculator and Converter` | 404 | C651 產品線的版本，非公開 |
| `90 Archive CD & JD` | 公開（變數 `vCustomerList`、`vOldVersionID`） | 把 CD 與 JD 的 ForecastDetail 歸檔成 Historical Demand（版本化） |
| `20 JD/RHJD/BASECASD Changelog` | 公開（目前 0 列） | JD／RHJD／BASECASD 變更紀錄與 rationale 表 |
| `tsmc_Partial CD Load Cleanup` | 公開 | 把載錯的 CD（`CD_Current`）搬到 `CD_Wrong` 再刪 |
| `90 CMD Create RHJD from JD`、`20 CD Landing Summary`、`tsmc_CMD W2D Convertor JW Final`、`tsmc_CMD_Simulate End Demand and Supply with Delta` | 404 | 私有或已移除；名稱顯示有獨立的 RHJD 產生器、CD 落地摘要、W2D 轉換器、delta 模擬 |

命名慣例（工作表前綴）：`CMP:` 計算（join／公式）、`LKP:` 查表、`SRC:` 來源／暫存、`SCR:` 腳本讀取的來源、`UPD:` 寫回資料表、`INS:`／`DEL:` 插入／刪除、`MOD:` 修改、`DES:` 描述、`.....標題.....` 分節。`Numbers` 是 1..31 或 1..12 的常數表，用來做「乘以天數／月數」的展開（Maestro 沒有迴圈，用 cross join 代替）。

## 2. 資料模型（從欄位推得）

- 一切都落在 **ForecastDetail**：`Category`（`CD_Current`、`JD_Current`、`RHJD`、`BASECASD_Current`、`CD_Wrong`…）、`Customer Id`、`PartName`（=JDP）、`PartSite`、`CustomerSite`、`Id`、`Date`、`Input UoM`（WF／EA）、`Wf Quantity`、`Die Quantity`。
  **CD**（customer demand）是客戶層的需求，**JD** 是轉到 JDP 的需求，**RHJD** 是 JD 的衍生版本（用途待確認，有 "JD to RHJD Rationale" 表），**BASECASD** 是 CASD 的基線。
- 對照表：`SNP ↔ JDP ↔ CASD`（3,699 列）、`CPN ↔ JDP`（10,449 列）、`FlatBillDown(JDP)`（SNP→JDP 展平 1,846 列）、`FlatBillDown(CASDP)`（1,290 列）。
- 參數：`Part`（GDPW、UoM、Is C651、Before/After Forecast Interval、Planning Calendars）、`PartSource`（Yield＝TPY、Fixed Lead Time、Effective In Date）、`Customer`（`In Out` 旗標 4,129 列：哪些客戶納入）。
- Actualization 的輸入：`IndependentDemand`（28,191 列：SNP、JDP、Site、Demand Type、Due Date、**Actual Cutoff Date**、Quantity）與 `AM CASD Cutoff Rule Map`（SNP End Part → ActualCutoff Date）。

## 3. 轉換流程（照工作簿分節，共 11 段）

```mermaid
flowchart TD
  A["① Die ⇄ Wafer 換算\nPart.GDPW × PartSource.Yield（依 Effective In Date 取有效良率）"] --> B["② CD → JD\nCPN→JDP、客戶 In/Out 篩選、CoWoS-in 料用 FixedLT 把日期往前推、月量按天拆（Numbers 1..31）"]
  B --> C["③ Push MaxJD 到缺月\n最後一個有量的月份往後複製到沒有需求的月份（Numbers 1..12）"]
  C --> D["④ Push MaxJD 依 SNP MaxLT\nSNP 最長前置換算成月，決定要推到哪一月 → SCR:CDToJDCurrent"]
  D --> E["⑤ 寫回 ForecastDetail（UPD）＋ HDH 表頭（Historical Demand Header）"]
  E --> F["⑥ JD → RHJD（複製成另一個 Category）"]
  E --> G["⑦ Actualization（JD／CASD × Die／Wafer）\nCutoff 日之前用 IndependentDemand 實績取代預測，之後留預測"]
  G --> H["⑧ Actualized 再做 Die ⇄ Wafer"]
  A --> I["⑨ CASD 的同一套（FlatBillDown(CASDP)）"]
  E --> J["⑩ Backward/Forward Planning Simulate Delta\nBaseline + Simulation 量寫進 ForecastDetail／ScheduledReceipt 再跑"]
  E --> K["⑪ Archive CD & JD → Historical Demand（版本化）；Changelog；CD_Wrong 清理"]
```

### ① Die ⇄ Wafer（`.....Die to Wafer for CD.....`、`Wafer to Die for CD`、CASD 版、JD/RHJD 版）
1. `0.1 Part`（970）：GDPW、UoM、Is C651、消耗窗。`0.2 TPY`：PartSource 的 Yield 與生效日。
2. `0.3 FlatBillDown(JDP)`（1,846）：SNP→JDP。`0.4 CMP: TPY & GDPW`：把 CPN／JDP 配上 yield 與 GDPW。
3. `0.5 Forecast Detail`（132）→ `0.6 CMP: TPY & GDPW for JDP` → `0.7 fd factor`（選 `Eff Date ≤ Date` 的有效良率 `Eff Yield`）→ `0.8 Die to Wafer list`：**`Wf Qty = Die Quantity ÷ (GDPW × Eff Yield)`** → `UPD:ForecastDetail(EA)`。
4. 反向 `Wafer to Die`：`Die = WF × GDPW × Eff Yield`。CASD 走 `FlatBillDown(CASDP)`（1,290）同樣步驟；`0.7 CMP:SNP to CASD FD WF` 有 25,272 列（SNP×月份展開）。

### ② CD → JD（`.....COWOS In Logic.....`，核心）
1. `0.1 PartSource`（SNP、JDP、Site、Fixed Lead Time，1,329）、`0.2 CMP:SNP & JDP Cowos`（SNP/JDP/CASD 3,699）、`0.3 LKP:PartSource`（JDP 的 Fixed LT，78）、`0.4 LKP:Customer`（Id、In Out，4,129：客戶納入旗標）。
2. `0.5 ForecastDetail_CD to JD`（30 列 `CD_Current`，WF）：欄 `Cowos In`、`FixedLT`、`Original Date`、`Date`：**CoWoS-in 的料，JD 日期 = CD 原始日期 − JDP 的 Fixed LT**（需求往前推到晶圓要投入的月份）。
3. `0.6`／`0.7 CMP`：加 `Cycle Time`、`Input Uom New`。
4. `0.8 Numbers`（1..31）× `0.9 FD: Date Split` → `0.10 CMP:FD Spilt`（`No of days`、`Forecast Original Date`、`Previous Value`）→ `0.11 CMP:DailyWFCount`（`Display Count`）→ `0.12 CMP:DailyWFSplit`（`Pushed Date`）：**把月量按當月天數拆成每日量，再依 cycle time 推到 `Pushed Date`**（目前這幾張 0 列：沒有啟用或資料未觸發）。
5. `0.13 SRC: FD_CDToJD_COWOS_updated`／`0.14 SCR:FD_Cowos_updated`（30 列）：轉換後的 JD 列（`Pushed Date`、`Wf Quantity`、`Die Quantity`）。

### ③ Push MaxJD 到缺月（`.....Push MaxJD to Absent Months & CD to JD.....`）
`0.14 SCR:FD_Cowos-AddMonth`（6）× `0.15 Numbers`（1..12）→ `0.16 CMP:FD & Number`（72）→ `0.17 CMP:AddMonth`（`Add Month`、`New Date`）→ `0.18`／`0.19 SRC:FD_(COWOS_)AddMonth`（48）：**最後一個有量的月份的量，往後複製到沒有需求的月份**（補平尾端）。

### ④ Push MaxJD 依 SNP MaxLT（`.....Push MaxJD as per SNP MaxLT.....`）
`2.0 MaxMonth&Qty`（`End Date`、`SNP LT Month`、`New Pushed Date`）→ `2.0 PushBySNPLT` → `2.2 PushMonthsToFDSNP` → `2.3 MonthToAddToFD` → `2.4 FinalMonthsToAdd` → **`2.5 SCR:CDToJDCurrent`（48 列：最終的 JD）**。意思：SNP 鏈最長的前置時間換成月數，JD 要往後延伸到那個月才夠 MRP 看得到。

### ⑤ 寫回
`0.20 SCR:HDH`／`0.21 INS:HDH`（Historical Demand Header：Category、Customer、Customer Part、Site，194 列）→ `0.15 UPD:ForecastDetail`（132 列）。

### ⑥ JD → RHJD
`SRC:ForecastDetail_RHJD` → `UPD:ForecastDetail_RHJD`（132）：JD 複製成 RHJD 類別。另有私有的 `90 CMD Create RHJD from JD`。

### ⑦ Actualization（`.....JDCurrent Actualization Die/Wafer.....`、CASD 版）
1. `0.1 CPN & JDP`（10,449）、`0.2 CMP:SNP & JDP(Actualization)`、`0.3 LKP:AM CASD Cutoff Rule Map(FD)`（SNP End Part → ActualCutoff Date）、`0.1 Detailed JDP Cutoff Date`（JDP、ActualCutoff Date、CASD Month）。
2. `0.5 IndDem`（28,191：實際訂單，含 `Actual Cutoff Date`）→ `0.6 CMP:Ind`（JDP／Site／Due Date 加總）。
3. `0.7 Forecast Detail(JD Actualization)` → `0.9 CMP:FD&IND_JD Actual`（`FD Quantity` vs `ID Quantity`）→ `0.10 ForecastDetail(JD Actualization)`（195）→ `0.12 UPD:ActualizedFDJD`：**cutoff 日之前的月份用實際訂單量取代預測，之後保留預測**。CASD 版 `1.0`–`11.0` 同樣結構；Die／Wafer 各一套。
4. `.....Actualized JD Die to Wafer / Wafer to Die.....`：actualize 後再做一次單位換算。

### ⑩ Backward and Forward Planning Simulate Delta
`01.MOD_Simulated Delta Conversion--End Part Demand`（`UoMQuantity Baseline + Simulation`）、`02 Component Supply`（3,505：`Quantity Baseline + SR Simulation`）、`03.1 DES:Sched Receipt(Delta+Baseline convert to Qty)`（5,298：`Quantity Baseline`、`Quantity Simulation`、`Total Quantity`）、`04. DEL`：**他們的 what-if 是「baseline ＋ delta 寫成新的需求／在途列，再跑規劃」**，不是情境覆寫。

### ⑪ 歸檔、變更紀錄、清理
- `90 Archive CD & JD`：`Forecast Detail Records`（588：Begin/End Date、Header Category/Customer/Item/Location、Quantity、Wafer Quantity、Effective Unit Price）→ `SRC:…_CDandJD`（加 `CASDP Qty`、`CASDP UoM Qty`）→ `Historical Demand Table`；以 `vOldVersionID` 版本化、`vCustomerList` 篩客戶。
- `20 JD/RHJD/BASECASD Changelog`：五張 0 列的紀錄表（JD／RHJD／BASECASD Changelog、JD to RHJD Rationale、SoCP Rationale）。
- `tsmc_Partial CD Load Cleanup`：`INS: Category CD_Wrong`（30）→ `SRC: CD_Current to CD_Wrong` → `DEL`。

## 4. 對照 DbSim：每一段怎麼對應、怎麼實作、怎麼驗證（2026-10-21 已實作，v20-db.4）

實作在 `engine/cdjd.py`（CONTRACTS §56.4），掛在 §56.1 轉換之後（`conversion.convert_demands` 尾端）與 §56.2 發布之前（`app._publish_core`）。全部是 `ConversionPolicy` 的開關，**預設 Off，§56.1 的結果一個數字都不變**（`tests/test_cdjd.py::test_defaults_reproduce_section_56_1`，加上黃金摘要 `test_pipeline_golden.py`）。

| Maestro 區段 | 他們的做法 | 我們的做法 | 開關 | 驗證（tests/test_cdjd.py） |
|---|---|---|---|---|
| ① Die ⇄ Wafer | `Wf = Die ÷ (GDPW × Eff Yield)`，Eff Yield 依 PartSource.Effective In Date 取 | 本來就有：`conversion.yield_factor`（YieldValue 依月份生效）× GDPW（`GdpwField`） | `UseYield`、`YieldItems`、`GdpwField`、`Rounding`（既有） | `test_api_v12.py::test_conversion_splits_rounds_and_units`（6000 ÷ (500 × 0.855) = 14.04 → 15） |
| ② CD → JD：CPN→JDP→SNP 與比例 | `CPN & JDP` 對照表、`FlatBillDown`、Planning BOM | 本來就有：`ProductToEDPart` ＋ `SNPtoJDPtoCASDP` ＋ Planning BOM OptionRatio | `SplitRule`（既有） | 同上（60／40 → 6000／4000） |
| ② 客戶 In/Out（`0.4 LKP:Customer`） | 4,129 筆客戶旗標篩掉 Out | **新**：`Customer.InOut` 欄；`InOut == "Out"` 的客戶整筆不轉換，warning `customer_out` | `CustomerFilter = InOnly` | `test_customer_filter_drops_out_customers`：Out → 0 列；In → 2 列 |
| ② CoWoS-in 前置位移（`0.5 ForecastDetail_CD to JD`：Date = Original Date − FixedLT） | 用 JDP 的 PartSource Fixed LT 把需求日往前推 | **新**：`AllocMonth` = (Month 的 1 日 − JDP 最長 FixedLeadTime 天) 所在月；`Month` 保留客戶原月；Note `lead_shift -45d`；AM 改過的列不動 | `LeadShiftRule = FixedLT` | `test_lead_shift_…`：FixedLT 45 → 2026-11 變 2026-09；AM 改過的列保持 2026-12 |
| ② 月量按天拆（`0.9`–`0.12`，Numbers 1..31） | cross join 1..31 拆成每日量、依 cycle time 推日 | **新**：發布時每月一列拆成當月每天一列，Quantity 平均、最後一天吸收餘數，wafers 整數平均 | `DaySplitRule = Daily` | `test_publish_expansions_…`：3000／31 片 → 30 列，加總仍 3000／31，最後一天 2 片 |
| ③ Push MaxJD 到缺月（Numbers 1..12） | 最後一個有量的月往後複製 | **新**：每個 (客戶, SNP, JDP) 最後一月的列複製到後 N 個沒有分配的月，id `…|+k`，Note `tail_extend +k` | `TailExtendRule = LastMonth`、`TailExtendMonths = N` | `test_tail_extend_…`：N=2 → 2026-12、2027-01 各一列，量相同 |
| ④ Push MaxJD 依 SNP MaxLT | SNP 最長前置換成月數再推 | **新**：N = ceil(max(SNP, JDP 的 FixedLeadTime) ÷ 30) | `TailExtendRule = SNPLeadTime` | 同上：S1 前置 70 天 → ceil(2.33) = 3 個月，推到 2027-02；S2 沒有前置 → 不推 |
| ⑤ 寫回 ForecastDetail ＋ HDH 表頭 | UPD／INS | 本來就有：§56.2 publish 寫 ForecastDetail（Category／Customer／PartName／Site 就是 HDH 的欄位） | `PublishCategory`、`PublishSite`、`MonthAnchor`（既有） | `test_api_v12.py::test_convert_summary_publish_round_trip` |
| ⑥ JD → RHJD | 複製一份到 RHJD 類別 | **新**：發布時同一批列再寫一份到指定類別；哪個類別進規劃由 `ProductGroup.forecast_categories` 決定（種子 `RHJD_Current` 已存在） | `RhjdCategory = RHJD_Current` | `test_publish_expansions_…`：多一列、類別與 id 前綴換掉、數量相同 |
| ⑦ Actualization（cutoff 前用實績取代預測） | `FD Quantity` → `ID Quantity`（IndependentDemand 依 Actual Cutoff Date） | **新**：月底早於截止日的月份，同 (SNP, 月) 的 AllocatedQty 依原比例縮放成該 SNP 該月的訂單總量；沒有訂單 → 0；RequestedQty 不動（畫面還看得到原需求與 cut %）；Note `actualized a -> b` | `ActualizeRule = Cutoff`、`ActualizeCutoff`（空白＝今天） | `test_actualization_…`：訂單 900＋600 → S1 6000 變 1500（wafers 15 → 4）、S2 變 0；截止日落在月中不動；空白＝今天、未來月不動 |
| ⑧ Actualized 後再換算 | 再跑一次 Die⇄Wafer | 不用：wafers 在同一步依原 die/wafer 比例重算（`AllocatedWafers = after × RequestedWafers ÷ RequestedQty`） | — | 同上（15 × 1500/6000 = 3.75 → Up 4） |
| ⑨ CASD 同一套 | FlatBillDown(CASDP) | 本來就有：`resolve_snps` 從 CASDP 走 JDP 再到 SNP，比率鏈相乘 | — | `test_api_v12.py`（CASDP-1 → JDP-1 → S1/S2） |
| ⑩ Simulate Delta（baseline ＋ delta 寫成列再跑） | 複製需求／在途列加 delta | 不做：情境 overlay 就是 delta，不用複製列；要對接他們的 delta 檔可以用 `POST /api/scenario/{sid}/changes` 批次改格 | — | `test_api_v7.py`（批次改格與情境） |
| ⑪ Archive CD & JD／Changelog／CD_Wrong | 歸檔表、紀錄表、錯誤類別搬移 | 不做：`loads`（世代）、`events`／`audit`（每一次改動）、`plan_run`（規劃歷史）、轉換的 `errors`（`no_jdp_mapping`、`no_snp_mapping`）已等價 | — | `test_dbplan.py`、`test_api_v9.py` |

執行順序與 Maestro 相同：客戶篩選 → 前置位移 → 推月 → Actualization（轉換時）；按天拆 → RHJD 複寫（發布時）。`convert` 回傳 `stats.rules`、`publish` 回傳 `expand`，重播（§46）走同一條路徑，所以重啟後結果一致。

**要問業務的兩件事**：RHJD 的定義（我們先當作「同內容的另一個類別」）；CoWoS-in 的範圍（我們先對所有有 FixedLeadTime 的 JDP 生效；要只對 CoWoS 料生效，可以把非 CoWoS 的 JDP 的 FixedLeadTime 留 0，或之後加一個 Part 欄位當旗標）。

## 5. 規模（sandbox 現況）

CD_Current 30 列（WF）、ForecastDetail 132、IndependentDemand 28,191、SNP&JDP 3,699、CPN&JDP 10,449、Customer 4,129、Part 970、PartSource 1,329；多數「推月」與「按天拆」工作表目前 0 列（流程存在、資料沒觸發）。

## 6. 讀取方法備忘

- 系統工作簿 `RapidResponse System Data` 自 9 月起 404，改用 `index/live_workbooks.json`（9/7 快取 948 本）找名稱。
- 開整本：payload 不給 `WorksheetNames`，伺服器會逐張點名缺的變數；`DemandCategory=No` 即可開 `90 Non-C651 Calculator and Converter` 全部工作表（回傳每張的 Columns 與 TotalRowCount，不含資料）。
- 404 = 非公開（Scope Private）或已移除，API 帳號看不到。

## 附錄：工作表清單（名稱、列數、欄位）

### 90 Non-C651 Calculator and Converter

開啟時需要的變數：`{'DemandCategory': 'No'}`

| 列數 | 工作表 | 欄位 |
|---:|---|---|
| | **MOD:PreviousWFQty**（分節標題） | |
| 132 | MOD:WaferQtyToPreviousWaferQty | Category, Customer Id, Part Name, Part Site, Customer Site, Id, Date, Die Quantity, Input Uom Value, Previous WF Quantity, Wf Quantity |
| | **Die to Wafer for CD**（分節標題） | |
| 970 | 0.1Part | Part, JDP, Site, Reference Part Value, Type, Planning Calendars, Unit Of Measure, Source Rule, Gross Die Per Wafer, Product Family, Product Group1, Product Group2, Product Group3, TM6, Stage Segment L1, Is C651, Before Forecast Interval, After Forecast Interva |
| 0 | 0.2TPY | Part, Site, Source ID, Supplier Id, Source Supplier Site Value, Source Destination Site Value, Base Key, Effective In Date, Yield, Part Source Eff Yield |
| 1846 | 0.3FlatBillDown(JDP) | SNP, JDP |
| 1846 | 0.4 CMP:TPY & GDPW | CPN, JDP, Source ID, Supplier Id, Source Supplier Site Value, Source Destination Site Value, Base Key, Effective In Date, Yield, Part Source Eff Yield, JDP, Site, Reference Part Value, Type, Planning Calendars, Unit Of Measure, Source Rule, Gross Die Per Wafer |
| 132 | 0.5 Forecast Detail | JDP, PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Quantity, Header |
| 192 | 0.6 CMP: TPY & GDPW for JDP | JDP, PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Quantity, Base Key, Effective In Date, Yield, Part Source Eff Yield, Unit Of Measure, Gross Die Per Wafer, TM6 |
| 0 | 0.7 fd factor | JDP, PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Quantity, Gross Die Per Wafer, Yield, Eff Yeild, Effective In Date, Eff Date |
| 0 | 0.8 Die to Wafer list | JDP, PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Die Quantity, Wf Qty, Eff Date, Eff Yeild, Gross Die Per Wafer |
| | **Die to Wafer for CASD**（分節標題） | |
| 1290 | 0.1 FlatBillDown(CASDP) | CASD, SNP |
| 1290 | 0.2 CMP:SNP to CASD | CPN, JDP, Source ID, Supplier Id, Source Supplier Site Value, Source Destination Site Value, Base Key, Effective In Date, Yield, Part Source Eff Yield, JDP, Site, Reference Part Value, Type, Planning Calendars, Unit Of Measure, Source Rule, Gross Die Per Wafer |
| 132 | 0.3 FD Casd | JDP, PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Quantity, Header |
| 174 | 0.4 CMP:SNP to CASD FD | JDP, PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Quantity, Base Key, Effective In Date, Yield, Part Source Eff Yield, Gross Die Per Wafer, TM6 |
| 0 | 0.5 CMP:FD Factor CASD | JDP, PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Quantity, Effective In Date, Eff Date, Yield, Eff Yield, Gross Die Per Wafer |
| 0 | 0.6 CMP:die to wafer CASD | JDP, PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Die Quantity, Wf Qty, Eff Date, Eff Yield, Gross Die Per Wafer |
| | **Combined Die to Wafer for CD & CASD**（分節標題） | |
| 0 | SRC:ForecastDetail(Die)New | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Die Quantity, Wf Qty, Input UoM |
| 132 | UPD:ForecastDetail(EA) | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Die Quantity, Wf Quantity, Input Uom New |
| | **Die to Wafer forJD & RHJD**（分節標題） | |
| 1846 | 0.1 JDModify_Die | CPN, JDP, Source ID, Supplier Id, Source Supplier Site Value, Source Destination Site Value, Base Key, Effective In Date, Yield, Part Source Eff Yield, JDP, Site, Reference Part Value, Type, Planning Calendars, Unit Of Measure, Source Rule, Gross Die Per Wafer |
| 132 | 0.2 Forecast Detail Die JD Modify | PartName, JDP, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Quantity, Header |
| 14492 | 0.3 CMP:JDModify_Die | PartName, JDP, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Quantity, Header, JDP, Source ID, Supplier Id, Source Supplier Site Value, Source Destination Site Value, Base Key, Effective In Date, Yield, Part Source Eff Yiel |
| 0 | 0.4 CMP:JDModifyDie_FDFactor | PartName, JDP, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Quantity, Effective In Date, Eff Date, Yield, Eff Yield, Gross Die Per Wafer |
| 0 | 0.5 CMP:JDModifyDie Wafer To Die List | PartName, JDP, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Die Quantity, Wf Qty, Eff Date, Eff Yield, Gross Die Per Wafer |
| 0 | 0.6 SCR:JDModifyDie | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Die Quantity, Wf Qty, Input UoM |
| 132 | 0.7 UPD:ForecastDetail(EA)JDModify | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Die Quantity, Wf Quantity, Input Uom New |
| | **Wafer to Die for CD**（分節標題） | |
| 1846 | 0.1 CMP: TPY & GDPW | CPN, JDP, Source ID, Supplier Id, Source Supplier Site Value, Source Destination Site Value, Base Key, Effective In Date, Yield, Part Source Eff Yield, JDP, Site, Reference Part Value, Type, Planning Calendars, Unit Of Measure, Source Rule, Gross Die Per Wafer |
| 132 | 0.2 Forecast Detail(WF) | JDP, PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Wf Quantity, Header |
| 192 | 0.3 CMP: TPY & GDPW for JDP | JDP, PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Wf Quantity, Base Key, Effective In Date, Yield, Part Source Eff Yield, Gross Die Per Wafer, TM6 |
| 0 | 0.4 CMP: Fd factor WF | JDP, PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Wf Quantity, Effective In Date, Eff Date, Yield, Eff Yield, Gross Die Per Wafer |
| 0 | 0.5 CMP:wafer to die List | JDP, PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Wf Quantity, Die Qty, Eff Date, Eff Yield, Gross Die Per Wafer |
| 132 | 0.6 FD Casd WF | JDP, PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, UoM Quantity, Header |
| 25272 | 0.7 CMP:SNP to CASD FD WF | JDP, PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, UoM Quantity, Header, Base Key, Effective In Date, Yield, Gross Die Per Wafer, TM6 |
| 0 | 0.8 CMP:FD Factor CASD WF | JDP, PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Wafer Quantity, Effective In Date, Eff Date, Yield, Eff Yield, Gross Die Per Wafer |
| 0 | 0.9 CMP:Wafer to Die Casd | JDP, PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Wafer Quantity, Die Qty, Eff Date, Eff Yield, Gross Die Per Wafer |
| 0 | 0.10 SRC:ForecastDetail(WF)New | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Wf Quantity, Die Qty, Input UoM |
| 588 | 0.11 UPD:ForecastDetail(WF) | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Wf Quantity, Die Quantity, Input Uom New |
| | **Cowos In for BASECASD**（分節標題） | |
| 29 | 0.3 LKP: CASDP PartSource | CASD, Site, Fixed Lead Time |
| 42 | 0.5 ForecastDetail | Category, Customer Id, Part Name, PartSite, CustomerSite, Id, FixedLT, Date, Original Date, Ref Part, Wf Quantity, Die Quantity, Input Uom New |
| 21 | 0.5 Forecast Detail (No Fixed LT & Qty 0) | Category, Customer Id, Part Name, PartSite, CustomerSite, Id, Original Date, Ref Part, Wf Quantity, Die Quantity, Value, Input Uom New |
| 0 | 0.7 FD Date Split BaseCASD | Category, Customer Id, Part Name, PartSite, CustomerSite, Id, FixedLT, Date, Original Date, Ref Part, Wf Quantity, Die Quantity, Input Uom New, Value |
| 0 | 0.9 CMP:FD Spilt BaseCASD | Category, Customer Id, Part Name, PartSite, CustomerSite, Id, Cycle Time, Original Date, Date, No of days, Ref Part, Wf Quantity, Die Quantity, Value, Input Uom New, Previous Value, New Column |
| 0 | 0.11 CMP:DailyWFCount BaseCASD | Category, Customer Id, Part Name, PartSite, CustomerSite, Cycle Time, Id, Date, Original Date, No of days, Ref Part, Wf Quantity, Display Count, Die Quantity, Value, Input Uom New, Previous Value, New Column |
| 0 | 0.12 CMP:DailyWFSplit BaseCASD | Category, Customer Id, Part Name, PartSite, CustomerSite, Id, Cycle Time, Original Date, Pushed Date, No of days, Ref Part, Display Count, Wf Quantity, Die Quantity, Value, Input Uom New |
| 0 | 0.13 SRC: FD_BaseCASD_COWOS_updated | Category, Customer Id, Part Name, PartSite, CustomerSite, Id, Pushed Date, Ref Part, Wf Quantity, Die Quantity, Value, Input Uom New |
| 21 | 0.14 SRC: Forecast Detail (BaseCASD Cowos in) | Category, Customer Id, Part Name, PartSite, CustomerSite, Id, Pushed Date, Ref Part, Wf Quantity, Die Quantity, Input Uom New |
| 42 | 0.15 UPD:ForecastDetail (BaseCASD Cowos In) | Category, Customer Id, Part Name, PartSite, CustomerSite, Id, Date, Ref Part, Wf Quantity, Die Quantity, Input Uom New |
| | **COWOS In Logic**（分節標題） | |
| 1329 | 0.1 PartSource | SNP, JDP, Site, Fixed Lead Time |
| 3699 | 0.2 CMP:SNP & JDP Cowos | SNP, JDP, CASD |
| 78 | 0.3 LKP:PartSource | JDP, Site, Fixed Lead Time |
| 4129 | 0.4 LKP:Customer | Id, In Out |
| 30 | 0.5 ForecastDetail_CD to JD | Category, Customer Id, JDP, PartSite, CustomerSite, Cowos In, Id, FixedLT, Date, Original Date, PartName, Wf Quantity, Die Quantity, Input Uom New |
| 30 | 0.6 CMP:ForecastDetail_CD to JD | Category, Customer Id, JDP, PartSite, CustomerSite, Id, Date, PartName, Wf Quantity, Die Quantity, Input Uom New |
| 0 | 0.7 ForecastDetail_CD to JD | Category, Customer Id, JDP, PartSite, CustomerSite, Cowos In?, Id, Cycle Time, Original Date, PartName, Wf Quantity, Die Quantity, Input Uom New |
| 31 | 0.8 Numbers | Value |
| 0 | 0.9 FD: Date Split | Category, Customer Id, JDP, PartSite, CustomerSite, Cowos In?, Cycle Time, Id, Original Date, PartName, Wf Quantity, Die Quantity, Input Uom New, Value |
| 0 | 0.10 CMP:FD Spilt | Category, Customer Id, Value, JDP, PartSite, CustomerSite, Id, Cycle Time, Forecast Original Date, Original Date, No of days, PartName, Wf Quantity, Die Quantity, Input Uom New, Previous Value |
| 0 | 0.11 CMP:DailyWFCount | Category, Customer Id, JDP, PartSite, CustomerSite, Cycle Time, Id, Forecast Original Date, Original Date, Value, No of days, PartName, Wf Quantity, Display Count, Die Quantity, Input Uom New, Previous Value |
| 0 | 0.12 CMP:DailyWFSplit | Category, Customer Id, JDP, PartSite, CustomerSite, Id, Cycle Time, Original Date, Pushed Date, Value, No of days, PartName, Display Count, Wf Quantity, Die Quantity, Input Uom New |
| 0 | 0.13 SRC: FD_CDToJD_COWOS_updated | Category, Customer Id, JDP, PartSite, CustomerSite, Id, Pushed Date, PartName, Wf Quantity, Die Quantity, Input Uom New |
| 30 | 0.14 SCR:FD_Cowos_updated | Category, Customer Id, JDP, PartSite, CustomerSite, Id, Pushed Date, PartName, Wf Quantity, Die Quantity, Input Uom New |
| | **Push MaxJD to Absent Months & CD to JD**（分節標題） | |
| 6 | 0.14 SCR:FD_Cowos-AddMonth | Category, Customer Id, JDP, PartSite, CustomerSite, Id, PartName, Input Uom New, Pushed Date, Wf Quantity, Die Quantity |
| 12 | 0.15 Numbers | Value |
| 72 | 0.16 CMP:FD & Number | Category, Customer Id, JDP, PartSite, CustomerSite, Id, PartName, Input Uom New, Pushed Date, Month, Wf Quantity, Die Quantity, Value |
| 18 | 0.17 CMP:AddMonth | Category, Customer Id, JDP, PartSite, CustomerSite, Id, PartName, Input Uom New, Pushed Date, Month, Add Month, New Date, Wf Quantity, Die Quantity, Value |
| 18 | 0.18 SRC:FD_AddMonth | Category, Customer Id, JDP, PartSite, CustomerSite, Id, New Date, PartName, Wf Quantity, Die Quantity, Input Uom New |
| 48 | 0.19 SRC:FD_COWOS_AddMonth | Category, Customer Id, JDP, PartSite, CustomerSite, Id, New Date, PartName, Wf Quantity, Die Quantity, Input Uom New |
| | **Push MaxJD as per SNP MaxLT**（分節標題） | |
| 6 | 2.0 MaxMonth&Qty | Category, Customer Id, JDP, PartSite, CustomerSite, Id, New Date, End Date, PartName, Wf Quantity, Die Quantity, Input Uom New, SNP LT Month, New Pushed Date |
| 0 | 2.0 PushBySNPLT | Category, Customer Id, JDP, PartSite, CustomerSite, Id, PartName, Input Uom New, New Date, New Pushed Date, Wf Quantity, Die Quantity |
| 12 | 2.1 Numbers | Value |
| 0 | 2.2 PushMonthsToFDSNP | Category, Customer Id, JDP, PartSite, CustomerSite, Id, PartName, Input Uom New, New Date, New Pushed Date, Month, Wf Quantity, Die Quantity, Value |
| 0 | 2.3 MonthToAddToFD | Category, Customer Id, JDP, PartSite, CustomerSite, Id, PartName, Input Uom New, New Date, New Pushed Date, Month, Wf Quantity, Die Quantity, Value, Final Dates |
| 0 | 2.4 FinalMonthsToAdd | Category, Customer Id, JDP, PartSite, CustomerSite, Id, Final Dates, PartName, Wf Quantity, Die Quantity, Input Uom New |
| 48 | 2.5 SCR:CDToJDCurrent | Category, Customer Id, JDP, PartSite, CustomerSite, Id, New Date, PartName, Wf Quantity, Die Quantity, Input Uom New |
| 6 | 0.20 SCR:HDH | Category, Customer Id, JDP, CustomerSite |
| 194 | 0.21 INS:HDH | Category, Customer Id, Customer Part, Customer Site |
| 132 | 0.15 UPD:ForecastDetail | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, JDP, Wf Quantity, Die Quantity, Input Uom New |
| | **JDCurrent Wafer to Die**（分節標題） | |
| 3699 | 0.1 CMP:SNP & JDP | SNP, JDP, CASD |
| 970 | 0.2 CMP:SNP & TPY | Part, JDP, CASD, Reference Part Value, TM6, GDPW, Effective In Date, CASD Eff In Date, JDP Eff In Date, Eff In Date, Yield, CASD Yield, JDP Yield, Base Key, TPYYield, Unit Of Measure |
| 0 | 0.3 CMP:JDP TPY_JDCurrentModify | JDP, GDPW, TPYYield, Eff In Date, UOM, Base Key |
| 30 | 0.4 Forecast Detail_JDCurrentModify | PartName, JDP, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Previous WF Quantity, Wf Quantity, Header |
| 30 | 0.5 CMP:FDFactor(EA)_JDCurrentModify | PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Previous WF Quantity, Wf Quantity, GDPW, TPY Effective Yield, Valid Effecctive Date, TPYYield, Eff In Date |
| 30 | 0.6 WafertoDieList_JDCurrent | PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Previous WF Quantity, Wf Quantity, DieQty, GDPW, TPY Effective Yield, Valid Effecctive Date |
| 30 | 0.7 SRC:FD(WF)JD_CurrentModify | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Previous WF Quantity, Wf Quantity, DieQty, Input UoM |
| 0 | 0.8 UPD:FD(WF)JD_CurrentModify | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Previous WF Quantity, Wf Quantity, Die Quantity, Input Uom Value |
| | **CASD Wafer to Die**（分節標題） | |
| 21 | 0.1 Forecast Detail_BasecasdModify | PartName, JDP, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Previous WF Quantity, Wf Quantity, Header |
| 21 | 0.2 CMP:JDP TPY_BasecasdCurrentModify | JDP, GDPW, TM6, TPYYield, Eff In Date, UOM, Base Key |
| 21 | 0.3 CMP:FDFactor(EA)_BasecasdModify | PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Previous WF Quantity, Wf Quantity, GDPW, TM6, TPY Effective Yield, Valid Effective Date, TPYYield, Eff In Date |
| 21 | 0.4 WaferToieList_BaseCasd | PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Previous WF Quantity, Wf Quantity, Die Qty, GDPW, TPY Effective Yield, Valid Effective Date |
| 21 | 0.5 SRC:FD(wf)Basecasd | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Previous WF Quantity, Wf Quantity, Die Qty, Input UoM |
| 0 | 0.6 UPD:FD(WF)BasecasdModify | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Previous WF Quantity, Wf Quantity, Die Quantity, Input Uom Value |
| | **RHJD Wafer to Die**（分節標題） | |
| 0 | 0.1 Forecast Detail_RHJDModify | PartName, JDP, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Previous WF Quantity, Wf Quantity, Header |
| 21 | 0.2 CMP:JDP TPY_RhjdCurrentModify | JDP, GDPW, TM6, TPYYield, Eff In Date, UOM, Base Key |
| 0 | 0.3 CMP:FDFactor(EA)_RHJD | PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Previous WF Quantity, Wf Quantity, GDPW, TM6, TPY Effective Yield, Effective Valid Date, TPYYield, Eff In Date |
| 0 | 0.4 WafertoDieList_Rhjd | PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Previous WF Quantity, Wf Quantity, Die Qty, GDPW, TPY Effective Yield, Effective Valid Date |
| 0 | 0.5 SRC:FD(Wf)Rhjd | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Previous WF Quantity, Wf Quantity, Die Qty, Input UoM |
| 0 | 0.6 UPD:FD(WF)RhjdModify | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Previous WF Quantity, Wf Quantity, Die Quantity, Input Uom Value |
| | **JD to RHJD**（分節標題） | |
| 0 | SRC:ForecastDetail_RHJD | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Wf Quantity, Die Quantity, Input Uom New |
| 132 | UPD:ForecastDetail_RHJD | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Wf Quantity, Die Quantity, Input Uom New |
| | **JDCurrent Actualization Die**（分節標題） | |
| 10449 | 0.1CPN & JDP | JDP, CPN |
| 1846 | 0.2 CMP:SNP & JDP(Actualization) | JDP, SNP |
| 0 | 0.3LKP:AM CASD Cutoff Rule Map(FD) | SNP End Part, ActualCutoff Date |
| 0 | 0.4 LKP:SNP & JDP(Actualization) | SNP, JDP, Actual Cutoff Date |
| 28191 | 0.5 IndDem | Part SNP, Part JDP, Part Site Value, Demand Type, Due Date, Actual Cutoff Date, Quantity |
| 0 | 0.6 CMP:Ind | Part JDP, Part Site Value, Due Date, Quantity |
| 30 | 0.7 Forecast Detail(JD Actualization) | Part  Name, Site, Date, Actual Cutoff Date, Quantity, Input Uom Value |
| 0 | 0.8 CMP: ForecastDetail (JD Actiualization) | Part  Name, Site, Date, Quantity |
| 0 | 0.9 CMP:FD&IND_JD Actual | Part  Name, Site, Date, FD Quantity, ID Quantity |
| 195 | 0.10 ForecastDetail(JD Actualization) | Part, Site, Date, Category, Customer Id, Id, Quantity |
| 0 | 0.11 SRC:ActualizedForecastJD | Part  Name, Site, Date, Category, Customer Id, Id, ID Quantity |
| 30 | 0.12 UPD:ActualizedFDJD | Part, Site, Date, Category, Customer Id, Id, Quantity |
| | **JDCurrent Actualization Wafer**（分節標題） | |
| 0 | 0.1 Detailed JDP Cutoff Date | JDP, ActualCutoff Date, CASD Month |
| 0 | 0.2 Forecast Detail(JD Actualization WF) | Part  Name, Site, Date, Actual Cutoff Date, Wf Quantity, Input Uom Value |
| 0 | 0.3 CMP: ForecastDetail (JD Actiualization WF) | Part  Name, Site, Date, Wf Quantity |
| 0 | 0.4 CMP:FD&IND_JD Actual_WF | Part  Name, Site, Date, FD Quantity, ID Quantity |
| 195 | 0.5 ForecastDetail(JD Actualization WF) | Part, Site, Date, Category, Customer Id, Id, Wf Quantity |
| 0 | 0.6 SRC:ActualizedForecastJD_WF | Part  Name, Site, Date, Category, Customer Id, Id, ID Quantity |
| 30 | 0.7 UPD:ActualizedFDJD_WF | Part, Site, Date, Category, Customer Id, Id, Wf Quantity |
| | **Actualized JD Die to Waferr**（分節標題） | |
| 51 | 0.1 Die To Wafer List Actualization | PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Cutoff Date, Input UoM, Die Quantity, WF Quantity, GDPW, TPY Eff Yield, Valid Effective Date |
| 0 | 0.2 CMP:DieToWaferListActualization | PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Cutoff Date, Input UoM, Die Quantity, WF Quantity, GDPW, TPY Eff Yield, Valid Effective Date |
| 0 | 0.3 SRC:ForecastDetail(Die)Actualization | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Die Quantity, WF Quantity, Input UoM |
| 132 | 0.4 UPD:ForecastDetail(EA)Actualiation | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Die Quantity, Wf Quantity, Input Uom New |
| | **Actualized JD Wafer to Die**（分節標題） | |
| 81 | 0.1 Wafer To Die List Actualization | PartName, Category, Customer Id, PartSite, CustomerSite, Id, Date, Actua Cutoff Date, Input UoM, Wafer Quantity, Die Quantity, GDPW, TPY Eff Yield, Valid Effective Date |
| 0 | 0.2 CMP:WaferToDieListActualization | PartName, Category, Customer Id, PartSite, CustomerSite, Id, Date, Actua Cutoff Date, Input UoM, Wafer Quantity, Die Quantity, GDPW, TPY Eff Yield, Valid Effective Date |
| 0 | 0.3 SRC:ForecastDetail(WF)Actualization | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Wafer Quantity, Die Quantity, Input UoM |
| 588 | 0.4 UPD:ForecastDetail(WF)Actualization | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Wf Quantity, Die Quantity, Input Uom New |
| | **CASD Actualization Die**（分節標題） | |
| 10449 | 1.0CPN & JDP | JDP, CPN |
| 1290 | 2.0 CMP:SNP & Casd(Actualization) | CASD, SNP |
| 0 | 3.0LKP:AM CASD Cutoff Rule Map(FD) | SNP End Part, ActualCutoff Date |
| 0 | 3.0 LKP:SNP & CASD(Actualization) | SNP, CASD, Actual Cutoff Date |
| 28191 | 4.0IndDem | Part SNP, Part CASD, Part Site Value, Demand Type, Due Date, Actual Cutoff Date, Quantity |
| 0 | 5.0 CMP:IndDen | Part Casd, Part Site Value, Due Date, Quantity |
| 21 | 6.0 Forecast Detail(CASD Actualization) | Part  Name, Site, Date, Actual Cutoff Date, Quantity, Input Uom Value |
| 0 | 7.0 CMP FD BASECASD | Part  Name, Site, Date, Quantity |
| 0 | 8.0 CMP: FD & IND CASD | Part  Name, Site, Date, FD Quantity, ID Quantity |
| 195 | 9.0 ForecastDetail(CASD Actualization) | Part, Site, Date, Category, Customer Id, Id, Quantity |
| 0 | 10.0 SRC:FD Actualized CASD | Part  Name, Site, Date, Category, Customer Id, Id, ID Quantity |
| 21 | 11.0 UPD:ActualizedFDCASD | Part, Site, Date, Category, Customer Id, Id, Quantity |
| | **CASD Actualization Wafer**（分節標題） | |
| 0 | Detailed CASDP Cutoff Date | CASDP, Cutoff Date, CASD Month |
| 0 | 6.0.1 Forecast Detail(CASD Actualization WF) | Part  Name, Site, Date, Actual Cutoff Date, Wf Quantity, Input Uom Value |
| 0 | 7.0.1 CMP FD BASECASD WF | Part  Name, Site, Date, Wf Quantity |
| 0 | 8.0.1 CMP: FD & IND CASD WF | Part  Name, Site, Date, Wf Quantity, ID Quantity |
| 195 | 9.0.1 ForecastDetail(CASD Actualization WF) | Part, Site, Date, Category, Customer Id, Id, Wf Quantity |
| 0 | 10.0.1 SRC:FD Actualized CASD WF | Part  Name, Site, Date, Category, Customer Id, Id, ID Quantity |
| 21 | 11.0.1 UPD:ActualizedFDCASD WF | Part, Site, Date, Category, Customer Id, Id, Wf Quantity |
| | **Actualized CASD Die to Wafer**（分節標題） | |
| 51 | 0.1 Die To Wafer List Actualization_Basecasd | PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Cutoff Date, Input UoM, Die Quantity, WF Quantity, GDPW, TPY Eff Yield, Valid Effective Date |
| 0 | 0.2 CMP:DieToWaferListActualization_Basecasd | PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Cutoff Date, Date, Input UoM, Die Quantity, WF Quantity, GDPW, TPY Eff Yield, Valid Effective Date |
| 0 | 0.3 SRC:ForecastDetail(Die)Actualization_Basecasd | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Die Quantity, WF Quantity, Input UoM |
| 132 | 0.4 UPD:ForecastDetail(EA)Actualiation_Basecasd | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Die Quantity, Wf Quantity, Input Uom New |
| | **Actualized CASD Wafer to Die**（分節標題） | |
| 81 | 0.1 Wafer To Die List Actualization_Basecasd | PartName, Category, Customer Id, PartSite, CustomerSite, Id, Date, Actua Cutoff Date, Input UoM, Wafer Quantity, Die Quantity, GDPW, TPY Eff Yield, Valid Effective Date |
| 0 | 0.2 CMP:WaferToDieListActualization_basecasd | PartName, Category, Customer Id, PartSite, CustomerSite, Id, Date, Actua Cutoff Date, Input UoM, Wafer Quantity, Die Quantity, GDPW, TPY Eff Yield, Valid Effective Date |
| 0 | 0.3 SRC:ForecastDetail(WF)Actualization_Basecasd | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Wafer Quantity, Die Quantity, Input UoM |
| 588 | 0.4 UPD:ForecastDetail(WF)Actualization_Basecasd | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Wf Quantity, Die Quantity, Input Uom New |
| | **Backward and Forward Planning Simulate Delta**（分節標題） | |
| 0 | 01.MOD_Simulated Delta Conversion--End Part Demand | Header Category, Header Part Customer Customer Id, Header Part Customer Part Name, Header Part Customer Part Site, Id, Date, UoMQuantity, New Value  UoMQuantiyBaseline+SimulationQuantity |
| 3505 | 02.MOD_Simulated Delta Conversion--Component Supply | Part Name, Part Site Value, Line, Order Id, Order Site, Order Type, Date, Quantity, New Value QuantityBaselin+SRSimulationQuantity |
| 5298 | 03.1 DES:Sched Receipt(Delta+Baseline convert to Qty) | Line, Order Id, OrderSite PartSite, Order Type, Order Type Control Set Value, PartName, Due Date, Quantity, Total Quantity, Quantity Baseline, Quantity Simulation |
| 45 | 03.2 SRC Comp Scheduled Receipt | Line, Order Id, OrderSite PartSite, Order Type, Order Type Control Set Value, PartName, Due Date, Quantity, Total Quantity, Quantity Baseline, Quantity Simulation |
| 45 | 03.3 SRC:Sched Receipt | Line, Order Id, OrderSite PartSite, Order Type, Order Type Control Set Value, PartName, Due Date, Quantity, Total Quantity, Quantity Baseline, Quantity Simulation |
| 8 | 04. DEL:SRC:Sched Receipt | Line, Order Id, OrderSite PartSite, Order Type, Order Type Control Set Value, PartName, Due Date, Quantity, Total Quantity, Quantity Baseline, Quantity Simulation |

### tsmc_Non-C651 Calculator and Converter

開啟時需要的變數：`{'DemandCategory': 'No'}`

| 列數 | 工作表 | 欄位 |
|---:|---|---|
| 81 | MOD:Wafer Qty | Category, Customer Id, Part Name, Part Site, Customer Site, Id, Date, Die Quantity, Input Uom Value, Wf Quantity, New Wafer Qty |
| 132 | MOD:WaferQtyToPreviousWaferQty | Category, Customer Id, Part Name, Part Site, Customer Site, Id, Date, Die Quantity, Input Uom Value, Previous WF Quantity, Wf Quantity |
| 27 | SRC:Wafer Qty | Category, Customer Id, Part Name, Part Site, Customer Site, Id, Date, Input Uom Value, Die Quantity, Wf Quantity |
| 970 | Part | Part, JDP, Site, Reference Part Value, Type, Planning Calendars, Unit Of Measure, Source Rule, Gross Die Per Wafer, Product Family, Product Group1, Product Group2, Product Group3, TM6, Stage Segment L1, Is C651, Before Forecast Interval, After Forecast Interva |
| 0 | TPY | Part, Site, Source ID, Supplier Id, Source Supplier Site Value, Source Destination Site Value, Base Key, Effective In Date, Yield, Part Source Eff Yield |
| 1846 | FlatBillDown(JDP) | JDP, CPN |
| 1290 | FlatBillDown(CASDP) | JDP, CPN |
| 3699 | CMP:SNP & JDP | SNP, JDP, CASD |
| 0 | LKP:CASDP & TPY | CASD, Yield, Effective In Date |
| 0 | LKP: JDP & TPY | JDP, Yield, Effective In Date |
| 970 | CMP:SNP & TPY | Part, JDP, CASD, Reference Part Value, TM6, GDPW, Effective In Date, CASD Eff In Date, JDP Eff In Date, Eff In Date, Yield, CASD Yield, JDP Yield, Base Key, TPYYield, Unit Of Measure |
| 21 | CMP:JDP TPY | JDP, GDPW, TM6, TPYYield, Eff In Date, UOM, Base Key |
| 132 | Forecast Detail | PartName, JDP, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Quantity, Header |
| 51 | CMP:FDFactor(EA) | PartName, Header Part Customer Part Reference Part Value, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Quantity, GDPW, TPY Eff Yield, Valid Effective Date, TPYYield, Eff In Date |
| 0 | Die To Wafer List | PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Die Quantity, WF Quantity, GDPW, TPY Eff Yield, Valid Effective Date |
| 0 | SRC:ForecastDetail(Die) | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Die Quantity, WF Quantity, Input UoM |
| 132 | UPD:ForecastDetail(EA) | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Die Quantity, Wf Quantity, Input Uom New |
| 0 | CMP:JDP TPY(WF) | JDP, GDPW, TM6, TPYYield, Eff In Date, UOM, Base Key |
| 132 | Forecast Detail(WF) | PartName, JDP, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Wf Quantity, Header |
| 81 | CMP:FDFactor(WF) | PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Wf Quantity, GDPW, TPY Eff Yield, Valid Effective Date, TPYYield, Eff In Date, Input UoM |
| 81 | Wafer To Die List | PartName, Category, Customer Id, PartSite, CustomerSite, Id, Date, Input UoM, Wafer Quantity, Die Quantity, GDPW, TPY Eff Yield, Valid Effective Date |
| 81 | SRC:ForecastDetail(WF) | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Wafer Quantity, Die Quantity, Input UoM |
| 588 | UPD:ForecastDetail(WF) | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Wf Quantity, Die Quantity, Input Uom New |
| 1329 | PartSource | SNP, JDP, Site, Fixed Lead Time |
| 3699 | CMP:SNP & JDP Cowos | SNP, JDP, CASD |
| 78 | LKP:PartSource | JDP, Site, SNP, Fixed Lead Time |
| 30 | ForecastDetail_CD to JD | Category, Customer Id, JDP, PartSite, CustomerSite, Cowos In, Id, FixedLT, Date, Original Date, PartName, Wf Quantity, Die Quantity, Input Uom New |
| 30 | CMP:ForecastDetail_CD to JD | Category, Customer Id, JDP, PartSite, CustomerSite, Id, Date, PartName, Wf Quantity, Die Quantity, Input Uom New |
| 4129 | LKP:Customer | Id, In Out |
| 30 | SCR:FD_Cowos_updated | Category, Customer Id, JDP, PartSite, CustomerSite, Id, Pushed Date, PartName, Wf Quantity, Die Quantity, Input Uom New |
| 132 | UPD:ForecastDetail | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, JDP, Wf Quantity, Die Quantity, Input Uom New |
| 0 | ForecastDetail_CD to JD copy | Category, Customer Id, JDP, PartSite, CustomerSite, Cowos In?, Id, Cycle Time, Original Date, PartName, Wf Quantity, Die Quantity, Input Uom New |
| 31 | Numbers | Value |
| 0 | FD: Date Split | Category, Customer Id, JDP, PartSite, CustomerSite, Cowos In?, Cycle Time, Id, Original Date, PartName, Wf Quantity, Die Quantity, Input Uom New, Value |
| 0 | CMP:FD Spilt | Category, Customer Id, Value, JDP, PartSite, CustomerSite, Id, Cycle Time, Original Date, No of days, PartName, Wf Quantity, Die Quantity, Input Uom New, Previous Value, New Column |
| 0 | CMP:DailyWFCount | Category, Customer Id, Value, JDP, PartSite, CustomerSite, Cycle Time, Id, Original Date, No of days, PartName, Wf Quantity, Display Count, Die Quantity, Input Uom New, Previous Value, New Column |
| 0 | CMP:DailyWFSplit | Category, Customer Id, Value, JDP, PartSite, CustomerSite, Id, Cycle Time, Original Date, Pushed Date, No of days, PartName, Display Count, Wf Quantity, Die Quantity, Input Uom New |
| 0 | SRC: FD_CDToJD_COWOS_updated | Category, Customer Id, JDP, PartSite, CustomerSite, Id, Pushed Date, PartName, Wf Quantity, Die Quantity, Input Uom New |
| 30 | Forecast Detail_JDCurrentModify | PartName, JDP, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Previous WF Quantity, Wf Quantity, Header |
| 21 | CMP:JDP TPY_JDCurrentModify | JDP, GDPW, TM6, TPYYield, Eff In Date, UOM, Base Key |
| 30 | CMP:FDFactor(EA)_JDCurrentModify | PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Previous WF Quantity, Wf Quantity, GDPW, TM6, TPY Effective Yield, Valid Effecctive Date, TPYYield, Eff In Date |
| 30 | WafertoDieList_JDCurrent | PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Previous WF Quantity, Wf Quantity, DieQty, GDPW, TPY Effective Yield, Valid Effecctive Date |
| 30 | SRC:FD(WF)JD_CurrentModify | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Previous WF Quantity, Wf Quantity, DieQty, Input UoM |
| 0 | UPD:FD(WF)JD_CurrentModify | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Previous WF Quantity, Wf Quantity, Die Quantity, Input Uom Value |
| 21 | Forecast Detail_BasecasdModify | PartName, JDP, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Previous WF Quantity, Wf Quantity, Header |
| 21 | CMP:JDP TPY_BasecasdCurrentModify | JDP, GDPW, TM6, TPYYield, Eff In Date, UOM, Base Key |
| 21 | CMP:FDFactor(EA)_BasecasdModify | PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Previous WF Quantity, Wf Quantity, GDPW, TM6, TPY Effective Yield, Valid Effective Date, TPYYield, Eff In Date |
| 21 | WaferToieList_BaseCasd | PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Previous WF Quantity, Wf Quantity, Die Qty, GDPW, TPY Effective Yield, Valid Effective Date |
| 21 | SRC:FD(wf)Basecasd | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Previous WF Quantity, Wf Quantity, Die Qty, Input UoM |
| 0 | UPD:FD(WF)BasecasdModify | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Previous WF Quantity, Wf Quantity, Die Quantity, Input Uom Value |
| 0 | Forecast Detail_RHJDModify | PartName, JDP, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Previous WF Quantity, Wf Quantity, Header |
| 21 | CMP:JDP TPY_RhjdCurrentModify | JDP, GDPW, TM6, TPYYield, Eff In Date, UOM, Base Key |
| 0 | CMP:FDFactor(EA)_RHJD | PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Previous WF Quantity, Wf Quantity, GDPW, TM6, TPY Effective Yield, Effective Valid Date, TPYYield, Eff In Date |
| 0 | WafertoDieList_Rhjd | PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Input UoM, Previous WF Quantity, Wf Quantity, Die Qty, GDPW, TPY Effective Yield, Effective Valid Date |
| 0 | SRC:FD(Wf)Rhjd | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Previous WF Quantity, Wf Quantity, Die Qty, Input UoM |
| 0 | UPD:FD(WF)RhjdModify | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Previous WF Quantity, Wf Quantity, Die Quantity, Input Uom Value |
| 0 | SRC:ForecastDetail_RHJD | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Wf Quantity, Die Quantity, Input Uom New |
| 132 | UPD:ForecastDetail_RHJD | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Wf Quantity, Die Quantity, Input Uom New |
| 10449 | 0.1CPN & JDP | JDP, CPN |
| 1846 | 0.2 CMP:SNP & JDP(Actualization) | JDP, SNP |
| 0 | 0.3LKP:AM CASD Cutoff Rule Map(FD) | SNP End Part, ActualCutoff Date |
| 0 | 0.3 LKP:SNP & JDP(Actualization) | SNP, JDP, Actual Cutoff Date |
| 28191 | 0.4IndDem | Part SNP, Part JDP, Part Site Value, Demand Type, Due Date, Actual Cutoff Date, Quantity |
| 0 | 0.6 CMP:Ind | Part JDP, Part Site Value, Due Date, Quantity |
| 0 | Detailed JDP Cutoff Date | JDP, ActualCutoff Date, CASD Month |
| 30 | 0.8 Forecast Detail(JD Actualization) | Part  Name, Site, Date, Actual Cutoff Date, Quantity, Input Uom Value |
| 0 | CMP:0.8 ForecastDetail (JD Actiualization) | Part  Name, Site, Date, Quantity |
| 0 | 0.9 CMP:FD&IND_JD Actual | Part  Name, Site, Date, FD Quantity, ID Quantity |
| 195 | 0.12 ForecastDetail(JD Actualization) | Part, Site, Date, Category, Customer Id, Id, Quantity |
| 0 | 0.13 SRC:ActualizedForecastJD | Part  Name, Site, Date, Category, Customer Id, Id, ID Quantity |
| 30 | 0.14 UPD:ActualizedFDJD | Part, Site, Date, Category, Customer Id, Id, Quantity |
| 0 | 0.8.1 Forecast Detail(JD Actualization WF) | Part  Name, Site, Date, Actual Cutoff Date, Wf Quantity, Input Uom Value |
| 0 | CMP:0.8.1 ForecastDetail (JD Actiualization WF) | Part  Name, Site, Date, Wf Quantity |
| 0 | 0.9.1 CMP:FD&IND_JD Actual_WF | Part  Name, Site, Date, FD Quantity, ID Quantity |
| 195 | 0.12.1 ForecastDetail(JD Actualization WF) | Part, Site, Date, Category, Customer Id, Id, Wf Quantity |
| 0 | 0.13.1 SRC:ActualizedForecastJD_WF | Part  Name, Site, Date, Category, Customer Id, Id, ID Quantity |
| 30 | 0.14.1 UPD:ActualizedFDJD_WF | Part, Site, Date, Category, Customer Id, Id, Wf Quantity |
| 51 | Die To Wafer List Actualization | PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Cutoff Date, Input UoM, Die Quantity, WF Quantity, GDPW, TPY Eff Yield, Valid Effective Date |
| 0 | CMP:DieToWaferListActualization | PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Cutoff Date, Input UoM, Die Quantity, WF Quantity, GDPW, TPY Eff Yield, Valid Effective Date |
| 0 | SRC:ForecastDetail(Die)Actualization | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Die Quantity, WF Quantity, Input UoM |
| 132 | UPD:ForecastDetail(EA)Actualiation | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Die Quantity, Wf Quantity, Input Uom New |
| 81 | Wafer To Die List Actualization | PartName, Category, Customer Id, PartSite, CustomerSite, Id, Date, Actua Cutoff Date, Input UoM, Wafer Quantity, Die Quantity, GDPW, TPY Eff Yield, Valid Effective Date |
| 0 | CMP:WaferToDieListActualization | PartName, Category, Customer Id, PartSite, CustomerSite, Id, Date, Actua Cutoff Date, Input UoM, Wafer Quantity, Die Quantity, GDPW, TPY Eff Yield, Valid Effective Date |
| 0 | SRC:ForecastDetail(WF)Actualization | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Wafer Quantity, Die Quantity, Input UoM |
| 588 | UPD:ForecastDetail(WF)Actualization | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Wf Quantity, Die Quantity, Input Uom New |
| 10449 | 1.0CPN & JDP | JDP, CPN |
| 1290 | 2.0 CMP:SNP & Casd(Actualization) | CASD, SNP |
| 0 | 3.0LKP:AM CASD Cutoff Rule Map(FD) | SNP End Part, ActualCutoff Date |
| 0 | 3.0 LKP:SNP & CASD(Actualization) | SNP, CASD, Actual Cutoff Date |
| 28191 | 4.0IndDem | Part SNP, Part CASD, Part Site Value, Demand Type, Due Date, Actual Cutoff Date, Quantity |
| 0 | 5.0 CMP:IndDen | Part Casd, Part Site Value, Due Date, Quantity |
| 0 | Detailed CASDP Cutoff Date | CASDP, Cutoff Date, CASD Month |
| 21 | 6.0 Forecast Detail(CASD Actualization) | Part  Name, Site, Date, Actual Cutoff Date, Quantity, Input Uom Value |
| 0 | 7.0 CMP FD BASECASD | Part  Name, Site, Date, Quantity |
| 0 | 8.0 CMP: FD & IND CASD | Part  Name, Site, Date, FD Quantity, ID Quantity |
| 195 | 9.0 ForecastDetail(CASD Actualization) | Part, Site, Date, Category, Customer Id, Id, Quantity |
| 0 | 10.0 SRC:FD Actualized CASD | Part  Name, Site, Date, Category, Customer Id, Id, ID Quantity |
| 21 | 11.0 UPD:ActualizedFDCASD | Part, Site, Date, Category, Customer Id, Id, Quantity |
| 0 | 6.0.1 Forecast Detail(CASD Actualization WF) | Part  Name, Site, Date, Actual Cutoff Date, Wf Quantity, Input Uom Value |
| 0 | 7.0.1 CMP FD BASECASD WF | Part  Name, Site, Date, Wf Quantity |
| 0 | 8.0.1 CMP: FD & IND CASD WF | Part  Name, Site, Date, Wf Quantity, ID Quantity |
| 195 | 9.0.1 ForecastDetail(CASD Actualization WF) | Part, Site, Date, Category, Customer Id, Id, Wf Quantity |
| 0 | 10.0.1 SRC:FD Actualized CASD WF | Part  Name, Site, Date, Category, Customer Id, Id, ID Quantity |
| 21 | 11.0.1 UPD:ActualizedFDCASD WF | Part, Site, Date, Category, Customer Id, Id, Wf Quantity |
| 51 | Die To Wafer List Actualization_Basecasd | PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Cutoff Date, Input UoM, Die Quantity, WF Quantity, GDPW, TPY Eff Yield, Valid Effective Date |
| 0 | CMP:DieToWaferListActualization_Basecasd | PartName, Category, Customer Id, Customer Name, PartSite, CustomerSite, Id, Date, Cutoff Date, Input UoM, Die Quantity, WF Quantity, GDPW, TPY Eff Yield, Valid Effective Date |
| 0 | SRC:ForecastDetail(Die)Actualization_Basecasd | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Die Quantity, WF Quantity, Input UoM |
| 132 | UPD:ForecastDetail(EA)Actualiation_Basecasd | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Die Quantity, Wf Quantity, Input Uom New |
| 81 | Wafer To Die List Actualization_Basecasd | PartName, Category, Customer Id, PartSite, CustomerSite, Id, Date, Actua Cutoff Date, Input UoM, Wafer Quantity, Die Quantity, GDPW, TPY Eff Yield, Valid Effective Date |
| 0 | CMP:WaferToDieListActualization_basecasd | PartName, Category, Customer Id, PartSite, CustomerSite, Id, Date, Actua Cutoff Date, Input UoM, Wafer Quantity, Die Quantity, GDPW, TPY Eff Yield, Valid Effective Date |
| 0 | SRC:ForecastDetail(WF)Actualization_Basecasd | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Wafer Quantity, Die Quantity, Input UoM |
| 588 | UPD:ForecastDetail(WF)Actualization_Basecasd | Category, Customer Id, PartName, PartSite, CustomerSite, Id, Date, Wf Quantity, Die Quantity, Input Uom New |

### 90 Archive CD & JD

開啟時需要的變數：`{'vCustomerList': 'No', 'vOldVersionID': 'No'}`

| 列數 | 工作表 | 欄位 |
|---:|---|---|
| 588 | Forecast Detail Records | Begin Date, End Date, Header Category, Header Customer, Header Item, Header Location, ID, Location, Quantity, Wafer Quantity, Effective Unit Price |
| 0 | SRC:Forecast Detail Records_CDandJD | Begin Date, End Date, Header Category, Header Customer, Header Item, Header Location, ID, Location, Quantity, Wafer Quantity, CASDP Qty, CASDP Uo M Qty, Effective Unit Price, Value |
| 0 | DEL:ForecastDetails_CDandJD | EffectiveUnitPrice, End Date, Header Category, Customer, Location, Item, Location, Id, Quantity, Value, Wf Quantity, Effective Unit Price |
| 0 | Historical Demand Table for Insert Forecast Details | Begin Date, End Date, Series Header Category, Series Header Customer, Series Header Item, Series Header Location, Series ID, Location, Quantity, Wafer Quantity, CASDP Qty, CASDP Uo M Qty, Unit Price, Value |

### 20 CD Landing Summary

（404：非公開或已移除）


### 20 JD/RHJD/BASECASD Changelog

開啟時需要的變數：`{}`

| 列數 | 工作表 | 欄位 |
|---:|---|---|
| 0 | JD Changelog | Version ID, Change Type, CPN, Customer Family, Customer Code, Demand Date, Old Qty, New Qty, Old Qty WF, New Qty WF, Rationale, Changed At, Edited By |
| 0 | RHJD Changelog | Version ID, Change Type, CPN, Customer Family, Customer Code, Demand Date, Old Qty, New Qty, Old Qty WF, New Qty WF, Rationale, Changed At, Edited By |
| 0 | BASECASD Changelog | Version ID, Change Type, CPN, Customer Family, Customer Code, Demand Date, Old Qty, New Qty, Old Qty WF, New Qty WF, Rationale, Changed At, Edited By |
| 0 | JD to RHJD Rationale | Customer Family, Demand Id, Rationale, Timestamp, User Id |
| 0 | SoCP Rationale | Change Type, Demand Date, Header Category, Header Part Customer Customer Id, Header Part Customer Part Name, Header Part Customer Part Site, Input Uo M, New Qty, New Qty WF, Old Qty, Old Qty WF, Rationale, So CP Id, Timestamp, User ID |

### WH CMD Create RHJD from JD

（404：非公開或已移除）


### tsmc_CMD_Simulate End Demand and Supply with Delta

（404：非公開或已移除）


### tsmc_CMD W2D Convertor JW Final

（404：非公開或已移除）


### tsmc_Partial CD Load Cleanup

開啟時需要的變數：`{}`

| 列數 | 工作表 | 欄位 |
|---:|---|---|
| 30 | INS: Category CD_Wrong | Id, Header Category, Customer Id, Part Name, Site, Date, Quantity |
| 0 | DEL: Category CD_Current - Error | Id, Header Category, Customer Id, Part Name, Site, Date, Quantity |
| 0 | DEL: Category CD_Wrong | Id, Header Category, Customer Id, Part Name, Site, Date, Quantity |
| 0 | SRC: Category CD_Current to CD_Wrong | Id, Header Category, Customer Id, Part Name, Site, Date, Quantity |
