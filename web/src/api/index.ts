/* Every endpoint the app uses, typed. Paths are same-origin /api/*; in dev
 * vite.config.ts proxies them to the backend.
 */
import { ApiError, del, get, patch, post, postRaw, put, qs } from "./client";
import type {
  SheetLineageOut,
  SheetLineageSummary,
  AdminChangesOut,
  AdminEngine,
  AdminPersistence,
  DbSchemaOut,
  AdminScenariosOut,
  AtpIn,
  AtpOut,
  AvailableDemandOut,
  AvailableOut,
  AvailableSupplyOut,
  AuditEvent,
  AuditOut,
  AuditQuery,
  BalanceCasdOut,
  BalanceCasdRow,
  BalanceLevel,
  BalanceOut,
  CasdPlacementBy,
  CasdPlacementOut,
  ChangesQuery,
  LoadScope,
  MemoryOut,
  ScenarioLifecycle,
  SqlRefsOut,
  SqlRunOut,
  SqlSheetOut,
  SqlSheetRunIn,
  SqlRef,
  SqlWriteChange,
  SqlWriteOut,
  UtBatch,
  UtBatchDetail,
  UtBatchOut,
  UtBulkIn,
  UtBulkOut,
  UtImportOut,
  UtListOut,
  UtOp,
  UtOptionsOut,
  UtQueryIn,
  UtQueryOut,
  UtTable,
  UtUndoOut,
  UtWhere,
  BenchOut,
  BomOut,
  BopEndPartsOut,
  BopFlowOut,
  BopNodeOut,
  BopRootKind,
  BopView,
  BopRulesOut,
  BopTreeOut,
  CellOut,
  ChangeIn,
  ChangeLogEntry,
  ChangesOut,
  CommitOut,
  ControlStatus,
  CrosstabOut,
  CtpIn,
  CtpOut,
  DemandConvertOut,
  DemandPublishOut,
  DemandSummaryOut,
  DerivedDef,
  DerivedGraph,
  DerivedLineageOut,
  DerivedOut,
  DerivedPreviewOut,
  DerivedPublishOut,
  DerivedQuery,
  DerivedStatus,
  HbalanceOut,
  JoinSuggestOut,
  KnobsCatalogOut,
  KnobsOut,
  DiffOut,
  HistoryReport,
  RefreshApplyOut,
  RefreshChangesOut,
  RefreshOverview,
  RefreshPreview,
  RetentionRow,
  StageStatus,
  UpdateOut,
  UpdatePreview,
  Kpis,
  LoadOut,
  LoginOut,
  NetworkOut,
  NodeOut,
  PivotOut,
  PivotParams,
  ProductGroupCreateOut,
  ProductGroupDeleteOut,
  ProductGroupExampleOut,
  ProductGroupPatch,
  ProductGroupPatchOut,
  ProductGroupsOut,
  Scenario,
  StateOut,
  TableOut,
  TablesOut,
  User,
  Workbook,
  WorkbooksOut,
  Worksheet,
  WsRunOut,
} from "./types";

export * from "./client";
export * from "./types";

const enc = encodeURIComponent;

export const api = {
  // ---------------------------------------------------------------- auth
  login: (username: string, password: string) => post<LoginOut>("/api/login", { username, password }),
  logout: () => post<{ ok: boolean }>("/api/logout"),
  me: (signal?: AbortSignal) => get<User>("/api/me", signal),
  changeMyPassword: (old: string, new_: string) => post<{ ok: boolean }>("/api/me/password", { old, new: new_ }),

  // --------------------------------------------------------------- state
  health: () => get<{ ok: boolean; loaded: boolean; preset: string | null }>("/api/health"),
  state: (signal?: AbortSignal) => get<StateOut>("/api/state", signal),
  /** §71: where the RAM goes, per scenario */
  memory: (signal?: AbortSignal) => get<MemoryOut>("/api/admin/memory", signal),

  // ----------------------------------------------------------- scenarios
  scenario: (sid: string, signal?: AbortSignal) => get<Scenario>(`/api/scenario/${enc(sid)}`, signal),
  newScenario: (name: string, parent: string, description = "") =>
    post<Scenario>("/api/scenario", { name, parent, description }),
  updateScenario: (sid: string, body: { name?: string; description?: string }) =>
    patch<Scenario>(`/api/scenario/${enc(sid)}`, body),
  deleteScenario: (sid: string) => del<{ ok: boolean }>(`/api/scenario/${enc(sid)}`),
  commit: (sid: string) => post<CommitOut>(`/api/scenario/${enc(sid)}/commit`),
  changes: (sid: string, limit = 200, signal?: AbortSignal) =>
    get<{ changes: ChangeLogEntry[] }>(`/api/scenario/${enc(sid)}/changes${qs({ limit })}`, signal),
  simulate: (sid: string, changes: ChangeIn[]) =>
    post<ChangesOut>(`/api/scenario/${enc(sid)}/changes`, { changes }),
  kpis: (sid: string, vs?: string, signal?: AbortSignal) =>
    get<Kpis>(`/api/scenario/${enc(sid)}/kpis${qs({ vs })}`, signal),
  /** §70.7 compare A against B: net setting differences, KPI deltas, decision tables aligned by key */
  diff: (sid: string, vs: string, signal?: AbortSignal) =>
    get<DiffOut>(`/api/scenario/${enc(sid)}/diff${qs({ vs })}`, signal),
  /** §73: what updating a scenario to the current master version would do, and the update itself */
  updatePreview: (sid: string, signal?: AbortSignal) => get<UpdatePreview>(`/api/scenario/${enc(sid)}/update`, signal),
  applyUpdate: (sid: string, resolve: Record<string, string>, def?: string | null) =>
    post<UpdateOut>(`/api/scenario/${enc(sid)}/update`, { resolve, default: def ?? null }),
  // ------------------------------------------------- §73 master refresh (admin)
  adminRefresh: (signal?: AbortSignal) => get<RefreshOverview>("/api/admin/refresh", signal),
  adminRefreshPreview: (signal?: AbortSignal) => get<RefreshPreview>("/api/admin/refresh/preview", signal),
  adminRefreshApply: (note: string, keepStage = false) => post<RefreshApplyOut>("/api/admin/refresh/apply", { note, keep_stage: keepStage }),
  adminRefreshChanges: (ver: number, p: { table?: string; kind?: string; limit?: number; offset?: number } = {}, signal?: AbortSignal) =>
    get<RefreshChangesOut>(`/api/admin/refresh/changes${qs({ ver, ...p })}`, signal),
  adminRefreshStageInit: () => post<{ created: string[]; stage: StageStatus[] }>("/api/admin/refresh/stage/init", {}),
  adminRefreshStageClear: (tables?: string[]) => post<{ cleared: number; stage: StageStatus[] }>("/api/admin/refresh/stage/clear", { tables: tables ?? null }),
  adminRefreshStageLoad: (preset: string, batch = "") =>
    post<{ preset: string; written: Record<string, number>; ms: number; stage: StageStatus[] }>("/api/admin/refresh/stage/load", { preset, batch }),
  adminRefreshRetention: (rows: RetentionRow[], scenarioLimit?: number | null) =>
    put<{ retention: RetentionRow[]; scenario_limit: number }>("/api/admin/refresh/retention", { rows, scenario_limit: scenarioLimit ?? null }),
  adminRefreshPurge: () => post<{ purged: Record<string, number>; history: HistoryReport[] }>("/api/admin/refresh/purge", {}),

  // -------------------------------------------------------------- tables
  tables: (sid: string, signal?: AbortSignal) => get<TablesOut>(`/api/tables${qs({ sid })}`, signal),
  table: (
    name: string,
    p: { sid?: string; offset?: number; limit?: number; q?: string; sort?: string; desc?: boolean } = {},
    signal?: AbortSignal,
  ) => get<TableOut>(`/api/table/${enc(name)}${qs(p)}`, signal),
  /** control-table edit in the base scenario (admin); persisted with controlSave */
  tableCell: (name: string, body: { sid: string; key: string; col: string; value: unknown }) =>
    post<CellOut>(`/api/table/${enc(name)}/cell`, body),
  controlStatus: () => get<ControlStatus>("/api/control/status"),
  controlSave: () => post<{ saved: number; path: string; saved_at: string }>("/api/control/save"),

  // ------------------------------------------------ product groups (§60.5, admin)
  /** the ProductGroup control table plus pick lists, node counts and the example profiles */
  productGroups: (signal?: AbortSignal) => get<ProductGroupsOut>("/api/control/product-groups", signal),
  /** change one or more cells of a group (applies at once and replans); persisted with controlSave */
  productGroupPatch: (id: string, body: ProductGroupPatch) => patch<ProductGroupPatchOut>(`/api/control/product-groups/${enc(id)}`, body),
  /** new group; values copied from `copy_from` (default when null) */
  productGroupCreate: (body: { id: string; copy_from?: string | null }) =>
    post<ProductGroupCreateOut>("/api/control/product-groups", { id: body.id, copy_from: body.copy_from ?? null }),
  /** "default" cannot be deleted (400); the deleted group's nodes fall back to default */
  productGroupDelete: (id: string) => del<ProductGroupDeleteOut>(`/api/control/product-groups/${enc(id)}`),
  /** write the six example profiles over their groups (creating missing ones) */
  productGroupsExample: () => post<ProductGroupExampleOut>("/api/control/product-groups/example"),

  // ------------------------------------------------ algorithm knobs (§61.5, admin)
  /** the knob registry grouped by family, each knob with its current value summary, plus status counts */
  knobs: (signal?: AbortSignal) => get<KnobsOut>("/api/knobs", signal),
  /** the 633-entry Maestro catalog with the registered knob each entry maps to (read-only) */
  knobsCatalog: (signal?: AbortSignal) => get<KnobsCatalogOut>("/api/knobs/catalog", signal),

  // ------------------------------------------------------ derived tables (§67.5)
  /** every definition with its status in `sid`; planners do not see visible=false ones */
  derived: (sid: string, signal?: AbortSignal) => get<DerivedOut>(`/api/derived${qs({ sid })}`, signal),
  /** create (no id → POST, the backend derives dv_… from the name) or update (PUT; version+1, auto caches dropped) */
  derivedSave: (def: DerivedDef) => (def.id ? put<DerivedDef>(`/api/derived/${enc(def.id)}`, def) : post<DerivedDef>("/api/derived", def)),
  /** 409 derived.in_use when another derived table depends on it (detail lists the dependents) */
  derivedDelete: (id: string) => del<{ ok: boolean }>(`/api/derived/${enc(id)}`),
  /** run a query without saving it; the first `limit` rows */
  derivedPreview: (sid: string, query: DerivedQuery, limit = 50, signal?: AbortSignal) =>
    post<DerivedPreviewOut>("/api/derived/preview", { sid, query, limit }, signal),
  /** manual: rewrite the snapshot; auto: drop the cache */
  derivedRecompute: (id: string, sid: string) => post<DerivedStatus>(`/api/derived/${enc(id)}/recompute`, { sid }),
  /** admin: write the rows into the destination input table and replan */
  derivedPublish: (id: string) => post<DerivedPublishOut>(`/api/derived/${enc(id)}/publish`),
  /** dependency graph: tables, derived tables and the worksheets that read them */
  derivedGraph: (signal?: AbortSignal) => get<DerivedGraph>("/api/derived/graph", signal),
  /** §67.8: every table behind a derived table and where each column comes from (definition-level) */
  derivedLineage: (id: string, signal?: AbortSignal) => get<DerivedLineageOut>(`/api/derived/${enc(id)}/lineage`, signal),

  // ----------------------------------------------------------- workbooks
  workbooks: (signal?: AbortSignal) => get<WorkbooksOut>("/api/workbooks", signal),
  saveWorkbook: (wb: Partial<Workbook>) => post<Workbook>("/api/workbooks", wb),
  deleteWorkbook: (id: string) => del<{ ok: boolean }>(`/api/workbooks/${enc(id)}`),
  saveWorksheet: (ws: Partial<Worksheet>) => post<Worksheet>("/api/worksheets", ws),
  deleteWorksheet: (id: string) => del<{ ok: boolean }>(`/api/worksheets/${enc(id)}`),
  /** §82: every object behind a worksheet, with the configured operation of each layer */
  worksheetLineage: (id: string, signal?: AbortSignal) => get<SheetLineageOut>(`/api/worksheets/${enc(id)}/lineage`, signal),
  worksheetLineageSummary: (signal?: AbortSignal) => get<SheetLineageSummary>("/api/worksheet-lineage", signal),
  runWorksheet: (sid: string, worksheet: Worksheet, signal?: AbortSignal, offset = 0) =>
    post<WsRunOut>("/api/worksheet/run", { sid, worksheet, offset }, signal),
  /** §43 pivot analysis over a worksheet's source (+ joins, filter) */
  crosstab: (sid: string, worksheet: Worksheet, signal?: AbortSignal) =>
    post<CrosstabOut>("/api/worksheet/crosstab", { sid, worksheet }, signal),
  /** §41 supply network around one part; upstream = suppliers, downstream = where-used */
  network: (sid: string, p: { part: string; site?: string; up?: number; down?: number }, signal?: AbortSignal) =>
    get<NetworkOut>(`/api/scenario/${enc(sid)}/network${qs(p)}`, signal),
  /** §49 suggested join pairs by column names (left = base + earlier joins' columns) */
  joinSuggest: (right: string, leftCols: string[], signal?: AbortSignal) =>
    get<JoinSuggestOut>(`/api/join/suggest${qs({ right, left_cols: leftCols.join(",") })}`, signal),
  /** §57 balance check: rows = nodes at a level, columns = months, cells = demand/supply/balance/casd; §60 `group` filters to one product group */
  balance: (
    sid: string,
    p: { level: BalanceLevel; months?: number; from?: string; q?: string; only_short?: boolean; group?: string; pgroup?: string; idle?: boolean },
    signal?: AbortSignal,
  ) => get<BalanceOut>(`/api/scenario/${enc(sid)}/balance${qs(p)}`, signal),
  /** one node's plan; §62.5: carries the PTF date and exception counts the balance drawer shows */
  node: (sid: string, p: { node: string; bucket?: "week" | "month" }, signal?: AbortSignal) =>
    get<NodeOut>(`/api/scenario/${enc(sid)}/node${qs(p)}`, signal),
  /** §57 publish CASD ceilings (written as ceiling ForecastDetail rows, then recompute) */
  balanceCasd: (sid: string, rows: BalanceCasdRow[], category = "BASECASD_Current") =>
    post<BalanceCasdOut>(`/api/scenario/${enc(sid)}/balance/casd`, { rows, category }),
  /** §83 where each planning group keeps its CASD; `by` previews another grouping without saving */
  casdPlacement: (sid: string, by?: CasdPlacementBy, signal?: AbortSignal) =>
    get<CasdPlacementOut>(`/api/casd/placement${qs({ sid, by })}`, signal),
  casdPlacementSave: (sid: string, body: { by: CasdPlacementBy | null; default: string[]; rules: Record<string, string[]> }) =>
    put<CasdPlacementOut>(`/api/casd/placement${qs({ sid })}`, body),
  /** §69.14 hierarchical balance: CASDP → JDP → SNP tree with the §57.1 month cells of each node; `root` empty = every root of `kind` */
  hbalance: (
    sid: string,
    p: { root?: string; kind?: "casdp" | "jdp" | "snp" | "pbom"; months?: number; from?: string; q?: string },
    signal?: AbortSignal,
  ) => get<HbalanceOut>(`/api/scenario/${enc(sid)}/hbalance${qs(p)}`, signal),
  /** §78.2 per independent demand: available date from the bottom-up pass, on-time quantity, gating part */
  available: (sid: string, p: { demands?: string; q?: string; late_only?: boolean; limit?: number }, signal?: AbortSignal) =>
    get<AvailableOut>(`/api/scenario/${enc(sid)}/available${qs(p)}`, signal),
  /** §78.3 owner = IndependentDemand: every supply the demand consumed at every level, and its late supplies */
  availableDemand: (sid: string, id: string, signal?: AbortSignal) =>
    get<AvailableDemandOut>(`/api/scenario/${enc(sid)}/available/demand${qs({ id })}`, signal),
  /** §78.3 owner = Part@Site: the top demands each supply of the node ends up serving */
  availableSupply: (sid: string, p: { node: string; supply?: string }, signal?: AbortSignal) =>
    get<AvailableSupplyOut>(`/api/scenario/${enc(sid)}/available/supply${qs(p)}`, signal),
  /** §64.1 available-to-promise for one node, quantity and date; never changes the scenario */
  atp: (sid: string, body: AtpIn, signal?: AbortSignal) => post<AtpOut>(`/api/scenario/${enc(sid)}/atp`, body, signal),
  /**
   * §64.1 capable-to-promise: a temporary branch takes the order, replans and is
   * discarded. The scenario-scoped path is the §64.1 one; a backend that only has
   * the pre-v17 `POST /api/ctp` (sid in the body, same answer) is used instead
   * when the scoped path does not exist (404 / 405).
   */
  ctp: async (sid: string, body: CtpIn, signal?: AbortSignal): Promise<CtpOut> => {
    try {
      return await post<CtpOut>(`/api/scenario/${enc(sid)}/ctp`, body, signal);
    } catch (e) {
      if (e instanceof ApiError && (e.status === 404 || e.status === 405)) {
        return post<CtpOut>("/api/ctp", { sid, part: body.part, site: body.site, qty: body.qty, due_date: body.due_date }, signal);
      }
      throw e;
    }
  },
  /** parts whose node id contains `q` (for pickers); each entry's `id` is the node "PART@SITE" */
  parts: (sid: string, q: string, limit = 20, signal?: AbortSignal) =>
    get<{ id: string; part: string; site: string; type?: string; family?: string }[]>(`/api/parts${qs({ sid, q, limit })}`, signal),
  /** §50 BOM tree: down = explode components, up = where-used */
  bom: (
    sid: string,
    p: { part: string; site?: string; direction?: "down" | "up"; levels?: number; as_of?: string; include_expired?: boolean },
    signal?: AbortSignal,
  ) => get<BomOut>(`/api/scenario/${enc(sid)}/bom${qs(p)}`, signal),

  // ------------------------------------------------------- BOM × BOP (§69.5)
  /** root candidates: end parts (Part.EndPart = Y) or, per §69.8 `kind`, SNP / JDP / CASDP parts; `q` matches the part name, case-insensitive */
  bopEndParts: (sid: string, q = "", limit = 200, kind: BopRootKind = "end", signal?: AbortSignal, opts: { casd?: "with" | "without"; stats?: boolean } = {}) =>
    get<BopEndPartsOut>(`/api/bop/endparts${qs({ sid, q, limit, kind, ...opts })}`, signal),
  /** nested TM32 tree under one end part; split > 0 expands rule segments into virtual nodes in the response only */
  bopTree: (sid: string, part: string, site = "", levels = 12, split = 0, signal?: AbortSignal, view: BopView = "parts") =>
    get<BopTreeOut>(`/api/scenario/${enc(sid)}/bop/tree${qs({ part, site, levels, split, ...(view === "items" ? { view } : {}) })}`, signal),
  /** one node with its Part row, TM32 row, rule chain, policy, sources, constraints, yields, lead times, parents and plan */
  bopNode: (sid: string, node: string, signal?: AbortSignal) =>
    get<BopNodeOut>(`/api/scenario/${enc(sid)}/bop/node${qs({ node })}`, signal),
  /** every BOP rule with segments, the policy per rule and the SiteType → site map */
  bopRules: (sid: string, signal?: AbortSignal) => get<BopRulesOut>(`/api/bop/rules${qs({ sid })}`, signal),
  /** §69.10 process flow derived from the tree: one lane per material, blocks per service stage, merge edges where a child material is stacked on */
  bopFlow: (sid: string, part: string, site = "", levels = 14, split = 0, signal?: AbortSignal, view: BopView = "parts") =>
    get<BopFlowOut>(`/api/scenario/${enc(sid)}/bop/flow${qs({ part, site, levels, split, ...(view === "items" ? { view } : {}) })}`, signal),

  // ------------------------------------------- user tables (§77.2, §77.3)
  /** every user table with its row count; 503 ut.no_database when the app database is missing */
  utTables: (signal?: AbortSignal) => get<UtListOut>("/api/ut", signal),
  utTable: (name: string, signal?: AbortSignal) => get<UtTable>(`/api/ut/${enc(name)}`, signal),
  /** one page of rows (default order = the business key); `can_edit` says whether this user may write */
  utQuery: (name: string, body: UtQueryIn, signal?: AbortSignal) => post<UtQueryOut>(`/api/ut/${enc(name)}/query`, body, signal),
  /** pick list of a choices / lookup column */
  utOptions: (name: string, col: string, q = "", limit = 2000, signal?: AbortSignal) =>
    get<UtOptionsOut>(`/api/ut/${enc(name)}/options/${enc(col)}${qs({ q, limit })}`, signal),
  /** one batch: every op is validated first; any error → nothing is written (ok = false) */
  utBatch: (name: string, ops: UtOp[], dryRun: boolean, note = "") =>
    post<UtBatchOut>(`/api/ut/${enc(name)}/batch`, { ops, dry_run: dryRun, note }),
  /** one change (set / add / mul / clear per column) over the rows matching q + where, or the given ids */
  utBulk: (name: string, body: UtBulkIn, dryRun: boolean) => post<UtBulkOut>(`/api/ut/${enc(name)}/bulk`, { ...body, dry_run: dryRun }),
  /** .xlsx / .csv / .tsv as the raw request body; rows upsert on _id, else the key; a truthy _delete column deletes */
  utImport: (name: string, filename: string, data: Blob | ArrayBuffer, dryRun: boolean, note = "") =>
    postRaw<UtImportOut>(`/api/ut/${enc(name)}/import${qs({ filename, dry_run: dryRun, note })}`, data),
  /** xlsx of the rows matching the filter (a `data` sheet + a `columns` sheet); fetch it with downloadFile */
  utExportUrl: (name: string, p: { q?: string; where?: UtWhere[]; sort?: string; desc?: boolean } = {}) =>
    `/api/ut/${enc(name)}/export${qs({ q: p.q, where: p.where?.length ? JSON.stringify(p.where) : undefined, sort: p.sort, desc: p.desc || undefined })}`,
  utBatches: (table?: string, limit = 50, signal?: AbortSignal) =>
    get<{ batches: UtBatch[] }>(`/api/ut-batches${qs({ table, limit })}`, signal),
  utBatchDetail: (id: number, signal?: AbortSignal) => get<UtBatchDetail>(`/api/ut-batches/${id}`, signal),
  /** the inverse as a new batch; ok = false with `conflicts` when a row was changed since; 409 when already undone */
  utUndo: (id: number, dryRun = false) => post<UtUndoOut>(`/api/ut-batches/${id}/undo`, { dry_run: dryRun }),

  // ------------------------------------------------ SQL worksheets (§77.4, §77.5)
  /** authors (admin / planner): run a SELECT without saving it */
  sqlRun: (sql: string, limit = 200, signal?: AbortSignal) => post<SqlRunOut>("/api/sql/run", { sql, limit }, signal),
  /** DbSim tables readable as ref_<Table>, and the copies made so far */
  sqlRefs: (signal?: AbortSignal) => get<SqlRefsOut>("/api/sql/refs", signal),
  sqlRefRefresh: (name: string) => post<{ refs: SqlRef[] }>(`/api/sql/refs/${enc(name)}/refresh`),
  /** a saved sheet by id, or an inline one (authors only); pivot sheets answer the §43 shape + editable */
  runSqlSheet: (body: SqlSheetRunIn, signal?: AbortSignal) => post<SqlSheetOut>("/api/sqlsheet/run", body, signal),
  /** pivot cells back into their user tables: one batch per table, every table validated before any is written */
  writeSqlSheet: (id: string, changes: SqlWriteChange[], dryRun: boolean, note = "") =>
    post<SqlWriteOut>("/api/sqlsheet/write", { id, changes, dry_run: dryRun, note }),

  // --------------------------------------------------------------- pivot
  pivot: (sid: string, p: PivotParams, signal?: AbortSignal) =>
    get<PivotOut>(`/api/scenario/${enc(sid)}/pivot${qs(p)}`, signal),
  pivotCompare: (sid: string, vs: string, p: PivotParams, signal?: AbortSignal) =>
    get<PivotOut>(`/api/scenario/${enc(sid)}/pivot/compare${qs({ vs, ...p })}`, signal),

  // --------------------------------------------------------------- admin
  adminEngine: (signal?: AbortSignal) => get<AdminEngine>("/api/admin/engine", signal),
  adminAudit: (limit = 200, signal?: AbortSignal) =>
    get<{ events: AuditEvent[] }>(`/api/admin/audit${qs({ limit })}`, signal),
  /** §47 filtered, paged audit log */
  adminAuditQuery: (p: AuditQuery = {}, signal?: AbortSignal) => get<AuditOut>(`/api/admin/audit${qs(p)}`, signal),
  /** CSV export of the same filters (unpaged; the server caps rows) */
  adminAuditCsvUrl: (p: AuditQuery = {}) => `/api/admin/audit${qs({ ...p, limit: undefined, offset: undefined, format: "csv" })}`,
  /** §47 every cell change across all scenarios, incl. discarded/archived */
  adminChanges: (p: ChangesQuery = {}, signal?: AbortSignal) => get<AdminChangesOut>(`/api/admin/changes${qs(p)}`, signal),
  adminChangesCsvUrl: (p: ChangesQuery = {}) =>
    `/api/admin/changes${qs({ ...p, limit: undefined, offset: undefined, format: "csv" })}`,
  /** §47 scenarios from the event log, optionally across generations */
  adminScenarios: (p: { status?: ScenarioLifecycle | "all"; load?: LoadScope } = {}, signal?: AbortSignal) =>
    get<AdminScenariosOut>(`/api/admin/scenarios${qs(p)}`, signal),
  adminPersistence: (signal?: AbortSignal) => get<AdminPersistence>("/api/admin/persistence", signal),
  /** §86: every MariaDB table of the two databases with its purpose and DDL (admin) */
  adminDbSchema: (signal?: AbortSignal) => get<DbSchemaOut>("/api/admin/dbschema", signal),
  /** §46: `restore` omitted → the backend restores when the preset is unchanged */
  load: (preset: string, restore?: boolean | null) =>
    post<LoadOut>("/api/load", restore === undefined || restore === null ? { preset } : { preset, restore }),
  benchmark: (body: Record<string, unknown> = {}) => post<BenchOut>("/api/benchmark", body),
  users: (signal?: AbortSignal) => get<{ users: User[] }>("/api/users", signal),
  createUser: (body: { username: string; name: string; role: string; password: string }) =>
    post<User>("/api/users", body),
  deleteUser: (username: string) => del<{ ok: boolean }>(`/api/users/${enc(username)}`),
  resetPassword: (username: string, new_: string) =>
    post<{ ok: boolean }>(`/api/users/${enc(username)}/password`, { new: new_ }),

  // ------------------------------------------------ demand conversion (§56)
  /** Convert CustomerDemand → DemandAllocation; `force` recomputes rows already converted (AM edits are kept). */
  demandConvert: (sid: string, body: { version?: string; force?: boolean } = {}) =>
    post<DemandConvertOut>(`/api/scenario/${enc(sid)}/demand/convert`, body),
  demandSummary: (sid: string, p: { version?: string; customer?: string; product?: string; month?: string } = {}, signal?: AbortSignal) =>
    get<DemandSummaryOut>(`/api/scenario/${enc(sid)}/demand/summary${qs(p)}`, signal),
  /** Draft allocations → ForecastDetail rows (per ConversionPolicy) + replan. */
  demandPublish: (sid: string, body: { version?: string } = {}) =>
    post<DemandPublishOut>(`/api/scenario/${enc(sid)}/demand/publish`, body),
};

/** Turn a §24 table payload into keyed records, so callers read `row.PartName`. */
export function tableRecords(t: { columns: string[]; rows: unknown[][] }): Record<string, unknown>[] {
  return t.rows.map((r) => {
    const o: Record<string, unknown> = {};
    t.columns.forEach((c, i) => {
      o[c] = r[i];
    });
    return o;
  });
}

export function asNumber(v: unknown): number | null {
  if (v === null || v === undefined || v === "") return null;
  const n = typeof v === "number" ? v : Number(v);
  return Number.isFinite(n) ? n : null;
}
