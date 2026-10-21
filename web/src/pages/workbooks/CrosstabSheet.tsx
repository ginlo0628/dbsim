/* Pivot-analysis worksheet (CONTRACTS.md §43, §44): row dimensions pinned
 * left, one column group per column key with one child per value, a Total
 * group pinned right and a Grand total row pinned at the bottom when totals
 * are on.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { AgGridReact, type CustomNoRowsOverlayProps } from "ag-grid-react";
import type { ColDef, ColGroupDef, ValueFormatterParams } from "ag-grid-community";
import { Button, Input } from "antd";
import { SearchOutlined, SettingOutlined } from "@ant-design/icons";
import { api, errorText, isAbort, type CrosstabOut, type Worksheet } from "../../api";
import { agTheme } from "../../app/theme";
import { pickLabel } from "../../i18n";
import { EmptyState, fmt, fmtNum } from "../../components";
import "./workbooks.css";

type Row = Record<string, unknown> & { __id: string };

const SEP = "";

const numFmt = (p: ValueFormatterParams<Row>) => (p.value === null || p.value === undefined ? "–" : fmtNum(p.value));

type Status = { kind: "ok" } | { kind: "empty" } | { kind: "error"; message: string };

interface OverlayParams {
  status: Status;
  onRetry: () => void;
}

function Overlay(p: CustomNoRowsOverlayProps<Row> & OverlayParams) {
  const { t } = useTranslation("workbooks");
  if (p.status.kind === "error") {
    return (
      <div className="ds-sheet__overlay">
        <h4>{t("crosstab.loadFailed")}</h4>
        <p>{p.status.message}</p>
        <Button size="small" onClick={p.onRetry}>
          {t("crosstab.retry")}
        </Button>
      </div>
    );
  }
  if (p.status.kind === "empty") {
    return (
      <div className="ds-sheet__overlay">
        <h4>{t("crosstab.emptyTitle")}</h4>
        <p>{t("crosstab.emptyText")}</p>
      </div>
    );
  }
  return null;
}

/** The grid's rows: key columns k0..kn, one field per (col key, value index), totals. */
function toRows(out: CrosstabOut): Row[] {
  return out.data.map((d) => {
    const r: Row = { __id: d.keys.join(SEP) };
    d.keys.forEach((k, i) => {
      r[`k${i}`] = k;
    });
    out.cols.forEach((c) => {
      const cells = d.cells[c];
      out.values.forEach((_, vi) => {
        r[`${c}${SEP}${vi}`] = cells ? cells[vi] ?? null : null;
      });
    });
    out.values.forEach((_, vi) => {
      r[`total${SEP}${vi}`] = d.total?.[vi] ?? null;
    });
    return r;
  });
}

function totalRow(out: CrosstabOut, label: string): Row {
  const r: Row = { __id: "__total", k0: label };
  out.cols.forEach((c) => {
    const cells = out.col_totals[c];
    out.values.forEach((_, vi) => {
      r[`${c}${SEP}${vi}`] = cells ? cells[vi] ?? null : null;
    });
  });
  out.values.forEach((_, vi) => {
    r[`total${SEP}${vi}`] = out.grand_total?.[vi] ?? null;
  });
  return r;
}

interface Props {
  ws: Worksheet;
  sid: string;
  version: number;
  refreshKey?: string;
  /** dashboard tile: no bar, tight rows */
  compact?: boolean;
  onOpenSettings?: () => void;
}

export default function CrosstabSheet({ ws, sid, version, refreshKey, compact = false, onOpenSettings }: Props) {
  const { t } = useTranslation("workbooks");
  const [out, setOut] = useState<CrosstabOut | null>(null);
  const [status, setStatus] = useState<Status>({ kind: "ok" });
  const [loading, setLoading] = useState(false);
  const [qInput, setQInput] = useState(ws.filter?.q ?? "");
  const [q, setQ] = useState(ws.filter?.q ?? "");
  const [retry, setRetry] = useState(0);

  const ready = !!ws.source && (ws.crosstab?.rows?.length ?? 0) > 0 && (ws.crosstab?.values?.length ?? 0) > 0;
  // no column dimension configured → the single column key is "(All)" whatever the backend called it
  const noColDim = !ws.crosstab?.cols?.length;

  useEffect(() => {
    setQInput(ws.filter?.q ?? "");
    setQ(ws.filter?.q ?? "");
  }, [ws]);

  useEffect(() => {
    if (qInput === q) return;
    const tm = setTimeout(() => setQ(qInput), 300);
    return () => clearTimeout(tm);
  }, [qInput, q]);

  useEffect(() => {
    if (!ready) return;
    const ac = new AbortController();
    setLoading(true);
    const run: Worksheet = { ...ws, filter: { ...(ws.filter ?? {}), q } };
    api
      .crosstab(sid, run, ac.signal)
      .then((o) => {
        setOut(o);
        setStatus(o.data.length ? { kind: "ok" } : { kind: "empty" });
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
  }, [ws, sid, q, ready, version, refreshKey, retry]);

  const onRetry = useCallback(() => setRetry((n) => n + 1), []);

  const rows = useMemo(() => (out ? toRows(out) : []), [out]);
  const totals = !!ws.crosstab?.totals;
  const bottom = useMemo(() => (out && totals && out.data.length ? [totalRow(out, t("crosstab.grandTotal"))] : []), [out, totals, t]);

  const columnDefs = useMemo<(ColDef<Row> | ColGroupDef<Row>)[]>(() => {
    if (!out) return [];
    const keys: ColDef<Row>[] = out.rows.map((name, i) => ({
      colId: `k${i}`,
      field: `k${i}`,
      headerName: name,
      pinned: "left",
      lockPinned: true,
      width: compact ? 120 : 150,
      cellClass: i === 0 ? "ds-xt-key0" : undefined,
    }));
    const valueCol = (c: string, vi: number, label: string, pinnedRight = false): ColDef<Row> => ({
      colId: `${c}${SEP}${vi}`,
      field: `${c}${SEP}${vi}`,
      headerName: label,
      type: "numericColumn",
      cellClass: "ds-cell-num",
      headerClass: "ds-head-num",
      cellDataType: false,
      width: compact ? 92 : 108,
      minWidth: 70,
      valueFormatter: numFmt,
      pinned: pinnedRight ? "right" : undefined,
      lockPinned: pinnedRight,
    });
    const groups: ColGroupDef<Row>[] = out.cols.map((c) => ({
      headerName: noColDim ? t("crosstab.all") : c,
      marryChildren: true,
      children: out.values.map((v, vi) => valueCol(c, vi, pickLabel(v.label) || v.col)),
    }));
    const tot: ColGroupDef<Row>[] = totals
      ? [{ headerName: t("crosstab.total"), marryChildren: true, children: out.values.map((v, vi) => valueCol("total", vi, pickLabel(v.label) || v.col, true)) }]
      : [];
    return [{ headerName: "", children: keys, marryChildren: true }, ...groups, ...tot];
  }, [out, totals, compact, noColDim, t]);

  const defaultColDef = useMemo<ColDef<Row>>(() => ({ resizable: true, sortable: false, suppressHeaderMenuButton: true }), []);

  if (!ready) {
    return (
      <div className="ds-sheet">
        <EmptyState
          title={t("crosstab.notReadyTitle")}
          text={t("crosstab.notReadyText")}
          action={onOpenSettings ? <Button onClick={onOpenSettings}>{t("crosstab.settings")}</Button> : undefined}
        />
      </div>
    );
  }

  const shown = out?.data.length ?? 0;
  const totalRows = out?.total_rows ?? 0;

  return (
    <div className="ds-sheet ds-xt">
      {compact ? null : (
        <div className="ds-sheet__bar">
          <span className="ds-sheet__name">{ws.name}</span>
          <span className="muted">{ws.source}</span>
          {onOpenSettings ? (
            <Button size="small" icon={<SettingOutlined />} onClick={onOpenSettings}>
              {t("crosstab.settings")}
            </Button>
          ) : null}
          <Input
            size="small"
            allowClear
            prefix={<SearchOutlined style={{ color: "var(--ds-muted)" }} />}
            placeholder={t("crosstab.quickSearch")}
            value={qInput}
            onChange={(e) => setQInput(e.target.value)}
            onPressEnter={() => setQ(qInput)}
            style={{ width: 220 }}
          />
          <span className="ds-toolbar__spacer" />
          {out ? (
            <span className="muted">
              {totalRows > shown
                ? t("crosstab.countsOf", { shown: fmt(shown), total: fmt(totalRows), cols: fmt(out.cols.length) })
                : t("crosstab.counts", { shown: fmt(shown), cols: fmt(out.cols.length) })}
            </span>
          ) : null}
        </div>
      )}
      <div className={`ds-sheet__grid${compact ? " ds-sheet__grid--compact" : ""}`} data-ui="">
        <AgGridReact<Row>
          theme={agTheme}
          suppressFieldDotNotation
          rowData={rows}
          pinnedBottomRowData={bottom}
          columnDefs={columnDefs}
          defaultColDef={defaultColDef}
          getRowId={(p) => p.data.__id}
          rowHeight={compact ? 26 : 30}
          headerHeight={compact ? 26 : 32}
          groupHeaderHeight={compact ? 22 : 28}
          loading={loading}
          noRowsOverlayComponent={Overlay}
          noRowsOverlayComponentParams={{ status, onRetry } satisfies OverlayParams}
          animateRows={false}
          enableCellTextSelection
          tooltipShowDelay={400}
        />
      </div>
      {compact ? (
        out?.truncated || totalRows > shown ? (
          <div className="ds-widget-foot">{t("crosstab.compactFoot", { shown: fmt(shown), total: fmt(totalRows) })}</div>
        ) : null
      ) : out?.truncated ? (
        <div className="ds-sheet__foot">
          <span className="muted">{t("crosstab.truncated", { shown: fmt(shown), total: fmt(totalRows) })}</span>
        </div>
      ) : null}
    </div>
  );
}
