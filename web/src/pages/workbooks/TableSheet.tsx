/* A table worksheet: one registry table (plus its joins, CONTRACTS.md §42/§49)
 * in an AG-Grid, paged and sorted by the server through /api/worksheet/run.
 * Columns are grouped by the run's column_groups (base table first, then one
 * tinted group per join). In a what-if scenario the base table's input
 * columns are editable (`editable_columns`); an edit never hits the API by
 * itself — it goes into the workbook's pending map and is applied by
 * "Simulate" (SimulateBar).
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { AgGridReact, type CustomNoRowsOverlayProps } from "ag-grid-react";
import type {
  CellClassParams,
  CellValueChangedEvent,
  ColDef,
  ColGroupDef,
  SortChangedEvent,
  ValueFormatterParams,
} from "ag-grid-community";
import { Alert, Button, Input, Select, Tooltip } from "antd";
import { SearchOutlined, SettingOutlined } from "@ant-design/icons";
import { api, errorText, isAbort, type Join, type JoinMode, type JoinType, type TableMeta, type Worksheet, type WsRunOut } from "../../api";
import { agTheme } from "../../app/theme";
import { pickLabel } from "../../i18n";
import { EmptyState, fmt, fmtNum, StatusBadge } from "../../components";
import { pendingKey, type PendingChange, type PendingMap } from "./SimulateBar";
import { tableLabel, tw } from "./useWorkbooks";
import "./workbooks.css";

// ------------------------------------------------------------- helpers

export type Rec = Record<string, unknown> & { __id: string; __key: string };

const PAGE_SIZES = [50, 100, 200, 500, 1000];
const MAX_LIMIT = 1000; // worksheet.limit is 1..1000 (§42)
const noopComparator = () => 0; // sorting is done by the endpoint, never in the browser

export const joinModeLabel = (m: JoinMode | string): string => tw(`table.joinModes.${m}`, { defaultValue: m });
export const joinTypeLabel = (ty: JoinType | string): string => tw(`table.joinTypes.${ty}`, { defaultValue: ty });

export function clampLimit(n: number | undefined, fallback = 200): number {
  if (!n || !Number.isFinite(n)) return fallback;
  return Math.max(PAGE_SIZES[0], Math.min(MAX_LIMIT, Math.round(n)));
}

/** Brought-in column name prefix of a join (§42 default "<table>."). */
export const joinPrefix = (j: Join): string => (j.prefix === undefined || j.prefix === null ? `${j.table}.` : j.prefix);

/** Columns whose every non-empty value on the page is a number. */
export function inferNumeric(columns: string[], rows: unknown[][]): Set<string> {
  const out = new Set<string>();
  columns.forEach((c, i) => {
    let seen = false;
    let ok = true;
    for (const r of rows) {
      const v = r[i];
      if (v === null || v === undefined || v === "") continue;
      seen = true;
      if (typeof v !== "number") {
        ok = false;
        break;
      }
    }
    if (seen && ok) out.add(c);
  });
  return out;
}

/** 2-D rows → keyed records; __id is unique per page, __key is the server key. */
export function toRecords(columns: string[], rows: unknown[][], keyCol: string, offset: number): Rec[] {
  const ki = columns.indexOf(keyCol);
  return rows.map((r, n) => {
    const key = ki >= 0 ? String(r[ki] ?? "") : String(offset + n);
    const o: Rec = { __id: `${offset + n}:${key}`, __key: key };
    columns.forEach((c, i) => {
      o[c] = r[i];
    });
    return o;
  });
}

/** Columns that came from a join: by the run's column_groups, else by prefix. */
export function joinedColumns(out: WsRunOut | null, joins: Join[]): Set<string> {
  const s = new Set<string>();
  if (out?.column_groups?.length) {
    out.column_groups.slice(1).forEach((g) => g.columns.forEach((c) => s.add(c)));
    return s;
  }
  (out?.columns ?? []).forEach((c) => {
    if (joins.some((j) => c.startsWith(joinPrefix(j)))) s.add(c);
  });
  return s;
}

function same(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  const an = a === null || a === undefined || a === "";
  const bn = b === null || b === undefined || b === "";
  if (an || bn) return an && bn;
  if (typeof a === "number" || typeof b === "number") return Number(a) === Number(b);
  return String(a) === String(b);
}

// ------------------------------------------------------------- overlay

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
        <h4>{t("table.loadFailed")}</h4>
        <p>{p.status.message}</p>
        <Button size="small" onClick={p.onRetry}>
          {t("table.retry")}
        </Button>
      </div>
    );
  }
  if (p.status.kind === "empty") {
    return (
      <div className="ds-sheet__overlay">
        <h4>{t("table.emptyTitle")}</h4>
        <p>{t("table.emptyText")}</p>
      </div>
    );
  }
  return null;
}

// ---------------------------------------------------------------- sheet

interface Props {
  ws: Worksheet;
  sid: string;
  isBase: boolean;
  /** bumps after a simulation / commit so the page refetches */
  version: number;
  /** registry meta of the base table (layer badge, base-data alert, key fallback) */
  meta?: TableMeta;
  pending: PendingMap;
  onPending: (key: string, change: PendingChange | null) => void;
  /** absent when the user cannot change this workbook's sheets */
  onOpenSettings?: () => void;
  onBranch: () => void;
  /** owner of the scenario when it is someone else's: the grid is read-only and offers a branch instead */
  lockedBy?: string;
  /** force a read-only grid even where the backend would allow edits (a viewer over an editable table) */
  readOnly?: boolean;
  /** per-column extra AG-Grid cellClassRules, merged with the pending-cell rule: { column: { className: predicate } } */
  extraCellClassRules?: Record<string, Record<string, (p: CellClassParams<Rec>) => boolean>>;
  /** computed columns appended after the table's own (e.g. a derived percentage) */
  extraColumns?: ColDef<Rec>[];
}

export default function TableSheet({
  ws,
  sid,
  isBase,
  version,
  meta,
  pending,
  onPending,
  onOpenSettings,
  onBranch,
  lockedBy = "",
  readOnly = false,
  extraCellClassRules,
  extraColumns,
}: Props) {
  const { t } = useTranslation("workbooks");
  const source = ws.source ?? "";
  const [out, setOut] = useState<WsRunOut | null>(null);
  const [status, setStatus] = useState<Status>({ kind: "ok" });
  const [loading, setLoading] = useState(false);
  const [qInput, setQInput] = useState(ws.filter?.q ?? "");
  const [q, setQ] = useState(ws.filter?.q ?? "");
  const [sort, setSort] = useState<{ col: string; desc: boolean }>({ col: ws.sort?.col ?? "", desc: !!ws.sort?.desc });
  const [offset, setOffset] = useState(0);
  const [limit, setLimit] = useState(clampLimit(ws.limit));
  const [retry, setRetry] = useState(0);
  const gridRef = useRef<AgGridReact<Rec>>(null);
  const pendingRef = useRef(pending);
  pendingRef.current = pending;

  // the worksheet's saved settings are the starting view
  useEffect(() => {
    setQInput(ws.filter?.q ?? "");
    setQ(ws.filter?.q ?? "");
    setSort({ col: ws.sort?.col ?? "", desc: !!ws.sort?.desc });
    setLimit(clampLimit(ws.limit));
  }, [ws]);

  useEffect(() => {
    if (qInput === q) return;
    const tm = setTimeout(() => setQ(qInput), 300);
    return () => clearTimeout(tm);
  }, [qInput, q]);

  useEffect(() => {
    setOffset(0);
  }, [sid, source, q, sort, limit]);

  // The key column identifies a row for editing, so it is always requested
  // even when the sheet's column subset leaves it out (it stays hidden).
  const keyCol = out?.key ?? meta?.key ?? "";
  const reqColumns = useMemo(() => {
    const cols = ws.columns ?? [];
    if (!cols.length) return cols;
    return keyCol && !cols.includes(keyCol) ? [...cols, keyCol] : cols;
  }, [ws.columns, keyCol]);

  useEffect(() => {
    if (!source) return;
    const ac = new AbortController();
    setLoading(true);
    const run: Worksheet = {
      ...ws,
      columns: reqColumns,
      filter: { ...(ws.filter ?? {}), q },
      sort: sort.col ? { col: sort.col, desc: sort.desc } : {},
      limit,
    };
    api
      .runWorksheet(sid, run, ac.signal, offset)
      .then((o) => {
        setOut(o);
        setStatus(o.rows.length ? { kind: "ok" } : { kind: "empty" });
      })
      .catch((e: unknown) => {
        if (isAbort(e)) return;
        setOut(null);
        setStatus({ kind: "error", message: errorText(e) });
      })
      .finally(() => {
        if (!ac.signal.aborted) setLoading(false);
      });
    return () => ac.abort();
  }, [ws, source, sid, offset, limit, q, sort, reqColumns, version, retry]);

  const onRetry = useCallback(() => setRetry((n) => n + 1), []);

  const pageOffset = out?.offset ?? offset;
  const records = useMemo(() => (out ? toRecords(out.columns, out.rows, keyCol || "id", pageOffset) : []), [out, keyCol, pageOffset]);
  const serverMap = useMemo(() => new Map(records.map((r) => [r.__id, r])), [records]);
  const numeric = useMemo(() => (out ? inferNumeric(out.columns, out.rows) : new Set<string>()), [out]);
  const visible = useMemo(() => {
    const all = out?.columns ?? [];
    const want = ws.columns?.length ? ws.columns.filter((c) => all.includes(c)) : all;
    return want.length ? want : all;
  }, [out, ws.columns]);
  const editableCols = useMemo(() => new Set(isBase || readOnly || lockedBy ? [] : out?.editable_columns ?? []), [out, isBase, readOnly, lockedBy]);
  const canEdit = editableCols.size > 0;
  const joins = useMemo(() => ws.joins ?? [], [ws.joins]);
  const joined = useMemo(() => joinedColumns(out, joins), [out, joins]);
  const expandMode = useMemo(() => (out?.joins ?? joins).some((j) => j.mode === "expand"), [out, joins]);

  // what the grid shows = the server page with this table's pending edits laid
  // over it. Always hand the grid copies: AG-Grid writes an edit into the row
  // object before it fires cellValueChanged, and `records` must stay the
  // untouched server values that an edit is compared against.
  const rowData = useMemo(() => {
    const mine = Object.values(pending).filter((p) => p.table === source);
    const byKey = new Map<string, PendingChange[]>();
    mine.forEach((p) => {
      const l = byKey.get(p.key) ?? [];
      l.push(p);
      byKey.set(p.key, l);
    });
    return records.map((r) => {
      const r2: Rec = { ...r };
      byKey.get(r.__key)?.forEach((p) => {
        r2[p.col] = p.after;
      });
      return r2;
    });
  }, [records, pending, source]);
  const pendingHere = useMemo(() => Object.values(pending).filter((p) => p.table === source).length, [pending, source]);

  useEffect(() => {
    gridRef.current?.api?.refreshCells({ force: true });
  }, [pending]);

  const columnDefs = useMemo<(ColDef<Rec> | ColGroupDef<Rec>)[]>(() => {
    const groupOf = (c: string) => out?.column_groups?.find((g) => g.columns.includes(c));
    const colDef = (c: string): ColDef<Rec> => {
      const isNum = numeric.has(c);
      const isJoined = joined.has(c);
      const g = isJoined ? groupOf(c) : undefined;
      return {
        colId: c,
        field: c,
        headerName: c,
        headerTooltip: isJoined ? t("table.fromJoin", { label: pickLabel(g?.label) || g?.name || "" }) : undefined,
        sortable: true,
        comparator: noopComparator,
        initialSort: ws.sort?.col === c ? (ws.sort.desc ? "desc" : "asc") : undefined,
        cellDataType: false,
        width: isNum ? 110 : c === keyCol ? 150 : 140,
        editable: canEdit && !isJoined && c !== keyCol && editableCols.has(c),
        type: isNum ? "numericColumn" : undefined,
        cellClass: [isNum ? "ds-cell-num" : "", isJoined ? "ds-cell-joined" : ""].filter(Boolean).join(" ") || undefined,
        headerClass: [isNum ? "ds-head-num" : "", isJoined ? "ds-head-joined" : ""].filter(Boolean).join(" ") || undefined,
        cellClassRules: {
          "ds-cell-pending": (p: CellClassParams<Rec>) => !!p.data && pendingKey(source, p.data.__key, c) in pendingRef.current,
          ...(extraCellClassRules?.[c] ?? {}),
        },
        valueFormatter: isNum ? (p: ValueFormatterParams<Rec>) => fmtNum(p.value) : undefined,
        cellEditor: isNum ? "agNumberCellEditor" : "agTextCellEditor",
      };
    };

    const withExtra = (defs: (ColDef<Rec> | ColGroupDef<Rec>)[]) => (extraColumns?.length ? [...defs, ...extraColumns] : defs);
    const groups = out?.column_groups;
    if (!groups?.length) return withExtra(visible.map(colDef));

    // header groups: base table first, then each join (tinted); columns inside
    // a group keep the sheet's own column order. When the sheet shows every
    // column of a wide base table, the joined group would land off-screen to
    // the right — the very thing that made a user conclude the join "did
    // nothing". So with joins and no explicit column pick, the base group is
    // split: its identifying columns stay first (pinned), the joined groups
    // follow immediately, and the remaining base columns come last.
    const placed = new Set<string>();
    const defs: ColGroupDef<Rec>[] = [];
    const hasJoins = groups.length > 1;
    const explicitPick = !!ws.columns?.length;
    const IDENTITY = new Set([keyCol, "Name", "PartName", "Site", "AssemblyName", "ComponentName", "Id"]);
    groups.forEach((g, gi) => {
      let cols = visible.filter((c) => g.columns.includes(c));
      if (gi === 0 && hasJoins && !explicitPick) cols = cols.filter((c) => IDENTITY.has(c));
      cols.forEach((c) => placed.add(c));
      if (!cols.length) return;
      const pin = gi === 0 && hasJoins && !explicitPick;
      const label = pickLabel(g.label) || g.name;
      defs.push({
        groupId: `g${gi}`,
        headerName: label,
        headerClass: gi > 0 ? "ds-head-joined-group" : undefined,
        headerTooltip: gi > 0 ? t("table.joinedGroupTip", { name: g.name }) : t("table.baseGroupTip", { name: g.name }),
        marryChildren: true,
        children: cols.map((c) => (pin ? { ...colDef(c), pinned: "left" as const } : colDef(c))),
      });
    });
    const rest = visible.filter((c) => !placed.has(c));
    if (rest.length) {
      if (hasJoins && !explicitPick && defs.length) {
        defs.push({
          groupId: "g_rest",
          headerName: t("table.restGroup", { label: pickLabel(groups[0].label) || groups[0].name }),
          headerTooltip: t("table.restGroupTip", { name: groups[0].name }),
          marryChildren: true,
          children: rest.map(colDef),
        });
      } else if (defs.length) (defs[0].children as ColDef<Rec>[]).push(...rest.map(colDef));
      else return withExtra(rest.map(colDef));
    }
    return withExtra(defs);
  }, [visible, numeric, joined, out?.column_groups, keyCol, canEdit, editableCols, source, ws.sort, ws.columns, t, extraColumns, extraCellClassRules]);

  const defaultColDef = useMemo<ColDef<Rec>>(() => ({ resizable: true, suppressHeaderMenuButton: true, minWidth: 70 }), []);

  const onSortChanged = useCallback((e: SortChangedEvent<Rec>) => {
    const st = e.api.getColumnState().find((c) => c.sort);
    setSort(st ? { col: st.colId, desc: st.sort === "desc" } : { col: "", desc: false });
  }, []);

  const onCellValueChanged = useCallback(
    (e: CellValueChangedEvent<Rec>) => {
      const col = e.colDef.field;
      if (!col || !e.data) return;
      const server = serverMap.get(e.data.__id);
      const before = server ? server[col] : e.oldValue;
      let after: unknown = e.newValue;
      if (typeof after === "string") {
        const s = after.trim();
        after = numeric.has(col) && s !== "" && Number.isFinite(Number(s)) ? Number(s) : s;
      }
      const k = pendingKey(source, e.data.__key, col);
      onPending(k, same(before, after) ? null : { table: source, key: e.data.__key, col, before, after });
    },
    [serverMap, numeric, source, onPending],
  );

  if (!source) {
    return (
      <div className="ds-sheet">
        <EmptyState
          title={t("table.noSourceTitle")}
          text={t("table.noSourceText")}
          action={onOpenSettings ? <Button onClick={onOpenSettings}>{t("table.settings")}</Button> : undefined}
        />
      </div>
    );
  }

  const rows = rowData.length;
  const total = out?.total ?? 0;
  const from = rows ? pageOffset + 1 : 0;
  const to = pageOffset + rows;
  const baseLabel = pickLabel(out?.column_groups?.[0]?.label) || tableLabel(meta) || source;
  // §63 / §64 decision tables sit in the input layer but are engine output: never editable
  const layerTip = meta
    ? meta.engine_output
      ? t("table.layerTip.engine")
      : meta.layer === "input"
        ? canEdit
          ? t("table.layerTip.inputEditable")
          : t("table.layerTip.inputBranch")
        : meta.layer === "control"
          ? t("table.layerTip.control")
          : meta.layer === "derived"
            ? t("table.layerTip.derived")
            : t("table.layerTip.calculated")
    : "";

  return (
    <div className="ds-sheet">
      <div className="ds-sheet__bar">
        <span className="ds-sheet__name">{ws.name}</span>
        {meta ? (
          <Tooltip title={layerTip}>
            <span>
              <StatusBadge kind={meta.layer} />
            </span>
          </Tooltip>
        ) : null}
        <span className="muted">{baseLabel}</span>
        {(out?.joins ?? []).map((js, i) => {
          const all = js.matched + js.unmatched;
          const label = pickLabel(out?.column_groups?.[i + 1]?.label) || js.table;
          const pct = all ? Math.round((js.matched / all) * 100) : 0;
          const mode = joinModeLabel(js.mode);
          return (
            <Tooltip
              key={`${js.table}-${i}`}
              title={t("table.joinTip", {
                type: joinTypeLabel(js.type),
                mode,
                matched: fmt(js.matched),
                total: fmt(all),
                pct,
                out: fmt(js.rows_out),
              })}
            >
              <span className={`ds-join-stat${js.unmatched && js.type !== "inner" ? " ds-join-stat--warn" : ""}`}>
                {t("table.joinStat", { label, mode, matched: fmt(js.matched), total: fmt(all) })}
              </span>
            </Tooltip>
          );
        })}
        {!out?.joins?.length && joins.length ? <span className="muted">+ {joins.map((j) => j.table).join(", ")}</span> : null}
        {onOpenSettings ? (
          <Button size="small" icon={<SettingOutlined />} onClick={onOpenSettings}>
            {t("table.settings")}
          </Button>
        ) : null}
        <Input
          size="small"
          allowClear
          prefix={<SearchOutlined style={{ color: "var(--ds-muted)" }} />}
          placeholder={t("table.quickSearch")}
          value={qInput}
          onChange={(e) => setQInput(e.target.value)}
          onPressEnter={() => setQ(qInput)}
          style={{ width: 200 }}
        />
        <span className="ds-toolbar__spacer" />
        {expandMode ? (
          <Tooltip title={t("table.expandTip")}>
            <span className="ds-join-stat ds-join-stat--warn">{t("table.expandReadOnly")}</span>
          </Tooltip>
        ) : canEdit ? (
          <span className="muted">
            {t("table.editHint")}
            {joined.size ? t("table.joinedReadOnly") : ""}
          </span>
        ) : null}
        <span className="muted">{t("table.rows", { count: fmt(total) })}</span>
      </div>
      {(isBase || lockedBy) && meta?.whatif && !meta?.engine_output && !readOnly ? (
        <Alert
          className="ds-sheet__alert"
          type="info"
          showIcon
          message={isBase ? t("table.baseAlert") : t("table.lockedAlert", { owner: lockedBy })}
          action={
            <Button size="small" onClick={onBranch}>
              {t("table.branch")}
            </Button>
          }
        />
      ) : null}
      <div className="ds-sheet__grid" data-ui="">
        <AgGridReact<Rec>
          ref={gridRef}
          theme={agTheme}
          // joined columns are named "Table.Column"; without this AG-Grid
          // reads a field with a dot as a nested path and every cell is blank
          suppressFieldDotNotation
          rowData={rowData}
          columnDefs={columnDefs}
          defaultColDef={defaultColDef}
          getRowId={(p) => p.data.__id}
          onSortChanged={onSortChanged}
          onCellValueChanged={onCellValueChanged}
          loading={loading}
          noRowsOverlayComponent={Overlay}
          noRowsOverlayComponentParams={{ status, onRetry } satisfies OverlayParams}
          stopEditingWhenCellsLoseFocus
          animateRows={false}
          enableCellTextSelection
          tooltipShowDelay={400}
        />
      </div>
      <div className="ds-sheet__foot">
        <span>{t("table.pageRange", { from: fmt(from), to: fmt(to), total: fmt(total) })}</span>
        <Button size="small" disabled={pageOffset === 0 || loading} onClick={() => setOffset(Math.max(0, pageOffset - limit))}>
          {t("table.prev")}
        </Button>
        <Button size="small" disabled={to >= total || loading} onClick={() => setOffset(pageOffset + limit)}>
          {t("table.next")}
        </Button>
        <Select
          size="small"
          value={limit}
          onChange={setLimit}
          options={PAGE_SIZES.map((n) => ({ value: n, label: t("table.perPage", { n }) }))}
          style={{ width: 120 }}
        />
        <span className="ds-toolbar__spacer" />
        {pendingHere > 0 ? <StatusBadge kind="pending" label={t("table.pendingHere", { count: pendingHere })} /> : null}
      </div>
    </div>
  );
}
