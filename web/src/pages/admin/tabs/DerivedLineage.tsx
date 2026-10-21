/* Lineage of a derived table (CONTRACTS.md §67.8): every table behind it, laid
 * out upstream → downstream, with one row per column and an edge from each
 * column to the column it was made from. Clicking a column lights the whole
 * chain (its sources all the way up and everything built from it downstream)
 * and the strip under the graph spells the path out: result column ← what
 * happened ← upstream column … ← the base table's column.
 * Data is /api/derived/{id}/lineage (definition-level, nothing materialised).
 * All text comes from the "pages" dictionary (derived.lineage.*).
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, Drawer, Segmented, Spin } from "antd";
import { Controls, Handle, MarkerType, Position, ReactFlow, ReactFlowProvider, type Edge, type Node, type NodeProps, type NodeTypes } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import dagre from "@dagrejs/dagre";
import { api, type DerivedDef, type DerivedLineageOut, type Layer, type LineageDef, type TableMeta } from "../../../api";
import { slds } from "../../../app/theme";
import { joinModeLabel, joinTypeLabel } from "../../workbooks/TableSheet";
import { aggLabel, layerLabel, tableLabel } from "../../workbooks/useWorkbooks";
import { LoadError, useLoad } from "./common";
import "../../workbooks/workbooks.css";
import "../admin.css";

const NODE_W = 236;
const ROW_H = 22;
const HEAD_H = 46;
const LINE_H = 16;
const MORE_H = 20;

/** one column of one node; "*" is the node itself (a row count has no column) */
type ColKey = string;
const ck = (node: string, col: string | null): ColKey => `${node}::${col ?? "*"}`;
const handleOf = (col: string | null) => col ?? "*";

interface ColEdge {
  id: string;
  src: string;
  srcCol: string | null;
  dst: string;
  dstCol: string;
  via: string[];
}

interface LData extends Record<string, unknown> {
  id: string;
  kind: "table" | "derived";
  title: string;
  sub: string;
  recipe: string[];
  cols: string[];
  hidden: number;
  isRoot: boolean;
  selected: ColKey | null;
  hi: Set<ColKey> | null;
  onPick: (node: string, col: string) => void;
}
type LNode = Node<LData, "lineage">;

/** column → column edges of the whole graph, from the per-table lineage */
function columnEdges(out: DerivedLineageOut): ColEdge[] {
  const es: ColEdge[] = [];
  for (const [x, ln] of Object.entries(out.lineage)) {
    for (const c of ln.columns) {
      if (!c.from) continue;
      es.push({ id: `${ck(c.from.table, c.from.col)}->${ck(x, c.col)}`, src: c.from.table, srcCol: c.from.col, dst: x, dstCol: c.col, via: c.via });
    }
  }
  return es;
}

/** columns that take part somewhere: an edge end, a join key, a filter or group column */
function usedColumns(out: DerivedLineageOut, edges: ColEdge[]): Set<ColKey> {
  const used = new Set<ColKey>();
  edges.forEach((e) => {
    if (e.srcCol !== null) used.add(ck(e.src, e.srcCol));
    used.add(ck(e.dst, e.dstCol));
  });
  for (const ln of Object.values(out.lineage)) {
    ln.joins.forEach((j) => {
      j.on.forEach((p) => {
        used.add(ck(j.table, p.right));
        if (p.left_from) used.add(ck(p.left_from.table, p.left_from.col));
      });
    });
    ln.filter.where.forEach((w) => {
      if (w.from) used.add(ck(w.from.table, w.from.col));
    });
    ln.group_by.forEach((g) => {
      if (g.from) used.add(ck(g.from.table, g.from.col));
    });
  }
  return used;
}

/** everything connected to one column: upstream (its sources) and downstream (what is built from it) */
function related(sel: ColKey, edges: ColEdge[]): { cols: Set<ColKey>; edges: Set<string> } {
  const up = new Map<ColKey, ColEdge[]>();
  const down = new Map<ColKey, ColEdge[]>();
  edges.forEach((e) => {
    const s = ck(e.src, e.srcCol);
    const d = ck(e.dst, e.dstCol);
    up.set(d, [...(up.get(d) ?? []), e]);
    down.set(s, [...(down.get(s) ?? []), e]);
  });
  const cols = new Set<ColKey>([sel]);
  const hit = new Set<string>();
  const walk = (start: ColKey, dir: Map<ColKey, ColEdge[]>, next: (e: ColEdge) => ColKey) => {
    const queue = [start];
    while (queue.length) {
      const k = queue.shift() as ColKey;
      for (const e of dir.get(k) ?? []) {
        if (hit.has(e.id)) continue;
        hit.add(e.id);
        const n = next(e);
        if (!cols.has(n)) {
          cols.add(n);
          queue.push(n);
        }
      }
    }
  };
  walk(sel, up, (e) => ck(e.src, e.srcCol));
  walk(sel, down, (e) => ck(e.dst, e.dstCol));
  return { cols, edges: hit };
}

interface Step {
  node: string;
  col: string | null;
  via?: string[];
}

/** the chain from one column back to the base table (the same walk as the backend's trace) */
function traceFrom(node: string, col: string, lineage: Record<string, LineageDef>): Step[] {
  const chain: Step[] = [];
  let n: string = node;
  let c: string | null = col;
  for (let guard = 0; guard < 16; guard++) {
    const ln = lineage[n];
    if (!ln || c === null) {
      chain.push({ node: n, col: c });
      return chain;
    }
    const rec = ln.columns.find((x) => x.col === c);
    if (!rec) {
      chain.push({ node: n, col: c });
      return chain;
    }
    chain.push({ node: n, col: c, via: rec.via });
    if (!rec.from) return chain;
    n = rec.from.table;
    c = rec.from.col;
  }
  return chain;
}

// ---------------------------------------------------------------- node

function LineageNodeView({ data }: NodeProps<LNode>) {
  const { t } = useTranslation("pages");
  const dim = (k: ColKey) => !!data.hi && !data.hi.has(k);
  return (
    <div className={`ds-lin-node${data.isRoot ? " is-root" : ""}${data.kind === "derived" ? " is-derived" : ""}`}>
      <div className="ds-lin-node__head">
        <Handle type="target" position={Position.Left} id="in:*" className="ds-lin-handle" isConnectable={false} />
        <div className="ds-lin-node__title" title={data.id}>
          {data.title}
        </div>
        <div className="ds-lin-node__sub">{data.sub}</div>
        <Handle type="source" position={Position.Right} id="out:*" className="ds-lin-handle" isConnectable={false} />
      </div>
      {data.recipe.length ? (
        <div className="ds-lin-node__recipe">
          {data.recipe.map((line, i) => (
            <div key={i} title={line}>
              {line}
            </div>
          ))}
        </div>
      ) : null}
      <div className="ds-lin-node__cols">
        {data.cols.map((c) => {
          const k = ck(data.id, c);
          const cls = ["ds-lin-col", data.selected === k ? "is-selected" : "", data.hi?.has(k) ? "is-hi" : "", dim(k) ? "is-dim" : ""].filter(Boolean).join(" ");
          return (
            <div
              key={c}
              className={cls}
              title={c}
              onClick={(e) => {
                e.stopPropagation();
                data.onPick(data.id, c);
              }}
            >
              <Handle type="target" position={Position.Left} id={`in:${c}`} className="ds-lin-handle" isConnectable={false} />
              <span className="ds-lin-col__name">{c}</span>
              <Handle type="source" position={Position.Right} id={`out:${c}`} className="ds-lin-handle" isConnectable={false} />
            </div>
          );
        })}
        {data.hidden > 0 ? <div className="ds-lin-node__more">{t("derived.lineage.hidden", { n: data.hidden })}</div> : null}
      </div>
    </div>
  );
}

const nodeTypes: NodeTypes = { lineage: LineageNodeView };

// -------------------------------------------------------------- drawer

interface Props {
  open: boolean;
  def: DerivedDef | null;
  tables: TableMeta[];
  layers: Partial<Record<Layer, { zh: string; label?: unknown }>>;
  onClose: () => void;
}

export default function DerivedLineage(props: Props) {
  return (
    <ReactFlowProvider>
      <LineageInner {...props} />
    </ReactFlowProvider>
  );
}

function LineageInner({ open, def, tables, layers, onClose }: Props) {
  const { t, i18n } = useTranslation("pages");
  const did = def?.id ?? "";
  const load = useLoad((s) => (open && did ? api.derivedLineage(did, s) : Promise.resolve(null)), [open, did]);
  const out = load.data;
  const [showAll, setShowAll] = useState(false);
  const [selected, setSelected] = useState<ColKey | null>(null);
  useEffect(() => {
    if (open) {
      setSelected(null);
      setShowAll(false);
    }
  }, [open, did]);

  const metaOf = useCallback((name: string) => tables.find((tb) => tb.name === name), [tables]);
  const label = useCallback(
    (id: string): string => {
      const n = out?.nodes.find((x) => x.id === id);
      if (n?.kind === "derived" && n.name) return n.name;
      const m = metaOf(id);
      return m ? tableLabel(m) : id;
    },
    [out, metaOf],
  );
  const viaText = useCallback(
    (via: string[] | undefined): string =>
      (via ?? [])
        .map((v) => (v.startsWith("agg:") ? aggLabel(v.slice(4)) : t(`derived.lineage.via.${v}`, { defaultValue: v })))
        .join(" · "),
    [t],
  );

  const edges = useMemo(() => (out ? columnEdges(out) : []), [out]);
  const used = useMemo(() => (out ? usedColumns(out, edges) : new Set<ColKey>()), [out, edges]);
  const hi = useMemo(() => (selected ? related(selected, edges) : null), [selected, edges]);

  const onPick = useCallback((node: string, col: string) => setSelected((s) => (s === ck(node, col) ? null : ck(node, col))), []);

  /** recipe lines of a derived node: source, joins, filter, group by */
  const recipeOf = useCallback(
    (ln: LineageDef): string[] => {
      const lines = [t("derived.lineage.source", { table: label(ln.source) })];
      ln.joins.forEach((j) => {
        const pairs = j.on.map((p) => `${p.left} = ${p.right}`).join(", ");
        lines.push(t("derived.lineage.join", { table: label(j.table), type: joinTypeLabel(j.type), mode: joinModeLabel(j.mode), pairs }));
      });
      if (ln.filter.q) lines.push(t("derived.lineage.search", { q: ln.filter.q }));
      ln.filter.where.forEach((w) => lines.push(t("derived.lineage.filter", { text: `${w.col} ${w.op} ${String(w.value ?? "")}` })));
      if (ln.group_by.length) lines.push(t("derived.lineage.groupBy", { cols: ln.group_by.map((g) => g.col).join(", ") }));
      return lines;
    },
    [t, label],
  );

  // layout once per payload / column mode; the selection is merged in afterwards so nothing moves on click
  const laid = useMemo(() => {
    if (!out) return { nodes: [] as LNode[], edges: [] as Edge[] };
    const g = new dagre.graphlib.Graph();
    g.setDefaultEdgeLabel(() => ({}));
    g.setGraph({ rankdir: "LR", nodesep: 28, ranksep: 96, marginx: 16, marginy: 16 });
    const shown = new Map<string, string[]>();
    const meta = new Map<string, { recipe: string[]; hidden: number }>();
    out.nodes.forEach((n) => {
      const isRoot = n.id === out.root;
      const cols = showAll || isRoot ? n.columns : n.columns.filter((c) => used.has(ck(n.id, c)));
      const recipe = n.kind === "derived" && out.lineage[n.id] ? recipeOf(out.lineage[n.id]) : [];
      shown.set(n.id, cols);
      meta.set(n.id, { recipe, hidden: n.columns.length - cols.length });
      const h = HEAD_H + (recipe.length ? recipe.length * LINE_H + 8 : 0) + cols.length * ROW_H + (n.columns.length > cols.length ? MORE_H : 0) + 10;
      g.setNode(n.id, { width: NODE_W, height: h });
    });
    out.edges.forEach((e) => g.setEdge(e.from, e.to));
    dagre.layout(g);

    const nodes: LNode[] = out.nodes.map((n) => {
      const p = g.node(n.id);
      const h = p?.height ?? HEAD_H;
      const m = meta.get(n.id) ?? { recipe: [], hidden: 0 };
      const tm = metaOf(n.id);
      const sub = n.kind === "derived" ? `${n.id} · ${layerLabel(layers.derived, "derived")}` : `${n.id} · ${layerLabel(n.layer ? layers[n.layer] : undefined, n.layer ?? "")}`;
      return {
        id: n.id,
        type: "lineage",
        position: { x: (p?.x ?? 0) - NODE_W / 2, y: (p?.y ?? 0) - h / 2 },
        data: {
          id: n.id,
          kind: n.kind,
          title: n.kind === "derived" ? n.name ?? n.id : tm ? tableLabel(tm) : n.id,
          sub,
          recipe: m.recipe,
          cols: shown.get(n.id) ?? [],
          hidden: m.hidden,
          isRoot: n.id === out.root,
          selected: null,
          hi: null,
          onPick,
        },
        draggable: false,
        connectable: false,
      };
    });
    const flow: Edge[] = edges
      .filter((e) => (e.srcCol === null || shown.get(e.src)?.includes(e.srcCol)) && shown.get(e.dst)?.includes(e.dstCol))
      .map((e) => ({
        id: e.id,
        source: e.src,
        sourceHandle: `out:${handleOf(e.srcCol)}`,
        target: e.dst,
        targetHandle: `in:${e.dstCol}`,
        type: "default",
        style: { stroke: slds.lineStrong, strokeWidth: 1.25 },
        markerEnd: { type: MarkerType.ArrowClosed, width: 12, height: 12, color: slds.lineStrong },
      }));
    return { nodes, edges: flow };
  }, [out, showAll, used, recipeOf, metaOf, layers, edges, onPick, i18n.language]); // eslint-disable-line react-hooks/exhaustive-deps -- labels follow the language

  const graph = useMemo(() => {
    const nodes = laid.nodes.map((n) => ({ ...n, data: { ...n.data, selected, hi: hi?.cols ?? null } }));
    const flow = laid.edges.map((e) => {
      if (!hi) return e;
      const on = hi.edges.has(e.id);
      const src = edges.find((x) => x.id === e.id);
      return {
        ...e,
        style: { stroke: on ? slds.text : slds.lineStrong, strokeWidth: on ? 1.75 : 1, opacity: on ? 1 : 0.25 },
        markerEnd: { type: MarkerType.ArrowClosed, width: 12, height: 12, color: on ? slds.text : slds.lineStrong },
        label: on && src?.via.length ? viaText(src.via) : undefined,
        labelStyle: { fontSize: 11, fill: slds.text2 },
        labelBgStyle: { fill: slds.card, fillOpacity: 0.95 },
        labelBgPadding: [4, 2] as [number, number],
        labelBgBorderRadius: 3,
        zIndex: on ? 10 : 0,
      };
    });
    return { nodes, edges: flow };
  }, [laid, selected, hi, edges, viaText]);

  const trace = useMemo<Step[] | null>(() => {
    if (!selected || !out) return null;
    const [node, col] = selected.split("::");
    if (col === "*") return null;
    return traceFrom(node, col, out.lineage);
  }, [selected, out]);

  return (
    <Drawer
      title={t("derived.lineage.title", { name: def?.name ?? did })}
      open={open}
      onClose={onClose}
      width="min(1440px, 96vw)"
      destroyOnClose
      styles={{ body: { padding: 0, display: "flex", flexDirection: "column" } }}
    >
      <div className="ds-lin-bar">
        <span>{t("derived.lineage.hint")}</span>
        <span className="ds-toolbar__spacer" />
        <Segmented
          size="small"
          value={showAll ? "all" : "used"}
          onChange={(v) => setShowAll(v === "all")}
          options={[
            { value: "used", label: t("derived.lineage.showUsed") },
            { value: "all", label: t("derived.lineage.showAll") },
          ]}
        />
      </div>
      {load.err ? (
        <div style={{ padding: 16 }}>
          <LoadError err={load.err} onRetry={load.reload} />
        </div>
      ) : null}
      <div className="ds-lin" data-ui="" onClick={() => setSelected(null)}>
        <div className="ds-net-fill">
          {out ? (
            <ReactFlow<LNode, Edge>
              key={`${did}:${showAll}:${i18n.language}`}
              nodes={graph.nodes}
              edges={graph.edges}
              nodeTypes={nodeTypes}
              fitView
              fitViewOptions={{ padding: 0.1, maxZoom: 1 }}
              minZoom={0.2}
              maxZoom={1.6}
              nodesDraggable={false}
              nodesConnectable={false}
              elementsSelectable={false}
              edgesFocusable={false}
              zoomOnDoubleClick={false}
              proOptions={{ hideAttribution: false }}
            >
              <Controls showInteractive={false} position="bottom-left" />
            </ReactFlow>
          ) : null}
        </div>
        {load.busy ? (
          <div className="ds-net-overlay ds-net-fill">
            <Spin />
          </div>
        ) : null}
      </div>
      {trace ? (
        <div className="ds-lin-trace">
          <span className="ds-lin-trace__title">{t("derived.lineage.traceTitle", { col: trace[0].col ?? "" })}</span>
          {trace.map((s, i) => (
            <span key={`${s.node}:${s.col ?? "*"}:${i}`} style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
              {i > 0 ? <span className="ds-lin-trace__via">{"←"}{trace[i - 1].via?.length ? ` ${viaText(trace[i - 1].via)}` : ""}</span> : null}
              <span className={`ds-lin-trace__step${s.node === out?.root ? " is-root" : ""}`}>
                <b>{s.col ?? t("derived.lineage.rowCount")}</b>
                <i>{label(s.node)}</i>
              </span>
            </span>
          ))}
          {trace[trace.length - 1].via?.includes("synthetic") ? <span className="ds-lin-trace__via">{t("derived.lineage.generated")}</span> : null}
        </div>
      ) : out && !load.busy ? (
        <div className="ds-lin-trace muted">{t("derived.lineage.pickOne")}</div>
      ) : null}
      {!out && !load.busy && !load.err ? <Alert type="info" showIcon message={t("derived.lineage.empty")} style={{ margin: 16 }} /> : null}
    </Drawer>
  );
}
