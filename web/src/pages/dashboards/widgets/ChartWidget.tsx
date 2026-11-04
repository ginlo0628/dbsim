/* Chart tile over a worksheet run (CONTRACTS.md §68.3): one recharts drawing
 * per `viz`, fed by the server's `chart` block (§68.2). Old payloads carry only
 * `series`, which is folded into the same shape so existing tiles keep working.
 * Series colours come from CATEGORICAL, a legend appears when there is more
 * than one series, every number goes through fmt. */
import { useLayoutEffect, useMemo, useRef, useState, type ReactElement } from "react";
import { useTranslation } from "react-i18next";
import {
  Area,
  Bar,
  CartesianGrid,
  Cell,
  ComposedChart,
  Funnel,
  FunnelChart,
  LabelList,
  Legend,
  Line,
  LineChart,
  Pie,
  PieChart,
  PolarAngleAxis,
  PolarGrid,
  PolarRadiusAxis,
  Radar,
  RadarChart,
  RadialBar,
  RadialBarChart,
  ResponsiveContainer,
  Scatter,
  ScatterChart,
  Tooltip,
  Treemap,
  XAxis,
  YAxis,
  ZAxis,
} from "recharts";
import type { ChartOut, ChartSeries, Series, Viz, Worksheet } from "../../../api";
import { CATEGORICAL, slds } from "../../../app/theme";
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

const DATE_LIKE = /^\d{4}-\d{2}/;
const tick = { fontSize: 11, fill: slds.muted };
const tooltipStyle = { fontSize: 12, borderRadius: 4, border: `1px solid ${slds.lineStrong}`, boxShadow: "none", background: slds.card };
const legendStyle = { fontSize: 11 };
const margin = { top: 12, right: 16, left: 0, bottom: 4 };
const color = (i: number) => CATEGORICAL[i % CATEGORICAL.length];
/** text colour that reads on a fill: ink on the light greys, white on the dark ones */
const inkOn = (hex: string) => {
  const n = parseInt(hex.slice(1), 16);
  const lum = (0.299 * ((n >> 16) & 255) + 0.587 * ((n >> 8) & 255) + 0.114 * (n & 255)) / 255;
  return lum > 0.6 ? slds.text : "#fff";
};
type TipValue = number | string | ReadonlyArray<number | string>;
const fmtTip = (v: TipValue) => fmt(Number(v));

/** Legacy payloads: the backend sorts by value; time-like labels (and any line) read in label order. */
function ordered(series: Series[], line: boolean): Series[] {
  const timeLike = series.length > 0 && series.every((s) => DATE_LIKE.test(s.label));
  if (!line && !timeLike) return series;
  return [...series].sort((a, b) => a.label.localeCompare(b.label));
}

/** Old `series` → the §68.2 shape with one series, so every drawing reads one input. */
function fromLegacy(viz: Viz, series: Series[], name: string): ChartOut {
  const s = ordered(series, viz === "line" || viz === "area" || viz === "sparkline");
  return { type: viz, categories: s.map((x) => x.label), series: [{ name, values: s.map((x) => x.value) }], total: s.reduce((a, x) => a + x.value, 0) };
}

type Row = Record<string, string | number | null>;

/** categories × series → recharts rows; series keys are positional so a series named "label" cannot collide */
function toRows(chart: ChartOut): Row[] {
  const cats = chart.categories ?? [];
  const series = chart.series ?? [];
  return cats.map((c, i) => {
    const r: Row = { label: c };
    series.forEach((s, k) => {
      r[`s${k}`] = s.values[i] ?? null;
    });
    return r;
  });
}

const sKey = (k: number) => `s${k}`;

/** Container size for the hand-drawn SVG (heatmap). */
function useSize<T extends HTMLElement>() {
  const ref = useRef<T | null>(null);
  const [size, setSize] = useState({ w: 0, h: 0 });
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const read = () => setSize({ w: el.clientWidth, h: el.clientHeight });
    read();
    const ro = new ResizeObserver(read);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return { ref, ...size };
}

// ----------------------------------------------------------------- drawings

/** ResponsiveContainer clones its direct child with the measured width and
 * height; every drawing takes them and puts them on its recharts root, or the
 * chart has no size and draws nothing. */
type Sized = { width?: number; height?: number };

/** Axis ticks: compact numbers (1.2M) so a wide value never clips the gutter. */
const compact = new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 });
const axisFmt = (v: number) => compact.format(v);

function Cartesian({ viz, chart, cfg, width, height }: { viz: Viz; chart: ChartOut; cfg: Worksheet["chart"] } & Sized) {
  const rows = toRows(chart);
  const series = chart.series ?? [];
  const horizontal = viz === "barh";
  const stacked = cfg?.stacked ?? "none";
  const percent = stacked === "percent";
  const stackId = stacked !== "none" ? "a" : undefined;
  const hasSecondary = !horizontal && series.some((s) => s.axis === "secondary");
  const kindOf = (s: ChartSeries): "bar" | "line" | "area" => {
    if (viz === "combo") return s.kind ?? "bar";
    if (viz === "line") return s.kind === "area" ? "area" : "line";
    if (viz === "area") return s.kind === "line" ? "line" : "area";
    return "bar";
  };
  const valueFmt = (v: number) => (percent ? `${fmt(v)}%` : fmt(v));
  const axisValueFmt = (v: number) => (percent ? `${axisFmt(v)}%` : axisFmt(v));
  const domain: [number, number] | undefined = percent ? [0, 100] : undefined;
  // a count axis stays on whole numbers (1, 2, 3), never 0.3 / 0.5 / 0.8
  const ints = series.every((s) => s.values.every((v) => v === null || v === undefined || Number.isInteger(v)));
  return (
    <ComposedChart width={width} height={height} data={rows} margin={margin} layout={horizontal ? "vertical" : "horizontal"} barCategoryGap="25%">
      <CartesianGrid vertical={horizontal} horizontal={!horizontal} stroke={slds.line} />
      {horizontal ? (
        <XAxis type="number" tick={tick} tickLine={false} axisLine={false} tickFormatter={axisValueFmt} domain={domain} allowDecimals={!ints} />
      ) : (
        <XAxis dataKey="label" tick={tick} tickLine={false} axisLine={{ stroke: slds.lineStrong }} interval="preserveStartEnd" minTickGap={8} />
      )}
      {horizontal ? (
        <YAxis type="category" dataKey="label" tick={tick} tickLine={false} axisLine={{ stroke: slds.lineStrong }} width={110} interval={0} />
      ) : (
        <YAxis yAxisId="left" width={64} tick={tick} tickLine={false} axisLine={false} tickFormatter={axisValueFmt} domain={domain} allowDecimals={!ints} />
      )}
      {hasSecondary ? <YAxis yAxisId="right" orientation="right" width={64} tick={tick} tickLine={false} axisLine={false} tickFormatter={axisFmt} /> : null}
      <Tooltip formatter={(v: TipValue) => valueFmt(Number(v))} contentStyle={tooltipStyle} cursor={{ fill: slds.canvas, stroke: slds.lineStrong }} />
      {series.length > 1 ? <Legend wrapperStyle={legendStyle} iconSize={8} /> : null}
      {series.map((s, k) => {
        const c = color(k);
        const axisId = horizontal ? undefined : s.axis === "secondary" && hasSecondary ? "right" : "left";
        switch (kindOf(s)) {
          case "line":
            return (
              <Line
                key={k}
                yAxisId={axisId}
                type="linear"
                dataKey={sKey(k)}
                name={s.name}
                stroke={c}
                strokeWidth={2}
                dot={false}
                activeDot={{ r: 5 }}
                isAnimationActive={false}
                connectNulls
              />
            );
          case "area":
            return (
              <Area
                key={k}
                yAxisId={axisId}
                type="linear"
                dataKey={sKey(k)}
                name={s.name}
                stackId={stackId}
                stroke={c}
                fill={c}
                fillOpacity={0.1}
                strokeWidth={2}
                isAnimationActive={false}
                connectNulls
              />
            );
          default:
            return (
              <Bar
                key={k}
                yAxisId={axisId}
                dataKey={sKey(k)}
                name={s.name}
                stackId={stackId}
                fill={c}
                radius={0}
                maxBarSize={40}
                isAnimationActive={false}
              />
            );
        }
      })}
    </ComposedChart>
  );
}

function PieDonut({ viz, chart, width, height }: { viz: Viz; chart: ChartOut } & Sized) {
  const cats = chart.categories ?? [];
  const s = chart.series?.[0];
  const data = cats.map((c, i) => ({ name: c, value: Number(s?.values[i] ?? 0) }));
  return (
    <PieChart width={width} height={height} margin={margin}>
      <Tooltip formatter={fmtTip} contentStyle={tooltipStyle} />
      <Legend wrapperStyle={legendStyle} iconSize={8} layout="vertical" verticalAlign="middle" align="right" />
      <Pie
        data={data}
        dataKey="value"
        nameKey="name"
        cx="40%"
        innerRadius={viz === "donut" ? "55%" : 0}
        outerRadius="85%"
        paddingAngle={viz === "donut" ? 2 : 0}
        stroke={slds.card}
        isAnimationActive={false}
      >
        {data.map((_, i) => (
          <Cell key={i} fill={color(i)} />
        ))}
      </Pie>
    </PieChart>
  );
}

function ScatterBubble({ viz, chart, cfg, width, height }: { viz: Viz; chart: ChartOut; cfg: Worksheet["chart"] } & Sized) {
  const points = chart.points ?? [];
  const numericX = points.every((p) => typeof p.x === "number");
  return (
    <ScatterChart width={width} height={height} margin={{ ...margin, left: 4 }}>
      <CartesianGrid stroke={slds.line} />
      <XAxis
        dataKey="x"
        type={numericX ? "number" : "category"}
        name={cfg?.x ?? "x"}
        tick={tick}
        tickLine={false}
        axisLine={{ stroke: slds.lineStrong }}
        tickFormatter={numericX ? (v: number) => fmt(v) : undefined}
      />
      <YAxis dataKey="y" type="number" name={cfg?.y ?? "y"} tick={tick} tickLine={false} axisLine={false} width={64} tickFormatter={axisFmt} />
      {viz === "bubble" ? <ZAxis dataKey="size" type="number" name={cfg?.size ?? "size"} range={[30, 500]} /> : <ZAxis range={[30, 30]} />}
      <Tooltip
        formatter={(v: TipValue) => (typeof v === "number" ? fmt(v) : String(v))}
        contentStyle={tooltipStyle}
        cursor={{ strokeDasharray: "3 3", stroke: slds.lineStrong }}
      />
      <Scatter data={points} fill={color(0)} fillOpacity={viz === "bubble" ? 0.55 : 0.8} isAnimationActive={false} />
    </ScatterChart>
  );
}

interface StepRow {
  label: string;
  base: number;
  delta: number;
  signed: number;
  end: number;
  fill: string;
}

function WaterfallTip({ active, payload }: { active?: boolean; payload?: { payload?: StepRow }[] }) {
  const { t } = useTranslation("workbooks");
  const p = payload?.[0]?.payload;
  if (!active || !p) return null;
  return (
    <div style={{ ...tooltipStyle, background: slds.card, padding: "6px 10px" }}>
      <div style={{ fontWeight: 600 }}>{p.label}</div>
      <div>
        {t("widgets.delta")}: {p.signed > 0 ? "+" : ""}
        {fmt(p.signed)}
      </div>
      <div>
        {t("widgets.runningTotal")}: {fmt(p.end)}
      </div>
    </div>
  );
}

function Waterfall({ chart, width, height }: { chart: ChartOut } & Sized) {
  const rows: StepRow[] = (chart.steps ?? []).map((s) => ({
    label: s.label,
    base: Math.min(s.start, s.end),
    delta: Math.abs(s.end - s.start),
    signed: s.delta,
    end: s.end,
    // a step that starts from zero is an opening or running total; the others are coloured by direction
    fill: s.start === 0 ? slds.brand : s.delta >= 0 ? slds.success : slds.error,
  }));
  return (
    <ComposedChart width={width} height={height} data={rows} margin={margin} barCategoryGap="25%">
      <CartesianGrid vertical={false} stroke={slds.line} />
      <XAxis dataKey="label" tick={tick} tickLine={false} axisLine={{ stroke: slds.lineStrong }} interval="preserveStartEnd" minTickGap={8} />
      <YAxis tick={tick} tickLine={false} axisLine={false} width={64} tickFormatter={axisFmt} />
      <Tooltip content={<WaterfallTip />} cursor={{ fill: slds.canvas }} />
      <Bar dataKey="base" stackId="w" fill="transparent" isAnimationActive={false} />
      <Bar dataKey="delta" stackId="w" maxBarSize={40} isAnimationActive={false}>
        {rows.map((r, i) => (
          <Cell key={i} fill={r.fill} />
        ))}
      </Bar>
    </ComposedChart>
  );
}

function FunnelDrawing({ chart, width, height }: { chart: ChartOut } & Sized) {
  const cats = chart.categories ?? [];
  const s = chart.series?.[0];
  const data = cats.map((c, i) => ({ name: c, value: Number(s?.values[i] ?? 0), fill: color(i) }));
  return (
    <FunnelChart width={width} height={height} margin={{ top: 8, right: 120, left: 8, bottom: 8 }}>
      <Tooltip formatter={fmtTip} contentStyle={tooltipStyle} />
      <Funnel dataKey="value" nameKey="name" data={data} isAnimationActive={false} stroke={slds.card}>
        <LabelList position="right" dataKey="name" fill={slds.text2} stroke="none" fontSize={11} />
      </Funnel>
    </FunnelChart>
  );
}

interface TreeNodeProps {
  x?: number;
  y?: number;
  width?: number;
  height?: number;
  depth?: number;
  name?: string;
  value?: number;
  fill?: string;
}

function TreeCell(props: TreeNodeProps) {
  const { x = 0, y = 0, width = 0, height = 0, depth = 0, name, value, fill } = props;
  if (depth === 0) return <g />;
  const showText = width > 44 && height > 22;
  return (
    <g>
      <title>{`${name ?? ""}: ${fmt(value ?? 0)}`}</title>
      <rect x={x} y={y} width={width} height={height} fill={fill ?? color(0)} fillOpacity={depth === 1 ? 0.9 : 0.75} stroke={slds.card} strokeWidth={2} />
      {showText ? (
        <text x={x + 6} y={y + 15} fill={inkOn(fill ?? color(0))} fontSize={11} style={{ pointerEvents: "none" }}>
          {name}
        </text>
      ) : null}
    </g>
  );
}

interface TreeDatum {
  name: string;
  value?: number;
  fill: string;
  children?: TreeDatum[];
}

function TreemapDrawing({ chart, width, height }: { chart: ChartOut } & Sized) {
  const nodes = chart.tree ?? [];
  const data = useMemo<TreeDatum[]>(() => {
    const roots = nodes.filter((n) => !n.parent);
    const leaves = nodes.filter((n) => !!n.parent);
    if (!leaves.length) return roots.map((n, i) => ({ name: n.name, value: n.value, fill: color(i) }));
    const byParent = new Map<string, TreeDatum[]>();
    leaves.forEach((l) => {
      const p = l.parent as string;
      const list = byParent.get(p) ?? [];
      list.push({ name: l.name, value: l.value, fill: "" });
      byParent.set(p, list);
    });
    const parentNames = roots.length ? roots.map((r) => r.name) : Array.from(byParent.keys());
    return parentNames.map((p, i) => ({
      name: p,
      fill: color(i),
      children: (byParent.get(p) ?? []).map((c) => ({ ...c, fill: color(i) })),
    }));
  }, [nodes]);
  return (
    <Treemap width={width} height={height} data={data} dataKey="value" nameKey="name" aspectRatio={4 / 3} stroke={slds.card} isAnimationActive={false} content={<TreeCell />}>
      <Tooltip formatter={fmtTip} contentStyle={tooltipStyle} />
    </Treemap>
  );
}

function RadarDrawing({ chart, width, height }: { chart: ChartOut } & Sized) {
  const rows = toRows(chart);
  const series = chart.series ?? [];
  return (
    <RadarChart width={width} height={height} data={rows} margin={margin} outerRadius="75%">
      <PolarGrid stroke={slds.line} />
      <PolarAngleAxis dataKey="label" tick={tick} />
      <PolarRadiusAxis tick={tick} axisLine={false} tickFormatter={axisFmt} />
      <Tooltip formatter={fmtTip} contentStyle={tooltipStyle} />
      {series.length > 1 ? <Legend wrapperStyle={legendStyle} iconSize={8} /> : null}
      {series.map((s, k) => (
        <Radar key={k} dataKey={sKey(k)} name={s.name} stroke={color(k)} fill={color(k)} fillOpacity={0.12} strokeWidth={2} isAnimationActive={false} />
      ))}
    </RadarChart>
  );
}

function Histogram({ chart, width, height }: { chart: ChartOut } & Sized) {
  const { t } = useTranslation("workbooks");
  const rows = (chart.bins ?? []).map((b) => ({ label: `${fmt(b.from)} – ${fmt(b.to)}`, count: b.count }));
  return (
    <ComposedChart width={width} height={height} data={rows} margin={margin} barCategoryGap="4%">
      <CartesianGrid vertical={false} stroke={slds.line} />
      <XAxis dataKey="label" tick={tick} tickLine={false} axisLine={{ stroke: slds.lineStrong }} interval="preserveStartEnd" minTickGap={8} />
      <YAxis tick={tick} tickLine={false} axisLine={false} width={64} tickFormatter={axisFmt} allowDecimals={false} />
      <Tooltip formatter={fmtTip} contentStyle={tooltipStyle} cursor={{ fill: slds.canvas }} />
      <Bar dataKey="count" name={t("widgets.count")} fill={color(0)} isAnimationActive={false} />
    </ComposedChart>
  );
}

function Gauge({ chart, cfg }: { chart: ChartOut; cfg: Worksheet["chart"] }) {
  const { t } = useTranslation("workbooks");
  const value = Number(chart.series?.[0]?.values[0] ?? chart.total ?? 0);
  const target = chart.target ?? cfg?.target ?? null;
  const max = target && target > 0 ? Math.max(target, value) : Math.max(value * 1.25, 1);
  const pct = target && target > 0 ? Math.round((value / target) * 1000) / 10 : null;
  const fill = pct === null ? slds.brand : pct >= 100 ? slds.success : pct >= 80 ? slds.warning : slds.error;
  return (
    <div style={{ position: "relative", width: "100%", height: "100%" }}>
      <ResponsiveContainer width="100%" height="100%">
        <RadialBarChart data={[{ name: "value", value, fill }]} innerRadius="70%" outerRadius="100%" startAngle={180} endAngle={0} cx="50%" cy="75%" barSize={18}>
          <PolarAngleAxis type="number" domain={[0, max]} angleAxisId={0} tick={false} />
          <RadialBar dataKey="value" background={{ fill: slds.canvas }} cornerRadius={0} isAnimationActive={false} />
        </RadialBarChart>
      </ResponsiveContainer>
      <div style={{ position: "absolute", left: 0, right: 0, top: "48%", textAlign: "center", pointerEvents: "none" }}>
        <div style={{ fontSize: 26, fontWeight: 400, lineHeight: 1.1, fontVariantNumeric: "tabular-nums" }}>{fmt(value)}</div>
        {target !== null ? (
          <div style={{ fontSize: 12, color: slds.muted, marginTop: 4 }}>
            {t("widgets.targetOf", { target: fmt(target) })}
            {pct !== null ? ` · ${t("widgets.attainment", { pct: fmt(pct) })}` : ""}
          </div>
        ) : null}
      </div>
    </div>
  );
}

/** Interpolate the brand hue from its soft tint to its full colour (single-hue sequential scale). */
function heat(t: number): string {
  const a = [0xee, 0xf4, 0xff]; // slds.brandSoft
  const b = [0x01, 0x76, 0xd3]; // slds.brand
  const k = Math.max(0, Math.min(1, t));
  const c = a.map((x, i) => Math.round(x + (b[i] - x) * k));
  return `rgb(${c[0]},${c[1]},${c[2]})`;
}

function Heatmap({ chart }: { chart: ChartOut }) {
  const { ref, w, h } = useSize<HTMLDivElement>();
  const m = chart.matrix;
  if (!m || !m.rows.length || !m.cols.length) return null;
  const flat = m.values.flat().filter((v): v is number => typeof v === "number");
  const lo = flat.length ? Math.min(...flat) : 0;
  const hi = flat.length ? Math.max(...flat) : 1;
  const span = hi - lo || 1;
  const labelW = Math.min(120, Math.max(48, Math.round(w * 0.22)));
  const headH = 22;
  const cw = Math.max(1, (w - labelW) / m.cols.length);
  const ch = Math.max(1, (h - headH) / m.rows.length);
  const showText = cw >= 40 && ch >= 16;
  return (
    <div ref={ref} style={{ width: "100%", height: "100%" }}>
      {w > 0 && h > 0 ? (
        <svg width={w} height={h} style={{ display: "block" }}>
          {m.cols.map((c, j) => (
            <text key={j} x={labelW + j * cw + cw / 2} y={headH - 7} textAnchor="middle" fontSize={11} fill={slds.muted}>
              {cw >= 28 ? c : ""}
            </text>
          ))}
          {m.rows.map((r, i) => (
            <g key={i}>
              <text x={labelW - 6} y={headH + i * ch + ch / 2 + 4} textAnchor="end" fontSize={11} fill={slds.text2}>
                {r.length > 14 ? `${r.slice(0, 13)}…` : r}
              </text>
              {m.cols.map((c, j) => {
                const v = m.values[i]?.[j];
                const has = typeof v === "number";
                const k = has ? (v - lo) / span : 0;
                return (
                  <g key={j}>
                    <rect x={labelW + j * cw} y={headH + i * ch} width={cw} height={ch} fill={has ? heat(k) : slds.canvas} stroke={slds.card} strokeWidth={1}>
                      <title>{`${r} × ${c}: ${has ? fmt(v) : "–"}`}</title>
                    </rect>
                    {showText && has ? (
                      <text
                        x={labelW + j * cw + cw / 2}
                        y={headH + i * ch + ch / 2 + 4}
                        textAnchor="middle"
                        fontSize={11}
                        fill={k > 0.55 ? "#fff" : slds.text2}
                        style={{ pointerEvents: "none" }}
                      >
                        {fmt(v)}
                      </text>
                    ) : null}
                  </g>
                );
              })}
            </g>
          ))}
        </svg>
      ) : null}
    </div>
  );
}

function Sparkline({ chart, width, height }: { chart: ChartOut } & Sized) {
  const rows = toRows(chart);
  const series = chart.series ?? [];
  return (
    <LineChart width={width} height={height} data={rows} margin={{ top: 8, right: 8, left: 8, bottom: 8 }}>
      <Tooltip formatter={fmtTip} contentStyle={tooltipStyle} labelStyle={{ color: slds.muted }} />
      {series.map((s, k) => (
        <Line key={k} type="linear" dataKey={sKey(k)} name={s.name} stroke={color(k)} strokeWidth={2} dot={false} activeDot={{ r: 4 }} isAnimationActive={false} connectNulls />
      ))}
    </LineChart>
  );
}

// ------------------------------------------------------------------ widget

/** Does this payload have anything to draw for the given type? */
function hasData(viz: Viz, chart: ChartOut): boolean {
  switch (viz) {
    case "scatter":
    case "bubble":
      return !!chart.points?.length;
    case "waterfall":
      return !!chart.steps?.length;
    case "histogram":
      return !!chart.bins?.length;
    case "treemap":
      return !!chart.tree?.length;
    case "heatmap":
      return !!(chart.matrix?.rows.length && chart.matrix.cols.length);
    case "gauge":
      return !!chart.series?.length || typeof chart.total === "number";
    default:
      return !!chart.categories?.length && !!chart.series?.length;
  }
}

export default function ChartWidget({ ws, sid, refreshKey, preset }: Props) {
  const { t } = useTranslation("workbooks");
  const run = useRun(ws, sid, refreshKey, preset);
  const viz: Viz = ws.viz ?? "bar";
  const legacyName = ws.measure ? t("widgets.aggLabel", { col: ws.measure, agg: aggLabel(ws.agg) }) : t("widgets.count");
  const chart = useMemo<ChartOut | null>(() => {
    if (!run.out) return null;
    if (run.out.chart) return run.out.chart;
    return fromLegacy(viz, run.out.series ?? [], legacyName);
  }, [run.out, viz, legacyName]);

  const msg = runMessage(run);
  if (msg) return <div className="ds-widget-msg">{msg}</div>;
  if (!chart || !hasData(viz, chart)) return <div className="ds-widget-msg">{t("widgets.noSeries")}</div>;

  let body: ReactElement;
  switch (viz) {
    case "gauge":
      body = <Gauge chart={chart} cfg={ws.chart} />;
      break;
    case "heatmap":
      body = <Heatmap chart={chart} />;
      break;
    default: {
      let drawing: ReactElement;
      switch (viz) {
        case "pie":
        case "donut":
          drawing = <PieDonut viz={viz} chart={chart} />;
          break;
        case "scatter":
        case "bubble":
          drawing = <ScatterBubble viz={viz} chart={chart} cfg={ws.chart} />;
          break;
        case "waterfall":
          drawing = <Waterfall chart={chart} />;
          break;
        case "funnel":
          drawing = <FunnelDrawing chart={chart} />;
          break;
        case "treemap":
          drawing = <TreemapDrawing chart={chart} />;
          break;
        case "radar":
          drawing = <RadarDrawing chart={chart} />;
          break;
        case "histogram":
          drawing = <Histogram chart={chart} />;
          break;
        case "sparkline":
          drawing = <Sparkline chart={chart} />;
          break;
        default:
          drawing = <Cartesian viz={viz} chart={chart} cfg={ws.chart} />;
      }
      body = (
        <ResponsiveContainer width="100%" height="100%">
          {drawing}
        </ResponsiveContainer>
      );
    }
  }

  return (
    <div className="ds-widget-fill" style={{ opacity: run.loading ? 0.6 : 1, padding: "4px 4px 0 0", display: "flex", flexDirection: "column" }}>
      <div style={{ flex: 1, minHeight: 0 }}>{body}</div>
      {chart.truncated ? <div className="ds-widget-foot">{t("widgets.truncated")}</div> : null}
    </div>
  );
}
