/* Typed fetch wrappers over the DeltaSim JSON API (CONTRACTS.md §8, v2–v6).
 *
 * Every call goes to a same-origin /api/* path. In production FastAPI serves
 * this bundle at /app on the same host; in dev vite.config.ts proxies /api to
 * the backend. Nothing here knows about hosts or CDNs.
 */

// ----------------------------------------------------------------- shapes

export interface Recompute {
  mode?: string;
  recomputed?: number;
  ms?: number;
  total_nodes?: number;
  skipped?: number;
  nodes?: string[];
}

export interface Scen {
  sid: string;
  name: string;
  owner: string;
  parent: string | null;
  delta_cells: number;
  mem_kb: number;
  children: string[];
  last_recompute?: Recompute | null;
}

export interface StateOut {
  today: string;
  loaded: boolean;
  preset: string | null;
  presets: string[];
  counts: Record<string, number>;
  load_ms: number;
  full_ms: number;
  scenarios: Scen[];
  base_mem_mb: number;
  tables: string[];
}

export type Measure = "projected" | "demand" | "sched_receipt" | "planned_receipt";
export type Bucket = "week" | "month";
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

/** A compare-mode cell: a = this scenario, b = the vs scenario, d = a − b. */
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
  /** Present only in compare mode: the same row-level facts in the vs scenario. */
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
  /** Compare mode only. */
  changed_cells?: number;
  rows_changed?: number;
  hint?: string | null;
}

export interface TableOut {
  name: string;
  layer: string;
  zh?: string;
  columns: string[];
  rows: unknown[][];
  total: number;
  offset: number;
  limit: number;
  editable: boolean;
  key: string;
}

export interface ChangeIn {
  table: string;
  key: string;
  col: string;
  value: unknown;
}

export interface ChangeOut {
  table: string;
  key: string;
  col: string;
  before: unknown;
  after: unknown;
  dirty: string[];
  recomputed: number;
  total_nodes: number;
  ms: number;
  summary: Record<string, unknown>;
}

export interface CommitOut {
  cells: number;
  rows: number;
  touched_nodes?: number;
  propagated?: { sid: string; owner: string; name?: string; recomputed: number; ms: number }[];
}

export interface LoadOut {
  counts: Record<string, number>;
  load_ms: number;
  full_ms: number;
  nodes: number;
}

// ------------------------------------------------------------------ errors

export class ApiError extends Error {
  readonly status: number;
  readonly path: string;
  constructor(status: number, message: string, path: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.path = path;
  }
}

export function isAbort(e: unknown): boolean {
  return e instanceof DOMException && e.name === "AbortError";
}

// ---------------------------------------------------------------- plumbing

function qs(params: object): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params as Record<string, unknown>)) {
    if (v === undefined || v === null || v === "") continue;
    sp.set(k, typeof v === "boolean" ? (v ? "true" : "false") : String(v));
  }
  const s = sp.toString();
  return s ? `?${s}` : "";
}

async function request<T>(path: string, init: RequestInit = {}, signal?: AbortSignal): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (init.body !== undefined) headers["Content-Type"] = "application/json";
  const res = await fetch(path, { ...init, headers, signal });
  if (!res.ok) {
    let detail = res.statusText || `HTTP ${res.status}`;
    try {
      const j = (await res.json()) as { detail?: unknown; error?: unknown };
      const d = j.detail ?? j.error;
      if (typeof d === "string") detail = d;
      else if (d !== undefined) detail = JSON.stringify(d);
    } catch {
      /* body was not JSON; keep the status text */
    }
    throw new ApiError(res.status, detail, path);
  }
  return (await res.json()) as T;
}

function post<T>(path: string, body?: unknown): Promise<T> {
  return request<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });
}

// --------------------------------------------------------------------- api

export const api = {
  health: () => request<{ ok: boolean; loaded: boolean; preset: string | null }>("/api/health"),
  state: (signal?: AbortSignal) => request<StateOut>("/api/state", {}, signal),
  load: (preset: string) => post<LoadOut>("/api/load", { preset }),

  // scenarios (§8, §12)
  newScenario: (name: string, parent: string, owner = "") =>
    post<Scen>("/api/scenario", { name, parent, owner }),
  deleteScenario: (sid: string) =>
    request<{ ok: boolean }>(`/api/scenario/${encodeURIComponent(sid)}`, { method: "DELETE" }),
  commit: (sid: string) => post<CommitOut>(`/api/scenario/${encodeURIComponent(sid)}/commit`),
  change: (sid: string, body: ChangeIn) =>
    post<ChangeOut>(`/api/scenario/${encodeURIComponent(sid)}/change`, body),

  // pivot (§31, §32)
  pivot: (sid: string, p: PivotParams, signal?: AbortSignal) =>
    request<PivotOut>(`/api/scenario/${encodeURIComponent(sid)}/pivot${qs(p)}`, {}, signal),
  pivotCompare: (sid: string, vs: string, p: PivotParams, signal?: AbortSignal) =>
    request<PivotOut>(
      `/api/scenario/${encodeURIComponent(sid)}/pivot/compare${qs({ vs, ...p })}`,
      {},
      signal,
    ),

  // data browser (§24) — rows come back as 2-D arrays, column names in `columns`
  table: (
    name: string,
    p: { sid?: string; offset?: number; limit?: number; q?: string; sort?: string; desc?: boolean } = {},
    signal?: AbortSignal,
  ) => request<TableOut>(`/api/table/${encodeURIComponent(name)}${qs(p)}`, {}, signal),
};

/** Turn a §24 table payload into keyed records, so callers read `row.PartName`. */
export function tableRecords(t: TableOut): Record<string, unknown>[] {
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
