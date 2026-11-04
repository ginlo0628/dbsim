/* Table tile: the worksheet's rows (its column subset, sort and limit) in a
 * compact read-only AG-Grid. */
import { useMemo } from "react";
import { useTranslation } from "react-i18next";
import { AgGridReact } from "ag-grid-react";
import type { ColDef, ValueFormatterParams } from "ag-grid-community";
import type { Worksheet } from "../../../api";
import { agTheme } from "../../../app/theme";
import { fmt, fmtNum } from "../../../components";
import { inferNumeric, toRecords, type Rec } from "../../workbooks/TableSheet";
import { runMessage, useRun, type RunState } from "./useRun";
import "../../workbooks/workbooks.css";

interface Props {
  ws: Worksheet;
  sid: string;
  refreshKey: string;
  /** a run the caller already made (SqlSheet); nothing is fetched then */
  preset?: RunState;
}

const escapeHtml = (s: string) => s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c] ?? c);

export default function TableWidget({ ws, sid, refreshKey, preset }: Props) {
  const { t } = useTranslation("workbooks");
  const run = useRun(ws, sid, refreshKey, preset);
  const out = run.out;

  const rows = useMemo<Rec[]>(() => (out ? toRecords(out.columns, out.rows, out.columns[0] ?? "", 0) : []), [out]);
  const columnDefs = useMemo<ColDef<Rec>[]>(() => {
    if (!out) return [];
    const numeric = inferNumeric(out.columns, out.rows);
    return out.columns.map((c) => {
      const isNum = numeric.has(c);
      return {
        colId: c,
        field: c,
        headerName: c,
        cellDataType: false,
        width: isNum ? 100 : 130,
        type: isNum ? "numericColumn" : undefined,
        cellClass: isNum ? "ds-cell-num" : undefined,
        headerClass: isNum ? "ds-head-num" : undefined,
        valueFormatter: isNum ? (p: ValueFormatterParams<Rec>) => fmtNum(p.value) : undefined,
      };
    });
  }, [out]);
  const defaultColDef = useMemo<ColDef<Rec>>(() => ({ resizable: true, sortable: true, suppressHeaderMenuButton: true, minWidth: 60 }), []);

  const msg = runMessage(run);
  if (msg || !out) return <div className="ds-widget-msg">{msg ?? t("widgets.noData")}</div>;

  return (
    <div className="ds-widget-fill" style={{ display: "flex", flexDirection: "column" }}>
      <div style={{ flex: 1, minHeight: 0 }}>
        <AgGridReact<Rec>
          theme={agTheme}
          suppressFieldDotNotation
          rowData={rows}
          columnDefs={columnDefs}
          defaultColDef={defaultColDef}
          getRowId={(p) => p.data.__id}
          rowHeight={26}
          headerHeight={28}
          loading={run.loading}
          animateRows={false}
          enableCellTextSelection
          overlayNoRowsTemplate={`<span class='muted'>${escapeHtml(t("widgets.noRows"))}</span>`}
        />
      </div>
      {out.total > rows.length ? (
        <div className="ds-widget-foot">{t("widgets.showingFirst", { shown: fmt(rows.length), total: fmt(out.total) })}</div>
      ) : null}
    </div>
  );
}
