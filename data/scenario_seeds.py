"""Section 70.6: the what-if scenarios a data set ships with.

SEEDS[preset] = [(name, description, [(table, key, col, value), ...]), ...]

app.load_dataset() recreates these on the base whenever a NEW generation of the
preset is opened (first load, admin switch between data sets); a restart of the
same preset replays the generation's events instead, so nothing is duplicated.
Every change goes through the live cell path (_replay_change) and is logged as
a scenario event, exactly as if a user had typed it. Keys may be business keys
(section 70.8): "SR:<Id>" a ScheduledReceipt, "D:<Id>" an IndependentDemand,
"PS:<PartName>@<Site>[:<Type>]" a PartSource; the row ids are assigned at import.

The three simulation worlds (section 70) and the what-ifs on the real sample0723
rows (section 70.8: capacity, lead time, yield, demand) live here;
tools/sim_scenarios.py imports this table.
"""

SEEDS = {
    "sim_share_component": [
        ("S1-a 公平分攤（FairShare）",
         "基板參加分配（PartType Buy.SupplyShareRule ＝ Use）；兩個優先序同級、AllocationType ＝ FairShare：桶內供給依需求比例分給 A／B，不夠的記為未滿足。",
         [("PartType", "Buy", "supply_share_rule", "Use"),
          ("OrderPriority", "P1", "allocation_type", "FairShare"),
          ("OrderPriority", "P2", "allocation_type", "FairShare")]),
        ("S1-b 依優先序（B 先吃）",
         "基板參加分配；P1（CUST-B）PlanningPriority 1、P2（CUST-A）2：同桶先把 B 餵飽，剩的給 A。",
         [("PartType", "Buy", "supply_share_rule", "Use"),
          ("OrderPriority", "P1", "planning_priority", 1),
          ("OrderPriority", "P2", "planning_priority", 2)]),
        ("S1-c 客戶配額（Reserve）",
         "基板參加分配並套配額（PartType Buy.AllotmentRule ＝ Reserve）：Allotment 每月先保留 100 片給 CUST-A，其餘 A／B 公平分。",
         [("PartType", "Buy", "supply_share_rule", "Use"),
          ("PartType", "Buy", "allotment_rule", "Reserve"),
          ("OrderPriority", "P1", "allocation_type", "FairShare"),
          ("OrderPriority", "P2", "allocation_type", "FairShare")]),
    ],
    "sim_share_resource": [
        ("S2-a 受限規劃（Constrained）",
         "KeyTool 型別 LoadOnly → Constrained：八月超載的週把最不急（P3，再 P2）的計畫單推到第一個有餘量的週（九月）。",
         [("ConstraintType", "KeyTool", "processing_rule", "Constrained")]),
        ("S2-b 受限 ＋ 加班（60 → 70 h/日）",
         "受限規劃下把 CP-TESTER-01 每日可用機時 60 → 70（490 h/週）：八月負載 460 h 放得下，不再順延。",
         [("ConstraintType", "KeyTool", "processing_rule", "Constrained"),
          ("ConstraintAvailable", "CAV00001", "Rate", 70)]),
        ("S2-c 受限 ＋ C 改最急",
         "受限規劃下把 P3（CUST-C）PlanningPriority 3 → 0：換成 A（P1）的計畫單被推遲，誰等由優先序決定。",
         [("ConstraintType", "KeyTool", "processing_rule", "Constrained"),
          ("OrderPriority", "P3", "planning_priority", 0)]),
    ],
    "sim_wip_leadtime": [
        ("S3-a 依急件等級算 cycle time",
         "WIP 型別 LeadTimeRule ＝ Override；SupplyStatus Hot 前置倍數 0.7、SuperHot 0.5：到貨日改算 StartDate ＋ 10 × 倍數（7／5 天）。",
         [("SupplyType", "WIP", "lead_time_rule", "Override"),
          ("SupplyStatus", "Hot", "lead_time_factor", 0.7),
          ("SupplyStatus", "SuperHot", "lead_time_factor", 0.5)]),
        ("S3-b 再把 L06 升級為 hot",
         "在 S3-a 之上把 WIP-L06（一般，7/22 開工）改 Hot：7/29 到貨，補 7/31 那張單的缺口。",
         [("SupplyType", "WIP", "lead_time_rule", "Override"),
          ("SupplyStatus", "Hot", "lead_time_factor", 0.7),
          ("SupplyStatus", "SuperHot", "lead_time_factor", 0.5),
          ("ScheduledReceipt", "SR:WIP-L06", "Status", "Hot")]),
    ],
    "sample0723": [
        ("產能 what-if：CoW 貼合機降載 → 受限規劃",
         "示範以 TM32 ＋ BOP 段節點維護 key tool 產能：CoW／RW 段批量上限 5 片（OrderPolicy Lot5 → Use），CoW-Bonder-01 每日可用機時 20 → 8，ConstraintType LoadOnly → Constrained，計畫單依產能順延（ConstraintDeferral 9 筆，遲交 12 → 21）。",
         [("OrderPolicy", "Lot5", "maximum_usage", "Use"),
          ("ConstraintAvailable", "CAV:CoW-Bonder-01:2026-01-01", "Rate", 8.0),
          ("ConstraintType", "LoadOnly", "processing_rule", "Constrained")]),
        ("產能 what-if：CoW 受限 ＋ 加班（8 → 12 機時／日）",
         "同樣受限規劃，但 CoW-Bonder-01 每日可用機時 8 → 12（週 84 機時）：11 月高峰週 70.5 機時放得下，9 筆順延歸零、遲交回到基準的 12 張。拿它跟上一個情境比，就是「加班值不值得」。",
         [("OrderPolicy", "Lot5", "maximum_usage", "Use"),
          ("ConstraintAvailable", "CAV:CoW-Bonder-01:2026-01-01", "Rate", 12.0),
          ("ConstraintType", "LoadOnly", "processing_rule", "Constrained")]),
        ("前置 what-if：TMTH31-AS-00558 封測前置 0 → 14 天",
         "基準的 PartSource 沒有前置（FixedLeadTime 0），所以什麼都不會遲。把量最大的成品 TMTH31-AS-00558 在三個封測廠（AP5_AS／ASE_AS／SPIL_AS）的 Make 來源前置改 14 天：7/28 到期的 51,662 顆得在 7/23 以前開工，遲 9 天；遲交訂單 12 → 18、遲交節點 1 → 4。",
         [("PartSource", "PS:TMTH31-AS-00558@AP5_AS:Make", "FixedLeadTime", 14),
          ("PartSource", "PS:TMTH31-AS-00558@ASE_AS:Make", "FixedLeadTime", 14),
          ("PartSource", "PS:TMTH31-AS-00558@SPIL_AS:Make", "FixedLeadTime", 14)]),
        ("良率 what-if：TMTH31-BP-RW/RDL-00002 重佈線段良率 1.0 → 0.9",
         "RW/RDL 段良率降一成：下游需求不變，往上游（CoW、wafer）的計畫單量全部放大 1／0.9。沒有前置所以 KPI 不動，差異要在「情境比對」的計畫單分頁看（200＋ 張計畫單量不同）。",
         [("PartSource", "PS:TMTH31-BP-RW/RDL-00002@DummyMFG:Make", "Yield", 0.9)]),
        ("需求 what-if：TMTH31-AS-00558 7/28 最大四張 booking ＋20%",
         "7/28 到期、量最大的四張 booking（各 208 顆）上修到 250：整條鏈 114 張計畫單跟著改，遲交不變（沒有前置就不會遲）。",
         [("IndependentDemand", "D:Booking-SO-BE_U33726061990_1186_TMTH31F-589L8D3FNAAL", "Quantity", 250),
          ("IndependentDemand", "D:Booking-SO-BE_U33726061990_1485_TMTH31F-589L5D3FNAAL", "Quantity", 250),
          ("IndependentDemand", "D:Booking-SO-BE_U33726061990_1528_TMTH31F-589L8D3FNAAL", "Quantity", 250),
          ("IndependentDemand", "D:Booking-SO-BE_U33726061990_1530_TMTH31F-589L8D3FNAAL", "Quantity", 250)]),
    ],
}
