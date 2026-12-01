/* BOP process-flow diagram (CONTRACTS.md §69.10), the full-width block under
 * the tree on /bop. One swim lane per material (root first, then depth-first),
 * one block per service stage / BOP sub-segment the material passes through,
 * and a merge edge from a child lane's last block up to the parent-lane block
 * it is stacked on. Layout comes from the backend (`col` per block, lane
 * order); this file only turns it into pixels: blocks are absolutely placed
 * divs (CSS borders, ellipsis, antd Tooltips), arrows are one SVG behind them.
 * The data is fetched here with the page's part / site / split; nothing is written.
 */
import { useEffect, useMemo, useState, type ReactElement } from "react";
import { useTranslation } from "react-i18next";
import { Alert, Empty, Spin, Tooltip } from "antd";
import { api, errorText, isAbort, type BopBlock, type BopFlowOut, type BopLane, type BopView } from "../../api";
import { useScenario } from "../../app/scenario";
import { fmtQty, stageColor, tierColor } from "./BopTree";

const FLOW_LEVELS = 14;

// ------------------------------------------------------------------ geometry
interface Geo {
  cellW: number;
  blockW: number;
  rowH: number;
  blockH: number;
  /** lane label column on the left */
  gutter: number;
  /** how many characters of the part name fit on line 2 */
  chars: number;
}
/** §85: a planning item's name is longer than a source part's and its block has no site line */
const GEO: Record<BopView, Geo> = {
  parts: { cellW: 150, blockW: 120, rowH: 96, blockH: 56, gutter: 150, chars: 14 },
  items: { cellW: 248, blockW: 184, rowH: 82, blockH: 46, gutter: 104, chars: 24 },
};
const PAD_TOP = 8;
const PAD_RIGHT = 16;

/** antd preset tag colours → hex, for the block borders (same names stageColor / tierColor return). */
const PRESET_HEX: Record<string, string> = {
  blue: "#1677ff",
  purple: "#722ed1",
  cyan: "#13c2c2",
  green: "#52c41a",
  gold: "#faad14",
  orange: "#fa8c16",
  red: "#f5222d",
  magenta: "#eb2f96",
  geekblue: "#2f54eb",
  default: "#8c8c8c",
};

/** Border colour of a block: an SCM Planning BOM item first, then Buy, then the service stage. */
function blockColor(b: BopBlock): string {
  const tier = tierColor(b.tier);
  if (tier) return PRESET_HEX[tier];
  if (b.type === "Buy") return PRESET_HEX.orange;
  const stage = stageColor(b.stage);
  return PRESET_HEX[stage ?? "default"] ?? PRESET_HEX.default;
}

const truncate = (s: string, n: number): string => (s.length > n ? `${s.slice(0, n - 1)}…` : s);

interface Placed {
  block: BopBlock;
  lane: number;
  x: number;
  y: number;
}

interface Layout {
  width: number;
  height: number;
  placed: Placed[];
  byId: Map<string, Placed>;
  g: Geo;
  items: boolean;
}

function layout(data: BopFlowOut, view: BopView): Layout {
  const g = GEO[view];
  const placed: Placed[] = [];
  const byId = new Map<string, Placed>();
  let minCol = Infinity;
  let maxCol = -Infinity;
  for (const lane of data.lanes) {
    for (const b of lane.blocks) {
      if (b.col < minCol) minCol = b.col;
      if (b.col > maxCol) maxCol = b.col;
    }
  }
  if (!Number.isFinite(minCol)) {
    minCol = 0;
    maxCol = -1;
  }
  data.lanes.forEach((lane, li) => {
    for (const b of lane.blocks) {
      const p: Placed = {
        block: b,
        lane: li,
        x: g.gutter + (b.col - minCol) * g.cellW,
        y: PAD_TOP + li * g.rowH + (g.rowH - g.blockH) / 2,
      };
      placed.push(p);
      byId.set(b.id, p);
    }
  });
  const cols = Math.max(maxCol - minCol + 1, data.columns, 1);
  return {
    width: g.gutter + cols * g.cellW - (g.cellW - g.blockW) + PAD_RIGHT,
    height: PAD_TOP * 2 + Math.max(data.lanes.length, 1) * g.rowH,
    placed,
    byId,
    g,
    items: view === "items",
  };
}

// ------------------------------------------------------------------- pieces

function LaneLabel({ lane, index, lay }: { lane: BopLane; index: number; lay: Layout }) {
  const { t } = useTranslation("pages");
  const { g, items } = lay;
  // §85: every lane of the item view is a planning item, so the tier chip and the export categories say nothing there
  const tier = items ? undefined : tierColor(lane.tier);
  // §83: the export's own category value "SNP" reads as the layer's new name
  const cats = (lane.categories ?? []).filter(Boolean).map((c) => (c === "SNP" ? t("bop.tier.pbom") : String(c)));
  return (
    <div className="ds-bop-flow__lane" style={{ top: PAD_TOP + index * g.rowH, height: g.rowH, width: g.gutter }}>
      <Tooltip title={lane.label}>
        <span className="ds-bop-flow__lane-name">{lane.material}</span>
      </Tooltip>
      <span className="ds-bop-flow__lane-sub">
        {tier ? (
          <span className="ds-bop-flow__tier" style={{ color: PRESET_HEX[tier], borderColor: PRESET_HEX[tier] }}>
            {t("bop.tier.pbom")}
          </span>
        ) : null}
        {lane.uom ? <span>{lane.uom}</span> : null}
      </span>
      {!items && lane.categories?.some(Boolean) ? (
        <Tooltip title={cats.join(" / ")}>
          <span className="ds-bop-flow__lane-cat">
            {cats.map((c, i) => (
              <span key={i} className="ds-bop-flow__lane-cat-item">{c}</span>
            ))}
          </span>
        </Tooltip>
      ) : null}
    </div>
  );
}

interface BlockProps {
  p: Placed;
  lay: Layout;
  selected: boolean;
  onClick: (b: BopBlock) => void;
}

function Block({ p, lay, selected, onClick }: BlockProps) {
  const { t } = useTranslation("pages");
  const { g, items } = lay;
  const b = p.block;
  const color = blockColor(b);
  const cls = [
    "ds-bop-flow__block",
    b.virtual ? "ds-bop-flow__block--virtual" : "",
    b.link ? "ds-bop-flow__block--link" : "",
    selected ? "ds-bop-flow__block--selected" : "",
  ]
    .filter(Boolean)
    .join(" ");
  const head = b.segment || b.stage || (items ? t("bop.flow.noStage") : b.part);
  const tip = b.virtual ? (
    t("bop.flow.virtualTip")
  ) : (
    <>
      <div>{b.part}</div>
      <div style={{ opacity: 0.8 }}>{[b.stage, b.segment, items ? "" : b.site].filter(Boolean).join(" · ")}</div>
    </>
  );
  return (
    <Tooltip title={tip} mouseEnterDelay={0.3}>
      <div
        className={cls}
        style={{ left: p.x, top: p.y, width: g.blockW, height: g.blockH, borderColor: color }}
        role="button"
        tabIndex={0}
        onClick={() => onClick(b)}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            onClick(b);
          }
        }}
      >
        <div className="ds-bop-flow__block-head" style={{ color }}>
          {head}
        </div>
        <div className="ds-bop-flow__block-part">{truncate(b.part, g.chars)}</div>
        {items ? null : <div className="ds-bop-flow__block-site">{b.site}</div>}
        {b.casd?.length ? <span className="ds-bop-flow__casd">CASD</span> : null}
        {b.buys.length ? (
          <Tooltip
            title={
              <div className="ds-bop-flow__buys">
                {b.buys.map((x, i) => (
                  <div key={`${x.part}-${i}`}>
                    {x.part}
                    {x.qty !== null && x.qty !== undefined ? ` × ${fmtQty(x.qty)} ${x.uom}` : ""}
                    {x.supplier ? ` · ${x.supplier}` : ""}
                  </div>
                ))}
              </div>
            }
          >
            <span className="ds-bop-flow__buys-badge" onClick={(e) => e.stopPropagation()}>
              {t("bop.flow.buys", { n: b.buys.length })}
            </span>
          </Tooltip>
        ) : null}
      </div>
    </Tooltip>
  );
}

/** The chain arrows (consecutive blocks of a lane) and the merge edges, one SVG under the blocks. */
function Arrows({ data, lay }: { data: BopFlowOut; lay: Layout }) {
  const { g, items } = lay;
  const BLOCK_W = g.blockW;
  const BLOCK_H = g.blockH;
  const ROW_H = g.rowH;
  const chain: ReactElement[] = [];
  data.lanes.forEach((lane) => {
    for (let i = 1; i < lane.blocks.length; i += 1) {
      const a = lay.byId.get(lane.blocks[i - 1].id);
      const b = lay.byId.get(lane.blocks[i].id);
      if (!a || !b) continue;
      const y1 = a.y + BLOCK_H / 2;
      const y2 = b.y + BLOCK_H / 2;
      const x1 = a.x + BLOCK_W;
      const x2 = b.x;
      // same lane → same y; a straight line with an arrowhead
      chain.push(<line key={`c-${a.block.id}-${b.block.id}`} className="ds-bop-flow__chain" x1={x1} y1={y1} x2={x2 - 1} y2={y2} markerEnd="url(#ds-bop-flow-arrow)" />);
      // §85: between two planning items the quantity is part of the picture (a bank to its die is a ratio, not 1)
      const q = items ? fmtQty(a.block.qty) : "";
      if (q) {
        chain.push(
          <text key={`q-${a.block.id}-${b.block.id}`} className="ds-bop-flow__qty" x={(x1 + x2) / 2} y={y1 - 6} textAnchor="middle">
            ×{q}
          </text>,
        );
      }
    }
  });

  const merges: ReactElement[] = [];
  data.edges.forEach((e, i) => {
    const from = lay.byId.get(e.from);
    const to = lay.byId.get(e.to);
    if (!from || !to) return;
    const sx = from.x + BLOCK_W;
    const sy = from.y + BLOCK_H / 2;
    const vx = to.x + BLOCK_W / 2;
    // the child lane sits below its parent → enter the target from the bottom; above → from the top
    const below = from.y > to.y;
    const ey = below ? to.y + BLOCK_H + 1 : to.y - 1;
    const points = `${sx},${sy} ${vx},${sy} ${vx},${ey}`;
    const qty = e.qty === null || e.qty === undefined ? "" : fmtQty(e.qty);
    const label = qty ? `×${qty}${e.uom ? ` ${e.uom}` : ""}` : "";
    merges.push(
      <g key={`m-${e.from}-${e.to}-${i}`} className="ds-bop-flow__merge">
        <polyline points={points} markerEnd="url(#ds-bop-flow-arrow-merge)" />
        {label ? (
          // at the elbow, above the horizontal run — unique per edge, so labels into the same block never stack
          <text x={vx - 4} y={sy - 5} textAnchor="end">
            {label}
          </text>
        ) : null}
      </g>,
    );
  });

  return (
    <svg className="ds-bop-flow__svg" width={lay.width} height={lay.height} viewBox={`0 0 ${lay.width} ${lay.height}`} aria-hidden>
      <defs>
        <marker id="ds-bop-flow-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto-start-reverse">
          <path d="M0,0 L10,5 L0,10 z" className="ds-bop-flow__arrowhead" />
        </marker>
        <marker id="ds-bop-flow-arrow-merge" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto-start-reverse">
          <path d="M0,0 L10,5 L0,10 z" className="ds-bop-flow__arrowhead--merge" />
        </marker>
      </defs>
      {data.lanes.map((_, li) =>
        li > 0 ? <line key={`sep-${li}`} className="ds-bop-flow__sep" x1={0} y1={PAD_TOP + li * ROW_H} x2={lay.width} y2={PAD_TOP + li * ROW_H} /> : null,
      )}
      {chain}
      {merges}
    </svg>
  );
}

// ------------------------------------------------------------------ component

interface Props {
  part: string;
  site: string;
  split: number;
  /** §85 `items` when the page is opened from the SCM Planning BOM */
  view: BopView;
  selectedId: string | null;
  /** same handler the tree uses: shows the node in the right-hand panel */
  onSelect: (id: string) => void;
}

export default function BopFlow({ part, site, split, view, selectedId, onSelect }: Props) {
  const { t } = useTranslation("pages");
  const { sid, loaded, version } = useScenario();
  const [data, setData] = useState<BopFlowOut | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!loaded || !part) {
      setData(null);
      setError(null);
      return;
    }
    const ac = new AbortController();
    setLoading(true);
    api
      .bopFlow(sid, part, site, FLOW_LEVELS, split, ac.signal, view)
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
  }, [sid, part, site, split, view, loaded, version]);

  // the answer says which view it was built for; a stale one keeps its own geometry until the new one arrives
  const lay = useMemo(() => (data ? layout(data, data.view ?? view) : null), [data, view]);

  const click = (b: BopBlock) => {
    if (!b.virtual) {
      onSelect(b.id);
      return;
    }
    // a virtual sub-segment has no node of its own: show the nearest stored block of the same lane
    const lane = data?.lanes.find((l) => l.blocks.some((x) => x.id === b.id));
    const real = lane?.blocks.find((x) => !x.virtual);
    if (real) onSelect(real.id);
  };

  if (!part) {
    return (
      <div className="ds-bop__center">
        <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t("bop.flow.empty")} />
      </div>
    );
  }

  return (
    <div className="ds-bop-flow">
      {error ? <Alert className="ds-bop__alert" type="error" showIcon message={t("bop.flow.error")} description={error} /> : null}
      {data?.truncated ? <Alert className="ds-bop__alert" type="warning" showIcon message={t("bop.flow.truncated", { total: data.total })} /> : null}
      {data && lay ? (
        <Spin spinning={loading} tip={t("bop.flow.loading")}>
          {data.lanes.length === 0 ? (
            <div className="ds-bop__center">
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t("bop.flow.empty")} />
            </div>
          ) : (
            <div className="ds-bop-flow__scroll">
              <div className="ds-bop-flow__canvas" style={{ width: lay.width, height: lay.height }}>
                <Arrows data={data} lay={lay} />
                {data.lanes.map((lane, li) => (
                  <LaneLabel key={lane.id} lane={lane} index={li} lay={lay} />
                ))}
                {lay.placed.map((p) => (
                  <Block key={`${p.lane}-${p.block.id}`} p={p} lay={lay} selected={p.block.id === selectedId} onClick={click} />
                ))}
              </div>
            </div>
          )}
        </Spin>
      ) : loading ? (
        <div className="ds-bop__center">
          <Spin tip={t("bop.flow.loading")} />
        </div>
      ) : null}
      {data ? (
        <div className="ds-bop-flow__foot">
          <span>{t(lay?.items ? "bop.flow.legendItems" : "bop.flow.legend")}</span>
          <span className="ds-bop-flow__meta">{t("bop.flow.meta", { lanes: data.lanes.length, total: data.total, ms: data.ms })}</span>
        </div>
      ) : null}
    </div>
  );
}
