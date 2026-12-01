/* Balance check worksheet (CONTRACTS.md §57): rows are nodes at the chosen
 * view (§83: the CASD points, or every SCM Planning BOM item), columns are months, cells show one measure
 * (demand / supply / balance / CASD / shortage). With Measure = CASD the
 * cells are editable: edits collect locally (yellow) and "Publish CASD"
 * writes them as ceilings in one call. A month cell opens a detail drawer.
 * `compact` is the dashboard tile: no toolbar, read-only, the worksheet's
 * measure. §60: a Group filter (product group = Part.ProductGroup1) with the
 * group's balance profile summarised under the toolbar; the group's
 * horizon_months becomes the Months default when a group is picked. §62.5:
 * the detail drawer also shows the node's PTF date and an exception count,
 * fetched from /api/scenario/{sid}/node (the balance payload is pinned) unless
 * the payload already carries them (optional fields, read defensively). §63.4:
 * the same drawer shows the month's scrap (expired lots) when the cell, the row
 * or the node payload carries it, and §63.1 adds "deferred" to the exception
 * kinds, each listed under its own label. §64: the drawer adds the node's
 * allocation outcome (allocated / short / unmet, §64.2) and MLS actions (§64.5)
 * when the node payload carries them — every field optional, read defensively —
 * and a "Quote this node" button when the page offers the ATP / CTP modal.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { AgGridReact, type CustomCellRendererProps, type CustomNoRowsOverlayProps } from "ag-grid-react";
import type { CellClassParams, CellClickedEvent, ColDef, ColGroupDef, EditableCallbackParams, ICellRendererParams, ValueFormatterParams, ValueGetterParams, ValueSetterParams } from "ag-grid-community";
import { Alert, App as AntApp, Button, DatePicker, Drawer, Input, InputNumber, Segmented, Select, Switch, Tooltip } from "antd";
import dayjs from "dayjs";
import { SearchOutlined, SettingOutlined } from "@ant-design/icons";
import {
  api,
  errorText,
  EXCEPTION_KINDS,
  isAbort,
  tableRecords,
  type BalanceCell,
  type BalanceConfig,
  type BalanceLine,
  type BalanceGroup,
  type BalanceLevel,
  type BalanceMeasure,
  type BalanceOut,
  type BalanceRow,
  type MlsAction,
  type NodeOut,
  type ProductGroupRow,
  type Worksheet,
} from "../../api";
import { useScenario } from "../../app/scenario";
import { agTheme } from "../../app/theme";
import { fmt, fmtNum, Lamp } from "../../components";
import { tw } from "./useWorkbooks";
import { CasdPlacementButton, CasdTag } from "./CasdPlacement";
import "./workbooks.css";

// ------------------------------------------------------------- config

/** §83: the CASD points first, then every SCM Planning BOM item (CASDP / JDP are no longer levels) */
export const BALANCE_LEVELS: BalanceLevel[] = ["CASD", "PBOM"];
export const BALANCE_MEASURES: BalanceMeasure[] = ["both", "demand", "supply", "balance", "casd", "shortage"];
/** §57.3: Measure = both shows every node as these lines, in this order */
export const BALANCE_LINES: BalanceLine[] = ["demand", "supply", "planned", "balance"];
export const balanceLineLabel = (l: BalanceLine): string => tw(`balance.lines.${l}`);
/** §60.6: the Months cap equals the backend's (balance endpoint and ProductGroup.horizon_months both clamp to 1..36) */
export const BALANCE_MONTHS = { min: 1, max: 36, def: 12 };
export const levelLabel = (l: BalanceLevel): string => tw(`balance.levels.${l}`);
export const balanceMeasureLabel = (m: BalanceMeasure): string => tw(`balance.measures.${m}`);

export function normalizeBalance(b?: BalanceConfig): Required<BalanceConfig> {
  const months = typeof b?.months === "number" && Number.isFinite(b.months) ? Math.round(b.months) : BALANCE_MONTHS.def;
  return {
    // a sheet saved with one of the old levels (CASDP / JDP / SNP) opens on the item list
    level: b?.level && BALANCE_LEVELS.includes(b.level) ? b.level : "PBOM",
    months: Math.max(BALANCE_MONTHS.min, Math.min(BALANCE_MONTHS.max, months)),
    measure: b?.measure && BALANCE_MEASURES.includes(b.measure) ? b.measure : "both",
    only_short: !!b?.only_short,
    from: (b?.from ?? "").trim(),
    q: (b?.q ?? "").trim(),
    group: (b?.group ?? "").trim(),
    pgroup: (b?.pgroup ?? "").trim(),
    idle: !!b?.idle,
  };
}

// ------------------------------------------------ product groups (§60)

export const DEFAULT_GROUP = "default";

/** default first, then alphabetical */
export function orderGroupIds(ids: Iterable<string>): string[] {
  const set = new Set(ids);
  const rest = [...set].filter((g) => g !== DEFAULT_GROUP).sort((a, b) => a.localeCompare(b));
  return set.has(DEFAULT_GROUP) ? [DEFAULT_GROUP, ...rest] : rest;
}

export interface ProductGroups {
  ids: string[];
  profiles: Record<string, ProductGroupRow>;
}

const NO_GROUPS: ProductGroups = { ids: [], profiles: {} };

/**
 * Every defined product group and its balance profile, read from the
 * ProductGroup control table. Empty when the backend has no such table yet
 * (pre-§60), so callers degrade to the groups the balance response carries.
 */
export function useProductGroups(sid: string, enabled = true, refreshKey?: unknown): ProductGroups {
  const [out, setOut] = useState<ProductGroups>(NO_GROUPS);
  useEffect(() => {
    if (!enabled) return;
    const ac = new AbortController();
    api
      .table("ProductGroup", { sid, limit: 500 }, ac.signal)
      .then((tbl) => {
        const profiles: Record<string, ProductGroupRow> = {};
        for (const rec of tableRecords(tbl)) {
          const id = rec.id === null || rec.id === undefined ? "" : String(rec.id);
          if (id) profiles[id] = rec as unknown as ProductGroupRow;
        }
        setOut({ ids: orderGroupIds(Object.keys(profiles)), profiles });
      })
      .catch((e: unknown) => {
        if (!isAbort(e)) setOut(NO_GROUPS);
      });
    return () => ac.abort();
  }, [sid, enabled, refreshKey]);
  return out;
}

/** horizon_months of a profile when it is a usable number */
export function profileHorizon(p: ProductGroupRow | undefined): number | undefined {
  const n = p?.horizon_months;
  const v = typeof n === "number" ? n : Number(n);
  return Number.isFinite(v) && v > 0 ? Math.round(v) : undefined;
}

const splitList = (v: unknown): string[] =>
  v === null || v === undefined
    ? []
    : String(v)
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);

const isYes = (v: unknown, dflt = true): boolean => (v === null || v === undefined || v === "" ? dflt : String(v).trim().toUpperCase() !== "N");

/** The three headline numbers of a balance view. */
export interface BalanceStats {
  nodes: number;
  shortNodes: number;
  shortageTotal: number;
  /** supply / demand over the horizon, in percent; null when there is no demand */
  coverage: number | null;
}

// ------------------------------------------------------------ helpers

type Rec = BalanceRow & { __id: string; __line?: BalanceLine };
/** the left-hand columns are printed once per node: on its first line */
const firstLine = (r: Rec | undefined): boolean => !r?.__line || r.__line === BALANCE_LINES[0];
type PendingCasd = Record<string, number>; // "node|month" → qty

const pkey = (node: string, month: string) => `${node}|${month}`;

/** CASD shown in a cell: the pending edit, else the current ceiling, else the suggestion min(demand, supply). */
function casdValue(cell: BalanceCell | undefined, pendingQty: number | undefined): { value: number | null; suggested: boolean } {
  if (pendingQty !== undefined) return { value: pendingQty, suggested: false };
  if (!cell) return { value: null, suggested: false };
  if (cell.casd !== null && cell.casd !== undefined) return { value: cell.casd, suggested: false };
  return { value: Math.min(cell.demand ?? 0, cell.supply ?? 0), suggested: true };
}

function lineValue(cell: BalanceCell | undefined, line: BalanceLine): number | null {
  if (!cell) return null;
  switch (line) {
    case "demand":
      return cell.demand;
    case "supply":
      return cell.supply;
    case "planned":
      return cell.planned;
    case "balance":
      return cell.balance;
    default:
      return null;
  }
}

function measureValue(cell: BalanceCell | undefined, m: BalanceMeasure, pendingQty: number | undefined): number | null {
  if (!cell) return null;
  switch (m) {
    case "both":
      return cell.balance;
    case "demand":
      return cell.demand;
    case "supply":
      return cell.supply;
    case "balance":
      return cell.balance;
    case "casd":
      return casdValue(cell, pendingQty).value;
    case "shortage":
      return cell.balance < 0 ? -cell.balance : 0;
    default:
      return null;
  }
}

export function balanceStats(rows: BalanceRow[], months: string[]): BalanceStats {
  let demand = 0;
  let supply = 0;
  let shortNodes = 0;
  let shortageTotal = 0;
  for (const r of rows) {
    let short = false;
    for (const m of months) {
      const c = r.cells[m];
      if (!c) continue;
      demand += c.demand ?? 0;
      supply += c.supply ?? 0;
      if (c.short) short = true;
    }
    if (short) shortNodes += 1;
    shortageTotal += r.shortage_total ?? 0;
  }
  return { nodes: rows.length, shortNodes, shortageTotal, coverage: demand > 0 ? (supply / demand) * 100 : null };
}

// ----------------------------------------------------------- renderers

function EmptyCell() {
  return null;
}

function StageCell(p: CustomCellRendererProps<Rec, string>) {
  const { t } = useTranslation("workbooks");
  const r = p.data;
  if (!r) return null;
  return (
    <span>
      {r.stage || "—"}
      <CasdTag codes={r.casd_at} />
      {r.fe ? (
        <Tooltip title={t("balance.feTip")}>
          <span className="ds-net-type" style={{ marginLeft: 6 }}>
            {t("balance.fe")}
          </span>
        </Tooltip>
      ) : null}
    </span>
  );
}

function LateCell(p: CustomCellRendererProps<Rec, number>) {
  return <Lamp days={p.value ?? 0} />;
}

/** One line under the toolbar: what the chosen group's balance profile counts (§60.6). */
function ProfileLine({ group, profile }: { group: string; profile: ProductGroupRow | undefined }) {
  const { t } = useTranslation("workbooks");
  if (!profile) {
    return (
      <div className="ds-bal-profile">
        <span className="ds-bal-profile__name">{t("balance.profile.title", { group })}</span>
        <span className="muted">{t("balance.profile.missing")}</span>
      </div>
    );
  }
  const orders = isYes(profile.orders_count);
  const consume = isYes(profile.orders_consume);
  const planned = isYes(profile.planned_count);
  const list = (v: unknown, all: string) => splitList(v).join(", ") || all;
  const item = (label: string, value: string, on = true) => (
    <span className={`ds-bal-profile__item${on ? "" : " ds-bal-profile__item--off"}`}>
      {label} <b>{value}</b>
    </span>
  );
  const horizon = profileHorizon(profile);
  return (
    <div className="ds-bal-profile">
      <span className="ds-bal-profile__name">{t("balance.profile.title", { group })}</span>
      {item(
        t("balance.profile.orders"),
        orders ? `${t("balance.profile.ordersCounted")} · ${consume ? t("balance.profile.consume") : t("balance.profile.noConsume")}` : t("balance.profile.ordersIgnored"),
        orders,
      )}
      {item(t("balance.profile.forecast"), list(profile.forecast_categories, t("balance.profile.forecastAll")))}
      {item(t("balance.profile.ceiling"), list(profile.ceiling_categories, t("balance.profile.ceilingAll")))}
      {item(t("balance.profile.fe"), list(profile.fe_types, t("balance.profile.feAll")))}
      {item(t("balance.profile.planned"), planned ? t("balance.profile.plannedCounted") : t("balance.profile.plannedIgnored"), planned)}
      {horizon ? <span className="ds-bal-profile__item muted">{t("balance.profile.horizon", { count: horizon })}</span> : null}
    </div>
  );
}

type Status = { kind: "ok" } | { kind: "empty" } | { kind: "error"; message: string };

interface OverlayParams {
  status: Status;
  onRetry: () => void;
}

function Overlay(p: CustomNoRowsOverlayProps<Rec> & OverlayParams) {
  const { t } = useTranslation("workbooks");
  if (p.status.kind === "error") {
    return (
      <div className="ds-sheet__overlay">
        <h4>{t("balance.loadFailed")}</h4>
        <p>{p.status.message}</p>
        <Button size="small" onClick={p.onRetry}>
          {t("balance.retry")}
        </Button>
      </div>
    );
  }
  if (p.status.kind === "empty") {
    return (
      <div className="ds-sheet__overlay">
        <h4>{t("balance.emptyTitle")}</h4>
        <p>{t("balance.emptyText")}</p>
      </div>
    );
  }
  return null;
}

// -------------------------------------------------------------- detail

type Loose = Record<string, unknown>;

/** The first non-null value under any of `keys` on any of `objs` (payload fields the contract leaves optional). */
function firstField(objs: (object | null | undefined)[], keys: string[]): unknown {
  for (const o of objs) {
    if (!o) continue;
    for (const k of keys) {
      const v = (o as Loose)[k];
      if (v !== undefined && v !== null) return v;
    }
  }
  return undefined;
}

/** §62.5: the node's planning time fence date — the month cell's first, then the row's; null when the backend sends none. */
export function ptfDateOf(row: object | null | undefined, cell: object | null | undefined): string | null {
  const v = firstField([cell, row], ["ptf_date", "ptf", "PTFDate", "planning_time_fence_date"]);
  return typeof v === "string" && v.trim() ? v.trim() : null;
}

export interface ExceptionSummary {
  count: number;
  /** kind → count, when the payload says which kinds (frozen / no_orders / max_orders) */
  kinds: [string, number][];
}

/**
 * §62.5: exception info in whatever shape the backend chose — a count, one
 * exception string (as on a PlannedOrder row), a list of strings or rows, or
 * {kind: count} (optionally with its own `count`). null = no such field.
 */
export function summarizeExceptions(v: unknown): ExceptionSummary | null {
  if (v === undefined || v === null) return null;
  if (typeof v === "number") return Number.isFinite(v) ? { count: v, kinds: [] } : null;
  if (typeof v === "string") {
    const s = v.trim();
    return s ? { count: 1, kinds: [[s, 1]] } : { count: 0, kinds: [] };
  }
  if (Array.isArray(v)) {
    const m = new Map<string, number>();
    for (const x of v) {
      const k = typeof x === "string" ? x.trim() : x && typeof x === "object" ? String((x as Loose).exception ?? (x as Loose).kind ?? "").trim() : "";
      if (k) m.set(k, (m.get(k) ?? 0) + 1);
    }
    return { count: v.length, kinds: [...m] };
  }
  if (typeof v === "object") {
    const o = v as Loose;
    const kinds: [string, number][] = [];
    let sum = 0;
    for (const [k, n] of Object.entries(o)) {
      if (k === "count") continue;
      const x = typeof n === "number" ? n : Number(n);
      if (Number.isFinite(x)) {
        kinds.push([k, x]);
        sum += x;
      }
    }
    const own = typeof o.count === "number" ? o.count : Number(o.count);
    return { count: Number.isFinite(own) ? own : sum, kinds };
  }
  return null;
}

/** §62.5: the month cell's exceptions, else the row's (over the horizon); null when neither is present. */
export function exceptionsOf(row: object | null | undefined, cell: object | null | undefined): ExceptionSummary | null {
  return summarizeExceptions(firstField([cell, row], ["exceptions", "exception_count", "exception"]));
}

/**
 * The exception kinds in display order: the known kinds (§62.5 frozen /
 * no_orders / max_orders, §63.1 deferred) first and in that order, then any
 * kind the backend added, by name. Zero counts are dropped.
 */
export function orderExceptionKinds(kinds: [string, number][]): [string, number][] {
  const known = EXCEPTION_KINDS as readonly string[];
  const present = kinds.filter(([, n]) => n > 0);
  const head = known.flatMap((k) => present.filter(([kk]) => kk === k));
  const rest = present.filter(([k]) => !known.includes(k)).sort((a, b) => a[0].localeCompare(b[0]));
  return [...head, ...rest];
}

const finiteNum = (v: unknown): number | null => {
  if (v === null || v === undefined || v === "") return null;
  const n = typeof v === "number" ? v : Number(v);
  return Number.isFinite(n) ? n : null;
};

/** §63.4: the month cell's scrap, else the row's (over the horizon); null when neither carries it. */
export function scrapOf(row: object | null | undefined, cell: object | null | undefined): number | null {
  return finiteNum(firstField([cell, row], ["scrap", "scrapped", "scrap_qty"]));
}

/**
 * §63.4: scrap for one month from the node payload — the sum of `scrap` over
 * the NodePlan rows whose bucket falls in that month (the drawer asks for
 * monthly buckets, so normally one row), else the node total `scrap` when the
 * rows carry none. null = the backend sends no scrap at all.
 */
export function scrapFromNode(info: NodeOut | null | undefined, month: string): number | null {
  if (!info) return null;
  const rows = Array.isArray(info.rows) ? info.rows : [];
  let seen = false;
  let sum = 0;
  for (const r of rows) {
    const v = finiteNum(r?.scrap);
    if (v === null) continue;
    seen = true;
    if (typeof r.bucket === "string" && r.bucket.startsWith(month)) sum += v;
  }
  if (seen) return sum;
  return finiteNum(info.scrap);
}

// ------------------------------------------------- §64 allocation / MLS

/** "YYYY-MM" of a date-like string, else null. */
const monthOf = (v: unknown): string | null => (typeof v === "string" && /^\d{4}-\d{2}/.test(v) ? v.slice(0, 7) : null);
/** the object entries of a list the backend may or may not send */
const rowsOf = (v: unknown): Loose[] => (Array.isArray(v) ? v.filter((x): x is Loose => !!x && typeof x === "object") : []);

/**
 * §64.2: demand left unmet in the month — the sum of `kind: "unmet"` events
 * dated in the month (the shape pass records the allocation shortfall that
 * way), else an `unmet` column on the month's NodePlan rows, else the node's
 * own `unmet` total (or its allocation summary's). null = the backend sends
 * no such thing.
 */
export function unmetFromNode(info: NodeOut | null | undefined, month: string): number | null {
  if (!info) return null;
  let seen = false;
  let sum = 0;
  for (const e of rowsOf(info.events)) {
    if (String(e.kind ?? "").toLowerCase() !== "unmet") continue;
    seen = true;
    const m = monthOf(e.date ?? e.day ?? e.due);
    if (m === null || m === month) sum += finiteNum(e.qty) ?? 0;
  }
  if (seen) return sum;
  for (const r of rowsOf(info.rows)) {
    const v = finiteNum(r.unmet);
    if (v === null) continue;
    seen = true;
    if (monthOf(r.bucket) === month) sum += v;
  }
  if (seen) return sum;
  const summary = info.allocation && !Array.isArray(info.allocation) ? (info.allocation as Loose) : null;
  return finiteNum(info.unmet) ?? finiteNum(summary?.unmet);
}

export interface AllocationSummary {
  requested: number | null;
  allocated: number | null;
  short: number | null;
}

/**
 * §64.2: the node's allocation for the month — Allocation / AllocationDecision
 * rows (`allocations`, or `allocation` as a list) summed over the month's
 * buckets (rows without a bucket count everywhere), else an `allocation`
 * summary object as is. null = nothing on the payload.
 */
export function allocationFromNode(info: NodeOut | null | undefined, month: string): AllocationSummary | null {
  if (!info) return null;
  const rows = rowsOf(info.allocations).length ? rowsOf(info.allocations) : rowsOf(info.allocation);
  if (rows.length) {
    const acc: Record<keyof AllocationSummary, number | null> = { requested: null, allocated: null, short: null };
    const add = (k: keyof AllocationSummary, v: number | null) => {
      if (v !== null) acc[k] = (acc[k] ?? 0) + v;
    };
    for (const r of rows) {
      const m = monthOf(r.bucket ?? r.date);
      if (m !== null && m !== month) continue;
      add("requested", finiteNum(r.requested));
      add("allocated", finiteNum(r.allocated ?? r.allocated_qty));
      add("short", finiteNum(r.short ?? r.short_qty));
    }
    // rows exist but none for this month: the node is allocated, this month has nothing to share
    if (acc.requested === null && acc.allocated === null && acc.short === null) return { requested: null, allocated: 0, short: 0 };
    return acc;
  }
  const o = info.allocation && typeof info.allocation === "object" && !Array.isArray(info.allocation) ? (info.allocation as Loose) : null;
  if (o) {
    const s: AllocationSummary = { requested: finiteNum(o.requested), allocated: finiteNum(o.allocated), short: finiteNum(o.short) };
    if (s.requested !== null || s.allocated !== null || s.short !== null) return s;
  }
  return null;
}

/** §64.5: whether the node payload speaks of MLS at all (even an empty list shows the section). */
export function mlsPresent(info: NodeOut | null | undefined): boolean {
  return !!info && (info.mls !== undefined || info.mls_decisions !== undefined || info.mls_actions !== undefined);
}

/** §64.5: the MLS decisions on the node payload, whichever field carries them; only entries with an `action`. */
export function mlsFromNode(info: NodeOut | null | undefined): MlsAction[] {
  if (!info) return [];
  let list: unknown = rowsOf(info.mls_decisions).length ? info.mls_decisions : rowsOf(info.mls_actions).length ? info.mls_actions : null;
  if (!list) {
    const m = info.mls;
    if (Array.isArray(m)) list = m;
    else if (m && typeof m === "object") list = m.decisions ?? m.actions ?? m.rows;
  }
  return rowsOf(list).filter((r) => typeof r.action === "string" && r.action.trim() !== "") as MlsAction[];
}

/** Known MLS action names get a label; anything else shows its wire name. */
const MLS_ACTION_LABELS = new Set(["release_early", "early_release", "substitute", "substitution", "alt_source", "source", "alternate_source", "unsatisfied"]);

function DetailDrawer({
  open,
  sid,
  row,
  month,
  pendingQty,
  onClose,
  onQuote,
}: {
  open: boolean;
  sid: string;
  row: Rec | null;
  month: string;
  pendingQty: number | undefined;
  onClose: () => void;
  /** §64.1: offered by the Balance page; opens the ATP / CTP modal on this node */
  onQuote?: (node: string) => void;
}) {
  const { t } = useTranslation("workbooks");
  const c = row?.cells[month];
  const num = (v: number | null | undefined) => (v === null || v === undefined ? "–" : fmt(v));
  // §62.5 / §63.4 / §64: the balance payload is pinned, so the PTF date,
  // exception counts, scrap, allocation and MLS actions come from
  // /api/scenario/{sid}/node (monthly buckets, so a row lines up with the
  // month); for the PTF date, exceptions and scrap a payload that carries them
  // itself (cell first, then row) still wins
  const node = row?.node ?? "";
  const [info, setInfo] = useState<NodeOut | null>(null);
  useEffect(() => {
    setInfo(null);
    if (!open || !node) return;
    const ac = new AbortController();
    api
      .node(sid, { node, bucket: "month" }, ac.signal)
      .then(setInfo)
      .catch((e: unknown) => {
        // 404 = the node has no plan row (nothing to show); other errors stay silent too
        if (!isAbort(e)) setInfo(null);
      });
    return () => ac.abort();
  }, [open, sid, node]);
  const ptf = ptfDateOf(row, c) ?? ptfDateOf(info, null);
  const exc = exceptionsOf(row, c) ?? exceptionsOf(info, null);
  const scrap = scrapOf(row, c) ?? scrapFromNode(info, month);
  const excKinds = exc ? orderExceptionKinds(exc.kinds) : [];
  const kindLabel = (k: string) => ((EXCEPTION_KINDS as readonly string[]).includes(k) ? t(`balance.detail.exceptionKinds.${k}`) : k);
  // §64.2 / §64.5
  const alloc = allocationFromNode(info, month);
  const unmet = unmetFromNode(info, month);
  const mls = mlsFromNode(info);
  const showMls = mlsPresent(info);
  const actionLabel = (a: string) => (MLS_ACTION_LABELS.has(a) ? t(`balance.detail.mlsActions.${a}`) : a);
  const paramText = (p: unknown) => (p === null || p === undefined || p === "" ? "" : t("balance.detail.mlsParam", { param: typeof p === "number" ? fmt(p) : String(p) }));
  return (
    <Drawer
      open={open}
      onClose={onClose}
      width={360}
      title={row ? t("balance.detail.title", { node: row.node, month }) : ""}
      extra={
        row && onQuote ? (
          <Button size="small" onClick={() => onQuote(row.node)}>
            {t("balance.detail.quote")}
          </Button>
        ) : undefined
      }
      destroyOnClose
    >
      {row && c ? (
        <dl className="ds-bal-detail">
          <dt className="ds-bal-detail__group">{t("balance.detail.demand")}</dt>
          <dt>{t("balance.detail.orders")}</dt>
          <dd>{num(c.orders)}</dd>
          <dt>{t("balance.detail.forecast")}</dt>
          <dd>{num(c.forecast)}</dd>
          <dt>{t("balance.detail.demand")}</dt>
          <dd className="ds-bal-detail__sum">{num(c.demand)}</dd>

          <dt className="ds-bal-detail__group">{t("balance.detail.supply")}</dt>
          <dt>{t("balance.detail.onhand")}</dt>
          <dd>{num(c.onhand)}</dd>
          <dt>{t("balance.detail.sr")}</dt>
          <dd>{num(c.sr)}</dd>
          <dt>{t("balance.detail.feSupply")}</dt>
          <dd>{num(c.fe_supply)}</dd>
          <dt>{t("balance.detail.wip")}</dt>
          <dd>{num(c.wip)}</dd>
          <dt>{t("balance.detail.planned")}</dt>
          <dd>{num(c.planned)}</dd>
          {scrap !== null ? (
            <>
              <dt>
                <Tooltip title={t("balance.detail.scrapTip")}>
                  <span>{t("balance.detail.scrap")}</span>
                </Tooltip>
              </dt>
              <dd className={scrap > 0 ? "ds-lamp--moved-worse" : undefined}>{scrap > 0 ? `−${fmt(scrap)}` : num(scrap)}</dd>
            </>
          ) : null}
          <dt>{t("balance.detail.supply")}</dt>
          <dd className="ds-bal-detail__sum">{num(c.supply)}</dd>

          <dt className="ds-bal-detail__group">{t("balance.detail.balance")}</dt>
          <dt>{t("balance.detail.balance")}</dt>
          <dd className={c.balance < 0 ? "ds-lamp--moved-worse" : undefined}>{num(c.balance)}</dd>
          <dt>{t("balance.detail.casd")}</dt>
          <dd>
            {pendingQty !== undefined
              ? t("balance.detail.casdPending", { qty: fmt(pendingQty) })
              : c.casd === null || c.casd === undefined
                ? t("balance.detail.casdNone")
                : fmt(c.casd)}
          </dd>
          <dt>{c.short ? t("balance.detail.short") : t("balance.detail.covered")}</dt>
          <dd>{row.late_days > 0 ? t("balance.detail.lateDays", { days: row.late_days }) : ""}</dd>
          <dt>{t("balance.detail.shortageTotal")}</dt>
          <dd>{num(row.shortage_total)}</dd>

          {ptf !== null || exc !== null ? <dt className="ds-bal-detail__group">{t("balance.detail.planning")}</dt> : null}
          {ptf !== null ? (
            <>
              <dt>{t("balance.detail.ptf")}</dt>
              <dd>{ptf}</dd>
            </>
          ) : null}
          {exc !== null ? (
            <>
              <dt>
                <Tooltip title={t("balance.detail.exceptionsTip")}>
                  <span>{t("balance.detail.exceptions")}</span>
                </Tooltip>
              </dt>
              <dd className={exc.count > 0 ? "ds-lamp--moved-worse" : undefined}>
                {exc.count > 0 ? fmt(exc.count) : t("balance.detail.exceptionsNone")}
                {excKinds.length > 0 ? (
                  <span className="muted" style={{ marginLeft: 6, fontSize: 12 }}>
                    {excKinds.map(([k, n]) => `${kindLabel(k)} ${fmt(n)}`).join(" · ")}
                  </span>
                ) : null}
              </dd>
            </>
          ) : null}

          {alloc !== null || unmet !== null ? (
            <dt className="ds-bal-detail__group">
              <Tooltip title={t("balance.detail.allocationTip")}>
                <span>{t("balance.detail.allocation")}</span>
              </Tooltip>
            </dt>
          ) : null}
          {alloc?.requested !== null && alloc?.requested !== undefined ? (
            <>
              <dt>{t("balance.detail.requested")}</dt>
              <dd>{num(alloc.requested)}</dd>
            </>
          ) : null}
          {alloc?.allocated !== null && alloc?.allocated !== undefined ? (
            <>
              <dt>{t("balance.detail.allocated")}</dt>
              <dd>{num(alloc.allocated)}</dd>
            </>
          ) : null}
          {alloc?.short !== null && alloc?.short !== undefined ? (
            <>
              <dt>{t("balance.detail.allocShort")}</dt>
              <dd className={alloc.short > 0 ? "ds-lamp--moved-worse" : undefined}>{num(alloc.short)}</dd>
            </>
          ) : null}
          {unmet !== null ? (
            <>
              <dt>
                <Tooltip title={t("balance.detail.unmetTip")}>
                  <span>{t("balance.detail.unmet")}</span>
                </Tooltip>
              </dt>
              <dd className={unmet > 0 ? "ds-lamp--moved-worse" : undefined}>{num(unmet)}</dd>
            </>
          ) : null}

          {showMls ? (
            <>
              <dt className="ds-bal-detail__group">
                <Tooltip title={t("balance.detail.mlsTip")}>
                  <span>{t("balance.detail.mls")}</span>
                </Tooltip>
              </dt>
              {mls.length ? (
                <dd className="ds-bal-detail__list">
                  <ul>
                    {mls.slice(0, 10).map((a, i) => (
                      <li key={`${a.demand_ref ?? ""}#${i}`}>
                        {t("balance.detail.mlsLine", {
                          action: `${actionLabel(a.action)}${paramText(a.param)}`,
                          before: num(finiteNum(a.before_late)),
                          after: num(finiteNum(a.after_late)),
                        })}
                        {a.demand_ref ? <span className="muted"> · {String(a.demand_ref)}</span> : null}
                      </li>
                    ))}
                  </ul>
                </dd>
              ) : (
                <dd className="ds-bal-detail__list muted">{t("balance.detail.mlsNone")}</dd>
              )}
            </>
          ) : null}
        </dl>
      ) : null}
    </Drawer>
  );
}

// --------------------------------------------------------------- sheet

interface Props {
  /** the worksheet whose `balance` block configures the view */
  ws: Worksheet;
  sid: string;
  version: number;
  refreshKey?: string;
  /** dashboard tile: no toolbar, read-only, measure from the worksheet */
  compact?: boolean;
  /** opens the sheet editor with the toolbar's current (unsaved) config */
  onOpenSettings?: (cfg: BalanceConfig) => void;
  /** Enterprise Data: CASD editing is off and the branch hint is shown */
  isBase?: boolean;
  /** owner of the scenario when it is someone else's: CASD editing is off and the branch hint names them */
  lockedBy?: string;
  onBranch?: () => void;
  /** headline numbers for the page's KPI tiles */
  onStats?: (s: BalanceStats | null) => void;
  /** §64.1: when given, the detail drawer offers "Quote this node" (the Balance page owns the modal) */
  onQuote?: (node: string) => void;
}

export default function BalanceSheet({ ws, sid, version, refreshKey, compact = false, onOpenSettings, isBase = false, lockedBy = "", onBranch, onStats, onQuote }: Props) {
  const { t } = useTranslation("workbooks");
  const { message, modal } = AntApp.useApp();
  const { bump, refresh } = useScenario();
  const [cfg, setCfg] = useState<Required<BalanceConfig>>(() => normalizeBalance(ws.balance));
  const [qInput, setQInput] = useState(cfg.q);
  const [data, setData] = useState<BalanceOut | null>(null);
  const [status, setStatus] = useState<Status>({ kind: "ok" });
  const [loading, setLoading] = useState(false);
  const [retry, setRetry] = useState(0);
  const [pending, setPending] = useState<PendingCasd>({});
  const [publishing, setPublishing] = useState(false);
  const [detail, setDetail] = useState<{ node: string; month: string } | null>(null);
  const gridRef = useRef<AgGridReact<Rec>>(null);
  const pendingRef = useRef(pending);
  pendingRef.current = pending;
  // §60: every defined group (control table) + what the responses said about them
  const defined = useProductGroups(sid, !compact, version);
  /** node counts per group from the last unfiltered response, patched by filtered ones */
  const [counts, setCounts] = useState<Record<string, BalanceGroup>>({});
  /** profiles seen in responses (a filtered response only carries its own group) */
  const [seenProfiles, setSeenProfiles] = useState<Record<string, ProductGroupRow>>({});
  /** group whose horizon should become Months once its profile arrives */
  const horizonPendingRef = useRef<string | null>(null);

  // saved settings are the starting view
  useEffect(() => {
    const c = normalizeBalance(ws.balance);
    setCfg(c);
    setQInput(c.q);
  }, [ws]);

  useEffect(() => {
    if (qInput === cfg.q) return;
    const tm = setTimeout(() => setCfg((c) => ({ ...c, q: qInput })), 300);
    return () => clearTimeout(tm);
  }, [qInput, cfg.q]);

  // the measure is a view choice; everything else is a query
  const { level, months, from, q, only_short, measure, group, pgroup, idle } = cfg;
  /** bumped when the CASD placement is saved: the rows are read again */
  const [placeKey, setPlaceKey] = useState(0);
  useEffect(() => {
    const ac = new AbortController();
    setLoading(true);
    api
      .balance(sid, { level, months, from: from || undefined, q: q || undefined, only_short, group: group || undefined, pgroup: pgroup || undefined, idle: level === "PBOM" ? idle : undefined }, ac.signal)
      .then((o) => {
        setData(o);
        setStatus(o.rows.length ? { kind: "ok" } : { kind: "empty" });
        const gs = o.groups ?? [];
        setCounts((prev) => {
          const next: Record<string, BalanceGroup> = group ? { ...prev } : {};
          for (const g of gs) next[g.id] = g;
          return next;
        });
        if (o.profiles) setSeenProfiles((prev) => ({ ...prev, ...o.profiles }));
        // Months follows the group's horizon the first time its profile is known
        if (group && horizonPendingRef.current === group) {
          horizonPendingRef.current = null;
          const h = profileHorizon(o.profiles?.[group]);
          if (h) setCfg((c) => normalizeBalance({ ...c, months: h }));
        }
      })
      .catch((e: unknown) => {
        if (isAbort(e)) return;
        setData(null);
        setStatus({ kind: "error", message: errorText(e) });
      })
      .finally(() => {
        if (!ac.signal.aborted) setLoading(false);
      });
    return () => ac.abort();
  }, [sid, level, months, from, q, only_short, group, pgroup, idle, placeKey, version, refreshKey, retry]);

  // pending CASD edits belong to one scenario and one level
  useEffect(() => {
    setPending({});
  }, [sid, level]);

  const onRetry = useCallback(() => setRetry((n) => n + 1), []);
  const patch = useCallback((p: Partial<BalanceConfig>) => setCfg((c) => normalizeBalance({ ...c, ...p })), []);

  // §60: the group's profile — the response's copy first, then the control table's
  const profile: ProductGroupRow | undefined = group ? data?.profiles?.[group] ?? seenProfiles[group] ?? defined.profiles[group] : undefined;
  const groupOptions = useMemo(() => {
    const ids = orderGroupIds([...defined.ids, ...Object.keys(counts), ...(group ? [group] : [])]);
    return [
      { value: "", label: t("balance.groupAll") },
      ...ids.map((id) => {
        const c = counts[id];
        return { value: id, label: c ? t("balance.groupOption", { id, count: fmt(c.nodes) }) : id };
      }),
    ];
  }, [defined.ids, counts, group, t]);

  /** picking a group also moves Months to the group's horizon (now, or when its profile arrives) */
  const pickGroup = useCallback(
    (g: string) => {
      const h = g ? profileHorizon(seenProfiles[g] ?? defined.profiles[g]) : undefined;
      horizonPendingRef.current = g && !h ? g : null;
      patch(h ? { group: g, months: h } : { group: g });
    },
    [seenProfiles, defined.profiles, patch],
  );

  const rows = useMemo<Rec[]>(
    () =>
      measure === "both"
        ? (data?.rows ?? []).flatMap((r) => BALANCE_LINES.map((line) => ({ ...r, __id: `${r.node}|${line}`, __line: line })))
        : (data?.rows ?? []).map((r) => ({ ...r, __id: r.node })),
    [data, measure],
  );
  const nodeRows = useMemo<BalanceRow[]>(() => data?.rows ?? [], [data]);
  const monthKeys = useMemo(() => data?.months ?? [], [data]);
  const stats = useMemo(() => (data ? balanceStats(data.rows, data.months) : null), [data]);
  useEffect(() => {
    onStats?.(stats);
  }, [stats, onStats]);

  const canEdit = measure === "casd" && !compact && !isBase && !lockedBy;
  // §83: the planning groups of the rows on screen (the group that decides where CASD sits)
  const pgroupOptions = useMemo(
    () => [
      { value: "", label: t("balance.pgroupAll") },
      ...(data?.pgroups ?? []).filter((g) => g.id).map((g) => ({ value: g.id, label: t("balance.groupOption", { id: g.label, count: g.nodes }) })),
    ],
    [data, t],
  );
  const pendingCount = Object.keys(pending).length;

  useEffect(() => {
    gridRef.current?.api?.refreshCells({ force: true });
  }, [pending, measure]);

  const totalsRow = useMemo<Rec[]>(() => {
    if (!data || !nodeRows.length) return [];
    const blank = { group: "", part: "", site: "", type: "", tm6: "", stage: "", fe: false, shortage_total: stats?.shortageTotal ?? 0, late_days: 0 };
    if (measure === "both") {
      // §57.3: one pinned row per line, each month the sum of that line
      return BALANCE_LINES.map((line) => {
        const cells: Record<string, BalanceCell> = {};
        for (const m of monthKeys) {
          let sum = 0;
          for (const r of nodeRows) {
            const v = lineValue(r.cells[m], line);
            if (v !== null) sum += v;
          }
          cells[m] = { demand: sum, orders: 0, forecast: 0, supply: sum, onhand: 0, sr: 0, fe_supply: 0, wip: 0, planned: sum, balance: sum, casd: sum, short: false };
        }
        return { __id: `__total|${line}`, __line: line, node: t("balance.cols.total"), ...blank, cells };
      });
    }
    const cells: Record<string, BalanceCell> = {};
    for (const m of monthKeys) {
      let sum = 0;
      for (const r of nodeRows) {
        // §83: only a CASD point has a CASD to suggest; another item shows the ceiling it already carries, if any
        const v = measure === "casd" && !r.casd_at?.length ? r.cells[m]?.casd ?? null : measureValue(r.cells[m], measure, pending[pkey(r.node, m)]);
        if (v !== null) sum += v;
      }
      // the totals row reuses the cell shape: the chosen measure's sum lands in every field we might read
      cells[m] = { demand: sum, orders: 0, forecast: 0, supply: sum, onhand: 0, sr: 0, fe_supply: 0, wip: 0, planned: 0, balance: sum, casd: sum, short: false };
    }
    return [{ __id: "__total", node: t("balance.cols.total"), ...blank, cells }];
  }, [data, nodeRows, monthKeys, measure, pending, stats, t]);

  const columnDefs = useMemo<(ColDef<Rec> | ColGroupDef<Rec>)[]>(() => {
    const pinned: Partial<ColDef<Rec>> = { pinned: "left", lockPinned: true };
    const both = measure === "both";
    // §57.3: in "both" mode a node spans four lines; its identity prints on the first one only
    const once = (f: (p: ValueFormatterParams<Rec>) => string) => (p: ValueFormatterParams<Rec>) => (firstLine(p.data) ? f(p) : "");
    const onceRenderer = (component: unknown) => ({
      cellRendererSelector: (p: ICellRendererParams<Rec>) => (firstLine(p.data) ? { component } : { component: EmptyCell }),
    });
    const left: ColDef<Rec>[] = [
      {
        field: "node",
        headerName: t("balance.cols.node"),
        width: compact ? 170 : 200,
        tooltipField: "node",
        valueFormatter: once((p) => (p.value ? String(p.value) : "")),
        ...pinned,
      },
      ...(both
        ? [
            {
              colId: "line",
              headerName: t("balance.cols.line"),
              width: compact ? 70 : 84,
              valueGetter: (p: ValueGetterParams<Rec>) => (p.data?.__line ? balanceLineLabel(p.data.__line) : ""),
              cellClassRules: { "ds-bal-line--balance": (p: CellClassParams<Rec>) => p.data?.__line === "balance", "ds-bal-line--planned": (p: CellClassParams<Rec>) => p.data?.__line === "planned" },
              ...pinned,
            } as ColDef<Rec>,
          ]
        : []),
      {
        colId: "group",
        headerName: t("balance.cols.group"),
        width: compact ? 96 : 110,
        // §83: the planning group (the one CASD placement is decided for)
        valueGetter: (p: ValueGetterParams<Rec>) => p.data?.pgroup_label ?? p.data?.group ?? "",
        valueFormatter: once((p) => (p.node?.rowPinned ? "" : p.value ? String(p.value) : "—")),
        ...pinned,
      },
      ...(compact
        ? []
        : [
            { field: "part", headerName: t("balance.cols.part"), width: 130, valueFormatter: once((p) => (p.value ? String(p.value) : "")), ...pinned } as ColDef<Rec>,
            { field: "site", headerName: t("balance.cols.site"), width: 80, valueFormatter: once((p) => (p.value ? String(p.value) : "")), ...pinned } as ColDef<Rec>,
          ]),
      { field: "stage", headerName: t("balance.cols.stage"), width: compact ? 80 : 96, ...onceRenderer(StageCell), ...pinned },
      {
        field: "shortage_total",
        headerName: t("balance.cols.shortage"),
        width: 100,
        type: "numericColumn",
        cellClass: "ds-cell-num",
        headerClass: "ds-head-num",
        valueFormatter: once((p) => fmtNum(p.value)),
        cellClassRules: { "ds-cell-neg": (p: CellClassParams<Rec>) => firstLine(p.data) && typeof p.value === "number" && p.value > 0 },
        ...pinned,
      },
      { field: "late_days", headerName: t("balance.cols.late"), width: 84, ...onceRenderer(LateCell), ...pinned },
    ];

    const monthCols: ColDef<Rec>[] = monthKeys.map((m) => ({
      colId: `m_${m}`,
      headerName: m,
      headerTooltip: t("balance.monthTip"),
      width: measure === "casd" ? 110 : 96,
      minWidth: 80,
      type: "numericColumn",
      cellDataType: false,
      sortable: false,
      // §83: CASD is typed where the group placed it, nowhere else
      editable: (p: EditableCallbackParams<Rec>) => canEdit && !!rows.length && !p.node?.rowPinned && !!p.data?.casd_at?.length,
      cellEditor: "agNumberCellEditor",
      cellEditorParams: { min: 0, precision: 0 },
      valueGetter: (p: ValueGetterParams<Rec>) => {
        if (!p.data) return null;
        if (p.data.__line) return lineValue(p.data.cells[m], p.data.__line);
        if (p.node?.rowPinned) return p.data.cells[m]?.balance ?? null;
        if (measure === "casd" && !p.data.casd_at?.length) return p.data.cells[m]?.casd ?? null;
        return measureValue(p.data.cells[m], measure, pendingRef.current[pkey(p.data.node, m)]);
      },
      valueSetter: (p: ValueSetterParams<Rec>) => {
        // CASD edits never touch the row object; they go to the pending map
        if (!p.data || p.node?.rowPinned) return false;
        const cell = p.data.cells[m];
        const n = p.newValue === null || p.newValue === undefined || p.newValue === "" ? null : Number(p.newValue);
        const k = pkey(p.data.node, m);
        setPending((prev) => {
          const next = { ...prev };
          if (n === null || !Number.isFinite(n) || (cell && cell.casd !== null && cell.casd === n)) delete next[k];
          else next[k] = n;
          return next;
        });
        return true;
      },
      valueFormatter: (p) => (p.value === null || p.value === undefined ? "–" : fmtNum(p.value)),
      cellClassRules: {
        "ds-cell-num": () => true,
        "ds-bal-short": (p: CellClassParams<Rec>) =>
          !p.node?.rowPinned && !!p.data?.cells[m] && p.data.cells[m].balance < 0 && (!p.data.__line || p.data.__line === "balance"),
        "ds-cell-neg": (p: CellClassParams<Rec>) => (measure === "balance" || p.data?.__line === "balance") && typeof p.value === "number" && p.value < 0,
        "ds-bal-line--balance": (p: CellClassParams<Rec>) => p.data?.__line === "balance",
        "ds-bal-line--planned": (p: CellClassParams<Rec>) => p.data?.__line === "planned",
        "ds-cell-pending": (p: CellClassParams<Rec>) => measure === "casd" && !!p.data && pkey(p.data.node, m) in pendingRef.current,
        "ds-cell-suggest": (p: CellClassParams<Rec>) =>
          measure === "casd" && !p.node?.rowPinned && !!p.data && !!p.data.casd_at?.length && casdValue(p.data.cells[m], pendingRef.current[pkey(p.data.node, m)]).suggested,
      },
    }));

    return [
      { headerName: "", children: left, marryChildren: true },
      { headerName: `${balanceMeasureLabel(measure)} · ${levelLabel(level)}`, children: monthCols, marryChildren: true },
    ];
  }, [monthKeys, measure, level, compact, canEdit, rows.length, t]);

  const defaultColDef = useMemo<ColDef<Rec>>(() => ({ resizable: true, sortable: false, suppressHeaderMenuButton: true }), []);

  const onCellClicked = useCallback(
    (e: CellClickedEvent<Rec>) => {
      const id = e.column.getColId();
      if (!id.startsWith("m_") || !e.data || e.node.rowPinned) return;
      if (canEdit) return; // editing mode: double-click edits, single click must not open the drawer
      setDetail({ node: e.data.node, month: id.slice(2) });
    },
    [canEdit],
  );

  const publish = async () => {
    const list = Object.entries(pending).map(([k, qty]) => {
      const i = k.lastIndexOf("|");
      return { node: k.slice(0, i), month: k.slice(i + 1), qty };
    });
    if (!list.length) return;
    setPublishing(true);
    try {
      const out = await api.balanceCasd(sid, list);
      setPending({});
      message.success(t("balance.published", { count: out.written }));
      bump();
      void refresh();
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setPublishing(false);
    }
  };

  const discard = () =>
    modal.confirm({
      title: t("balance.discardTitle", { count: pendingCount }),
      okText: t("balance.discardOk"),
      okButtonProps: { danger: true },
      cancelText: t("balance.cancel"),
      onOk: () => setPending({}),
    });

  const detailRow = detail ? rows.find((r) => r.node === detail.node) ?? null : null;

  return (
    <div className="ds-sheet ds-bal">
      {compact ? null : (
        <div className="ds-sheet__bar">
          <span className="ds-sheet__name">{ws.name}</span>
          {onOpenSettings ? (
            <Button size="small" icon={<SettingOutlined />} onClick={() => onOpenSettings({ ...cfg, q: qInput })}>
              {t("balance.settings")}
            </Button>
          ) : null}
          <span className="ds-sheet__sep">|</span>
          <span className="muted">{t("balance.level")}</span>
          <Segmented size="small" value={level} onChange={(v) => patch({ level: v as BalanceLevel })} options={BALANCE_LEVELS.map((l) => ({ value: l, label: levelLabel(l) }))} />
          <CasdPlacementButton sid={sid} onSaved={() => setPlaceKey((n) => n + 1)} />
          {pgroupOptions.length > 1 ? (
            <>
              <span className="muted">{t("balance.pgroup")}</span>
              <Select
                size="small"
                value={pgroup}
                options={pgroupOptions}
                onChange={(v) => patch({ pgroup: v ?? "" })}
                showSearch
                optionFilterProp="label"
                popupMatchSelectWidth={false}
                style={{ minWidth: 130 }}
              />
            </>
          ) : null}
          <span className="muted">{t("balance.group")}</span>
          <Select
            size="small"
            value={group}
            options={groupOptions}
            onChange={(v) => pickGroup(v ?? "")}
            showSearch
            optionFilterProp="label"
            popupMatchSelectWidth={false}
            style={{ minWidth: 130 }}
          />
          <span className="muted">{t("balance.months")}</span>
          <InputNumber size="small" min={BALANCE_MONTHS.min} max={BALANCE_MONTHS.max} value={months} onChange={(v) => patch({ months: v ?? BALANCE_MONTHS.def })} style={{ width: 64 }} />
          <span className="muted">{t("balance.from")}</span>
          <DatePicker
            size="small"
            picker="month"
            allowClear
            placeholder={t("balance.fromPlaceholder")}
            value={from ? dayjs(from, "YYYY-MM") : null}
            onChange={(v) => patch({ from: v ? v.format("YYYY-MM") : "" })}
            style={{ width: 120 }}
          />
          <span className="muted">{t("balance.onlyShort")}</span>
          <Switch size="small" checked={only_short} onChange={(v) => patch({ only_short: v })} />
          <Input
            size="small"
            allowClear
            prefix={<SearchOutlined style={{ color: "var(--ds-muted)" }} />}
            placeholder={t("balance.search")}
            value={qInput}
            onChange={(e) => setQInput(e.target.value)}
            onPressEnter={() => patch({ q: qInput })}
            style={{ width: 170 }}
          />
          <span className="ds-sheet__sep">|</span>
          <span className="muted">{t("balance.measure")}</span>
          <Segmented
            size="small"
            value={measure}
            onChange={(v) => patch({ measure: v as BalanceMeasure })}
            options={BALANCE_MEASURES.map((m) => ({ value: m, label: balanceMeasureLabel(m) }))}
          />
          <span className="ds-toolbar__spacer" />
          {pendingCount > 0 ? (
            <>
              <Button size="small" onClick={discard} disabled={publishing}>
                {t("balance.discard")}
              </Button>
              <Tooltip title={t("balance.publishTip")}>
                <Button size="small" type="primary" onClick={publish} loading={publishing}>
                  {t("balance.publish", { count: pendingCount })}
                </Button>
              </Tooltip>
            </>
          ) : null}
        </div>
      )}

      {!compact && group ? <ProfileLine group={group} profile={profile} /> : null}

      {!compact && level === "CASD" && data?.placement && !data.placement.configured ? (
        <Alert
          className="ds-sheet__alert"
          type="warning"
          showIcon
          message={t("balance.noPlacement")}
          action={
            <Button size="small" onClick={() => patch({ level: "PBOM" })}>
              {t("balance.showAll")}
            </Button>
          }
        />
      ) : null}

      {!compact && measure === "casd" ? (
        isBase || lockedBy ? (
          <Alert
            className="ds-sheet__alert"
            type="info"
            showIcon
            message={isBase ? t("balance.baseAlert") : t("balance.lockedAlert", { owner: lockedBy })}
            action={
              onBranch ? (
                <Button size="small" onClick={onBranch}>
                  {t("balance.branch")}
                </Button>
              ) : undefined
            }
          />
        ) : (
          <Alert className="ds-sheet__alert" type="info" showIcon message={`${t("balance.editHint")} · ${t("balance.suggestHint")}`} />
        )
      ) : null}

      <div className={`ds-sheet__grid${compact ? " ds-sheet__grid--compact" : ""}`} data-ui="">
        <AgGridReact<Rec>
          ref={gridRef}
          theme={agTheme}
          suppressFieldDotNotation
          rowData={rows}
          pinnedBottomRowData={totalsRow}
          columnDefs={columnDefs}
          defaultColDef={defaultColDef}
          getRowId={(p) => p.data.__id}
          rowClassRules={{ "ds-bal-row--last": (p) => p.data?.__line === "balance" }}
          rowHeight={compact ? 26 : 30}
          headerHeight={compact ? 26 : 32}
          groupHeaderHeight={compact ? 22 : 28}
          onCellClicked={onCellClicked}
          loading={loading}
          noRowsOverlayComponent={Overlay}
          noRowsOverlayComponentParams={{ status, onRetry } satisfies OverlayParams}
          stopEditingWhenCellsLoseFocus
          animateRows={false}
          enableCellTextSelection
          tooltipShowDelay={400}
        />
      </div>

      {compact ? null : (
        <div className="ds-sheet__foot">
          <span className="muted">{t("balance.nodes", { count: fmt(stats?.nodes ?? 0) })}</span>
          {level === "PBOM" && (idle || (data?.idle_hidden ?? 0) > 0) ? (
            <Button type="link" size="small" onClick={() => patch({ idle: !idle })}>
              {idle ? t("balance.idleHide") : t("balance.idleShow", { count: fmt(data?.idle_hidden ?? 0) })}
            </Button>
          ) : null}
          <span className="ds-toolbar__spacer" />
          {stats ? (
            <span className="ds-bal-chips">
              <span className={`ds-bal-chip${stats.shortNodes ? " ds-bal-chip--bad" : " ds-bal-chip--good"}`}>
                {t("balance.kpi.shortNodes")} <b>{fmt(stats.shortNodes)}</b>
              </span>
              <span className={`ds-bal-chip${stats.shortageTotal > 0 ? " ds-bal-chip--bad" : ""}`}>
                {t("balance.kpi.shortageTotal")} <b>{fmt(stats.shortageTotal)}</b>
              </span>
              <span className={`ds-bal-chip${stats.coverage !== null && stats.coverage < 100 ? " ds-bal-chip--bad" : stats.coverage !== null ? " ds-bal-chip--good" : ""}`}>
                {t("balance.kpi.coverage")} <b>{stats.coverage === null ? "–" : `${fmt(Math.round(stats.coverage))}%`}</b>
              </span>
            </span>
          ) : null}
        </div>
      )}

      <DetailDrawer
        open={!!detail}
        sid={sid}
        row={detailRow}
        month={detail?.month ?? ""}
        pendingQty={detail ? pending[pkey(detail.node, detail.month)] : undefined}
        onClose={() => setDetail(null)}
        onQuote={compact ? undefined : onQuote}
      />
    </div>
  );
}
