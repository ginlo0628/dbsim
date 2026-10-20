/* Admin › Memory (CONTRACTS.md §71): the in-memory + delta story in
 * numbers. One base data set resident once; every scenario shown as what it
 * really adds — changed cells, the nodes it replanned itself, its pointer
 * tables and per-scenario caches — against the counterfactual of a full copy
 * per scenario. Read-only; refreshes every 5 s while the switch is on so a
 * live edit in another tab shows up as a growing delta.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Alert, Button, Switch, Table, Tooltip } from "antd";
import { ReloadOutlined } from "@ant-design/icons";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  LabelList,
  Legend,
  ResponsiveContainer,
  Tooltip as RTooltip,
  XAxis,
  YAxis,
} from "recharts";
import { api, errorText, isAbort, type MemoryOut, type MemoryScenario } from "../../../api";
import { fmtTime, useScenario } from "../../../app/scenario";
import { CATEGORICAL, slds } from "../../../app/theme";
import { Card, EmptyState, KpiTile, StatusBadge, fmt } from "../../../components";
import { fmtBytes } from "./common";
import "../../workbooks/workbooks.css";

const MB = 1048576;
const REFRESH_MS = 5000;
const toMb = (b: number | null | undefined, digits = 1): number | null =>
  b === null || b === undefined ? null : Math.round((b / MB) * 10 ** digits) / 10 ** digits;
const tick = { fontSize: 11, fill: slds.muted };
const tooltipStyle = { fontSize: 12, borderRadius: 4, border: `1px solid ${slds.line}`, boxShadow: "0 2px 2px rgba(0,0,0,.05)" };
const fmtMbTip = (v: number | string | ReadonlyArray<number | string>) => `${fmt(Number(v))} MB`;

/** Segment keys of the composition bar, in drawing order, with their colours. */
const SEGMENTS = [
  ["store", CATEGORICAL[0]],
  ["baseResult", CATEGORICAL[1]],
  ["baseCache", CATEGORICAL[3]],
  ["branchDelta", CATEGORICAL[2]],
  ["branchResult", CATEGORICAL[4]],
  ["branchPointer", CATEGORICAL[6]],
  ["branchCache", CATEGORICAL[7]],
  ["branchGraph", CATEGORICAL[5]],
  ["other", "#D9D9D9"],
] as const;
type SegmentKey = (typeof SEGMENTS)[number][0];

/** Per-scenario stacked bar: the layers a scenario owns itself. */
const LAYERS = [
  ["store", CATEGORICAL[0]],
  ["delta", CATEGORICAL[2]],
  ["result", CATEGORICAL[4]],
  ["pointer", CATEGORICAL[6]],
  ["cache", CATEGORICAL[7]],
  ["graph", CATEGORICAL[5]],
] as const;

function pctLabel(p: number | null, tiny: string): string {
  if (p === null || !Number.isFinite(p)) return "–";
  if (p >= 100) return "100%";
  if (p < 0.01) return tiny;
  return `${p.toFixed(2)}%`;
}

/** Pick MB or KB for a KPI tile so small deltas do not round to 0. */
function unitOf(bytes: number | null | undefined): { value: number | null; unit: string } {
  if (bytes === null || bytes === undefined) return { value: null, unit: "MB" };
  if (bytes >= MB) return { value: toMb(bytes), unit: "MB" };
  return { value: Math.round((bytes / 1024) * 10) / 10, unit: "KB" };
}

export default function MemoryTab() {
  const { t } = useTranslation("pages");
  const { loaded, version } = useScenario();
  const [data, setData] = useState<MemoryOut | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [auto, setAuto] = useState(true);

  const load = useCallback(
    (signal?: AbortSignal) => {
      setBusy(true);
      return api
        .memory(signal)
        .then((m) => {
          setData(m);
          setErr(null);
        })
        .catch((e) => {
          if (isAbort(e)) return;
          setErr(errorText(e, t("memory.loadError")));
        })
        .finally(() => {
          if (!signal?.aborted) setBusy(false);
        });
    },
    [t],
  );

  // first load, and again whenever the scenario tree changes (branch / change / commit)
  useEffect(() => {
    if (!loaded) return;
    const ac = new AbortController();
    load(ac.signal);
    return () => ac.abort();
  }, [loaded, version, load]);

  useEffect(() => {
    if (!loaded || !auto) return;
    const ac = new AbortController();
    const id = window.setInterval(() => load(ac.signal), REFRESH_MS);
    return () => {
      window.clearInterval(id);
      ac.abort();
    };
  }, [loaded, auto, load]);

  const composition = useMemo(() => {
    if (!data) return [];
    const b = data.base;
    const tt = data.totals;
    const row: Record<SegmentKey, number> & { name: string } = {
      name: "ram",
      store: toMb(b.store_bytes) ?? 0,
      baseResult: toMb(b.result_bytes + b.pointer_bytes) ?? 0,
      baseCache: toMb(b.cache_bytes + b.graph_bytes) ?? 0,
      branchDelta: toMb(tt.delta_bytes, 3) ?? 0,
      branchResult: toMb(tt.result_bytes) ?? 0,
      branchPointer: toMb(tt.pointer_bytes) ?? 0,
      branchCache: toMb(tt.cache_bytes) ?? 0,
      branchGraph: toMb(tt.graph_bytes) ?? 0,
      other: toMb(tt.other_bytes) ?? 0,
    };
    return [row];
  }, [data]);

  const scenarios = useMemo(() => {
    if (!data) return [];
    return [...data.scenarios].sort((a, b) => {
      if (a.is_base !== b.is_base) return a.is_base ? -1 : 1;
      return a.sid.localeCompare(b.sid, undefined, { numeric: true });
    });
  }, [data]);

  const perScenario = useMemo(
    () =>
      scenarios.map((s) => ({
        name: s.is_base ? t("memory.perScenario.base") : s.name,
        store: toMb(s.store_bytes ?? 0) ?? 0,
        delta: toMb(s.delta_bytes, 3) ?? 0,
        result: toMb(s.result_bytes) ?? 0,
        pointer: toMb(s.pointer_bytes) ?? 0,
        cache: toMb(s.cache_bytes) ?? 0,
        graph: toMb(s.graph_bytes) ?? 0,
      })),
    [scenarios, t],
  );

  const counterfactual = useMemo(() => {
    if (!data) return [];
    const n = data.totals.branches + 1;
    return [
      { name: t("memory.counterfactual.full"), mb: toMb(data.totals.base_bytes * n) ?? 0, fill: slds.muted },
      { name: t("memory.counterfactual.actual"), mb: toMb(data.totals.accounted_bytes) ?? 0, fill: slds.brand },
    ];
  }, [data, t]);

  const topTables = useMemo(() => (data ? data.base.tables.slice(0, 10).map((r) => ({ ...r, mb: toMb(r.bytes, 2) ?? 0 })) : []), [data]);

  if (!loaded) {
    return <EmptyState title={t("memory.notLoaded")} text={t("memory.notLoadedText")} />;
  }

  const tt = data?.totals;
  const branchTotal = unitOf(tt?.branch_bytes);
  const rss = data?.process.rss_bytes ?? null;
  const dash = <span className="muted">—</span>;

  return (
    <div className="ds-memory">
      <div className="ds-toolbar ds-admin-section">
        <span className="muted">
          {data ? t("memory.meta", { at: fmtTime(data.measured_at) || data.measured_at, ms: fmt(data.ms) }) : t("memory.lead")}
          {data && !data.totals.exact ? (
            <span className="ds-badge ds-badge--pending" style={{ marginLeft: 8 }}>
              {t("memory.pending", { n: data.totals.pending })}
            </span>
          ) : null}
        </span>
        <span className="ds-toolbar__spacer" />
        <span className="muted" style={{ fontSize: 12, display: "inline-flex", alignItems: "center", gap: 6 }}>
          <Switch size="small" checked={auto} onChange={setAuto} />
          {t("memory.autoRefresh")}
        </span>
        <Button size="small" icon={<ReloadOutlined />} onClick={() => load()} loading={busy}>
          {t("memory.refresh")}
        </Button>
      </div>
      {err ? <Alert type="warning" showIcon message={err} style={{ marginBottom: 12 }} /> : null}

      <div className="ds-kpis" style={{ marginBottom: 12 }}>
        <KpiTile label={t("memory.kpi.rss")} value={rss === null ? null : toMb(rss)} suffix={rss === null ? t("memory.kpi.rssNone") : "MB"} />
        <KpiTile label={t("memory.kpi.base")} value={toMb(tt?.base_bytes)} suffix="MB" />
        <KpiTile label={t("memory.kpi.branches")} value={tt?.branches} />
        <KpiTile label={t("memory.kpi.branchTotal")} value={branchTotal.value} suffix={branchTotal.unit} />
        <KpiTile label={t("memory.kpi.fullCopy")} value={toMb(tt?.full_copy_bytes)} suffix="MB" />
        <KpiTile label={t("memory.kpi.saving")} value={tt?.saving_x ?? null} suffix={t("memory.kpi.savingSuffix")} />
      </div>

      <Card title={t("memory.composition.title")} className="ds-memory__section">
        <div className="muted" style={{ fontSize: 12, marginBottom: 4 }}>{t("memory.composition.hint")}</div>
        <div style={{ height: 150 }}>
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={composition} layout="vertical" margin={{ top: 8, right: 24, left: 8, bottom: 0 }} barSize={34}>
              <XAxis type="number" tick={tick} unit=" MB" />
              <YAxis type="category" dataKey="name" hide />
              <RTooltip contentStyle={tooltipStyle} formatter={fmtMbTip} labelFormatter={() => ""} />
              <Legend wrapperStyle={{ fontSize: 11 }} />
              {SEGMENTS.map(([key, fill]) => (
                <Bar key={key} dataKey={key} name={t(`memory.composition.${key}`)} stackId="ram" fill={fill} isAnimationActive={false} />
              ))}
            </BarChart>
          </ResponsiveContainer>
        </div>
      </Card>

      <div className="ds-grid-2-1 ds-memory__section">
        <Card title={t("memory.perScenario.title")} count={scenarios.length} flush>
          <div style={{ height: Math.max(120, 30 * perScenario.length + 60), padding: "8px 8px 0" }}>
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={perScenario} layout="vertical" margin={{ top: 4, right: 24, left: 8, bottom: 0 }} barSize={16}>
                <CartesianGrid horizontal={false} stroke={slds.line} />
                <XAxis type="number" tick={tick} unit=" MB" />
                <YAxis type="category" dataKey="name" tick={tick} width={170} />
                <RTooltip contentStyle={tooltipStyle} formatter={fmtMbTip} />
                <Legend wrapperStyle={{ fontSize: 11 }} />
                {LAYERS.map(([key, fill]) => (
                  <Bar key={key} dataKey={key} name={key === "store" ? t("memory.composition.store") : t(`memory.perScenario.cols.${key}`)} stackId="sc" fill={fill} isAnimationActive={false} />
                ))}
              </BarChart>
            </ResponsiveContainer>
          </div>
          <Table<MemoryScenario>
            rowKey="sid"
            size="small"
            className="ds-listview"
            dataSource={scenarios}
            pagination={false}
            scroll={{ x: 1100 }}
            columns={[
              {
                title: t("memory.perScenario.cols.scenario"),
                dataIndex: "name",
                width: 230,
                fixed: "left",
                render: (_: unknown, s) => (
                  <span style={{ display: "inline-flex", gap: 8, alignItems: "center" }}>
                    <Link to={`/scenarios/${encodeURIComponent(s.sid)}`}>{s.name}</Link>
                    {s.is_base ? <StatusBadge kind="base" /> : s.status ? <StatusBadge kind={s.status === "committed" ? "committed" : "active"} /> : null}
                  </span>
                ),
              },
              { title: t("memory.perScenario.cols.changes"), dataIndex: "changes", width: 80, align: "right", className: "num", render: (v: number | null) => (isNum(v) ? fmt(v) : dash) },
              { title: t("memory.perScenario.cols.deltaCells"), dataIndex: "delta_cells", width: 90, align: "right", className: "num", render: (v: number) => fmt(v) },
              { title: t("memory.perScenario.cols.delta"), dataIndex: "delta_bytes", width: 100, align: "right", className: "num", render: (v: number) => fmtBytes(v) },
              {
                title: t("memory.perScenario.cols.ownNodes"),
                dataIndex: "own_nodes",
                width: 130,
                align: "right",
                className: "num",
                render: (_: unknown, r) => (r.planner ? t("memory.perScenario.cols.ownNodesFmt", { own: fmt(r.own_nodes), total: fmt(r.total_nodes) }) : dash),
              },
              { title: t("memory.perScenario.cols.result"), dataIndex: "result_bytes", width: 100, align: "right", className: "num", render: (v: number) => fmtBytes(v) },
              { title: t("memory.perScenario.cols.pointer"), dataIndex: "pointer_bytes", width: 100, align: "right", className: "num", render: (v: number) => fmtBytes(v) },
              { title: t("memory.perScenario.cols.cache"), dataIndex: "cache_bytes", width: 110, align: "right", className: "num", render: (v: number) => fmtBytes(v) },
              {
                title: t("memory.perScenario.cols.graph"),
                dataIndex: "graph_bytes",
                width: 110,
                align: "right",
                className: "num",
                render: (v: number, r) => (r.graph_shared ? <span className="muted">{t("memory.perScenario.shared")}</span> : fmtBytes(v)),
              },
              {
                title: t("memory.perScenario.cols.total"),
                dataIndex: "bytes",
                width: 120,
                align: "right",
                className: "num",
                render: (v: number, r) =>
                  r.is_base ? (
                    <Tooltip title={t("memory.perScenario.storeNote", { size: fmtBytes(r.store_bytes ?? 0) })}>
                      <strong>{fmtBytes(v)}</strong>
                    </Tooltip>
                  ) : (
                    <strong>{fmtBytes(v)}</strong>
                  ),
              },
              { title: t("memory.perScenario.cols.pct"), dataIndex: "pct_of_base", width: 90, align: "right", className: "num", render: (v: number | null) => pctLabel(v, t("memory.perScenario.pctTiny")) },
              { title: t("memory.perScenario.cols.updated"), dataIndex: "updated_at", width: 150, render: (v: string | null) => fmtTime(v) || dash },
            ]}
          />
        </Card>

        <div className="ds-stack">
          <Card title={t("memory.counterfactual.title")}>
            <div className="muted" style={{ fontSize: 12, marginBottom: 4 }}>
              {t("memory.counterfactual.hint", { n: (tt?.branches ?? 0) + 1 })}
            </div>
            <div style={{ height: 220 }}>
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={counterfactual} margin={{ top: 24, right: 16, left: 0, bottom: 4 }} barSize={56}>
                  <CartesianGrid vertical={false} stroke={slds.line} />
                  <XAxis dataKey="name" tick={tick} interval={0} />
                  <YAxis tick={tick} unit=" MB" width={70} />
                  <RTooltip contentStyle={tooltipStyle} formatter={fmtMbTip} />
                  <Bar dataKey="mb" isAnimationActive={false}>
                    <LabelList dataKey="mb" position="top" formatter={(v: number) => `${fmt(v)} MB`} style={{ fontSize: 11, fill: slds.text2 }} />
                    {counterfactual.map((r) => (
                      <Cell key={r.name} fill={r.fill} />
                    ))}
                  </Bar>
                </BarChart>
              </ResponsiveContainer>
            </div>
          </Card>

          <Card title={t("memory.tables.title", { n: topTables.length })}>
            <div style={{ height: Math.max(120, 24 * topTables.length + 40) }}>
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={topTables} layout="vertical" margin={{ top: 4, right: 48, left: 8, bottom: 0 }} barSize={12}>
                  <XAxis type="number" tick={tick} unit=" MB" hide />
                  <YAxis type="category" dataKey="name" tick={tick} width={150} />
                  <RTooltip
                    contentStyle={tooltipStyle}
                    formatter={(v: number | string | ReadonlyArray<number | string>, _n: unknown, p: { payload?: { rows?: number } }) => [
                      `${fmt(Number(v))} MB · ${t("memory.tables.rows", { rows: fmt(p?.payload?.rows ?? 0) })}`,
                      "",
                    ]}
                  />
                  <Bar dataKey="mb" fill={CATEGORICAL[0]} isAnimationActive={false}>
                    <LabelList dataKey="mb" position="right" formatter={(v: number) => fmt(v)} style={{ fontSize: 10, fill: slds.text2 }} />
                  </Bar>
                </BarChart>
              </ResponsiveContainer>
            </div>
          </Card>
        </div>
      </div>

      <Card title={t("memory.method.title")} className="ds-memory__section">
        <ul className="ds-memory__method">
          {(["delta", "result", "pointer", "cache", "other"] as const).map((k) => (
            <li key={k}>{t(`memory.method.${k}`)}</li>
          ))}
        </ul>
      </Card>
    </div>
  );
}

function isNum(v: number | null | undefined): v is number {
  return typeof v === "number";
}
