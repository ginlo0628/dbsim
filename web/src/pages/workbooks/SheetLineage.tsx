/* Data lineage of one worksheet (CONTRACTS.md §82): every object its numbers
 * pass through, from the stored tables on the left to the worksheet on the
 * right, and under the graph the same path spelled out step by step with the
 * configured operation of each layer (source, join, filter, group, SQL, pivot).
 * It is read from the configuration (GET /api/worksheets/{id}/lineage); nothing
 * is recalculated. Text comes from the "workbooks" dictionary (lineage.*).
 */
import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, Drawer, Empty, Spin, Tag, Typography } from "antd";
import { Controls, Handle, MarkerType, Position, ReactFlow, ReactFlowProvider, type Edge, type Node, type NodeProps, type NodeTypes } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import dagre from "@dagrejs/dagre";
import { api, errorText, type SheetLineageNode, type SheetLineageOp, type SheetLineageOut, type Worksheet } from "../../api";
import { slds } from "../../app/theme";
import { pickLabel } from "../../i18n";
import { joinModeLabel, joinTypeLabel } from "./TableSheet";
import { aggLabel } from "./useWorkbooks";
import "./workbooks.css";

const NODE_W = 232;
const NODE_H = 84;

const KIND_COLOR: Record<SheetLineageNode["kind"], string | undefined> = {
  table: "default",
  usertable: "geekblue",
  derived: "gold",
  worksheet: "blue",
  engine: "purple",
  unknown: "red",
};

/** the display name of a node, and the wire name under it when they differ */
function nodeNames(n: SheetLineageNode, engineName: string): { title: string; code: string } {
  if (n.kind === "engine") return { title: engineName, code: "" };
  const code = n.kind === "usertable" ? n.table ?? n.id : n.kind === "worksheet" ? "" : n.kind === "unknown" ? "" : n.id;
  const title = pickLabel(n.name) || code || n.id;
  return { title, code: title === code ? "" : code };
}

interface FlowData extends Record<string, unknown> {
  n: SheetLineageNode;
  title: string;
  code: string;
  tag: string;
  sub: string;
  isRoot: boolean;
  active: boolean;
  onPick: (id: string) => void;
}
type FlowNode = Node<FlowData, "lin">;

function LinNode({ data }: NodeProps<FlowNode>) {
  return (
    <div
      className={`ds-slin-node ds-slin-node--${data.n.kind}${data.isRoot ? " is-root" : ""}${data.active ? " is-active" : ""}`}
      onClick={() => data.onPick(data.n.id)}
      title={data.code || data.title}
    >
      <Handle type="target" position={Position.Left} className="ds-net-handle" />
      <div className="ds-slin-node__top">
        <Tag color={KIND_COLOR[data.n.kind]} style={{ marginInlineEnd: 0 }}>
          {data.tag}
        </Tag>
        <span className="ds-slin-node__sub">{data.sub}</span>
      </div>
      <div className="ds-slin-node__title">{data.title}</div>
      {data.code ? <div className="ds-slin-node__code">{data.code}</div> : null}
      <Handle type="source" position={Position.Right} className="ds-net-handle" />
    </div>
  );
}
const nodeTypes: NodeTypes = { lin: LinNode };

interface Props {
  open: boolean;
  ws: Worksheet | null;
  onClose: () => void;
}

export default function SheetLineage(props: Props) {
  return (
    <ReactFlowProvider>
      <Inner {...props} />
    </ReactFlowProvider>
  );
}

function Inner({ open, ws, onClose }: Props) {
  const { t } = useTranslation("workbooks");
  const [out, setOut] = useState<SheetLineageOut | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [pick, setPick] = useState<string | null>(null);
  const wid = ws?.id;

  useEffect(() => {
    if (!open || !wid) return;
    const ac = new AbortController();
    setBusy(true);
    setOut(null);
    setErr(null);
    setPick(null);
    api
      .worksheetLineage(wid, ac.signal)
      .then((d) => setOut(d))
      .catch((e) => {
        if (!ac.signal.aborted) setErr(errorText(e));
      })
      .finally(() => {
        if (!ac.signal.aborted) setBusy(false);
      });
    return () => ac.abort();
  }, [open, wid]);

  const byId = useMemo(() => new Map((out?.nodes ?? []).map((n) => [n.id, n])), [out]);
  const engineName = t("lineage.kind.engine");
  const nameOf = (id: string): string => {
    const n = byId.get(id);
    return n ? nodeNames(n, engineName).title : id;
  };
  /** a table name as an operation mentions it: the display name, with the wire name when it adds something */
  const tableText = (raw: string): string => {
    const n = byId.get(raw) ?? byId.get(`ut:${raw}`) ?? byId.get(`?:${raw}`);
    if (!n) return raw;
    const { title, code } = nodeNames(n, engineName);
    return code ? `${title} (${code})` : title;
  };
  const subOf = (n: SheetLineageNode): string => {
    if (n.kind === "worksheet") return t(`editor.kinds.${n.sheet_kind ?? "table"}`, { defaultValue: n.sheet_kind ?? "" });
    if (n.kind === "table") return t(`lineage.layer.${n.layer ?? "input"}`, { defaultValue: n.layer ?? "" });
    if (n.kind === "derived") return t(`lineage.refreshShort.${n.refresh ?? "auto"}`);
    if (n.kind === "usertable") return t("lineage.columns", { n: n.columns.length });
    return "";
  };

  const opText = (o: SheetLineageOp): string => {
    switch (o.op) {
      case "source":
        return t("lineage.op.source", { table: tableText(o.table) });
      case "join": {
        const pairs = o.on.map(([l, r]) => `${l} = ${r}`).join(", ");
        const base = t("lineage.op.join", { type: joinTypeLabel(o.type), table: tableText(o.table), pairs, mode: joinModeLabel(o.mode) });
        const cols = [...o.columns, ...o.aggregates.map((a) => `${aggLabel(a.agg)}(${a.col ?? "*"})`)];
        return cols.length ? `${base}; ${t("lineage.op.joinCols", { cols: cols.join(", ") })}` : base;
      }
      case "filter": {
        const parts = o.where.map((w) => `${w.col} ${t(`editor.ops.${w.op}`, { defaultValue: w.op })}${w.value === null || w.value === undefined || w.value === "" ? "" : ` ${Array.isArray(w.value) ? w.value.join(", ") : String(w.value)}`}`);
        if (o.q) parts.push(t("lineage.op.search", { q: o.q }));
        return t("lineage.op.filter", { text: parts.join(t("lineage.and")) });
      }
      case "group": {
        const aggs = o.aggregates.map((a) => `${aggLabel(a.agg ?? "sum")}(${a.col ?? "*"})${a.as ? ` → ${a.as}` : ""}`);
        const base = t("lineage.op.group", { by: o.by.join(", ") });
        return aggs.length ? `${base}; ${t("lineage.op.aggs", { aggs: aggs.join(", ") })}` : base;
      }
      case "select":
        return t("lineage.op.select", { cols: o.columns.map((c) => (c.as && c.as !== c.col ? `${c.col} → ${c.as}` : c.col)).join(", ") });
      case "sql":
        return o.tables.length ? t("lineage.op.sql", { tables: o.tables.join(", ") }) : t("lineage.op.sqlNone");
      case "pivot": {
        const values = o.values.map((v) => `${aggLabel(v.agg)}(${v.col})`).join(", ");
        return o.cols.length
          ? t("lineage.op.pivot", { rows: o.rows.join(", "), cols: o.cols.join(", "), values })
          : t("lineage.op.pivotNoCols", { rows: o.rows.join(", "), values });
      }
      case "chart":
        return t("lineage.op.chart", { viz: t(`editor.viz.${o.viz}`, { defaultValue: o.viz }) });
      case "engine":
        return t("lineage.op.engine", { view: t(`editor.kinds.${o.view}`, { defaultValue: o.view }) });
      default:
        return "";
    }
  };

  const flow = useMemo(() => {
    if (!out) return { nodes: [] as FlowNode[], edges: [] as Edge[], height: 0 };
    const g = new dagre.graphlib.Graph();
    g.setGraph({ rankdir: "LR", nodesep: 18, ranksep: 64, marginx: 12, marginy: 12 });
    g.setDefaultEdgeLabel(() => ({}));
    out.nodes.forEach((n) => g.setNode(n.id, { width: NODE_W, height: NODE_H }));
    out.edges.forEach((e) => {
      if (e.role !== "writeback") g.setEdge(e.from, e.to);
    });
    dagre.layout(g);
    let maxY = 0;
    const nodes: FlowNode[] = out.nodes.map((n) => {
      const p = g.node(n.id);
      maxY = Math.max(maxY, p.y + NODE_H / 2);
      const { title, code } = nodeNames(n, engineName);
      return {
        id: n.id,
        type: "lin",
        position: { x: p.x - NODE_W / 2, y: p.y - NODE_H / 2 },
        data: { n, title, code, tag: t(`lineage.kind.${n.kind}`), sub: subOf(n), isRoot: n.id === out.root, active: pick === n.id, onPick: (id: string) => setPick((cur) => (cur === id ? null : id)) },
        draggable: false,
      };
    });
    const edges: Edge[] = out.edges.map((e, i) => {
      const wb = e.role === "writeback";
      const hot = pick !== null && (e.from === pick || e.to === pick);
      const color = wb ? slds.warning : hot ? slds.brand : slds.lineStrong;
      return {
        id: `e${i}`,
        source: e.from,
        target: e.to,
        label: wb ? t("lineage.edge.writeback") : e.role === "join" ? t("lineage.edge.join") : e.ref ? t("lineage.edge.ref") : undefined,
        animated: wb,
        style: { stroke: color, strokeWidth: hot ? 2 : 1.25, strokeDasharray: wb ? "5 4" : undefined },
        markerEnd: { type: MarkerType.ArrowClosed, color, width: 16, height: 16 },
        labelBgPadding: [4, 2] as [number, number],
        labelBgStyle: { fill: slds.card },
        labelStyle: { fontSize: 11, fill: slds.text2 },
      };
    });
    return { nodes, edges, height: Math.min(640, Math.max(190, maxY + 28)) };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [out, pick, t]);

  const stored = (out?.nodes ?? []).filter((n) => n.level === 0 && n.kind !== "worksheet");
  const steps = (out?.nodes ?? []).filter((n) => n.level > 0);
  const refRead = out?.edges.some((e) => e.ref) ?? false;

  return (
    <Drawer
      open={open}
      onClose={onClose}
      width="min(1080px, 96vw)"
      title={t("lineage.title", { name: ws?.name ?? "" })}
      destroyOnClose
      styles={{ body: { padding: 0, background: "var(--ds-canvas)" } }}
    >
      {busy ? (
        <div style={{ padding: 64, textAlign: "center" }}>
          <Spin />
        </div>
      ) : null}
      {err ? <Alert type="warning" showIcon message={err} style={{ margin: 16 }} /> : null}
      {out ? (
        <div className="ds-slin">
          <div className="ds-slin__summary">
            <div className="ds-slin__mode">
              <Tag color={out.mode === "composed" ? "orange" : out.mode === "direct" ? "green" : "purple"} style={{ fontSize: 13, padding: "2px 10px" }}>
                {out.mode === "composed" ? t("lineage.tagComposed", { n: out.depth }) : t(`lineage.mode.${out.mode}`)}
              </Tag>
              <span>{t(`lineage.modeText.${out.mode}`, { sources: out.sources.length, layers: out.depth, mid: out.intermediates.length })}</span>
            </div>
            <dl className="ds-slin__stats">
              <div>
                <dt>{t("lineage.stat.sources")}</dt>
                <dd>{out.sources.length}</dd>
              </div>
              <div>
                <dt>{t("lineage.stat.intermediates")}</dt>
                <dd>{out.intermediates.length}</dd>
              </div>
              <div>
                <dt>{t("lineage.stat.layers")}</dt>
                <dd>{out.depth}</dd>
              </div>
            </dl>
            {out.writes.length ? (
              <Alert
                type="info"
                showIcon
                message={t("lineage.writeback", { targets: out.writes.map((w) => (w.column ? `${w.table}.${w.column}` : w.table)).join(", ") })}
                style={{ marginTop: 12 }}
              />
            ) : null}
          </div>

          <section className="ds-slin__block">
            <h3>{t("lineage.graphTitle")}</h3>
            <p className="ds-slin__hint">{t("lineage.graphHint")}</p>
            <div className="ds-net ds-slin__graph" style={{ height: flow.height }}>
              <ReactFlow
                nodes={flow.nodes}
                edges={flow.edges}
                nodeTypes={nodeTypes}
                fitView
                fitViewOptions={{ padding: 0.08, maxZoom: 1 }}
                minZoom={0.2}
                maxZoom={1.5}
                nodesDraggable={false}
                nodesConnectable={false}
                elementsSelectable={false}
                edgesFocusable={false}
                zoomOnDoubleClick={false}
                zoomOnScroll={false}
                preventScrolling={false}
              >
                <Controls showInteractive={false} position="bottom-left" />
              </ReactFlow>
            </div>
          </section>

          <section className="ds-slin__block">
            <h3>{t("lineage.storedTitle")}</h3>
            <p className="ds-slin__hint">{t("lineage.storedHint")}</p>
            {stored.length ? (
              <ul className="ds-slin__stored">
                {stored.map((n) => {
                  const { title, code } = nodeNames(n, engineName);
                  return (
                    <li key={n.id} className={pick === n.id ? "is-active" : undefined} onClick={() => setPick((c) => (c === n.id ? null : n.id))}>
                      <Tag color={KIND_COLOR[n.kind]} style={{ marginInlineEnd: 0 }}>
                        {n.kind === "table" ? t(`lineage.layer.${n.layer ?? "input"}`, { defaultValue: t("lineage.kind.table") }) : t(`lineage.kind.${n.kind}`)}
                      </Tag>
                      <b>{title}</b>
                      {code ? <code>{code}</code> : null}
                      <span className="ds-slin__meta">
                        {n.kind === "engine"
                          ? t("lineage.engineHint")
                          : n.kind === "unknown"
                            ? t("lineage.unknown")
                            : [
                                t("lineage.columns", { n: n.columns.length }),
                                n.key?.length ? t("lineage.key", { key: n.key.join(" + ") }) : "",
                                n.layer === "calculated" ? t("lineage.calcHint") : "",
                              ]
                                .filter(Boolean)
                                .join(" · ")}
                      </span>
                    </li>
                  );
                })}
              </ul>
            ) : (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t("lineage.noSource")} />
            )}
            {refRead ? <p className="ds-slin__hint" style={{ marginTop: 8 }}>{t("lineage.refNote")}</p> : null}
          </section>

          <section className="ds-slin__block">
            <h3>{t("lineage.stepsTitle")}</h3>
            <ol className="ds-slin__steps">
              {steps.map((n, i) => {
                const { title, code } = nodeNames(n, engineName);
                const isRoot = n.id === out.root;
                return (
                  <li key={n.id} className={`${pick === n.id ? "is-active" : ""}${isRoot ? " is-root" : ""}`} onClick={() => setPick((c) => (c === n.id ? null : n.id))}>
                    <span className="ds-slin__no">{i + 1}</span>
                    <div className="ds-slin__step">
                      <div className="ds-slin__stephead">
                        <Tag color={KIND_COLOR[n.kind]} style={{ marginInlineEnd: 0 }}>
                          {t(`lineage.kind.${n.kind}`)}
                        </Tag>
                        <b>{title}</b>
                        {code ? <code>{code}</code> : null}
                        <span className="ds-slin__meta">
                          {[
                            n.kind === "worksheet" ? subOf(n) : "",
                            n.kind === "derived" ? t(`lineage.refresh.${n.refresh ?? "auto"}`) : "",
                            n.kind === "derived" && n.visible === false ? t("lineage.hidden") : "",
                            n.kind === "derived" && n.publish ? t("lineage.publish", { table: n.publish }) : "",
                            n.columns.length ? t("lineage.columns", { n: n.columns.length }) : "",
                          ]
                            .filter(Boolean)
                            .join(" · ")}
                        </span>
                      </div>
                      {n.ops.length ? (
                        <ul className="ds-slin__ops">
                          {n.ops.map((o, k) => (
                            <li key={k}>
                              <span className="ds-slin__opname">{t(`lineage.opName.${o.op}`)}</span>
                              <span>
                                {opText(o)}
                                {o.op === "sql" && o.ctes?.length ? (
                                  <ol className="ds-slin__ctes">
                                    {o.ctes.map((c) => (
                                      <li key={c.name}>
                                        <code>{c.name}</code> {c.reads.length ? t("lineage.cteReads", { tables: c.reads.join(", ") }) : t("lineage.cteNone")}
                                      </li>
                                    ))}
                                    <li>
                                      <b>{t("lineage.cteFinal")}</b> {o.final?.length ? t("lineage.cteReads", { tables: o.final.join(", ") }) : t("lineage.cteNone")}
                                    </li>
                                  </ol>
                                ) : null}
                              </span>
                            </li>
                          ))}
                        </ul>
                      ) : (
                        <div className="ds-slin__meta">{t("lineage.noOps")}</div>
                      )}
                      {isRoot && out.sql ? (
                        <details className="ds-slin__sql" onClick={(e) => e.stopPropagation()}>
                          <summary>{t("lineage.showSql")}</summary>
                          <Typography.Paragraph copyable={{ text: out.sql }} style={{ marginBottom: 0 }}>
                            <pre>{out.sql}</pre>
                          </Typography.Paragraph>
                        </details>
                      ) : null}
                    </div>
                  </li>
                );
              })}
            </ol>
            <p className="ds-slin__hint">{t("lineage.footnote", { name: nameOf(out.root) })}</p>
          </section>
        </div>
      ) : null}
    </Drawer>
  );
}
