"""Input schema: the DeltaSim / vendor-spec table and column names, as MariaDB
tables.

Every base table ``T`` has a twin ``T_delta`` holding a scenario's changed
rows: the same columns plus ``sid`` (scenario), ``op`` (upsert | delete) and
``cols`` (JSON list of the columns that differ from the parent's row). A branch
therefore stores only the rows it touched -- that is the "delta" -- and reads
go through ``scenario.view_sql`` which overlays the chain's deltas on the base.

Columns are VARCHAR unless listed in ``NUMERIC`` / ``DATES``; the loader turns
"" into NULL for those.
"""
from __future__ import annotations

# the subset of the DeltaSim schema the balance check needs
SCHEMA = {
    "Site": ["id", "Value", "Description", "Region", "Type", "Calendar"],
    "Part": ["id", "Name", "Site", "Description", "Type", "UnitOfMeasure",
             "ProductFamily", "ProductGroup1", "TM6", "StageSegmentL1",
             "SafetyStock", "EndPart"],
    "PartSource": ["id", "PartName", "Site", "SourceId", "Type",
                   "TransferPartName", "TransferPartSite", "Priority",
                   "FixedLeadTime", "MinimumQty", "MultipleQty", "Yield", "OrderPolicy"],
    "BillOfMaterial": ["id", "AssemblyName", "AssemblySiteValue",
                       "ComponentName", "ComponentSiteValue", "QuantityPer",
                       "Scrap", "Type", "OptionRatio", "EffectiveInDate", "EffectiveOutDate"],
    "Customer": ["id", "CustomerCode", "Name", "Site", "Region", "Group"],
    "IndependentDemand": ["id", "OrderId", "Line", "Site", "PartName", "Customer",
                          "OrderType", "OrderPriority", "DueDate",
                          "RequestDate", "Quantity", "Status"],
    "ForecastDetail": ["id", "Category", "CustomerId", "CustomerSite",
                       "PartName", "PartSite", "Date", "Quantity", "DemandType"],
    "ScheduledReceipt": ["id", "OrderId", "Line", "Site", "Type", "PartName",
                         "Status", "Supplier", "StartDate", "DueDate", "Quantity"],
    "OnHand": ["id", "PartName", "Site", "Type", "Location", "Quantity", "ExpiryDate"],
    "SNPtoJDPtoCASDP": ["id", "TM6", "SNP", "JDP", "CASDP"],
}

# MariaDB column names are case-insensitive, so the spec's ``Id`` next to the
# primary key ``id`` is stored under these names (the loader maps them back)
SOURCE_NAME = {"OrderId": "Id", "CustomerCode": "Id"}

NUMERIC = {"SafetyStock", "Priority", "FixedLeadTime", "MinimumQty", "MultipleQty",
           "Yield", "QuantityPer", "Scrap", "OptionRatio", "Quantity", "Line", "OrderPriority"}
DATES = {"DueDate", "RequestDate", "Date", "StartDate", "ExpiryDate",
         "EffectiveInDate", "EffectiveOutDate"}

# secondary indexes the balance query and the views lean on
INDEXES = {
    "Part": [("Name",), ("Site",)],
    "IndependentDemand": [("PartName", "Site"), ("DueDate",)],
    "ForecastDetail": [("PartName", "PartSite"), ("Date",)],
    "ScheduledReceipt": [("PartName", "Site"), ("DueDate",)],
    "OnHand": [("PartName", "Site")],
    "BillOfMaterial": [("AssemblyName", "AssemblySiteValue"), ("ComponentName", "ComponentSiteValue")],
    "SNPtoJDPtoCASDP": [("SNP",), ("JDP",), ("CASDP",)],
}

BASE_SID = "s0"


def col_type(col: str) -> str:
    if col == "id":
        return "VARCHAR(191) NOT NULL"
    if col in NUMERIC:
        return "DOUBLE NULL"
    if col in DATES:
        return "DATE NULL"
    return "VARCHAR(255) NULL"


def q(name: str) -> str:
    return f"`{name}`"


def ddl(table: str) -> list[str]:
    cols = SCHEMA[table]
    body = ",\n  ".join(f"{q(c)} {col_type(c)}" for c in cols)
    idx = ",\n  ".join(f"KEY {q('ix_' + '_'.join(k))} ({', '.join(q(c) for c in k)})"
                       for k in INDEXES.get(table, ()))
    base = (f"CREATE TABLE IF NOT EXISTS {q(table)} (\n  {body},\n  PRIMARY KEY (`id`)"
            + (",\n  " + idx if idx else "") + "\n) ENGINE=InnoDB")
    dbody = ",\n  ".join(f"{q(c)} {col_type(c).replace(' NOT NULL', ' NOT NULL')}" for c in cols)
    didx = ",\n  ".join(f"KEY {q('ix_' + '_'.join(k))} ({', '.join(q(c) for c in k)})"
                        for k in INDEXES.get(table, ()))
    delta = (f"CREATE TABLE IF NOT EXISTS {q(table + '_delta')} (\n"
             f"  `sid` VARCHAR(32) NOT NULL,\n  `op` ENUM('upsert','delete') NOT NULL,\n"
             f"  `cols` JSON NULL,\n  {dbody},\n  PRIMARY KEY (`sid`, `id`),\n  KEY `ix_id` (`id`)"
             + (",\n  " + didx if didx else "") + "\n) ENGINE=InnoDB")
    return [base, delta]


SCENARIO_DDL = """CREATE TABLE IF NOT EXISTS `scenario` (
  `sid` VARCHAR(32) NOT NULL,
  `name` VARCHAR(255) NOT NULL,
  `parent_sid` VARCHAR(32) NULL,
  `owner` VARCHAR(64) NOT NULL DEFAULT '',
  `description` TEXT NULL,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  `changes` INT NOT NULL DEFAULT 0,
  PRIMARY KEY (`sid`),
  KEY `ix_parent` (`parent_sid`)
) ENGINE=InnoDB"""

META_DDL = """CREATE TABLE IF NOT EXISTS `meta` (
  `k` VARCHAR(64) NOT NULL,
  `v` TEXT NULL,
  PRIMARY KEY (`k`)
) ENGINE=InnoDB"""


def all_ddl() -> list[str]:
    out = [SCENARIO_DDL, META_DDL]
    for t in SCHEMA:
        out.extend(ddl(t))
    return out


def all_tables() -> list[str]:
    out = ["scenario", "meta"]
    for t in SCHEMA:
        out.extend([t, t + "_delta"])
    return out
