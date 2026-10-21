/* The time-phased worksheet: Kinaxis' "Summary (By Part)" as an AG-Grid.
 * Rows are part×site nodes, columns are time buckets, cells are one measure
 * (CONTRACTS.md §31) — or {a, b, d} against the base scenario in compare mode
 * (§32). Paging and sorting are server-side; the grid holds one page.
 *
 * The bar edits a local copy of worksheet.pivot; "Settings" opens the editor
 * with that copy so it can be saved back.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { AgGridReact, type CustomCellRendererProps, type CustomNoRowsOverlayProps } from "ag-grid-react";
import type {
  CellClassParams,
  ColDef,
  ColGroupDef,
  ITooltipParams,
  SortChangedEvent,
  ValueFormatterParams,
  ValueGetterParams,
} from "ag-grid-community";
import { Button, Input, Segmented, Select, Switch, Tag, Tooltip } from "antd";
import { SearchOutlined, SettingOutlined } from "@ant-design/icons";
import {
  api,
  errorText,
  isAbort,
  type Bucket,
  type CompareCell,
  type Measure,
  type PivotConfig,
  type PivotOut,
  type PivotRow,
  type PivotSort,
  type Worksheet,
} from "../../api";
import { BASE_SID } from "../../app/scenario";
import { agTheme } from "../../app/theme";
import { fmt, fmtNum, lampLevel } from "../../components";
import { numberFormat, tw } from "./useWorkbooks";
import "./workbooks.css";

export const MEASURES: Measure[] = ["projected", "demand", "sched_receipt", "planned_receipt"];
export const measureLabel = (m: Measure): string => tw(`pivot.measures.${m}`);
export const bucketLabel = (b: Bucket): string => tw(`pivot.buckets.${b}`);
export const PART_TYPES = ["Make", "Buy", "Transfer", "Config"];

const DEFAULT_PIVOT: PivotConfig = { measure: "projected", bucket: "week", q: "", type: "", site: "", only_late: false };
const PAGE_SIZES = [100, 200, 500, 1000];
const noopComparator = () => 0;

export function normalizePivot(p?: PivotConfig): PivotConfig {
  return { ...DEFAULT_PIVOT, ...(p ?? {}) };
}

function isCmp(v: unknown): v is CompareCell {
  return typeof v === "object" && v !== null && "d" in v;
}

const numFmt = (p: ValueFormatterParams<PivotRow>) => fmtNum(p.value);
const zeroRule = (p: CellClassParams<PivotRow>) => typeof p.value === "number" && p.value === 0;
const signed = (d: number) => (d === 0 ? "–" : (d > 0 ? "+" : "") + numberFormat(1).format(d));

/** The base scenario's user-facing name (lives in the common dictionary). */
function useBaseLabel(): string {
  const { t } = useTranslation("common");
  return t("scenario.base");
}

// ------------------------------------------------------------ renderers

function LateLamp(p: CustomCellRendererProps<PivotRow, number>) {
  const { t } = useTranslation("workbooks");
  const base = useBaseLabel();
  const v = p.value ?? 0;
  const title = v <= 0 ? t("pivot.onTime") : t("pivot.lateDays", { days: v });
  // late_days_b only arrives on compare responses; when it differs it is the
  // headline of the what-if, so it is shown as "88 ←0".
  const b = p.data?.late_days_b;
  const moved = typeof b === "number" && b !== v;
  return (
    <span
      className={`ds-lamp ds-lamp--${lampLevel(v)}${moved ? (v > (b as number) ? " ds-lamp--moved-worse" : " ds-lamp--moved-better") : ""}`}
      title={moved ? `${title}${t("pivot.baseLate", { base, days: b })}` : title}
    >
      <span className="ds-lamp__dot" aria-hidden="true" />
      {v}
      {moved ? <span className="ds-lamp__b">←{b}</span> : null}
    </span>
  );
}

function CompareRenderer(p: CustomCellRendererProps<PivotRow, CompareCell>) {
  const c = p.value;
  if (!isCmp(c)) return <span className="muted">–</span>;
  return (
    <span className="ds-cmp">
      <span className="ds-cmp__ab">
        {fmtNum(c.a) || "–"} · {fmtNum(c.b) || "–"}
      </span>
      <span className="ds-cmp__d">{signed(c.d)}</span>
    </span>
  );
}

type Status = { kind: "ok" } | { kind: "empty" } | { kind: "error"; message: string };

interface OverlayParams {
  status: Status;
  onRetry: () => void;
}

function Overlay(p: CustomNoRowsOverlayProps<PivotRow> & OverlayParams) {
  const { t } = useTranslation("workbooks");
  if (p.status.kind === "error") {
    return (
      <div className="ds-sheet__overlay">
        <h4>{t("pivot.loadFailed")}</h4>
        <p>{p.status.message}</p>
        <Button size="small" onClick={p.onRetry}>
          {t("pivot.retry")}
        </Button>
      </div>
    );
  }
  if (p.status.kind === "empty") {
    return (
      <div className="ds-sheet__overlay">
        <h4>{t("pivot.emptyTitle")}</h4>
        <p>{t("pivot.emptyText")}</p>
      </div>
    );
  }
  return null;
}

// ----------------------------------------------------------------- sheet

interface Props {
  ws: Worksheet;
  sid: string;
  isBase: boolean;
  version: number;
  /** dashboard tile: no bar, no footer, 20 rows */
  compact?: boolean;
  /** opens the sheet editor with the bar's current (unsaved) pivot config */
  onOpenSettings?: (cfg: PivotConfig) => void;
  /** dashboard tiles: changes on refresh so the tile refetches */
  refreshKey?: string;
}

export default function PivotSheet({ ws, sid, isBase, version, compact = false, onOpenSettings, refreshKey }: Props) {
  const { t } = useTranslation("workbooks");
  const base = useBaseLabel();
  const [cfg, setCfg] = useState<PivotConfig>(() => normalizePivot(ws.pivot));
  const [qInput, setQInput] = useState(cfg.q ?? "");
  const [compare, setCompare] = useState(false);
  const [data, setData] = useState<PivotOut | null>(null);
  const [status, setStatus] = useState<Status>({ kind: "ok" });
  const [loading, setLoading] = useState(false);
  const [offset, setOffset] = useState(0);
  const [limit, setLimit] = useState(compact ? 20 : 200);
  const [sort, setSort] = useState<{ sort: PivotSort; desc: boolean }>({ sort: "node", desc: false });
  const [retry, setRetry] = useState(0);

  // saved settings are the starting view
  useEffect(() => {
    const c = normalizePivot(ws.pivot);
    setCfg(c);
    setQInput(c.q ?? "");
  }, [ws]);

  useEffect(() => {
    if (qInput === (cfg.q ?? "")) return;
    const tm = setTimeout(() => setCfg((c) => ({ ...c, q: qInput })), 300);
    return () => clearTimeout(tm);
  }, [qInput, cfg.q]);

  // comparing against the base makes no sense in the base
  useEffect(() => {
    if (isBase) setCompare(false);
  }, [isBase]);

  useEffect(() => {
    setOffset(0);
  }, [sid, compare, cfg, sort, limit]);

  useEffect(() => {
    const ac = new AbortController();
    setLoading(true);
    const params = {
      measure: cfg.measure,
      bucket: cfg.bucket,
      q: cfg.q,
      type: cfg.type,
      site: cfg.site,
      only_late: cfg.only_late,
      sort: sort.sort,
      desc: sort.desc,
      offset,
      limit,
    };
    const req = compare ? api.pivotCompare(sid, BASE_SID, params, ac.signal) : api.pivot(sid, params, ac.signal);
    req
      .then((out) => {
        setData(out);
        setStatus(out.rows.length ? { kind: "ok" } : { kind: "empty" });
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
  }, [sid, compare, cfg, sort, offset, limit, version, refreshKey, retry]);

  const onRetry = useCallback(() => setRetry((n) => n + 1), []);
  const patch = useCallback((p: Partial<PivotConfig>) => setCfg((c) => ({ ...c, ...p })), []);

  const columnDefs = useMemo<(ColDef<PivotRow> | ColGroupDef<PivotRow>)[]>(() => {
    const pinned: Partial<ColDef<PivotRow>> = { pinned: "left", lockPinned: true };
    const left: ColDef<PivotRow>[] = [
      { field: "node", headerName: t("pivot.cols.node"), width: 190, sortable: true, comparator: noopComparator, tooltipField: "node", ...pinned },
      { field: "part", headerName: t("pivot.cols.part"), width: 140, ...pinned },
      { field: "site", headerName: t("pivot.cols.site"), width: 70, ...pinned },
      { field: "type", headerName: t("pivot.cols.type"), width: 80, ...pinned },
      { field: "family", headerName: t("pivot.cols.family"), width: 96, ...pinned },
      {
        field: "onhand",
        headerName: t("pivot.cols.onhand"),
        width: 92,
        type: "numericColumn",
        sortable: true,
        comparator: noopComparator,
        valueFormatter: numFmt,
        cellClassRules: { "ds-cell-zero": zeroRule },
        ...pinned,
      },
      {
        field: "late_days",
        headerName: t("pivot.cols.late"),
        width: compare ? 100 : 84,
        sortable: true,
        comparator: noopComparator,
        cellRenderer: LateLamp,
        headerTooltip: t("pivot.lateTip"),
        ...pinned,
      },
    ];
    if (compact) {
      // a tile has little width: node + lateness is the story
      left.splice(1, 4);
    }

    const measure = cfg.measure;
    const buckets: ColDef<PivotRow>[] = (data?.columns ?? []).map((c): ColDef<PivotRow> => {
      const bucketCol: ColDef<PivotRow> = {
        colId: `t_${c}`,
        headerName: c === "past" ? t("pivot.past") : c,
        headerClass: c === "past" ? "ds-head-past" : undefined,
        headerTooltip: c === "past" ? t("pivot.pastTip") : t("pivot.bucketTip", { date: c }),
        width: compare ? 118 : 96,
        minWidth: 80,
        type: "numericColumn",
        sortable: false,
        cellDataType: false,
        valueGetter: (p: ValueGetterParams<PivotRow>) => p.data?.cells[c],
      };
      if (compare) {
        return {
          ...bucketCol,
          cellRenderer: CompareRenderer,
          cellClassRules: {
            "ds-cell-neg": (p: CellClassParams<PivotRow>) => isCmp(p.value) && p.value.d < 0,
            "ds-cell-pos": (p: CellClassParams<PivotRow>) => isCmp(p.value) && p.value.d > 0,
          },
          tooltipValueGetter: (p: ITooltipParams<PivotRow>) =>
            isCmp(p.value)
              ? t("pivot.cmpTip", { a: fmtNum(p.value.a) || 0, base, b: fmtNum(p.value.b) || 0, d: signed(p.value.d) })
              : undefined,
        };
      }
      return {
        ...bucketCol,
        valueFormatter: numFmt,
        cellClassRules: {
          "ds-cell-zero": zeroRule,
          "ds-cell-neg": (p: CellClassParams<PivotRow>) => measure === "projected" && typeof p.value === "number" && p.value < 0,
        },
      };
    });

    return [
      { headerName: t("pivot.groupParts"), children: left, marryChildren: true },
      {
        headerName: `${t("pivot.groupHeader", { measure: measureLabel(measure), bucket: bucketLabel(cfg.bucket) })}${compare ? t("pivot.vsBase", { base }) : ""}`,
        children: buckets,
        marryChildren: true,
      },
    ];
  }, [data?.columns, compare, compact, cfg.measure, cfg.bucket, t, base]);

  const defaultColDef = useMemo<ColDef<PivotRow>>(
    () => ({ sortable: false, resizable: true, suppressHeaderMenuButton: true }),
    [],
  );

  const onSortChanged = useCallback((e: SortChangedEvent<PivotRow>) => {
    const st = e.api.getColumnState().find((c) => c.sort);
    if (!st) {
      setSort({ sort: "node", desc: false });
      return;
    }
    if (st.colId === "node" || st.colId === "late_days" || st.colId === "onhand") {
      setSort({ sort: st.colId, desc: st.sort === "desc" });
    }
  }, []);

  const rows = data?.rows ?? [];
  const total = data?.total ?? 0;
  const from = rows.length ? offset + 1 : 0;
  const to = offset + rows.length;

  return (
    <div className={`ds-sheet${compare ? " ds-pivot--compare" : ""}`}>
      {compact ? null : (
        <div className="ds-sheet__bar">
          <span className="ds-sheet__name">{ws.name}</span>
          {onOpenSettings ? (
            <Button size="small" icon={<SettingOutlined />} onClick={() => onOpenSettings({ ...cfg, q: qInput })}>
              {t("pivot.settings")}
            </Button>
          ) : null}
          <span className="ds-sheet__sep">|</span>
          <span className="muted">{t("pivot.measure")}</span>
          <Select
            size="small"
            value={cfg.measure}
            onChange={(v) => patch({ measure: v })}
            options={MEASURES.map((m) => ({ value: m, label: measureLabel(m) }))}
            style={{ width: 150 }}
          />
          <span className="muted">{t("pivot.bucket")}</span>
          <Segmented
            size="small"
            value={cfg.bucket}
            onChange={(v) => patch({ bucket: v as Bucket })}
            options={[
              { value: "week", label: bucketLabel("week") },
              { value: "month", label: bucketLabel("month") },
            ]}
          />
          <span className="muted">{t("pivot.onlyLate")}</span>
          <Switch size="small" checked={!!cfg.only_late} onChange={(v) => patch({ only_late: v })} />
          <Input
            size="small"
            allowClear
            prefix={<SearchOutlined style={{ color: "var(--ds-muted)" }} />}
            placeholder={t("pivot.searchPlaceholder")}
            value={qInput}
            onChange={(e) => setQInput(e.target.value)}
            onPressEnter={() => patch({ q: qInput })}
            style={{ width: 200 }}
          />
          {cfg.type ? (
            <Tag closable onClose={() => patch({ type: "" })}>
              {t("pivot.typeTag", { type: cfg.type })}
            </Tag>
          ) : null}
          {cfg.site ? (
            <Tag closable onClose={() => patch({ site: "" })}>
              {t("pivot.siteTag", { site: cfg.site })}
            </Tag>
          ) : null}
          <span className="ds-toolbar__spacer" />
          {isBase ? null : (
            <Tooltip title={t("pivot.compareTip", { base })}>
              <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                <span className="muted">{t("pivot.compare")}</span>
                <Switch size="small" checked={compare} onChange={setCompare} />
              </span>
            </Tooltip>
          )}
        </div>
      )}
      <div className={`ds-sheet__grid${compact ? " ds-sheet__grid--compact" : ""}`} data-ui="">
        <AgGridReact<PivotRow>
          theme={agTheme}
          suppressFieldDotNotation
          rowData={rows}
          columnDefs={columnDefs}
          defaultColDef={defaultColDef}
          getRowId={(p) => p.data.node}
          rowHeight={compare ? 38 : compact ? 26 : 30}
          headerHeight={compact ? 26 : 32}
          groupHeaderHeight={compact ? 22 : 28}
          onSortChanged={onSortChanged}
          loading={loading}
          noRowsOverlayComponent={Overlay}
          noRowsOverlayComponentParams={{ status, onRetry } satisfies OverlayParams}
          tooltipShowDelay={300}
          animateRows={false}
          enableCellTextSelection
        />
      </div>
      {compact ? (
        total > rows.length ? <div className="ds-widget-foot">{t("pivot.compactFoot", { shown: fmt(rows.length), total: fmt(total) })}</div> : null
      ) : (
        <>
          <div className="ds-sheet__foot">
            <span>{t("pivot.pageRange", { from: fmt(from), to: fmt(to), total: fmt(total) })}</span>
            <Button size="small" disabled={offset === 0 || loading} onClick={() => setOffset(Math.max(0, offset - limit))}>
              {t("pivot.prev")}
            </Button>
            <Button size="small" disabled={to >= total || loading} onClick={() => setOffset(offset + limit)}>
              {t("pivot.next")}
            </Button>
            <Select
              size="small"
              value={limit}
              onChange={setLimit}
              options={PAGE_SIZES.map((n) => ({ value: n, label: t("pivot.perPage", { n }) }))}
              style={{ width: 120 }}
            />
            <span className="ds-toolbar__spacer" />
            {compare && typeof data?.changed_cells === "number" ? (
              <span>{t("pivot.changed", { cells: fmt(data.changed_cells), rows: fmt(data.rows_changed ?? 0) })}</span>
            ) : null}
          </div>
          {compare && data?.hint ? <div className="ds-sheet__hint">{data.hint}</div> : null}
        </>
      )}
    </div>
  );
}
