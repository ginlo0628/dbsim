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
}

# Seeds for registered real data sets (order ids, part ids) live outside the
# repository: data/scenario_seeds_local.py (git-ignored) defines SEEDS the same
# way and is merged here when present.
try:
    from data.scenario_seeds_local import SEEDS as _LOCAL_SEEDS
    SEEDS.update(_LOCAL_SEEDS)
except ImportError:
    pass
