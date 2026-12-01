/* Catalogue of workbooks, dashboards and worksheets (CONTRACTS.md §38), plus
 * the small label / number helpers every workbook page shares.
 *
 * One module-level cache feeds every mounted page, so list → page navigation
 * is instant and a save made in one place is visible everywhere without a
 * refetch. Mounting revalidates in the background when the cache is older
 * than STALE_MS; mutations go through the API and are merged into the cache.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { api, errorText, isAbort, type SheetKind, type TableMeta, type TablesOut, type Workbook, type WorkbooksOut, type Worksheet } from "../../api";
import i18n, { currentLang, localeTag, pickLabel } from "../../i18n";

// ----------------------------------------------------------------- i18n

/** Translate a key of the "workbooks" namespace outside a component (render-time helpers). */
export const tw = (key: string, opts?: Record<string, unknown>): string => String(i18n.t(`workbooks:${key}`, opts ?? {}));

/** §83: a sheet saved with an old level (CASDP / JDP / SNP) shows the item list */
export const balanceLevelText = (level?: string): string => tw(`balance.levels.${level === "CASD" ? "CASD" : "PBOM"}`);
export const kindLabel = (k: SheetKind): string => tw(`editor.kinds.${k}`);
export const vizLabel = (v: string | undefined): string => tw(`editor.viz.${v ?? "table"}`, { defaultValue: v ?? "table" });
export const aggLabel = (a: string | undefined): string => tw(`editor.aggs.${a ?? "sum"}`, { defaultValue: a ?? "sum" });

/** A registry table's display name: the bilingual label when the backend sends one, else zh / wire name per language. */
export function tableLabel(meta: Pick<TableMeta, "name" | "zh" | "label"> | undefined): string {
  if (!meta) return "";
  const l = pickLabel(meta.label);
  if (l) return l;
  return currentLang() === "zh" ? meta.zh || meta.name : meta.name;
}

/** A registry layer's display name (same fallback rule as tableLabel). */
export function layerLabel(info: { zh?: string; label?: unknown } | undefined, key: string): string {
  const l = pickLabel(info?.label);
  if (l) return l;
  return currentLang() === "zh" ? info?.zh || key : key;
}

const nfCache = new Map<string, Intl.NumberFormat>();

/** Locale-aware number formatter, cached per language and precision. */
export function numberFormat(maxFractionDigits = 1): Intl.NumberFormat {
  const key = `${localeTag()}|${maxFractionDigits}`;
  let f = nfCache.get(key);
  if (!f) {
    f = new Intl.NumberFormat(localeTag(), { maximumFractionDigits: maxFractionDigits });
    nfCache.set(key, f);
  }
  return f;
}

/** Compare two names in the current language's collation. */
export const compareNames = (a: string, b: string): number => a.localeCompare(b, localeTag());

// ---------------------------------------------------------------- cache

const STALE_MS = 15_000;

let cache: WorkbooksOut | null = null;
let fetchedAt = 0;
let inflight: Promise<WorkbooksOut> | null = null;
const listeners = new Set<(d: WorkbooksOut) => void>();

function publish(next: WorkbooksOut): void {
  cache = next;
  fetchedAt = Date.now();
  listeners.forEach((l) => l(next));
}

function load(): Promise<WorkbooksOut> {
  if (!inflight) {
    inflight = api
      .workbooks()
      .then((d) => {
        publish({ workbooks: d.workbooks ?? [], worksheets: d.worksheets ?? [] });
        return cache as WorkbooksOut;
      })
      .finally(() => {
        inflight = null;
      });
  }
  return inflight;
}

function upsert<T extends { id: string }>(list: T[], item: T): T[] {
  const i = list.findIndex((x) => x.id === item.id);
  return i < 0 ? [...list, item] : list.map((x, j) => (j === i ? item : x));
}

const KNOWN_KINDS = new Set<SheetKind>(["pivot", "crosstab", "network", "bom", "balance", "datagrid", "sql"]);

/** Seeds written before v7 carry no kind; a worksheet without one is a table. */
export function sheetKind(ws: Worksheet | undefined): SheetKind {
  const k = ws?.kind;
  return k && KNOWN_KINDS.has(k) ? k : "table";
}

/** §77.4 how a SQL worksheet draws: pivot (crosstab), its chart viz, or a table. */
function sqlSummary(ws: Worksheet): string {
  if (ws.crosstab?.rows?.length && ws.crosstab.values?.length) return tw("editor.sql.layouts.pivot");
  return vizLabel(ws.viz && ws.viz !== "table" ? ws.viz : "table");
}

/** One line that tells a user what a worksheet shows, for pickers. */
export function sheetSummary(ws: Worksheet): string {
  switch (sheetKind(ws)) {
    case "pivot":
      return kindLabel("pivot");
    case "crosstab":
      return `${kindLabel("crosstab")}${ws.source ? ` · ${ws.source}` : ""}`;
    case "network":
      return `${kindLabel("network")}${ws.network?.part ? ` · ${ws.network.part}` : ""}`;
    case "bom":
      return `${kindLabel("bom")}${ws.bom?.part ? ` · ${ws.bom.part}` : ""}`;
    case "balance":
      return `${kindLabel("balance")} · ${balanceLevelText(ws.balance?.level)}`;
    case "datagrid":
      return `${kindLabel("datagrid")}${ws.table ? ` · ${ws.table}` : ""}${ws.readonly ? ` · ${tw("editor.datagrid.readonlyShort")}` : ""}`;
    case "sql":
      return `${kindLabel("sql")} · ${sqlSummary(ws)}`;
    default:
      return `${vizLabel(ws.viz)}${ws.source ? ` · ${ws.source}` : ""}`;
  }
}

export function useWorkbooks() {
  const [data, setData] = useState<WorkbooksOut | null>(cache);
  const [loading, setLoading] = useState(!cache);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    listeners.add(setData);
    return () => {
      listeners.delete(setData);
    };
  }, []);

  useEffect(() => {
    let alive = true;
    if (cache && Date.now() - fetchedAt < STALE_MS) {
      setLoading(false);
      return;
    }
    setLoading(!cache);
    load()
      .then(() => alive && setError(null))
      .catch((e: unknown) => alive && setError(errorText(e)))
      .finally(() => alive && setLoading(false));
    return () => {
      alive = false;
    };
  }, []);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      await load();
      setError(null);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setLoading(false);
    }
  }, []);

  const saveWorkbook = useCallback(async (wb: Partial<Workbook>): Promise<Workbook> => {
    const saved = await api.saveWorkbook(wb);
    // the server is authoritative, but keep what we sent for any field an
    // older backend does not echo (kind, sheets, description)
    const merged = { ...wb, ...saved } as Workbook;
    publish({ workbooks: upsert(cache?.workbooks ?? [], merged), worksheets: cache?.worksheets ?? [] });
    return merged;
  }, []);

  const saveWorksheet = useCallback(async (ws: Partial<Worksheet>): Promise<Worksheet> => {
    const saved = await api.saveWorksheet(ws);
    const merged = { ...ws, ...saved } as Worksheet;
    publish({ workbooks: cache?.workbooks ?? [], worksheets: upsert(cache?.worksheets ?? [], merged) });
    return merged;
  }, []);

  const deleteWorkbook = useCallback(async (id: string) => {
    await api.deleteWorkbook(id);
    publish({ workbooks: (cache?.workbooks ?? []).filter((w) => w.id !== id), worksheets: cache?.worksheets ?? [] });
  }, []);

  const deleteWorksheet = useCallback(async (id: string) => {
    await api.deleteWorksheet(id);
    // the backend drops it from every sheets/tiles list; mirror that locally
    publish({
      workbooks: (cache?.workbooks ?? []).map((w) => ({
        ...w,
        sheets: w.sheets?.filter((s) => s !== id),
        tiles: w.tiles?.filter((t) => t.worksheet !== id),
      })),
      worksheets: (cache?.worksheets ?? []).filter((w) => w.id !== id),
    });
  }, []);

  const byId = useCallback((id: string | undefined) => data?.workbooks.find((w) => w.id === id), [data]);
  const worksheetById = useCallback((id: string | undefined) => data?.worksheets.find((w) => w.id === id), [data]);

  return useMemo(
    () => ({
      data,
      workbooks: data?.workbooks ?? [],
      worksheets: data?.worksheets ?? [],
      loading,
      error,
      byId,
      worksheetById,
      saveWorkbook,
      saveWorksheet,
      deleteWorkbook,
      deleteWorksheet,
      refresh,
    }),
    [data, loading, error, byId, worksheetById, saveWorkbook, saveWorksheet, deleteWorkbook, deleteWorksheet, refresh],
  );
}

// ------------------------------------------------------------ table metas

const tablesCache = new Map<string, TablesOut>();

/** Registry metadata (layers, columns, whatif flag) for the current scenario. */
export function useTables(sid: string): TablesOut | null {
  const [tables, setTables] = useState<TablesOut | null>(tablesCache.get(sid) ?? null);
  useEffect(() => {
    setTables(tablesCache.get(sid) ?? null);
    const ac = new AbortController();
    api
      .tables(sid, ac.signal)
      .then((t) => {
        tablesCache.set(sid, t);
        setTables(t);
      })
      .catch((e: unknown) => {
        if (isAbort(e)) return;
        /* the sheet falls back to read-only until the next mount */
      });
    return () => ac.abort();
  }, [sid]);
  return tables;
}
