/* KPI tile: one aggregated number from a table worksheet (viz "kpi"); with a
 * target (§68.1 chart.target) it also shows the attainment as a thin bar. */
import { useTranslation } from "react-i18next";
import type { Worksheet } from "../../../api";
import { slds } from "../../../app/theme";
import { fmt } from "../../../components";
import { aggLabel } from "../../workbooks/useWorkbooks";
import { runMessage, useRun, type RunState } from "./useRun";
import "../../workbooks/workbooks.css";

interface Props {
  ws: Worksheet;
  sid: string;
  refreshKey: string;
  /** a run the caller already made (SqlSheet); nothing is fetched then */
  preset?: RunState;
}

export default function KpiWidget({ ws, sid, refreshKey, preset }: Props) {
  const { t } = useTranslation("workbooks");
  const run = useRun(ws, sid, refreshKey, preset);
  const msg = runMessage(run);
  if (msg || !run.out) return <div className="ds-widget-msg">{msg ?? t("widgets.noData")}</div>;

  const s = run.out.series?.[0];
  const chart = run.out.chart;
  const m0 = ws.chart?.measures?.[0];
  const measure = m0?.col ?? ws.measure;
  const agg = m0?.agg ?? ws.agg;
  const category = ws.chart?.category ?? ws.group_by;
  // column names planners meet in KPI labels get a friendly name; anything else shows its wire name
  const col = measure ? t(`widgets.cols.${measure}`, { defaultValue: measure }) : "";
  const aggText = m0?.as || (measure ? t("widgets.aggLabel", { col, agg: aggLabel(agg) }) : t("widgets.count"));
  const label = s && category ? `${s.label} · ${aggText}` : aggText;
  const value = s ? s.value : chart?.series?.[0]?.values[0] ?? chart?.total ?? run.out.total;

  const target = chart?.target ?? ws.chart?.target ?? null;
  const pct = target !== null && target > 0 && typeof value === "number" ? Math.round((value / target) * 1000) / 10 : null;
  const tone = pct === null ? slds.brand : pct >= 100 ? slds.success : pct >= 80 ? slds.warning : slds.error;

  return (
    <div className="ds-widget-kpi" style={{ opacity: run.loading ? 0.6 : 1 }}>
      <div className="ds-widget-kpi__value">{fmt(value ?? null)}</div>
      <div className="ds-widget-kpi__label">{label}</div>
      {target !== null ? (
        <div style={{ marginTop: 10 }}>
          <div style={{ height: 4, background: slds.canvas, borderRadius: 2, overflow: "hidden" }}>
            <div style={{ width: `${Math.min(100, Math.max(0, pct ?? 0))}%`, height: "100%", background: tone }} />
          </div>
          <div className="ds-widget-kpi__label" style={{ marginTop: 4 }}>
            {t("widgets.targetOf", { target: fmt(target) })}
            {pct !== null ? ` · ${t("widgets.attainment", { pct: fmt(pct) })}` : ""}
          </div>
        </div>
      ) : null}
    </div>
  );
}
