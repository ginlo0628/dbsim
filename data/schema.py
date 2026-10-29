"""Input schema, aligned to the vendor Data Spec the business actually handed over.

Table names are the spec's table names without the namespace, and columns are
the spec's field names verbatim (spaces removed). The point is traceability:
every number on a screen can be followed back to a row in a document both sides
already agreed on, which removes "your model is not our model" from the
build-versus-buy argument.

Three semantic differences from the earlier ad-hoc schema, all of them moves
toward the spec rather than away from it:

  * lead time, yield and lot sizing live on PartSource, not Part -- they are
    properties of how you obtain the part, not of the part itself
  * on-hand inventory is its own table with type / location / expiry, so a
    node's opening balance is a sum over rows rather than one scalar column
  * demand is split: IndependentDemand holds real orders, ForecastDetail holds
    forecast -- and ForecastDetail is where the monthly CASD ceiling comes from

Conventions the engine relies on:
  * the primary key column is always ``id``; ``Part.id`` == f"{Name}@{Site}"
    and doubles as the dependency-graph node key
  * dates are ISO strings "YYYY-MM-DD"; cell values are only str / int / float / None
  * ``Part.Type``            : Make | Buy | Transfer | Config
  * ``BillOfMaterial.Type``  : Normal | Planning  (Planning expands by OptionRatio)
  * ``PartSource.Type``      : Make | Buy | Transfer  (Transfer sets TransferPart*)

Remaining simplifications are recorded as per-table notes in data/registry.py
rather than hidden here.
"""

TM32_RAW_COLUMNS = [
    "version_no", "end_part_id", "new_src_part_id", "new_src_upper_level_part_id",
    "material_category_1", "material_category_2", "material_category_3", "prod_body",
    "mat_no", "serv_stage", "sum_src_qty", "comp_type", "wf_fab_code", "micro_code",
    "tech_code", "tf1_cd", "tl3_cd", "tl5_cd", "vendor_name", "bsm_flag", "cust_pn",
    "is_dummy_part", "is_lz_part", "is_as_stack_die", "memory_height", "memory_gen",
    "memory_density", "bin_grade", "proc_catg_val_cd", "attr_val_cd", "bom_diff",
    "por_flag", "cust_code", "comp_cust_code", "serv_flow_code", "uom", "gross_die",
    "p_seq1", "segment_seq", "bond_part_flag", "bom_level_no", "bond_seq", "bop_rule",
    "process_segment_l1", "cust_family_code", "is_embed_ipd", "embed_ipd_site_type",
]

SCHEMA = {
    # ---- Core ----
    # Site.Calendar (section 62.2): the working-day calendar lead times are
    # counted in at this site; blank = GlobalSetting.LeadTimeCalendar
    "Site": ["id", "Value", "Description", "Region", "Type", "Calendar"],
    "Calendar": ["id", "Name", "Date", "Workday"],

    # ---- Mfg master ----
    # SafetyStockPolicy (section 61.3): names a SafetyStockPolicy control row.
    # Section 62.4 (wave 1) adds the per-part parameters of the consumption
    # window, the demand time fence, the safety stock rules and the safety
    # lead time; they sit before SafetyStockPolicy so that column stays last.
    # Section 63 (wave 2) adds ExcessFence (substitution) and MinimumShelfLife
    # (expiry), again before SafetyStockPolicy. Section 64 (wave 3) adds
    # IncrementalRule (CTP segments), SupplyShareFence (allocation), Pool
    # (pool netting) and MultiLevelSearchRule (names a MultiLevelSearchRule
    # control row) before the wave-2 pair, so the pinned tail stays put.
    "Part": ["id", "Name", "Site", "Description", "Type", "UnitOfMeasure",
             "ProductFamily", "ProductGroup1", "TM6", "StageSegmentL1",
             "GrossDiePerWafer", "AdjustedGrossDiePerWafer", "SafetyStock",
             "ReferencePart", "BeforeForecastInterval", "AfterForecastInterval",
             "DemandTimeFence", "SafetyStockDays", "SafetyStockPercent",
             "SafetyLeadTime", "IncrementalRule", "SupplyShareFence", "Pool",
             "MultiLevelSearchRule", "AllocationMultiple", "UnsatisfiedDemandTolerance",
             # section 69 (v19): TM32 x BOP attributes; EndPart = "Y" marks a
             # finished good the TM32 BOM lists under "finished goods" (kept
             # ahead of the three columns the wave tests pin as the tail)
             "ServiceStage", "BopSegment", "BopRule", "Technology",
             "MaterialCategory", "CompType", "EndPart",
             "ExcessFence", "MinimumShelfLife", "SafetyStockPolicy"],
    # MaximumQty / PlanningTimeFence (section 62.2): lot cap and PTF days;
    # KanbanBinQty / KanbanBins (section 64.6): OrderPolicy.MaximumUsage = Kanban
    "PartSource": ["id", "PartName", "Site", "SupplierId", "SourceId", "Type",
                   "TransferPartName", "TransferPartSite", "Priority",
                   "FixedLeadTime", "DockToStockLeadTime", "MinimumQty",
                   "MultipleQty", "Yield", "OrderPolicy",
                   "EffectiveInDate", "EffectiveOutDate",
                   "MaximumQty", "PlanningTimeFence", "KanbanBinQty", "KanbanBins",
                   "SecondaryPriority",
                   # section 75: MLS source ranking; section 74: supply attributes
                   "MLSPreTargetSequence", "Attribute1", "Attribute2"],
    # SubstituteGroup / SubstitutionSequence / Target (section 63.2): rows of
    # one group split the dependent demand by Target % (SubstituteGroupType
    # OptionRatio) or feed the lowest sequence (Substitute)
    "BillOfMaterial": ["id", "AssemblyName", "AssemblySiteValue",
                       "ComponentName", "ComponentSiteValue", "QuantityPer",
                       "Scrap", "Type", "OptionRatio", "Alternate",
                       "EffectiveInDate", "EffectiveOutDate",
                       "SubstituteGroup", "SubstitutionSequence", "Target"],
    # InOut (section 56.4): "Out" keeps the customer's demand out of the conversion
    "Customer": ["id", "Id", "Name", "Site", "Region", "Group", "InOut"],
    # ---- capacity (section 63.1) ----
    "Constraint": ["id", "Name", "Site", "Type", "Calendar"],
    # Rate = capacity per calendar day, effective from Date until the next row
    "ConstraintAvailable": ["id", "ConstraintName", "Site", "Date", "Rate"],
    "SourceConstraint": ["id", "PartName", "Site", "ConstraintName", "ConstraintSite",
                         "ConstraintFactor", "FixedConstraintFactor"],
    # ---- substitution (section 63.2) ----
    "AlternatePart": ["id", "PrimaryPartName", "PrimaryPartSite", "SubstitutePartName",
                      "SubstitutePartSite", "Sequence", "Type", "EffectiveInDate",
                      "EffectiveOutDate"],
    "SubstituteGroup": ["id", "Value", "Site", "Type"],
    # ---- allotments (section 64.3): a customer's cap / reservation of a part
    #      in an allocation bucket (Bucket = the bucket's first day) ----
    "Allotment": ["id", "PartName", "Site", "CustomerId", "Bucket", "Quantity"],
    # ---- attribute-based planning (section 74): one rule per row -- demands
    #      whose FromAttributeName equals FromAttributeValue may only take
    #      supply whose ToAttributeName satisfies ToAttributeValue ----
    "AttributeMap": ["id", "Type", "FromAttributeName", "FromAttributeValue", "ToAttributeName",
                     "ToAttributeValue", "Enabled", "Weight"],

    # ---- Mfg transactional ----
    # Pool (section 64.3): the inventory pool the row belongs to when
    # PartType.PoolRule = Net; blank = the part's default pool
    "IndependentDemand": ["id", "Id", "Line", "Site", "PartName", "Customer",
                          "OrderType", "OrderPriority", "DueDate",
                          "RequestDate", "Quantity", "Status", "Pool",
                          # section 74: demand attributes (attribute-based planning)
                          "Attribute1", "Attribute2"],
    "ForecastDetail": ["id", "Category", "CustomerId", "CustomerSite",
                       "PartName", "PartSite", "Date", "Quantity",
                       "DemandType", "InputUoM", "UoMQuantity",
                       "Attribute1", "Attribute2"],
    # ExpiryDate (section 63.4): the lot layer a receipt opens expires that day
    "ScheduledReceipt": ["id", "Id", "Line", "Site", "Type", "PartName",
                         "Status", "Supplier", "StartDate", "DueDate",
                         "Quantity", "ExpiryDate", "Attribute1", "Attribute2", "Pool"],
    "OnHand": ["id", "PartName", "Site", "Type", "Location", "Quantity",
               "ExpiryDate", "Pool", "Attribute1", "Attribute2"],

    # ---- tsmc custom ----
    "ProductToEDPart": ["id", "Product", "EDPartName", "EDPartSite"],

    # ---- TM32 x BOP (CONTRACTS.md section 69) ----
    # BopRule.id == the bop_rule string the TM32 BOM carries; one BopSegment
    # row per (rule, seq, route); Code1..3 are L1..L3 with spaces removed
    "BopRule": ["id", "Technology", "ServiceStage", "BsmIncluded", "Resolution",
                "Value", "Status"],
    "BopSegment": ["id", "Rule", "Seq", "L1", "L2", "L3", "Code1", "Code2", "Code3",
                   "SiteType", "SiteValue", "Route"],
    # the PDM export as delivered (47 columns), for derived tables / worksheets;
    # the engine never reads it
    "TM32Bom": ["id"] + TM32_RAW_COLUMNS,

    # ---- demand conversion (CONTRACTS.md section 55) ----
    "CustomerDemand": ["id", "CustomerId", "CustomerSite", "Product", "Category",
                       "Month", "InputUoM", "Quantity", "Version", "Status",
                       "ReceivedAt"],
    "SNPtoJDPtoCASDP": ["id", "TM6", "SNP", "JDP", "CASDP"],
    # section 69.8: which SNP each TM32 source part rolls up into (the only
    # bridge between the TM32 BOM and the SNP spine); id == SrcPartID
    "SrcPartMappingToSNP": ["id", "SrcPartID", "SNPName"],
    "YieldValue": ["id", "PartName", "Site", "YieldItem", "EffectiveDate",
                   "YieldValue"],
    # section 62.2: time-phased lead time per part / site, read when
    # GlobalSetting.UseTimePhasedLeadTime = Y (latest EffectiveDate <= release)
    "SNPTimePhasedLeadTimeValue": ["id", "PartName", "Site", "EffectiveDate",
                                   "LeadTime"],
    "DemandAllocation": ["id", "CustomerDemandId", "CustomerId", "Product", "JDP",
                         "CASDP", "SNP", "TM6", "Month", "RequestedQty",
                         "RequestedWafers", "AllocatedQty", "AllocatedWafers",
                         "AllocMonth", "Note", "Status", "UpdatedBy"],

    # ---- decisions as data (CONTRACTS.md section 63): written by the global
    # passes, read by the node passes; a scenario holds only its own rows ----
    "ConstraintDeferral": ["id", "po_ref", "node", "constraint", "from_bucket",
                           "to_bucket", "qty"],
    "SubstitutionDecision": ["id", "demand_ref", "from_node", "to_node", "date",
                             "qty", "peg"],
    # section 64.2: the allocation pass's split of a bucket's supply among the
    # node's demands (only the demands that come up short get a row)
    "AllocationDecision": ["id", "node", "bucket", "demand_ref", "allocated_qty",
                           "short_qty"],
    # section 64.5: the multi-level search's chosen action for one late top
    # demand (date / qty carry the substitute action's amount)
    "MlsDecision": ["id", "demand_ref", "node", "action", "param", "date", "qty",
                    "before_late", "after_late",
                    # section 75: the search round and, with LoggingRule =
                    # UnsatisfiedDemand, every candidate's trial (JSON)
                    "level", "trials"],
}

TABLES = list(SCHEMA)


def create_tables(store) -> None:
    for name, cols in SCHEMA.items():
        if name not in store.tables:
            store.add_table(name, cols)
