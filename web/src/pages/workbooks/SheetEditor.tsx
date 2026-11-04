/* Worksheet settings drawer (CONTRACTS.md §38, §41–§44, §49–§51): name, kind,
 * and per kind — table: source / joins (v2: suggested pairs, type, mode,
 * order, aggregates, live preview) / columns / filter / sort / limit / viz
 * (§68: Excel-style chart types with their own `chart` block);
 * pivot: time-phased parameters; crosstab: row & column dimensions, values,
 * totals; network: part / site / levels; bom: part / site / direction /
 * levels / expired; §77 datagrid: user table / columns / filter / sort /
 * page size / read-only; §77 sql: the statement (test run, ref_ tables to
 * insert) shown as a table, a chart or a pivot whose values may write back to
 * a user table. The parent decides what to attach a new sheet to (a
 * workbook's tabs or a dashboard's tiles) through onSaved.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, App as AntApp, Button, Drawer, Form, Input, InputNumber, Popconfirm, Segmented, Select, Spin, Switch, Table } from "antd";
import type { ColumnsType } from "antd/es/table";
import { MinusCircleOutlined, PlusOutlined } from "@ant-design/icons";
import {
  api,
  errorText,
  isAbort,
  type Agg,
  type BalanceConfig,
  type BalanceLevel,
  type BalanceMeasure,
  type BomConfig,
  type BomDirection,
  type ChartConfig,
  type ChartMeasure,
  type ChartSort,
  type ChartStacked,
  type ColumnGroup,
  type CrosstabValue,
  type SqlLayout,
  type Join,
  type JoinAgg,
  type JoinAggregate,
  type JoinMode,
  type JoinType,
  type Layer,
  type NetworkConfig,
  type PivotConfig,
  type SheetKind,
  type TableMeta,
  type TablesOut,
  type Viz,
  type Where,
  type WhereOp,
  type Worksheet,
  type WsRunOut,
} from "../../api";
import { useAuth } from "../../app/auth";
import { pickLabel } from "../../i18n";
import { fmt, fmtNum } from "../../components";
import { BALANCE_LEVELS, BALANCE_MEASURES, BALANCE_MONTHS, balanceMeasureLabel, levelLabel, normalizeBalance, orderGroupIds, profileHorizon, useProductGroups } from "./BalanceSheet";
import { BOM_DIRECTIONS, BOM_LEVELS, directionLabel, normalizeBom } from "./BomSheet";
import { LEVELS, normalizeNetwork, PartSearch, useSites } from "./NetworkSheet";
import { bucketLabel, MEASURES, measureLabel, normalizePivot, PART_TYPES } from "./PivotSheet";
import { SqlAuthoring, ValueEditTarget } from "./SqlSheetForm";
import { joinedColumns, joinModeLabel, joinPrefix, joinTypeLabel } from "./TableSheet";
import { SYSTEM_COLS, sqlLayout, useUserTables, utColLabel, utTableLabel } from "./userTables";
import { aggLabel, kindLabel, layerLabel, sheetKind, tableLabel, useWorkbooks, vizLabel } from "./useWorkbooks";
import "./workbooks.css";

const OPS: WhereOp[] = ["=", "!=", ">", ">=", "<", "<=", "contains"];
const OP_SYMBOL: Record<Exclude<WhereOp, "contains">, string> = { "=": "=", "!=": "≠", ">": ">", ">=": "≥", "<": "<", "<=": "≤" };
/** §77.2: a data grid's user-table query also knows starts / in / empty / not_empty */
const DG_OPS: Where["op"][] = [...OPS, "starts", "in", "empty", "not_empty"];
const WORD_OPS = new Set<string>(["contains", "starts", "in", "empty", "not_empty"]);
const NO_VALUE_OPS = new Set<string>(["empty", "not_empty"]);
const AGGS: Agg[] = ["sum", "count", "avg", "max", "min", "distinct"];
const JOIN_AGGS: JoinAgg[] = ["sum", "count", "avg", "max", "min", "distinct", "first"];
const JOIN_TYPES: JoinType[] = ["left", "inner"];
const JOIN_MODES: JoinMode[] = ["first", "expand", "aggregate"];
const LAYER_ORDER: Layer[] = ["input", "control", "calculated", "derived"];
const KINDS: SheetKind[] = ["table", "pivot", "crosstab", "network", "bom", "balance"];
/** §77: kinds over the app database (user tables, SQL) */
const USER_KINDS: SheetKind[] = ["datagrid", "sql"];
const SQL_LAYOUTS: SqlLayout[] = ["table", "chart", "pivot"];
/** columns from different places do not mix: switching between these families clears the column picks */
const kindFamily = (k: SheetKind) => (k === "datagrid" ? "datagrid" : k === "sql" ? "sql" : "registry");

/** §68.3: the chart menu grouped the way Excel groups its chart types; "table" sits on top ungrouped */
const VIZ_GROUPS: { key: string; vizes: Viz[] }[] = [
  { key: "bars", vizes: ["bar", "barh", "waterfall", "combo"] },
  { key: "lines", vizes: ["line", "area", "sparkline"] },
  { key: "pies", vizes: ["pie", "donut"] },
  { key: "scatter", vizes: ["scatter", "bubble"] },
  { key: "hierarchy", vizes: ["treemap", "funnel"] },
  { key: "stats", vizes: ["histogram", "heatmap", "radar"] },
  { key: "indicators", vizes: ["kpi", "gauge"] },
];
const STACKS: ChartStacked[] = ["none", "stack", "percent"];
const SORTS: ChartSort[] = ["value", "label"];

/** which §68.1 chart fields each viz uses */
const has = (list: Viz[]) => new Set<Viz>(list);
const VIZ_FIELDS = {
  category: has(["bar", "barh", "line", "area", "combo", "radar", "pie", "donut", "waterfall", "funnel", "treemap", "heatmap", "sparkline"]),
  seriesBy: has(["bar", "barh", "line", "area", "combo", "radar", "treemap", "heatmap"]),
  measures: has(["bar", "barh", "line", "area", "combo", "radar", "pie", "donut", "waterfall", "funnel", "treemap", "heatmap", "sparkline", "kpi", "gauge", "histogram"]),
  multiMeasure: has(["bar", "barh", "line", "area", "combo", "radar"]),
  xy: has(["scatter", "bubble"]),
  size: has(["bubble"]),
  bins: has(["histogram"]),
  topN: has(["bar", "barh", "line", "area", "combo", "radar", "pie", "donut", "waterfall", "funnel", "treemap", "heatmap"]),
  stacked: has(["bar", "barh", "area"]),
  cumulative: has(["line", "area", "sparkline"]),
  target: has(["kpi", "gauge"]),
  secondary: has(["combo", "line"]),
  lineSeries: has(["combo"]),
};

interface ChartDraft {
  category: string;
  series_by: string;
  measures: ChartMeasure[];
  x: string;
  y: string;
  size: string;
  bins: number;
  top_n: number;
  sort: ChartSort;
  stacked: ChartStacked;
  cumulative: boolean;
  target: number | null;
  secondary: string[];
  line_series: string[];
}

/** the saved chart block, or the one the backend infers from the legacy group_by / measure / agg */
function chartFromWs(ws: Worksheet | null): ChartDraft {
  const c: ChartConfig = ws?.chart ?? {
    category: ws?.group_by,
    measures: ws?.measure ? [{ col: ws.measure, agg: ws.agg ?? "sum" }] : [],
  };
  return {
    category: c.category ?? "",
    series_by: c.series_by ?? "",
    measures: (c.measures ?? []).map((m) => ({ col: m.col, agg: m.agg ?? "sum", as: m.as ?? "" })),
    x: c.x ?? "",
    y: c.y ?? "",
    size: c.size ?? "",
    bins: c.bins ?? 10,
    top_n: c.top_n ?? 30,
    sort: c.sort === "label" ? "label" : "value",
    stacked: c.stacked === "stack" || c.stacked === "percent" ? c.stacked : "none",
    cumulative: !!c.cumulative,
    target: typeof c.target === "number" ? c.target : null,
    secondary: [...(c.secondary ?? [])],
    line_series: [...(c.line_series ?? [])],
  };
}

const EMPTY_CHART: ChartDraft = chartFromWs(null);

/** What the backend keeps: only the fields this viz uses, empties dropped. */
function cleanChart(viz: Viz, c: ChartDraft): ChartConfig {
  const out: ChartConfig = {};
  const measures = c.measures.filter((m) => m.col).map((m) => ({ col: m.col, agg: m.agg, ...(m.as?.trim() ? { as: m.as.trim() } : {}) }));
  if (VIZ_FIELDS.category.has(viz) && c.category) out.category = c.category;
  if (VIZ_FIELDS.seriesBy.has(viz) && c.series_by) out.series_by = c.series_by;
  if (VIZ_FIELDS.measures.has(viz)) out.measures = VIZ_FIELDS.multiMeasure.has(viz) ? measures : measures.slice(0, 1);
  if (VIZ_FIELDS.xy.has(viz)) {
    if (c.x) out.x = c.x;
    if (c.y) out.y = c.y;
    if (VIZ_FIELDS.size.has(viz) && c.size) out.size = c.size;
  }
  if (VIZ_FIELDS.bins.has(viz)) {
    out.bins = Math.max(2, Math.min(100, Math.round(c.bins || 10)));
    // the histogram's value column is row-level; mirror it into `x` so either reading of the contract works
    if (measures[0]) out.x = measures[0].col;
  }
  if (VIZ_FIELDS.topN.has(viz)) {
    out.top_n = Math.max(1, Math.min(200, Math.round(c.top_n || 30)));
    out.sort = c.sort;
  }
  if (VIZ_FIELDS.stacked.has(viz) && c.stacked !== "none") out.stacked = c.stacked;
  if (VIZ_FIELDS.cumulative.has(viz) && c.cumulative) out.cumulative = true;
  if (VIZ_FIELDS.target.has(viz)) out.target = c.target;
  if (VIZ_FIELDS.secondary.has(viz) && c.secondary.length) out.secondary = c.secondary;
  if (VIZ_FIELDS.lineSeries.has(viz) && c.line_series.length) out.line_series = c.line_series;
  return out;
}

type DateBucket = "" | "year" | "month" | "week";
const BUCKET_KEYS: { value: DateBucket; key: string }[] = [
  { value: "", key: "none" },
  { value: "year", key: "year" },
  { value: "month", key: "month" },
  { value: "week", key: "week" },
];
/** Columns the backend can bucket are date columns; we recognise them by name. */
const isDateLike = (col: string) => /date|day|month|week|year/i.test(col);

interface Draft {
  id: string;
  name: string;
  kind: SheetKind;
  source?: string;
  joins: Join[];
  columns: string[];
  q: string;
  where: Where[];
  sortCol: string;
  sortDesc: boolean;
  limit: number;
  viz: Viz;
  chart: ChartDraft;
  pivot: PivotConfig;
  ct: { rows: string[]; col: string; bucket: DateBucket; values: CrosstabValue[]; totals: boolean; limit: number };
  net: Required<NetworkConfig>;
  bom: Required<BomConfig>;
  bal: Required<BalanceConfig>;
  /** §77.6 datagrid */
  table: string;
  readonly: boolean;
  /** §77.4 sql */
  sql: string;
  description: string;
  layout: SqlLayout;
}

function splitColDim(s: string | undefined): { col: string; bucket: DateBucket } {
  if (!s) return { col: "", bucket: "" };
  const i = s.lastIndexOf(":");
  if (i < 0) return { col: s, bucket: "" };
  const b = s.slice(i + 1);
  return b === "year" || b === "month" || b === "week" ? { col: s.slice(0, i), bucket: b } : { col: s, bucket: "" };
}

function normalizeJoin(j: Join): Join {
  return {
    table: j.table,
    on: (j.on ?? []).map(([l, r]) => [l ?? "", r ?? ""] as [string, string]),
    type: j.type === "inner" ? "inner" : "left",
    mode: j.mode === "expand" || j.mode === "aggregate" ? j.mode : "first",
    order: j.order?.col ? { col: j.order.col, desc: !!j.order.desc } : null,
    columns: [...(j.columns ?? [])],
    aggregates: (j.aggregates ?? []).map((a) => ({ ...a })),
    prefix: j.prefix,
  };
}

function fromWs(ws: Worksheet | null): Draft {
  const dim = splitColDim(ws?.crosstab?.cols?.[0]);
  return {
    id: ws?.id ?? "",
    name: ws?.name ?? "",
    kind: ws ? sheetKind(ws) : "table",
    source: ws?.source,
    joins: (ws?.joins ?? []).map(normalizeJoin),
    columns: ws?.columns ?? [],
    q: ws?.filter?.q ?? "",
    // an "in" list is edited as comma-separated text
    where: (ws?.filter?.where ?? []).map((w) => ({ ...w, value: Array.isArray(w.value) ? w.value.join(", ") : w.value })),
    sortCol: ws?.sort?.col ?? "",
    sortDesc: !!ws?.sort?.desc,
    limit: ws?.limit ?? (ws?.kind === "datagrid" ? 500 : 200),
    viz: ws?.viz ?? "table",
    chart: chartFromWs(ws),
    pivot: normalizePivot(ws?.pivot),
    ct: {
      rows: [...(ws?.crosstab?.rows ?? [])],
      col: dim.col,
      bucket: dim.bucket,
      values: (ws?.crosstab?.values ?? []).map((v) => ({ ...v, edit: v.edit ? { ...v.edit, keys: { ...(v.edit.keys ?? {}) } } : undefined })),
      totals: ws?.crosstab?.totals ?? true,
      limit: ws?.crosstab?.limit ?? 500,
    },
    net: normalizeNetwork(ws?.network),
    bom: normalizeBom(ws?.bom),
    bal: normalizeBalance(ws?.balance),
    table: ws?.table ?? "",
    readonly: !!ws?.readonly,
    sql: ws?.sql ?? "",
    description: ws?.description ?? "",
    layout: sqlLayout(ws ?? undefined),
  };
}

/** §77.4 a SQL pivot value as saved: label and write-back target only when set */
function cleanSqlValue(v: CrosstabValue): CrosstabValue {
  const out: CrosstabValue = { col: v.col, agg: v.agg };
  if (v.label?.trim()) out.label = v.label.trim();
  if (v.edit?.table && v.edit.column) {
    const keys = Object.fromEntries(Object.entries(v.edit.keys ?? {}).filter(([k, c]) => k && c));
    out.edit = { table: v.edit.table, column: v.edit.column, ...(Object.keys(keys).length ? { keys } : {}) };
  }
  return out;
}

/** What the backend will keep: complete joins only, defaults left implicit. */
function cleanJoins(joins: Join[]): Join[] {
  return joins
    .filter((j) => j.table)
    .map((j) => {
      const mode = j.mode ?? "first";
      const out: Join = {
        table: j.table,
        on: j.on.filter(([l, r]) => l && r),
        type: j.type === "inner" ? "inner" : "left",
        mode,
        columns: mode === "aggregate" ? [] : j.columns?.length ? j.columns : [],
        prefix: j.prefix === undefined || j.prefix === "" || j.prefix === `${j.table}.` ? undefined : j.prefix,
      };
      if (mode === "first" && j.order?.col) out.order = { col: j.order.col, desc: !!j.order.desc };
      if (mode === "aggregate") {
        out.aggregates = (j.aggregates ?? [])
          .filter((a) => a.agg && (a.col || a.agg === "count"))
          .map((a) => ({ agg: a.agg, col: a.col || undefined, as: a.as?.trim() || undefined }));
      }
      return out;
    })
    .filter((j) => j.on.length);
}

function toWs(d: Draft, original: Worksheet | null): Partial<Worksheet> {
  // every kind-specific block is spelled out so a kind change leaves nothing stale behind
  const base: Partial<Worksheet> = {
    ...(original ?? {}),
    id: d.id || undefined,
    name: d.name.trim(),
    kind: d.kind,
    source: undefined,
    joins: undefined,
    columns: undefined,
    filter: undefined,
    sort: undefined,
    limit: undefined,
    viz: undefined,
    group_by: undefined,
    measure: undefined,
    agg: undefined,
    chart: undefined,
    pivot: undefined,
    crosstab: undefined,
    network: undefined,
    bom: undefined,
    balance: undefined,
    table: undefined,
    readonly: undefined,
    sql: undefined,
    description: undefined,
  };
  const filter = {
    q: d.q.trim(),
    where: d.where
      .filter((w) => w.col)
      .map((w): Where => {
        if (w.op === "in") return { ...w, value: (Array.isArray(w.value) ? w.value : String(w.value ?? "").split(",")).map((x) => String(x).trim()).filter(Boolean) };
        if (NO_VALUE_OPS.has(w.op)) return { col: w.col, op: w.op, value: "" };
        return w;
      }),
  };
  const sort = d.sortCol ? { col: d.sortCol, desc: d.sortDesc } : {};
  switch (d.kind) {
    case "pivot":
      return { ...base, pivot: { ...d.pivot, q: (d.pivot.q ?? "").trim(), type: d.pivot.type ?? "", site: (d.pivot.site ?? "").trim() } };
    case "network":
      return { ...base, network: { ...d.net } };
    case "bom":
      return { ...base, bom: { ...d.bom } };
    case "balance":
      // the view's own search / start month are toolbar state, not part of the saved sheet; the group filter is (§60)
      return { ...base, balance: { level: d.bal.level, months: d.bal.months, measure: d.bal.measure, only_short: d.bal.only_short, group: d.bal.group || undefined } };
    case "crosstab":
      return {
        ...base,
        source: d.source,
        joins: cleanJoins(d.joins),
        filter,
        crosstab: {
          rows: d.ct.rows.slice(0, 3),
          cols: d.ct.col ? [d.ct.bucket && isDateLike(d.ct.col) ? `${d.ct.col}:${d.ct.bucket}` : d.ct.col] : [],
          values: d.ct.values
            .filter((v) => v.col)
            .slice(0, 4)
            .map((v) => ({ col: v.col, agg: v.agg })),
          totals: d.ct.totals,
          limit: Math.max(50, Math.min(5000, Math.round(d.ct.limit || 500))),
        },
      };
    case "datagrid":
      return {
        ...base,
        table: d.table,
        columns: d.columns,
        filter,
        sort,
        limit: Math.max(1, Math.min(5000, Math.round(d.limit || 500))),
        readonly: d.readonly,
      };
    case "sql": {
      const common: Partial<Worksheet> = {
        ...base,
        sql: d.sql,
        description: d.description.trim(),
        filter,
        sort,
        columns: d.layout === "table" ? d.columns : [],
        limit: Math.max(1, Math.min(1000, Math.round(d.limit || 200))),
      };
      if (d.layout === "pivot") {
        return {
          ...common,
          viz: "table",
          crosstab: {
            rows: d.ct.rows.slice(0, 3),
            // SQL result columns carry no type: the bucket is the author's call (ignored on non-dates)
            cols: d.ct.col ? [d.ct.bucket ? `${d.ct.col}:${d.ct.bucket}` : d.ct.col] : [],
            values: d.ct.values.filter((v) => v.col).slice(0, 4).map(cleanSqlValue),
            totals: d.ct.totals,
            limit: Math.max(1, Math.min(5000, Math.round(d.ct.limit || 500))),
          },
        };
      }
      if (d.layout === "chart") {
        const viz: Viz = d.viz === "table" ? "bar" : d.viz;
        const chart = cleanChart(viz, d.chart);
        const m0 = chart.measures?.[0];
        return { ...common, viz, chart, group_by: chart.category || undefined, measure: m0?.col || undefined, agg: m0?.agg ?? "sum" };
      }
      return { ...common, viz: "table" };
    }
    default: {
      const isChart = d.viz !== "table";
      const chart = isChart ? cleanChart(d.viz, d.chart) : undefined;
      // legacy group_by / measure / agg stay in step with the chart block so older backends still draw bar / line / kpi
      const m0 = chart?.measures?.[0];
      return {
        ...base,
        source: d.source,
        joins: cleanJoins(d.joins),
        columns: d.columns,
        filter,
        sort: d.sortCol ? { col: d.sortCol, desc: d.sortDesc } : {},
        limit: Math.max(50, Math.min(1000, Math.round(d.limit || 200))),
        viz: d.viz,
        group_by: isChart ? chart?.category || undefined : undefined,
        measure: isChart ? m0?.col || undefined : undefined,
        agg: isChart ? m0?.agg ?? "sum" : undefined,
        chart,
      };
    }
  }
}

/** Output column names of one join, mirroring the backend defaults (§49). */
function joinOutputCols(j: Join, right: TableMeta | undefined): string[] {
  const pre = joinPrefix(j);
  if (j.mode === "aggregate") {
    return (j.aggregates ?? [])
      .filter((a) => a.agg && (a.col || a.agg === "count"))
      .map((a) => `${pre}${a.as?.trim() || (a.col ? `${a.agg}_${a.col}` : a.agg)}`);
  }
  if (j.columns?.length) return j.columns.map((c) => `${pre}${c}`);
  const onRight = new Set(j.on.map(([, r]) => r).filter(Boolean));
  return (right?.columns ?? []).filter((c) => c !== "id" && !onRight.has(c)).map((c) => `${pre}${c}`);
}

// ---------------------------------------------------------- preview card

interface PreviewProps {
  sid: string;
  /** the draft as the backend will see it; null = nothing to preview */
  ws: Partial<Worksheet> | null;
  onGroups: (g: ColumnGroup[] | null) => void;
}

/** Runs the draft with limit 5 (debounced) and shows join stats + a mini table. */
function JoinPreview({ sid, ws, onGroups }: PreviewProps) {
  const { t } = useTranslation("workbooks");
  const [out, setOut] = useState<WsRunOut | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const wsRef = useRef(ws);
  wsRef.current = ws;
  const key = ws ? JSON.stringify(ws) : "";

  useEffect(() => {
    if (!key) {
      setOut(null);
      setErr(null);
      onGroups(null);
      return;
    }
    const ac = new AbortController();
    const tm = setTimeout(() => {
      setLoading(true);
      api
        .runWorksheet(sid, { ...(wsRef.current as Worksheet), columns: [], limit: 5 }, ac.signal)
        .then((o) => {
          setOut(o);
          setErr(null);
          onGroups(o.column_groups ?? null);
        })
        .catch((e: unknown) => {
          if (isAbort(e)) return;
          setErr(errorText(e));
        })
        .finally(() => {
          if (!ac.signal.aborted) setLoading(false);
        });
    }, 500);
    return () => {
      clearTimeout(tm);
      ac.abort();
    };
  }, [key, sid, onGroups]);

  if (!key) return null;

  const joined = out ? joinedColumns(out, (wsRef.current?.joins ?? []) as Join[]) : new Set<string>();
  const columns: ColumnsType<Record<string, unknown>> =
    out?.columns.map((c, i) => ({
      title: c,
      dataIndex: String(i),
      key: c,
      ellipsis: true,
      onHeaderCell: () => ({ className: joined.has(c) ? "ds-cell-joined" : undefined }),
      onCell: () => ({ className: joined.has(c) ? "ds-cell-joined" : undefined }),
      render: (v: unknown) => (v === null || v === undefined ? "" : typeof v === "number" ? fmtNum(v) : String(v)),
    })) ?? [];
  const rows = out?.rows.map((r, i) => ({ key: i, ...Object.fromEntries(r.map((v, j) => [String(j), v])) })) ?? [];

  return (
    <div className="ds-preview">
      <div className="ds-preview__head">
        {t("editor.preview.title")}
        {loading ? <Spin size="small" /> : null}
        <span className="ds-toolbar__spacer" />
        {out && !err ? <span className="muted">{t("editor.preview.total", { count: fmt(out.total) })}</span> : null}
      </div>
      {err ? <div className="ds-preview__err">{err}</div> : null}
      {out && !err ? (
        <>
          {out.joins?.length ? (
            <div className="ds-preview__stats">
              {out.joins.map((js, i) => {
                const all = js.matched + js.unmatched;
                const pct = all ? Math.round((js.matched / all) * 100) : 0;
                const label = pickLabel(out.column_groups?.[i + 1]?.label) || js.table;
                return (
                  <span key={`${js.table}-${i}`}>
                    {t("editor.preview.stat", {
                      label,
                      mode: joinModeLabel(js.mode),
                      total: fmt(all),
                      matched: fmt(js.matched),
                      pct,
                      out: fmt(js.rows_out),
                    })}
                  </span>
                );
              })}
            </div>
          ) : null}
          <Table size="small" columns={columns} dataSource={rows} pagination={false} scroll={{ x: "max-content" }} locale={{ emptyText: t("editor.preview.empty") }} />
        </>
      ) : null}
    </div>
  );
}

// ------------------------------------------------------------------ editor

interface Props {
  open: boolean;
  /** null = a new worksheet */
  ws: Worksheet | null;
  tables: TablesOut | null;
  onClose: () => void;
  onSaved: (ws: Worksheet, isNew: boolean) => void | Promise<void>;
  onDeleted?: (id: string) => void | Promise<void>;
}

type Opt = { value: string; label: string };
type OptGroup = { label: string; options: Opt[] };

export default function SheetEditor({ open, ws, tables, onClose, onSaved, onDeleted }: Props) {
  const { t, i18n } = useTranslation("workbooks");
  const { message } = AntApp.useApp();
  const { user, isAdmin } = useAuth();
  const { saveWorksheet, deleteWorksheet } = useWorkbooks();
  const [d, setD] = useState<Draft>(() => fromWs(ws));
  const [busy, setBusy] = useState(false);
  const [touched, setTouched] = useState(false);
  const [suggestNote, setSuggestNote] = useState<Record<string, string>>({});
  const [previewGroups, setPreviewGroups] = useState<ColumnGroup[] | null>(null);
  const sid = tables?.sid ?? "s0";
  const sites = useSites(sid);
  // §60: product groups for the balance form (fetched only while a balance sheet is being edited)
  const productGroups = useProductGroups(sid, open && d.kind === "balance");
  // §77: the user tables (datagrid source, SQL insert list, pivot write-back targets)
  const ut = useUserTables(open && (d.kind === "datagrid" || d.kind === "sql"));
  const utList = useMemo(() => ut.tables ?? [], [ut.tables]);
  /** result columns of the last SQL test run */
  const [sqlCols, setSqlCols] = useState<string[]>([]);
  // bumps when the draft is reset on open: the SQL box remounts with the sheet's own statement
  const [draftKey, setDraftKey] = useState(0);
  const canRunSql = isAdmin || user?.role === "planner";
  const lang = i18n.language;
  // a worksheet is changed only by its owner or an admin (the backend answers
  // 403 otherwise); a new one, or one without an owner, is always ours
  const owned = !ws || isAdmin || !ws.owner || ws.owner === user?.username;

  useEffect(() => {
    if (open) {
      setD(fromWs(ws));
      setTouched(false);
      setSuggestNote({});
      setPreviewGroups(null);
      setSqlCols([]);
      setDraftKey((k) => k + 1);
    }
  }, [open, ws]);

  const patch = (p: Partial<Draft>) => setD((x) => ({ ...x, ...p }));
  const patchPivot = (p: Partial<PivotConfig>) => setD((x) => ({ ...x, pivot: { ...x.pivot, ...p } }));
  const patchCt = (p: Partial<Draft["ct"]>) => setD((x) => ({ ...x, ct: { ...x.ct, ...p } }));
  const patchNet = (p: Partial<NetworkConfig>) => setD((x) => ({ ...x, net: normalizeNetwork({ ...x.net, ...p }) }));
  const patchBom = (p: Partial<BomConfig>) => setD((x) => ({ ...x, bom: normalizeBom({ ...x.bom, ...p }) }));
  const patchBal = (p: Partial<BalanceConfig>) => setD((x) => ({ ...x, bal: normalizeBalance({ ...x.bal, ...p }) }));
  const patchChart = (p: Partial<ChartDraft>) => setD((x) => ({ ...x, chart: { ...x.chart, ...p } }));
  const setMeasure = (i: number, p: Partial<ChartMeasure>) => setD((x) => ({ ...x, chart: { ...x.chart, measures: x.chart.measures.map((m, k) => (k === i ? { ...m, ...p } : m)) } }));
  const setJoin = (i: number, p: Partial<Join>) => setD((x) => ({ ...x, joins: x.joins.map((j, k) => (k === i ? { ...j, ...p } : j)) }));
  const setCtValue = (i: number, p: Partial<CrosstabValue>) => setD((x) => ({ ...x, ct: { ...x.ct, values: x.ct.values.map((v, k) => (k === i ? { ...v, ...p } : v)) } }));
  const changeKind = (k: SheetKind) => {
    if (kindFamily(k) === kindFamily(d.kind)) {
      patch({ kind: k });
      return;
    }
    setPreviewGroups(null);
    patch({
      kind: k,
      columns: [],
      where: [],
      sortCol: "",
      limit: k === "datagrid" ? 500 : 200,
      chart: { ...EMPTY_CHART, measures: [] },
      ct: { ...d.ct, rows: [], col: "", bucket: "", values: [] },
    });
  };

  // ---------------------------------------------------------- columns
  const tableMeta = useCallback((name?: string) => tables?.tables.find((tb) => tb.name === name), [tables]);
  const sourceMeta = tableMeta(d.source);
  const baseCols = sourceMeta?.columns ?? [];
  const tableOpt = useCallback((tb: TableMeta): Opt => ({ value: tb.name, label: `${tableLabel(tb)} (${tb.name})` }), []);

  const sourceOptions = useMemo<OptGroup[]>(
    () =>
      tables
        ? LAYER_ORDER.map((l) => ({
            label: layerLabel(tables.layers[l], l),
            options: tables.tables.filter((tb) => tb.layer === l && (l !== "derived" || tb.visible !== false || isAdmin)).map(tableOpt),
          })).filter((g) => g.options.length)
        : [],
    [tables, tableOpt, lang, isAdmin], // eslint-disable-line react-hooks/exhaustive-deps -- labels follow the language
  );

  /** base columns + the output columns of the first `upTo` joins, grouped for a Select (from the editor's own knowledge) */
  const colGroupsLocal = useCallback(
    (upTo: number): OptGroup[] => {
      const groups: OptGroup[] = [];
      if (sourceMeta) groups.push({ label: `${tableLabel(sourceMeta)} (${sourceMeta.name})`, options: baseCols.map((c) => ({ value: c, label: c })) });
      d.joins.slice(0, upTo).forEach((j) => {
        const tb = tableMeta(j.table);
        if (!tb) return;
        groups.push({ label: `${t("editor.joins.groupPrefix")}${tableLabel(tb)} (${j.table})`, options: joinOutputCols(j, tb).map((c) => ({ value: c, label: c })) });
      });
      return groups;
    },
    [sourceMeta, baseCols, d.joins, tableMeta, t],
  );
  /** plain names for /api/join/suggest */
  const leftColNames = useCallback((upTo: number) => colGroupsLocal(upTo).flatMap((g) => g.options.map((o) => o.value)), [colGroupsLocal]);

  // the backend's column_groups (from the live preview) are authoritative when present
  const tableColGroups = useMemo<OptGroup[]>(() => {
    if (previewGroups?.length) {
      return previewGroups.map((g, i) => ({
        label: i === 0 ? `${pickLabel(g.label) || g.name} (${g.name})` : `${t("editor.joins.groupPrefix")}${pickLabel(g.label) || g.name} (${g.name})`,
        options: g.columns.map((c) => ({ value: c, label: c })),
      }));
    }
    return colGroupsLocal(d.joins.length);
  }, [previewGroups, colGroupsLocal, d.joins.length, t]);

  // §77: a datagrid picks from its user table; a SQL sheet from the last test run plus whatever the draft already names
  const dgMeta = utList.find((tb) => tb.name === d.table);
  const dgColOptions = useMemo(() => (dgMeta?.columns ?? []).map((c) => ({ value: c.name, label: utColLabel(c) })), [dgMeta]);
  const sqlColNames = useMemo(() => {
    const named = [
      ...d.columns,
      d.sortCol,
      ...d.where.map((w) => w.col),
      ...d.ct.rows,
      d.ct.col,
      ...d.ct.values.map((v) => v.col),
      d.chart.category,
      d.chart.series_by,
      d.chart.x,
      d.chart.y,
      d.chart.size,
      ...d.chart.measures.map((m) => m.col),
    ];
    return Array.from(new Set([...sqlCols, ...named.filter(Boolean)]));
  }, [sqlCols, d.columns, d.sortCol, d.where, d.ct, d.chart]);
  const allColGroups = useMemo<OptGroup[]>(() => {
    if (d.kind === "datagrid") {
      if (!dgMeta) return [];
      return [
        { label: utTableLabel(dgMeta), options: dgColOptions },
        { label: t("editor.datagrid.sysCols"), options: SYSTEM_COLS.map((c) => ({ value: c, label: c })) },
      ];
    }
    if (d.kind === "sql") return sqlColNames.length ? [{ label: t("editor.sql.resultCols"), options: sqlColNames.map((c) => ({ value: c, label: c })) }] : [];
    return tableColGroups;
  }, [d.kind, dgMeta, dgColOptions, sqlColNames, tableColGroups, t]);
  const hasCols = allColGroups.some((g) => g.options.length);

  const nameErr = touched && !d.name.trim();
  const needsSource = d.kind === "table" || d.kind === "crosstab";
  const sourceErr = touched && needsSource && !d.source;
  const ctErr = touched && d.kind === "crosstab" && (!d.ct.rows.length || !d.ct.values.some((v) => v.col));
  const netErr = touched && d.kind === "network" && !d.net.part;
  const bomErr = touched && d.kind === "bom" && !d.bom.part;
  const dgErr = touched && d.kind === "datagrid" && !d.table;
  const sqlErr = touched && d.kind === "sql" && !d.sql.trim();
  const sqlPivotErr = touched && d.kind === "sql" && d.layout === "pivot" && (!d.ct.rows.length || !d.ct.values.some((v) => v.col));

  // the preview runs the draft as a plain table run (joins + filter + sort)
  const previewWs = useMemo<Partial<Worksheet> | null>(() => {
    if (!needsSource || !d.source) return null;
    const w = toWs({ ...d, kind: "table", viz: "table" }, null);
    return { source: w.source, joins: w.joins, filter: w.filter, sort: w.sort };
  }, [d, needsSource]);
  const onPreviewGroups = useCallback((g: ColumnGroup[] | null) => setPreviewGroups(g), []);

  const save = async () => {
    if (!owned) return;
    setTouched(true);
    if (!d.name.trim()) return;
    if (needsSource && !d.source) return;
    if (d.kind === "crosstab" && (!d.ct.rows.length || !d.ct.values.some((v) => v.col))) return;
    if (d.kind === "network" && !d.net.part) return;
    if (d.kind === "bom" && !d.bom.part) return;
    if (d.kind === "datagrid" && !d.table) return;
    if (d.kind === "sql" && (!d.sql.trim() || (d.layout === "pivot" && (!d.ct.rows.length || !d.ct.values.some((v) => v.col))))) return;
    setBusy(true);
    try {
      const saved = await saveWorksheet(toWs(d, ws));
      await onSaved(saved, !ws);
      message.success(ws ? t("editor.saved") : t("editor.created", { name: saved.name }));
      onClose();
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    if (!ws || !owned) return;
    setBusy(true);
    try {
      await deleteWorksheet(ws.id);
      await onDeleted?.(ws.id);
      message.success(t("editor.deleted", { name: ws.name }));
      onClose();
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  // ------------------------------------------------------------- joins
  const chooseJoinTable = (i: number, table: string) => {
    const lefts = leftColNames(i);
    setJoin(i, { table, on: [["", ""]], columns: [], prefix: `${table}.`, type: "left", mode: "first", order: null, aggregates: [] });
    const noteKey = `${i}|${table}`;
    setSuggestNote((n) => ({ ...n, [noteKey]: "" }));
    api
      .joinSuggest(table, lefts)
      .then((s) => {
        const pairs = (s.pairs ?? []).filter(([l, r]) => l && r);
        if (!pairs.length) {
          setSuggestNote((n) => ({ ...n, [noteKey]: t("editor.joins.noSuggestion") }));
          return;
        }
        setD((x) => ({
          ...x,
          joins: x.joins.map((j, k) => (k === i && j.table === table ? { ...j, on: pairs.map(([l, r]) => [l, r] as [string, string]) } : j)),
        }));
        const eq = t("editor.joins.pairEq");
        setSuggestNote((n) => ({
          ...n,
          [noteKey]: t("editor.joins.suggested", {
            reason: s.reason || t("editor.joins.suggestedReasonDefault"),
            pairs: pairs.map(([l, r]) => `${l}${eq}${r}`).join(t("editor.joins.listSep")),
          }),
        }));
      })
      .catch((e: unknown) => {
        setSuggestNote((n) => ({ ...n, [noteKey]: t("editor.joins.suggestFailed", { error: errorText(e) }) }));
      });
  };

  const sourceBlock = (
    <>
      <Form.Item label={t("editor.source")} required validateStatus={sourceErr ? "error" : undefined} help={sourceErr ? t("editor.sourceRequired") : undefined}>
        <Select
          showSearch
          optionFilterProp="label"
          placeholder={tables ? t("editor.sourcePlaceholder") : t("editor.sourceLoading")}
          loading={!tables}
          value={d.source}
          options={sourceOptions}
          onChange={(v) => {
            setPreviewGroups(null);
            patch({
              source: v,
              joins: [],
              columns: [],
              where: [],
              sortCol: "",
              chart: { ...EMPTY_CHART, measures: [] },
              ct: { ...d.ct, rows: [], col: "", bucket: "", values: [] },
            });
          }}
        />
      </Form.Item>
      {sourceMeta ? (
        <div className="ds-form-hint">
          {pickLabel(sourceMeta.desc)}
          {d.kind === "table"
            ? sourceMeta.engine_output
              ? t("editor.sourceHintEngine")
              : sourceMeta.whatif
                ? t("editor.sourceHintEditable")
                : sourceMeta.layer === "control"
                  ? t("editor.sourceHintControl")
                  : sourceMeta.layer === "derived"
                    ? t("editor.sourceHintDerived")
                    : t("editor.sourceHintCalc")
            : ""}
        </div>
      ) : null}
    </>
  );

  const joinsBlock = (
    <Form.Item label={t("editor.joins.label")} extra={t("editor.joins.extra")}>
      {d.joins.map((j, i) => {
        const right = tableMeta(j.table);
        const rightCols = (right?.columns ?? []).map((c) => ({ value: c, label: c }));
        const leftGroups = colGroupsLocal(i);
        const note = suggestNote[`${i}|${j.table}`];
        const outCols = joinOutputCols(j, right);
        const mode = j.mode ?? "first";
        return (
          <div className="ds-join" key={i}>
            <div className="ds-join__head">
              <Select
                showSearch
                optionFilterProp="label"
                placeholder={t("editor.joins.tablePlaceholder")}
                value={j.table || undefined}
                options={sourceOptions}
                onChange={(v) => chooseJoinTable(i, v)}
                style={{ flex: 1 }}
              />
              <Input
                placeholder={t("editor.joins.prefixPlaceholder")}
                value={j.prefix ?? (j.table ? `${j.table}.` : "")}
                onChange={(e) => setJoin(i, { prefix: e.target.value })}
                style={{ width: 140 }}
                title={t("editor.joins.prefixTip")}
              />
              <Button
                type="text"
                size="small"
                icon={<MinusCircleOutlined />}
                aria-label={t("editor.joins.remove")}
                onClick={() => patch({ joins: d.joins.filter((_, k) => k !== i) })}
              />
            </div>
            {j.table ? (
              <>
                <div className="ds-join__label">{t("editor.joins.onLabel")}</div>
                {note !== undefined ? (
                  <div className="ds-form-hint" style={{ margin: "0 0 6px" }}>
                    {note || t("editor.joins.suggesting")}
                  </div>
                ) : null}
                {j.on.map(([l, r], k) => (
                  <div className="ds-where-row" key={k}>
                    <Select
                      showSearch
                      placeholder={t("editor.joins.left")}
                      value={l || undefined}
                      options={leftGroups}
                      onChange={(v) => setJoin(i, { on: j.on.map((p, m) => (m === k ? [v, p[1]] : p)) })}
                      style={{ flex: 1 }}
                      popupMatchSelectWidth={false}
                    />
                    <span className="muted">=</span>
                    <Select
                      showSearch
                      placeholder={t("editor.joins.right")}
                      value={r || undefined}
                      options={rightCols}
                      onChange={(v) => setJoin(i, { on: j.on.map((p, m) => (m === k ? [p[0], v] : p)) })}
                      style={{ flex: 1 }}
                      disabled={!right}
                      popupMatchSelectWidth={false}
                    />
                    <Button
                      type="text"
                      size="small"
                      icon={<MinusCircleOutlined />}
                      aria-label={t("editor.joins.removePair")}
                      disabled={j.on.length <= 1}
                      onClick={() => setJoin(i, { on: j.on.filter((_, m) => m !== k) })}
                    />
                  </div>
                ))}
                <Button size="small" icon={<PlusOutlined />} onClick={() => setJoin(i, { on: [...j.on, ["", ""]] })} disabled={!right}>
                  {t("editor.joins.addPair")}
                </Button>

                <div style={{ display: "flex", gap: 16, marginTop: 8, flexWrap: "wrap" }}>
                  <div>
                    <div className="ds-join__label">{t("editor.joins.type")}</div>
                    <Segmented
                      size="small"
                      value={j.type ?? "left"}
                      onChange={(v) => setJoin(i, { type: v as JoinType })}
                      options={JOIN_TYPES.map((ty) => ({ value: ty, label: joinTypeLabel(ty) }))}
                    />
                  </div>
                  <div>
                    <div className="ds-join__label">{t("editor.joins.mode")}</div>
                    <Segmented
                      size="small"
                      value={mode}
                      onChange={(v) =>
                        setJoin(i, {
                          mode: v as JoinMode,
                          aggregates: v === "aggregate" && !j.aggregates?.length ? [{ col: undefined, agg: "count", as: "" }] : j.aggregates,
                        })
                      }
                      options={JOIN_MODES.map((m) => ({ value: m, label: joinModeLabel(m) }))}
                    />
                  </div>
                </div>
                <div className="ds-form-hint" style={{ margin: "4px 0 0" }}>
                  {t(`editor.joins.typeHint.${j.type === "inner" ? "inner" : "left"}`)}
                  {t(`editor.joins.modeHint.${mode}`)}
                </div>

                {mode === "first" ? (
                  <div style={{ display: "flex", gap: 8, alignItems: "center", marginTop: 8 }}>
                    <span className="ds-join__label" style={{ margin: 0 }}>
                      {t("editor.joins.firstBy")}
                    </span>
                    <Select
                      size="small"
                      allowClear
                      showSearch
                      placeholder={t("editor.joins.firstByPlaceholder")}
                      value={j.order?.col || undefined}
                      options={rightCols}
                      onChange={(v) => setJoin(i, { order: v ? { col: v, desc: !!j.order?.desc } : null })}
                      style={{ width: 180 }}
                      disabled={!right}
                    />
                    {j.order?.col ? (
                      <Segmented
                        size="small"
                        value={j.order.desc ? "desc" : "asc"}
                        onChange={(v) => setJoin(i, { order: { col: j.order!.col, desc: v === "desc" } })}
                        options={[
                          { value: "asc", label: t("editor.joins.asc") },
                          { value: "desc", label: t("editor.joins.desc") },
                        ]}
                      />
                    ) : null}
                  </div>
                ) : null}

                {mode === "aggregate" ? (
                  <>
                    <div className="ds-join__label">{t("editor.joins.aggregates")}</div>
                    {(j.aggregates ?? []).map((a, k) => (
                      <div className="ds-where-row" key={k}>
                        <Select
                          size="small"
                          showSearch
                          allowClear
                          placeholder={a.agg === "count" ? t("editor.joins.aggCountPlaceholder") : t("editor.joins.aggColPlaceholder")}
                          value={a.col || undefined}
                          options={rightCols}
                          onChange={(v) => setJoin(i, { aggregates: (j.aggregates ?? []).map((x, m) => (m === k ? { ...x, col: v } : x)) })}
                          style={{ flex: 1 }}
                          popupMatchSelectWidth={false}
                        />
                        <Select
                          size="small"
                          value={a.agg}
                          options={JOIN_AGGS.map((g) => ({ value: g, label: aggLabel(g) }))}
                          onChange={(v) => setJoin(i, { aggregates: (j.aggregates ?? []).map((x, m) => (m === k ? { ...x, agg: v } : x)) })}
                          style={{ width: 120 }}
                        />
                        <Input
                          size="small"
                          placeholder={a.col ? `${a.agg}_${a.col}` : a.agg}
                          value={a.as ?? ""}
                          onChange={(e) => setJoin(i, { aggregates: (j.aggregates ?? []).map((x, m) => (m === k ? { ...x, as: e.target.value } : x)) })}
                          style={{ width: 130 }}
                        />
                        <Button
                          type="text"
                          size="small"
                          icon={<MinusCircleOutlined />}
                          aria-label={t("editor.joins.removeAgg")}
                          onClick={() => setJoin(i, { aggregates: (j.aggregates ?? []).filter((_, m) => m !== k) })}
                        />
                      </div>
                    ))}
                    <Button
                      size="small"
                      icon={<PlusOutlined />}
                      onClick={() => setJoin(i, { aggregates: [...(j.aggregates ?? []), { col: undefined, agg: "sum", as: "" } as JoinAggregate] })}
                    >
                      {t("editor.joins.addAgg")}
                    </Button>
                  </>
                ) : (
                  <>
                    <div className="ds-join__label">{t("editor.joins.columns")}</div>
                    <Select
                      mode="multiple"
                      allowClear
                      placeholder={t("editor.joins.columnsPlaceholder")}
                      value={j.columns ?? []}
                      options={rightCols}
                      onChange={(v) => setJoin(i, { columns: v })}
                      disabled={!right}
                      maxTagCount="responsive"
                      style={{ width: "100%" }}
                    />
                  </>
                )}
                <div className="ds-form-hint" style={{ margin: "6px 0 0" }}>
                  {outCols.length ? t("editor.joins.outCols", { cols: outCols.join(t("editor.joins.listSep")) }) : t("editor.joins.noOutCols")}
                </div>
              </>
            ) : null}
          </div>
        );
      })}
      <Button
        size="small"
        icon={<PlusOutlined />}
        onClick={() => patch({ joins: [...d.joins, { table: "", on: [["", ""]], columns: [], prefix: undefined, type: "left", mode: "first", order: null, aggregates: [] }] })}
        disabled={!sourceMeta}
      >
        {t("editor.joins.add")}
      </Button>
    </Form.Item>
  );

  const filterBlock = (
    <>
      <Form.Item label={t("editor.quickSearch")}>
        <Input value={d.q} onChange={(e) => patch({ q: e.target.value })} placeholder={t("editor.quickSearchPlaceholder")} allowClear />
      </Form.Item>
      <Form.Item label={t("editor.where")}>
        {d.where.map((w, i) => (
          <div className="ds-where-row" key={i}>
            <Select
              showSearch
              placeholder={t("editor.whereCol")}
              value={w.col || undefined}
              options={allColGroups}
              onChange={(v) => patch({ where: d.where.map((x, j) => (j === i ? { ...x, col: v } : x)) })}
              style={{ width: 190 }}
              disabled={!hasCols}
              popupMatchSelectWidth={false}
            />
            <Select
              value={w.op}
              options={(d.kind === "datagrid" ? DG_OPS : OPS).map((o) => ({
                value: o,
                label: WORD_OPS.has(o) ? t(`editor.ops.${o}`) : OP_SYMBOL[o as Exclude<WhereOp, "contains">],
              }))}
              onChange={(v) => patch({ where: d.where.map((x, j) => (j === i ? { ...x, op: v } : x)) })}
              style={{ width: d.kind === "datagrid" ? 130 : 100 }}
              popupMatchSelectWidth={false}
            />
            <Input
              placeholder={w.op === "in" ? t("editor.ops.inPlaceholder") : t("editor.whereValue")}
              value={NO_VALUE_OPS.has(w.op) ? "" : Array.isArray(w.value) ? w.value.join(", ") : String(w.value ?? "")}
              onChange={(e) => patch({ where: d.where.map((x, j) => (j === i ? { ...x, value: e.target.value } : x)) })}
              disabled={NO_VALUE_OPS.has(w.op)}
              style={{ flex: 1 }}
            />
            <Button
              type="text"
              size="small"
              icon={<MinusCircleOutlined />}
              aria-label={t("editor.removeCondition")}
              onClick={() => patch({ where: d.where.filter((_, j) => j !== i) })}
            />
          </div>
        ))}
        <Button size="small" icon={<PlusOutlined />} onClick={() => patch({ where: [...d.where, { col: "", op: "=", value: "" }] })} disabled={!hasCols}>
          {t("editor.addCondition")}
        </Button>
      </Form.Item>
    </>
  );

  const previewBlock = previewWs ? <JoinPreview sid={sid} ws={previewWs} onGroups={onPreviewGroups} /> : null;

  // ------------------------------------------------------------- chart (§68.1)
  const viz = d.viz;
  const c = d.chart;
  const multi = VIZ_FIELDS.multiMeasure.has(viz);
  const measureRows = c.measures.length ? c.measures : [{ col: "", agg: "sum" as Agg, as: "" }];
  /** series names a user can put on the secondary axis / draw as lines: the measure aliases (series_by values are typed in) */
  const seriesNameOptions = c.measures.filter((m) => m.col).map((m) => {
    const n = m.as?.trim() || (c.measures.length > 1 ? `${m.agg}_${m.col}` : m.col);
    return { value: n, label: n };
  });
  const colSelect = (value: string, onChange: (v: string) => void, placeholder: string, extra?: { allowClear?: boolean }) => (
    <Select
      allowClear={extra?.allowClear ?? true}
      showSearch
      placeholder={placeholder}
      value={value || undefined}
      options={allColGroups}
      onChange={(v) => onChange(v ?? "")}
      disabled={!hasCols}
      popupMatchSelectWidth={false}
    />
  );
  const chartBlock = (
    <>
      {VIZ_FIELDS.category.has(viz) || VIZ_FIELDS.seriesBy.has(viz) ? (
        <div style={{ display: "flex", gap: 12 }}>
          {VIZ_FIELDS.category.has(viz) ? (
            <Form.Item label={t(viz === "heatmap" ? "editor.chart.rowDim" : "editor.chart.category")} style={{ flex: 1 }}>
              {colSelect(c.category, (v) => patchChart({ category: v }), t("editor.chart.categoryPlaceholder"))}
            </Form.Item>
          ) : null}
          {VIZ_FIELDS.seriesBy.has(viz) ? (
            <Form.Item label={t(viz === "treemap" ? "editor.chart.parent" : viz === "heatmap" ? "editor.chart.colDim" : "editor.chart.seriesBy")} style={{ flex: 1 }}>
              {colSelect(c.series_by, (v) => patchChart({ series_by: v }), t("editor.chart.seriesByPlaceholder"))}
            </Form.Item>
          ) : null}
        </div>
      ) : null}

      {VIZ_FIELDS.measures.has(viz) ? (
        <Form.Item label={t(viz === "histogram" ? "editor.chart.valueCol" : multi ? "editor.chart.measures" : "editor.chart.measure")} extra={viz === "histogram" ? t("editor.chart.valueColExtra") : t("editor.chart.measuresExtra")}>
          {measureRows.map((m, i) => (
            <div className="ds-where-row" key={i}>
              <Select
                showSearch
                allowClear
                placeholder={t("editor.measurePlaceholder")}
                value={m.col || undefined}
                options={allColGroups}
                onChange={(v) => {
                  const next = c.measures.length ? c.measures : [{ col: "", agg: "sum" as Agg, as: "" }];
                  patchChart({ measures: next.map((x, k) => (k === i ? { ...x, col: v ?? "" } : x)) });
                }}
                disabled={!hasCols}
                style={{ flex: 1 }}
                popupMatchSelectWidth={false}
              />
              {viz !== "histogram" ? (
                <Select value={m.agg} options={AGGS.map((a) => ({ value: a, label: aggLabel(a) }))} onChange={(v) => setMeasure(i, { agg: v })} style={{ width: 120 }} disabled={!m.col} />
              ) : null}
              {multi ? (
                <Input placeholder={t("editor.chart.alias")} value={m.as ?? ""} onChange={(e) => setMeasure(i, { as: e.target.value })} style={{ width: 130 }} disabled={!m.col} />
              ) : null}
              {multi ? (
                <Button
                  type="text"
                  size="small"
                  icon={<MinusCircleOutlined />}
                  aria-label={t("editor.chart.removeMeasure")}
                  disabled={c.measures.length === 0}
                  onClick={() => patchChart({ measures: c.measures.filter((_, k) => k !== i) })}
                />
              ) : null}
            </div>
          ))}
          {multi ? (
            <Button
              size="small"
              icon={<PlusOutlined />}
              onClick={() => patchChart({ measures: [...measureRows, { col: "", agg: "sum", as: "" }] })}
              disabled={!hasCols || measureRows.length >= 12}
            >
              {t("editor.chart.addMeasure")}
            </Button>
          ) : null}
        </Form.Item>
      ) : null}

      {VIZ_FIELDS.xy.has(viz) ? (
        <div style={{ display: "flex", gap: 12 }}>
          <Form.Item label={t("editor.chart.x")} style={{ flex: 1 }}>
            {colSelect(c.x, (v) => patchChart({ x: v }), t("editor.chart.xPlaceholder"))}
          </Form.Item>
          <Form.Item label={t("editor.chart.y")} style={{ flex: 1 }}>
            {colSelect(c.y, (v) => patchChart({ y: v }), t("editor.chart.yPlaceholder"))}
          </Form.Item>
          {VIZ_FIELDS.size.has(viz) ? (
            <Form.Item label={t("editor.chart.size")} style={{ flex: 1 }}>
              {colSelect(c.size, (v) => patchChart({ size: v }), t("editor.chart.sizePlaceholder"))}
            </Form.Item>
          ) : null}
        </div>
      ) : null}

      <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
        {VIZ_FIELDS.bins.has(viz) ? (
          <Form.Item label={t("editor.chart.bins")}>
            <InputNumber min={2} max={100} value={c.bins} onChange={(v) => patchChart({ bins: v ?? 10 })} style={{ width: 90 }} />
          </Form.Item>
        ) : null}
        {VIZ_FIELDS.topN.has(viz) ? (
          <>
            <Form.Item label={t("editor.chart.topN")} tooltip={t("editor.chart.topNTip")}>
              <InputNumber min={1} max={200} value={c.top_n} onChange={(v) => patchChart({ top_n: v ?? 30 })} style={{ width: 90 }} />
            </Form.Item>
            <Form.Item label={t("editor.chart.sort")}>
              <Segmented value={c.sort} onChange={(v) => patchChart({ sort: v as ChartSort })} options={SORTS.map((o) => ({ value: o, label: t(`editor.chart.sorts.${o}`) }))} />
            </Form.Item>
          </>
        ) : null}
        {VIZ_FIELDS.stacked.has(viz) ? (
          <Form.Item label={t("editor.chart.stacked")}>
            <Segmented value={c.stacked} onChange={(v) => patchChart({ stacked: v as ChartStacked })} options={STACKS.map((o) => ({ value: o, label: t(`editor.chart.stacks.${o}`) }))} />
          </Form.Item>
        ) : null}
        {VIZ_FIELDS.cumulative.has(viz) ? (
          <Form.Item label={t("editor.chart.cumulative")}>
            <Switch checked={c.cumulative} onChange={(v) => patchChart({ cumulative: v })} />
          </Form.Item>
        ) : null}
        {VIZ_FIELDS.target.has(viz) ? (
          <Form.Item label={t("editor.chart.target")} extra={t("editor.chart.targetExtra")}>
            <InputNumber value={c.target} onChange={(v) => patchChart({ target: typeof v === "number" ? v : null })} style={{ width: 140 }} placeholder={t("editor.chart.targetPlaceholder")} />
          </Form.Item>
        ) : null}
      </div>

      {VIZ_FIELDS.secondary.has(viz) || VIZ_FIELDS.lineSeries.has(viz) ? (
        <div style={{ display: "flex", gap: 12 }}>
          {VIZ_FIELDS.secondary.has(viz) ? (
            <Form.Item label={t("editor.chart.secondary")} extra={t("editor.chart.seriesNamesExtra")} style={{ flex: 1 }}>
              <Select mode="tags" allowClear value={c.secondary} options={seriesNameOptions} onChange={(v) => patchChart({ secondary: v })} placeholder={t("editor.chart.secondaryPlaceholder")} maxTagCount="responsive" />
            </Form.Item>
          ) : null}
          {VIZ_FIELDS.lineSeries.has(viz) ? (
            <Form.Item label={t("editor.chart.lineSeries")} extra={t("editor.chart.seriesNamesExtra")} style={{ flex: 1 }}>
              <Select mode="tags" allowClear value={c.line_series} options={seriesNameOptions} onChange={(v) => patchChart({ line_series: v })} placeholder={t("editor.chart.lineSeriesPlaceholder")} maxTagCount="responsive" />
            </Form.Item>
          ) : null}
        </div>
      ) : null}
      <div className="ds-form-hint">{t(`editor.chart.hints.${viz}`, { defaultValue: "" })}</div>
    </>
  );

  /** sort column + direction + page size (datagrid: 1–5000, SQL table: 1–1000) */
  const sortBlock = (min: number, max: number, def: number) => (
    <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
      <Form.Item label={t("editor.sortCol")} style={{ flex: 1, minWidth: 180 }}>
        <Select allowClear showSearch placeholder={t("editor.noSort")} value={d.sortCol || undefined} options={allColGroups} onChange={(v) => patch({ sortCol: v ?? "" })} disabled={!hasCols} />
      </Form.Item>
      <Form.Item label={t("editor.direction")}>
        <Segmented
          value={d.sortDesc ? "desc" : "asc"}
          onChange={(v) => patch({ sortDesc: v === "desc" })}
          options={[
            { value: "asc", label: t("editor.asc") },
            { value: "desc", label: t("editor.desc") },
          ]}
        />
      </Form.Item>
      <Form.Item label={t("editor.perPage")}>
        <InputNumber min={min} max={max} step={50} value={d.limit} onChange={(v) => patch({ limit: v ?? def })} style={{ width: 100 }} />
      </Form.Item>
    </div>
  );

  const datagridBlock = (
    <>
      <Form.Item label={t("editor.datagrid.table")} required validateStatus={dgErr ? "error" : undefined} help={dgErr ? t("editor.datagrid.tableRequired") : undefined}>
        <Select
          showSearch
          optionFilterProp="label"
          loading={ut.loading && !ut.tables}
          placeholder={ut.tables ? t("editor.datagrid.tablePlaceholder") : t("editor.sourceLoading")}
          value={d.table || undefined}
          options={utList.map((tb) => ({
            value: tb.name,
            label: `${utTableLabel(tb)}${tb.rows !== null && tb.rows !== undefined ? ` · ${t("editor.datagrid.rowsN", { n: fmt(tb.rows) })}` : ""}`,
          }))}
          onChange={(v: string) => patch({ table: v, columns: [], where: [], sortCol: "" })}
          notFoundContent={<span className="muted">{t("editor.datagrid.noTables")}</span>}
        />
      </Form.Item>
      {ut.error ? <Alert type="warning" showIcon style={{ marginBottom: 12 }} message={ut.error} /> : null}
      {dgMeta ? (
        <div className="ds-form-hint">
          {dgMeta.description ? `${dgMeta.description} ` : ""}
          {t("editor.datagrid.tableHint", {
            key: dgMeta.key.join(" + ") || "–",
            roles: (dgMeta.edit_roles?.length ? dgMeta.edit_roles : ["admin", "planner"]).join(", "),
            cols: dgMeta.columns.length,
          })}
        </div>
      ) : null}
      <Form.Item label={t("editor.columns")} extra={t("editor.datagrid.columnsExtra")}>
        <Select
          mode="multiple"
          allowClear
          placeholder={t("editor.columnsPlaceholder")}
          value={d.columns}
          options={dgColOptions}
          onChange={(v) => patch({ columns: v })}
          disabled={!dgMeta}
          maxTagCount="responsive"
        />
      </Form.Item>
      {filterBlock}
      {sortBlock(1, 5000, 500)}
      <Form.Item label={t("editor.datagrid.readonly")} extra={t("editor.datagrid.readonlyExtra")}>
        <Switch checked={d.readonly} onChange={(v) => patch({ readonly: v })} />
      </Form.Item>
      <div className="ds-form-hint">{t("editor.datagrid.hint")}</div>
    </>
  );

  // dimensions a write-back value maps to key columns (a bucket suffix never maps: such a value stays read-only)
  const sqlDims = [...d.ct.rows, ...(d.ct.col ? [d.ct.col] : [])];
  const sqlPivotBlock = (
    <>
      <Form.Item
        label={t("editor.crosstab.rows")}
        required
        validateStatus={sqlPivotErr && !d.ct.rows.length ? "error" : undefined}
        help={sqlPivotErr && !d.ct.rows.length ? t("editor.crosstab.rowsRequired") : undefined}
      >
        <Select
          mode="multiple"
          showSearch
          placeholder={t("editor.crosstab.rowsPlaceholder")}
          value={d.ct.rows}
          options={allColGroups}
          onChange={(v) => patchCt({ rows: v.slice(0, 3) })}
          maxCount={3}
          disabled={!hasCols}
        />
      </Form.Item>
      <div style={{ display: "flex", gap: 12 }}>
        <Form.Item label={t("editor.crosstab.col")} style={{ flex: 1 }}>
          <Select
            allowClear
            showSearch
            placeholder={t("editor.crosstab.colPlaceholder")}
            value={d.ct.col || undefined}
            options={allColGroups}
            onChange={(v) => patchCt({ col: v ?? "", bucket: v ? d.ct.bucket : "" })}
            disabled={!hasCols}
          />
        </Form.Item>
        {d.ct.col ? (
          <Form.Item label={t("editor.crosstab.bucket")} tooltip={t("editor.sql.bucketTip")}>
            <Select
              value={d.ct.bucket}
              options={BUCKET_KEYS.map((b) => ({ value: b.value, label: t(`editor.crosstab.buckets.${b.key}`) }))}
              onChange={(v) => patchCt({ bucket: v })}
              style={{ width: 120 }}
            />
          </Form.Item>
        ) : null}
      </div>
      <Form.Item
        label={t("editor.crosstab.values")}
        required
        validateStatus={sqlPivotErr && !d.ct.values.some((v) => v.col) ? "error" : undefined}
        help={sqlPivotErr && !d.ct.values.some((v) => v.col) ? t("editor.crosstab.valuesRequired") : undefined}
        extra={d.ct.bucket ? t("editor.sql.bucketReadOnly") : t("editor.sql.valuesExtra")}
      >
        {d.ct.values.map((v, i) => (
          <div className="ds-join" key={i}>
            <div className="ds-where-row">
              <Select
                showSearch
                placeholder={t("editor.crosstab.valueCol")}
                value={v.col || undefined}
                options={allColGroups}
                onChange={(c) => setCtValue(i, { col: c })}
                style={{ flex: 1 }}
                disabled={!hasCols}
                popupMatchSelectWidth={false}
              />
              <Select value={v.agg} options={AGGS.map((a) => ({ value: a, label: aggLabel(a) }))} onChange={(a) => setCtValue(i, { agg: a })} style={{ width: 120 }} />
              <Input placeholder={t("editor.sql.valueLabel")} value={v.label ?? ""} onChange={(e) => setCtValue(i, { label: e.target.value })} style={{ width: 140 }} />
              <Button
                type="text"
                size="small"
                icon={<MinusCircleOutlined />}
                aria-label={t("editor.crosstab.removeValue")}
                onClick={() => patchCt({ values: d.ct.values.filter((_, j) => j !== i) })}
              />
            </div>
            <ValueEditTarget value={v.edit} dims={sqlDims} tables={utList} onChange={(e) => setCtValue(i, { edit: e })} />
          </div>
        ))}
        <Button size="small" icon={<PlusOutlined />} onClick={() => patchCt({ values: [...d.ct.values, { col: "", agg: "sum" }] })} disabled={!hasCols || d.ct.values.length >= 4}>
          {t("editor.crosstab.addValue")}
        </Button>
      </Form.Item>
      <div style={{ display: "flex", gap: 12 }}>
        <Form.Item label={t("editor.crosstab.totals")}>
          <Switch checked={d.ct.totals} onChange={(v) => patchCt({ totals: v })} />
        </Form.Item>
        <Form.Item label={t("editor.crosstab.limit")}>
          <InputNumber min={1} max={5000} step={50} value={d.ct.limit} onChange={(v) => patchCt({ limit: v ?? 500 })} style={{ width: 110 }} />
        </Form.Item>
      </div>
    </>
  );

  const sqlBlock = (
    <>
      <Form.Item label={t("editor.sql.description")}>
        <Input.TextArea rows={2} value={d.description} onChange={(e) => patch({ description: e.target.value })} placeholder={t("editor.sql.descriptionPlaceholder")} maxLength={300} />
      </Form.Item>
      <Form.Item label={t("editor.sql.sql")} required>
        <SqlAuthoring
          key={draftKey}
          sql={d.sql}
          onChange={(v) => patch({ sql: v })}
          onColumns={setSqlCols}
          canRun={canRunSql}
          autoRun
          userTables={utList}
          error={sqlErr ? t("editor.sql.sqlRequired") : undefined}
        />
      </Form.Item>
      <Form.Item label={t("editor.sql.layout")} extra={t(`editor.sql.layoutHints.${d.layout}`)}>
        <Segmented
          value={d.layout}
          onChange={(v) => patch({ layout: v as SqlLayout, ...(v === "chart" && d.viz === "table" ? { viz: "bar" as Viz } : {}) })}
          options={SQL_LAYOUTS.map((l) => ({ value: l, label: t(`editor.sql.layouts.${l}`) }))}
        />
      </Form.Item>
      {hasCols ? null : <div className="ds-form-hint">{t("editor.sql.noCols")}</div>}
      {d.layout === "table" ? (
        <>
          <Form.Item label={t("editor.columns")} extra={t("editor.sql.columnsExtra")}>
            <Select
              mode="multiple"
              allowClear
              placeholder={t("editor.columnsPlaceholder")}
              value={d.columns}
              options={allColGroups}
              onChange={(v) => patch({ columns: v })}
              disabled={!hasCols}
              maxTagCount="responsive"
            />
          </Form.Item>
          {sortBlock(1, 1000, 200)}
        </>
      ) : null}
      {d.layout === "chart" ? (
        <>
          <Form.Item label={t("editor.vizLabel")}>
            <Select
              value={d.viz === "table" ? "bar" : d.viz}
              options={VIZ_GROUPS.map((g) => ({ label: t(`editor.vizGroups.${g.key}`), options: g.vizes.map((v) => ({ value: v, label: vizLabel(v) })) }))}
              onChange={(v: Viz) => patch({ viz: v })}
              style={{ width: 220 }}
              popupMatchSelectWidth={false}
            />
          </Form.Item>
          {chartBlock}
        </>
      ) : null}
      {d.layout === "pivot" ? sqlPivotBlock : null}
      {filterBlock}
      <div className="ds-form-hint">{t("editor.sql.hint")}</div>
    </>
  );

  const siteOptions = (current: string) =>
    Array.from(new Set([...sites, ...(current ? [current] : [])]))
      .sort()
      .map((s) => ({ value: s, label: s }));

  return (
    <Drawer
      title={ws ? t("editor.titleEdit", { name: ws.name }) : t("editor.titleNew")}
      open={open}
      onClose={onClose}
      width={d.kind === "sql" ? 720 : 620}
      destroyOnClose
      footer={
        <div className="ds-drawer-foot">
          {ws && owned ? (
            <Popconfirm
              title={t("editor.deleteTitle")}
              description={t("editor.deleteDesc")}
              okText={t("editor.deleteOk")}
              okButtonProps={{ danger: true }}
              cancelText={t("editor.cancel")}
              onConfirm={remove}
            >
              <Button danger disabled={busy}>
                {t("editor.deleteBtn")}
              </Button>
            </Popconfirm>
          ) : null}
          <span className="ds-toolbar__spacer" />
          <Button onClick={onClose} disabled={busy}>
            {t("editor.cancel")}
          </Button>
          <Button type="primary" onClick={save} loading={busy} disabled={!owned}>
            {t("editor.save")}
          </Button>
        </div>
      }
    >
      {owned ? null : (
        <Alert type="info" showIcon style={{ marginBottom: 16 }} message={t("editor.notOwned", { owner: ws?.owner })} description={t("editor.notOwnedDesc")} />
      )}
      <Form layout="vertical" size="small" disabled={!owned}>
        <Form.Item label={t("editor.name")} required validateStatus={nameErr ? "error" : undefined} help={nameErr ? t("editor.nameRequired") : undefined}>
          <Input value={d.name} onChange={(e) => patch({ name: e.target.value })} placeholder={t("editor.namePlaceholder")} maxLength={60} autoFocus />
        </Form.Item>
        <Form.Item label={t("editor.kind")} extra={t(`editor.kindHints.${d.kind}`, { defaultValue: "" }) || undefined}>
          <Select
            value={d.kind}
            onChange={(v: SheetKind) => changeKind(v)}
            options={[
              { label: t("editor.kindGroups.planning"), options: KINDS.map((k) => ({ value: k, label: kindLabel(k) })) },
              { label: t("editor.kindGroups.user"), options: USER_KINDS.map((k) => ({ value: k, label: kindLabel(k) })) },
            ]}
            style={{ width: 260 }}
          />
        </Form.Item>

        {d.kind === "datagrid" ? datagridBlock : null}
        {d.kind === "sql" ? sqlBlock : null}

        {d.kind === "table" ? (
          <>
            {sourceBlock}
            {joinsBlock}
            {previewBlock}
            <Form.Item label={t("editor.columns")} extra={t("editor.columnsExtra")}>
              <Select
                mode="multiple"
                allowClear
                placeholder={t("editor.columnsPlaceholder")}
                value={d.columns}
                options={allColGroups}
                onChange={(v) => patch({ columns: v })}
                disabled={!hasCols}
                maxTagCount="responsive"
              />
            </Form.Item>
            {filterBlock}
            <div style={{ display: "flex", gap: 12 }}>
              <Form.Item label={t("editor.sortCol")} style={{ flex: 1 }}>
                <Select
                  allowClear
                  showSearch
                  placeholder={t("editor.noSort")}
                  value={d.sortCol || undefined}
                  options={allColGroups}
                  onChange={(v) => patch({ sortCol: v ?? "" })}
                  disabled={!hasCols}
                />
              </Form.Item>
              <Form.Item label={t("editor.direction")}>
                <Segmented
                  value={d.sortDesc ? "desc" : "asc"}
                  onChange={(v) => patch({ sortDesc: v === "desc" })}
                  options={[
                    { value: "asc", label: t("editor.asc") },
                    { value: "desc", label: t("editor.desc") },
                  ]}
                />
              </Form.Item>
              <Form.Item label={t("editor.perPage")}>
                <InputNumber min={50} max={1000} step={50} value={d.limit} onChange={(v) => patch({ limit: v ?? 200 })} style={{ width: 100 }} />
              </Form.Item>
            </div>

            <Form.Item label={t("editor.vizLabel")}>
              <Select
                value={d.viz}
                options={[{ value: "table", label: vizLabel("table") }, ...VIZ_GROUPS.map((g) => ({ label: t(`editor.vizGroups.${g.key}`), options: g.vizes.map((v) => ({ value: v, label: vizLabel(v) })) }))]}
                onChange={(v: Viz) => patch({ viz: v })}
                style={{ width: 220 }}
                popupMatchSelectWidth={false}
              />
            </Form.Item>
            {d.viz !== "table" ? chartBlock : null}
            <div className="ds-form-hint">{t("editor.tableHint")}</div>
          </>
        ) : null}

        {d.kind === "pivot" ? (
          <>
            <div style={{ display: "flex", gap: 12 }}>
              <Form.Item label={t("editor.pivot.measure")} style={{ flex: 1 }}>
                <Select value={d.pivot.measure} options={MEASURES.map((m) => ({ value: m, label: measureLabel(m) }))} onChange={(v) => patchPivot({ measure: v })} />
              </Form.Item>
              <Form.Item label={t("editor.pivot.bucket")}>
                <Segmented
                  value={d.pivot.bucket}
                  onChange={(v) => patchPivot({ bucket: v as PivotConfig["bucket"] })}
                  options={[
                    { value: "week", label: bucketLabel("week") },
                    { value: "month", label: bucketLabel("month") },
                  ]}
                />
              </Form.Item>
            </div>
            <div style={{ display: "flex", gap: 12 }}>
              <Form.Item label={t("editor.pivot.type")} style={{ flex: 1 }}>
                <Select
                  allowClear
                  placeholder={t("editor.pivot.all")}
                  value={d.pivot.type || undefined}
                  options={PART_TYPES.map((ty) => ({ value: ty, label: ty }))}
                  onChange={(v) => patchPivot({ type: v ?? "" })}
                />
              </Form.Item>
              <Form.Item label={t("editor.pivot.site")} style={{ flex: 1 }}>
                <Select
                  allowClear
                  showSearch
                  placeholder={t("editor.pivot.all")}
                  value={d.pivot.site || undefined}
                  options={sites.map((s) => ({ value: s, label: s }))}
                  onChange={(v) => patchPivot({ site: v ?? "" })}
                />
              </Form.Item>
              <Form.Item label={t("editor.pivot.onlyLate")}>
                <Switch checked={!!d.pivot.only_late} onChange={(v) => patchPivot({ only_late: v })} />
              </Form.Item>
            </div>
            <Form.Item label={t("editor.pivot.search")}>
              <Input value={d.pivot.q ?? ""} onChange={(e) => patchPivot({ q: e.target.value })} placeholder={t("editor.pivot.searchPlaceholder")} allowClear />
            </Form.Item>
            <div className="ds-form-hint">{t("editor.pivot.hint")}</div>
          </>
        ) : null}

        {d.kind === "crosstab" ? (
          <>
            {sourceBlock}
            {joinsBlock}
            {previewBlock}
            <Form.Item
              label={t("editor.crosstab.rows")}
              required
              validateStatus={ctErr && !d.ct.rows.length ? "error" : undefined}
              help={ctErr && !d.ct.rows.length ? t("editor.crosstab.rowsRequired") : undefined}
            >
              <Select
                mode="multiple"
                showSearch
                placeholder={t("editor.crosstab.rowsPlaceholder")}
                value={d.ct.rows}
                options={allColGroups}
                onChange={(v) => patchCt({ rows: v.slice(0, 3) })}
                maxCount={3}
                disabled={!hasCols}
              />
            </Form.Item>
            <div style={{ display: "flex", gap: 12 }}>
              <Form.Item label={t("editor.crosstab.col")} style={{ flex: 1 }}>
                <Select
                  allowClear
                  showSearch
                  placeholder={t("editor.crosstab.colPlaceholder")}
                  value={d.ct.col || undefined}
                  options={allColGroups}
                  onChange={(v) => patchCt({ col: v ?? "", bucket: v && isDateLike(v) ? d.ct.bucket || "month" : "" })}
                  disabled={!hasCols}
                />
              </Form.Item>
              {d.ct.col && isDateLike(d.ct.col) ? (
                <Form.Item label={t("editor.crosstab.bucket")}>
                  <Select
                    value={d.ct.bucket}
                    options={BUCKET_KEYS.map((b) => ({ value: b.value, label: t(`editor.crosstab.buckets.${b.key}`) }))}
                    onChange={(v) => patchCt({ bucket: v })}
                    style={{ width: 120 }}
                  />
                </Form.Item>
              ) : null}
            </div>
            <Form.Item
              label={t("editor.crosstab.values")}
              required
              validateStatus={ctErr && !d.ct.values.some((v) => v.col) ? "error" : undefined}
              help={ctErr && !d.ct.values.some((v) => v.col) ? t("editor.crosstab.valuesRequired") : undefined}
            >
              {d.ct.values.map((v, i) => (
                <div className="ds-where-row" key={i}>
                  <Select
                    showSearch
                    placeholder={t("editor.crosstab.valueCol")}
                    value={v.col || undefined}
                    options={allColGroups}
                    onChange={(c) => patchCt({ values: d.ct.values.map((x, j) => (j === i ? { ...x, col: c } : x)) })}
                    style={{ flex: 1 }}
                    disabled={!hasCols}
                    popupMatchSelectWidth={false}
                  />
                  <Select
                    value={v.agg}
                    options={AGGS.map((a) => ({ value: a, label: aggLabel(a) }))}
                    onChange={(a) => patchCt({ values: d.ct.values.map((x, j) => (j === i ? { ...x, agg: a } : x)) })}
                    style={{ width: 130 }}
                  />
                  <Button
                    type="text"
                    size="small"
                    icon={<MinusCircleOutlined />}
                    aria-label={t("editor.crosstab.removeValue")}
                    onClick={() => patchCt({ values: d.ct.values.filter((_, j) => j !== i) })}
                  />
                </div>
              ))}
              <Button
                size="small"
                icon={<PlusOutlined />}
                onClick={() => patchCt({ values: [...d.ct.values, { col: "", agg: "sum" }] })}
                disabled={!hasCols || d.ct.values.length >= 4}
              >
                {t("editor.crosstab.addValue")}
              </Button>
            </Form.Item>
            <div style={{ display: "flex", gap: 12 }}>
              <Form.Item label={t("editor.crosstab.totals")}>
                <Switch checked={d.ct.totals} onChange={(v) => patchCt({ totals: v })} />
              </Form.Item>
              <Form.Item label={t("editor.crosstab.limit")}>
                <InputNumber min={50} max={5000} step={50} value={d.ct.limit} onChange={(v) => patchCt({ limit: v ?? 500 })} style={{ width: 110 }} />
              </Form.Item>
            </div>
            {filterBlock}
            <div className="ds-form-hint">{t("editor.crosstab.hint")}</div>
          </>
        ) : null}

        {d.kind === "network" ? (
          <>
            <Form.Item label={t("editor.network.part")} required validateStatus={netErr ? "error" : undefined} help={netErr ? t("editor.network.partRequired") : undefined}>
              <PartSearch sid={sid} value={d.net.part} onPick={(part, site) => patchNet({ part, site })} size="middle" style={{ width: "100%" }} />
            </Form.Item>
            <div style={{ display: "flex", gap: 12 }}>
              <Form.Item label={t("editor.network.site")} style={{ flex: 1 }} extra={t("editor.network.siteExtra")}>
                <Select
                  allowClear
                  showSearch
                  placeholder={t("editor.network.firstSite")}
                  value={d.net.site || undefined}
                  options={siteOptions(d.net.site)}
                  onChange={(v) => patchNet({ site: v ?? "" })}
                />
              </Form.Item>
              <Form.Item label={t("editor.network.up")}>
                <InputNumber min={LEVELS.min} max={LEVELS.max} value={d.net.up} onChange={(v) => patchNet({ up: v ?? LEVELS.def })} style={{ width: 90 }} />
              </Form.Item>
              <Form.Item label={t("editor.network.down")}>
                <InputNumber min={LEVELS.min} max={LEVELS.max} value={d.net.down} onChange={(v) => patchNet({ down: v ?? LEVELS.def })} style={{ width: 90 }} />
              </Form.Item>
            </div>
            <div className="ds-form-hint">{t("editor.network.hint")}</div>
          </>
        ) : null}

        {d.kind === "bom" ? (
          <>
            <Form.Item label={t("editor.bom.part")} required validateStatus={bomErr ? "error" : undefined} help={bomErr ? t("editor.bom.partRequired") : undefined}>
              <PartSearch sid={sid} value={d.bom.part} onPick={(part, site) => patchBom({ part, site })} size="middle" style={{ width: "100%" }} />
            </Form.Item>
            <div style={{ display: "flex", gap: 12 }}>
              <Form.Item label={t("editor.bom.site")} style={{ flex: 1 }} extra={t("editor.bom.siteExtra")}>
                <Select
                  allowClear
                  showSearch
                  placeholder={t("editor.bom.firstSite")}
                  value={d.bom.site || undefined}
                  options={siteOptions(d.bom.site)}
                  onChange={(v) => patchBom({ site: v ?? "" })}
                />
              </Form.Item>
              <Form.Item label={t("editor.bom.direction")}>
                <Segmented
                  value={d.bom.direction}
                  onChange={(v) => patchBom({ direction: v as BomDirection })}
                  options={BOM_DIRECTIONS.map((k) => ({ value: k, label: directionLabel(k) }))}
                />
              </Form.Item>
              <Form.Item label={t("editor.bom.levels")}>
                <InputNumber min={BOM_LEVELS.min} max={BOM_LEVELS.max} value={d.bom.levels} onChange={(v) => patchBom({ levels: v ?? BOM_LEVELS.def })} style={{ width: 80 }} />
              </Form.Item>
              <Form.Item label={t("editor.bom.includeExpired")}>
                <Switch checked={d.bom.include_expired} onChange={(v) => patchBom({ include_expired: v })} />
              </Form.Item>
            </div>
            <div className="ds-form-hint">{t("editor.bom.hint")}</div>
          </>
        ) : null}

        {d.kind === "balance" ? (
          <>
            <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
              <Form.Item label={t("editor.balance.level")}>
                <Segmented value={d.bal.level} onChange={(v) => patchBal({ level: v as BalanceLevel })} options={BALANCE_LEVELS.map((l) => ({ value: l, label: levelLabel(l) }))} />
              </Form.Item>
              <Form.Item label={t("editor.balance.months")}>
                <InputNumber min={BALANCE_MONTHS.min} max={BALANCE_MONTHS.max} value={d.bal.months} onChange={(v) => patchBal({ months: v ?? BALANCE_MONTHS.def })} style={{ width: 90 }} />
              </Form.Item>
              <Form.Item label={t("editor.balance.onlyShort")}>
                <Switch checked={d.bal.only_short} onChange={(v) => patchBal({ only_short: v })} />
              </Form.Item>
            </div>
            <Form.Item label={t("editor.balance.group")} extra={t("editor.balance.groupHint")}>
              <Select
                allowClear
                showSearch
                placeholder={t("editor.balance.groupAll")}
                value={d.bal.group || undefined}
                options={orderGroupIds([...productGroups.ids, ...(d.bal.group ? [d.bal.group] : [])]).map((g) => ({ value: g, label: g }))}
                onChange={(v) => {
                  const g = v ?? "";
                  const h = g ? profileHorizon(productGroups.profiles[g]) : undefined;
                  patchBal(h ? { group: g, months: h } : { group: g });
                }}
                style={{ width: 240 }}
              />
            </Form.Item>
            <Form.Item label={t("editor.balance.measure")}>
              <Segmented
                value={d.bal.measure}
                onChange={(v) => patchBal({ measure: v as BalanceMeasure })}
                options={BALANCE_MEASURES.map((m) => ({ value: m, label: balanceMeasureLabel(m) }))}
              />
            </Form.Item>
            <div className="ds-form-hint">{t("editor.balance.hint")}</div>
          </>
        ) : null}
      </Form>
    </Drawer>
  );
}
