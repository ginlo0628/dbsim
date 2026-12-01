"""Three-layer table registry.

The split is borrowed from Kinaxis, the schema is not. What makes the pattern
worth copying is the middle layer: when behaviour lives in *control rows* a
planner changes a setting, and when it lives in code a consultant changes the
code. This project exists because of the second failure mode.

  input       master data streamed from upstream. The bulk of memory, read-only
              here, thrown away on restart (production would re-feed it).
  control     the handful of rows WE maintain. Tiny, editable, persisted, and
              the only thing that decides how the engine behaves.
  calculated  engine output. Never stored -- recomputing it is cheaper than
              keeping a second copy consistent.
"""

from data import knobs as _knobs

# section 61.3 (v14): the control schema, its enums, what each table governs
# and the seed defaults are GENERATED from the knob registry (data/knobs.py).
# PartType / DemandType / BOMType are section 22, ForecastCategory and
# ConversionPolicy section 55, ProductGroup section 60; OrderPolicy, SupplyType,
# SupplyStatus, SafetyStockPolicy, OrderPriority and GlobalSetting are v14
# tables whose wave-1 columns the engine reads since v15 (section 62).
CONTROL_SCHEMA = _knobs.control_schema()
ENUMS = _knobs.enums()
# Where each control table's governed value is found in the input data.
GOVERNS = _knobs.governs()
SINGLE_ROW_ID = _knobs.SINGLE_ROW_ID

# §60.2 defaults of a ProductGroup row. Every value here reproduces the v12
# behaviour, so a seeded (or missing) profile changes no number.
PRODUCT_GROUP_DEFAULTS = _knobs.seed_defaults("ProductGroup")
PRODUCT_GROUP_LIST_COLS = ("forecast_categories", "ceiling_categories", "onhand_types",
                           "fe_types", "wip_types", "sr_ignore_types")
PRODUCT_GROUP_DEFAULT_ID = "default"
PRODUCT_GROUP_DESC = "Example group; decide per group"

# §60.5 example profiles: the executable subset of the user document's matrix.
# Columns not listed stay at PRODUCT_GROUP_DEFAULTS.
_FE_ALL = "FECASD,FEJD,FERHJD,FENonBookedCASD"
PRODUCT_GROUP_EXAMPLE = {
    "CoWoS-S": {"orders_count": "Y", "orders_consume": "Y", "forecast_categories": "JD_Current",
                "fe_types": "FENonBookedCASD", "planned_count": "N"},
    "CoWoS-L": {"orders_count": "Y", "orders_consume": "Y",
                "forecast_categories": "JD_Current,RHJD_Current", "fe_types": "FECASD",
                "planned_count": "Y"},
    "SoIC": {"orders_count": "Y", "orders_consume": "Y", "forecast_categories": "JD_Current",
             "fe_types": "", "sr_ignore_types": _FE_ALL, "planned_count": "Y"},
    "MI450": {"orders_count": "Y", "orders_consume": "Y", "forecast_categories": "JD_Current",
              "fe_types": "FENonBookedCASD", "planned_count": "N"},
    "SAGGITA": {"orders_count": "N", "forecast_categories": "JD_Current", "fe_types": "FECASD",
                "planned_count": "N"},
    "SOTRA": {"orders_count": "N", "forecast_categories": "JD_Current", "fe_types": "",
              "sr_ignore_types": _FE_ALL, "planned_count": "Y"},
}


def split_list(value):
    """A comma-separated control cell -> lower-cased, trimmed tokens (§60.2:
    list columns match case-insensitively and ignore whitespace). None / ""
    -> empty tuple."""
    if value is None:
        return ()
    if isinstance(value, (list, tuple, set)):
        parts = value
    else:
        parts = str(value).split(",")
    out = []
    for p in parts:
        t = str(p).strip().lower()
        if t and t not in out:
            out.append(t)
    return tuple(out)


def drop_rows(table, idxs):
    """Remove committed rows of a small control table in place: the columns
    are re-packed and the id index rebuilt, so row indices after the first
    dropped one shift. Only for the base layer before any scenario or planner
    reads the table (apply_saved_control at load time). Returns the count."""
    dead = {i for i in idxs if 0 <= i < table.n}
    if not dead:
        return 0
    keep = [i for i in range(table.n) if i not in dead]
    for c in table.colnames:
        col = table.cols[c]
        table.cols[c] = [col[i] for i in keep]
    table.n = len(keep)
    table.next_idx = table.n
    table.id_index = {}
    ids = table.cols.get("id")
    if ids is not None:
        for i, v in enumerate(ids):
            if v is not None:
                table.id_index[v] = i
    return len(dead)


def product_group_row(gid, values=None, description=None):
    """A complete ProductGroup row: defaults overlaid with ``values``."""
    row = {"id": gid, "value": gid, **PRODUCT_GROUP_DEFAULTS}
    for k, v in (values or {}).items():
        if k in PRODUCT_GROUP_DEFAULTS:
            row[k] = v
    row["description"] = description if description is not None else (
        "Fallback profile: every node without a group (v12 behaviour)"
        if gid == PRODUCT_GROUP_DEFAULT_ID else PRODUCT_GROUP_DESC)
    return row

# §55 defaults of the one ConversionPolicy row (from the registry)
POLICY_DEFAULTS = _knobs.seed_defaults("ConversionPolicy")

# §55 ForecastCategory seeds: (category, role, consumes the ceiling, description)
FORECAST_CATEGORY_SEEDS = (
    ("JD_Current", "demand", "Y", "Joint demand plan, current version: planned as demand"),
    ("RHJD_Current", "demand", "Y", "Rolling-horizon JD, current version: planned as demand"),
    ("BASECASD_Current", "ceiling", "N", "Base CASD, current version: the monthly ceiling"),
    ("CD_Current", "demand", "Y", "Customer demand, current version: planned as demand"),
    ("JD_Original", "ignore", "N", "Original JD: kept for reference, not planned"),
)

CALCULATED = ["PlannedOrder", "NodePlan", "CASD", "Shortage", "DependentDemand", "CapacityLoad",
              # section 64 (v17): promising, allocation and full-level pegging output
              "ATP", "Allocation", "WhereUsedDemand", "WhereUsedSupply",
              # section 74 / 75: attribute allotment and the MLS activity log
              "AttributeAllotment", "MLSActivity",
              # section 78: the bottom-up availability pass and owner-filtered pegging
              "CTPDemand", "CTPPlannedOrder", "SupplyDemand", "WhereConsumedForDemand", "LateSupply",
              "WhereConsumed",
              # section 79: rescheduled receipts, constraint capacity inside the availability pass
              "RescheduleRecommendation", "CTPCapacity"]

LAYERS = {
    "input": {
        "zh": "輸入層", "en": "Input",
        "desc": "上游系統餵進來的主檔與交易資料。量最大，但在這裡唯讀，重啟就重來。",
        "desc_en": "Master and transactional data fed from upstream systems. The largest volume, "
                   "read-only here, reloaded on restart.",
        "persist": "只放記憶體", "persist_en": "memory only",
    },
    "control": {
        "zh": "控制層", "en": "Control",
        "desc": "我們自己在系統裡維護的行為設定。列數極少，卻決定引擎怎麼算；常駐保存。",
        "desc_en": "Behaviour settings maintained in this system. Very few rows, but they decide "
                   "how the engine plans; persisted.",
        "persist": "存檔，重啟還在", "persist_en": "saved, survives a restart",
    },
    "calculated": {
        "zh": "計算層", "en": "Calculated",
        "desc": "引擎算出來的結果，要看的時候才物化成表。不落地，重算比同步便宜。",
        "desc_en": "Engine output, materialised as tables on demand. Not stored: recomputing is "
                   "cheaper than keeping a copy in sync.",
        "persist": "不儲存，即時重算", "persist_en": "not stored, recomputed on demand",
    },
    # section 67: tables a user saves from a query over the other three layers;
    # not part of the SCHEMA, materialised on read (see data/derived.py)
    "derived": {
        "zh": "衍生層", "en": "Derived",
        "desc": "使用者把輸入／控制／計算表 join、過濾、聚合後存成的中間層資料表。讀取時才物化；"
                "可以跟著資料更新（auto）或凍結成快照（manual），也可以灌回某張輸入表讓引擎吃到。",
        "desc_en": "Intermediate tables a user saves from joining, filtering and aggregating input, "
                   "control or calculated tables. Materialised on read; either follows the data (auto) "
                   "or is frozen as a snapshot (manual), and can be published back into an input table "
                   "for the engine.",
        "persist": "定義存檔；manual 另存快照", "persist_en": "definition saved; manual also keeps a snapshot",
    },
}

_SOURCE_EN = {"上游系統": "Upstream systems", "系統內維護": "Maintained in this system",
              "系統內維護（自訂表）": "Maintained in this system (custom table)",
              "引擎計算": "Engine output", "客戶／AM": "Customers / Account Managers",
              "Demand Conversion": "Demand Conversion"}


def _input(zh, desc, en, desc_en, source="上游系統", key="id", spec=None, note=None,
           note_en=None, whatif_columns=None):
    # whatif_columns: None = every column may be changed in a scenario; a list
    # restricts what-if edits to those columns (§55 DemandAllocation).
    return {"layer": "input", "zh": zh, "desc": desc, "en": en, "desc_en": desc_en,
            "source": source, "source_en": _SOURCE_EN.get(source, source),
            "editable": False, "persisted": False, "key": key,
            "spec": spec, "note": note, "note_en": note_en,
            "whatif_columns": list(whatif_columns) if whatif_columns else None}


def _control(zh, desc, en, desc_en, key="id"):
    # Stored tables always key on "id" (CONTRACTS.md §1). Control rows are
    # seeded with id == value, so the governed value stays human-readable.
    return {"layer": "control", "zh": zh, "desc": desc, "en": en, "desc_en": desc_en,
            "source": "系統內維護", "source_en": _SOURCE_EN["系統內維護"],
            "editable": True, "persisted": True, "key": key,
            "spec": None, "note": "規格的控制表有約 70 張，這裡做了 12 張；每一欄是哪一波、引擎讀不讀，見 Algorithms 頁",
            "note_en": "The vendor spec has about 70 control tables; twelve exist here. The "
                       "Algorithms page says per column which wave reads it",
            "whatif_columns": None}


def _calc(zh, desc, en, desc_en, key="node", spec=None):
    return {"layer": "calculated", "zh": zh, "desc": desc, "en": en, "desc_en": desc_en,
            "source": "引擎計算", "source_en": _SOURCE_EN["引擎計算"],
            "editable": False, "persisted": False, "key": key,
            "spec": spec, "note": None, "note_en": None, "whatif_columns": None}


TABLES = {
    # ---- input（表名與欄名皆取自廠商 Data Spec）----
    "Site": _input("廠區主檔", "廠區代號、區域與型別",
                   "Sites", "Site code, region and type", spec="Core::Site"),
    "Calendar": _input("行事曆", "工作日定義",
                       "Calendars", "Working-day definitions", spec="Core::Calendar",
                       note="GlobalSetting.LeadTimeCalendar 或 Site.Calendar 指名時，前置以該行事曆的工作日倒推；"
                            "否則當日曆日相減",
                       note_en="Named by GlobalSetting.LeadTimeCalendar or Site.Calendar, lead times are "
                               "counted in its working days; otherwise they are calendar days"),
    "Part": _input("料號主檔", "一列是一個 Name@Site，也就是相依圖的一個節點",
                   "Parts", "One row per Name@Site, i.e. one node of the dependency graph",
                   spec="Mfg::Part",
                   note="規格的 SafetyStockPolicy 是參照控制表；這裡簡化成 SafetyStock 數量欄",
                   note_en="The spec's SafetyStockPolicy references a control table; simplified "
                           "here to a SafetyStock quantity column"),
    "PartSource": _input("供應來源",
                         "這顆料從哪來，以及前置時間／良率／批量；Transfer 型會成為圖上的一條邊",
                         "Part Sources",
                         "Where a part comes from, with lead time, yield and lot sizing; Transfer "
                         "rows become edges of the graph",
                         spec="Mfg::PartSource",
                         note="EffectiveInDate／OutDate 只在 GlobalSetting.SourceEffectivity ＝ Y 時篩選主來源；"
                              "MaximumQty／PlanningTimeFence 配 OrderPolicy 的 MaximumUsage／PTFRule",
                         note_en="EffectiveInDate/OutDate filter the primary source only when "
                                 "GlobalSetting.SourceEffectivity = Y; MaximumQty / PlanningTimeFence "
                                 "pair with OrderPolicy.MaximumUsage / PTFRule"),
    "BillOfMaterial": _input("用料結構",
                             "母件到子件的用量；Planning 型帶 OptionRatio，是規劃層展開的依據",
                             "Bill of Materials",
                             "Assembly-to-component usage; Planning rows carry an OptionRatio "
                             "used by the planning-level explosion",
                             spec="Mfg::BillOfMaterial",
                             note="生效日期只在 BOMType.EffectivityRule ＝ Always 時篩選；Alternate 尚未使用",
                             note_en="Effectivity dates filter rows only when BOMType.EffectivityRule = "
                                     "Always; Alternate is not used by the engine yet"),
    "Customer": _input("客戶主檔", "客戶代號、區域與群組",
                       "Customers", "Customer code, region and group", spec="Mfg::Customer"),
    "IndependentDemand": _input("獨立需求（實際訂單）",
                                "客戶下的真實訂單；會去沖銷 ForecastDetail 形成的月天花板",
                                "Independent Demand (Orders)",
                                "Real customer orders; they consume the monthly ceilings formed "
                                "by ForecastDetail",
                                spec="Mfg::IndependentDemand",
                                note="RequestDate 有欄位但引擎只用 DueDate（未實作雙日期規劃）",
                                note_en="RequestDate exists but the engine plans on DueDate only"),
    "ForecastDetail": _input("預測明細",
                             "客戶 × 料號 × 日期 × 數量；依月彙總後就是 CASD 天花板",
                             "Forecast Detail",
                             "Customer x part x date x quantity; summed by month it is the CASD "
                             "ceiling",
                             spec="Mfg::ForecastDetail"),
    "ScheduledReceipt": _input("在途供給",
                               "已經在路上的採購單、工單與轉撥，也是線上在製的落點",
                               "Scheduled Receipts",
                               "Purchase orders, work orders and transfers already on their way; "
                               "also where WIP lands",
                               spec="Mfg::ScheduledReceipt",
                               note="尚無工序層（ProcessSegment）進度，一張單只有一個到期日",
                               note_en="No process-segment progress yet: one due date per order"),
    "OnHand": _input("現有庫存",
                     "一個節點可有多列（型別／儲位／效期）；節點期初庫存＝這些列的總和",
                     "On Hand",
                     "A node may have several rows (type / location / expiry); its opening "
                     "stock is their sum",
                     spec="Mfg::OnHand",
                     note="ExpiryDate 有欄位但引擎尚未做效期扣帳",
                     note_en="ExpiryDate exists but expiry is not applied by the engine yet"),
    "ProductToEDPart": _input("產品對應 EDPart",
                              "客戶面的產品代號對到唯一的最終料號 EDPart",
                              "Product to ED Part",
                              "Maps a customer-facing product code to its unique final part (EDPart)",
                              source="系統內維護（自訂表）",
                              note="規格裡沒有這張表，比照 tsmc:: 自訂表的作法新增",
                              note_en="Not in the vendor spec; added the way tsmc:: custom tables are"),
    # ---- TM32 x BOP (§69, v19) ----
    "BopRule": _input("BOP 規則", "製程段規則頭：技術別 × service stage × 含 BSM × 解析層級（Service Stage／TF1／TM6）",
                      "BOP Rules", "Process-segment rule header: technology x service stage x BSM x resolution",
                      source="系統內維護（自訂表）", note="來源 BOP.csv；id 就是 TM32 BOM 列上的 bop_rule 字串",
                      note_en="From BOP.csv; id is the bop_rule string on the TM32 BOM rows"),
    "BopSegment": _input("BOP 段", "規則底下的段：順序、L1／L2／L3、站點型別、途程；同 Seq 不同 Route 是替代途程",
                         "BOP Segments", "Segments of a rule: seq, L1/L2/L3, site type, route; same seq / other route = alternative",
                         source="系統內維護（自訂表）", note="Code1..3 是 L1..L3 去空白後的段碼，也是節點名的後綴",
                         note_en="Code1..3 are L1..L3 without spaces; they form node-name suffixes"),
    "TM32Bom": _input("TM32 BOM 原始列", "PDM 匯出的 TM32 BOM 原樣（47 欄），給衍生表與工作表 join；引擎不讀",
                      "TM32 BOM (raw)", "The PDM TM32 BOM as delivered (47 columns) for derived tables and worksheets; not read by the engine",
                      source="系統內維護（自訂表）", note="PDM 匯出；Part／BillOfMaterial／PartSource 由它推導（§69.3）",
                      note_en="Part / BillOfMaterial / PartSource are derived from it (section 69.3)"),
    # ---- demand conversion (§55) ----
    "CustomerDemand": _input("客戶需求", "客戶面的需求（CPN × 月 × 數量），Demand Conversion 的輸入",
                             "Customer Demand",
                             "Customer-facing demand (CPN x month x quantity): the input of "
                             "Demand Conversion",
                             spec="tsmc::CustomerDemand",
                             note="由客戶／AM 送進來；synthetic 依天花板列產生",
                             note_en="Fed by customers / Account Managers; synthetic rows mirror "
                                     "the ceiling rows"),
    "SNPtoJDPtoCASDP": _input("SNP／JDP／CASDP 對應", "SNP 歸哪個 JDP、JDP 歸哪個 CASDP，以及 TM6",
                              "SNP / JDP / CASDP Map",
                              "Which JDP an SNP belongs to, which CASDP that JDP rolls into, "
                              "and the TM6",
                              source="系統內維護（自訂表）"),
    "SrcPartMappingToSNP": _input("TM32 對應 SNP", "每個 TM32 來源料號歸到哪個 SNP；TM32 BOM 與 SNP 主幹之間唯一的橋（§69.8）",
                                  "Source Part to SNP Map",
                                  "Which SNP each TM32 source part rolls up into; the one bridge between the TM32 BOM and the SNP spine (section 69.8)",
                                  source="系統內維護（自訂表）"),
    "YieldValue": _input("良率", "每個料號／站點／良率項目的生效良率",
                         "Yield Values", "Effective yield per part, site and yield item",
                         spec="Mfg::YieldValue",
                         note="Demand Conversion 讀它；OrderPolicy.UseTimePhasedYield ＝ Y 時展開也改讀它",
                         note_en="Read by Demand Conversion; the explosion reads it too when "
                                 "OrderPolicy.UseTimePhasedYield = Y"),
    "SNPTimePhasedLeadTimeValue": _input("時相前置時間", "每個料號／站點自某日起生效的前置天數",
                                         "Time-Phased Lead Times",
                                         "Lead time per part and site effective from a date",
                                         source="系統內維護（自訂表）",
                                         note="GlobalSetting.UseTimePhasedLeadTime ＝ Y 時取下料日前最新一列",
                                         note_en="Read when GlobalSetting.UseTimePhasedLeadTime = Y: "
                                                 "the latest row at or before the release date"),
    "DemandAllocation": _input("需求配置",
                               "轉換結果：每筆客戶需求拆到 SNP 的需求量與配置量（AM 可改配置量／月份／備註）",
                               "Demand Allocation",
                               "Conversion output: each customer demand split to its SNPs, with "
                               "the allocated quantity / month / note the AM may change",
                               source="系統內維護（自訂表）",
                               note="由 Demand Conversion 產生，不是上游餵入",
                               note_en="Produced by Demand Conversion, not fed from upstream",
                               whatif_columns=("AllocatedQty", "AllocMonth", "Note")),
    # ---- capacity (section 63.1) ----
    "Constraint": _input("產能限制", "一個廠區的一項受限資源；Type 對應 ConstraintType 控制列",
                         "Constraints", "One constrained resource at a site; Type names a "
                         "ConstraintType control row", spec="Mfg::Constraint",
                         note="Calendar 欄尚未讀（桶內每天都算產能）",
                         note_en="Calendar is not read yet (every day of a bucket counts)"),
    "ConstraintAvailable": _input("可用產能", "限制自某日起每天的可用產能（Rate），到下一列生效為止",
                                  "Constraint Availability",
                                  "Capacity per day (Rate) of a constraint from Date until the next row",
                                  spec="Mfg::ConstraintAvailable"),
    "SourceConstraint": _input("來源負載", "料號／廠區的每張計畫單在哪個限制上產生多少負載：qty×ConstraintFactor＋FixedConstraintFactor",
                               "Source Constraints",
                               "How much load a part / site's planned order puts on a constraint: "
                               "qty x ConstraintFactor + FixedConstraintFactor",
                               spec="Mfg::SourceConstraint"),
    # ---- substitution (section 63.2) ----
    "AlternatePart": _input("替代料", "主料與替代料的配對（含順序、型別、生效日）；Type 對應 AlternatePartType 控制列",
                            "Alternate Parts",
                            "Primary / substitute part pairs with sequence, type and effectivity; "
                            "Type names an AlternatePartType control row", spec="Mfg::AlternatePart"),
    "SubstituteGroup": _input("替代群組", "BillOfMaterial.SubstituteGroup 的群組主檔；Type 對應 SubstituteGroupType 控制列",
                              "Substitute Groups",
                              "Master of BillOfMaterial.SubstituteGroup values; Type names a "
                              "SubstituteGroupType control row", spec="Mfg::SubstituteGroup"),
    # ---- allotments (section 64.3) ----
    "Allotment": _input("客戶配額", "某客戶在某料號／廠區某個分配桶可拿的數量上限或保留量；PartType.AllotmentRule 決定怎麼用",
                        "Allotments",
                        "How much of a part / site a customer may take (Cap) or has reserved (Reserve) in "
                        "an allocation bucket; PartType.AllotmentRule says which",
                        spec="Mfg::Allotment",
                        note="Bucket 是桶首日（GlobalSetting.AllocationBucket 的週一或月初）；寫 YYYY-MM 視為該月",
                        note_en="Bucket is the bucket's first day (Monday or the 1st per "
                                "GlobalSetting.AllocationBucket); YYYY-MM is read as that month"),
    # ---- attribute-based planning (section 74) ----
    "AttributeMap": _input("屬性規則",
                           "需求屬性 From＝某值的需求，只能用供給屬性 To 符合 ToAttributeValue 的庫存、在途與來源；Type 對應 AttributeMapType 控制列",
                           "Attribute Rules",
                           "Demands whose FromAttributeName equals FromAttributeValue may only take on-hand, "
                           "receipts and sources whose ToAttributeName satisfies ToAttributeValue; Type names "
                           "an AttributeMapType control row",
                           source="系統內維護（自訂表）",
                           note="ToAttributeValue 可寫單值、a, b（任一）、<>a（皆非）、< <= > >=、a..b；空白＝供給值須等於需求值。Enabled＝N 關閉",
                           note_en="ToAttributeValue takes one value, a, b (any of), <>a (none of), < <= > >=, "
                                   "a..b; blank = the supply value must equal the demand value. Enabled = N "
                                   "switches the rule off"),
    # ---- decisions as data (section 63): engine-written planning rows ----
    "ConstraintDeferral": _input("產能推遲決策",
                                 "Constrained 限制超載時把哪張計畫單從哪個桶推到哪個桶；全域 pass 每次規劃重寫，只看自己情境的列",
                                 "Constraint Deferrals",
                                 "Which planned order a Constrained constraint pushed from which bucket to "
                                 "which; rewritten by the global pass on every plan, per scenario",
                                 source="系統內維護（自訂表）",
                                 note="引擎產生的決策列（決策即資料）：不是上游餵入，不會隨情境提交，手改會在下次規劃被覆寫",
                                 note_en="Decision rows written by the engine (decisions as data): not fed "
                                         "from upstream, never committed with a scenario, overwritten by "
                                         "the next plan"),
    "SubstitutionDecision": _input("替代決策",
                                   "哪筆需求的多少量從主料搬到替代料；全域 pass 每次規劃重寫，只看自己情境的列",
                                   "Substitution Decisions",
                                   "How much of which demand moved from a primary part to its substitute; "
                                   "rewritten by the global pass on every plan, per scenario",
                                   source="系統內維護（自訂表）",
                                   note="引擎產生的決策列（決策即資料）：不是上游餵入，不會隨情境提交，手改會在下次規劃被覆寫",
                                   note_en="Decision rows written by the engine (decisions as data): not fed "
                                           "from upstream, never committed with a scenario, overwritten by "
                                           "the next plan"),
    # ---- decisions as data (section 64): allocation and multi-level search ----
    "AllocationDecision": _input("分配決策",
                                 "分配 pass 在某節點某桶把供給分給哪筆需求多少、短缺多少（只有短缺的需求有列）；每次規劃重寫，只看自己情境的列",
                                 "Allocation Decisions",
                                 "How much of a bucket's supply the allocation pass gave each demand of a node "
                                 "and how much fell short (only short demands get a row); rewritten on every "
                                 "plan, per scenario",
                                 source="系統內維護（自訂表）",
                                 note="引擎產生的決策列（決策即資料）：不是上游餵入，不會隨情境提交，手改會在下次規劃被覆寫",
                                 note_en="Decision rows written by the engine (decisions as data): not fed "
                                         "from upstream, never committed with a scenario, overwritten by "
                                         "the next plan"),
    "MlsDecision": _input("多層搜尋決策",
                          "多層搜尋對哪筆遲交頂層需求採取了什麼動作（提前下料／替代料／第二來源），前後各遲幾天；每次規劃重寫，只看自己情境的列",
                          "Multi-Level Search Decisions",
                          "Which action the multi-level search took for a late top-level demand (release "
                          "early / substitute / alternate source) and the lateness before and after; "
                          "rewritten on every plan, per scenario",
                          source="系統內維護（自訂表）",
                          note="引擎產生的決策列（決策即資料）：不是上游餵入，不會隨情境提交，手改會在下次規劃被覆寫",
                          note_en="Decision rows written by the engine (decisions as data): not fed "
                                  "from upstream, never committed with a scenario, overwritten by "
                                  "the next plan"),
    # ---- control ----
    "ForecastCategory": _control("預測類別", "每個 ForecastDetail.Category 在引擎裡的角色：需求、天花板或忽略",
                                 "Forecast Categories",
                                 "What the engine does with each ForecastDetail.Category: "
                                 "demand, ceiling or ignore"),
    "ConversionPolicy": _control("轉換政策",
                                 "Demand Conversion 的規則：取整、良率、GDPW 欄位、拆分、發布類別與站點",
                                 "Conversion Policy",
                                 "Rules of Demand Conversion: rounding, yield, GDPW field, split, "
                                 "publish category and site"),
    "PartType": _control("料號型別", "這類料怎麼被處理：排程規則、要不要展開、吃不吃安全庫存",
                         "Part Types",
                         "How a class of parts is processed: scheduling rule, explode or not, "
                         "safety stock or not"),
    "DemandType": _control("需求型別", "這類需求算不算實單，也就是要不要吃掉 CASD 天花板",
                           "Demand Types",
                           "Whether a demand class counts as a real order, i.e. consumes the "
                           "CASD ceiling"),
    "BOMType": _control("BOM 型別", "這類用料結構要不要套 option_ratio 配比",
                        "BOM Types", "Whether a BOM class applies the option_ratio split"),
    "ProductGroup": _control("產品群組",
                             "每個產品群組的 balance check 口徑：哪些需求／供給元素要算、FE 擇一、計畫收料是否計入",
                             "Product Groups",
                             "Balance-check profile per product group: which demand / supply "
                             "elements count, which FE type is used, whether planned receipts count"),
    # ---- control, v14 (section 61.3): built and seeded from the knob registry
    **{name: _control(t.zh, t.desc_zh, t.en, t.desc_en)
       for name, t in _knobs.CONTROL_TABLES.items()
       if name in ("OrderPolicy", "SupplyType", "SupplyStatus", "SafetyStockPolicy",
                   "OrderPriority", "GlobalSetting",
                   # v16 (section 63)
                   "ConstraintType", "AlternatePartType", "SubstituteGroupType",
                   # v17 (section 64.5)
                   "MultiLevelSearchRule",
                   # section 74
                   "AttributeMapType",
                   # v19 (section 69)
                   "BopPolicy", "SiteMap")},
    # ---- calculated ----
    "PlannedOrder": _calc("建議計畫單", "引擎為了補足短缺開出來的單，含下料日與遲交天數",
                          "Planned Orders",
                          "Orders the engine opens to cover shortages, with release date and "
                          "days late"),
    "NodePlan": _calc("時間分段計畫", "一節點一期別的需求、收料與期末結存",
                      "Node Plan", "Demand, receipts and projected balance per node and period"),
    "CASD": _calc("天花板沖銷", "一節點一月份：天花板被實單吃掉多少、剩多少、超額多少",
                  "CASD Ceiling",
                  "Per node and month: how much of the ceiling orders consumed, what remains, "
                  "what is over",
                  key="node"),
    "Shortage": _calc("遲交節點", "有計畫單趕不上的節點，依最大遲交天數排序",
                      "Shortages", "Nodes whose planned orders cannot make it in time, by worst days late"),
    "DependentDemand": _calc("相依需求",
                             "母件計畫單往下展開給子件的需求——規格裡這張表同樣是算出來的",
                             "Dependent Demand",
                             "Demand an assembly's planned orders hand down to its components "
                             "(also calculated in the vendor spec)",
                             spec="Mfg::DependentDemand"),
    "CapacityLoad": _calc("產能負載",
                          "每個限制每個桶的可用產能、負載、利用率與超載量（ConstraintType ＝ LoadOnly／Constrained）",
                          "Capacity Load",
                          "Available capacity, load, utilization and overload per constraint and "
                          "bucket (ConstraintType = LoadOnly / Constrained)",
                          key="constraint"),
    # ---- calculated, v17 (section 64) ----
    "ATP": _calc("可承諾量",
                 "一節點一供給日：到達的實際供給（在手／在途）、被需求配走的量與剩下可承諾的量（PartType.ATPCTPRule 決定配法）",
                 "Available to Promise",
                 "Per node and supply date: firm supply arriving (on hand / receipts), what demand took "
                 "and what is left to promise (PartType.ATPCTPRule picks the matching order)"),
    "Allocation": _calc("供給分配",
                        "分配 pass 的結果：一節點一桶一需求的要求量、分得量與短缺量，帶客戶與優先序",
                        "Allocation",
                        "The allocation pass's result: requested, allocated and short quantity per node, "
                        "bucket and demand, with customer and priority"),
    "WhereUsedDemand": _calc("全階釘對（需求）",
                             "每筆頂層需求沿展開往下配到哪些節點的哪些供給多少（GlobalSetting.PeggingDepth > 0）",
                             "Where Used (demand)",
                             "Which supplies at which nodes each top-level demand is pegged to through the "
                             "explosion, and how much (GlobalSetting.PeggingDepth > 0)",
                             key="top_demand"),
    "WhereUsedSupply": _calc("全階釘對（供給）",
                             "每筆供給（在手／在途／計畫單）最終服務哪些頂層需求多少（GlobalSetting.PeggingDepth > 0）",
                             "Where Used (supply)",
                             "Which top-level demands each supply (on hand / receipt / planned order) ends up "
                             "serving, and how much (GlobalSetting.PeggingDepth > 0)",
                             key="supply_ref"),
    # ---- calculated, section 74 / 75 ----
    "AttributeAllotment": _calc("屬性分配",
                                "屬性路徑的節點把哪批供給（庫存／在途／計畫單）給了哪筆需求多少，帶需求的屬性簽章",
                                "Attribute Allotment",
                                "Which supply (on hand / receipt / planned order) a node on the attribute path "
                                "gave to which demand, and how much, with the demand's attribute signature"),
    "MLSActivity": _calc("多層搜尋紀錄",
                         "每筆搜尋過的頂層需求每一輪試了哪些候選、各自試算遲交幾天、選了哪個（LoggingRule＝UnsatisfiedDemand 時才有）",
                         "MLS Activity",
                         "Per searched top-level demand and round: every candidate tried, its trial lateness "
                         "and which one was chosen (only with LoggingRule = UnsatisfiedDemand)",
                         key="demand_ref"),
    # ---- calculated, section 78 ----
    "CTPDemand": _calc("需求可用日（往上算）",
                       "每筆獨立需求由最底層的料一層層往上算出的可用日、準時量、遲交量與卡關料（GatingPart）",
                       "Demand Availability (CTP)",
                       "Per independent demand, computed bottom-up from the purchased parts: available date, "
                       "on-time and late quantity, and the gating part",
                       key="demand", spec="Mfg::IndependentDemand.AvailableDate"),
    "CTPPlannedOrder": _calc("計畫單可用日",
                             "每張計畫單依子件到料算出的可用日與準時量（往上算的每一層）",
                             "CTP Planned Order",
                             "Per planned order: the available date and on-time quantity its components allow",
                             key="ref", spec="Mfg::CTPPlannedOrder"),
    "SupplyDemand": _calc("單階供需分配",
                          "每個節點哪批供給分給哪筆需求多少（依 Maestro 的分配規則：晚到的料給最低優先、最晚的需求）",
                          "Supply Demand",
                          "Per node, which supply went to which demand and how much (Maestro's allotment: late "
                          "supply goes to the lowest-priority, latest demand)",
                          spec="Mfg::SupplyDemand"),
    "WhereConsumedForDemand": _calc("需求用到哪些料（全階）",
                                    "指定需求（owner）往下每一層用到哪些供給多少、需要日與可用日；要先指定需求才會算",
                                    "Where Consumed For Demand",
                                    "For the given demands (owner), every supply consumed at every level with need "
                                    "and available dates; computed only for an owner",
                                    key="demand", spec="Mfg::WhereConsumedForDemand"),
    "LateSupply": _calc("遲到的供給",
                        "指定需求（owner）鏈上可用日晚於需要日的供給",
                        "Late Supply",
                        "Supplies on the given demands' chains (owner) available after their need date",
                        key="demand", spec="Mfg::LateSupply"),
    "WhereConsumed": _calc("料用到哪些需求（全階）",
                           "指定料號＠廠區（owner）的每批供給最後服務哪些頂層需求多少；要先指定料號才會算",
                           "Where Consumed",
                           "For the given part @ site (owner), which top-level demands each supply ends up "
                           "serving; computed only for an owner",
                           key="supply_ref", spec="Mfg::WhereConsumed"),
    # ---- calculated, section 79 ----
    "RescheduleRecommendation": _calc("在途單改期建議",
                                      "狀態為 Reschedulable／RecommendOnly 的在途單：計畫在哪天需要它（建議日）、"
                                      "往上算用哪天當可用日；沒有需要的在途單建議日留空",
                                      "Reschedule Recommendation",
                                      "Receipts whose status is Reschedulable / RecommendOnly: the date the plan "
                                      "needs them (recommended) and the date the availability pass uses; empty "
                                      "when nothing needs the receipt",
                                      key="ref", spec="Mfg::ScheduledReceipt.RecommendedDate"),
    "CTPCapacity": _calc("往上算的產能使用",
                         "受限（Constrained）產能在往上算裡每桶給出去多少、還剩多少",
                         "CTP Constraint Usage",
                         "Per Constrained constraint and bucket: the capacity the availability pass handed "
                         "out and what is left",
                         key="constraint", spec="Mfg::ConstraintAvailable"),
}


def labels(name):
    """{"en", "zh"} display name and description of a table."""
    t = TABLES.get(name)
    if t is None:
        return {"en": name, "zh": name}, {"en": "", "zh": ""}
    return {"en": t["en"], "zh": t["zh"]}, {"en": t["desc_en"], "zh": t["desc"]}


def layer_of(name):
    t = TABLES.get(name)
    return t["layer"] if t else None


def tables_in(layer):
    return [n for n, t in TABLES.items() if t["layer"] == layer]


def is_editable(name):
    t = TABLES.get(name)
    return bool(t and t["editable"])


def enum_for(table, col):
    return ENUMS.get((table, col))


def create_control_tables(store):
    for name, cols in CONTROL_SCHEMA.items():
        if name not in store.tables:
            store.add_table(name, cols)
        else:
            # a table created by an older schema (or a test) gains the v14
            # columns in place, so every knob column exists
            t = store.tables[name]
            for c in cols:
                if c not in t.cols:
                    t.colnames.append(c)
                    t.cols[c] = [None] * t.n


# --------------------------------------------------------------------------
# defaults: every default reproduces the behaviour the engine had before the
# control layer existed, so adding these rows changes nothing by itself.
# --------------------------------------------------------------------------

_PROCESSING = {"Config": "MPSConfig", "Make": "MPS", "Buy": "MRP",
               "Transfer": "MRP", "Inactive": "Ignore"}

# section 61.3: the v14 policy tables seed one row per distinct governed value,
# every cell at the knob's built-in default (so seeding changes no number)
POLICY_TABLES = ("OrderPolicy", "SupplyType", "SupplyStatus", "SafetyStockPolicy",
                 "OrderPriority", "AlternatePartType",
                 # section 64.5: one row per distinct Part.MultiLevelSearchRule
                 "MultiLevelSearchRule",
                 # section 74: one row per distinct AttributeMap.Type
                 "AttributeMapType",
                 # section 69: one row per BopRule id / per BopSegment.SiteType
                 "BopPolicy", "SiteMap")

# section 63: the two type tables whose seed is value-dependent (like
# PartType.processing_rule): a Constraint.Type / SubstituteGroup.Type that
# spells one of the knob's values is seeded with that rule, anything else
# with the default (Unconstrained / Ignore)
_VALUE_SEEDED = {"ConstraintType": "processing_rule", "SubstituteGroupType": "processing_rule"}


def supply_type_bucket(value):
    """The type-level part of the v13 Balance bucket rule as a per-type seed
    (section 62.3, review): FE* -> fe_supply, everything else sr. The wip
    bucket is the product group's ``wip_types`` (a group that blanks it
    buckets nothing as wip), so no type is seeded "wip"; an admin may still
    set it explicitly."""
    v = str(value or "").strip().lower()
    if v.startswith("fe"):
        return "fe_supply"
    return "sr"


def site_map_default(site_type):
    """Section 69.2: the site a BOP site type lands on before the user maps it:
    the type in upper case, "All" (and blank) -> INHOUSE."""
    v = str(site_type or "").strip()
    if not v or v.lower() == "all":
        return "INHOUSE"
    return v.upper()


def policy_row(table, value, description=None):
    """A complete row of a v14 policy table at the registry defaults (the
    value-dependent columns -- SupplyType.bucket, ConstraintType /
    SubstituteGroupType processing_rule -- take their per-value seed)."""
    row = {"id": str(value), "value": str(value), **_knobs.seed_defaults(table)}
    if table == "SupplyType":
        row["bucket"] = supply_type_bucket(value)
    if table == "SiteMap":
        row["site"] = site_map_default(value)
    col = _VALUE_SEEDED.get(table)
    if col is not None:
        allowed = ENUMS.get((table, col)) or ()
        if str(value) in allowed:
            row[col] = str(value)
    row["description"] = description if description is not None else (
        f"Default {table} for {value}")
    return row


def global_setting_row():
    return {"id": SINGLE_ROW_ID, "value": SINGLE_ROW_ID, **_knobs.seed_defaults("GlobalSetting"),
            "description": "Engine-wide settings (single row)"}


def seed_control(store, sc=None):
    """Create one control row per distinct value actually present in the data."""
    create_control_tables(store)
    reader = sc

    def distinct(table, col):
        if table not in store.tables or col not in store.table(table).cols:
            return []
        if reader is not None:
            vals = {reader.get(table, i, col) for i in reader.rows(table)}
        else:
            vals = set(store.table(table).cols[col])
        return sorted((v for v in vals if v), key=lambda v: (str(type(v)), v))

    def distinct_for(control):
        out = set()
        for table, col in GOVERNS[control]:
            out |= set(distinct(table, col))
        return sorted(out)

    made = 0
    # section 61.3: every knob column of a control row is seeded from the
    # registry; the v13 columns below then keep their value-dependent seeds
    # (the resolver reads a blank cell as the built-in default anyway, so the
    # plan is the same either way -- this only makes the stored row explicit)
    pt = store.table("PartType")
    if pt.n == 0:
        for v in distinct_for("PartType"):
            pt.append({"id": v, "value": v, **_knobs.seed_defaults("PartType"),
                       "processing_rule": _PROCESSING.get(v, "MRP"),
                       "explode_rule": "Always", "safety_stock_rule": "Always",
                       "description": f"Default handling for {v} parts"})
            made += 1
    dt = store.table("DemandType")
    if dt.n == 0:
        # Everything in IndependentDemand is a real order, so its types consume
        # the ceiling by default; ForecastDetail types are the ceiling itself.
        order_types = set()
        if "IndependentDemand" in store.tables:
            order_types = set(distinct("IndependentDemand", "OrderType"))
        for v in distinct_for("DemandType"):
            eats = v in order_types or v == "Order"
            dt.append({"id": v, "value": v, **_knobs.seed_defaults("DemandType"),
                       "consumes_ceiling": "Y" if eats else "N",
                       "description": "Real order; consumes the CASD ceiling" if eats
                                      else "Forecast; forms the ceiling itself"})
            made += 1
    bt = store.table("BOMType")
    if bt.n == 0:
        for v in distinct_for("BOMType"):
            bt.append({"id": v, "value": v, **_knobs.seed_defaults("BOMType"),
                       "ratio_rule": "OptionRatio" if v == "Planning" else "Full",
                       "description": "Split by OptionRatio" if v == "Planning"
                                      else "Full explosion, no ratio"})
            made += 1
    fc = store.table("ForecastCategory")
    if fc.n == 0:
        seeded = set()
        for cat, role, consumes, desc in FORECAST_CATEGORY_SEEDS:
            fc.append({"id": cat, "value": cat, **_knobs.seed_defaults("ForecastCategory"),
                       "role": role, "consumes": consumes, "description": desc})
            seeded.add(cat)
            made += 1
        # a category already in the data keeps the pre-§55 behaviour: it is a ceiling
        for v in distinct_for("ForecastCategory"):
            if v not in seeded:
                fc.append({"id": v, "value": v, **_knobs.seed_defaults("ForecastCategory"),
                           "role": "ceiling", "consumes": "N",
                           "description": f"{v}: monthly ceiling (compatibility default)"})
                made += 1
    cp = store.table("ConversionPolicy")
    if cp.n == 0:
        cp.append({"id": "default", "value": "default", **POLICY_DEFAULTS,
                   "description": "Default Demand Conversion policy"})
        made += 1
    pg = store.table("ProductGroup")
    if pg.n == 0:
        # §60.2: the fallback row plus one row per group the data uses, every
        # value at the default so seeding changes nothing by itself
        pg.append(product_group_row(PRODUCT_GROUP_DEFAULT_ID))
        made += 1
        for v in distinct_for("ProductGroup"):
            if v != PRODUCT_GROUP_DEFAULT_ID:
                pg.append(product_group_row(v))
                made += 1
    # section 61.3: one row per distinct governed value, all at the defaults
    # (section 63: ConstraintType / SubstituteGroupType seed their rule from
    # the value when it spells one, like PartType does)
    for name in POLICY_TABLES + tuple(_VALUE_SEEDED):
        t = store.table(name)
        if t.n == 0:
            for v in distinct_for(name):
                t.append(policy_row(name, v))
                made += 1
    gs = store.table("GlobalSetting")
    if gs.n == 0:
        gs.append(global_setting_row())
        made += 1
    return made
