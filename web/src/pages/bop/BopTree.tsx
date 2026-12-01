/* The left half of /bop (CONTRACTS.md §69.6): the nested TM32 tree as an antd
 * Tree. Node titles are chips — part name, service-stage tag, ×qty UoM, BOP
 * segment tag; virtual nodes (expanded from a rule, not stored) get a dashed
 * frame. Keys are path keys so a part reached through two parents stays
 * unique; `byKey` maps them back to the node for the page.
 */
import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Tag, Tooltip, Tree, type TreeDataNode } from "antd";
import { StarFilled } from "@ant-design/icons";
import type { BopNode } from "../../api";
import { localeTag } from "../../i18n";
import { CasdTag } from "../workbooks/CasdPlacement";

/** Expand everything under this many nodes; above it only the first two levels. */
export const EXPAND_ALL_UNDER = 300;

// ------------------------------------------------------------ formatting

const qtyFormatters = new Map<string, Intl.NumberFormat>();
/** qty_per with up to six decimals (§85: planning items carry ratios like 0.001961), trailing zeros stripped. */
export function fmtQty(v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "";
  const tag = localeTag();
  let f = qtyFormatters.get(tag);
  if (!f) {
    f = new Intl.NumberFormat(tag, { maximumFractionDigits: 6 });
    qtyFormatters.set(tag, f);
  }
  return f.format(v);
}

/** The backend sends a boolean; tolerate the Part column's "Y" in case a row comes through untouched. */
export const isEndPart = (n: { end_part: unknown }): boolean => n.end_part === true || n.end_part === "Y";

/** antd Tag colour per service stage (§69.6: WF blue, BP purple, CP cyan, AS green, FT gold, banks grey). */
export function stageColor(stage: string): string | undefined {
  switch (stage) {
    case "WF":
      return "blue";
    case "BP":
      return "purple";
    case "CP":
      return "cyan";
    case "AS":
      return "green";
    case "FT":
      return "gold";
    default:
      // "WF Bank", "BP Bank" and anything unexpected: grey; no stage → no tag
      return stage ? "default" : undefined;
  }
}

// ------------------------------------------------------------ node title

/** antd Tag colour of an SCM Planning BOM item (§83: the only planning tier the pages show); every other tier draws no tag. */
export function tierColor(tier: BopNode["tier"]): string | undefined {
  return tier === "SNP" ? "geekblue" : undefined;
}

/** The "mapped" chip for a node or parent reached through SrcPartMappingToSNP (§69.8). */
export function LinkTag() {
  const { t } = useTranslation("pages");
  return (
    <Tooltip title={t("bop.node.linkTip")}>
      <Tag className="ds-bop-tag--link">{t("bop.node.link")}</Tag>
    </Tooltip>
  );
}

/** The chips one node is drawn with — also reused by the panel header. */
export function BopNodeTags({ node }: { node: Pick<BopNode, "type" | "service_stage" | "segment"> & Partial<Pick<BopNode, "tier" | "casd" | "casd_via">> }) {
  const { t } = useTranslation("pages");
  const stage = stageColor(node.service_stage);
  const tier = tierColor(node.tier ?? null);
  return (
    <>
      {tier ? <Tag color={tier}>{t("bop.tier.pbom")}</Tag> : null}
      {stage ? <Tag color={stage}>{node.service_stage}</Tag> : null}
      {node.type === "Buy" ? <Tag color="orange">{t("bop.node.buy")}</Tag> : null}
      {node.type === "Inactive" ? <Tag className="ds-bop-tag--inactive">{t("bop.node.inactive")}</Tag> : null}
      {node.segment ? <Tag className="ds-bop-tag--segment">{node.segment}</Tag> : null}
      <CasdTag codes={node.casd} via={node.casd_via} />
    </>
  );
}

function NodeTitle({ node }: { node: BopNode }) {
  const { t } = useTranslation("pages");
  const qty = fmtQty(node.qty_per);
  const cls = `ds-bop-title${node.virtual ? " ds-bop-title--virtual" : ""}${node.link ? " ds-bop-title--link" : ""}`;
  const body = (
    <span className={cls}>
      {isEndPart(node) ? (
        <Tooltip title={t("bop.node.endPartTip")}>
          <StarFilled className="ds-bop-title__star" />
        </Tooltip>
      ) : null}
      <span className="ds-bop-title__part">{node.part}</span>
      <BopNodeTags node={node} />
      {node.link ? (
        <LinkTag />
      ) : qty ? (
        <span className="ds-bop-title__qty">
          ×{qty} {node.uom}
        </span>
      ) : null}
    </span>
  );
  return node.virtual ? <Tooltip title={t("bop.node.virtualTip")}>{body}</Tooltip> : body;
}

// ------------------------------------------------------------------ tree

interface Built {
  data: TreeDataNode[];
  byKey: Map<string, BopNode>;
  count: number;
  /** keys at depth 0 and 1, for the partial expansion of big trees */
  shallowKeys: string[];
  allKeys: string[];
}

function build(root: BopNode): Built {
  const byKey = new Map<string, BopNode>();
  const shallowKeys: string[] = [];
  const allKeys: string[] = [];
  let count = 0;
  const walk = (n: BopNode, parentKey: string, depth: number): TreeDataNode => {
    const key = parentKey ? `${parentKey}/${n.id}` : n.id;
    count += 1;
    byKey.set(key, n);
    const children = (n.children ?? []).map((c) => walk(c, key, depth + 1));
    if (children.length) {
      allKeys.push(key);
      if (depth < 2) shallowKeys.push(key);
    }
    return { key, title: <NodeTitle node={n} />, children, isLeaf: children.length === 0 };
  };
  const data = [walk(root, "", 0)];
  return { data, byKey, count, shallowKeys, allKeys };
}

interface Props {
  root: BopNode;
  selectedKey: string | null;
  onSelect: (key: string, node: BopNode) => void;
  /** double-click on an end part: make it the root */
  onRoot: (node: BopNode) => void;
}

export default function BopTree({ root, selectedKey, onSelect, onRoot }: Props) {
  const built = useMemo(() => build(root), [root]);
  const [expanded, setExpanded] = useState<string[]>([]);

  // a new tree (new root or split level) resets the expansion to the default
  useEffect(() => {
    setExpanded(built.count < EXPAND_ALL_UNDER ? built.allKeys : built.shallowKeys);
  }, [built]);

  return (
    <Tree
      className="ds-bop-tree"
      showLine
      blockNode
      treeData={built.data}
      expandedKeys={expanded}
      onExpand={(keys) => setExpanded(keys.map(String))}
      selectedKeys={selectedKey ? [selectedKey] : []}
      onSelect={(keys, info) => {
        const key = String(info.node.key);
        const node = built.byKey.get(key);
        if (!node) return;
        // antd toggles selection off on a second click; keep the node selected instead
        if (keys.length === 0 && selectedKey === key) return;
        onSelect(key, node);
      }}
      onDoubleClick={(_e, treeNode) => {
        const node = built.byKey.get(String(treeNode.key));
        if (node && isEndPart(node)) onRoot(node);
      }}
    />
  );
}
