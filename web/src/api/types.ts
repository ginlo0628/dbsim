/* Shapes of the DeltaSim JSON API as the front end consumes them
 * (CONTRACTS.md §8, §24, §29, §31, §32 and the v7 appendix §35–§39).
 * Field names are the wire names; nothing is renamed on the way in.
 */

// ------------------------------------------------------------------ auth

/** am = Account Manager (demand conversion), buod = mid/long-term planner (balance check), ppd = near-term planner */
export type Role = "planner" | "admin" | "am" | "buod" | "ppd";

export interface User {
  username: string;
  name: string;
  role: Role;
  created_at?: string;
}

export interface LoginOut {
  token: string;
  user: User;
}

// ------------------------------------------------------------- scenarios

export type ScenarioStatus = "active" | "committed";

export interface Recompute {
  mode?: string;
  recomputed?: number;
  ms?: number;
  total_nodes?: number;
}

export interface Scenario {
  sid: string;
  name: string;
  owner: string;
  parent: string | null;
  children: string[];
  description: string;
  status: ScenarioStatus;
  created_at: string;
  updated_at: string;
  changes: number;
  /** Engine facts — shown only in the admin area. */
  delta_cells?: number;
  mem_kb?: number;
  last_recompute?: Recompute | null;
  /** §73: the master-data version this scenario reads, and how far behind the base it is */
  base_ver?: number;
  master_ver?: number;
  stale?: boolean;
  behind?: ScenarioBehind | null;
  pinned_cells?: number;
}

export interface StateOut {
  today: string;
  loaded: boolean;
  preset: string | null;
  presets: string[];
  /** §73 */
  master_ver?: number;
  scenario_limit?: number;
  /** real data sets (Maestro worksheet exports), listed apart from the synthetic presets */
  datasets?: string[];
  dataset_labels?: Record<string, string>;
  dataset_today?: Record<string, string | null>;
  counts: Record<string, number>;
  load_ms: number;
  full_ms: number;
  scenarios: Scenario[];
  base_mem_mb: number;
  tables: string[];
}

export interface ChangeIn {
  table: string;
  key: string;
  col: string;
  value: unknown;
}

export interface ChangeLogEntry {
  ts: string;
  user: string;
  table: string;
  key: string;
  col: string;
  before: unknown;
  after: unknown;
  recomputed?: number;
}

export interface ChangeFailure {
  i: number;
  table: string;
  key: string;
  col: string;
  error: string;
}

export interface ChangesOut {
  applied: number;
  failed: ChangeFailure[];
  kpis: Kpis;
  ms: number;
}

export interface CommitOut {
  cells: number;
  rows: number;
  touched_nodes?: number;
  propagated?: { sid: string; owner: string; name?: string; recomputed: number; ms: number }[];
}

// ------------------------------------------------------------------ kpis

export interface KpiNumbers {
  late_orders: number;
  late_nodes: number;
  max_late_days: number;
  shortage_nodes: number;
  planned_orders: number;
  over_ceiling_rows: number;
  over_ceiling_qty: number;
  unforecast_nodes: number;
  total_nodes: number;
}

export interface TopLate {
  node: string;
  part: string;
  site: string;
  late_days: number;
  orders: number;
}

export interface Kpis extends KpiNumbers {
  vs: KpiNumbers | null;
  top_late: TopLate[];
}

// §70.7 scenario compare (GET /api/scenario/{a}/diff?vs={b})
export interface DiffCell {
  table: string;
  key: string;
  col: string;
  a: unknown;
  b: unknown;
  /** who holds an overlay for the cell */
  side: "a" | "b" | "both";
  /** §73: "enterprise" when the holding side keeps an older master value (a pin), not an edit */
  origin?: "mine" | "enterprise";
}

export interface DiffDecisionTable {
  key: string[];
  columns: string[];
  total_a: number;
  total_b: number;
  same: number;
  only_a: unknown[][];
  only_b: unknown[][];
  changed: { key: string; a: unknown[]; b: unknown[]; cols: string[] }[];
  truncated?: boolean;
  error?: string;
}

export interface DiffOut {
  a: string;
  b: string;
  cells: DiffCell[];
  truncated: boolean;
  kpis: { a: KpiNumbers; b: KpiNumbers; delta: KpiNumbers };
  decisions: Record<string, DiffDecisionTable>;
  labels: Record<string, { zh: string; en: string }>;
  late_delta: number | null;
  planned_delta: number | null;
  max_late_delta: number | null;
}

// ---------------------------------------------------------------- tables

/** "derived" (§67): user-defined tables materialised from a query over the other layers */
export type Layer = "input" | "control" | "calculated" | "derived";

/** A backend label: a plain string (older payloads) or a bilingual object (§53); read it with pickLabel(). */
export type LabelText = string | { en?: string; zh?: string };

export interface LayerInfo {
  zh: string;
  desc: LabelText;
  persist: string;
  /** §53 */
  label?: LabelText;
}

export interface TableMeta {
  name: string;
  layer: Layer;
  zh: string;
  desc: LabelText;
  /** §53 */
  label?: LabelText;
  source: string;
  editable: boolean;
  persisted: boolean;
  key: string;
  columns: string[];
  rows: number | null;
  /** input-layer tables can be changed in a what-if scenario */
  whatif: boolean;
  /** section 63 / 64: engine-written decision rows (DECISION_TABLES) -- rewritten on every plan, never editable */
  engine_output?: boolean;
  spec?: string;
  note?: string;
  /** §67.6 derived tables only: hidden from planners when false; refresh mode; publish destination */
  visible?: boolean;
  refresh?: DerivedRefresh;
  publish?: DerivedPublish | null;
}

export interface TablesOut {
  /** older backends have no "derived" layer */
  layers: Partial<Record<Layer, LayerInfo>>;
  tables: TableMeta[];
  sid: string;
}

// ------------------------------------------- engine decision tables (§63, §64)

/**
 * Decision tables ("decisions as data", §63 / §63.6 / §64): input-layer rows a
 * global pass rewrites on every plan. The data browser and table worksheets list
 * them read-only; what-if edits are refused (400). §63 brought ConstraintDeferral
 * (capacity) and SubstitutionDecision (substitution); §64 adds AllocationDecision
 * (priority allocation, §64.2) and MlsDecision (simplified MLS, §64.5).
 */
export const DECISION_TABLES = ["ConstraintDeferral", "SubstitutionDecision", "AllocationDecision", "MlsDecision"] as const;
export type DecisionTable = (typeof DECISION_TABLES)[number];
export const isDecisionTable = (name: string | undefined | null): name is DecisionTable =>
  !!name && (DECISION_TABLES as readonly string[]).includes(name);

/** §64 calculated tables (publish), alongside §63.1 CapacityLoad; all read-only. */
export const WAVE3_CALC_TABLES = ["ATP", "Allocation", "WhereUsedDemand", "WhereUsedSupply"] as const;
export type Wave3CalcTable = (typeof WAVE3_CALC_TABLES)[number];

/** §63.1 CapacityLoad: one constraint × bucket (the seed workbook "Capacity"). */
export interface CapacityLoadRow extends Record<string, unknown> {
  constraint: string;
  site?: string;
  /** first day of the bucket, YYYY-MM-DD */
  bucket: string;
  available: number;
  load: number;
  /** load / available; null when available is 0 */
  utilization?: number | null;
  overload: number;
}

/** §64.1 ATP: promisable supply per node and date (the seed workbook "Promising"). */
export interface AtpRow extends Record<string, unknown> {
  node: string;
  date: string;
  available: number;
  consumed: number;
  remaining: number;
}

/** §64.2 Allocation: one demand in one allocation bucket after the share rule ran. */
export interface AllocationRow extends Record<string, unknown> {
  node: string;
  bucket: string;
  demand_ref: string;
  customer?: string;
  priority?: number | string;
  requested: number;
  allocated: number;
  short: number;
}

/** §64.2 AllocationDecision (decision table): what the shape pass applies to a demand event. */
export interface AllocationDecisionRow extends Record<string, unknown> {
  id: string;
  node: string;
  bucket: string;
  demand_ref: string;
  allocated_qty: number;
  short_qty: number;
}

/** §64.4 WhereUsedDemand: a supply pegged up to its top-level demand. */
export interface WhereUsedDemandRow extends Record<string, unknown> {
  top_demand: string;
  node: string;
  supply_ref: string;
  qty: number;
  level: number;
}

/** §64.4 WhereUsedSupply: the reverse view, a supply and the top-level demands it serves. */
export interface WhereUsedSupplyRow extends Record<string, unknown> {
  supply_ref: string;
  node: string;
  top_demand: string;
  qty: number;
}

/** §64.5 MlsDecision (decision table): the best candidate found for a late top-level demand. */
export interface MlsDecisionRow extends Record<string, unknown> {
  id: string;
  demand_ref: string;
  node: string;
  /** candidate kind (release earlier, substitute, alternate source — wire names are the backend's) */
  action: string;
  param?: string | number | null;
  before_late: number;
  after_late: number;
}

export interface TableOut {
  name: string;
  layer: Layer;
  zh: string;
  desc: string;
  editable: boolean;
  persisted: boolean;
  key: string;
  columns: string[];
  rows: unknown[][];
  total: number;
  offset: number;
  limit: number;
  enums: Record<string, string[]>;
}

export interface CellOut {
  table: string;
  key: string;
  col: string;
  before: unknown;
  after: unknown;
}

// ------------------------------------------------- workbooks / worksheets

/** §68.1 — every Excel-style chart type a table worksheet can be shown as on a dashboard */
export type Viz =
  | "table"
  | "kpi"
  | "bar"
  | "barh"
  | "line"
  | "area"
  | "pie"
  | "donut"
  | "scatter"
  | "bubble"
  | "combo"
  | "waterfall"
  | "funnel"
  | "treemap"
  | "histogram"
  | "radar"
  | "gauge"
  | "heatmap"
  | "sparkline";

export type ChartStacked = "none" | "stack" | "percent";
export type ChartSort = "value" | "label";

/** one aggregated series (wide format: several measures → several series) */
export interface ChartMeasure {
  col: string;
  agg: Agg;
  as?: string;
}

/** §68.1 chart settings of a table worksheet; absent → derived from group_by / measure / agg */
export interface ChartConfig {
  /** category column (X axis / slices / treemap leaves) */
  category?: string;
  /** second grouping → several series (long format); treemap parent; heatmap column dimension */
  series_by?: string;
  /** empty = row count */
  measures?: ChartMeasure[];
  /** scatter / bubble row-level columns (not aggregated) */
  x?: string;
  y?: string;
  size?: string;
  /** histogram bins (default 10, equal width) */
  bins?: number;
  /** category cap (default 30) */
  top_n?: number;
  sort?: ChartSort;
  stacked?: ChartStacked;
  cumulative?: boolean;
  /** kpi / gauge target */
  target?: number | null;
  /** series names on the secondary axis (combo / line) */
  secondary?: string[];
  /** series names drawn as lines in a combo chart */
  line_series?: string[];
}

// §68.2 server-side chart output

export interface ChartSeries {
  name: string;
  values: (number | null)[];
  axis?: "primary" | "secondary";
  kind?: "bar" | "line" | "area";
}

export interface ChartPoint {
  x: number | string;
  y: number;
  size?: number;
  label?: string;
}

export interface ChartBin {
  from: number;
  to: number;
  count: number;
}

export interface ChartStep {
  label: string;
  delta: number;
  start: number;
  end: number;
}

export interface ChartTreeNode {
  name: string;
  parent?: string | null;
  value: number;
}

export interface ChartMatrix {
  rows: string[];
  cols: string[];
  values: (number | null)[][];
}

export interface ChartOut {
  type: Viz | string;
  categories?: string[];
  series?: ChartSeries[];
  /** scatter / bubble (≤ 2,000 points) */
  points?: ChartPoint[];
  /** histogram */
  bins?: ChartBin[];
  /** waterfall: start + running totals */
  steps?: ChartStep[];
  /** treemap */
  tree?: ChartTreeNode[];
  /** heatmap */
  matrix?: ChartMatrix;
  total?: number;
  target?: number | null;
  truncated?: boolean;
}
/** "distinct" = number of distinct non-null values of `measure` (e.g. nodes with a planned order) */
export type Agg = "sum" | "count" | "avg" | "max" | "min" | "distinct";
export type WhereOp = "=" | "!=" | ">" | ">=" | "<" | "<=" | "contains";

/** §77.6 data grids also filter with these (the user-table query, CONTRACTS.md §77.2) */
export type UtExtraOp = "starts" | "in" | "empty" | "not_empty";

export interface Where {
  col: string;
  op: WhereOp | UtExtraOp;
  /** a list for "in"; ignored for empty / not_empty */
  value: string | number | (string | number)[];
}

export type Measure = "projected" | "demand" | "sched_receipt" | "planned_receipt";
export type Bucket = "week" | "month";

export interface PivotConfig {
  measure: Measure;
  bucket: Bucket;
  q?: string;
  type?: string;
  site?: string;
  only_late?: boolean;
}

/** §77: datagrid = maintenance grid over a user table; sql = one SELECT shown as a table, chart / KPI or pivot */
export type SheetKind = "table" | "pivot" | "crosstab" | "network" | "bom" | "balance" | "datagrid" | "sql";

// ------------------------------------------------------- balance check (§57)

/** §83: CASD = the items their planning group keeps CASD on, PBOM = every SCM Planning BOM item.
 *  The server still answers the three old levels; the pages no longer ask for them. */
export type BalanceLevel = "CASD" | "PBOM";
export type BalanceMeasure = "both" | "demand" | "supply" | "balance" | "casd" | "shortage";
/** §57.3: the four lines a node expands into with Measure = both */
export type BalanceLine = "demand" | "supply" | "planned" | "balance";

/** Worksheet kind "balance" and the /balance page's own block. */
export interface BalanceConfig {
  level?: BalanceLevel;
  months?: number;
  measure?: BalanceMeasure;
  only_short?: boolean;
  /** first month YYYY-MM; empty = this month */
  from?: string;
  q?: string;
  /** §60: product group filter; empty = all groups */
  group?: string;
  /** §83: planning group filter (a view choice, not saved with the sheet); empty = all */
  pgroup?: string;
  /** §83: also list the items with nothing in the window (a view choice) */
  idle?: boolean;
}

export interface BalanceCell {
  demand: number;
  orders: number;
  forecast: number;
  supply: number;
  onhand: number;
  sr: number;
  fe_supply: number;
  wip: number;
  planned: number;
  /** cumulative supply − cumulative demand (opening on-hand included) */
  balance: number;
  /** current ceiling (role=ceiling ForecastDetail); null = none set */
  casd: number | null;
  short: boolean;
  /** §62.5 (optional, v15 backends): planning time fence date of the node, YYYY-MM-DD */
  ptf_date?: string | null;
  /** §62.5 (optional): planned-order exceptions this month — a count, a list, or {kind: count} */
  exceptions?: BalanceExceptions;
  /** §63.4 (optional, v16 backends): quantity scrapped this month — expired lots removed from the balance (PartType.expiry_rule = Use) */
  scrap?: number | null;
}

/** §62.5: exception info as the backend may ship it; the drawer summarises any of these shapes. */
export type BalanceExceptions = number | string | string[] | Record<string, number> | null;

/**
 * The exception kinds a planned order may carry: §62.5 frozen (inside the PTF),
 * no_orders (OrderGenerationRule = NoOrders), max_orders (GlobalSetting.MaxPlannedOrders
 * hit) and §63.1 deferred (pushed to a later bucket by a ConstraintDeferral).
 * The drawer lists these in this order; unknown kinds follow with their wire name.
 */
export const EXCEPTION_KINDS = ["frozen", "no_orders", "max_orders", "deferred"] as const;
export type ExceptionKind = (typeof EXCEPTION_KINDS)[number];

export interface BalanceRow {
  node: string;
  part: string;
  site: string;
  type: string;
  tm6: string;
  stage: string;
  /** front-end (WF) part: its demand is the back end's supply */
  fe: boolean;
  /** §60: the node's product group ("default" when none applies); absent on pre-v13 backends */
  group?: string;
  /** §83: the stages this item carries CASD for; empty = not a CASD point */
  casd_at?: string[];
  /** §83: the planning group that decides where CASD sits (id and the name shown) */
  pgroup?: string;
  pgroup_label?: string;
  cells: Record<string, BalanceCell>;
  shortage_total: number;
  late_days: number;
  /** §62.5 (optional, v15 backends): the node's planning time fence date, YYYY-MM-DD */
  ptf_date?: string | null;
  /** §62.5 (optional): planned-order exceptions over the horizon (same shapes as the cell's) */
  exceptions?: BalanceExceptions;
  /** §63.4 (optional): quantity scrapped over the horizon */
  scrap?: number | null;
}

export interface BalanceMonthTotals {
  demand?: number;
  supply?: number;
  balance?: number;
  short_nodes?: number;
}

/**
 * One bucket of the node's plan (NodePlan row, §62.5 / §63.4): the wire
 * columns the drawer reads; everything else stays loose.
 */
export interface NodePlanRow extends Record<string, unknown> {
  /** first day of the bucket, YYYY-MM-DD */
  bucket?: string;
  demand?: number;
  sched_receipt?: number;
  planned_receipt?: number;
  projected?: number;
  /** §62.5: safety target in force at the end of the bucket */
  safety?: number;
  /** §63.4: expired lots scrapped in the bucket (PartType.expiry_rule = Use) */
  scrap?: number;
}

/**
 * GET /api/scenario/{sid}/node — one node's plan: the bucketed table, its
 * planned orders and events. §62.5: the balance payload is pinned, so the
 * node's planning time fence date and exception counts travel here instead.
 * §63.4: the scrap quantity rides along the same way (per bucket in `rows`,
 * optionally as a node total in `scrap`); §63.1 adds the `deferred` exception kind.
 */
export interface NodeOut {
  node: string;
  part: Record<string, unknown>;
  rows: NodePlanRow[];
  planned: Record<string, unknown>[];
  events: Record<string, unknown>[];
  /** §62.5: the node's planning time fence date (YYYY-MM-DD); null = no fence */
  ptf_date?: string | null;
  /** §62.5 / §63.1: {exception kind: count} over the node's planned orders ({} when none); kinds per EXCEPTION_KINDS */
  exceptions?: Record<string, number>;
  /** §63.4 (optional): total quantity scrapped over the node's horizon */
  scrap?: number | null;
  /**
   * §64.2 (optional, v17 backends): the node's allocation outcome — a summary
   * object, a list of Allocation / AllocationDecision rows, or absent. The
   * drawer also reads `kind: "unmet"` events in `events` and an `unmet` /
   * `short` column on `rows`.
   */
  allocation?: NodeAllocation | NodeAllocationRow[] | null;
  allocations?: NodeAllocationRow[] | null;
  /** §64.2 (optional): quantity left unmet over the horizon */
  unmet?: number | null;
  /** §64.5 (optional): MLS decisions that name this node (or its top-level demands), in any of these fields */
  mls?: MlsAction[] | { actions?: MlsAction[]; decisions?: MlsAction[]; rows?: MlsAction[] } | null;
  mls_decisions?: MlsAction[] | null;
  mls_actions?: MlsAction[] | null;
}

/** §64.2: a node-level allocation summary as the backend may ship it (every field optional). */
export interface NodeAllocation extends Record<string, unknown> {
  requested?: number;
  allocated?: number;
  short?: number;
  unmet?: number;
}

/** §64.2: one Allocation / AllocationDecision row on the node payload (either column spelling). */
export interface NodeAllocationRow extends Record<string, unknown> {
  bucket?: string;
  demand_ref?: string;
  requested?: number;
  allocated?: number;
  allocated_qty?: number;
  short?: number;
  short_qty?: number;
}

/** §64.5: one MLS decision as the drawer lists it (MlsDecision columns, all optional but `action`). */
export interface MlsAction extends Record<string, unknown> {
  action: string;
  demand_ref?: string;
  node?: string;
  param?: string | number | null;
  before_late?: number;
  after_late?: number;
}

// -------------------------------------------------- promising (§64.1)

/** POST /api/scenario/{sid}/atp — the body (§64.1). */
export interface AtpIn {
  /** "PART@SITE" */
  node: string;
  qty: number;
  /** YYYY-MM-DD */
  date: string;
}

export interface AtpByDate {
  date: string;
  qty: number;
}

/** POST /api/scenario/{sid}/atp → available-to-promise; the scenario is not changed. */
export interface AtpOut {
  node?: string;
  /** promisable quantity by the asked date */
  available: number;
  /** cumulative (or per-date) availability steps */
  by_date: AtpByDate[];
  /** the supplies the quantity comes from (shape left to the backend) */
  source?: unknown[];
  ms?: number;
}

/** POST /api/scenario/{sid}/ctp — the body: the node (or part + site), the quantity and the asked date (§64.1 / legacy CtpIn). */
export interface CtpIn {
  node: string;
  part: string;
  site: string;
  qty: number;
  /** YYYY-MM-DD, sent under both names the backends know */
  date: string;
  due_date: string;
}

/** §64.1: one promised batch when Part.IncrementalRule = On. */
export interface CtpSegment {
  date: string;
  qty: number;
}

export interface CtpBottleneck {
  node: string;
  late_days: number;
  qty: number;
}

/** POST /api/scenario/{sid}/ctp → the quote (engine/passes/promise.py plus the §64.1 fields). */
export interface CtpOut {
  demand_id?: string;
  part: string;
  site: string;
  qty: number;
  due_date: string;
  promise_date: string;
  late_days: number;
  feasible: boolean;
  bottlenecks: CtpBottleneck[];
  /** §64.1: several (date, qty) batches when Part.IncrementalRule = On */
  segments?: CtpSegment[];
  /** §64.1: days late against IndependentDemand.RequestDate (OrderPriority.TwoDatePlanningRule = UseRequestDate) */
  request_late_days?: number | null;
  nodes_recomputed?: number;
  ms?: number;
  scenario?: string | null;
}

/** §60.4: one product group inside the query's range. */
export interface BalanceGroup {
  id: string;
  nodes: number;
  short_nodes: number;
}

export interface BalanceOut {
  level: BalanceLevel;
  months: string[];
  rows: BalanceRow[];
  totals?: Record<string, BalanceMonthTotals>;
  /** §60.4: groups present in this query's range (absent on pre-v13 backends) */
  groups?: BalanceGroup[];
  /** §60.4: the balance profile of every group in `groups` */
  profiles?: Record<string, ProductGroupRow>;
  /** §83: planning groups in this query's range */
  pgroups?: { id: string; label: string; nodes: number }[];
  /** §83: how the data set groups its items and whether any CASD placement is saved */
  placement?: { by: CasdPlacementBy; item_tier: string; configured: boolean };
  /** §83: items left out because nothing happens in the window (level PBOM with idle=false) */
  idle_hidden?: number;
  ms: number;
}

// ------------------------------------------------- CASD placement (§83)

export type CasdPlacementBy = "family" | "tm6" | "technology" | "product_group";
export interface CasdPlacementGroup {
  id: string;
  label: string;
  /** SCM Planning BOM items in the group */
  items: number;
  /** items the group keeps CASD on (as saved) */
  matched: number;
  /** the group has a rule of its own; otherwise it follows the default */
  own: boolean;
  /** the stage codes in force for the group */
  points: string[];
}
export interface CasdPlacementChoice {
  code: string;
  nodes: number;
  /** set when the code is a sub-segment: the stage codes it sits inside */
  within: string[];
}
export interface CasdPlacementOut {
  dataset: string;
  by: CasdPlacementBy;
  by_options: CasdPlacementBy[];
  item_tier: string;
  items: number;
  default: string[];
  groups: CasdPlacementGroup[];
  choices: CasdPlacementChoice[];
  /** CASD points over all groups */
  points: number;
  can_edit: boolean;
}

// ------------------------------------------------- product groups (§60)

export type YesNo = "Y" | "N";

/**
 * One row of the ProductGroup control table (§60.2); wire column names.
 * List columns are comma-separated strings; "" means "no filter" for the
 * category / type filters and "none" for wip_types / sr_ignore_types.
 */
export interface ProductGroupRow {
  id: string;
  value: string;
  description: string;
  /** count real orders (IndependentDemand) as demand */
  orders_count: YesNo | string;
  /** orders consume the ceiling (N = always plain, on top of the ceiling) */
  orders_consume: YesNo | string;
  /** role=demand categories that count; "" = all */
  forecast_categories: string;
  /** role=ceiling categories that count; "" = all */
  ceiling_categories: string;
  /** OnHand.Type values that count; "" = all */
  onhand_types: string;
  /** which FE* ScheduledReceipt types count; "" = all */
  fe_types: string;
  /** ScheduledReceipt types bucketed as WIP in the balance view; "" = nothing is bucketed as WIP */
  wip_types: string;
  /** ScheduledReceipt types ignored everywhere */
  sr_ignore_types: string;
  /** balance supply includes MRP planned receipts */
  planned_count: YesNo | string;
  /** default horizon of the balance view, in months */
  horizon_months: number;
}

/** The editable (non-key) columns of a ProductGroup row. */
export type ProductGroupCol = Exclude<keyof ProductGroupRow, "id" | "value">;

export type ProductGroupPatch = Partial<Pick<ProductGroupRow, ProductGroupCol>>;

/** §60.5: pick lists offered by the matrix editor's list cells. */
export interface ProductGroupChoices {
  forecast_categories: string[];
  ceiling_categories: string[];
  onhand_types: string[];
  sr_types: string[];
}

export interface ProductGroupsOut {
  rows: ProductGroupRow[];
  columns: string[];
  enums: Record<string, string[]>;
  choices: ProductGroupChoices;
  /** nodes per group id */
  node_counts: Record<string, number>;
  /** the six example profiles, written by productGroupsExample() */
  example: Record<string, Partial<ProductGroupRow>>;
}

/** One scenario replanned after a product-group write (the base and / or its descendants). */
export interface ProductGroupPropagated {
  sid: string;
  owner: string;
  name: string;
  recomputed: number;
  ms: number;
}

/** Replan facts a control write may report (the contract leaves the envelope to the backend). */
export interface ProductGroupWriteFacts {
  recomputed?: number;
  propagated?: ProductGroupPropagated[];
  ms?: number;
}

/** POST /api/control/product-groups → the new row (possibly with replan facts). */
export type ProductGroupCreateOut = ProductGroupRow & ProductGroupWriteFacts;

/** One cell a PATCH actually changed (cells already holding the value are skipped). */
export interface ProductGroupApplied {
  col: ProductGroupCol;
  before: unknown;
  after: unknown;
  recomputed: number;
}

/** PATCH /api/control/product-groups/{id} → the group's full row after the write plus the replan facts. */
export interface ProductGroupPatchOut {
  id: string;
  row: ProductGroupRow;
  applied: ProductGroupApplied[];
  /** nodes replanned in the base scenario (sum over `applied`) */
  recomputed: number;
  /** scenarios below the base that were replanned (empty when nothing changed) */
  propagated?: ProductGroupPropagated[];
  ms: number;
}

/** DELETE /api/control/product-groups/{id} → the deleted group's id plus replan facts. */
export interface ProductGroupDeleteOut extends ProductGroupWriteFacts {
  deleted?: string;
}

/** POST /api/control/product-groups/example → how many groups were written (plus which rows were created and how many cells changed). */
export interface ProductGroupExampleOut extends ProductGroupWriteFacts {
  written: number;
  inserted?: string[];
  cells?: number;
}

export interface BalanceCasdRow {
  node: string;
  month: string;
  qty: number;
}

export interface BalanceCasdOut {
  written: number;
  recomputed: number;
  ms: number;
}

export type JoinType = "left" | "inner";
export type JoinMode = "first" | "expand" | "aggregate";
export type JoinAgg = Agg | "first";

/** §49 mode=aggregate: one output column per entry, named prefix + (as ?? "<agg>_<col>") */
export interface JoinAggregate {
  /** may be omitted for count */
  col?: string;
  agg: JoinAgg;
  as?: string;
}

/** §42/§49: join to another registry table. */
export interface Join {
  table: string;
  /** [left column (base table or an earlier join), right column] pairs */
  on: [string, string][];
  /** default left; inner drops unmatched base rows */
  type?: JoinType;
  /** default first */
  mode?: JoinMode;
  /** mode=first: which matching row is "first" (default: right table order) */
  order?: { col: string; desc?: boolean } | null;
  /** right-table columns to bring in; empty = all right columns minus the join columns and id */
  columns?: string[];
  /** mode=aggregate */
  aggregates?: JoinAggregate[];
  /** brought-in column name = prefix + column; default "<table>." */
  prefix?: string;
}

/** §49: per-join statistics on the whole filtered set */
export interface JoinStats {
  table: string;
  mode: JoinMode;
  type: JoinType;
  prefix: string;
  matched: number;
  unmatched: number;
  rows_out: number;
}

/** §49: header grouping of the run's columns — base table first, then one per join */
export interface ColumnGroup {
  name: string;
  label: LabelText;
  columns: string[];
}

export interface JoinSuggestOut {
  pairs: [string, string][];
  reason: string;
}

/** §50 */
export type BomDirection = "down" | "up";

export interface BomConfig {
  part: string;
  site?: string;
  /** down = explode components (default); up = where-used */
  direction?: BomDirection;
  levels?: number;
  include_expired?: boolean;
}

/** §77.4 pivot write-back target of one value: a user table column; `keys` maps a dimension to a key column (default: same name) */
export interface CrosstabEdit {
  table: string;
  column: string;
  keys?: Record<string, string>;
}

/** §43; `label` and `edit` only in SQL worksheets (§77.4) */
export interface CrosstabValue {
  col: string;
  agg: Agg;
  label?: string;
  edit?: CrosstabEdit;
}

export interface CrosstabConfig {
  /** 1..3 row dimensions, in hierarchy order */
  rows: string[];
  /** 0..1 column dimension; date columns may carry ":year" | ":month" | ":week" */
  cols?: string[];
  /** 1..4 */
  values: CrosstabValue[];
  totals?: boolean;
  /** row cap (default 500) */
  limit?: number;
}

/** §41 */
export interface NetworkConfig {
  part: string;
  site?: string;
  up?: number;
  down?: number;
}

export interface Worksheet {
  id: string;
  name: string;
  kind: SheetKind;
  source?: string;
  joins?: Join[];
  columns?: string[];
  filter?: { q?: string; where?: Where[] };
  sort?: { col?: string; desc?: boolean };
  limit?: number;
  viz?: Viz;
  group_by?: string;
  measure?: string;
  agg?: Agg;
  /** §68.1 */
  chart?: ChartConfig;
  pivot?: PivotConfig;
  crosstab?: CrosstabConfig;
  network?: NetworkConfig;
  bom?: BomConfig;
  balance?: BalanceConfig;
  /** §77.6 datagrid: the user table and whether the grid is read-only */
  table?: string;
  readonly?: boolean;
  /** §77.4 sql: the SELECT and a line for the reader */
  sql?: string;
  description?: string;
  owner?: string;
  updated_at?: string;
}

export interface Tile {
  worksheet: string;
  w: number;
  h: number;
  title?: string;
}

export interface Workbook {
  id: string;
  kind: "workbook" | "dashboard";
  name: string;
  description?: string;
  owner: string;
  shared?: boolean;
  sheets?: string[];
  tiles?: Tile[];
  created_at?: string;
  updated_at?: string;
}

export interface WorkbooksOut {
  workbooks: Workbook[];
  worksheets: Worksheet[];
}

export interface Series {
  label: string;
  value: number;
}

export interface WsRunOut {
  columns: string[];
  rows: unknown[][];
  total: number;
  series: Series[];
  ms: number;
  /** §42 additions */
  offset?: number;
  limit?: number;
  /** the base table's key column */
  key?: string;
  /** base-table columns that may be edited (input layer, sid ≠ s0); else [] */
  editable_columns?: string[];
  /** §49 */
  joins?: JoinStats[];
  column_groups?: ColumnGroup[];
  /** §68.2: present when the worksheet has a chart viz (older backends send only `series`) */
  chart?: ChartOut;
}

// ------------------------------------------------------ derived tables (§67)

export type DerivedRefresh = "auto" | "manual";
export type DerivedAgg = Agg | "first";

/** output column, optionally renamed */
export interface DerivedColumn {
  col: string;
  as?: string;
}

export interface DerivedAggregate {
  col: string;
  agg: DerivedAgg;
  as?: string;
}

/** §67.2 query: source rows + joins + filter, then group_by / aggregates / column pick & rename */
export interface DerivedQuery {
  /** input / control / calculated table, or another derived table's id */
  source: string;
  joins?: Join[];
  filter?: { q?: string; where?: Where[] };
  /** empty = all columns unrenamed; with group_by only the group columns are renamed */
  columns?: DerivedColumn[];
  /** non-empty = one row per distinct combination; output = group_by columns + aggregates */
  group_by?: string[];
  /** ignored when group_by is empty */
  aggregates?: DerivedAggregate[];
}

/** admin only: replace an input table's base rows with the derived rows */
export interface DerivedPublish {
  table: string;
  mode: "replace";
  /** destination column → source column; same-named columns map themselves */
  map: Record<string, string>;
}

export interface DerivedStatus {
  rows: number;
  computed_at: string | null;
  ms: number;
  /** source stamp changed since the rows were computed (manual snapshots stay as they are) */
  stale: boolean;
  snapshot: boolean;
}

export interface DerivedDef {
  /** dv_[a-z0-9_]{1,40}; generated from the name when omitted on create; also the table name */
  id?: string;
  name: string;
  description?: string;
  owner?: string;
  created_at?: string;
  updated_at?: string;
  version?: number;
  query: DerivedQuery;
  /** output key column (paging and joins); empty = first output column */
  key?: string;
  visible?: boolean;
  refresh?: DerivedRefresh;
  publish?: DerivedPublish | null;
  /** GET /api/derived only */
  status?: DerivedStatus;
}

export interface DerivedOut {
  derived: DerivedDef[];
}

export interface DerivedPreviewOut {
  columns: string[];
  rows: unknown[][];
  total: number;
  ms: number;
}

export interface DerivedPublishOut {
  table: string;
  published_rows: number;
  replanned_ms: number;
}

export type DerivedNodeKind = "table" | "derived" | "worksheet";

/** §67.8 lineage: a column of a table (col null = the table's rows, for a row count) */
export interface LineageRef {
  table: string;
  col: string | null;
}

/** one output column of a derived table and the upstream column it was made from */
export interface LineageColumn {
  col: string;
  from: LineageRef | null;
  /** what happened on the way, in order: join, agg:<agg>, group, rename, count, synthetic */
  via: string[];
}

export interface LineageJoin {
  table: string;
  type: JoinType;
  mode: JoinMode;
  prefix: string;
  on: { left: string; right: string; left_from: LineageRef | null }[];
  /** output names the join contributed */
  columns: string[];
}

/** §67.8 column lineage of one derived table, one step up */
export interface LineageDef {
  source: string;
  joins: LineageJoin[];
  filter: { q: string; where: (Where & { from: LineageRef | null })[] };
  group_by: { col: string; from: LineageRef | null }[];
  columns: LineageColumn[];
}

export interface LineageNode {
  id: string;
  kind: "table" | "derived";
  layer: Layer | null;
  /** derived tables: the definition's name */
  name: string | null;
  visible?: boolean;
  refresh?: DerivedRefresh;
  columns: string[];
}

export interface LineageEdge {
  from: string;
  to: string;
  role: "source" | "join";
  type?: JoinType;
  mode?: JoinMode;
  prefix?: string;
  on?: LineageJoin["on"];
  columns?: string[];
}

export interface LineageStep {
  node: string;
  col: string | null;
  /** absent on the last step when it is a real table column */
  via?: string[];
}

/** GET /api/derived/{id}/lineage */
export interface DerivedLineageOut {
  root: string;
  nodes: LineageNode[];
  edges: LineageEdge[];
  lineage: Record<string, LineageDef>;
  /** every root column followed back to a base table */
  trace: Record<string, LineageStep[]>;
}

export interface DerivedGraph {
  nodes: { id: string; kind: DerivedNodeKind }[];
  edges: [string, string][];
}

// ------------------------------------------------------------------- bom

export interface BomRow {
  id: string;
  parent_id: string | null;
  level: number;
  node: string;
  part: string;
  site: string;
  type: string;
  family: string;
  qty_per: number | null;
  scrap: number | null;
  bom_type: string | null;
  option_ratio: number | null;
  alternate: string | null;
  effective_in: string | null;
  effective_out: string | null;
  /** as_of falls inside the effectivity window (null bounds = open) */
  effective: boolean;
  /** usage per one unit of the root along this path */
  cum_qty: number;
  lead_time: number | null;
  yield: number | null;
  onhand: number;
  late_days: number;
  shortage: boolean;
  children: number;
  /** the path came back to an ancestor and was cut here */
  cycle?: boolean;
}

export interface BomOut {
  root: { node: string; part: string; site: string; type: string; family: string };
  direction: BomDirection;
  levels: number;
  as_of: string;
  /** depth-first, with parent_id, so a tree can be rebuilt */
  rows: BomRow[];
  total: number;
  truncated: boolean;
  ms: number;
}

// -------------------------------------------------------------- crosstab

export interface CrosstabValueOut extends Omit<CrosstabValue, "label"> {
  label: LabelText;
}

export interface CrosstabRow {
  keys: string[];
  /** col key → one value per `values` entry; missing cells are absent */
  cells: Record<string, (number | null)[]>;
  total: (number | null)[];
}

export interface CrosstabOut {
  rows: string[];
  /** a single "(all)" label when there is no column dimension */
  cols: string[];
  values: CrosstabValueOut[];
  data: CrosstabRow[];
  col_totals: Record<string, (number | null)[]>;
  grand_total: (number | null)[];
  total_rows: number;
  truncated: boolean;
  ms: number;
}

// --------------------------------------------------------------- network

export interface NetworkNode {
  node: string;
  part: string;
  site: string;
  type: string;
  family: string;
  /** negative = upstream (supplies the root), 0 = root, positive = downstream (uses the root) */
  level: number;
  onhand: number;
  late_days: number;
  planned_orders: number;
  demand: number;
  sched_receipt: number;
  planned_receipt: number;
  projected_min: number;
  lead_time: number | null;
  yield: number | null;
  shortage: boolean;
}

export interface NetworkEdge {
  /** upstream node (component / transfer source) */
  source: string;
  /** downstream node (assembly / transfer destination) */
  target: string;
  kind: "bom" | "transfer";
  qty_per: number | null;
  ratio: number | null;
}

export interface NetworkOut {
  root: string;
  up: number;
  down: number;
  nodes: NetworkNode[];
  edges: NetworkEdge[];
  truncated: boolean;
  ms: number;
}

// ----------------------------------------------------------------- pivot

export type PivotSort = "node" | "late_days" | "onhand";

export interface PivotParams {
  measure: Measure;
  bucket: Bucket;
  q?: string;
  type?: string;
  site?: string;
  only_late?: boolean;
  sort?: PivotSort;
  desc?: boolean;
  offset?: number;
  limit?: number;
}

export interface CompareCell {
  a: number;
  b: number;
  d: number;
}

export interface PivotRow {
  node: string;
  part: string;
  site: string;
  type: string;
  family: string;
  uom: string;
  onhand: number;
  late_days: number;
  planned_orders: number;
  late_days_b?: number;
  planned_orders_b?: number;
  cells: Record<string, number | CompareCell>;
}

export interface PivotOut {
  measure: Measure;
  bucket: Bucket;
  columns: string[];
  rows: PivotRow[];
  total: number;
  offset: number;
  limit: number;
  ms: number;
  changed_cells?: number;
  rows_changed?: number;
  hint?: string | null;
}

// ----------------------------------------------------------------- admin

export interface ControlStatus {
  exists: boolean;
  path: string;
  saved_at: string | null;
  rows: number;
  tables: string[];
  error?: string;
}

/** §47 GET /api/admin/persistence (also embedded in /api/admin/engine). */
/** section 86: every MariaDB table in use, what it is for and its DDL */
export interface DbSchemaDatabase {
  name: string;
  role: "main" | "app";
  exists: boolean;
  charset: string | null;
  collation: string | null;
  error: string | null;
  tables?: number;
}

export interface DbSchemaGroup {
  key: string;
  role: "main" | "app" | null;
  db: string | null;
  /** the module (and function) that creates the tables of this family */
  module: string;
  /** true: the columns follow the data, so there is a naming rule and a template instead of one DDL */
  generated: boolean;
  name_rule: string | null;
  label: LabelText;
  desc: LabelText;
  created: LabelText;
  template: string | null;
  tables: number;
}

export interface DbSchemaTable {
  db: string;
  role: "main" | "app";
  /** as the program spells it (a Windows server stores table names in lower case) */
  name: string;
  group: string;
  fixed: boolean;
  /** false: a fixed table the database does not have yet; the DDL then comes from the code */
  exists: boolean;
  purpose: LabelText;
  note: LabelText | null;
  /** InnoDB's estimate, not an exact count */
  rows: number | null;
  bytes: number | null;
  columns: number | null;
  created_at: string | null;
  ddl: string;
  source: "database" | "code";
}

export interface DbSchemaOut {
  server: { version: string | null; lower_case_table_names: number | null };
  databases: DbSchemaDatabase[];
  groups: DbSchemaGroup[];
  tables: DbSchemaTable[];
  /** the statements that create the databases and accounts; passwords are placeholders */
  setup_sql: LabelText;
  counts: { tables: number; fixed: number; generated: number; missing: number; other: number };
}

export interface AdminPersistence {
  path: string;
  size_bytes: number;
  journal_mode: string;
  counts: { loads: number; scenarios: number; events: number; audit: number };
  last_load: { id: number; preset: string; loaded_at: string; by: string } | null;
  autoload: boolean;
  db_ok: boolean;
}

/** §71 memory distribution: one base data set, then only what each scenario changed. */
export interface MemoryTable {
  name: string;
  rows: number;
  bytes: number;
}

export interface MemoryScenario {
  sid: string;
  name: string;
  parent: string | null;
  owner: string;
  is_base: boolean;
  status: ScenarioStatus | null;
  changes: number | null;
  updated_at: string | null;
  description: string | null;
  delta_cells: number;
  delta_bytes: number;
  total_nodes: number;
  own_nodes: number;
  result_bytes: number;
  pointer_bytes: number;
  cache_bytes: number;
  graph_bytes: number;
  graph_shared: boolean;
  planner: boolean;
  bytes: number;
  store_bytes?: number;
  pct_of_base: number | null;
  /** false while the sampled estimate stands in for the background exact walk */
  exact: boolean;
}

export interface MemoryOut {
  measured_at: string;
  ms: number;
  process: { rss_bytes: number | null; pid: number; python: string };
  base: {
    sid: string | null;
    store_bytes: number;
    tables: MemoryTable[];
    result_bytes: number;
    pointer_bytes: number;
    cache_bytes: number;
    graph_bytes: number;
    nodes: number;
    bytes: number;
  };
  scenarios: MemoryScenario[];
  totals: {
    branches: number;
    base_bytes: number;
    branch_bytes: number;
    accounted_bytes: number;
    other_bytes: number | null;
    full_copy_bytes: number;
    saving_x: number | null;
    delta_bytes: number;
    result_bytes: number;
    pointer_bytes: number;
    cache_bytes: number;
    graph_bytes: number;
    delta_cells: number;
    own_nodes: number;
    exact: boolean;
    pending: number;
  };
}

export interface AdminEngine {
  loaded: boolean;
  preset: string | null;
  presets: string[];
  counts: Record<string, number>;
  today: string;
  nodes: number;
  base_mem_mb: number;
  load_ms: number;
  full_ms: number;
  graph: Record<string, unknown>;
  scenarios: Scenario[];
  control: ControlStatus;
  workbooks_file: { exists: boolean; path: string; saved_at: string | null };
  /** §47: present once the persistence layer is in place */
  persistence?: AdminPersistence | null;
}

export type AuditKind =
  | "login"
  | "load"
  | "restore"
  | "change"
  | "commit"
  | "discard"
  | "branch"
  | "control"
  | "user";

export interface AuditEvent {
  id?: number;
  ts: string;
  user: string;
  kind: AuditKind;
  detail: string;
  sid?: string | null;
  load_id?: number | null;
}

export interface LoadOut {
  counts: Record<string, number>;
  load_ms: number;
  full_ms: number;
  nodes: number;
  /** §46: set when the previous generation's scenarios were replayed */
  restored?: { scenarios: number; events: number; ms: number } | null;
}

// ------------------------------------------------- admin queries (§47)

/** Scenario lifecycle as stored in the event log (adds the two terminal states). */
export type ScenarioLifecycle = "active" | "committed" | "discarded" | "archived";

/** Which load generation(s) a query covers. */
export type LoadScope = "current" | "all";

export interface AuditQuery {
  limit?: number;
  offset?: number;
  user?: string;
  kind?: AuditKind | "";
  sid?: string;
  q?: string;
  /** ISO date or datetime, UTC */
  since?: string;
  until?: string;
  load?: LoadScope;
}

export interface AuditOut {
  events: AuditEvent[];
  total: number;
}

export interface ChangesQuery {
  limit?: number;
  offset?: number;
  user?: string;
  sid?: string;
  table?: string;
  key?: string;
  col?: string;
  q?: string;
  since?: string;
  until?: string;
  load?: LoadScope;
}

export interface AdminChange {
  id: number;
  ts: string;
  user: string;
  sid: string;
  scenario: string;
  scenario_status: ScenarioLifecycle;
  kind: "change" | "demand";
  table: string;
  key: string;
  col: string;
  before: unknown;
  after: unknown;
  recomputed: number;
  load_id: number;
}

export interface AdminChangesOut {
  changes: AdminChange[];
  total: number;
}

export interface AdminScenario {
  id: number;
  load_id: number;
  preset: string;
  sid: string;
  name: string;
  owner: string;
  parent: string | null;
  description: string;
  status: ScenarioLifecycle;
  created_at: string;
  updated_at: string;
  committed_at: string | null;
  discarded_at: string | null;
  changes: number;
  in_memory: boolean;
}

export interface AdminScenariosOut {
  scenarios: AdminScenario[];
}

// ------------------------------------------- demand conversion (§55–§56)

/** Input-layer row of CustomerDemand (§55); wire column names. */
export interface CustomerDemandRow {
  id: string;
  CustomerId: string;
  CustomerSite: string;
  Product: string;
  Category: string;
  /** YYYY-MM */
  Month: string;
  InputUoM: "EA" | "WF" | "MEA" | string;
  Quantity: number;
  /** yyyymmdd */
  Version: string;
  Status: "New" | "Converted" | "Published" | string;
  ReceivedAt: string;
}

/** Input-layer row of DemandAllocation (§55); the what-if columns are AllocatedQty, AllocMonth and Note. */
export interface DemandAllocationRow {
  id: string;
  CustomerDemandId: string;
  CustomerId: string;
  Product: string;
  JDP: string;
  CASDP: string;
  SNP: string;
  TM6: string;
  Month: string;
  RequestedQty: number;
  RequestedWafers: number | null;
  AllocatedQty: number;
  AllocatedWafers: number | null;
  AllocMonth: string;
  Note: string;
  Status: "Draft" | "Published" | string;
  UpdatedBy: string;
}

export interface DemandConvertOut {
  converted: number;
  allocations: number;
  kept_edits: number;
  warnings: { id?: string; text: string }[];
  ms: number;
}

export interface DemandSummaryRow {
  customer: string;
  product: string;
  jdp: string;
  casdp: string;
  month: string;
  requested: number;
  allocated: number;
  cut_pct: number;
  shifted: boolean;
  wafers_req: number | null;
  wafers_alloc: number | null;
  published: boolean;
}

export interface DemandSummaryTotals {
  requested: number;
  allocated: number;
  cut_pct: number;
  wafers_req: number;
  wafers_alloc: number;
  customers: number;
  products: number;
}

/** §56.2 leaves the shape of an unmapped entry open: a product string or a row object. */
export type DemandUnmapped = string | Record<string, unknown>;

export interface DemandSummaryOut {
  rows: DemandSummaryRow[];
  totals: DemandSummaryTotals;
  unmapped: DemandUnmapped[];
}

export interface DemandPublishOut {
  published: number;
  forecast_rows: number;
  recomputed: number;
  ms: number;
}

export interface BenchOut {
  [k: string]: unknown;
}

// ------------------------------------------------- algorithm knobs (§61)

/** The families of §61.4 (§74 adds attributes), in that order (the Algorithms tab lists them even when a family has no knob yet). */
export const KNOB_FAMILIES = [
  "lead_time",
  "netting",
  "order_policy",
  "safety_stock",
  "sourcing",
  "mps_consumption",
  "scheduling",
  "promising",
  "pegging",
  "priority_allocation",
  "capacity",
  "substitution",
  "coproducts",
  "expiry",
  "effectivity",
  "pooling",
  "attributes",
  "mls",
  "forecasting",
  "optimization",
  "global",
] as const;

export type KnobFamily = (typeof KNOB_FAMILIES)[number];
/** §61.3 scopes; §63 adds "site" (Site.Calendar and other per-site knobs) */
export type KnobScope = "global" | "part" | "partsource" | "order" | "bom" | "group" | "customer" | "site";
export type KnobKind = "enum" | "yn" | "int" | "number" | "text" | "list" | "date";
export type KnobStatus = "implemented" | "partial" | "planned";
/**
 * The pass that reads a knob. "global" marks a decision knob: a global pass
 * (§63 capacity, substitution; §64 allocation, MLS) writes its outcome as
 * decision rows (DECISION_TABLES) that are recomputed on every plan, not stored
 * as data. The badge for it is shown only once the knob is implemented.
 */
export type KnobReadBy = "prepare" | "shape" | "net" | "explode" | "global" | "promise" | "conversion" | "balance";
export type KnobWave = 0 | 1 | 2 | 3 | 4;

/** enum/yn: the allowed values; int: [min, max]; other kinds: null */
export type KnobValues = string[] | [number, number] | null;

/**
 * One registered knob (§61.3 KnobSpec); wire field names. `family`, `scope`,
 * `kind`, `read_by` keep a string fallback so a backend registering a value
 * ahead of this file still renders.
 */
export interface KnobSpec {
  /** our key, same spelling as Maestro: "PartType.ProcessingRule" */
  name: string;
  /** the catalog's original name (same string when nothing was renamed); null for a knob that is ours alone */
  maestro: string | null;
  family: KnobFamily | string;
  scope: KnobScope | string;
  kind: KnobKind | string;
  values: KnobValues;
  /** built-in default (= v13 behaviour) */
  default: unknown;
  /** where the value lives (a control table or an input table); null = not materialised yet */
  table: string | null;
  column: string | null;
  read_by: KnobReadBy | string | null;
  status: KnobStatus;
  en: string;
  zh: string;
  wave: KnobWave | number;
}

/**
 * §61.5 "current": a summary of the present value — the control rows' values
 * (keyed by row, or as [row, value] pairs) or the text "per part" for
 * input-table knobs. The contract leaves the exact form to the backend, so
 * the UI formats whatever comes.
 */
export type KnobCurrent = string | number | boolean | null | unknown[] | Record<string, unknown>;

export interface KnobOut extends KnobSpec {
  current?: KnobCurrent;
  /** the value lives in a control table (edited inline) rather than on an input row */
  control?: boolean;
  /** the control table has one row (id "default"): ConversionPolicy, GlobalSetting */
  single?: boolean;
  /** {governed value: default} when the built-in default depends on the row (BOMType.RatioRule) */
  defaults_by_value?: Record<string, unknown>;
}

export interface KnobCounts {
  implemented: number;
  partial: number;
  planned: number;
}

export interface KnobFamilyOut {
  id: KnobFamily | string;
  en: string;
  zh: string;
  knobs: KnobOut[];
  counts?: KnobCounts;
}

/** GET /api/knobs */
export interface KnobsOut {
  families: KnobFamilyOut[];
  counts: KnobCounts;
  total?: number;
  /** false before a dataset is loaded: every `current` is then null */
  loaded?: boolean;
  /** the scenario the `current` values were read from (null when nothing is loaded) */
  sid?: string | null;
}

/** One of the 633 Maestro catalog entries (data/knobs_catalog.json); our_knob = the registered KnobSpec.name or null. */
export interface KnobCatalogEntry {
  name: string;
  family: KnobFamily | string;
  kind: string;
  values?: KnobValues | string;
  our_knob: string | null;
}

/** GET /api/knobs/catalog: data/knobs_catalog.json as is — a header plus the 633 entries. */
export interface KnobsCatalogFile {
  source?: string;
  /** the entry fields: ["name", "family", "kind", "values", "our_knob"] */
  fields?: string[];
  count?: number;
  /** entries whose our_knob names a registered knob */
  mapped?: number;
  entries: KnobCatalogEntry[];
}

/** The catalog payload; a bare list is tolerated for an older file. */
export type KnobsCatalogOut = KnobsCatalogFile | KnobCatalogEntry[];

// ------------------------------------------------------ BOM × BOP (§69.5)

/** One node of the TM32 BOM tree; `children` is already nested (not flat like BomRow). */
export interface BopNode {
  /** "{Part}@{Site}" */
  id: string;
  part: string;
  site: string;
  /** Make / Buy / Inactive */
  type: string;
  uom: string;
  /** WF, WF Bank, BP Bank, BP, CP, AS, FT or "" */
  service_stage: string;
  /** L1 (or deeper, when virtual) segment code; "" when the node is not a BOP segment */
  segment: string;
  rule: string;
  technology: string;
  material_category: string;
  comp_type: string;
  end_part: boolean;
  qty_per: number | null;
  cum_qty: number | null;
  level: number;
  children_count: number;
  children: BopNode[];
  /** expanded from the BOP rule in the response only (split > 0); not stored */
  virtual: boolean;
  late_days: number | null;
  onhand: number | null;
  lead_time: number | null;
  yield: number | null;
  /** §69.8 planning tier of the part; TM32 = an ordinary TM32 BOM part */
  tier: BopTier | null;
  /** §69.8 set when the node hangs under its parent through the SrcPartMappingToSNP mapping (not a BOM row); qty_per is null then */
  link: BopLink | null;
  /** §83 the stages this node carries CASD for; empty = not a CASD point */
  casd?: string[];
  /** §84 set when the mark comes from the SCM Planning BOM item this part is a source part of: that item's part name */
  casd_via?: string | null;
  /** §83 (node endpoint only) the planning group that decides where CASD sits */
  pgroup?: string | null;
}

/** §84 where the part at the root of a tree keeps its CASD. */
export interface BopCasdPoint {
  id: string;
  part: string;
  /** the stage the mark is named by (RW/RDL, CoW, AS…) */
  stage: string;
  /** the codes the planning group placed CASD on that this node answers to */
  codes: string[];
  via: string | null;
  level: number;
}
export interface BopCasdSummary {
  by: CasdPlacementBy;
  /** false = no CASD placement is saved for this data set */
  configured: boolean;
  group: string;
  group_label: string;
  /** the stage codes in force for the root's planning group */
  rule: string[];
  /** distinct stages of `points`, downstream first */
  stages: string[];
  points: BopCasdPoint[];
}

export type BopTier = "CASDP" | "JDP" | "SNP" | "TM32" | "Buy" | "other";
export type BopLink = "SrcPartMappingToSNP";
/** which parts /api/bop/endparts lists (§69.8); default end */
export type BopRootKind = "end" | "snp" | "jdp" | "casdp" | "pbom";
/** §85 `items` = the SCM Planning BOM items only, the site left out (a part's BOM is read from the row it is made at); `parts` = every row as stored */
export type BopView = "parts" | "items";

export interface BopTreeOut {
  root: BopNode;
  total: number;
  truncated: boolean;
  split: number;
  /** §84 where the root part keeps its CASD */
  casd?: BopCasdSummary;
  ms: number;
}

export interface BopSegment {
  seq: number;
  l1: string;
  l2: string;
  l3: string;
  code: string;
  /** All / Inhouse / OSAT */
  site_type: string;
  /** All / BSM Inhouse / BSM OSAT … — same seq, different route = alternative */
  route: string;
  /** the segment the inspected node sits in */
  current: boolean;
}

export interface BopRule {
  id: string;
  technology: string;
  service_stage: string;
  /** Y / N (BsmIncluded) */
  bsm: string;
  resolution: string;
  value: string;
  segments: BopSegment[];
}

export interface BopPolicy {
  split_level: number;
  /** Default / Ratio */
  alt_rule: string;
  /** "" = the first route */
  alt_default: string;
}

export interface BopEndPart {
  node: string;
  part: string;
  site: string;
  technology: string;
  customer: string;
  /** TM32 rows under this end part */
  rows: number;
  tier: BopTier | null;
  snp: string | null;
  jdp: string | null;
  casdp: string | null;
  /** §84 the stages of this part's chain that carry CASD (empty = none) and its planning group */
  casd?: string[];
  pgroup?: string;
}

export interface BopEndPartsOut {
  endparts: BopEndPart[];
  total: number;
  /** §84 (stats=true): how many candidates keep CASD somewhere on their chain, and by which stages */
  casd_counts?: { with: number; without: number; combos: { stages: string[]; parts: number }[] };
}

export interface BopPlan {
  onhand: number | null;
  demand: number | null;
  sched_receipt: number | null;
  planned_receipt: number | null;
  projected_min: number | null;
  late_days: number | null;
  planned_orders: number | null;
}

export interface BopParentRef {
  node: string;
  qty_per: number | null;
  /** §69.8 parent reached through the SNP mapping rather than a BOM row */
  link: BopLink | null;
}

/** §69.8 the node's place in the planning trunk (TM6 → SNP → JDP → CASDP). */
export interface BopMapping {
  snp: string | null;
  jdp: string | null;
  casdp: string | null;
  tm6: string | null;
  /** for an SNP node: the TM32 source parts it collects */
  src_parts?: string[];
}

/** GET /api/scenario/{sid}/bop/node: table rows come as plain records (column name → value). */
export interface BopNodeOut {
  node: Omit<BopNode, "children">;
  part_row: Record<string, unknown>;
  raw: Record<string, unknown> | null;
  rule: BopRule | null;
  policy: BopPolicy | null;
  sources: Record<string, unknown>[];
  constraints: Record<string, unknown>[];
  yields: Record<string, unknown>[];
  lead_times: Record<string, unknown>[];
  parents: BopParentRef[];
  plan: BopPlan;
  mapping: BopMapping | null;
}

export interface BopRulesOut {
  rules: BopRule[];
  policy: Record<string, BopPolicy>;
  site_map: Record<string, string>;
}

// ------------------------------------------------- BOP process flow (§69.10)

/** A purchased part stacked onto a block (no lane of its own). */
export interface BopFlowBuy {
  part: string;
  qty: number | null;
  uom: string;
  supplier: string;
}

/** One service stage (or, with split > 0, one virtual BOP sub-segment) a material passes through. */
export interface BopBlock {
  /** node id ("{Part}@{Site}"; virtual sub-segments "{name}@{site}") */
  id: string;
  part: string;
  /** ServiceStage: WF, WF Bank, BP Bank, BP, CP, AS, FT or "" */
  stage: string;
  segment: string;
  site: string;
  uom: string;
  /** Make / Buy / Inactive */
  type: string;
  tier: BopTier | null;
  /** expanded from the BOP rule in the response only */
  virtual: boolean;
  /** layout column: the root lane's last block is rightmost, one less per upstream block */
  col: number;
  buys: BopFlowBuy[];
  link: BopLink | null;
  /** §83 the stages this block carries CASD for; empty = not a CASD point */
  casd?: string[];
  /** §85 how many of this block one of the next block of its lane takes (null on the lane's last block: that one is on the merge edge) */
  qty?: number | null;
}

/** One material = one swim lane; `blocks` run upstream → downstream. */
export interface BopLane {
  id: string;
  /** prod body / TM6, else the part name without its segment code */
  material: string;
  /** material + material category 3 */
  label: string;
  tier: BopTier | null;
  uom: string;
  /** block id the lane's last block flows into; null for the root lane */
  feeds: string | null;
  qty: number | null;
  blocks: BopBlock[];
  /** [material_category_1, _2, _3] from the PDM row (nulls when unknown) */
  categories: (string | null)[];
}

/** child lane's last block → the parent-lane block it is consumed at */
export interface BopFlowEdge {
  from: string;
  to: string;
  qty: number | null;
  uom: string;
  comp_type: string;
}

/** GET /api/scenario/{sid}/bop/flow */
export interface BopFlowOut {
  root: string;
  split: number;
  /** first lane is the root material, then depth-first */
  lanes: BopLane[];
  edges: BopFlowEdge[];
  columns: number;
  total: number;
  truncated: boolean;
  ms: number;
  view?: BopView;
}

// ------------------------------------------- hierarchical balance (§69.14)

export type HbTier = "CASDP" | "JDP" | "SNP" | "PBOM";

/** One node of the CASDP → JDP → SNP tree; `cells` are the same §57.1 cells /balance returns for that node. */
export interface HbNode {
  node: string;
  part: string;
  site: string;
  tier: HbTier;
  /** Part.UnitOfMeasure — each tier has its own unit */
  uom: string | null;
  group: string;
  tm6: string;
  cells: Record<string, BalanceCell>;
  shortage_total: number | null;
  late_days: number | null;
  children: HbNode[];
  /** §83 (kind pbom): the item's stage code, the stages it carries CASD for and its planning group */
  stage?: string | null;
  casd_at?: string[];
  pgroup?: string | null;
  pgroup_label?: string | null;
  /** §83: this item is opened under an earlier parent; its children are listed there */
  repeat?: boolean;
}

export interface HbalanceOut {
  months: string[];
  from: string;
  kind: string;
  /** the requested root node, or null when every root of `kind` is listed */
  root: string | null;
  tree: HbNode[];
  total: number;
  ms: number;
  /** §83: the tree stopped at the node cap */
  truncated?: boolean;
}

// ------------------------------------------------------- §73 master refresh

export interface ScenarioBehind {
  versions: number;
  cells: number;
  added: number;
  deleted: number;
  conflicts: number;
}

export interface MasterVersion {
  load_id: number;
  ver: number;
  ts: string;
  by: string;
  note: string;
  cells: number;
  added: number;
  deleted: number;
  tables: Record<string, { cells?: number; added?: number; deleted?: number; staged?: number; rows?: number; history_rows?: number | null }>;
  ms: number;
}

export interface UpdateConflict {
  kind: "cell" | "row_deleted";
  table: string;
  key: string;
  col: string;
  base: unknown;
  mine: unknown;
  theirs: unknown;
}

export interface UpdateChange {
  kind: "cell" | "added" | "deleted";
  table: string;
  key: string;
  col: string;
  old: unknown;
  new: unknown;
}

export interface UpdatePreview {
  sid: string;
  base_ver: number;
  master_ver: number;
  stale: boolean;
  incoming: { cells: number; added: number; deleted: number };
  conflicts: UpdateConflict[];
  changes: UpdateChange[];
  changes_total: number;
  truncated: boolean;
  versions: MasterVersion[];
  labels: Record<string, { zh: string; en: string }>;
}

export interface UpdateOut {
  sid: string;
  from_ver: number;
  to_ver: number;
  cells: number;
  added: number;
  deleted: number;
  conflicts: number;
  theirs: string[][];
  mine: string[][];
  propagated: { sid: string; owner: string; name: string; recomputed: number; ms: number }[];
  scenario: Scenario;
}

export interface StageStatus {
  table: string;
  stage: string;
  exists: boolean;
  rows: number;
  batches: number;
  last_batch: string | null;
  columns: Record<string, string>;
}

export interface RetentionRow {
  table: string;
  mode: "replace" | "upsert";
  keep_versions: number;
  keep_days: number;
  updated_at?: string | null;
}

export interface HistoryReport {
  table: string;
  hist: string;
  bytes: number;
  versions: { ver: number; rows: number }[];
  rows: number;
}

export interface RefreshOverview {
  loaded: boolean;
  load_id: number | null;
  preset: string | null;
  master_ver: number;
  versions: MasterVersion[];
  stage: StageStatus[];
  retention: RetentionRow[];
  scenario_limit: number;
  history: HistoryReport[];
  scenarios: { sid: string; name: string; owner: string; parent: string; status: string; base_ver: number; stale: boolean; behind: ScenarioBehind | null; pinned_cells: number }[];
  presets: string[];
  datasets: string[];
  dataset_labels: Record<string, string>;
  labels: Record<string, { zh: string; en: string }>;
}

export interface RefreshPreview {
  tables: Record<string, { cells: number; added: number; deleted: number; staged: number; sample: { kind: "cell" | "added" | "deleted"; key: string; col: string; old: unknown; new: unknown }[] }>;
  work: string[];
  warnings: string[];
  next_ver: number;
  cells: number;
  added: number;
  deleted: number;
  scenarios_to_pin: string[];
}

export interface RefreshApplyOut {
  ver: number;
  cells: number;
  added: number;
  deleted: number;
  tables: Record<string, { cells: number; added: number; deleted: number; staged: number; history_rows: number | null }>;
  pinned: { sid: string; cells: number; hidden: number; kept: number }[];
  history: Record<string, number>;
  snapshots: Record<string, number>;
  purged: Record<string, number>;
  plan: Recompute;
  warnings: string[];
  ms: number;
  overview: RefreshOverview;
}

export interface RefreshChangesOut {
  changes: (UpdateChange & { id: number; ver: number })[];
  total: number;
  ver: number;
  version: MasterVersion | null;
}

// ------------------------------------------- user tables, SQL worksheets (§77)

export type UtType = "text" | "long_text" | "int" | "number" | "date" | "month" | "bool" | "datetime";

/** §77.2 one column of a user table */
export interface UtColumn {
  name: string;
  label?: string;
  type: UtType;
  required?: boolean;
  default?: unknown;
  min?: number | null;
  max?: number | null;
  /** fixed pick list */
  choices?: (string | number)[] | null;
  /** values must exist in another user table or a ref_ copy */
  lookup?: { table: string; column: string } | null;
  description?: string;
}

/** §77.2 a user table's definition (`rows` when read) */
export interface UtTable {
  name: string;
  label?: string;
  description?: string;
  columns: UtColumn[];
  /** business key (0–4 columns, UNIQUE) */
  key: string[];
  edit_roles?: string[];
  owner?: string;
  created_at?: string;
  updated_at?: string;
  rows?: number | null;
}

export interface UtListOut {
  tables: UtTable[];
  types: UtType[];
  database: string;
}

export type UtWhereOp = WhereOp | UtExtraOp;

export interface UtWhere {
  col: string;
  op: UtWhereOp;
  value?: unknown;
}

export interface UtQueryIn {
  q?: string;
  where?: UtWhere[];
  sort?: string | null;
  desc?: boolean;
  offset?: number;
  limit?: number;
  ids?: number[];
}

/** one row: the physical id, the user columns, who last wrote it */
export type UtRow = Record<string, unknown> & { _id: number; _updated_at?: string | null; _updated_by?: string | null };

export interface UtQueryOut {
  table: string;
  key: string[];
  /** "_id", the user columns, "_updated_at", "_updated_by" */
  columns: string[];
  meta: UtTable;
  rows: UtRow[];
  total: number;
  offset: number;
  limit: number;
  /** the user's role is in the table's edit_roles */
  can_edit: boolean;
}

export interface UtOptionsOut {
  column: string;
  values: unknown[];
  /** "choices", "<table>.<column>" for a lookup, null when the column has neither */
  source: string | null;
}

/** §77.3 one write; `old` is the optimistic check (the values the client last saw) */
export type UtOp =
  | { op: "insert"; row: Record<string, unknown> }
  | { op: "update"; _id?: number; key?: Record<string, unknown>; set: Record<string, unknown>; old?: Record<string, unknown> }
  | { op: "upsert"; row: Record<string, unknown>; old?: Record<string, unknown> }
  | { op: "delete"; _id?: number; key?: Record<string, unknown> };

/** `i` = the op's index in the batch (null for table-wide errors), `col` the column when known */
export interface UtBatchError {
  i: number | null;
  col: string | null;
  message: string;
}

export interface UtPreviewRow {
  op: "insert" | "update" | "delete";
  _id: number | null;
  key: string[] | null;
  before: Record<string, unknown> | null;
  after: Record<string, unknown> | null;
}

/** §77.3 result of a batch (nothing is written when ok is false) */
export interface UtBatchOut {
  table: string;
  dry_run: boolean;
  ok: boolean;
  batch_id: number | null;
  inserted: number;
  updated: number;
  deleted: number;
  unchanged: number;
  errors: UtBatchError[];
  error_count: number;
  /** the first 100 rows touched */
  preview: UtPreviewRow[];
  ms: number;
}

export type UtBulkOp = "set" | "add" | "mul" | "clear";

export interface UtBulkSpec {
  op: UtBulkOp;
  value?: unknown;
  /** decimals to round add / mul results to */
  round?: number | null;
}

export interface UtBulkIn {
  set: Record<string, UtBulkSpec>;
  q?: string;
  where?: UtWhere[];
  ids?: number[];
  note?: string;
}

export interface UtBulkOut extends UtBatchOut {
  matched: number;
}

export interface UtImportOut extends UtBatchOut {
  /** non-empty data rows in the file */
  rows_read: number;
  /** headers that matched no column */
  ignored_columns: string[];
}

export type UtBatchKind = "edit" | "bulk" | "import" | "pivot" | "undo";

export interface UtBatch {
  id: number;
  table_name: string;
  kind: UtBatchKind | string;
  user: string;
  ts: string;
  note: string;
  n_insert: number;
  n_update: number;
  n_delete: number;
  undo_of: number | null;
  undone_by: number | null;
}

export interface UtBatchDetail {
  batch: UtBatch;
  changes: { _id: number; op: "insert" | "update" | "delete"; before: Record<string, unknown> | null; after: Record<string, unknown> | null }[];
}

export interface UtUndoOut {
  ok: boolean;
  dry_run: boolean;
  batch_id: number | null;
  undo_of: number;
  table: string;
  /** row ids changed after the batch (ok = false) */
  conflicts?: number[];
  errors?: UtBatchError[];
  rows?: number;
  inserted?: number;
  updated?: number;
  deleted?: number;
}

/** §77.5 one ref_<Table> copy a statement read */
export interface SqlRef {
  name: string;
  source: string;
  rows: number;
  refreshed_at: string;
  /** false = the stamp had not changed, the old copy was used */
  copied?: boolean;
  ms?: number;
}

/** POST /api/sql/run (authors' test run) */
export interface SqlRunOut {
  columns: string[];
  rows: unknown[][];
  total: number;
  truncated: boolean;
  ms: number;
  refs: SqlRef[];
}

export interface SqlRefCopy {
  name: string;
  source: string;
  rows: number;
  columns: string[];
  refreshed_at: string;
  ms: number;
}

export interface SqlRefsOut {
  available: { name: string; ref: string; layer: string; label: LabelText }[];
  copies: SqlRefCopy[];
}

export type SqlLayout = "table" | "chart" | "pivot";

interface SqlRunExtra {
  layout: SqlLayout;
  refs: SqlRef[];
  /** the statement returned more than 50,000 rows; the rest were dropped */
  source_truncated: boolean;
  sql_ms?: number;
}

/** a SQL worksheet without crosstab: the /api/worksheet/run shape */
export interface SqlSheetTableOut extends WsRunOut, SqlRunExtra {
  layout: "table" | "chart";
}

/** the write-back target of one pivot value as resolved by the backend */
export interface SqlEditTarget {
  table: string;
  column: string;
  /** dimension → key column of the target table */
  keys: Record<string, string>;
}

/** a SQL worksheet with crosstab: the §43 shape plus which values write back */
export interface SqlSheetPivotOut extends CrosstabOut, SqlRunExtra {
  layout: "pivot";
  /** one per value: the target, or null when that value is read-only */
  editable: (SqlEditTarget | null)[];
  /** one per value: why it is read-only (null when editable or never mapped) */
  editable_reason: (string | null)[];
}

export type SqlSheetOut = SqlSheetTableOut | SqlSheetPivotOut;

/** saved sheets by id; an unsaved (inline) worksheet only for admins / planners */
export interface SqlSheetRunIn {
  id?: string;
  worksheet?: Partial<Worksheet>;
  offset?: number;
  limit?: number;
  q?: string;
}

/** one pivot cell: its row-dimension values, column key and value index */
export interface SqlWriteChange {
  keys: (string | null)[];
  col: string;
  vi: number;
  /** the value loaded (optimistic check); left out when the check cannot tell (see SqlSheet) */
  old?: unknown;
  new: unknown;
}

/** one batch per target table; nothing is written unless every table passes */
export interface SqlWriteOut {
  ok: boolean;
  dry_run: boolean;
  batches: UtBatchOut[];
}

// ---- §78 availability (Maestro's CTP after netting) and owner-filtered pegging

export interface AvailSegment {
  date: string | null;
  qty: number;
}

export interface AvailDemand {
  demand: string;
  node: string;
  part: string;
  site: string;
  due: string;
  qty: number;
  priority: number;
  available_date: string | null;
  on_time_qty: number;
  late_qty: number;
  late_days: number | null;
  gating_part: string | null;
  gating_node: string | null;
  gating_reason: string | null;
  gating_constraint: string | null;
  segments: AvailSegment[];
}

export interface AvailableOut {
  rows: AvailDemand[];
  total: number;
  demands: number;
  late_demands: number;
  ms: number;
}

export interface ConsumedRow {
  demand: string;
  level: number;
  node: string;
  supply: string;
  kind: string;
  qty: number;
  need_date: string | null;
  available_date: string | null;
  late: boolean;
}

export interface AvailableDemandOut {
  demand: AvailDemand;
  consumed: ConsumedRow[];
  late: ConsumedRow[];
}

export interface WhereConsumedRow {
  supply: string;
  node: string;
  demand: string;
  qty: number;
  level: number;
  need_date: string | null;
  available_date: string | null;
}

export interface AvailableSupplyOut {
  node: string;
  supplies: { ref: string; kind: string; qty: number; segments: AvailSegment[] }[];
  rows: WhereConsumedRow[];
}

/** §82 one configured operation of a lineage step */
export type SheetLineageOp =
  | { op: "source"; table: string }
  | { op: "join"; table: string; type: string; mode: string; on: [string, string][]; columns: string[]; aggregates: { col: string | null; agg: string; as?: string | null }[] }
  | { op: "filter"; q: string; where: { col: string; op: string; value: unknown }[] }
  | { op: "group"; by: string[]; aggregates: { col: string | null; agg: string | null; as?: string | null }[] }
  | { op: "select"; columns: { col: string; as?: string | null }[] }
  | { op: "sql"; tables: string[]; ctes?: { name: string; reads: string[] }[]; final?: string[] }
  | { op: "pivot"; rows: string[]; cols: string[]; values: { col: string; agg: string }[] }
  | { op: "chart"; viz: string }
  | { op: "engine"; view: string };

export interface SheetLineageNode {
  id: string;
  kind: "table" | "usertable" | "derived" | "worksheet" | "engine" | "unknown";
  layer: string | null;
  /** registry tables send a bilingual label */
  name: unknown;
  columns: string[];
  ops: SheetLineageOp[];
  /** longest read path from a stored object; 0 = stored */
  level: number;
  table?: string;
  key?: string[];
  sheet_kind?: string;
  refresh?: string;
  visible?: boolean;
  publish?: string | null;
}

export type SheetLineageMode = "direct" | "calculated" | "engine" | "composed";

/** GET /api/worksheets/{id}/lineage */
export interface SheetLineageOut {
  sheet: { id: string; name: string; kind: string };
  root: string;
  mode: SheetLineageMode;
  depth: number;
  sources: string[];
  intermediates: string[];
  /** upstream first, the worksheet last */
  nodes: SheetLineageNode[];
  edges: { from: string; to: string; role: "source" | "join" | "sql" | "engine" | "writeback"; ref?: boolean }[];
  sql: string | null;
  writes: { table: string; column: string | null }[];
}

/** GET /api/worksheet-lineage */
export interface SheetLineageSummary {
  worksheets: Record<string, { mode: SheetLineageMode; depth: number; sources: number; intermediates: number }>;
}
