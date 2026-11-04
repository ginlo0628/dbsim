/* Helpers shared by the §77 sheets (DataGridSheet, SqlSheet, the editor and
 * the admin tab): the user-table catalogue cache, Excel clipboard parsing,
 * value normalisation per column type, and a few labels.
 */
import { useCallback, useEffect, useState } from "react";
import { api, errorText, type SqlLayout, type UtBatch, type UtColumn, type UtTable, type Worksheet } from "../../api";
import { localeTag } from "../../i18n";
import { tw } from "./useWorkbooks";

// ------------------------------------------------------------ catalogue

let utCache: UtTable[] | null = null;
let utInflight: Promise<UtTable[]> | null = null;
const utListeners = new Set<(t: UtTable[]) => void>();

function loadUt(): Promise<UtTable[]> {
  if (!utInflight) {
    utInflight = api
      .utTables()
      .then((o) => {
        utCache = o.tables ?? [];
        utListeners.forEach((l) => l(utCache as UtTable[]));
        return utCache;
      })
      .finally(() => {
        utInflight = null;
      });
  }
  return utInflight;
}

/** The user tables (GET /api/ut), fetched once per mount while `enabled`; one cache for every caller. */
export function useUserTables(enabled = true) {
  const [tables, setTables] = useState<UtTable[] | null>(utCache);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    utListeners.add(setTables);
    return () => {
      utListeners.delete(setTables);
    };
  }, []);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      await loadUt();
      setError(null);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (enabled) void refresh();
  }, [enabled, refresh]);

  return { tables, error, loading, refresh };
}

// --------------------------------------------------------------- labels

export const SYSTEM_COLS = ["_id", "_updated_at", "_updated_by"] as const;
export const isSystemCol = (c: string): boolean => (SYSTEM_COLS as readonly string[]).includes(c);

/** "Label (name)" when the column has its own label, else the name. */
export function utColLabel(c: Pick<UtColumn, "name" | "label">): string {
  return c.label && c.label !== c.name ? `${c.label} (${c.name})` : c.name;
}

export function utTableLabel(tb: Pick<UtTable, "name" | "label"> | undefined): string {
  if (!tb) return "";
  return tb.label && tb.label !== tb.name ? `${tb.label} (${tb.name})` : tb.name;
}

export const utTypeLabel = (ty: string): string => tw(`ut.types.${ty}`, { defaultValue: ty });
export const batchKindLabel = (k: string): string => tw(`ut.kinds.${k}`, { defaultValue: k });

/** The format a typed value must follow, for headers and hints. */
export function typeFormatHint(ty: string): string {
  return tw(`ut.formats.${ty}`, { defaultValue: "" });
}

/** A batch timestamp ("2026-11-04T09:12:33…" UTC or local text) in the UI locale. */
export function fmtTs(ts: string | null | undefined): string {
  if (!ts) return "";
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return ts;
  return d.toLocaleString(localeTag(), { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
}

/** "+2 · ~5 · −1" counts of a batch row. */
export function batchCounts(b: Pick<UtBatch, "n_insert" | "n_update" | "n_delete">): string {
  return tw("ut.counts", { ins: b.n_insert ?? 0, upd: b.n_update ?? 0, del: b.n_delete ?? 0 });
}

/** §77.4: a SQL worksheet with crosstab rows + values is a pivot; a non-table viz is a chart; else a table. */
export function sqlLayout(ws: Pick<Worksheet, "crosstab" | "viz"> | undefined): SqlLayout {
  if (ws?.crosstab?.rows?.length && ws.crosstab.values?.length) return "pivot";
  if (ws?.viz && ws.viz !== "table") return "chart";
  return "table";
}

// -------------------------------------------------------------- values

/** Equal for editing purposes: empty ≡ empty, numbers by value, else by text. */
export function sameValue(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  const an = a === null || a === undefined || a === "";
  const bn = b === null || b === undefined || b === "";
  if (an || bn) return an && bn;
  if (typeof a === "number" || typeof b === "number") {
    const x = Number(typeof a === "string" ? a.replace(/,/g, "") : a);
    const y = Number(typeof b === "string" ? b.replace(/,/g, "") : b);
    if (Number.isFinite(x) && Number.isFinite(y)) return Math.abs(x - y) <= 1e-9 * Math.max(1, Math.abs(x), Math.abs(y));
  }
  if (typeof a === "boolean" || typeof b === "boolean") return parseBool(a) === parseBool(b);
  return String(a) === String(b);
}

const TRUE_WORDS = new Set(["true", "1", "yes", "y", "是", "t"]);
const FALSE_WORDS = new Set(["false", "0", "no", "n", "否", "f"]);

/** true / false for the usual spellings (as the backend's coerce accepts them), else undefined. */
export function parseBool(v: unknown): boolean | undefined {
  if (typeof v === "boolean") return v;
  if (typeof v === "number") return v !== 0;
  if (typeof v !== "string") return undefined;
  const s = v.trim().toLowerCase();
  if (TRUE_WORDS.has(s)) return true;
  if (FALSE_WORDS.has(s)) return false;
  return undefined;
}

/** A number from typed or pasted text (thousands separators allowed); NaN when it is not one. */
export function parseNumber(s: string): number {
  const t = s.trim().replace(/,/g, "");
  return t === "" ? Number.NaN : Number(t);
}

/**
 * What an edit or a pasted cell becomes before it goes into a batch: empty →
 * null; numbers parsed (left as text when they do not parse, so the backend
 * names the bad cell); bools from yes/no words; text trimmed. Dates and months
 * go as typed — the backend accepts several spellings (§77.2).
 */
export function normalizeInput(col: Pick<UtColumn, "type"> | undefined, v: unknown): unknown {
  if (v === undefined || v === null) return null;
  if (typeof v === "string") {
    const s = v.trim();
    if (s === "") return null;
    if (col?.type === "int" || col?.type === "number") {
      const n = parseNumber(s);
      return Number.isFinite(n) ? n : s;
    }
    if (col?.type === "bool") return parseBool(s) ?? s;
    return s;
  }
  return v;
}

// ----------------------------------------------------------- clipboard

/**
 * Excel / Google Sheets clipboard text → rows of cells. Rows end with \r?\n,
 * cells are split by tabs; a cell holding a tab, newline or quote comes
 * quoted with doubled quotes ("a""b"). The trailing newline Excel adds is
 * dropped.
 */
export function parseTsv(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = "";
  let i = 0;
  let quoted = false;
  let atStart = true;
  while (i < text.length) {
    const ch = text[i];
    if (quoted) {
      if (ch === '"') {
        if (text[i + 1] === '"') {
          cell += '"';
          i += 2;
          continue;
        }
        quoted = false;
        i += 1;
        continue;
      }
      cell += ch;
      i += 1;
      continue;
    }
    if (ch === '"' && atStart) {
      quoted = true;
      atStart = false;
      i += 1;
      continue;
    }
    if (ch === "\t") {
      row.push(cell);
      cell = "";
      atStart = true;
      i += 1;
      continue;
    }
    if (ch === "\r" || ch === "\n") {
      row.push(cell);
      rows.push(row);
      row = [];
      cell = "";
      atStart = true;
      i += ch === "\r" && text[i + 1] === "\n" ? 2 : 1;
      continue;
    }
    cell += ch;
    atStart = false;
    i += 1;
  }
  if (cell !== "" || row.length) {
    row.push(cell);
    rows.push(row);
  }
  return rows;
}
