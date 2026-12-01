"""The knob registry (CONTRACTS.md section 61.3): every engine switch as data.

A *knob* is one value that changes how the engine plans: a control-table
column (PartType.processing_rule), an input column the engine reads as a
parameter (PartSource.FixedLeadTime) or a global setting. Registering them
here, rather than scattering reads through the code, buys three things:

  * the control tables, their enums, their governing columns and their seed
    defaults are GENERATED from this file (data/registry.py reads it), so a
    new switch is one record, not five edits;
  * ``engine.policy.resolve`` looks a knob up by name with one fixed order of
    precedence, so every pass reads settings the same way;
  * the Algorithms page and ``GET /api/knobs`` list what exists, what is
    implemented and what is only planned, per family and wave.

``status`` is honest: ``implemented`` knobs provably change a plan when
flipped (tests/test_knobs.py checks it), ``planned`` knobs have their table
and column but the engine does not read them yet, ``partial`` is in between.
``maestro`` is the vendor mechanism name the knob corresponds to, or None
when the knob is ours alone. Descriptions are our own words; no vendor text
lives in this repository.

This module has no imports from the rest of the project: data/registry.py,
engine/policy.py and core/scenario.py all import it.
"""
from dataclasses import dataclass

FAMILY_IDS = ("lead_time", "netting", "order_policy", "safety_stock", "sourcing",
              "mps_consumption", "scheduling", "promising", "pegging", "priority_allocation",
              "capacity", "substitution", "coproducts", "expiry", "effectivity", "pooling",
              "attributes", "mls", "forecasting", "optimization", "global")

FAMILIES = [
    {"id": "lead_time", "en": "Lead time", "zh": "前置時間"},
    {"id": "netting", "en": "Netting", "zh": "淨算"},
    {"id": "order_policy", "en": "Order policy", "zh": "訂單政策"},
    {"id": "safety_stock", "en": "Safety stock", "zh": "安全庫存"},
    {"id": "sourcing", "en": "Sourcing", "zh": "來源"},
    {"id": "mps_consumption", "en": "Forecast consumption", "zh": "預測沖銷"},
    {"id": "scheduling", "en": "Scheduling", "zh": "排程"},
    {"id": "promising", "en": "Promising", "zh": "接單承諾"},
    {"id": "pegging", "en": "Pegging", "zh": "釘對"},
    {"id": "priority_allocation", "en": "Priority and allocation", "zh": "優先序與分配"},
    {"id": "capacity", "en": "Capacity", "zh": "產能"},
    {"id": "substitution", "en": "Substitution", "zh": "替代料"},
    {"id": "coproducts", "en": "Co-products", "zh": "聯產品"},
    {"id": "expiry", "en": "Expiry", "zh": "效期"},
    {"id": "effectivity", "en": "Effectivity", "zh": "生效日期"},
    {"id": "pooling", "en": "Inventory pooling", "zh": "庫存池"},
    {"id": "attributes", "en": "Attribute-based planning", "zh": "屬性規劃"},
    {"id": "mls", "en": "Multi-level search", "zh": "多層搜尋"},
    {"id": "forecasting", "en": "Forecasting and conversion", "zh": "預測與需求轉換"},
    {"id": "optimization", "en": "Optimization", "zh": "最佳化"},
    {"id": "global", "en": "Global settings", "zh": "全域設定"},
]
assert tuple(f["id"] for f in FAMILIES) == FAMILY_IDS

SCOPES = ("global", "part", "partsource", "order", "bom", "group", "customer", "site")
KINDS = ("enum", "yn", "int", "number", "text", "list", "date")
# "load": read once when a data set is loaded (section 69: SiteMap / BopPolicy
# decide where the nodes land and how far the segments split), not by a pass
READ_BY = ("prepare", "shape", "net", "explode", "global", "promise", "conversion", "balance", "load")
STATUSES = ("implemented", "partial", "planned")
WAVES = (0, 1, 2, 3, 4)     # 4 = section 74 (attributes) and section 75 (MLS phase 2)


@dataclass(frozen=True)
class ControlTable:
    """One control table: what it governs and how it is labelled."""
    name: str
    governs: tuple               # ((input table, column), ...) whose distinct values seed rows
    single: bool                 # one row, id == value == "default"
    en: str
    zh: str
    desc_en: str
    desc_zh: str
    description_first: bool = False   # ProductGroup keeps description right after value


CONTROL_TABLES = {t.name: t for t in (
    ControlTable("PartType", (("Part", "Type"),), False,
                 "Part Types", "料號型別",
                 "How a class of parts is processed: scheduling rule, explode or not, "
                 "safety stock or not",
                 "這類料怎麼被處理：排程規則、要不要展開、吃不吃安全庫存"),
    ControlTable("DemandType", (("IndependentDemand", "OrderType"), ("ForecastDetail", "DemandType")),
                 False, "Demand Types", "需求型別",
                 "Whether a demand class counts as a real order, i.e. consumes the CASD ceiling",
                 "這類需求算不算實單，也就是要不要吃掉 CASD 天花板"),
    ControlTable("BOMType", (("BillOfMaterial", "Type"),), False,
                 "BOM Types", "BOM 型別",
                 "Whether a BOM class applies the option_ratio split",
                 "這類用料結構要不要套 option_ratio 配比"),
    ControlTable("ForecastCategory", (("ForecastDetail", "Category"),), False,
                 "Forecast Categories", "預測類別",
                 "What the engine does with each ForecastDetail.Category: demand, ceiling or ignore",
                 "每個 ForecastDetail.Category 在引擎裡的角色：需求、天花板或忽略"),
    ControlTable("ConversionPolicy", (), True,
                 "Conversion Policy", "轉換政策",
                 "Rules of Demand Conversion: rounding, yield, GDPW field, split, publish "
                 "category and site",
                 "Demand Conversion 的規則：取整、良率、GDPW 欄位、拆分、發布類別與站點"),
    ControlTable("ProductGroup", (("Part", "ProductGroup1"),), False,
                 "Product Groups", "產品群組",
                 "Balance-check profile per product group: which demand / supply elements "
                 "count, which FE type is used, whether planned receipts count",
                 "每個產品群組的 balance check 口徑：哪些需求／供給元素要算、FE 擇一、計畫收料是否計入",
                 description_first=True),
    # ---- v14 (section 61.3) built, seeded and shown these six; v15 (section
    #      62) reads their wave-1 columns in the node passes
    ControlTable("OrderPolicy", (("PartSource", "OrderPolicy"),), False,
                 "Order Policies", "訂單政策",
                 "Lot sizing and order generation rules per PartSource.OrderPolicy",
                 "每個 PartSource.OrderPolicy 的批量與開單規則"),
    ControlTable("SupplyType", (("ScheduledReceipt", "Type"),), False,
                 "Supply Types", "供給型別",
                 "How each ScheduledReceipt.Type takes part in netting and capacity",
                 "每種 ScheduledReceipt.Type 如何參與淨算與產能"),
    ControlTable("SupplyStatus", (("ScheduledReceipt", "Status"),), False,
                 "Supply Statuses", "供給狀態",
                 "What the plan may do with receipts in each ScheduledReceipt.Status",
                 "計畫對各 ScheduledReceipt.Status 的在途單能做什麼"),
    ControlTable("SafetyStockPolicy", (("Part", "SafetyStockPolicy"),), False,
                 "Safety Stock Policies", "安全庫存政策",
                 "How safety stock is derived and enforced per Part.SafetyStockPolicy",
                 "每個 Part.SafetyStockPolicy 的安全庫存推算與要求方式"),
    ControlTable("OrderPriority", (("IndependentDemand", "OrderPriority"),), False,
                 "Order Priorities", "訂單優先序",
                 "Planning rank and allocation rules per IndependentDemand.OrderPriority",
                 "每個 IndependentDemand.OrderPriority 的規劃順位與分配規則"),
    ControlTable("GlobalSetting", (), True,
                 "Global Settings", "全域設定",
                 "Engine-wide switches (single row)",
                 "整個引擎共用的開關（單列）"),
    # ---- v16 (section 63): capacity and substitution types
    ControlTable("ConstraintType", (("Constraint", "Type"),), False,
                 "Constraint Types", "限制型別",
                 "How constraints of each Constraint.Type take part in planning: ignored, "
                 "load only, or constrained (planned orders deferred to free buckets)",
                 "每種 Constraint.Type 如何參與規劃：不看、只算負載，或受限（計畫單推到有餘量的桶）"),
    ControlTable("AlternatePartType", (("AlternatePart", "Type"),), False,
                 "Alternate Part Types", "替代料型別",
                 "Whether alternate-part pairs of each AlternatePart.Type may cover a shortage "
                 "one way (Substitute) or both ways (Interchangeable)",
                 "每種 AlternatePart.Type 的替代配對可否補缺口：單向（Substitute）或雙向（Interchangeable）"),
    ControlTable("SubstituteGroupType", (("SubstituteGroup", "Type"),), False,
                 "Substitute Group Types", "替代群組型別",
                 "How BOM rows of one SubstituteGroup share the dependent demand: ignored, by "
                 "Target % (OptionRatio) or the lowest sequence with the rest as substitutes",
                 "同一 SubstituteGroup 的 BOM 列如何分相依需求：不看、依 Target%（OptionRatio），或最小順序者全拿、其餘為替代"),
    # ---- v17 (section 64.5): the multi-level search rule a Part names
    ControlTable("MultiLevelSearchRule", (("Part", "MultiLevelSearchRule"),), False,
                 "Multi-Level Search Rules", "多層搜尋規則",
                 "Whether late top-level demands of parts naming this rule are searched for a better "
                 "release, substitute or source, and how late orders are dated",
                 "指名此規則的料件遲交頂層需求是否搜尋更好的下料日、替代料或來源，以及遲交單怎麼定日期"),
    # ---- section 74: attribute-based planning -- what an AttributeMap rule is used for
    ControlTable("AttributeMapType", (("AttributeMap", "Type"),), False,
                 "Attribute Map Types", "屬性規則型別",
                 "Whether AttributeMap rules of each Type restrict supply allotment, forecast "
                 "consumption, or both",
                 "每種 AttributeMap.Type 的規則用在供給分配、預測沖銷或兩者"),
    # ---- v19 (section 69): TM32 x BOP
    ControlTable("BopPolicy", (("BopRule", "id"),), False,
                 "BOP Policies", "BOP 政策",
                 "Per BOP rule: how many segment levels the stage is split into, and which "
                 "alternative route is taken (default route or a ratio split)",
                 "每條 BOP 規則：段節點拆到第幾層、替代途程走預設的一條還是比例分攤"),
    ControlTable("SiteMap", (("BopSegment", "SiteType"),), False,
                 "Site Map", "站點型別對應",
                 "Which site a BOP site type (Inhouse / OSAT / All) places its stage nodes at",
                 "BOP 的站點型別（Inhouse／OSAT／All）落到哪個廠區"),
)}
CONTROL_TABLE_NAMES = tuple(CONTROL_TABLES)
SINGLE_ROW_ID = "default"


@dataclass(frozen=True)
class KnobSpec:
    name: str            # our key, "Table.PascalCase" (== the Maestro name where one exists)
    maestro: object      # vendor mechanism name, or None when the knob is ours alone
    family: str          # one of FAMILY_IDS
    scope: str           # one of SCOPES
    kind: str            # one of KINDS
    values: object       # enum/yn: tuple of allowed values; int: (min, max); else None
    default: object      # built-in default (== the v13 behaviour)
    table: str           # where the value lives
    column: str
    read_by: object      # pass that reads it (one of READ_BY), or None
    status: str          # implemented | partial | planned
    en: str
    zh: str
    wave: int
    defaults_by_value: object = None   # {governed value: default} for value-dependent fallbacks

    def default_for(self, governed=None):
        if self.defaults_by_value and governed in self.defaults_by_value:
            return self.defaults_by_value[governed]
        return self.default

    def allowed(self):
        """The list of allowed values for enum / yn knobs, else None."""
        if self.kind == "yn":
            return ["Y", "N"]
        if self.kind == "enum":
            return list(self.values or ())
        return None

    def to_dict(self):
        d = {"name": self.name, "maestro": self.maestro, "family": self.family,
             "scope": self.scope, "kind": self.kind, "values": None, "default": self.default,
             "table": self.table, "column": self.column, "read_by": self.read_by,
             "status": self.status, "en": self.en, "zh": self.zh, "wave": self.wave,
             "control": self.table in CONTROL_TABLES,
             "single": self.table in CONTROL_TABLES and CONTROL_TABLES[self.table].single}
        if self.kind in ("enum", "yn"):
            d["values"] = self.allowed()
        elif self.kind == "int" and self.values:
            d["values"] = [self.values[0], self.values[1]]
        if self.defaults_by_value:
            d["defaults_by_value"] = dict(self.defaults_by_value)
        return d


KNOBS = {}


def _k(name, maestro, family, scope, kind, values, default, table, column, read_by, status,
       wave, en, zh, defaults_by_value=None):
    assert name not in KNOBS, name
    assert family in FAMILY_IDS, (name, family)
    assert scope in SCOPES and kind in KINDS and status in STATUSES and wave in WAVES, name
    assert read_by is None or read_by in READ_BY, (name, read_by)
    spec = KnobSpec(name, maestro, family, scope, kind,
                    tuple(values) if isinstance(values, (list, tuple)) else values,
                    default, table, column, read_by, status, en, zh, wave, defaults_by_value)
    KNOBS[name] = spec
    return spec


I, P = "implemented", "planned"

# ============================================================================
# implemented (v13 behaviour; every default reproduces it)
# ============================================================================

# ---- lead_time
_k("PartSource.FixedLeadTime", "PartSource.FixedLeadTime", "lead_time", "partsource", "number",
   None, 0, "PartSource", "FixedLeadTime", "prepare", I, 1,
   "Days from release to receipt for orders from this source",
   "從下單到收料的固定前置天數")
_k("PartSource.DockToStockLeadTime", "PartSource.DockToStockLeadTime", "lead_time", "partsource",
   "number", None, 0, "PartSource", "DockToStockLeadTime", "prepare", I, 1,
   "Extra days from dock to usable stock, added to the fixed lead time",
   "進貨後到可用庫存的額外天數，加在固定前置之上")

# ---- netting
_k("PartType.ProcessingRule", "PartType.ProcessingRule", "netting", "part", "enum",
   ("MRP", "MPS", "MPSConfig", "Ignore"), "MRP", "PartType", "processing_rule", "net", I, 1,
   "How parts of this type are planned: MPS freezes planned orders inside the planning time "
   "fence (PartSource.PlanningTimeFence via OrderPolicy.PTFRule), Ignore raises none, "
   "MRP / MPSConfig plan freely",
   "此型別料件的規劃方式：MPS ＝ 計畫時柵內（PartSource.PlanningTimeFence，依 OrderPolicy.PTFRule）"
   "不開新單、缺口凍結到柵後；Ignore ＝ 不開計畫單；MRP／MPSConfig ＝ 照常")
_k("PartType.ExplodeRule", "PartType.DependentDemandUsage", "netting", "part", "enum",
   ("Always", "Never"), "Always", "PartType", "explode_rule", "explode", I, 1,
   "Whether planned orders of this type hand dependent demand to components and transfer sites",
   "此型別的計畫單是否往下展開相依需求（含轉撥來源）")
_k("BOMType.RatioRule", "BillOfMaterial.OptionRatio / Type.RatioRule / QuantityPer / Type.MPSConfigDemandSource",
   "netting", "bom", "enum",
   ("OptionRatio", "Full"), "Full", "BOMType", "ratio_rule", "explode", I, 1,
   "Whether BOM rows of this type divide the quantity by OptionRatio (a Planning BOM does by default)",
   "此型別的用料結構是否依 OptionRatio 配比展開（Planning 預設會）",
   defaults_by_value={"Planning": "OptionRatio"})
_k("PartSource.Yield", None, "netting", "partsource", "number", None, 1.0,
   "PartSource", "Yield", "explode", I, 1,
   "Fraction of good output; component demand is inflated by 1 / yield",
   "良品比例；子件需求以 1／良率 放大")
_k("BillOfMaterial.Scrap", "BOMType.ScrapRule / BillOfMaterial.Scrap", "netting", "bom", "number",
   None, 0.0, "BillOfMaterial", "Scrap", "explode", I, 1,
   "Component scrap fraction; component demand is multiplied by 1 + scrap",
   "子件損耗比例；子件需求乘上 1 + 損耗")
_k("GlobalSetting.MaxPlannedOrders", "Maximum planned orders", "netting", "global", "int",
   (0, 100000), 0, "GlobalSetting", "max_planned_orders", "net", I, 1,
   "Most planned orders the netting may raise per node; 0 = unlimited. Once the cap is hit the "
   "last order absorbs every later shortage (exception max_orders)",
   "每個節點最多開幾張計畫單；0 ＝ 不限。撞到上限後最後一張吞下之後的缺口（例外 max_orders）")
_k("ProductGroup.OrdersCount", None, "netting", "group", "yn", None, "Y",
   "ProductGroup", "orders_count", "shape", I, 1,
   "Real orders of the group count as demand; N drops them entirely",
   "此群組的實單計入需求；N ＝ 整個不算")
_k("ProductGroup.OnhandTypes", "OnHandType.ProcessingRule", "netting", "group", "list", None, "",
   "ProductGroup", "onhand_types", "prepare", I, 1,
   "When set, only OnHand rows of these types form the opening balance",
   "非空時只有這些型別的庫存列計入期初")
_k("ProductGroup.FeTypes", None, "netting", "group", "list", None, "",
   "ProductGroup", "fe_types", "shape", I, 1,
   "When set, FE* receipts count only if their type is listed (pick one FE version)",
   "非空時 FE 開頭的收料只算清單內的型別（擇一版本）")
_k("ProductGroup.SrIgnoreTypes", None, "netting", "group", "list", None, "",
   "ProductGroup", "sr_ignore_types", "shape", I, 1,
   "Scheduled receipts of these types never count (group-level override of SupplyType.ProcessingRule)",
   "這些型別的在途供給完全不算（群組層覆蓋 SupplyType.ProcessingRule）")

# ---- order_policy
_k("PartSource.MinimumQty", "PartSource.MinimumQty", "order_policy", "partsource", "number", None,
   0.0, "PartSource", "MinimumQty", "net", I, 1,
   "Smallest planned order quantity", "計畫單最小批量")
_k("PartSource.MultipleQty", "PartSource.MultipleQty", "order_policy", "partsource", "number",
   None, 0.0, "PartSource", "MultipleQty", "net", I, 1,
   "Planned orders are rounded up to a multiple of this", "計畫單數量向上取到此倍數")

# ---- safety_stock
_k("Part.SafetyStock", None, "safety_stock", "part", "number", None, 0.0,
   "Part", "SafetyStock", "prepare", I, 1,
   "Quantity the projected balance must stay above (SafetyStockQuantityRule = FixedQuantity); "
   "a shortfall raises a planned order",
   "預計結存必須維持的安全庫存量（SafetyStockQuantityRule ＝ FixedQuantity），低於就開計畫單")
_k("PartType.SafetyStockRule", "SafetyStockPolicy.SafetyStockRule", "safety_stock", "part", "enum",
   ("Always", "Ignore"), "Always", "PartType", "safety_stock_rule", "net", I, 1,
   "Whether parts of this type honour their safety stock (Ignore reads it as zero)",
   "此型別料件是否套用安全庫存（Ignore ＝ 視為 0）")

# ---- sourcing
_k("PartSource.Priority", "PartSource.Priority / PartSource.Target", "sourcing", "partsource", "int",
   (1, 99), 1, "PartSource", "Priority", "prepare", I, 1,
   "The lowest-priority source is the primary one: it sets lead time, yield and lot rules",
   "Priority 最小的來源為主來源，決定前置、良率與批量")
_k("PartSource.Type", None, "sourcing", "partsource", "enum",
   ("Make", "Buy", "Transfer"), "Buy", "PartSource", "Type", "explode", I, 1,
   "Transfer sources push planned quantities to the supplying site as demand",
   "Transfer 來源把計畫量推到供應站點成為需求")

# ---- mps_consumption
_k("DemandType.ConsumesCeiling", None, "mps_consumption", "order", "yn",
   None, "Y", "DemandType", "consumes_ceiling", "shape", I, 1,
   "Orders of this type (ProcessingRule = Regular) eat into the month's forecast ceiling",
   "此型別的訂單（ProcessingRule ＝ Regular 時）會沖銷當月預測天花板")
_k("ForecastCategory.Role", "HistoricalDemandCategoryType.ProcessingRule", "mps_consumption",
   "order", "enum", ("demand", "ceiling", "ignore"), "ceiling",
   "ForecastCategory", "role", "shape", I, 1,
   "What the engine does with forecast rows of this category: plan them as demand, "
   "use them as the monthly ceiling, or ignore them",
   "此類別的預測列如何處理：當需求規劃、當月天花板，或忽略")
_k("ForecastCategory.Consumes", None, "mps_consumption", "order", "yn", None, "N",
   "ForecastCategory", "consumes", "shape", I, 1,
   "Demand-role forecast rows of this category also eat into the ceiling",
   "此類別的需求型預測列也會沖銷天花板")
_k("BillOfMaterial.OptionRatio", "BillOfMaterial.OptionRatio", "mps_consumption", "bom", "number",
   None, 100.0, "BillOfMaterial", "OptionRatio", "explode", I, 1,
   "Share (percent) of the parent's planned quantity this Planning-BOM component receives",
   "Planning BOM 子件分得母件計畫量的百分比")
_k("ProductGroup.OrdersConsume", None, "mps_consumption", "group", "yn", None, "Y",
   "ProductGroup", "orders_consume", "shape", I, 1,
   "Real orders of the group consume the ceiling; N stacks them on top of it",
   "此群組的實單沖銷天花板；N ＝ 疊加在天花板之上")
_k("ProductGroup.ForecastCategories", None, "mps_consumption", "group", "list", None, "",
   "ProductGroup", "forecast_categories", "shape", I, 1,
   "When set, only these demand-role categories count as demand for the group",
   "非空時只有清單內的需求型類別計入此群組的需求")
_k("ProductGroup.CeilingCategories", None, "mps_consumption", "group", "list", None, "",
   "ProductGroup", "ceiling_categories", "shape", I, 1,
   "When set, only these ceiling-role categories form the group's ceiling",
   "非空時只有清單內的天花板類別構成此群組的天花板")

# ---- global (balance view)
_k("ProductGroup.WipTypes", None, "global", "group", "list", None, "WIP",
   "ProductGroup", "wip_types", "balance", I, 0,
   "Receipt types the Balance view buckets as WIP", "Balance 檢視分到 WIP 桶的收料型別")
_k("ProductGroup.PlannedCount", None, "global", "group", "yn", None, "Y",
   "ProductGroup", "planned_count", "balance", I, 0,
   "Balance supply includes MRP planned receipts; N shows actual supply only",
   "Balance 的供給是否含 MRP 計畫收料；N ＝ 只看實際供給")
_k("ProductGroup.HorizonMonths", None, "global", "group", "int", (1, 36), 12,
   "ProductGroup", "horizon_months", "balance", I, 0,
   "Default number of months the Balance view shows for the group",
   "此群組 Balance 預設顯示的月數")

# ---- forecasting (Demand Conversion)
_k("ConversionPolicy.Rounding", None, "forecasting", "global", "enum", ("Up", "Down", "Nearest"),
   "Up", "ConversionPolicy", "rounding", "conversion", I, 0,
   "How fractional wafer counts are rounded", "晶圓數小數的取整方式")
_k("ConversionPolicy.UseYield", None, "forecasting", "global", "yn", None, "Y",
   "ConversionPolicy", "use_yield", "conversion", I, 0,
   "Divide by the effective yields when converting die to wafers", "換算晶圓時是否除以生效良率")
_k("ConversionPolicy.YieldItems", None, "forecasting", "global", "list", None, "AS_Test,SortM",
   "ConversionPolicy", "yield_items", "conversion", I, 0,
   "Yield items multiplied into the die-to-wafer factor", "乘進換算係數的良率項目")
_k("ConversionPolicy.GdpwField", None, "forecasting", "global", "enum",
   ("GrossDiePerWafer", "AdjustedGrossDiePerWafer"), "AdjustedGrossDiePerWafer",
   "ConversionPolicy", "gdpw_field", "conversion", I, 0,
   "Which Part column supplies gross die per wafer", "取哪一欄當每片晶圓的毛晶粒數")
_k("ConversionPolicy.SplitRule", None, "forecasting", "global", "enum", ("PlanningBOM", "Equal"),
   "PlanningBOM", "ConversionPolicy", "split_rule", "conversion", I, 0,
   "How a JDP's demand is split over its SNPs when no Planning BOM ratio exists",
   "沒有 Planning BOM 配比時 JDP 需求如何拆到 SNP")
_k("ConversionPolicy.PublishCategory", None, "forecasting", "global", "text", None, "JD_Current",
   "ConversionPolicy", "publish_category", "conversion", I, 0,
   "ForecastDetail category written by Publish", "Publish 寫入 ForecastDetail 的類別")
_k("ConversionPolicy.PublishSite", None, "forecasting", "global", "text", None, "DummyDC",
   "ConversionPolicy", "publish_site", "conversion", I, 0,
   "Site the published forecast rows are placed on", "發布的預測列掛在哪個站點")
_k("ConversionPolicy.MonthAnchor", None, "forecasting", "global", "enum", ("first", "28th"),
   "first", "ConversionPolicy", "month_anchor", "conversion", I, 0,
   "Day of the month the published forecast is dated on", "發布的預測落在當月哪一天")

# ---- §56.4: the Maestro CD -> JD converter rules (engine/cdjd.py); all Off by default
_k("ConversionPolicy.CustomerFilter", None, "forecasting", "global", "enum", ("All", "InOnly"), "All",
   "ConversionPolicy", "customer_filter", "conversion", I, 0,
   "InOnly drops the demand of customers whose Customer.InOut is Out", "InOnly：Customer.InOut 為 Out 的客戶需求不轉換")
_k("ConversionPolicy.LeadShiftRule", None, "forecasting", "global", "enum", ("Off", "FixedLT"), "Off",
   "ConversionPolicy", "lead_shift_rule", "conversion", I, 0,
   "FixedLT moves the allocation month earlier by the JDP's PartSource FixedLeadTime (CoWoS-in logic)",
   "FixedLT：分配月份依 JDP 的 PartSource FixedLeadTime 往前推（CoWoS-in 邏輯）")
_k("ConversionPolicy.TailExtendRule", None, "forecasting", "global", "enum", ("Off", "LastMonth", "SNPLeadTime"), "Off",
   "ConversionPolicy", "tail_extend_rule", "conversion", I, 0,
   "Repeat the last month's allocation for the following months: a fixed count or the SNP chain's longest lead time",
   "把最後一個月的分配往後複製：固定月數或 SNP 鏈最長前置時間")
_k("ConversionPolicy.TailExtendMonths", None, "forecasting", "global", "int", (0, 24), 0,
   "ConversionPolicy", "tail_extend_months", "conversion", I, 0,
   "Months appended when TailExtendRule = LastMonth", "TailExtendRule = LastMonth 時往後補的月數")
_k("ConversionPolicy.ActualizeRule", None, "forecasting", "global", "enum", ("Off", "Cutoff"), "Off",
   "ConversionPolicy", "actualize_rule", "conversion", I, 0,
   "Cutoff replaces the allocation of months before the cutoff with the orders booked on the SNP",
   "Cutoff：截止日之前的月份改用 SNP 已訂的訂單量取代分配")
_k("ConversionPolicy.ActualizeCutoff", None, "forecasting", "global", "date", None, None,
   "ConversionPolicy", "actualize_cutoff", "conversion", I, 0,
   "Cutoff date for ActualizeRule (blank = today)", "ActualizeRule 的截止日（空白＝今天）")
_k("ConversionPolicy.DaySplitRule", None, "forecasting", "global", "enum", ("Off", "Daily"), "Off",
   "ConversionPolicy", "day_split_rule", "conversion", I, 0,
   "Daily publishes one forecast row per calendar day instead of one per month", "Daily：發布時把每月一列拆成每天一列")
_k("ConversionPolicy.RhjdCategory", None, "forecasting", "global", "text", None, "",
   "ConversionPolicy", "rhjd_category", "conversion", I, 0,
   "Also publish the forecast rows under this category (blank = off)", "發布時同時寫一份到這個類別（空白＝不寫）")

# ============================================================================
# wave 1 (CONTRACTS.md section 62, v15): node-local rules the AM and BUOD
# views use at once. Every default reproduces the v14 plan (the golden digests
# stay put); the value lists are the ones section 62 pins, so a knob whose
# vendor list is longer carries only the values the engine actually honours.
# ============================================================================

# ---- lead_time
_k("OrderPolicy.UseFixedLeadTime", "OrderPolicy.UseFixedLeadTime", "lead_time", "partsource", "yn",
   None, "Y", "OrderPolicy", "use_fixed_lead_time", "prepare", P, 1,
   "Apply the source's fixed lead time when offsetting the release date",
   "回推下料日時是否套用固定前置")
_k("OrderPolicy.UseVarLeadTime", "OrderPolicy.UseVarLeadTime", "lead_time", "partsource", "enum",
   ("N", "Y", "CRP"), "N", "OrderPolicy", "use_var_lead_time", "prepare", P, 1,
   "Add a per-unit variable lead time to the fixed one", "是否加上每單位的變動前置")
_k("PartType.UseSafetyLeadTime", "PartType.UseSafetyLeadTime", "lead_time", "part", "yn",
   None, "N", "PartType", "use_safety_lead_time", "net", I, 1,
   "Y releases planned orders Part.SafetyLeadTime days earlier (the extra days count as late "
   "when the release has to be clamped at today)",
   "Y ＝ 計畫單再提早 Part.SafetyLeadTime 天下料（撞到今天的部分一併算遲交）")
_k("Part.SafetyLeadTime", "Part.SafetyLeadTime", "lead_time", "part", "int", (0, 3650), 0,
   "Part", "SafetyLeadTime", "net", I, 1,
   "Days the release date is pulled in on top of the lead time when PartType.UseSafetyLeadTime = Y",
   "PartType.UseSafetyLeadTime ＝ Y 時，下料日在前置之外再提早的天數")
_k("PartType.SafetyLeadTimeCalendarRule", "PartType.SafetyLeadTimeCalendarRule", "lead_time", "part",
   "enum", ("TimeUnits", "Everyday"), "TimeUnits", "PartType", "safety_lead_time_calendar_rule",
   "prepare", P, 1,
   "Calendar the safety lead time is counted in", "安全前置以哪種日曆計算")
_k("DemandType.SafetyLeadTimeRule", "DemandType.SafetyLeadTimeRule", "lead_time", "order", "enum",
   ("Use", "Ignore"), "Use", "DemandType", "safety_lead_time_rule", "shape", I, 1,
   "Ignore: a planned order pegged to a demand of this type is not pulled in by the safety lead time",
   "Ignore ＝ 釘在此型別需求上的計畫單不套安全前置")
_k("SupplyType.LeadTimeRule", "SupplyStatus.LeadTimeOverride / SupplyType.LeadTimeRule", "lead_time",
   "order", "enum", ("Override", "Ignore"), "Ignore", "SupplyType", "lead_time_rule", "shape", I, 1,
   "Ignore: a receipt of this type arrives on its DueDate. Override: it arrives StartDate + the "
   "node's source lead time x SupplyStatus.LeadTimeFactor of its Status (section 70.4: WIP lots "
   "whose remaining cycle time depends on their expedite class); a receipt without StartDate "
   "keeps its DueDate",
   "Ignore ＝ 此型別在途單依 DueDate 到貨；Override ＝ 到貨日改算 StartDate ＋ 來源前置 × 該狀態的 "
   "SupplyStatus.LeadTimeFactor（§70.4：線上 WIP 依急件等級有不同 cycle time）；沒有 StartDate 的列仍用 DueDate")
_k("SupplyStatus.LeadTimeFactor", None, "lead_time", "order", "number", None, 1.0,
   "SupplyStatus", "lead_time_factor", "shape", I, 1,
   "Multiplier on the source lead time for receipts in this status when SupplyType.LeadTimeRule = "
   "Override (1 = normal, 0.7 = hot, 0.5 = super hot); the result is rounded to whole days",
   "SupplyType.LeadTimeRule ＝ Override 時，此狀態在途單的前置倍數（1 ＝ 一般，0.7 ＝ hot，0.5 ＝ super hot），四捨五入到整天")
_k("GlobalSetting.LeadTimeCalendar", None, "lead_time", "global", "text", None, "",
   "GlobalSetting", "lead_time_calendar", "net", I, 1,
   "Calendar.Name whose working days lead times are counted in; blank = calendar days. "
   "Site.Calendar overrides it per site",
   "前置時間以哪本行事曆的工作日倒推；空白 ＝ 日曆日。Site.Calendar 可逐站覆蓋")
_k("Site.Calendar", None, "lead_time", "site", "text", None, "",
   "Site", "Calendar", "net", I, 1,
   "Working-day calendar of this site for lead-time offsets; blank = GlobalSetting.LeadTimeCalendar",
   "此站點倒推前置用的工作日行事曆；空白 ＝ 用 GlobalSetting.LeadTimeCalendar")
_k("GlobalSetting.UseTimePhasedLeadTime", "PartSourceType.UseTimePhasedSourceLeadTime", "lead_time",
   "global", "yn", None, "N", "GlobalSetting", "use_time_phased_lead_time", "net", I, 1,
   "Y reads the lead time from SNPTimePhasedLeadTimeValue (latest EffectiveDate at or before the "
   "release) instead of the source; a part without rows keeps the source lead time",
   "Y ＝ 前置改讀 SNPTimePhasedLeadTimeValue（下料日前最新一列）；沒有列的料件仍用來源前置")

# ---- netting (incl. supply types and statuses)
_k("SupplyType.ProcessingRule", "SupplyType.ProcessingRule", "netting", "order", "enum",
   ("Use", "Ignore"), "Use", "SupplyType", "processing_rule", "shape", I, 1,
   "Ignore leaves scheduled receipts of this type out of netting and the Balance view",
   "Ignore ＝ 此型別在途供給不算供給（淨算與 Balance 皆不算）")
_k("SupplyType.Bucket", None, "global", "order", "enum",
   ("sr", "fe_supply", "wip", "intransit"), "sr", "SupplyType", "bucket", "balance", I, 1,
   "Balance-view bucket of receipts of this type. Seeded per type from the v13 rule (FE* -> "
   "fe_supply, else sr; wip comes from the group's wip_types, so no type is seeded wip); a type "
   "without a row keeps that rule; the group's wip_types still bucket a type as wip and "
   "fe_types / sr_ignore_types still decide which receipts count at all; intransit reports under sr",
   "此型別在途單在 Balance 的分桶。種子依 v13 規則逐型別填（FE 開頭 fe_supply、其餘 sr；wip 由群組 wip_types 決定，不逐型別種）；"
   "沒有列的型別沿用該規則；群組的 wip_types 仍可把型別歸入 wip，fe_types／sr_ignore_types 仍決定哪些在途單算；intransit 併入 sr 顯示")
_k("SupplyType.Source", "SupplyType.Source (via PartSource Type.PlannedOrderSupplyType.Source)",
   "sourcing", "order", "enum", ("Buy", "Make", "Transfer"),
   "Make", "SupplyType", "source", "shape", P, 1,
   "Whether receipts of this type come from a buy, make or transfer source",
   "此型別在途單來自採購、自製或轉撥")
_k("SupplyStatus.ProcessingRule", None, "netting", "order", "enum",
   ("Use", "Ignore"), "Use", "SupplyStatus", "processing_rule", "shape", I, 1,
   "Ignore leaves scheduled receipts in this status out of netting and the Balance view",
   "Ignore ＝ 此狀態的在途單不算供給（淨算與 Balance 皆不算）")
_k("SupplyStatus.RescheduleRule", "SupplyStatus.RescheduleRule", "netting", "order", "enum",
   ("FromOrder", "Reschedulable", "RecommendOnly", "RecommendIfType", "NonReschedulable", "Received",
    "Scheduled"), "Scheduled", "SupplyStatus", "reschedule_rule", "shape", I, 1,
   "Reschedulable / RecommendOnly: a receipt in this status is netted where the plan needs it "
   "(its recommended date) and is no supply where nothing needs it; Reschedulable makes it "
   "available on the recommended date, RecommendOnly only on its own due date "
   "(RescheduleRecommendation lists both). Any other rule: counted on its due date",
   "Reschedulable／RecommendOnly ＝ 此狀態的在途單在計畫需要的那天（建議日）才用，沒有需要就不算供給；"
   "Reschedulable 在建議日就可用，RecommendOnly 仍到自己的到期日才可用（RescheduleRecommendation 列出兩者）；其他 ＝ 照到期日算")
_k("SupplyStatus.ExpediteLimit", "SupplyStatus.ExpediteLimit", "netting", "order", "enum",
   ("Past", "DueDate", "PTFDate", "RunDate"), "RunDate", "SupplyStatus", "expedite_limit", "shape",
   P, 1, "Earliest date a receipt in this status may be pulled in to",
   "此狀態的在途單最早可提前到哪天")
_k("SupplyStatus.IgnoreSupply", "Status.IgnoreSupply", "netting", "order", "yn", None, "N",
   "SupplyStatus", "ignore_supply", "shape", P, 1,
   "Vendor flag kept for reference; SupplyStatus.ProcessingRule = Ignore is the switch the engine reads",
   "保留的廠商旗標；引擎讀的是 SupplyStatus.ProcessingRule ＝ Ignore")
_k("OrderPolicy.OrderGenerationRule", "OrderPolicy.OrderGenerationRule", "netting", "partsource",
   "enum", ("AnyTime", "AfterPTF", "NoOrders"), "AnyTime",
   "OrderPolicy", "order_generation_rule", "net", I, 1,
   "AfterPTF: planned orders may not be received before the PTF date (shortages inside it are "
   "frozen to it); NoOrders: never raise an order, every shortage is an exception row",
   "AfterPTF ＝ 計畫單收料日不得早於 PTF 日（柵內缺口凍結到柵日）；NoOrders ＝ 永不開單，缺口全記例外")
_k("OrderPolicy.PTFRule", "OrderPolicy.PTFRule", "netting", "partsource", "enum",
   ("Fence", "Lead"), "Fence",
   "OrderPolicy", "ptf_rule", "net", I, 1,
   "How the PTF date is derived: Fence = today + PartSource.PlanningTimeFence (0 = no fence), "
   "Lead = today + lead time",
   "PTF 日怎麼算：Fence ＝ 今天 + PartSource.PlanningTimeFence（0 ＝ 無柵）；Lead ＝ 今天 + 前置")
_k("PartSource.PlanningTimeFence", "PartSource.PlanningTimeFence", "netting", "partsource", "int",
   (0, 3650), 0, "PartSource", "PlanningTimeFence", "net", I, 1,
   "Days after today the planning time fence ends (PTFRule = Fence); 0 = no fence",
   "計畫時柵從今天起算的天數（PTFRule ＝ Fence）；0 ＝ 無柵")
_k("PartType.DependentDemandUsage", "PartType.DependentDemandUsage", "netting", "part", "enum",
   ("BlowThrough", "Net", "NetIfInventory", "NetIfActive", "DoNotGenerate", "Ignore"), "Net",
   "PartType", "dependent_demand_usage", "explode", P, 1,
   "How dependent demand reaching parts of this type is treated",
   "到達此型別料件的相依需求如何處理")
_k("BOMType.ExplodeNegatives", "BOMType.ExplodeNegatives", "coproducts", "bom", "yn", None, "N",
   "BOMType", "explode_negatives", "explode", I, 2,
   "Y: a negative QuantityPer row of a CoProduct / ByProduct BOM type yields a receipt at the "
   "component (|QuantityPer| x parent qty x ratio, dated on the parent's receipt, ref CO:); N "
   "skips negative rows as before",
   "Y ＝ CoProduct／ByProduct 型 BOM 的負用量列在子件產生收料（|QuantityPer|×母件量×配比，日期＝母件收料日，ref 帶 CO:）；"
   "N ＝ 負用量列照舊跳過")
_k("DemandType.PlanningRule", "DemandType.PlanningRule", "netting", "order", "enum",
   ("Full", "Partial"), "Full", "DemandType", "planning_rule", "global", I, 1,
   "Partial: the multi-level search may give up on a top-level demand of this type that is still "
   "later than GlobalSetting.MlsLatenessTolerance days after the search (MlsDecision unsatisfied; the "
   "demand becomes unmet and stops taking supply); Full: always planned",
   "Partial ＝ 多層搜尋完仍遲交超過 GlobalSetting.MlsLatenessTolerance 天的此型別頂層需求可放棄（MlsDecision unsatisfied，"
   "需求改為未滿足、不再占用供給）；Full ＝ 一律規劃")
_k("OrderPolicy.YieldUsage", "OrderPolicy.YieldUsage", "netting", "partsource", "enum",
   ("YieldFraction", "Ignore"), "YieldFraction",
   "OrderPolicy", "yield_usage", "explode", I, 1,
   "Ignore: component demand is not divided by the source yield when exploding",
   "Ignore ＝ 展開時不除以來源良率")
_k("OrderPolicy.UseTimePhasedYield", None, "netting", "partsource", "yn", None, "N",
   "OrderPolicy", "use_time_phased_yield", "explode", I, 1,
   "Y takes the yield from YieldValue (per YieldItem the latest EffectiveDate at or before the "
   "release, all items multiplied) instead of PartSource.Yield",
   "Y ＝ 良率改讀 YieldValue（每個 YieldItem 取下料日前最新一列，全部相乘），不用 PartSource.Yield")

# ---- order_policy
_k("OrderPolicy.MinimumUsage", "OrderPolicy.MinimumUsage", "order_policy", "partsource", "enum",
   ("Use", "Ignore"), "Use", "OrderPolicy", "minimum_usage", "net", I, 1,
   "Ignore: PartSource.MinimumQty is not applied to planned orders", "Ignore ＝ 不套 PartSource.MinimumQty")
_k("OrderPolicy.MultipleUsage", None, "order_policy", "partsource", "enum",
   ("RoundMult", "Ignore"), "RoundMult", "OrderPolicy", "multiple_usage", "net", I, 1,
   "Ignore: planned orders are not rounded up to PartSource.MultipleQty",
   "Ignore ＝ 計畫單不向上取到 PartSource.MultipleQty 的倍數")
_k("OrderPolicy.MaximumUsage", "OrderPolicy.MaximumUsage", "order_policy", "partsource", "enum",
   ("Ignore", "Use", "Kanban"), "Ignore", "OrderPolicy", "maximum_usage", "net", I, 1,
   "Use: a planned order above PartSource.MaximumQty is split into orders of at most that size "
   "(the last one per LotSizeLastOrder); Kanban (section 64.6): every planned order is one "
   "PartSource.KanbanBinQty and receipts plus planned orders stay within KanbanBinQty x KanbanBins",
   "Use ＝ 超過 PartSource.MaximumQty 的計畫單拆成多張（最後一張依 LotSizeLastOrder）；Kanban（64.6）＝ 每張計畫單一箱 "
   "PartSource.KanbanBinQty，在途＋計畫不超過 KanbanBinQty × KanbanBins")
_k("PartSource.MaximumQty", "PartSource.MaximumQty", "order_policy", "partsource", "number", None,
   0.0, "PartSource", "MaximumQty", "net", I, 1,
   "Largest planned order quantity when OrderPolicy.MaximumUsage = Use; 0 = no cap",
   "OrderPolicy.MaximumUsage ＝ Use 時單張計畫單的上限；0 ＝ 不設")
_k("OrderPolicy.LotSizeLastOrder", "OrderPolicy.LotSizeLastOrder", "order_policy", "partsource", "yn",
   None, "Y", "OrderPolicy", "lot_size_last_order", "net", I, 1,
   "N: the last piece of a MaximumQty split covers the remainder exactly instead of being lot-sized",
   "N ＝ MaximumQty 拆單的最後一張只補剛好的量，不湊批量")
_k("OrderPolicy.DaysSupply", None, "order_policy", "partsource", "int", (0, 90), 0,
   "OrderPolicy", "days_supply", "net", I, 1,
   "Shortages within this many days of a shortage are covered by one order received on the first "
   "shortage day; 0 = one order per shortage day",
   "缺口日起 N 天內的缺口併成一張單，收料日 ＝ 第一個缺口日；0 ＝ 每個缺口日一張")
_k("OrderPolicy.OrderThresholdUsage", "PartSource.OrderThreshold / OrderPolicy.OrderThresholdUsage",
   "order_policy", "partsource", "enum", ("Ignore", "Quantity", "Percent"), "Ignore",
   "OrderPolicy", "order_threshold_usage", "net", P, 1,
   "Shortages below the threshold raise no order", "低於門檻的短缺不開單")

# ---- safety_stock
_k("SafetyStockPolicy.SafetyStockRule", "SafetyStockPolicy.SafetyStockRule", "safety_stock", "part",
   "enum", ("Always", "Ignore", "IfDemand"), "Always",
   "SafetyStockPolicy", "safety_stock_rule", "net", I, 1,
   "When safety stock is enforced: Always, never (Ignore), or only on nodes with demand in the "
   "next 90 days (IfDemand)",
   "安全庫存何時生效：Always 一律；Ignore 不要求；IfDemand 只有未來 90 天內有需求的節點才維持")
_k("SafetyStockPolicy.SafetyStockQuantityRule", "SafetyStockPolicy.SafetyStockQuantityRule",
   "safety_stock", "part", "enum", ("FixedQuantity", "RangeOfCoverage", "PercentOfDemand"),
   "FixedQuantity", "SafetyStockPolicy", "safety_stock_quantity_rule", "net", I, 1,
   "FixedQuantity = Part.SafetyStock; RangeOfCoverage = the demand of the next Part.SafetyStockDays "
   "days; PercentOfDemand = that demand x Part.SafetyStockPercent %",
   "FixedQuantity ＝ Part.SafetyStock；RangeOfCoverage ＝ 未來 Part.SafetyStockDays 天的需求量；"
   "PercentOfDemand ＝ 該需求 × Part.SafetyStockPercent%")
_k("SafetyStockPolicy.SafetyStockDateRule", "SafetyStockPolicy.SafetyStockDateRule", "safety_stock",
   "part", "enum", ("Always", "LeadTime", "FirstDemand"), "Always",
   "SafetyStockPolicy", "safety_stock_date_rule", "net", I, 1,
   "From when safety stock is enforced: Always, after today + lead time, or from the first demand",
   "安全庫存從何時開始要求：Always 一律；LeadTime 今天 + 前置之後；FirstDemand 第一筆需求日起")
_k("Part.SafetyStockDays", None, "safety_stock", "part", "int", (0, 3650), 0,
   "Part", "SafetyStockDays", "net", I, 1,
   "Days of demand the safety stock covers (RangeOfCoverage / PercentOfDemand)",
   "安全庫存涵蓋未來幾天的需求（RangeOfCoverage／PercentOfDemand）")
_k("Part.SafetyStockPercent", None, "safety_stock", "part", "number", None, 0.0,
   "Part", "SafetyStockPercent", "net", I, 1,
   "Percent of the covered demand held as safety stock (PercentOfDemand)",
   "涵蓋需求的多少百分比當安全庫存（PercentOfDemand）")
_k("SafetyStockPolicy.DemandTransformationRule", "SafetyStockPolicy.DemandTransformationRule",
   "safety_stock", "part", "enum", ("Ignore", "FirstInFirstOut"), "Ignore",
   "SafetyStockPolicy", "demand_transformation_rule", "net", P, 1,
   "Whether safety stock demand is transformed into order demand", "安全庫存需求是否轉成訂單需求")
_k("SafetyStockPolicy.CTPHoldRule", "SafetyStockPolicy.CTPHoldRule", "safety_stock", "part", "enum",
   ("Ignore", "Use"), "Ignore", "SafetyStockPolicy", "ctp_hold_rule", "promise", P, 3,
   "Hold safety stock back from CTP promises", "接單承諾時是否保留安全庫存")
_k("SafetyStockPolicy.ExpiryRule", "SafetyStockPolicy.ExpiryRule", "expiry", "part", "enum",
   ("ExpiryDate", "AtPartMSL"), "ExpiryDate", "SafetyStockPolicy", "expiry_rule", "net", P, 2,
   "When expiring stock stops counting towards safety stock", "效期庫存何時不再計入安全庫存")

# ---- sourcing
_k("GlobalSetting.SourceEffectivity", None, "sourcing", "global", "yn", None, "N",
   "GlobalSetting", "source_effectivity", "prepare", I, 1,
   "Y: a planned order's source is the lowest-priority PartSource whose EffectiveInDate <= due date < "
   "EffectiveOutDate (lead time, yield and Transfer targets follow it; lot rules and the order policy "
   "come from the row effective today); N: effectivity dates are ignored",
   "Y ＝ 計畫單的來源只在 EffectiveInDate ≤ 收料日 < EffectiveOutDate 的 PartSource 中取 Priority 最小者"
   "（前置時間、良率、Transfer 目的地跟著走；批量規則與訂單政策仍取今天有效的那列）；N ＝ 不看生效日")
_k("PartSource.EffectiveInDate", None, "sourcing", "partsource", "date", None, None,
   "PartSource", "EffectiveInDate", "prepare", I, 1,
   "Source is usable from this date (read when GlobalSetting.SourceEffectivity = Y)",
   "來源自此日起有效（GlobalSetting.SourceEffectivity ＝ Y 時才看）")
_k("PartSource.EffectiveOutDate", None, "sourcing", "partsource", "date", None, None,
   "PartSource", "EffectiveOutDate", "prepare", I, 1,
   "Source is unusable from this date (read when GlobalSetting.SourceEffectivity = Y)",
   "來源自此日起失效（GlobalSetting.SourceEffectivity ＝ Y 時才看）")

# ---- mps_consumption
_k("DemandType.ProcessingRule", "DemandType.ProcessingRule", "mps_consumption", "order", "enum",
   ("Regular", "SalesActual", "SalesForecast", "Ignore"),
   "Regular", "DemandType", "processing_rule", "shape", I, 1,
   "Regular: a demand that consumes the ceiling per ConsumesCeiling; SalesActual: always consumes; "
   "SalesForecast: not a demand, its quantity is added to the month's ceiling; Ignore: dropped",
   "Regular ＝ 進需求，是否沖銷看 ConsumesCeiling；SalesActual ＝ 進需求且一定沖銷；"
   "SalesForecast ＝ 不當實單，加進該月天花板；Ignore ＝ 整筆丟掉")
_k("Part.BeforeForecastInterval", "Part.BeforeForecastInterval / Part.AfterForecastInterval",
   "mps_consumption", "part", "int", (0, 12), 0, "Part", "BeforeForecastInterval", "shape", I, 1,
   "Months before its own month an order may consume forecast ceiling in; 0 = own month only",
   "實單可往前（較早）幾個月沖銷天花板；0 ＝ 只沖同月")
_k("Part.AfterForecastInterval", "Part.BeforeForecastInterval / Part.AfterForecastInterval",
   "mps_consumption", "part", "int", (0, 12), 0, "Part", "AfterForecastInterval", "shape", I, 1,
   "Months after its own month an order may consume forecast ceiling in; 0 = own month only",
   "實單可往後（較晚）幾個月沖銷天花板；0 ＝ 只沖同月")
_k("PartType.ForecastConsumptionOrder", "PartType.ForecastConsumptionOrder", "mps_consumption",
   "part", "enum", ("Normal", "Backward", "Forward"), "Normal",
   "PartType", "forecast_consumption_order", "shape", I, 1,
   "Order the consumption window is walked in: Normal = own month, earlier months, later months; "
   "Backward = own then earlier; Forward = own then later",
   "沖銷視窗的走法：Normal ＝ 本月→往前→往後；Backward ＝ 本月→往前；Forward ＝ 本月→往後")
_k("PartType.ForecastConsumptionDateRule",
   "PartType.ForecastConsumptionDateRule / DemandStatus.ForecastConsumptionDateRule",
   "mps_consumption", "part", "enum",
   ("DueDate", "DataDate", "FromPartType", "RequestDate", "RequestOrDataDate"), "DueDate",
   "PartType", "forecast_consumption_date_rule", "shape", P, 1,
   "Which demand date is used to find the forecast bucket to consume",
   "以哪個需求日期找沖銷的預測桶")
_k("PartType.DTFRule", "PartType.DTFRule", "mps_consumption", "part", "enum",
   ("Ignore", "DropForecast", "MoveForecast"), "Ignore", "PartType", "dtf_rule", "shape", I, 1,
   "Remaining forecast dated inside the demand time fence (today + Part.DemandTimeFence) is "
   "dropped or moved to the fence date; Ignore leaves it",
   "需求時柵（今天 + Part.DemandTimeFence）內的剩餘預測：丟掉（DropForecast）或搬到柵日（MoveForecast）；Ignore ＝ 不動")
_k("Part.DemandTimeFence", "Part.DemandTimeFence / PlanningCalendars.TimeFenceCalendar",
   "mps_consumption", "part", "int", (0, 3650), 0, "Part", "DemandTimeFence", "shape", I, 1,
   "Days after today the demand time fence ends (PartType.DTFRule)",
   "需求時柵從今天起算的天數（配 PartType.DTFRule）")
_k("DemandType.SpreadRule", "DemandType.SpreadRule", "mps_consumption", "order", "enum",
   ("None", "Spread", "TimeWeightedSpread"), "None", "DemandType", "spread_rule", "shape", P, 1,
   "Spread a bucketed forecast over the days of its bucket", "是否把桶級預測攤到桶內各天")
_k("PartType.ForecastCrossConsumptionRule", "PartType.ForecastCrossConsumptionRule",
   "mps_consumption", "part", "enum", ("None", "GlobalSubstitutes"), "None",
   "PartType", "forecast_cross_consumption_rule", "shape", P, 2,
   "Let actuals of substitute parts consume this part's forecast",
   "替代料的實際訂單可否沖銷本料的預測")

# ---- priority_allocation (the two wave-1 switches; the rest are wave 3 below)
_k("OrderPriority.PlanningPriority", "OrderPriority.PlanningPriority (with OrderPriority.Value)",
   "priority_allocation", "order", "int", (1, 999), 100, "OrderPriority", "planning_priority",
   "shape", I, 1,
   "Rank of demands of this priority on the same day when PartType.CommitLevel = High (lower first)",
   "PartType.CommitLevel ＝ High 時同一天需求的排序（數字小者先）")
_k("PartType.CommitLevel", "PartType.CommitLevel", "priority_allocation", "part", "enum",
   ("Low", "High"), "Low", "PartType", "commit_level", "shape", I, 1,
   "High: same-day demand events are ordered by OrderPriority.PlanningPriority (then ref), which "
   "decides the peg of the day's planned order; Low: by ref only",
   "High ＝ 同一天的需求事件依 OrderPriority.PlanningPriority 排（再依 ref），決定當日計畫單的 peg；Low ＝ 只依 ref")

# ---- effectivity
_k("BillOfMaterial.EffectiveInDate", "EffectiveInDate and EffectiveOutDate (BillOfMaterial)",
   "effectivity", "bom", "date", None, None, "BillOfMaterial", "EffectiveInDate", "explode", I, 1,
   "BOM row applies from this date (BOMType.EffectivityRule = Always)",
   "用料列自此日起有效（BOMType.EffectivityRule ＝ Always 時）")
_k("BillOfMaterial.EffectiveOutDate", "EffectiveInDate and EffectiveOutDate (BillOfMaterial)",
   "effectivity", "bom", "date", None, None, "BillOfMaterial", "EffectiveOutDate", "explode", I, 1,
   "BOM row stops applying on this date (BOMType.EffectivityRule = Always)",
   "用料列自此日起失效（BOMType.EffectivityRule ＝ Always 時）")
_k("BOMType.EffectivityRule", "BOMType.EffectivityRule", "effectivity", "bom", "enum",
   ("Never", "Always"), "Never",
   "BOMType", "effectivity_rule", "explode", I, 1,
   "Always: a BOM row explodes only when EffectiveInDate <= the compared date < EffectiveOutDate",
   "Always ＝ 只有 EffectiveInDate ≤ 比對日 < EffectiveOutDate 的用料列才展開")
_k("BOMType.DateRule", "BOMType.DateRule", "effectivity", "bom", "enum",
   ("StartDate", "DueDate"), "StartDate", "BOMType", "date_rule", "explode", I, 1,
   "Which planned-order date is compared with the effectivity dates: release (StartDate) or receipt (DueDate)",
   "用計畫單的哪個日期比對生效日：下料日（StartDate）或收料日（DueDate）")

# ============================================================================
# wave 2 (CONTRACTS.md section 63, v16): capacity, substitution, co-products,
# expiry. The implemented knobs below are read by the global passes
# (engine/passes/global_capacity.py, global_substitution.py) or by the explode
# / net passes; the rest stay planned (table and column exist, engine inert).
# ============================================================================

# ---- capacity
_k("ConstraintType.ProcessingRule", "ConstraintType.ProcessingRule", "capacity", "global", "enum",
   ("Unconstrained", "LoadOnly", "Constrained"), "Unconstrained",
   "ConstraintType", "processing_rule", "global", I, 2,
   "Unconstrained: constraints of this type are ignored; LoadOnly: planned orders are loaded on "
   "them (CapacityLoad) but the plan is unchanged; Constrained: an overloaded bucket defers "
   "planned orders to the first later bucket with room (ConstraintDeferral), up to "
   "GlobalSetting.ConstraintIterations rounds",
   "Unconstrained ＝ 此型別限制不看；LoadOnly ＝ 只把計畫單換成負載（CapacityLoad），不改計畫；"
   "Constrained ＝ 超載的桶把計畫單推到第一個有餘量的桶（ConstraintDeferral），最多 GlobalSetting.ConstraintIterations 輪")
_k("ConstraintType.Bucket", "ConstraintType.Bucket", "capacity", "global", "enum",
   ("week", "month"), "week", "ConstraintType", "bucket", "global", I, 2,
   "Time bucket the load and the available capacity of this type are summed in",
   "此型別限制的負載與可用產能以週或月為桶加總")
_k("GlobalSetting.ConstraintIterations", "Constraint iterations", "capacity", "global", "int",
   (1, 20), 5, "GlobalSetting", "constraint_iterations", "global", I, 2,
   "Most rounds of global pass -> replan the plan runs before the remaining overload is left in "
   "CapacityLoad.overload",
   "全域 pass → 重跑受影響錐最多幾輪；仍超載的量留在 CapacityLoad.overload")
_k("ConstraintType.SchedulingRule", "ConstraintType.SchedulingRule", "capacity", "global", "enum",
   ("Normal", "BackloadOnly"), "Normal", "ConstraintType", "scheduling_rule", "global", P, 2,
   "Whether deferred load may also be pulled earlier (Normal) or only pushed later (BackloadOnly); "
   "the engine only pushes later for now",
   "推遲的負載可否提前（Normal）或只能往後（BackloadOnly）；引擎目前只往後推")
_k("Constraint.Calendar", "Constraint.Calendar", "capacity", "global", "text", None, "",
   "Constraint", "Calendar", "global", P, 2,
   "Calendar whose working days the constraint's capacity is counted on; not read yet (every "
   "day of the bucket counts)",
   "此限制的產能以哪本行事曆的工作日計算；引擎尚未讀（桶內每天都算）")
_k("SupplyType.CapacityProcessingRule", "SupplyType.CapacityProcessingRule", "capacity", "order",
   "enum", ("Forward", "Backward", "Ignore"), "Ignore",
   "SupplyType", "capacity_processing_rule", "global", P, 2,
   "Load receipts of this type on capacity forward or backward from their dates",
   "此型別在途單如何佈載產能（向前／向後／不算）")
_k("GlobalSetting.ConstraintPreplanning", "Constraint preplanning", "capacity", "global", "yn", None,
   "N", "GlobalSetting", "constraint_preplanning", "global", P, 2,
   "Reserve constrained capacity ahead of demand", "是否在需求之前預先佈載受限產能")
_k("SupplyStatus.SplitLateSupply", "SupplyStatus.SplitLateSupply", "capacity", "order", "yn", None,
   "N", "SupplyStatus", "split_late_supply", "global", P, 2,
   "Split a receipt the constraint cannot finish on time", "受限產能趕不上時是否拆單")
_k("SupplyStatus.AllowLatePlan", "SupplyStatus.AllowLatePlan", "capacity", "order", "yn", None, "Y",
   "SupplyStatus", "allow_late_plan", "global", P, 2,
   "Allow receipts in this status to be planned late rather than dropped",
   "此狀態的在途單可否遲交而非放棄")
_k("OrderPriority.ConstraintAllocationRule", "OrderPriority.ConstraintAllocationRule = FairShare", "capacity",
   "order", "enum", ("FairShare", "FirstComeFirstServed"), "FirstComeFirstServed",
   "OrderPriority", "constraint_allocation_rule", "global", P, 2,
   "How constrained capacity is shared among demands of this priority",
   "受限產能在此優先序的需求間如何分配")
_k("PartType.ConstraintShareRule",
   "OrderPriority.ConstraintAllocationRule / ConstraintAllocationCalendar + PartType.ConstraintShareRule / Part.ConstraintShareFence",
   "capacity", "part", "enum",
   ("Use", "Ignore", "WithinFence"), "Ignore", "PartType", "constraint_share_rule", "global", P, 2,
   "Share constrained capacity across this part type", "此型別料件是否共享受限產能")

# ---- substitution
_k("PartType.SubstitutionPreference", "PartType.SubstitutionPreference", "substitution", "part",
   "enum", ("Primary", "OnHand"), "Primary",
   "PartType", "substitution_preference", "global", I, 2,
   "What a shortage of this part may borrow from a substitute: Primary = the substitute's excess "
   "on hand and scheduled receipts (never its planned supply); OnHand = its excess on hand only",
   "此型別料件的缺口可向替代料借什麼：Primary ＝ 替代料在手與在途的多餘（不借計畫供給）；OnHand ＝ 只借在手多餘")
_k("PartType.ExcessRule", "PartType.ExcessRule", "substitution", "part", "enum",
   ("Ignore", "Fence"), "Ignore",
   "PartType", "excess_rule", "global", I, 2,
   "Fence: the excess of parts of this type is lent to a primary part only for shortages dated "
   "within today + Part.ExcessFence days; Ignore: lent for any date",
   "Fence ＝ 此型別料件的多餘只借給落在今天 + Part.ExcessFence 天內的缺口；Ignore ＝ 任何日期都可借")
_k("Part.ExcessFence", "Part.ExcessFence", "substitution", "part", "int", (0, 3650), 0,
   "Part", "ExcessFence", "global", I, 2,
   "Days after today within which this part's excess may cover a primary part's shortage "
   "(PartType.ExcessRule = Fence)",
   "PartType.ExcessRule ＝ Fence 時，本料多餘可補主料缺口的天數（今天起算）")
_k("AlternatePartType.ProcessingRule", "AlternatePartType.ProcessingRule", "substitution", "part",
   "enum", ("Ignore", "Substitute", "Interchangeable"), "Ignore",
   "AlternatePartType", "processing_rule", "global", I, 2,
   "Ignore: pairs of this type are not used; Substitute: a primary part's shortage may be moved "
   "to its substitute's excess (one way); Interchangeable: either part may borrow from the other",
   "Ignore ＝ 此型別配對不用；Substitute ＝ 主料缺口可搬到替代料的多餘（單向）；Interchangeable ＝ 雙向皆可借")
_k("SubstituteGroupType.ProcessingRule", "SubstituteGroupType.ProcessingRule", "substitution", "bom",
   "enum", ("Ignore", "OptionRatio", "Substitute"), "Ignore",
   "SubstituteGroupType", "processing_rule", "explode", I, 2,
   "Ignore: every BOM row of the group explodes in full; OptionRatio: rows split the demand by "
   "Target % (all blank = all to the lowest SubstitutionSequence); Substitute: the lowest sequence "
   "takes all and the other components are its one-way substitutes",
   "Ignore ＝ 群內每列都全量展開；OptionRatio ＝ 依 Target% 拆（全空 ＝ 全給 SubstitutionSequence 最小者）；"
   "Substitute ＝ 最小順序者全拿，其餘子件為其單向替代料")
_k("BillOfMaterial.Target", "BillOfMaterial.Target", "substitution", "bom", "number", None, 0.0,
   "BillOfMaterial", "Target", "explode", I, 2,
   "Share (percent) of the parent's demand this row takes inside its SubstituteGroup "
   "(SubstituteGroupType = OptionRatio); 0 / blank = none unless every row is blank",
   "此列在其 SubstituteGroup 內分得母件需求的百分比（SubstituteGroupType ＝ OptionRatio）；0／空白 ＝ 不分，除非整組全空")
_k("BillOfMaterial.SubstitutionSequence", "BillOfMaterial.SubstitutionSequence", "substitution", "bom",
   "int", (0, 999), 0, "BillOfMaterial", "SubstitutionSequence", "explode", I, 2,
   "Rank of this row inside its SubstituteGroup; the lowest takes the demand when no Target is "
   "set (OptionRatio) or always (Substitute)",
   "此列在其 SubstituteGroup 內的順位；沒有 Target 時（OptionRatio）或一律（Substitute）由最小者拿需求")
_k("BillOfMaterial.Alternate", "BillOfMaterial.Alternate", "substitution", "bom", "text", None,
   "Primary", "BillOfMaterial", "Alternate", "explode", P, 2,
   "Alternate BOM the row belongs to", "此用料列屬於哪個替代 BOM")
_k("BOMType.RoundingRule", "BOMType.RoundingRule (QtyPerOrder)", "substitution", "bom", "enum",
   ("None", "Up", "Down", "Nearest", "QtyPerOrder"), "None",
   "BOMType", "rounding_rule", "explode", P, 2,
   "Round exploded component quantities", "展開的子件量是否取整")
_k("BOMType.BlowThrough", "BOMType.BlowThrough (Y) phantom BOM records", "substitution", "bom", "yn", None, "N",
   "BOMType", "blow_through", "explode", P, 2,
   "Treat assemblies of this BOM type as phantoms", "此型別的組件視為虛設件直接穿透")

# ---- coproducts
_k("BOMType.ProductType", "BOMType.ProductType (Normal | CoProduct | ByProduct)", "coproducts", "bom", "enum",
   ("Normal", "CoProduct", "ByProduct"), "Normal", "BOMType", "product_type", "explode", I, 2,
   "Rows of this type are components (Normal) or co- / by-products: with ExplodeNegatives = Y a "
   "negative QuantityPer row then yields a receipt at the component instead of being skipped",
   "此型別用料列是子件（Normal）或聯／副產品：ExplodeNegatives ＝ Y 時負用量列在子件產生收料，不再跳過")
_k("BOMType.IgnoreAssemblyYield", "Type.IgnoreAssemblyYield", "coproducts", "bom", "yn", None, "N",
   "BOMType", "ignore_assembly_yield", "explode", P, 2,
   "Skip the assembly yield when exploding co-products", "展開聯產品時是否忽略母件良率")
_k("BOMType.DependentUnitRule", "BOMType.DependentUnitRule", "coproducts", "bom", "enum",
   ("Split", "First"), "Split", "BOMType", "dependent_unit_rule", "explode", P, 2,
   "How unit effectivity is passed to co-products", "單位生效如何傳給聯產品")
_k("SupplyStatus.CoByProductUsage", "SupplyStatus.CoByProductUsage (Generate | DoNotGenerate)",
   "coproducts", "order", "enum",
   ("Generate", "DoNotGenerate"), "Generate", "SupplyStatus", "co_by_product_usage", "shape", P, 2,
   "Whether receipts in this status also yield their co-products",
   "此狀態的在途單是否連帶產出聯產品")

# ---- expiry
_k("PartType.ExpiryRule", "PartType.ExpiryRule", "expiry", "part", "enum",
   ("Ignore", "Use"), "Ignore",
   "PartType", "expiry_rule", "net", I, 2,
   "Use: on-hand and receipt lots are netted first-expiry-first-out, a lot still on hand on its "
   "ExpiryDate is scrapped (event kind scrap), and demand only eats lots that keep at least "
   "Part.MinimumShelfLife days; Ignore: lots are one balance",
   "Use ＝ 在手與在途的批依效期先到先用（FEFO）、到期日仍在手的量報廢（scrap 事件）、需求只吃到期日 ≥ 需求日 + "
   "Part.MinimumShelfLife 的批；Ignore ＝ 批量合成一個結存")
_k("Part.MinimumShelfLife", "Part.MinimumShelfLife", "expiry", "part", "int", (0, 3650), 0,
   "Part", "MinimumShelfLife", "net", I, 2,
   "Days of shelf life a lot must keep past the demand date to serve it (PartType.ExpiryRule = Use)",
   "批次在需求日之後至少還要有幾天效期才能供應該需求（PartType.ExpiryRule ＝ Use）")
_k("ScheduledReceipt.ExpiryDate", "ScheduledReceipt.ExpiryDate", "expiry", "order", "date", None, None,
   "ScheduledReceipt", "ExpiryDate", "net", I, 2,
   "Expiry date of the lot this receipt opens (PartType.ExpiryRule = Use); blank = never",
   "此在途單開出的批的效期（PartType.ExpiryRule ＝ Use）；空白 ＝ 不到期")
_k("PartType.ExpiryPastDueRule", "PartType.ExpiryPastDueRule", "expiry", "part", "enum",
   ("DataDate", "DueDate"), "DataDate", "PartType", "expiry_past_due_rule", "shape", P, 2,
   "Date against which expired stock is written off", "過期庫存以哪個日期判定")
_k("OnHand.ExpiryDate", "OnHand.ExpiryDate", "expiry", "part", "date", None, None,
   "OnHand", "ExpiryDate", "net", I, 2,
   "Expiry date of the on-hand lot (PartType.ExpiryRule = Use): netted FEFO, scrapped on that day; "
   "blank = never",
   "庫存批的效期（PartType.ExpiryRule ＝ Use）：依 FEFO 扣帳、到期當天報廢；空白 ＝ 不到期")

# ============================================================================
# wave 3 (CONTRACTS.md section 64, v17): promising (ATP / CTP), priority
# allocation and fair share, allotments and pools, full-level pegging, the
# simplified multi-level search, kanban and the days-supply rule. Implemented
# knobs are read by the promise pass (ATP / CTP answers), the allocation and
# MLS global passes, or the node passes; the rest stay planned (table and
# column exist, engine inert). Every default reproduces the v16 plan.
# ============================================================================

# ---- promising (64.1)
_k("PartType.ATPCTPRule", "PartType.ATPCTPRule", "promising", "part", "enum", ("Earliest", "Latest"),
   "Earliest", "PartType", "atp_ctp_rule", "promise", I, 3,
   "Which end of the uncommitted supply ATP offers: Earliest = demand is matched to the latest "
   "supply before it, so the earliest supply stays free; Latest = demand eats the earliest supply "
   "first (FIFO), so the latest supply stays free",
   "ATP 從哪一端挑未被配走的供給：Earliest ＝ 需求配到它之前最晚的供給，最早的供給留下來可承諾；"
   "Latest ＝ 需求先吃最早的供給（FIFO），最晚的供給留下來")
_k("Part.IncrementalRule", "IncrementalRule.ProcessingRule", "promising", "part", "enum", ("On", "Off"),
   "Off", "Part", "IncrementalRule", "promise", I, 3,
   "On: a CTP quote may be met in batches -- the response lists one segment (date, qty) per "
   "piece (what stock covers at the due date, what each planned order covers when it can be "
   "built) -- and the availability pass splits this part's planned orders by the dates their "
   "components arrive; Off: one promise date for the whole quantity, an order is available when "
   "its last component is",
   "On ＝ CTP 試算可分批可得——回傳多段 (date, qty)（庫存可供的部分在到期日、各計畫單可供的部分在可得日），"
   "往上算時此料件的計畫單也依子件到料日拆段；Off ＝ 整張單一個承諾日，計畫單等最後一個子件到齊才可用")
_k("SupplyStatus.AvailableDateLimit", "SupplyStatus.AvailableDateLimit", "promising", "order", "enum",
   ("CalcStart", "Now", "Due"), "CalcStart",
   "SupplyStatus", "available_date_limit", "promise", I, 3,
   "Earliest date a scheduled receipt in this status counts as available to promise (ATP): "
   "CalcStart = its StartDate (never before today), Now = today, Due = its DueDate only",
   "此狀態的在途單最早幾時算可承諾（ATP）：CalcStart ＝ 其 StartDate（不早於今天）、Now ＝ 今天、Due ＝ 只到到期日")
_k("OrderPriority.TwoDatePlanningRule", "OrderPriority.TwoDatePlanningRule", "promising", "order",
   "enum", ("Ignore", "UseRequestDate"), "Ignore",
   "OrderPriority", "two_date_planning_rule", "shape", I, 3,
   "UseRequestDate: a demand of this priority is planned to IndependentDemand.RequestDate when it "
   "is earlier than DueDate; late_days then counts days past the DueDate (the limit) and "
   "request_late_days days past the RequestDate (the target); Ignore: plan to DueDate",
   "UseRequestDate ＝ 此優先序的需求在 RequestDate 早於 DueDate 時以 RequestDate 為目標規劃；late_days 算超過 DueDate（上限）"
   "的天數、request_late_days 算超過 RequestDate（目標）的天數；Ignore ＝ 以 DueDate 規劃")
_k("IndependentDemand.RequestDate", "IndependentDemand.RequestDate / IndependentDemand.DueDate",
   "promising", "order", "date",
   None, None, "IndependentDemand", "RequestDate", "shape", I, 3,
   "Customer's requested date; planned to when OrderPriority.TwoDatePlanningRule = UseRequestDate "
   "and it is earlier than DueDate",
   "客戶需求日；OrderPriority.TwoDatePlanningRule ＝ UseRequestDate 且早於 DueDate 時以它規劃")
_k("PartType.SupplyAllocationRule", "PartType.SupplyAllocationRule", "promising", "part", "enum",
   ("ByAvailable", "ByMRPPlan"), "ByMRPPlan", "PartType", "supply_allocation_rule", "promise", P, 3,
   "Allocate supply to demand by availability or by the MRP plan",
   "供給依可用量或依 MRP 計畫分配給需求")
_k("PartType.OnTimeAllocationRule", "PartType.OnTimeAllocationRule", "promising", "part", "enum",
   ("Normal", "ImproveWithTolerance"), "Normal", "PartType", "on_time_allocation_rule", "promise",
   I, 3, "ImproveWithTolerance: after allotting, supply later than its demand's tolerance date "
   "(the GlobalSetting.ForecastCalendar interval of the due date plus "
   "Part.UnsatisfiedDemandTolerance intervals) is freed and handed out again -- to each "
   "unsatisfied demand the latest free supply still inside its tolerance, then the earliest free "
   "supply -- so more demands are on time; Normal: the allotment stands",
   "ImproveWithTolerance ＝ 分配完後，比需求容許日（到期日所在 ForecastCalendar 區間再加 Part.UnsatisfiedDemandTolerance 個區間）"
   "還晚的供給收回重分：先給每張未滿足需求容許日內最晚的空供給，再給最早的空供給，讓更多需求準時；Normal ＝ 分配不動")
_k("SupplyStatus.IncrementalSplit", "SupplyStatus.IncrementalSplit", "promising", "order", "enum",
   ("FromPart", "Off"), "Off", "SupplyStatus", "incremental_split", "promise", P, 3,
   "Split receipts when promising incrementally", "逐筆承諾時是否拆分在途單")
_k("Part.UnsatisfiedDemandTolerance", "Part.UnsatisfiedDemandTolerance", "promising", "part", "number",
   None, 0.0, "Part", "UnsatisfiedDemandTolerance", "promise", I, 3,
   "Forecast-calendar intervals after the due date's interval that supply may arrive in and "
   "still count as on time when PartType.OnTimeAllocationRule = ImproveWithTolerance",
   "PartType.OnTimeAllocationRule ＝ ImproveWithTolerance 時，到期日所在區間之後再幾個 ForecastCalendar 區間內到的供給仍算準時")
_k("GlobalSetting.ForecastCalendar", "PlanningCalendars.ForecastCalendar", "promising", "global", "enum",
   ("Everyday", "Week", "Month"), "Week", "GlobalSetting", "forecast_calendar", "promise", I, 3,
   "Interval Part.UnsatisfiedDemandTolerance counts in: a demand's tolerance date is the end of "
   "the interval holding its due date, that many intervals later (Everyday = days)",
   "Part.UnsatisfiedDemandTolerance 的計算區間：需求容許日 ＝ 到期日所在區間的最後一天再往後幾個區間（Everyday ＝ 以天計）")

# ---- sourcing (78.1): which Transfer rows an order hands its quantity to
_k("GlobalSetting.TransferSourceRule", "PartSource.Priority (the primary source supplies the order)",
   "sourcing", "global", "enum", ("All", "Primary"), "All", "GlobalSetting", "transfer_source_rule",
   "explode", I, 3,
   "All: a planned order hands its full quantity to every Transfer row of the node (pre-78 behaviour); "
   "Primary: only to the source that supplies the order (lowest Priority, effective on its due date "
   "with SourceEffectivity = Y) -- one supplying site, as Maestro sources it",
   "All ＝ 計畫單把全量推給節點上每一列 Transfer 來源（78 之前的行為）；Primary ＝ 只推給供應這張單的來源"
   "（Priority 最小者，SourceEffectivity ＝ Y 時取到期日有效者）——一張單一個供應站點，與 Maestro 相同")

# ---- pegging (64.4)
_k("GlobalSetting.PeggingDepth", "RR_Analytics_WhereConsumedForSupply_MaxLevel", "pegging", "global",
   "int", (0, 20), 0, "GlobalSetting", "pegging_depth", "global", I, 3,
   "Full-level pegging: how many BOM levels the supply-to-demand allocation is chained up to the "
   "top demand (WhereUsedDemand / WhereUsedSupply); 0 = only today's single peg per planned order",
   "全階 pegging：供給配到需求後沿展開往上串幾層到頂層需求（WhereUsedDemand／WhereUsedSupply）；0 ＝ 只保留今天每張計畫單的單一 peg")
_k("GlobalSetting.PeggingMaxLevel", "RR_Analytics_WhereConsumed_MaxLevel", "pegging",
   "global", "int", (0, 99), 0, "GlobalSetting", "pegging_max_level", "global", P, 3,
   "Vendor report parameter kept for reference; GlobalSetting.PeggingDepth is the switch the engine reads",
   "保留的廠商報表參數；引擎讀的是 GlobalSetting.PeggingDepth")
_k("GlobalSetting.PeggingHorizonDays", "RR_Analytics_WhereConsumed_EndDate", "pegging", "global",
   "int", (0, 3650), 0, "GlobalSetting", "pegging_horizon_days", "global", P, 3,
   "Days after today pegging reports cover; 0 = everything", "釘對報表涵蓋今天起幾天；0 ＝ 全部")

# ---- priority_allocation (64.2 / 64.3)
_k("OrderPriority.AllocationType", "OrderPriority.AllocationType", "priority_allocation", "order",
   "enum", ("FirstComeFirstServed", "FairShare", "EqualShare"), "FirstComeFirstServed",
   "OrderPriority", "allocation_type", "global", I, 3,
   "How the demands of this priority share a bucket's supply when it falls short (allocation pass, "
   "PartType.SupplyShareRule = Use): FirstComeFirstServed = in date order, FairShare = in "
   "proportion to the requested quantities, EqualShare = equal amounts up to each request",
   "同一桶供給不夠時此優先序的需求怎麼分（分配 pass，PartType.SupplyShareRule ＝ Use）：FirstComeFirstServed ＝ 依日期先到先得；"
   "FairShare ＝ 依需求量比例；EqualShare ＝ 平均分、不超過各自需求")
_k("GlobalSetting.AllocationBucket", "PlanningCalendars.AllocationCalendar", "priority_allocation", "global",
   "enum", ("week", "month"), "week", "GlobalSetting", "allocation_bucket", "global", I, 3,
   "Time bucket the allocation pass shares supply in (and Allotment.Bucket is dated by)",
   "分配 pass 以週或月為桶分供給（Allotment.Bucket 也依此桶）")
_k("PartType.SupplyShareRule", "PartType.SupplyShareRule", "priority_allocation", "part", "enum",
   ("Ignore", "Use"), "Ignore", "PartType", "supply_share_rule", "global", I, 3,
   "Use: parts of this type take part in allocation -- when a bucket's supply (carry-in, receipts "
   "and planned receipts dated in it) is short of its demand, the demands are cut per "
   "OrderPriority.AllocationType and the shortfall becomes an unmet event (not planned, not "
   "exploded); Ignore: every demand is planned in full",
   "Use ＝ 此型別料件參加分配——桶內供給（結轉＋在途＋落在桶內的計畫收料）不夠需求時，依 OrderPriority.AllocationType 削減需求，"
   "短缺記成 unmet 事件（不開計畫單、不展開）；Ignore ＝ 需求全額規劃")
_k("Part.SupplyShareFence", "Part.SupplyShareFence", "priority_allocation", "part", "int", (0, 3650), 0,
   "Part", "SupplyShareFence", "global", I, 3,
   "Days after today within which this part's buckets are allocated (PartType.SupplyShareRule = "
   "Use); later buckets are planned in full; 0 = no fence, the whole horizon is allocated",
   "PartType.SupplyShareRule ＝ Use 時只在今天起 N 天內的桶分配，之後的桶全額規劃；0 ＝ 無圍籬，整個期間都分配")
_k("PartType.AllotmentRule", "AllotmentOverrideType", "priority_allocation", "part", "enum",
   ("Ignore", "Cap", "Reserve"), "Ignore", "PartType", "allotment_rule", "global", I, 3,
   "How Allotment rows (customer, bucket, quantity) apply to parts of this type: Cap = a "
   "customer's demand above its allotment is unmet; Reserve = the allotment is served to the "
   "customer first and other customers share what is left; Ignore: allotments are not read",
   "Allotment 列（客戶、桶、數量）對此型別料件的作用：Cap ＝ 客戶需求超過配額的部分記 unmet；Reserve ＝ 配額先給該客戶，"
   "其他客戶只分剩餘；Ignore ＝ 不讀配額")
_k("IndependentDemand.OrderPriority", "IndependentDemand.OrderPriority / ScheduledReceipt.OrderPriority",
   "priority_allocation", "order", "int", (1, 99), 1, "IndependentDemand", "OrderPriority", "net", P, 3,
   "Priority class of the order (lower is more urgent); names the OrderPriority control row",
   "訂單優先序等級（數字小較急）；對應 OrderPriority 控制列")
_k("OrderPriority.AllocationRule", "OrderPriority.AllocationRule (EqualShare / FairShare)",
   "priority_allocation", "order",
   "enum", ("FirstComeFirstServed", "FairShare", "EqualShare"), "FirstComeFirstServed",
   "OrderPriority", "allocation_rule", "global", P, 3,
   "Vendor's second allocation rule kept for reference; OrderPriority.AllocationType is the switch the engine reads",
   "保留的廠商第二條分配規則；引擎讀的是 OrderPriority.AllocationType")
_k("OrderPriority.PeriodEffective", "OrderPriority.PeriodEffective", "priority_allocation", "order",
   "yn", None, "N", "OrderPriority", "period_effective", "net", P, 3,
   "Re-rank demands period by period instead of over the whole horizon",
   "是否逐期而非整個期間重排需求順位")
_k("OrderPriority.MaintainCommitments", "OrderPriority.MaintainCommitments", "priority_allocation",
   "order", "yn", None, "N", "OrderPriority", "maintain_commitments", "net", P, 3,
   "Keep supply already committed to these demands", "是否保留已承諾給這些需求的供給")
_k("OrderPriority.SchedulePriority", "OrderPriority.SchedulePriority", "scheduling", "order", "int",
   (0, 999), 0, "OrderPriority", "schedule_priority", "global", P, 3,
   "Rank used when loading constrained resources", "排入受限資源時的順位")
_k("PartType.DefaultPriority", "PartType.DefaultPriority", "priority_allocation", "part", "int",
   (1, 999), 1, "PartType", "default_priority", "net", P, 3,
   "Priority given to demands that carry none", "沒有優先序的需求預設優先序")
_k("DemandType.AllotmentOrder", "DemandType.AllotmentOrder", "priority_allocation", "order", "int",
   (0, 99), 0, "DemandType", "allotment_order", "net", P, 3,
   "Order in which demand types draw on allotted supply", "需求型別取用配額供給的順序")
_k("SupplyStatus.PrioritySource", "SupplyStatus.PrioritySource", "priority_allocation", "order",
   "enum", ("FromInput", "Highest", "Average", "WeightedAverage"), "FromInput",
   "SupplyStatus", "priority_source", "net", P, 3,
   "How a receipt's priority is derived from the demands it covers",
   "在途單的優先序如何由其覆蓋的需求推得")
_k("SupplyStatus.DemandTransformationRule", "SupplyStatus.DemandTransformationRule", "priority_allocation",
   "order", "enum", ("Ignore", "Respect"), "Ignore", "SupplyStatus", "demand_transformation_rule", "net", P, 3,
   "Whether receipts in this status respect transformed safety stock demand; not read yet",
   "此狀態的在途單是否尊重轉換後的安全庫存需求；引擎尚未讀")
_k("GlobalSetting.TransactionSequenceEnabled", "TransactionSequenceEnabled", "priority_allocation",
   "global", "yn", None, "N", "GlobalSetting", "transaction_sequence_enabled", "net", P, 3,
   "Break priority ties by arrival sequence", "同優先序時以到達順序決定")
_k("Part.AllocationMultiple", "Part.AllocationMultiple", "priority_allocation", "part", "number", None, 0.0,
   "Part", "AllocationMultiple", "global", P, 3,
   "Allocated quantities are rounded to a multiple of this; not read yet", "分配量取到此倍數；引擎尚未讀")

# ---- pooling (64.3)
_k("PartType.PoolRule", "MUEPoolNettingType.PoolRule", "pooling", "part", "enum",
   ("Ignore", "Net"), "Ignore", "PartType", "pool_rule", "net", I, 3,
   "Net: the node's demand and supply are netted per inventory pool (IndependentDemand / OnHand / "
   "ScheduledReceipt.Pool, blank = Part.Pool, the default pool), each pool raising its own "
   "planned orders; safety stock belongs to the default pool; Ignore: one balance",
   "Net ＝ 節點的供需依庫存池各自淨算（IndependentDemand／OnHand／ScheduledReceipt.Pool，空白 ＝ Part.Pool 即預設池），"
   "每池自己開計畫單；安全庫存屬預設池；Ignore ＝ 合成一個結存")
_k("PartType.PoolFlowToCommon", "MUEPoolNettingType.PoolFlowToCommon", "pooling", "part", "enum",
   ("Ignore", "Net"), "Ignore", "PartType", "pool_flow_to_common", "net", I, 3,
   "Net: a pool's shortage first draws on the default (common) pool's balance above its safety "
   "target before raising an order; Ignore: pools never borrow",
   "Net ＝ 池不夠時先吃預設（公共）池高於安全目標的結存，再開單；Ignore ＝ 池之間不互借")
_k("Part.Pool", "PartSource.Pool", "pooling", "part", "text", None, "",
   "Part", "Pool", "net", I, 3,
   "Default pool of this part: where rows with a blank Pool, dependent demand and planned orders "
   "are netted (PartType.PoolRule = Net); blank = the common pool",
   "此料的預設池：Pool 空白的列、相依需求與計畫單在此淨算（PartType.PoolRule ＝ Net）；空白 ＝ 公共池")
_k("IndependentDemand.Pool", "Allocation.Pool", "pooling", "order", "text", None, "",
   "IndependentDemand", "Pool", "net", I, 3,
   "Inventory pool this demand draws on (PartType.PoolRule = Net); blank = the part's default pool",
   "此需求吃哪個庫存池（PartType.PoolRule ＝ Net）；空白 ＝ 料件預設池")
_k("OnHand.Pool", "ScheduledReceipt.InputPool", "pooling", "part", "text", None, "",
   "OnHand", "Pool", "net", I, 3,
   "Inventory pool this on-hand row belongs to (PartType.PoolRule = Net); blank = the part's default pool",
   "此庫存列屬哪個池（PartType.PoolRule ＝ Net）；空白 ＝ 料件預設池")
_k("ScheduledReceipt.Pool", "ScheduledReceipt.InputPool", "pooling", "order", "text", None, "",
   "ScheduledReceipt", "Pool", "net", I, 3,
   "Inventory pool this receipt lands in (PartType.PoolRule = Net); blank = the part's default pool",
   "此在途單進哪個池（PartType.PoolRule ＝ Net）；空白 ＝ 料件預設池")
_k("PartType.PoolSafetyStockRule", "MUEPoolNettingType.SafetyStockRule", "pooling", "part", "enum",
   ("Common", "ByPool", "Ignore"), "Common", "PartType", "pool_safety_stock_rule", "net", P, 3,
   "Which pool carries the safety stock; the engine keeps it in the default pool for now",
   "安全庫存歸哪個池；引擎目前固定放預設池")

# ---- attributes (section 74)
_k("PartType.AttributeRule", "MUEPoolNettingType.AttributeRule", "attributes", "part", "enum",
   ("Ignore", "Net"), "Ignore", "PartType", "attribute_rule", "net", I, 4,
   "Net: supply of parts of this type is allotted by attribute -- a demand matching an enabled "
   "AttributeMap rule only takes on-hand, receipts and part sources whose attributes satisfy the rule, "
   "demands with fewer choices first; Ignore: attributes are carried down but not checked",
   "Net ＝ 此型別料件依屬性分配供給：符合已啟用 AttributeMap 規則的需求只能用屬性合格的庫存、在途與來源，選擇少的需求先拿；"
   "Ignore ＝ 屬性照樣往下傳，但不檢查")
_k("PartType.AttributeExcessRule", "MUEPoolNettingType.AttributeExcessRule", "attributes", "part", "enum",
   ("Ignore", "Use"), "Ignore", "PartType", "attribute_excess_rule", "net", I, 4,
   "Who may use the lot-sizing excess of a planned order raised for an attributed demand: Ignore = "
   "only demands with the same attributes; Use = any demand the source's attributes qualify for",
   "為某屬性需求開的計畫單，批量多出來的量誰能用：Ignore ＝ 只有同屬性的需求；Use ＝ 來源屬性合格的任何需求")
_k("PartType.AttributeFlowToCommon", "MUEPoolNettingType.AttributeFlowToCommon", "attributes", "part", "enum",
   ("Ignore", "Forecast"), "Ignore", "PartType", "attribute_flow_to_common", "shape", I, 4,
   "With attribute forecast consumption: Forecast = actuals that used up the forecast of their own "
   "attributes go on to consume the common (unattributed) forecast; Ignore = they stop",
   "依屬性沖銷預測時：Forecast ＝ 吃完同屬性預測的實單再去吃公共（無屬性）預測；Ignore ＝ 到此為止")
_k("AttributeMapType.SupplySelection", "AttributeMapType.SupplySelection", "attributes", "global", "yn",
   None, "Y", "AttributeMapType", "supply_selection", "net", I, 4,
   "Rules of this type restrict which supply a matching demand may take",
   "此型別的規則限制符合的需求能拿哪些供給")
_k("AttributeMapType.ForecastConsumption", "AttributeMapType.ForecastConsumption", "attributes", "global", "yn",
   None, "N", "AttributeMapType", "forecast_consumption", "shape", I, 4,
   "Rules of this type restrict forecast consumption: a forecast is only consumed by actuals with the "
   "same attribute values (parts with PartType.AttributeRule = Net)",
   "此型別的規則限制預測沖銷：預測只被同屬性值的實單沖（PartType.AttributeRule ＝ Net 的料）")
_k("AttributeMap.Enabled", "AttributeMap.Enabled", "attributes", "global", "yn", None, "Y",
   "AttributeMap", "Enabled", "net", I, 4,
   "N switches the rule off (blank = on)", "N ＝ 關閉此規則（空白 ＝ 開）")
_k("AttributeMap.Weight", "AttributeMap.Weight", "attributes", "global", "number", None, 0.0,
   "AttributeMap", "Weight", "net", I, 4,
   "Overrides the rule's calculated weight (0 = calculated: 1 for one value, 1/n for a list, 0.5 for a "
   "comparison or range, 0.25 for a negation); demands with a higher total weight take supply first",
   "覆寫規則的計算權重（0 ＝ 自動：單值 1、清單 1/n、比較或範圍 0.5、否定 0.25）；總權重高的需求先拿供給")
_k("IndependentDemand.Attribute1", None, "attributes", "order", "text", None, "",
   "IndependentDemand", "Attribute1", "net", I, 4,
   "Generic demand attribute an AttributeMap rule may name (FromAttributeName = Attribute1)",
   "通用需求屬性欄，AttributeMap 規則可指名（FromAttributeName ＝ Attribute1）")
_k("OnHand.Attribute1", None, "attributes", "part", "text", None, "",
   "OnHand", "Attribute1", "net", I, 4,
   "Generic supply attribute of the inventory row (ToAttributeName = Attribute1); blank matches any demand",
   "庫存列的通用供給屬性（ToAttributeName ＝ Attribute1）；空白 ＝ 任何需求都可用")
_k("ScheduledReceipt.Attribute1", None, "attributes", "order", "text", None, "",
   "ScheduledReceipt", "Attribute1", "net", I, 4,
   "Generic supply attribute of the receipt (ToAttributeName = Attribute1); blank matches any demand",
   "在途單的通用供給屬性（ToAttributeName ＝ Attribute1）；空白 ＝ 任何需求都可用")
_k("PartSource.Attribute1", None, "attributes", "partsource", "text", None, "",
   "PartSource", "Attribute1", "net", I, 4,
   "Generic supply attribute of the source (ToAttributeName = Attribute1): planned orders for an "
   "attributed demand come from the first source, by Priority, whose attributes qualify",
   "來源的通用供給屬性（ToAttributeName ＝ Attribute1）：屬性需求的計畫單取 Priority 最前且屬性合格的來源")

# ---- mls (64.5)
_k("MultiLevelSearchRule.ProcessingRule", "MultiLevelSearchRule.ProcessingRule", "mls", "part", "enum",
   ("Ignore", "Use"), "Ignore", "MultiLevelSearchRule", "processing_rule", "global", I, 3,
   "Use: for a late top-level demand of a part naming this rule the multi-level search tries, in a "
   "CTP-style branch each, to release the late order at the earliest feasible date (waiving its "
   "fence / deferral), to borrow from a substitute part, or to use the second-priority source, and "
   "keeps the action with the smallest lateness (MlsDecision); Ignore: no search",
   "Use ＝ 指名此規則的料件若有頂層需求遲交，多層搜尋逐一在 CTP 式分支試算：把遲交單提前到最早可行日（不受圍籬／推遲）、改借替代料、"
   "改用第二順位來源，取遲交天數最小者（MlsDecision）；Ignore ＝ 不搜尋")
_k("MultiLevelSearchRule.SynchronizationRule", "MultiLevelSearchRule.SynchronizationRule", "mls", "part",
   "enum", ("PlanToDueDate", "PlanToAvailableDate"), "PlanToDueDate",
   "MultiLevelSearchRule", "synchronization_rule", "net", I, 3,
   "PlanToAvailableDate: a planned order of a searched part (ProcessingRule = Use) that is late "
   "because its release is clamped at today is dated on the day it can really arrive (release + "
   "lead time) instead of the need date, late_days unchanged; PlanToDueDate: dated on the need date",
   "PlanToAvailableDate ＝ 搜尋料件（ProcessingRule ＝ Use）因下料日撞到今天而遲交的計畫單改以真正可得日（下料＋前置）為收料日，"
   "late_days 不變；PlanToDueDate ＝ 收料日仍為需求日")
_k("GlobalSetting.MlsCandidates", "MultiLevelSearchRule.PartSourceLimit", "mls", "global", "int", (1, 50), 6,
   "GlobalSetting", "mls_candidates", "global", I, 3,
   "Most candidate actions the multi-level search evaluates per late demand (in the order release "
   "early, substitute, alternate source)",
   "多層搜尋每筆遲交需求最多試算幾個候選（順序：提前下料、替代料、第二來源）")
_k("GlobalSetting.MlsMaxDemands", "MultiLevelSearchRule.LoggingRule", "mls", "global", "int", (0, 100000), 200,
   "GlobalSetting", "mls_max_demands", "global", I, 3,
   "Most late top-level demands the multi-level search processes per plan (worst lateness first); "
   "the rest are left as they are",
   "多層搜尋每次規劃最多處理幾筆遲交頂層需求（最遲者優先）；其餘不動")
_k("MultiLevelSearchRule.SourceEffectivityRule", "MultiLevelSearchRule.SourceEffectivityRule", "mls", "part",
   "enum", ("DueDate", "DueDateAndLater", "PlannedAvailableDate", "AvailableDate"), "DueDate",
   "MultiLevelSearchRule", "source_effectivity_rule", "global", I, 3,
   "DueDate: an alternate-source candidate must be effective on the bottleneck's need date; the other "
   "values also accept sources that only become effective after it (the trial shows the lateness)",
   "DueDate ＝ 替代來源候選必須在瓶頸的需求日有效；其餘值 ＝ 需求日之後才生效的來源也列入（試算會反映遲交）")
_k("MultiLevelSearchRule.FutureAvailability", "MultiLevelSearchRule.FutureAvailability", "mls", "part",
   "enum", ("Plan", "Ignore"), "Plan", "MultiLevelSearchRule", "future_availability", "global", I, 3,
   "Ignore: the search only uses existing supply (release early, substitute) and never proposes an "
   "alternate source, which would mean new planned orders; Plan: all candidates",
   "Ignore ＝ 搜尋只用既有供給（提前下料、替代料），不提替代來源（那等於開新單）；Plan ＝ 全部候選")
_k("MultiLevelSearchRule.ShortTermExcess", "MultiLevelSearchRule.ShortTermExcess", "mls", "part",
   "enum", ("Allow", "Reduce"), "Allow", "MultiLevelSearchRule", "short_term_excess", "global", P, 3,
   "Whether the search may leave short-term excess behind; not read yet",
   "搜尋可否留下短期多餘；引擎尚未讀")
_k("MultiLevelSearchRule.ScheduledSupplyRule", "MultiLevelSearchRule.ScheduledSupplyRule", "mls", "part",
   "enum", ("PreferOnHand", "EqualToOnHand"), "PreferOnHand", "MultiLevelSearchRule", "scheduled_supply_rule",
   "global", P, 3,
   "Whether on hand is preferred over scheduled receipts when searching; not read yet",
   "搜尋時在手是否優先於在途；引擎尚未讀")
_k("MultiLevelSearchRule.LoggingRule", "MultiLevelSearchRule.UnsatisfiedDemandLoggedQuantityRule", "mls", "part",
   "enum", ("None", "UnsatisfiedDemand"), "None", "MultiLevelSearchRule", "logging_rule", "global", I, 3,
   "UnsatisfiedDemand: every searched demand's decision row records each candidate tried and its trial "
   "lateness (MlsDecision.trials, calculated table MLSActivity); None: only the chosen action",
   "UnsatisfiedDemand ＝ 每筆搜尋過的需求在決策列記下每個候選與試算遲交天數（MlsDecision.trials、計算表 MLSActivity）；None ＝ 只記選中的動作")
_k("GlobalSetting.MultiLevelSearchRule", "MultiLevelSearchRule.ProcessingRule", "mls", "global",
   "enum", ("PerPart", "Use", "Ignore"), "PerPart", "GlobalSetting", "multi_level_search_rule", "global", I, 3,
   "Engine-wide switch over the multi-level search: PerPart reads each part's "
   "MultiLevelSearchRule.ProcessingRule; Use searches every part with top-level demand; Ignore searches none",
   "多層搜尋的全域開關：PerPart ＝ 看每個料件的 MultiLevelSearchRule.ProcessingRule；Use ＝ 有頂層需求的料件全部搜尋；Ignore ＝ 全部不搜")
_k("GlobalSetting.MLSSynchronizationRule", "MultiLevelSearchRule.SynchronizationRule", "mls",
   "global", "enum", ("PlanToDueDate", "PlanToAvailableDate"), "PlanToDueDate",
   "GlobalSetting", "mls_synchronization_rule", "global", P, 3,
   "Vendor-level switch kept for reference; the engine reads MultiLevelSearchRule.SynchronizationRule per part",
   "保留的全域開關；引擎讀的是每個料件的 MultiLevelSearchRule.SynchronizationRule")
_k("GlobalSetting.MLSPartSourceLimit", "MultiLevelSearchRule.PartSourceLimit", "mls", "global",
   "int", (0, 10000), 0, "GlobalSetting", "mls_part_source_limit", "global", I, 3,
   "Most alternate-source candidates the search lists per bottleneck (ranked Priority, "
   "MLSPreTargetSequence, SecondaryPriority, EffectiveInDate, id); 0 = no limit besides MlsCandidates",
   "每個瓶頸最多列幾個替代來源候選（依 Priority、MLSPreTargetSequence、SecondaryPriority、EffectiveInDate、id 排序）；0 ＝ 只受 MlsCandidates 限制")
_k("OrderPriority.MLSAllocationRule", "OrderPriority.MLSAllocationRule", "mls", "order", "enum",
   ("FirstComeFirstServed", "Fairshare"), "FirstComeFirstServed",
   "OrderPriority", "mls_allocation_rule", "global", P, 3,
   "How the multi-level search shares material among this priority",
   "多層搜尋在此優先序內如何分配物料")
_k("PartSource.SecondaryPriority", "PartSource.SecondaryPriority", "mls", "partsource", "int", (0, 99), 0,
   "PartSource", "SecondaryPriority", "global", I, 3,
   "Tie-break among alternate-source candidates of equal Priority and MLSPreTargetSequence "
   "(lower first)",
   "替代來源候選在 Priority 與 MLSPreTargetSequence 相同時的次順位（小者先）")
_k("PartSource.MLSPreTargetSequence", "PartSource.MLSPreTargetSequence", "mls", "partsource", "int", (0, 99), 0,
   "PartSource", "MLSPreTargetSequence", "global", I, 4,
   "Rank among alternate-source candidates of equal Priority, before SecondaryPriority (lower first)",
   "替代來源候選在 Priority 相同時的排序，先於 SecondaryPriority（小者先）")
_k("GlobalSetting.MlsDepth", None, "mls", "global", "int", (1, 10), 1,
   "GlobalSetting", "mls_depth", "global", I, 4,
   "Search rounds per late demand: each round takes the best action at the demand's current worst "
   "bottleneck, then looks at the demand again and, still late, moves to the next bottleneck",
   "每筆遲交需求搜尋幾輪：每輪在目前最晚的瓶頸選最佳動作，寫入後重看，還遲就往下一個瓶頸")
_k("GlobalSetting.MlsLatenessTolerance", None, "mls", "global", "int", (0, 3650), 0,
   "GlobalSetting", "mls_lateness_tolerance", "global", I, 4,
   "Days a searched top-level demand of a DemandType with PlanningRule = Partial may still be late "
   "after the search; later than that, it is left unsatisfied",
   "PlanningRule ＝ Partial 的頂層需求搜尋後最多可遲幾天；超過就放棄（未滿足）")

# ---- kanban and the days-supply rule (64.6; hosted on OrderPolicy / PartSource)
_k("PartSource.KanbanBinQty", "SourceKanban.BinQty", "order_policy", "partsource", "number", None,
   0.0, "PartSource", "KanbanBinQty", "net", I, 3,
   "Quantity of one kanban bin: with OrderPolicy.MaximumUsage = Kanban every planned order is one "
   "bin (shortages are rounded up to whole bins); 0 = no kanban",
   "一個看板箱的量：OrderPolicy.MaximumUsage ＝ Kanban 時每張計畫單就是一箱（缺口向上取整箱）；0 ＝ 不套看板")
_k("PartSource.KanbanBins", "SourceKanban.Bins", "order_policy", "partsource", "int", (0, 999), 0,
   "PartSource", "KanbanBins", "net", I, 3,
   "Number of kanban bins: scheduled receipts plus planned orders never exceed KanbanBinQty x "
   "KanbanBins; a shortage beyond the cap is recorded as exception kanban (not supply, not exploded); "
   "0 = no cap",
   "看板箱數：在途＋計畫總量不超過 KanbanBinQty × KanbanBins，超過上限的缺口記成例外 kanban（不是供給、不展開）；0 ＝ 不設上限")
_k("OrderPolicy.DaysSupplyRule", "DaysSupplyPolicy.DaysSupplyRule", "order_policy", "partsource", "enum",
   ("FromDemand", "ByPeriod"), "FromDemand", "OrderPolicy", "days_supply_rule", "net", I, 3,
   "How OrderPolicy.DaysSupply merges shortages: FromDemand = the window starts at the shortage "
   "(the next N days); ByPeriod = fixed N-day periods counted from today, one order per period",
   "OrderPolicy.DaysSupply 怎麼併單：FromDemand ＝ 視窗從缺口日起算（往後 N 天）；ByPeriod ＝ 自今天起固定 N 天一期，每期一張")
_k("OrderPolicy.KanbanBins", "SourceKanban.Bins", "order_policy", "partsource", "int", (0, 999), 0,
   "OrderPolicy", "kanban_bins", "net", P, 3,
   "Policy-level bin count kept for reference; the engine reads PartSource.KanbanBins",
   "政策層看板箱數，保留；引擎讀的是 PartSource.KanbanBins")
_k("OrderPolicy.KanbanBinQty", "SourceKanban.BinQty", "order_policy", "partsource", "number", None,
   0, "OrderPolicy", "kanban_bin_qty", "net", P, 3,
   "Policy-level bin quantity kept for reference; the engine reads PartSource.KanbanBinQty",
   "政策層每箱數量，保留；引擎讀的是 PartSource.KanbanBinQty")

# ---- global
_k("GlobalSetting.TimeUnitBucketDays", "Time Unit bucket days after run date", "global", "global",
   "int", (0, 3650), 0, "GlobalSetting", "time_unit_bucket_days", "balance", P, 1,
   "Days after today that are bucketed daily before switching to coarser buckets",
   "今天起幾天內用日桶，之後改粗桶")


# ============================================================================
# derived views (data/registry.py builds CONTROL_SCHEMA / ENUMS / GOVERNS from these)
# ============================================================================

# ---- v19 (section 69): TM32 x BOP
_k("BopPolicy.SplitLevel", None, "global", "global", "int", (1, 3), 1,
   "BopPolicy", "split_level", "load", I, 0,
   "How many BOP levels the stage nodes of this rule are split into at load: 1 keeps the PDM "
   "L1 nodes, 2 / 3 generate finer segment nodes (suffix _L1_L2[_L3], adjacent repeats merged)",
   "載入時這條規則的段節點拆到第幾層：1 ＝ PDM 給的 L1 節點；2／3 ＝ 依 L2／L3 產生更細的段節點（後綴 _L1_L2[_L3]，相鄰重複合併）")
_k("BopPolicy.AltRule", None, "sourcing", "global", "enum", ("Default", "Ratio"), "Default",
   "BopPolicy", "alt_rule", "load", P, 0,
   "Default: the stage takes one route (AltDefault, else the first); Ratio: the alternative routes "
   "split the quantity by ratio (planned)",
   "Default ＝ 走一條途程（AltDefault，否則第一條）；Ratio ＝ 替代途程依比例分攤（規劃中）")
_k("BopPolicy.AltDefault", None, "sourcing", "global", "text", None, "",
   "BopPolicy", "alt_default", "load", I, 0,
   "Route name (BopSegment.Route) the stage follows when a seq has alternatives; blank = the first",
   "同一 seq 有替代途程時走哪一條（BopSegment.Route 的值）；空白 ＝ 第一條")
_k("SiteMap.Site", None, "sourcing", "site", "text", None, "",
   "SiteMap", "site", "load", I, 0,
   "Site.Value the stage nodes of this BOP site type are created at; blank = the site type "
   "in upper case (INHOUSE / OSAT; All -> INHOUSE)",
   "此站點型別的段節點建在哪個廠區；空白 ＝ 站點型別大寫（INHOUSE／OSAT；All → INHOUSE）")


def knobs_for_table(table):
    return [k for k in KNOBS.values() if k.table == table]


# Column order of the pre-v14 tables is kept exactly as it was (the registry
# groups knobs by family, the tables group them by meaning); columns not listed
# here follow in registration order.
_LEGACY_ORDER = {
    "ProductGroup": ("orders_count", "orders_consume", "forecast_categories",
                     "ceiling_categories", "onhand_types", "fe_types", "wip_types",
                     "sr_ignore_types", "planned_count", "horizon_months"),
}


def control_schema():
    """{control table: [columns]} -- id, value, the knob columns, and
    description (right after value for ProductGroup)."""
    out = {}
    for name, meta in CONTROL_TABLES.items():
        cols = ["id", "value"]
        if meta.description_first:
            cols.append("description")
        knob_cols = [k.column for k in knobs_for_table(name)]
        first = [c for c in _LEGACY_ORDER.get(name, ()) if c in knob_cols]
        cols.extend(first + [c for c in knob_cols if c not in first])
        if not meta.description_first:
            cols.append("description")
        out[name] = cols
    return out


def enums():
    """{(table, column): [allowed values]} for every enum / yn knob on a control table."""
    out = {}
    for k in KNOBS.values():
        if k.table in CONTROL_TABLES and k.kind in ("enum", "yn"):
            out[(k.table, k.column)] = k.allowed()
    return out


def governs():
    return {name: [tuple(p) for p in meta.governs] for name, meta in CONTROL_TABLES.items()}


def seed_defaults(table):
    """{column: stored default} of a control table's knob columns."""
    return {k.column: k.default for k in knobs_for_table(table)}


def counts():
    out = {s: 0 for s in STATUSES}
    for k in KNOBS.values():
        out[k.status] += 1
    return out


def by_family():
    """[{id, en, zh, knobs: [KnobSpec...], counts: {...}}] in FAMILIES order."""
    out = []
    for fam in FAMILIES:
        ks = [k for k in KNOBS.values() if k.family == fam["id"]]
        c = {s: 0 for s in STATUSES}
        for k in ks:
            c[k.status] += 1
        out.append({**fam, "knobs": ks, "counts": c})
    return out


def find(name):
    return KNOBS.get(name)
