/* Supply network worksheet (CONTRACTS.md §41, §44): the part's upstream
 * suppliers on the left, downstream consumers on the right, laid out with
 * dagre and drawn with React Flow. Clicking a node re-roots the graph (not in
 * the compact dashboard tile).
 */
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import {
  Controls,
  Handle,
  MarkerType,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
  type Edge,
  type Node,
  type NodeProps,
  type NodeTypes,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import dagre from "@dagrejs/dagre";
import { Alert, AutoComplete, Button, InputNumber, Select, Spin } from "antd";
import { SettingOutlined } from "@ant-design/icons";
import { api, errorText, isAbort, type NetworkConfig, type NetworkEdge, type NetworkNode, type NetworkOut, type Worksheet } from "../../api";
import { slds } from "../../app/theme";
import { EmptyState, fmt, fmtNum, Lamp } from "../../components";
import { tw } from "./useWorkbooks";
import "./workbooks.css";

// ------------------------------------------------------------- config

export const LEVELS = { min: 0, max: 6, def: 2 };

export function normalizeNetwork(n?: NetworkConfig): Required<NetworkConfig> {
  const clamp = (v: number | undefined) =>
    Math.max(LEVELS.min, Math.min(LEVELS.max, Math.round(typeof v === "number" && Number.isFinite(v) ? v : LEVELS.def)));
  return { part: (n?.part ?? "").trim(), site: (n?.site ?? "").trim(), up: clamp(n?.up), down: clamp(n?.down) };
}

/** First column of a table payload that exists among the candidates. */
export function pickCol(columns: string[], candidates: string[]): number {
  for (const c of candidates) {
    const i = columns.indexOf(c);
    if (i >= 0) return i;
  }
  return -1;
}

// ------------------------------------------------------- part / site pickers

interface PartSearchProps {
  sid: string;
  value: string;
  onPick: (part: string, site: string) => void;
  size?: "small" | "middle";
  style?: React.CSSProperties;
}

/** AutoComplete over GET /api/table/Part?q= ; picking fills part + site. */
export function PartSearch({ sid, value, onPick, size = "small", style }: PartSearchProps) {
  const { t } = useTranslation("workbooks");
  const [text, setText] = useState(value);
  const [opts, setOpts] = useState<{ value: string; label: ReactNode }[]>([]);
  const found = useRef(new Map<string, { part: string; site: string }>());

  useEffect(() => setText(value), [value]);

  useEffect(() => {
    const s = text.trim();
    if (!s || s === value) {
      setOpts([]);
      return;
    }
    const ac = new AbortController();
    const tm = setTimeout(() => {
      api
        .table("Part", { sid, q: s, limit: 20 }, ac.signal)
        .then((o) => {
          const pi = pickCol(o.columns, ["PartName", "Name", "Part"]);
          const si = pickCol(o.columns, ["Site"]);
          const seen = new Set<string>();
          const next: { value: string; label: ReactNode }[] = [];
          found.current.clear();
          for (const r of o.rows) {
            const part = pi >= 0 ? String(r[pi] ?? "") : "";
            const site = si >= 0 ? String(r[si] ?? "") : "";
            const k = `${part}@${site}`;
            if (!part || seen.has(k)) continue;
            seen.add(k);
            found.current.set(k, { part, site });
            next.push({
              value: k,
              label: (
                <span>
                  {part} <span className="muted">· {site}</span>
                </span>
              ),
            });
          }
          setOpts(next);
        })
        .catch(() => {
          /* a failed lookup just leaves the list empty */
        });
    }, 250);
    return () => {
      clearTimeout(tm);
      ac.abort();
    };
  }, [text, sid, value]);

  return (
    <AutoComplete
      size={size}
      style={{ width: 240, ...style }}
      value={text}
      options={opts}
      onChange={(v) => setText(v)}
      onSelect={(v: string) => {
        const hit = found.current.get(v);
        if (hit) {
          setText(hit.part);
          onPick(hit.part, hit.site);
        }
      }}
      onBlur={() => {
        const s = text.trim();
        if (s && s !== value && !found.current.has(s)) onPick(s, "");
      }}
      placeholder={t("network.searchPart")}
      allowClear
      onClear={() => onPick("", "")}
    />
  );
}

const sitesCache = new Map<string, string[]>();

/** Site codes from the Site table, cached per scenario. */
export function useSites(sid: string): string[] {
  const [sites, setSites] = useState<string[]>(sitesCache.get(sid) ?? []);
  useEffect(() => {
    const hit = sitesCache.get(sid);
    if (hit) {
      setSites(hit);
      return;
    }
    const ac = new AbortController();
    api
      .table("Site", { sid, limit: 500 }, ac.signal)
      .then((o) => {
        const i = pickCol(o.columns, ["Name", "Site", "Code", "id"]);
        const list = i >= 0 ? Array.from(new Set(o.rows.map((r) => String(r[i] ?? "")).filter(Boolean))).sort() : [];
        sitesCache.set(sid, list);
        setSites(list);
      })
      .catch(() => {
        /* no list: the site stays free text in the editor */
      });
    return () => ac.abort();
  }, [sid]);
  return sites;
}

// ------------------------------------------------------------- layout

const NODE_W = 196;
const NODE_H = 88;

interface NodeData extends Record<string, unknown> {
  n: NetworkNode;
  isRoot: boolean;
}
type SupplyNodeType = Node<NodeData, "supply">;

function fmtQty(v: number | null): string {
  if (v === null || v === undefined) return "";
  return v === 0 ? "0" : fmtNum(v);
}

/** dagre, left → right: edges run upstream (source) → downstream (target). */
function layoutGraph(out: NetworkOut): { nodes: SupplyNodeType[]; edges: Edge[] } {
  const g = new dagre.graphlib.Graph();
  g.setDefaultEdgeLabel(() => ({}));
  g.setGraph({ rankdir: "LR", nodesep: 22, ranksep: 72, marginx: 12, marginy: 12 });
  out.nodes.forEach((n) => g.setNode(n.node, { width: NODE_W, height: NODE_H }));
  const ids = new Set(out.nodes.map((n) => n.node));
  const edges: NetworkEdge[] = out.edges.filter((e) => ids.has(e.source) && ids.has(e.target));
  edges.forEach((e) => g.setEdge(e.source, e.target));
  dagre.layout(g);

  const nodes: SupplyNodeType[] = out.nodes.map((n) => {
    const p = g.node(n.node);
    return {
      id: n.node,
      type: "supply",
      position: { x: (p?.x ?? 0) - NODE_W / 2, y: (p?.y ?? 0) - NODE_H / 2 },
      data: { n, isRoot: n.node === out.root },
      draggable: false,
      connectable: false,
    };
  });

  const transferLabel = tw("network.transfer");
  const flow: Edge[] = edges.map((e) => {
    const transfer = e.kind === "transfer";
    const label = transfer ? transferLabel : e.qty_per !== null && e.qty_per !== undefined ? `×${fmtQty(e.qty_per)}` : undefined;
    return {
      id: `${e.source}->${e.target}`,
      source: e.source,
      target: e.target,
      type: "smoothstep",
      label,
      style: { stroke: slds.lineStrong, strokeWidth: 1.5, strokeDasharray: transfer ? "5 4" : undefined },
      markerEnd: { type: MarkerType.ArrowClosed, width: 14, height: 14, color: slds.lineStrong },
      labelStyle: { fontSize: 11, fill: slds.text2 },
      labelBgStyle: { fill: slds.card, fillOpacity: 0.9 },
      labelBgPadding: [4, 2],
      labelBgBorderRadius: 3,
    };
  });
  return { nodes, edges: flow };
}

// --------------------------------------------------------------- node

function SupplyNode({ data }: NodeProps<SupplyNodeType>) {
  const { t } = useTranslation("workbooks");
  const { n, isRoot } = data;
  const supply = (n.sched_receipt ?? 0) + (n.planned_receipt ?? 0);
  const title = [
    n.node,
    n.type,
    n.family ? t("network.node.family", { v: n.family }) : null,
    n.lead_time !== null ? t("network.node.leadTime", { v: fmtQty(n.lead_time) }) : null,
    n.yield !== null ? t("network.node.yield", { v: fmtQty(n.yield) }) : null,
    n.planned_orders ? t("network.node.plannedOrders", { v: n.planned_orders }) : null,
    n.projected_min < 0 ? t("network.node.minBalance", { v: fmtNum(n.projected_min) }) : null,
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <div className={`ds-net-node${n.shortage ? " ds-net-node--short" : ""}${isRoot ? " ds-net-node--root" : ""}`} title={title}>
      <Handle type="target" position={Position.Left} className="ds-net-handle" isConnectable={false} />
      <div className="ds-net-node__head">
        <span className="ds-net-node__part">{n.part}</span>
        <span className="ds-net-node__site">{n.site}</span>
      </div>
      <div className="ds-net-node__row">
        <span className="ds-net-type">{n.type || "—"}</span>
        <Lamp days={n.late_days} />
      </div>
      <div className="ds-net-node__nums">
        <span>
          <i>{t("network.node.onhand")}</i>
          {fmtQty(n.onhand)}
        </span>
        <span>
          <i>{t("network.node.demand")}</i>
          {fmtQty(n.demand)}
        </span>
        <span>
          <i>{t("network.node.supply")}</i>
          {fmtQty(supply)}
        </span>
      </div>
      <Handle type="source" position={Position.Right} className="ds-net-handle" isConnectable={false} />
    </div>
  );
}

const nodeTypes: NodeTypes = { supply: SupplyNode };

// -------------------------------------------------------------- sheet

interface Props {
  ws: Worksheet;
  sid: string;
  version: number;
  refreshKey?: string;
  /** dashboard tile: no bar, fit view, zoom only, no re-rooting */
  compact?: boolean;
  /** opens the sheet editor with the bar's current (unsaved) config */
  onOpenSettings?: (cfg: NetworkConfig) => void;
}

export default function NetworkSheet(props: Props) {
  return (
    <ReactFlowProvider>
      <NetworkInner {...props} />
    </ReactFlowProvider>
  );
}

function NetworkInner({ ws, sid, version, refreshKey, compact = false, onOpenSettings }: Props) {
  const { t, i18n } = useTranslation("workbooks");
  const rf = useReactFlow();
  const [cfg, setCfg] = useState<Required<NetworkConfig>>(() => normalizeNetwork(ws.network));
  const [data, setData] = useState<NetworkOut | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [retry, setRetry] = useState(0);
  const sites = useSites(sid);

  useEffect(() => setCfg(normalizeNetwork(ws.network)), [ws]);

  useEffect(() => {
    if (!cfg.part) {
      setData(null);
      setError(null);
      return;
    }
    const ac = new AbortController();
    setLoading(true);
    api
      .network(sid, { part: cfg.part, site: cfg.site, up: cfg.up, down: cfg.down }, ac.signal)
      .then((o) => {
        setData(o);
        setError(null);
      })
      .catch((e: unknown) => {
        if (isAbort(e)) return;
        setData(null);
        setError(errorText(e));
      })
      .finally(() => {
        if (!ac.signal.aborted) setLoading(false);
      });
    return () => ac.abort();
  }, [sid, cfg, version, refreshKey, retry]);

  // edge labels carry a translated word, so the layout is rebuilt on a language change too
  const lang = i18n.language;
  const graph = useMemo(() => (data ? layoutGraph(data) : { nodes: [], edges: [] }), [data, lang]);

  // a new graph (re-root, level change, refetch) is shown whole
  useEffect(() => {
    if (!graph.nodes.length) return;
    const id = requestAnimationFrame(() => {
      void rf.fitView({ padding: 0.15, maxZoom: 1, duration: 200 });
    });
    return () => cancelAnimationFrame(id);
  }, [graph, rf]);

  const patch = useCallback((p: Partial<NetworkConfig>) => setCfg((c) => normalizeNetwork({ ...c, ...p })), []);

  const onNodeClick = useCallback(
    (_: unknown, node: SupplyNodeType) => {
      if (compact) return;
      const n = node.data.n;
      if (n.node === data?.root) return;
      patch({ part: n.part, site: n.site });
    },
    [compact, data?.root, patch],
  );

  const siteOptions = useMemo(() => {
    const list = new Set(sites);
    if (cfg.site) list.add(cfg.site);
    data?.nodes.forEach((n) => {
      if (n.part === cfg.part) list.add(n.site);
    });
    return Array.from(list).sort().map((s) => ({ value: s, label: s }));
  }, [sites, cfg.site, cfg.part, data]);

  const rootNode = data?.nodes.find((n) => n.node === data.root);

  return (
    <div className={`ds-sheet${compact ? "" : " ds-net--live"}`}>
      {compact ? null : (
        <div className="ds-sheet__bar">
          <span className="ds-sheet__name">{ws.name}</span>
          {onOpenSettings ? (
            <Button size="small" icon={<SettingOutlined />} onClick={() => onOpenSettings(cfg)}>
              {t("network.settings")}
            </Button>
          ) : null}
          <span className="ds-sheet__sep">|</span>
          <span className="muted">{t("network.part")}</span>
          <PartSearch sid={sid} value={cfg.part} onPick={(part, site) => patch({ part, site })} />
          <span className="muted">{t("network.site")}</span>
          <Select
            size="small"
            allowClear
            showSearch
            placeholder={t("network.firstSite")}
            value={cfg.site || undefined}
            options={siteOptions}
            onChange={(v) => patch({ site: v ?? "" })}
            style={{ width: 110 }}
            popupMatchSelectWidth={false}
          />
          <span className="muted">{t("network.up")}</span>
          <InputNumber size="small" min={LEVELS.min} max={LEVELS.max} value={cfg.up} onChange={(v) => patch({ up: v ?? LEVELS.def })} style={{ width: 60 }} />
          <span className="muted">{t("network.down")}</span>
          <InputNumber size="small" min={LEVELS.min} max={LEVELS.max} value={cfg.down} onChange={(v) => patch({ down: v ?? LEVELS.def })} style={{ width: 60 }} />
          <span className="ds-toolbar__spacer" />
          <span className="muted">{t("network.clickHint")}</span>
        </div>
      )}

      {!cfg.part ? (
        <EmptyState
          title={t("network.emptyTitle")}
          text={compact ? t("network.emptyTextCompact") : t("network.emptyText")}
          action={!compact && onOpenSettings ? <Button onClick={() => onOpenSettings(cfg)}>{t("network.settings")}</Button> : undefined}
          icon="⟲"
        />
      ) : (
        <>
          <div className={`ds-sheet__grid ds-net${compact ? " ds-sheet__grid--compact" : ""}`} data-ui="">
            {/* React Flow forces position:relative inline on its root, so a plain
                wrapper takes the sheet's absolute-fill rule and the root fills it */}
            <div className="ds-net-fill">
              <ReactFlow<SupplyNodeType, Edge>
                nodes={graph.nodes}
                edges={graph.edges}
                nodeTypes={nodeTypes}
                fitView
                fitViewOptions={{ padding: 0.15, maxZoom: 1 }}
                minZoom={0.2}
                maxZoom={1.6}
                nodesDraggable={false}
                nodesConnectable={false}
                elementsSelectable={false}
                nodesFocusable={!compact}
                edgesFocusable={false}
                onNodeClick={onNodeClick}
                zoomOnDoubleClick={false}
                preventScrolling={!compact}
                proOptions={{ hideAttribution: false }}
              >
                <Controls showInteractive={false} position="bottom-left" />
              </ReactFlow>
            </div>
            {loading ? (
              <div className="ds-net-overlay">
                <Spin />
              </div>
            ) : null}
            {error ? (
              <div className="ds-net-overlay" style={{ pointerEvents: "auto", alignContent: "start", paddingTop: 12 }}>
                <Alert
                  type="error"
                  showIcon
                  message={error}
                  action={
                    <Button size="small" onClick={() => setRetry((n) => n + 1)}>
                      {t("network.retry")}
                    </Button>
                  }
                />
              </div>
            ) : null}
          </div>
          {compact ? (
            data?.truncated ? <div className="ds-widget-foot">{t("network.truncatedShort")}</div> : null
          ) : (
            <div className="ds-sheet__foot">
              {data ? (
                <span>
                  {t("network.root")} <b>{rootNode ? `${rootNode.part} @ ${rootNode.site}` : data.root}</b> · {t("network.nodes")}{" "}
                  <b>{fmt(data.nodes.length)}</b> · {t("network.links")} <b>{fmt(graph.edges.length)}</b>
                </span>
              ) : null}
              {data?.truncated ? <span className="muted">{t("network.truncated")}</span> : null}
              <span className="ds-toolbar__spacer" />
              <span className="ds-net-legend muted">
                <span>
                  <span className="ds-net-legend__swatch ds-net-legend__swatch--root" />
                  {t("network.legendRoot")}
                </span>
                <span>
                  <span className="ds-net-legend__swatch ds-net-legend__swatch--short" />
                  {t("network.legendShort")}
                </span>
                <span>{t("network.legendTransfer")}</span>
              </span>
            </div>
          )}
        </>
      )}
    </div>
  );
}
