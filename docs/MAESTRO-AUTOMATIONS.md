# Maestro sandbox：邏輯轉換／自動化工作簿總盤點（2026-10-21）

> 讀法：REST API 唯讀，逐本開整本工作簿，只記工作表名稱、欄位、列數，不讀資料列；料號、客戶、單號不出現在本文（工作簿標題裡的一個料號已遮蔽）。
> 來源名單：9/7 快取的 948 本公開工作簿，以名稱挑出 278 本候選（命令、轉換、計算、上傳、清理、驗證、模擬、參數），兩輪共開 261 本（去掉純備份／copy）。
> 結果：**可讀 65 本**、404（私有或已移除）148 本、開啟失敗 48 本（壞掉的工作表／HTTP 500／不支援小計）。系統工作簿（script／排程清單）自 9 月起 404，所以 753 支 script 本身看不到，只能從命令工作簿（名稱帶 CMD／90／UPD／INS／DEL）推回自動化的內容。

## 一、家族總覽與 DbSim 對應

| 家族 | 工作簿數 | 他們在做什麼 | DbSim 對應／差距 |
|---|---:|---|---|
| A 資料載入／發布 | 12 | 把 ERP／PDM 匯出落到 Maestro 的輸入表與控制集，並逐表檢查 | `data/import_*.py`＋管理後台載入；控制表由 `data/knobs.py` 生成。缺的表：Pool／Warehouse／Location／Shipment／Routing／Supplier |
| B CD → JD 轉換（需求轉換） | 69 | CD（客戶需求）→ JD／RHJD／BASECASD 的轉換、載入模擬情境、歸檔、清理、變更紀錄 | `engine/conversion.py`＋§56.4 `engine/cdjd.py`（已做六條規則）；載入模擬情境＝`/api/load`＋convert＋publish；歸檔＝`loads`／`events`／`plan_run` |
| C Wafer ⇄ Die 換算 | 11 | Wafer ⇄ Die 單位換算（GDPW × 時相良率） | `conversion.yield_factor`＋`GdpwField`（已有） |
| D 良率（Yield） | 16 | 時相良率的維護、乘積（compounded）、改良率後的需求模擬 | `YieldValue` 表＋`YieldItems` 乘積＋情境 what-if（已有） |
| E 前置時間／Shift Month | 25 | 製程段（TD／RW／LSI）累計 cycle time → Shift Month、時相 PartSource 前置、在途到期日改寫 | `SNPTimePhasedLeadTimeValue`＋§62.2（已有）；§56.4 前置位移（已做）；在途到期日批次改寫＝工作簿改格；Shift Month 主檔沒有專表 |
| F RW Split（後段供給拆分） | 4 | TM6 層後段在途依相依需求比例拆到 SNP／RW 料號，寫回 SupplyOrder／ScheduledReceipt | §69.4 BOP `expand()` 搬在途（已有）；按比例拆在途**沒有**（候選新規則） |
| G 模擬／what-if 與規劃開關 | 19 | Delta 模擬（baseline＋delta 寫成列）、硬／軟限制開關、計畫單轉實單、Balance Check 開關 | 情境 overlay（更簡單）；`ConstraintType`／`PartType` 開關；ScheduledReceipt 插列；ProductGroup 旗標 |
| H 驗證（Validation） | 36 | BOM 展平重算 SNP 集合與對照表比對、Option Ratio、ForecastDetail 回推晶圓、站點來源、庫存在途、Balance Check 比對 | `merge_tm32.enrich`／`SrcPartMappingToSNP`；驗證可做成 `tools/` 腳本（**沒有**現成的驗證報表） |
| I 參數／主檔維護 | 14 | 消耗窗、需求時間柵欄、Planning BOM、MRP 日期、供給分配、預測攤分 | `Part.Before/AfterForecastInterval`、`DemandTimeFence`＋`DTFRule`、Planning BOM、`DELTASIM_TODAY`、§64.2（已有）；Spread Profile 攤分**沒有** |
| J 其他 | 55 | 標準 RapidResponse 範本、占位或用途不明 | — |

## 二、逐本註記（可讀的本子：工作表、列數、邏輯、對應）

### A. 資料載入／發布

- **! RS_WB_Data Import and Checking** — 可讀
  - 46 張工作表、215,288 列。
  - 資料匯入後的檢查工作簿：46 張表逐表列出（含 Part Customer 1,141、Forecast Item 78、Historical Demand Header 194、Constraint 14／Constraint Available 20、Planner Code 4,412、Buyer Code 75、PLND Calendar 14）。等於我們管理後台「資料集」載入後的 counts ＋ 衍生表驗證。
- **Data Publish** — 可讀
  - 62 張工作表、207,151 列。
  - 整套 Maestro 資料模型的「發布」工作簿：62 張表＝每一張輸入表與控制集（Part 14,011、PartSource 18,650、BOM 86,682、IndependentDemand 28,873、ScheduledReceipt 5,306、OnHand 1,411、ForecastDetail 588、Calendar、PartType 52、OrderPolicy 19、SupplyType 78、SupplyStatus 49、DemandType 59…）。這就是他們 On-Prem 刷資料的目標表清單，對應我們 `data/schema.py` 的輸入表＋`data/knobs.py` 的控制表。對照：我們有 Part／PartSource／BOM／需求／在途／庫存／預測／日曆／控制表；沒有 Pool／Model／Warehouse／Location／Shipment／Routing／EngineeringChange／RangeOfCoverage／SpreadProfile／Supplier／Carrier 這些表。
- **Import External Data** — 可讀
  - 5 張工作表、122,272 列。
  - 外部資料匯入的落地表：Independent Demands 28,873、Scheduled Receipts 5,306、On Hand 1,411、Bills Of Material 86,682、Operations（空）。欄位是 ERP 匯出格式（Order Number／Line／Customer／Promised Date／Shipped Quantity／Build Status）。對應我們 `data/import_xlsx.py`（Maestro 工作簿匯出）與 `import_tm32.py`。
- **Scripts Workbook** — 可讀
  - 1 張工作表、1 列。
  - 只有一張表一列訊息：腳本清單不在這本（系統工作簿 `RapidResponse System Data` 9 月起 404，9/3 掃描時有 753 支 script、170 個排程）。
- ** MyTestDriveImport** — 404（非公開／已移除）
- **DP Script Resources** — 開啟失敗；變數 `CategoryValue, HorizonId`
- **DRP Script Resources** — 開啟失敗；變數 `ToPartName, ToPartSite, FromPartName, FromPartSite, Id, TransferDestinationId, SourceId, BaseKey, FirmingDestinationSite, FirmingSupplierId, FirmingSupplierSite, FirmingOrder, FirmingOrderSite, FirmingOrderType, FirmingOrderLine, FirmingOrderTypeControlSet, FirmingShipmentId, ShipDate`
- **IPO Script Resources** — 404（非公開／已移除）
- **Test_Script_API** — 404（非公開／已移除）
- **tsmc_RAW Data API Load** — HTTP 500（伺服器錯誤）
- **WB_Input_Upload_TSMC(IJH)** — 404（非公開／已移除）
- **WB_Output_Upload_TSMC(IJH)** — 404（非公開／已移除）

### B. CD → JD 轉換（需求轉換）

- **20 Demand Management - BUOD VoV  & Stagger Report** — 可讀
  - 0 張工作表、0 列。
  - 工作表：
- **20 Demand Management - C651** — 可讀；變數 `VisibleCustomerID, VisibleFDCategory`
  - 3 張工作表、0 列。
  - C651 版，多 Summary - SoCP。
- **20 Demand Management - Non-C651** — 可讀；變數 `Category`
  - 3 張工作表、0 列。
  - Actualization 的來源表：Detailed AM CASD Cutoff Rule Map（SNP End Part、Product Body、Customer、Actual Cutoff Date、CASD Month、Cutoff Period、Lead Time）、Detailed JDP Cutoff Date、Actualized Forecast。對應我們 §56.4 `ActualizeRule`（目前單一截止日；按 SNP／客戶的 cutoff map 是下一步）。
- **20 Demand Management - Non-C651 Standard Bucketing** — 可讀
  - 3 張工作表、0 列。
  - 同上，多 Detailed CASDP Cutoff Date。
  - 備份／複本（未逐本開）：20 Demand Management - Non-C651 Standard Bucketing COPY、20 Demand Management - Non-C651 Standard Bucketing copy
- **20 Demand Stagger - Non-C651** — 可讀
  - 0 張工作表、0 列。
  - 工作表：
- **20 JD/RHJD/BASECASD Changelog** — 可讀
  - 5 張工作表、0 列。
  - JD／RHJD／BASECASD 三個類別的變更紀錄表（Version ID、Change Type、CPN、Customer、Demand Date、Old/New Qty（EA 與 WF）、Rationale、Edited By）＋ JD to RHJD Rationale、SoCP Rationale。目前 0 列。對應我們 `events` 的 change 事件（before／after／user）；缺 Rationale 欄位（可加進事件 payload）。
- **90 Archive CD & JD** — 可讀；變數 `vCustomerList, vOldVersionID`
  - 4 張工作表、588 列。
  - 把 CD 與 JD 的 ForecastDetail 歸檔成 Historical Demand（版本化：vOldVersionID、vCustomerList）。對應我們的 `loads` 世代＋`events`＋`plan_run` 歷史。
- **90 Non-C651 Calculator and Converter** — 可讀；變數 `DemandCategory`
  - 180 張工作表、160,007 列。
  - **CD → JD 轉換器本體**（180 張表、11 個分節）。已在 `docs/MAESTRO-CD-TO-JD.md` 逐段研讀並做進 DbSim（CONTRACTS §56.4：客戶 In/Out、前置位移、推月、Actualization、按天拆、RHJD 複寫）。
  - 備份／複本（未逐本開）：90 Non-C651 Calculator and Converter copy
- **Forecast Spreading_0713** — 可讀
  - 2 張工作表、0 列。
  - 共識預測依 Spread Profile 攤到週／日（isC651Week）。對應我們月→月底單點；§56.4 DaySplitRule 是平均攤，沒有 profile。
- **tsmc_CMD_Irene** — 可讀
  - 14 張工作表、6,275 列。
  - **把 CD 載進模擬情境的命令**：01 刪除／插入 Simulation Customer（4,147）→ 02 Part Customer（1,141；Order Priority、Demand Type、Disaggregation Calendar、Spread Rule）→ 03 Header（CASD Original／CD Current／CASD Current 各 194）→ 04 ForecastDetail（588）。MOD（刪）／DES（目標）／SRC（來源）三張一組。對應我們：`POST /api/load`＋`/demand/convert`＋`/demand/publish` 一次做完；Part Customer 的 Spread Rule／Disaggregation 我們沒有（週拆月用 Planning Calendars）。
- **tsmc_CMD_Irene_New_CASD/JD/RHJD Current** — 可讀
  - 14 張工作表、6,280 列。
  - 同上，改寫到 CASD／JD／RHJD Current 三個類別。
- **tsmc_JD Changelog** — 可讀
  - 1 張工作表、0 列。
  - JD 變更紀錄表（JD Version、Change Type、CPN、Customer、Old/New Qty、Rationale）。
- **tsmc_Non-C651 Calculator and Converter** — 可讀；變數 `DemandCategory`
  - 112 張工作表、103,254 列。
  - 同上的原稿（112 張表、未編號）。
- **tsmc_Partial CD Load Cleanup** — 可讀
  - 4 張工作表、30 列。
  - 載錯的 CD：`CD_Current` → `CD_Wrong` 搬移再刪。對應我們轉換的 `errors`（no_jdp_mapping／no_snp_mapping）與情境 discard。
- **WH_tsmc_CD Landing Summary** — 可讀
  - 3 張工作表、0 列。
  - CD 載入狀態報表：Landing Summary（客戶、CD 版本、載入筆數、成功／失敗型別）、Success Log、Fail Log。對應我們載入回應的 counts／warnings／errors；沒有獨立的落地紀錄表。
- **20  BUOD VoV - Waterfall** — 404（非公開／已移除）
- **20 C651 Demand Stagger** — 404（非公開／已移除）
- **20 CASD/BOOK Report** — 404（非公開／已移除）
  - 備份／複本（未逐本開）：20 CASD/BOOK Report_0903 Backup
- **20 CD Landing Summary** — 404（非公開／已移除）
- **20 CD Landing Summary - 0826 (WIP)** — 404（非公開／已移除）
- **20 Demand Management - BUOD VoV & Stagger Ref 906 v2 BK** — 404（非公開／已移除）
- **20 Demand Management - BUOD VoV & Stagger Report Final 904** — 404（非公開／已移除）
- **20 Demand Management - BUOD VoV Report** — HTTP 500（伺服器錯誤）；變數 `Category, CDVersion1, Category3, CDVersion3, From`
  - 備份／複本（未逐本開）：20 Demand Management - BUOD VoV Report Ref 906 BK
- **20 Demand Management - BUOD VoV Report Ref 905** — 404（非公開／已移除）
- **20 Demand Management - BUOD Waterfall Report Ref 904** — 404（非公開／已移除）
- **20 Demand Management - C651 HS** — 404（非公開／已移除）
- **20 Demand Management - C651 Sulan** — 404（非公開／已移除）
- **20 Demand Management - C651 Sulan ORG** — 404（非公開／已移除）
- **20 Demand Management - Non - C651 Standard bucketing workbook** — 404（非公開／已移除）
- **20 Demand Management - Non-C651 HS** — 404（非公開／已移除）
- **20 Demand Management - Non-C651 Standard Bucketing BAOBAO** — 404（非公開／已移除）
- **20 Demand Management - Non-C651 Standard Bucketing-PR** — 404（非公開／已移除）
- **20 Demand Management - Non-C651_Irene Test** — 404（非公開／已移除）
- **20 Demand Management - without removing columns** — 404（非公開／已移除）
- **20 Demand Management_Demo** — 404（非公開／已移除）
- **20 Demand Stagger - C651** — 開啟失敗；變數 `vCalendar`
  - 備份／複本（未逐本開）：20 Demand Stagger - C651 (Backup)
- **20 Demand Stagger - C651 - PR** — 404（非公開／已移除）
- **20 Demand Stagger - Non-C651 Ref 904 BU** — 404（非公開／已移除）
- **20 Demand Stagger - Non-C651-PR** — 404（非公開／已移除）
- **90 C651 Calculator and Converter** — 404（非公開／已移除）
- **90 C651 Calculator and Converter HS** — 404（非公開／已移除）
- **90 CMD BASECASD Changelog** — 開啟失敗；變數 `Timestamp`
- **90 CMD Create RHJD from JD** — 404（非公開／已移除）
- **90 CMD Create RHJD from JD - 0820** — 404（非公開／已移除）
- **90 CMD JD Changelog** — 404（非公開／已移除）
- **90 CMD RHJD Changelog** — 404（非公開／已移除）
- **90 CMD SoCP Changelog** — 404（非公開／已移除）
- **90 Non-C651 Calculator and Converter original** — 404（非公開／已移除）
- **90 Non-C651 Calculator and Converter Ref 825** — 404（非公開／已移除）
- **Demand Stagger** — 404（非公開／已移除）
- **Forecast Spreading** — 404（非公開／已移除）
- **tsmc_CASD Booking Validation** — 壞掉的工作表「Summary - CASD Booking」，整本開不了；變數 `ShowShippedQty`
- **tsmc_CD Landing Summary** — HTTP 500（伺服器錯誤）；變數 `vLastProcessedTimestamp`
- **tsmc_CD Landing Summary - WIP** — 404（非公開／已移除）
- **tsmc_CD Landing Summary MG** — 404（非公開／已移除）
- **tsmc_CD Landing Summary-Sajal** — 404（非公開／已移除）
- **tsmc_CMD_Irene_Modify** — 404（非公開／已移除）
- **tsmc_Non-C651 Calculator and Converter - WIP** — 404（非公開／已移除）
- **tsmc_Non-C651 Calculator and Converter 14-08-2026** — 壞掉的工作表「MOD:Wafer Qty」，整本開不了
- **tsmc_Non-C651 Calculator and Converter command names** — 404（非公開／已移除）
- **tsmc_Non-C651 Calculator and Converter-Ref** — 404（非公開／已移除）
- **tsmc_Non-C651 Calculator and Converter_test** — 404（非公開／已移除）
- **tsmc_Non-C651 Calculator and Converter_test0809** — 404（非公開／已移除）
- **tsmc_VoV Comparison (Bucket)** — 404（非公開／已移除）
- **tsmc_VoV Comparison 0803 Updated** — 404（非公開／已移除）
- **WH Check Abdul's_CD Landing Summary** — 404（非公開／已移除）
- **WH CMD Create RHJD from JD** — 404（非公開／已移除）
- **WH_ CMD Create RHJD from JD** — 404（非公開／已移除）
- **WH_ Demand Management - Non-C651 Standard Bucketing** — 404（非公開／已移除）

### C. Wafer ⇄ Die 換算

- **Backend Calculation** — 可讀
  - 1 張工作表、0 列。
  - 一張 AllPartsAttributes（Part、GDPW、Yield、Effective In Date、UOM、CASDP）：換算用的屬性快取。
- **tsmc_CMD W2D Convertor Temp** — 可讀
  - 4 張工作表、1,845 列。
  - 同上的命令版（4 張表：1.5 CMP FD WF Convertor → 2.1 CMP FD W2D → 3.1 SRC → 3.2 MOD，含 `Is Selected` 旗標只轉選到的列）。
- **tsmc_CPN-JDP to TM6 Mapping_FR4-2** — 可讀
  - 1 張工作表、0 列。
  - CPN／JDP → TM6 對照（Customer、Part Name、Reference Part、TM6），目前 0 列。對應我們 `SNPtoJDPtoCASDP.TM6` 與 `Part.ReferencePart`。
- **Wafer to Die Converter** — 可讀
  - 14 張工作表、18,856 列。
  - **標準 Wafer→Die 換算**（14 張表）：0.1 SNPtoJDPtoCASDP（1,021）→ 0.2 Part（2,847）→ 0.3/0.4 TPY（PartSource 良率）→ 1.1 CMP:SNP & TPY（949）→ 1.2 JDP Attribute → 1.3 Forecast Detail（588）→ 2.1 CMP:FD & Factor（GDPW × TPY Eff Yield，Valid Effective Date）→ 2.2 Wafer to Die List → 3.1 MOD／3.2 SRC 寫回（Category New、Input UoM New）；另有 LKP:ReferencePart（13,097：CPN→SNP/JDP/CASDP）。對應我們 `engine/conversion.py`（EA/MEA/WF 換算）。
- **Converter Wafer To Die** — 開啟失敗
- **Converter Wafer To Die 2** — 404（非公開／已移除）
- **Converter Wafer To Die 3** — 404（非公開／已移除）
- **tsmc_CMD W2D Convertor JW Final** — 404（非公開／已移除）
- **tsmc_CMD W2D Convertor Temp Ref820** — 404（非公開／已移除）
- **tsmc_Non-C651 Wafer to Die Converter** — 404（非公開／已移除）
- **tsmc_Wafer to Die Converter** — 404（非公開／已移除）

### D. 良率（Yield）

- **20 Simulation - Yield** — 可讀
  - 2 張工作表、1,274 列。
  - 良率參數上傳表（TM6、Yield Stage、Yield Item、Effective In Date、Yield；SNP 版加 SNP Site/Part/Functionality、Component 段）。對應我們 `YieldValue` 表＋工作簿批次改格。
- **90 CMD Yield Simulation** — 可讀
  - 10 張工作表、112,586 列。
  - **良率模擬命令**：End Demand（ForecastDetail 588）與 End Demand Booking（IndependentDemand 28,873）各有 Original／Modified Quantity 兩版（Yield、Quantity、Quantity 1）；Bill Of Material（SNP End Part、Assembly GDPW、PDM Usage、Yield）；FlatBillDown；Time Phased Yield Values（21,796）；Compounded Time Phased Yield；SNP Yield Items 明細（21,796）與 Related Yield Items（9,948）。邏輯：把時相良率乘積（compounded）套到末端需求量，算出改良率後的需求。對應我們：`YieldValue` 時相表＋`ConversionPolicy.YieldItems` 乘積＋情境 what-if（改 Yield 格就重算），不用複製 Original／Modified 兩份。
- **tsmc_Yield Simulation** — 可讀
  - 2 張工作表、1,274 列。
  - 同上（1,274 列）。
- **20 Planning Factor - Yield** — 404（非公開／已移除）
- **20 Yield Report - Nakayama** — 404（非公開／已移除）
- **20 Yield Simulation - Nakayama** — 404（非公開／已移除）
- **20 Yield Simulation_Melody** — 404（非公開／已移除）
- **90 CMD Yield Simulation - IJH** — 404（非公開／已移除）
- **Planning Parameters- Yield COC** — 404（非公開／已移除）
- **tsmc_CT Yield Validation** — 壞掉的工作表「Indented BOM」，整本開不了；變數 `LastEffectiveDate`
- **tsmc_Yield Comparision and Update** — 404（非公開／已移除）
- **tsmc_Yield Management_Sajal_Command_7_Split** — 404（非公開／已移除）
- **tsmc_Yield Simulation - Allow Insert New Bucket - for Irene** — 404（非公開／已移除）
- **tsmc_Yield Simulation and Input Table Adjustment** — 壞掉的工作表「Compounded Time Phased Yield」，整本開不了
- **Working WB Update Yield** — 404（非公開／已移除）
- **Yield Comparision and Update** — 404（非公開／已移除）

### E. 前置時間／Shift Month

- **20 Shift Month Upload** — 可讀
  - 2 張工作表、54 列。
  - 同上的 20 版（54 列主檔）。
- **tsmc_CMD Update Shift Month DTS** — 可讀
  - 7 張工作表、495 列。
  - **Shift Month 命令**（DTS＝Dock-to-Stock）：Insert Transfer TPPSLT Records（時相 PartSource 前置）→ Step 1/2/3（TD／RW／LSI 三段的 Buffer Time → New Buffer Time）→ Update SR Due Date（291 列：依 Multi Site Cum LT 把在途到期日往後移）→ ShiftMonth（204：SNP 元件 → Shift Month）。邏輯：依製程段（TD 測試／RW 重佈線／LSI）的累計 cycle time 算出「需求要往前幾個月」，寫進時相 PartSource 與在途到期日。對應我們：BOP 段節點的 FixedLeadTime／時相前置 ＋ §56.4 的前置位移；在途到期日改寫我們沒有（可用工作簿批次改 ScheduledReceipt.DueDate）。
- **tsmc_Cycle Time Validation** — 可讀
  - 2 張工作表、915,066 列。
  - Part Source（11,876：Lead Time Original／Fixed／Adjust／Dock To Stock／Eff）＋ Bottom-Up BOM View（903,190：Top Level → 每層 Assembly／Component、Is Critical）。驗證前置時間設定；對應我們 `WhereUsed*` 計算表＋`PartSource` 欄位。
- **tsmc_Lead Time Management** — 可讀
  - 4 張工作表、22,632 列。
  - **時相前置時間**：Time Phased Lead Time Values（6,368：Part/Source/TM6/Stage、Effective In Date、CycleTime items）→ Aggregated Time Phased Lead Time → SNP Cycle Time Items 明細與 Related Cycle Time Items（9,896）。邏輯：多個 cycle time 項目加總成生效日的前置時間。對應我們 `SNPTimePhasedLeadTimeValue`＋`GlobalSetting.UseTimePhasedLeadTime`（§62.2）。
- **tsmc_Shift Month Simulator** — 可讀
  - 2 張工作表、54 列。
  - Shift Month 主檔（Component TM6／Functionality → Assembly TM6／Functionality、Date、Shift Month，54 列）與上傳表。
- **tsmc_Shift Month Simulator - Data Check** — 可讀
  - 12 張工作表、55,746 列。
  - Shift Month 的驗證版（12 張）：各段 TimePhasedShiftMonth（Shift Month Raw／Days、Cycle Time Round Up）、CMD Insert Transfer TimePhasedPartSourceLeadTime（276）、3.MOD ShiftMonth（55,416：CP 元件 ↔ EP 成品的 Shift Month 對照）。
- **tsmc_Shift Month Simulator Jerome Edit** — 可讀
  - 2 張工作表、36 列。
  - 同上的個人版（36 列主檔）。
- **tsmc_Shift month Upload** — 可讀
  - 3 張工作表、110,832 列。
  - MOD:ShiftMonth 55,416 列（CPTM6／CP Part／Date → EP TM6／EP Part／Shift Month／Tech Name）＋上傳表（CP Tech Name、CPTM6、Date、Shift Month）。
- **tsmc_Shift Month Validation** — 可讀
  - 7 張工作表、16,173 列。
  - RW Wafer／Logic Wafer／LSI Wafer 三條鏈的 CumCT（累計 cycle time）、ShiftMonthRaw vs ShiftMonth、Delta／AbsGap、每層 Fixed／RoundUp 前置；PartSource Step 1–3 的 Buffer Time。等於我們 `tools/sim_scenarios.py` 裡 WIP cycle time 世界的驗證。
- **tsmc_Shift Month Validation v0727** — 可讀
  - 9 張工作表、480 列。
  - 同上較早版本。
- **tsmc_Shift Month Validation v804 for Enhancement** — 可讀
  - 11 張工作表、516 列。
  - 同上，加 TEMP ShiftMonth。
- **! TSMC Shift Month Demo** — 開啟失敗；變數 `LastEffectiveDate`
- **20 CMD Update Shift Month DTS** — 404（非公開／已移除）
- **90 CMD Shift Month** — 404（非公開／已移除）
- **90 Lead Time Management** — 404（非公開／已移除）
- **90 Lead Time Management_C651** — 404（非公開／已移除）
- **Lead Time Demo** — 404（非公開／已移除）
- **Lead Time Trending** — HTTP 500（伺服器錯誤）；變數 `HorizonStart`
- **tsmc_CMD Update Shift Month DTS JW** — 404（非公開／已移除）
- **tsmc_CMD Update Shift Month DTS_Hold** — 404（非公開／已移除）
- **tsmc_Lead Time Management_Irene** — 404（非公開／已移除）
- **tsmc_Shift Month Simulator-726 Revise** — 404（非公開／已移除）
- **tsmc_Shift Month Simulator-Release 8/9替換** — 404（非公開／已移除）
- **tsmc_Shift Month Simulator-Test TM6** — 404（非公開／已移除）
- **tsmc_Shift Month Simulator_Kevin** — 404（非公開／已移除）

### F. RW Split（後段供給拆分）

- **tsmc_CMD_RW Split** — 可讀；變數 `vTM6`
  - 21 張工作表、348 列。
  - **RW Split 命令**（21 張）：把 TM6 層級的後段在途（BE Supply 的 ScheduledReceipt）依 Dependent Demand 比例（1.1 DD List → Sum／Pct）或依該 TM6 下 RW 料號數量（1.42–1.45 PartSplitRatio）拆到各 SNP／RW 料號；Round Down；2.1 併 PartSource → 2.2 DEL SupplyOrder、UPD SupplyOrder（29）、UPD ScheduledReceipt（314）。對應我們：§69.4 BOP 拆細時 `expand()` 把在途搬到子段節點；按比例拆在途我們沒有（可做成 `ConversionPolicy` 之外的在途拆分規則）。
- **tsmc_Split RW** — 可讀
  - 6 張工作表、262 列。
  - 工作表：0.1 DependentDemand（0）、0.2 Sched Receipt（131）、1.1 DD List（0）、1.2 SR List（131）、Com: RW Split Result（0）、ValidateRunup（0）
  - 備份／複本（未逐本開）：tsmc_Shift month Upload BK、tsmc_Shift Month Validation COPY、tsmc_CMD Update Shift Month DTS-ref814 BK、tsmc_Non-C651 Calculator and Converter_Irene_Backup、tsmc_CMD_Backward /Forward Simulation Turn on/off_0819_Backup、tsmc_BUOD Balance Check Report_Backup_0812 (End Part 還沒加TM6前的最新版)、tsmc_BUOD Balance Check Report_New_0812_Backup (End part +TM6 用reference part)
- **tsmc_Split RW_JW 708** — 可讀
  - 7 張工作表、217 列。
  - 同上的精簡版（7 張：DD List、SR List、RW Split Result、SRC/DES Sched Receipt、ValidateRunup）。
- **tsmc_Split RW JW 707** — 404（非公開／已移除）

### G. 模擬／what-if 與規劃開關

- **20 Balance Check - Turn On Off** — 可讀
  - 1 張工作表、1 列。
  - Balance Check 畫面的開關（1 列 UI 旗標）。對應我們 ProductGroup profile 的 orders_count／planned_count 等旗標（§57／§60）。
- **Converting PlannedOrder To SR for (<AS 料號>)** — 可讀
  - 9 張工作表、23 列。
  - 把一個料號的計畫單轉成實單（firm SR）：10.1 DEL MPS-SupplyOrder → 10.2 Shipment → 10.3 Order Priority → 10.4 SupplyOrderCTPActivity → 10.5 ScheduledReceiptCTPActivity。對應我們：`ScheduledReceipt` 插列（工作簿新增列），沒有 CTP Activity 表。
- **tsmc_Balance Check - Show & Compare On/Off** — 可讀
  - 1 張工作表、21 列。
  - Balance Check 顯示／比較的 21 個開關（Supply Chain Position × Demand & Supply 項目）。對應我們 §57.3 的四列顯示與 `ProductGroup` 旗標。
- **tsmc_Balance Check - Turn On Off** — 可讀
  - 1 張工作表、1 列。
  - 同上。
- **tsmc_CMD_Backward /Forward Simulation Turn on/off** — 可讀；變數 `Functionality, TM6`
  - 1 張工作表、0 列。
  - 依 Functionality／TM6／StageSegmentL1 切換硬／軟限制（Available Rule 0=Soft、1=Hard）。對應我們 `ConstraintType.processing_rule`（LoadOnly／Constrained）與 `PartType.ATPCTPRule`，按產品群切換可用 ProductGroup profile。
- **20 Balance Check - Component constraint On/Off** — 404（非公開／已移除）
- **20 Balance Check - Scenario Comparison** — 開啟失敗；變數 `SupplyDemandSortDate, ChekcBookedvsCASD, ShowEarlyQuantity, ShowEarlyQuantity_M, ShowOnTimeQuantity, ShowOnTimeQuantity_M, ShowlateQuantity, ShowlateQuantity_M, ShowOsOut, ShowYieldAndGDPW, ShowAvailableDate, ShowAvailableDate_M`
- **20 Balance Check - Show & Compare Turn On/Off - Nakayama** — 404（非公開／已移除）
- **80 Nested Automation Chains** — 開啟失敗；變數 `EnabledACOnly`
- **90 CMD Demand and Supply Simulted Delta Qty Conversion** — 404（非公開／已移除）
- **90 CMD Part Availability Rule Turn on/off** — 404（非公開／已移除）
- **90 Scenario Automation Tasks** — 開啟失敗；變數 `TaskGroup, TaskSequence`
- **Temp_SimulationCommand** — 404（非公開／已移除）
- **test_MultiScenario Delta** — 404（非公開／已移除）
- **tsmc_BUOD_Simulation** — 壞掉的工作表「Simulate End Demand」，整本開不了
- **tsmc_BUOD_Simulation-Ref 809** — 404（非公開／已移除）
- **tsmc_CMD_Simulate End Demand and Supply with Delta** — 404（非公開／已移除）
- **tsmc_CMD_Simulate End Demand and Supply with Delta---Simulation** — 404（非公開／已移除）
- **TSMC_Forward Planning Simulation** — 404（非公開／已移除）

### H. 驗證（Validation）

- **S&OP Validation Manager (HT)** — 可讀；變數 `ControlSet, IndependentDemandStatus, OnHandType, ScheduledReceiptStatus`
  - 4 張工作表、588 列。
  - 標準 RR 範本：Forecast／Independent Demand／Inventory／Firm Supply 四張檢查表。
- **tsmc_BaseCASD Site Validation** — 可讀
  - 2 張工作表、6,078 列。
  - BaseCASD 的 AS 廠（5,694）／BP 廠（384）來源檢查（CASDP、Part、Site、Source、Type、Order Policy、Priority）。對應我們 `SiteMap`／`BopPolicy` 控制表。
- **tsmc_C651 Shippment% and Daily Spreading Validation** — 可讀
  - 2 張工作表、72 列。
  - SoCP 與 SNP 的出貨比例驗證（Ratio %、Gap?）＋ DemandDetail。
- **tsmc_ForecastDetail Validation** — 可讀
  - 10 張工作表、36,287 列。
  - ForecastDetail 驗證：JDP／CASD 層用 GDPW×Yield 回推晶圓數比對（Validation Quantity By Wafer）；Non-C CASDP/JDP Demand、Non-C CD（CoW Wafer Out）、C651 SoCP／SoC Weekly／PnP Monthly；GDPW-CASD／GDPW-JDP View；List:GDPW（34,164）。對應我們 `demand_summary` 的 wafers_req／wafers_alloc。
- **tsmc_ForecastDetail Validation_C651** — 可讀
  - 3 張工作表、0 列。
  - C651 版（指定要切到 Scenario 09.1／09.2／09.3 檢查）。
- **tsmc_Inventory and supply data validation** — 可讀；變數 `InvType, OrderType`
  - 3 張工作表、5,306 列。
  - 庫存（InvType、Expiry）與在途（Order Type、Status、Useable vs Original）彙總檢查。對應我們 `OnHand`／`ScheduledReceipt` 與 SupplyType／SupplyStatus 控制表。
- **tsmc_Option Ratio Validation** — 可讀
  - 3 張工作表、2,064 列。
  - JDP→SNP（1,021）、CASDP→JDP（22）、CASDP→SNP（1,021）的 Option Ratio 清單。對應我們 Planning BOM OptionRatio 與 `conversion._split`。
- **tsmc_SNP to CASDP C651 Validation** — 可讀
  - 10 張工作表、992,950 列。
  - **SNP 彙總驗證**：Base FlatBillDown（903,190）、SNPBOMTree（55,899）、SNPtoJDPtoCASDP → Src FlatBillDown（依 CASDP）→ Consolidate BOM Tree → CMP SNP Attribute by SEQ（Material Category、Service Flow Code、P Seq）→ Seq Group BY → Validate: Aggregated Count vs Master Count。邏輯：用 BOM 展平重算每個 CASDP 下的 SNP 集合，與對照表比對。對應我們 `data/merge_tm32.py` 的 enrich／`SrcPartMappingToSNP`，驗證可寫成 `tools/` 腳本。
- **tsmc_SNP to CASDP Non-C Validation** — 可讀
  - 10 張工作表、1,308,935 列。
  - 同上，Non-C651 產品線（FlatBillDown 149,824）。
- **tsmc_SNP to JDP Non-C Validation** — 可讀
  - 10 張工作表、1,202,694 列。
  - 同上，JDP 層（IsBuy／isComplexity／IsExcludedComplexity 旗標決定哪些組件納入）。
- **tsmc_SNP to SOCP C651 Validation** — 可讀
  - 10 張工作表、993,172 列。
  - 同上，C651 的 SoCP 層。
- **! TC Data Validation - Input Tables** — 404（非公開／已移除）
- **! TC Data Validation - Input Tables v1.7 jh** — 404（非公開／已移除）
- **! TC Data Validation - Input Tables v1.8** — 404（非公開／已移除）
- **!TSMC JDP Non-C Validation v0** — HTTP 500（伺服器錯誤）
- **!TSMC JDP Validation v429** — HTTP 500（伺服器錯誤）
- **!TSMC SNP JDP Validation v428 V1** — HTTP 500（伺服器錯誤）
- **!TSMC SNP JDP Validation v617** — 開啟失敗
- **!TSMC SNP to CASDP C651 Validation v0505** — HTTP 500（伺服器錯誤）
- **!TSMC SNP to CASDP Non-C Validation v0505** — HTTP 500（伺服器錯誤）
- **!TSMC SNP to JDP Non-C Validation v0505** — HTTP 500（伺服器錯誤）
- **!TSMC SNP to SOCP C651 Validation v0505** — HTTP 500（伺服器錯誤）
- **!TSMC TM32 SNP Validation** — HTTP 500（伺服器錯誤）
- **!TSMC TM32 to SNP Validation_0421** — HTTP 500（伺服器錯誤）
- **80 Data Validation - Input Tables** — 開啟失敗；變數 `ShowData, ProductFaimily`
- **80 Data Validation - Input Tables_suchen** — 404（非公開／已移除）
- **90 TSMC Input Table API Validation** — 404（非公開／已移除）
- **Data Validation - Planned Orders** — 開啟失敗；變數 `ExcludeMatchingParts`
- **Temp_改SNP Lookup_!TSMC TM32 to SNP Validation_0421_Irene** — HTTP 500（伺服器錯誤）
- **TSMC Data Validation** — 404（非公開／已移除）
- **tsmc TM32 SNP Validation** — HTTP 500（伺服器錯誤）
- **tsmc_BUOD Balance Check Comparison** — 壞掉的工作表「Summary (By Functionality)」，整本開不了；變數 `SupplyDemandSortDate, ChekcBookedvsCASD, ShowEarlyQuantity, ShowEarlyQuantity_M, ShowOnTimeQuantity, ShowOnTimeQuantity_M, ShowlateQuantity, ShowlateQuantity_M, ShowOsOut, ShowYieldAndGDPW, ShowAvailableDate, ShowAvailableDate_M, CoverageCalendar`
- **tsmc_Compare Balance Check Result** — 壞掉的工作表「02. Customized Compare (By End Part)」，整本開不了；變數 `SupplyDemandSortDate, ChekcBookedvsCASD, ShowEarlyQuantity, ShowEarlyQuantity_M, ShowOnTimeQuantity, ShowOnTimeQuantity_M, ShowlateQuantity, ShowlateQuantity_M, ShowOsOut, ShowYieldAndGDPW, ShowAvailableDate, ShowAvailableDate_M`
- **tsmc_PartSource Validation** — HTTP 500（伺服器錯誤）；變數 `LastEffectiveDate`
- **tsmc_SNP Aggregation Validation** — HTTP 500（伺服器錯誤）
- **tsmc_TM32 SNP Validation** — HTTP 500（伺服器錯誤）

### I. 參數／主檔維護

- **ADMIN Update MRP Date** — 可讀
  - 2 張工作表、2 列。
  - 更新 MRP 日曆的資料日（1 列）。對應我們 `DELETASIM_TODAY`／資料集的 today。
- **Allocation of Supply** — 可讀
  - 7 張工作表、4,247 列。
  - 標準 RR 範本：供給依廠區分配（Supply Site → Demand Site、Lead Time、Transfer Demand、Unallocated）。對應我們 §64.2 分配＋Transfer 來源。
- **Demand Planning Parameters** — 可讀
  - 3 張工作表、30,064 列。
  - 需求規劃參數：Planning BOM（2,042：Consume Forecast Demand Source）、Forecast Consumption（14,011：Forecast Calendar、Interval Spread／Before／After）、Demand Time Fence（14,011：Units、Date）。**直接對應**我們 `Part.BeforeForecastInterval／AfterForecastInterval`（§62.1 消耗窗）與 `Part.DemandTimeFence`＋`PartType.DTFRule`。
- **20 C651 Planning Parameters Report** — 404（非公開／已移除）
  - 備份／複本（未逐本開）：20 C651 Planning Parameters Report (Backup 20260905)
- **80 Business Solution Resources** — 開啟失敗；變數 `Application, NoTags`
- **80 C651 Planning Parameters Alter** — 404（非公開／已移除）
- **80 Resources Management** — 開啟失敗；變數 `ResourceTag, IsShared`
- **Alternate Part Tables** — 404（非公開／已移除）
- **Parameter Review (HT)** — 開啟失敗；變數 `PrimarySource`
- **Planning Parameter Manager (HT)** — 開啟失敗；變數 `ShowCosts`
- **Planning Parameters** — 含小計的工作表，API 不支援
- **Planning Parameters++** — 含小計的工作表，API 不支援
- **tsmc_AM Planning Parameter** — 404（非公開／已移除）
- **tsmc_Update Attributes** — 404（非公開／已移除）

### J. 其他（標準 RapidResponse 範本或用途不明）

- **20 AM Balance Check Report** — 可讀；變數 `SupplyDemandSortDate, ShowGDPW, ShowYield`
  - 1 張工作表、0 列。
  - 工作表：Summary (By Part)（0）
- **20 Balance Check Report-AM/RSO (Integration)** — 可讀；變數 `SupplyDemandSortDate, ShowGDPW, ShowYield, ShowEarlyQuantity, ShowEarlyQuantity_M, ShowlateQuantity, ShowOnTimeQuantity_M, ShowlateQuantity_M, ShowAvailableDate, ShowAvailableDate_M`
  - 1 張工作表、0 列。
  - 工作表：Summary (By Part) - AM/RSO（0）
- **20 Balance Check Report-RSO/AM** — 可讀；變數 `SupplyDemandSortDate, ShowGDPW, ShowYield`
  - 1 張工作表、0 列。
  - 工作表：Summary (By Part)（0）
- **@ReportNettingCTPConstraintInformation** — 可讀
  - 10 張工作表、58 列。
  - 引擎診斷報表（Netting／CTP 的限制使用、Pass、LCS、CDD）。對應我們 `plan_run`／`CapacityLoad`／`/api/scenario/{sid}/node`。
- **Buyer Commit to ERP** — 可讀
  - 1 張工作表、1 列。
  - 標準範本占位。
- **Supplier Collaboration Order Cleanup** — 可讀
  - 2 張工作表、0 列。
  - 標準 RR 範本：PO／PR 清理。無對應（我們沒有供應商協作）。
- *** Tool- Data Refresh CR Data Sheet** — 404（非公開／已移除）
- **20 Analysis - Supply Gap/Excess** — 404（非公開／已移除）
- **20 Balance Check Report - Demand & Supply On/Off Items** — 404（非公開／已移除）
- **20 Balance Check Report- BUOD** — 開啟失敗；變數 `SupplyDemandSortDate, TM6EndPart, ShowBooked_CASD, ShowEarlyQuantity, ShowEarlyQuantity_M, ShowOnTimeQuantity, ShowOnTimeQuantity_M, ShowlateQuantity, ShowlateQuantity_M, ShowOsOut, ShowYieldAndGDPW, ShowAvailableDate, ShowAvailableDate_M, CoverageCalendar, Functionality, TM6`
  - 備份／複本（未逐本開）：20 Balance Check Report- BUOD_Backup_0828、20 Balance Check Report- BUOD_Backup_0904、20 Balance Check Report- BUOD_Backup_20260906_SR in TM6 Test
- **20 Balance Check Report- BUOD Ref902** — 404（非公開／已移除）
- **20 BOM Analysis** — 404（非公開／已移除）
- **20 BUOD Stagger 906** — 404（非公開／已移除）
- **20 C651 PC Planning Sheet** — 404（非公開／已移除）
- **20 C651 SPLD V2V** — 404（非公開／已移除）
- **20 CASDP Attributes Matrix** — 404（非公開／已移除）
- **20 CASDP Attributes Matrix - Nakayama** — 404（非公開／已移除）
- **20 Forecast Consumption Analysis** — 404（非公開／已移除）
- **20 Part Properties** — 404（非公開／已移除）
- **20 Pegging Report – Supply/Demand** — 404（非公開／已移除）
- **20 Probe Card Monitoring** — 404（非公開／已移除）
- **20 Probe Card Monitoring - Avg Proto** — 404（非公開／已移除）
- **20 Probe Card Monitoring .. Before using SharedGrp** — 404（非公開／已移除）
- **20 SOCP Bin Planning** — 404（非公開／已移除）
- **20 SOCP Bin Planning - firm monthly** — 404（非公開／已移除）
- **20 SOCP Bin Planning - firm weekly** — 404（非公開／已移除）
- **20 Supply Order Analysis** — 404（非公開／已移除）
- **80 Initial Data** — 404（非公開／已移除）
- **80 Input Table** — 404（非公開／已移除）
- **90 Archive BASECASD** — 404（非公開／已移除）
- **90 CDFailAlertLog** — 404（非公開／已移除）
- **90 CMD Mid Component Supply Qty Split** — 404（非公開／已移除）
- **90 Historical Scenarios** — 404（非公開／已移除）
- **90 PartSource Priority** — 404（非公開／已移除）
- **@POC Import Tables** — 404（非公開／已移除）
- **_SCV Import** — 404（非公開／已移除）
- **ATP Generation & Consumption Analysis** — 404（非公開／已移除）
- **Baseline and Actual Project Comparison** — 需要別的 Filter
- **Cleanse Historical Data** — 404（非公開／已移除）
- **Converter** — 404（非公開／已移除）
- **Create Sample Data** — 404（非公開／已移除）
- **Data Import and Update Log-Debug** — 404（非公開／已移除）
- **ForecastDetailsLoad** — 404（非公開／已移除）
- **Melody_WB_Data Import and Checking** — 404（非公開／已移除）
- **MRPDate Update** — 404（非公開／已移除）
- **S&OP Data Cleansing** — 開啟失敗；變數 `PartLevel, ActualCategory, ForecastPeriod`
- **Scania Constraint Data Upload** — 404（非公開／已移除）
- **ScenarioAutomationTask** — 404（非公開／已移除）
- **test_IreneCreateWB-02** — 404（非公開／已移除）
- **Tool- Data Refresh CR Data Sheet** — 404（非公開／已移除）
- **tsmc_BUOD Balance Check Report** — 壞掉的工作表「Summary (By Functionality)」，整本開不了；變數 `SupplyDemandSortDate, ShowYieldAndGDPW, ShowEarlyQuantity, ShowEarlyQuantity_M, ShowOnTimeQuantity, ShowOnTimeQuantity_M, ShowlateQuantity, ShowlateQuantity_M, ShowOsOut, ShowAvailableDate, ShowAvailableDate_M, CoverageCalendar`
- **tsmc_BUOD Balance Check Report Ref Victor** — 404（非公開／已移除）
- **tsmc_BUOD Balance Check Report-Ref 820** — 404（非公開／已移除）
- **tsmc_BUOD Balance Check Report_WH** — 404（非公開／已移除）
- **tsmc_Planning Sheet (Balance Check)** — HTTP 500（伺服器錯誤）；變數 `DisplayBy, CoverageCalendar`

## 三、值得做進 DbSim 的（依價值排序）

1. **驗證報表（H 家族）**：SNP 彙總驗證（BOM 展平 vs 對照表）、Option Ratio、ForecastDetail 回推晶圓、站點來源。我們有資料與引擎，沒有「驗證表」；做成 `tools/validate_*.py` 或衍生表（§67），各半天。
2. **RW Split（F 家族）**：後段在途按相依需求比例拆到 SNP／RW 料號。做成在途的轉換規則（類似 §56.4），一到兩天。
3. **Actualization 的 cutoff map（B／I 家族）**：目前 `ActualizeCutoff` 是單一日期；他們是 per SNP End Part／客戶的 Cutoff Rule Map（含 Cutoff Period、Lead Time）。加一張控制表 `CasdCutoffRule`，半天。
4. **Spread Profile 攤分（I 家族）**：月量依 profile 攤到週／日（Forecast Spreading、DaySplitRule 的進階版）。一天。
5. **Shift Month 主檔與在途到期日改寫（E 家族）**：Shift Month 可由 BOP 段的時相前置導出（我們有機制，沒有主檔）；在途到期日改寫用批次改格即可。
6. **Changelog 的 Rationale 欄**：事件 payload 加 rationale，半天。
7. **Part Customer 層（B 家族）**：Order Priority／Demand Type／Spread Rule 按客戶×料號設定；我們是按列（IndependentDemand.OrderPriority）或群組，缺這一層。

## 四、附錄：全部 261 本的狀態

| 家族 | 工作簿 | 狀態 | 工作表 | 列數 | 變數 |
|---|---|---|---:|---:|---|
| A |  MyTestDriveImport | 404（非公開／已移除） | | |  |
| A | ! RS_WB_Data Import and Checking | 可讀 | 46 | 215,288 |  |
| A | Data Publish | 可讀 | 62 | 207,151 |  |
| A | DP Script Resources | 開啟失敗 | | | CategoryValue, HorizonId |
| A | DRP Script Resources | 開啟失敗 | | | ToPartName, ToPartSite, FromPartName, FromPartSite, Id, TransferDestinationId, SourceId, BaseKey, FirmingDestinationSite, FirmingSupplierId, FirmingSupplierSite, FirmingOrder, FirmingOrderSite, FirmingOrderType, FirmingOrderLine, FirmingOrderTypeControlSet, FirmingShipmentId, ShipDate |
| A | Import External Data | 可讀 | 5 | 122,272 |  |
| A | IPO Script Resources | 404（非公開／已移除） | | |  |
| A | Scripts Workbook | 可讀 | 1 | 1 |  |
| A | Test_Script_API | 404（非公開／已移除） | | |  |
| A | tsmc_RAW Data API Load | HTTP 500（伺服器錯誤） | | |  |
| A | WB_Input_Upload_TSMC(IJH) | 404（非公開／已移除） | | |  |
| A | WB_Output_Upload_TSMC(IJH) | 404（非公開／已移除） | | |  |
| B | 20  BUOD VoV - Waterfall | 404（非公開／已移除） | | |  |
| B | 20 C651 Demand Stagger | 404（非公開／已移除） | | |  |
| B | 20 CASD/BOOK Report | 404（非公開／已移除） | | |  |
| B | 20 CD Landing Summary | 404（非公開／已移除） | | |  |
| B | 20 CD Landing Summary - 0826 (WIP) | 404（非公開／已移除） | | |  |
| B | 20 Demand Management - BUOD VoV  & Stagger Report | 可讀 | | |  |
| B | 20 Demand Management - BUOD VoV & Stagger Ref 906 v2 BK | 404（非公開／已移除） | | |  |
| B | 20 Demand Management - BUOD VoV & Stagger Report Final 904 | 404（非公開／已移除） | | |  |
| B | 20 Demand Management - BUOD VoV Report | HTTP 500（伺服器錯誤） | | | Category, CDVersion1, Category3, CDVersion3, From |
| B | 20 Demand Management - BUOD VoV Report Ref 905 | 404（非公開／已移除） | | |  |
| B | 20 Demand Management - BUOD Waterfall Report Ref 904 | 404（非公開／已移除） | | |  |
| B | 20 Demand Management - C651 | 可讀 | 3 | 0 | VisibleCustomerID, VisibleFDCategory |
| B | 20 Demand Management - C651 HS | 404（非公開／已移除） | | |  |
| B | 20 Demand Management - C651 Sulan | 404（非公開／已移除） | | |  |
| B | 20 Demand Management - C651 Sulan ORG | 404（非公開／已移除） | | |  |
| B | 20 Demand Management - Non - C651 Standard bucketing workbook | 404（非公開／已移除） | | |  |
| B | 20 Demand Management - Non-C651 | 可讀 | 3 | 0 | Category |
| B | 20 Demand Management - Non-C651 HS | 404（非公開／已移除） | | |  |
| B | 20 Demand Management - Non-C651 Standard Bucketing | 可讀 | 3 | 0 |  |
| B | 20 Demand Management - Non-C651 Standard Bucketing BAOBAO | 404（非公開／已移除） | | |  |
| B | 20 Demand Management - Non-C651 Standard Bucketing-PR | 404（非公開／已移除） | | |  |
| B | 20 Demand Management - Non-C651_Irene Test | 404（非公開／已移除） | | |  |
| B | 20 Demand Management - without removing columns | 404（非公開／已移除） | | |  |
| B | 20 Demand Management_Demo | 404（非公開／已移除） | | |  |
| B | 20 Demand Stagger - C651 | 開啟失敗 | | | vCalendar |
| B | 20 Demand Stagger - C651 - PR | 404（非公開／已移除） | | |  |
| B | 20 Demand Stagger - Non-C651 | 可讀 | | |  |
| B | 20 Demand Stagger - Non-C651 Ref 904 BU | 404（非公開／已移除） | | |  |
| B | 20 Demand Stagger - Non-C651-PR | 404（非公開／已移除） | | |  |
| B | 20 JD/RHJD/BASECASD Changelog | 可讀 | 5 | 0 |  |
| B | 90 Archive CD & JD | 可讀 | 4 | 588 | vCustomerList, vOldVersionID |
| B | 90 C651 Calculator and Converter | 404（非公開／已移除） | | |  |
| B | 90 C651 Calculator and Converter HS | 404（非公開／已移除） | | |  |
| B | 90 CMD BASECASD Changelog | 開啟失敗 | | | Timestamp |
| B | 90 CMD Create RHJD from JD | 404（非公開／已移除） | | |  |
| B | 90 CMD Create RHJD from JD - 0820 | 404（非公開／已移除） | | |  |
| B | 90 CMD JD Changelog | 404（非公開／已移除） | | |  |
| B | 90 CMD RHJD Changelog | 404（非公開／已移除） | | |  |
| B | 90 CMD SoCP Changelog | 404（非公開／已移除） | | |  |
| B | 90 Non-C651 Calculator and Converter | 可讀 | 180 | 160,007 | DemandCategory |
| B | 90 Non-C651 Calculator and Converter original | 404（非公開／已移除） | | |  |
| B | 90 Non-C651 Calculator and Converter Ref 825 | 404（非公開／已移除） | | |  |
| B | Demand Stagger | 404（非公開／已移除） | | |  |
| B | Forecast Spreading | 404（非公開／已移除） | | |  |
| B | Forecast Spreading_0713 | 可讀 | 2 | 0 |  |
| B | tsmc_CASD Booking Validation | 壞掉的工作表「Summary - CASD Booking」，整本開不了 | | | ShowShippedQty |
| B | tsmc_CD Landing Summary | HTTP 500（伺服器錯誤） | | | vLastProcessedTimestamp |
| B | tsmc_CD Landing Summary - WIP | 404（非公開／已移除） | | |  |
| B | tsmc_CD Landing Summary MG | 404（非公開／已移除） | | |  |
| B | tsmc_CD Landing Summary-Sajal | 404（非公開／已移除） | | |  |
| B | tsmc_CMD_Irene | 可讀 | 14 | 6,275 |  |
| B | tsmc_CMD_Irene_Modify | 404（非公開／已移除） | | |  |
| B | tsmc_CMD_Irene_New_CASD/JD/RHJD Current | 可讀 | 14 | 6,280 |  |
| B | tsmc_JD Changelog | 可讀 | 1 | 0 |  |
| B | tsmc_Non-C651 Calculator and Converter | 可讀 | 112 | 103,254 | DemandCategory |
| B | tsmc_Non-C651 Calculator and Converter - WIP | 404（非公開／已移除） | | |  |
| B | tsmc_Non-C651 Calculator and Converter 14-08-2026 | 壞掉的工作表「MOD:Wafer Qty」，整本開不了 | | |  |
| B | tsmc_Non-C651 Calculator and Converter command names | 404（非公開／已移除） | | |  |
| B | tsmc_Non-C651 Calculator and Converter-Ref | 404（非公開／已移除） | | |  |
| B | tsmc_Non-C651 Calculator and Converter_test | 404（非公開／已移除） | | |  |
| B | tsmc_Non-C651 Calculator and Converter_test0809 | 404（非公開／已移除） | | |  |
| B | tsmc_Partial CD Load Cleanup | 可讀 | 4 | 30 |  |
| B | tsmc_VoV Comparison (Bucket) | 404（非公開／已移除） | | |  |
| B | tsmc_VoV Comparison 0803 Updated | 404（非公開／已移除） | | |  |
| B | WH Check Abdul's_CD Landing Summary | 404（非公開／已移除） | | |  |
| B | WH CMD Create RHJD from JD | 404（非公開／已移除） | | |  |
| B | WH_ CMD Create RHJD from JD | 404（非公開／已移除） | | |  |
| B | WH_ Demand Management - Non-C651 Standard Bucketing | 404（非公開／已移除） | | |  |
| B | WH_tsmc_CD Landing Summary | 可讀 | 3 | 0 |  |
| C | Backend Calculation | 可讀 | 1 | 0 |  |
| C | Converter Wafer To Die | 開啟失敗 | | |  |
| C | Converter Wafer To Die 2 | 404（非公開／已移除） | | |  |
| C | Converter Wafer To Die 3 | 404（非公開／已移除） | | |  |
| C | tsmc_CMD W2D Convertor JW Final | 404（非公開／已移除） | | |  |
| C | tsmc_CMD W2D Convertor Temp | 可讀 | 4 | 1,845 |  |
| C | tsmc_CMD W2D Convertor Temp Ref820 | 404（非公開／已移除） | | |  |
| C | tsmc_CPN-JDP to TM6 Mapping_FR4-2 | 可讀 | 1 | 0 |  |
| C | tsmc_Non-C651 Wafer to Die Converter | 404（非公開／已移除） | | |  |
| C | tsmc_Wafer to Die Converter | 404（非公開／已移除） | | |  |
| C | Wafer to Die Converter | 可讀 | 14 | 18,856 |  |
| D | 20 Planning Factor - Yield | 404（非公開／已移除） | | |  |
| D | 20 Simulation - Yield | 可讀 | 2 | 1,274 |  |
| D | 20 Yield Report - Nakayama | 404（非公開／已移除） | | |  |
| D | 20 Yield Simulation - Nakayama | 404（非公開／已移除） | | |  |
| D | 20 Yield Simulation_Melody | 404（非公開／已移除） | | |  |
| D | 90 CMD Yield Simulation | 可讀 | 10 | 112,586 |  |
| D | 90 CMD Yield Simulation - IJH | 404（非公開／已移除） | | |  |
| D | Planning Parameters- Yield COC | 404（非公開／已移除） | | |  |
| D | tsmc_CT Yield Validation | 壞掉的工作表「Indented BOM」，整本開不了 | | | LastEffectiveDate |
| D | tsmc_Yield Comparision and Update | 404（非公開／已移除） | | |  |
| D | tsmc_Yield Management_Sajal_Command_7_Split | 404（非公開／已移除） | | |  |
| D | tsmc_Yield Simulation | 可讀 | 2 | 1,274 |  |
| D | tsmc_Yield Simulation - Allow Insert New Bucket - for Irene | 404（非公開／已移除） | | |  |
| D | tsmc_Yield Simulation and Input Table Adjustment | 壞掉的工作表「Compounded Time Phased Yield」，整本開不了 | | |  |
| D | Working WB Update Yield | 404（非公開／已移除） | | |  |
| D | Yield Comparision and Update | 404（非公開／已移除） | | |  |
| E | ! TSMC Shift Month Demo | 開啟失敗 | | | LastEffectiveDate |
| E | 20 CMD Update Shift Month DTS | 404（非公開／已移除） | | |  |
| E | 20 Shift Month Upload | 可讀 | 2 | 54 |  |
| E | 90 CMD Shift Month | 404（非公開／已移除） | | |  |
| E | 90 Lead Time Management | 404（非公開／已移除） | | |  |
| E | 90 Lead Time Management_C651 | 404（非公開／已移除） | | |  |
| E | Lead Time Demo | 404（非公開／已移除） | | |  |
| E | Lead Time Trending | HTTP 500（伺服器錯誤） | | | HorizonStart |
| E | tsmc_CMD Update Shift Month DTS | 可讀 | 7 | 495 |  |
| E | tsmc_CMD Update Shift Month DTS JW | 404（非公開／已移除） | | |  |
| E | tsmc_CMD Update Shift Month DTS_Hold | 404（非公開／已移除） | | |  |
| E | tsmc_Cycle Time Validation | 可讀 | 2 | 915,066 |  |
| E | tsmc_Lead Time Management | 可讀 | 4 | 22,632 |  |
| E | tsmc_Lead Time Management_Irene | 404（非公開／已移除） | | |  |
| E | tsmc_Shift Month Simulator | 可讀 | 2 | 54 |  |
| E | tsmc_Shift Month Simulator - Data Check | 可讀 | 12 | 55,746 |  |
| E | tsmc_Shift Month Simulator Jerome Edit | 可讀 | 2 | 36 |  |
| E | tsmc_Shift Month Simulator-726 Revise | 404（非公開／已移除） | | |  |
| E | tsmc_Shift Month Simulator-Release 8/9替換 | 404（非公開／已移除） | | |  |
| E | tsmc_Shift Month Simulator-Test TM6 | 404（非公開／已移除） | | |  |
| E | tsmc_Shift Month Simulator_Kevin | 404（非公開／已移除） | | |  |
| E | tsmc_Shift month Upload | 可讀 | 3 | 110,832 |  |
| E | tsmc_Shift Month Validation | 可讀 | 7 | 16,173 |  |
| E | tsmc_Shift Month Validation v0727 | 可讀 | 9 | 480 |  |
| E | tsmc_Shift Month Validation v804 for Enhancement | 可讀 | 11 | 516 |  |
| F | tsmc_CMD_RW Split | 可讀 | 21 | 348 | vTM6 |
| F | tsmc_Split RW | 可讀 | 6 | 262 |  |
| F | tsmc_Split RW JW 707 | 404（非公開／已移除） | | |  |
| F | tsmc_Split RW_JW 708 | 可讀 | 7 | 217 |  |
| G | 20 Balance Check - Component constraint On/Off | 404（非公開／已移除） | | |  |
| G | 20 Balance Check - Scenario Comparison | 開啟失敗 | | | SupplyDemandSortDate, ChekcBookedvsCASD, ShowEarlyQuantity, ShowEarlyQuantity_M, ShowOnTimeQuantity, ShowOnTimeQuantity_M, ShowlateQuantity, ShowlateQuantity_M, ShowOsOut, ShowYieldAndGDPW, ShowAvailableDate, ShowAvailableDate_M |
| G | 20 Balance Check - Show & Compare Turn On/Off - Nakayama | 404（非公開／已移除） | | |  |
| G | 20 Balance Check - Turn On Off | 可讀 | 1 | 1 |  |
| G | 80 Nested Automation Chains | 開啟失敗 | | | EnabledACOnly |
| G | 90 CMD Demand and Supply Simulted Delta Qty Conversion | 404（非公開／已移除） | | |  |
| G | 90 CMD Part Availability Rule Turn on/off | 404（非公開／已移除） | | |  |
| G | 90 Scenario Automation Tasks | 開啟失敗 | | | TaskGroup, TaskSequence |
| G | Converting PlannedOrder To SR for (<AS 料號>) | 可讀 | 9 | 23 |  |
| G | Temp_SimulationCommand | 404（非公開／已移除） | | |  |
| G | test_MultiScenario Delta | 404（非公開／已移除） | | |  |
| G | tsmc_Balance Check - Show & Compare On/Off | 可讀 | 1 | 21 |  |
| G | tsmc_Balance Check - Turn On Off | 可讀 | 1 | 1 |  |
| G | tsmc_BUOD_Simulation | 壞掉的工作表「Simulate End Demand」，整本開不了 | | |  |
| G | tsmc_BUOD_Simulation-Ref 809 | 404（非公開／已移除） | | |  |
| G | tsmc_CMD_Backward /Forward Simulation Turn on/off | 可讀 | 1 | 0 | Functionality, TM6 |
| G | tsmc_CMD_Simulate End Demand and Supply with Delta | 404（非公開／已移除） | | |  |
| G | tsmc_CMD_Simulate End Demand and Supply with Delta---Simulation | 404（非公開／已移除） | | |  |
| G | TSMC_Forward Planning Simulation | 404（非公開／已移除） | | |  |
| H | ! TC Data Validation - Input Tables | 404（非公開／已移除） | | |  |
| H | ! TC Data Validation - Input Tables v1.7 jh | 404（非公開／已移除） | | |  |
| H | ! TC Data Validation - Input Tables v1.8 | 404（非公開／已移除） | | |  |
| H | !TSMC JDP Non-C Validation v0 | HTTP 500（伺服器錯誤） | | |  |
| H | !TSMC JDP Validation v429 | HTTP 500（伺服器錯誤） | | |  |
| H | !TSMC SNP JDP Validation v428 V1 | HTTP 500（伺服器錯誤） | | |  |
| H | !TSMC SNP JDP Validation v617 | 開啟失敗 | | |  |
| H | !TSMC SNP to CASDP C651 Validation v0505 | HTTP 500（伺服器錯誤） | | |  |
| H | !TSMC SNP to CASDP Non-C Validation v0505 | HTTP 500（伺服器錯誤） | | |  |
| H | !TSMC SNP to JDP Non-C Validation v0505 | HTTP 500（伺服器錯誤） | | |  |
| H | !TSMC SNP to SOCP C651 Validation v0505 | HTTP 500（伺服器錯誤） | | |  |
| H | !TSMC TM32 SNP Validation | HTTP 500（伺服器錯誤） | | |  |
| H | !TSMC TM32 to SNP Validation_0421 | HTTP 500（伺服器錯誤） | | |  |
| H | 80 Data Validation - Input Tables | 開啟失敗 | | | ShowData, ProductFaimily |
| H | 80 Data Validation - Input Tables_suchen | 404（非公開／已移除） | | |  |
| H | 90 TSMC Input Table API Validation | 404（非公開／已移除） | | |  |
| H | Data Validation - Planned Orders | 開啟失敗 | | | ExcludeMatchingParts |
| H | S&OP Validation Manager (HT) | 可讀 | 4 | 588 | ControlSet, IndependentDemandStatus, OnHandType, ScheduledReceiptStatus |
| H | Temp_改SNP Lookup_!TSMC TM32 to SNP Validation_0421_Irene | HTTP 500（伺服器錯誤） | | |  |
| H | TSMC Data Validation | 404（非公開／已移除） | | |  |
| H | tsmc TM32 SNP Validation | HTTP 500（伺服器錯誤） | | |  |
| H | tsmc_BaseCASD Site Validation | 可讀 | 2 | 6,078 |  |
| H | tsmc_BUOD Balance Check Comparison | 壞掉的工作表「Summary (By Functionality)」，整本開不了 | | | SupplyDemandSortDate, ChekcBookedvsCASD, ShowEarlyQuantity, ShowEarlyQuantity_M, ShowOnTimeQuantity, ShowOnTimeQuantity_M, ShowlateQuantity, ShowlateQuantity_M, ShowOsOut, ShowYieldAndGDPW, ShowAvailableDate, ShowAvailableDate_M, CoverageCalendar |
| H | tsmc_C651 Shippment% and Daily Spreading Validation | 可讀 | 2 | 72 |  |
| H | tsmc_Compare Balance Check Result | 壞掉的工作表「02. Customized Compare (By End Part)」，整本開不了 | | | SupplyDemandSortDate, ChekcBookedvsCASD, ShowEarlyQuantity, ShowEarlyQuantity_M, ShowOnTimeQuantity, ShowOnTimeQuantity_M, ShowlateQuantity, ShowlateQuantity_M, ShowOsOut, ShowYieldAndGDPW, ShowAvailableDate, ShowAvailableDate_M |
| H | tsmc_ForecastDetail Validation | 可讀 | 10 | 36,287 |  |
| H | tsmc_ForecastDetail Validation_C651 | 可讀 | 3 | 0 |  |
| H | tsmc_Inventory and supply data validation | 可讀 | 3 | 5,306 | InvType, OrderType |
| H | tsmc_Option Ratio Validation | 可讀 | 3 | 2,064 |  |
| H | tsmc_PartSource Validation | HTTP 500（伺服器錯誤） | | | LastEffectiveDate |
| H | tsmc_SNP Aggregation Validation | HTTP 500（伺服器錯誤） | | |  |
| H | tsmc_SNP to CASDP C651 Validation | 可讀 | 10 | 992,950 |  |
| H | tsmc_SNP to CASDP Non-C Validation | 可讀 | 10 | 1,308,935 |  |
| H | tsmc_SNP to JDP Non-C Validation | 可讀 | 10 | 1,202,694 |  |
| H | tsmc_SNP to SOCP C651 Validation | 可讀 | 10 | 993,172 |  |
| H | tsmc_TM32 SNP Validation | HTTP 500（伺服器錯誤） | | |  |
| I | 20 C651 Planning Parameters Report | 404（非公開／已移除） | | |  |
| I | 80 Business Solution Resources | 開啟失敗 | | | Application, NoTags |
| I | 80 C651 Planning Parameters Alter | 404（非公開／已移除） | | |  |
| I | 80 Resources Management | 開啟失敗 | | | ResourceTag, IsShared |
| I | ADMIN Update MRP Date | 可讀 | 2 | 2 |  |
| I | Allocation of Supply | 可讀 | 7 | 4,247 |  |
| I | Alternate Part Tables | 404（非公開／已移除） | | |  |
| I | Demand Planning Parameters | 可讀 | 3 | 30,064 |  |
| I | Parameter Review (HT) | 開啟失敗 | | | PrimarySource |
| I | Planning Parameter Manager (HT) | 開啟失敗 | | | ShowCosts |
| I | Planning Parameters | 含小計的工作表，API 不支援 | | |  |
| I | Planning Parameters++ | 含小計的工作表，API 不支援 | | |  |
| I | tsmc_AM Planning Parameter | 404（非公開／已移除） | | |  |
| I | tsmc_Update Attributes | 404（非公開／已移除） | | |  |
| J | * Tool- Data Refresh CR Data Sheet | 404（非公開／已移除） | | |  |
| J | 20 AM Balance Check Report | 可讀 | 1 | 0 | SupplyDemandSortDate, ShowGDPW, ShowYield |
| J | 20 Analysis - Supply Gap/Excess | 404（非公開／已移除） | | |  |
| J | 20 Balance Check Report - Demand & Supply On/Off Items | 404（非公開／已移除） | | |  |
| J | 20 Balance Check Report- BUOD | 開啟失敗 | | | SupplyDemandSortDate, TM6EndPart, ShowBooked_CASD, ShowEarlyQuantity, ShowEarlyQuantity_M, ShowOnTimeQuantity, ShowOnTimeQuantity_M, ShowlateQuantity, ShowlateQuantity_M, ShowOsOut, ShowYieldAndGDPW, ShowAvailableDate, ShowAvailableDate_M, CoverageCalendar, Functionality, TM6 |
| J | 20 Balance Check Report- BUOD Ref902 | 404（非公開／已移除） | | |  |
| J | 20 Balance Check Report-AM/RSO (Integration) | 可讀 | 1 | 0 | SupplyDemandSortDate, ShowGDPW, ShowYield, ShowEarlyQuantity, ShowEarlyQuantity_M, ShowlateQuantity, ShowOnTimeQuantity_M, ShowlateQuantity_M, ShowAvailableDate, ShowAvailableDate_M |
| J | 20 Balance Check Report-RSO/AM | 可讀 | 1 | 0 | SupplyDemandSortDate, ShowGDPW, ShowYield |
| J | 20 BOM Analysis | 404（非公開／已移除） | | |  |
| J | 20 BUOD Stagger 906 | 404（非公開／已移除） | | |  |
| J | 20 C651 PC Planning Sheet | 404（非公開／已移除） | | |  |
| J | 20 C651 SPLD V2V | 404（非公開／已移除） | | |  |
| J | 20 CASDP Attributes Matrix | 404（非公開／已移除） | | |  |
| J | 20 CASDP Attributes Matrix - Nakayama | 404（非公開／已移除） | | |  |
| J | 20 Forecast Consumption Analysis | 404（非公開／已移除） | | |  |
| J | 20 Part Properties | 404（非公開／已移除） | | |  |
| J | 20 Pegging Report – Supply/Demand | 404（非公開／已移除） | | |  |
| J | 20 Probe Card Monitoring | 404（非公開／已移除） | | |  |
| J | 20 Probe Card Monitoring - Avg Proto | 404（非公開／已移除） | | |  |
| J | 20 Probe Card Monitoring .. Before using SharedGrp | 404（非公開／已移除） | | |  |
| J | 20 SOCP Bin Planning | 404（非公開／已移除） | | |  |
| J | 20 SOCP Bin Planning - firm monthly | 404（非公開／已移除） | | |  |
| J | 20 SOCP Bin Planning - firm weekly | 404（非公開／已移除） | | |  |
| J | 20 Supply Order Analysis | 404（非公開／已移除） | | |  |
| J | 80 Initial Data | 404（非公開／已移除） | | |  |
| J | 80 Input Table | 404（非公開／已移除） | | |  |
| J | 90 Archive BASECASD | 404（非公開／已移除） | | |  |
| J | 90 CDFailAlertLog | 404（非公開／已移除） | | |  |
| J | 90 CMD Mid Component Supply Qty Split | 404（非公開／已移除） | | |  |
| J | 90 Historical Scenarios | 404（非公開／已移除） | | |  |
| J | 90 PartSource Priority | 404（非公開／已移除） | | |  |
| J | @POC Import Tables | 404（非公開／已移除） | | |  |
| J | @ReportNettingCTPConstraintInformation | 可讀 | 10 | 58 |  |
| J | _SCV Import | 404（非公開／已移除） | | |  |
| J | ATP Generation & Consumption Analysis | 404（非公開／已移除） | | |  |
| J | Baseline and Actual Project Comparison | 需要別的 Filter | | |  |
| J | Buyer Commit to ERP | 可讀 | 1 | 1 |  |
| J | Cleanse Historical Data | 404（非公開／已移除） | | |  |
| J | Converter | 404（非公開／已移除） | | |  |
| J | Create Sample Data | 404（非公開／已移除） | | |  |
| J | Data Import and Update Log-Debug | 404（非公開／已移除） | | |  |
| J | ForecastDetailsLoad | 404（非公開／已移除） | | |  |
| J | Melody_WB_Data Import and Checking | 404（非公開／已移除） | | |  |
| J | MRPDate Update | 404（非公開／已移除） | | |  |
| J | S&OP Data Cleansing | 開啟失敗 | | | PartLevel, ActualCategory, ForecastPeriod |
| J | Scania Constraint Data Upload | 404（非公開／已移除） | | |  |
| J | ScenarioAutomationTask | 404（非公開／已移除） | | |  |
| J | Supplier Collaboration Order Cleanup | 可讀 | 2 | 0 |  |
| J | test_IreneCreateWB-02 | 404（非公開／已移除） | | |  |
| J | Tool- Data Refresh CR Data Sheet | 404（非公開／已移除） | | |  |
| J | tsmc_BUOD Balance Check Report | 壞掉的工作表「Summary (By Functionality)」，整本開不了 | | | SupplyDemandSortDate, ShowYieldAndGDPW, ShowEarlyQuantity, ShowEarlyQuantity_M, ShowOnTimeQuantity, ShowOnTimeQuantity_M, ShowlateQuantity, ShowlateQuantity_M, ShowOsOut, ShowAvailableDate, ShowAvailableDate_M, CoverageCalendar |
| J | tsmc_BUOD Balance Check Report Ref Victor | 404（非公開／已移除） | | |  |
| J | tsmc_BUOD Balance Check Report-Ref 820 | 404（非公開／已移除） | | |  |
| J | tsmc_BUOD Balance Check Report_WH | 404（非公開／已移除） | | |  |
| J | tsmc_Planning Sheet (Balance Check) | HTTP 500（伺服器錯誤） | | | DisplayBy, CoverageCalendar |
