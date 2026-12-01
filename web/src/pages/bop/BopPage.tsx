/* /bop — BOM × BOP structure (CONTRACTS.md §69.6). Left: end-part search,
 * split-level control and the TM32 tree; right: the selected node's card;
 * below both, the §69.10 process-flow diagram over the full width.
 * The root (part, site) and the split level live in the URL so a view can be
 * shared; with no part in the URL the first end part is picked. The split is
 * done by the backend in the response only — nothing here writes data.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Alert, Empty, Segmented, Select, Spin, Tag } from "antd";
import { api, errorText, isAbort, type BopCasdSummary, type BopEndPart, type BopNode, type BopNodeOut, type BopRootKind, type BopView, type BopTreeOut } from "../../api";
import { scenarioLabel, useScenario } from "../../app/scenario";
import { Card, EmptyState, PageHeader } from "../../components";
import BopFlow from "./BopFlow";
import CasdByPart from "./CasdByPart";
import { CasdPlacementButton } from "../workbooks/CasdPlacement";
import BopNodePanel from "./BopNodePanel";
import BopTree from "./BopTree";
import "../workbooks/workbooks.css";
import "./bop.css";

const TREE_LEVELS = 12;
const SEARCH_LIMIT = 200;
const SEARCH_DEBOUNCE_MS = 250;

const parseSplit = (v: string | null): number => {
  const n = Number(v);
  return n === 1 || n === 2 || n === 3 ? n : 0;
};

/** First path key (as BopTree builds them) whose node has `id`, or null. */
function findKey(root: BopNode, id: string): string | null {
  const walk = (n: BopNode, parentKey: string): string | null => {
    const key = parentKey ? `${parentKey}/${n.id}` : n.id;
    if (n.id === id) return key;
    for (const c of n.children ?? []) {
      const k = walk(c, key);
      if (k) return k;
    }
    return null;
  };
  return walk(root, "");
}

const ROOT_KINDS: BopRootKind[] = ["end", "pbom"];
const parseKind = (v: string | null): BopRootKind => (ROOT_KINDS.includes(v as BopRootKind) ? (v as BopRootKind) : "end");

/** "part · technology · customer · CASD: stages" — §84: every candidate says where it keeps its CASD */
function endPartLabel(e: BopEndPart, casdText: (stages: string[]) => string): string {
  return [e.part, e.technology, e.customer, e.casd ? casdText(e.casd) : ""].filter(Boolean).join(" · ");
}

/** §84 one line above the tree: the root's planning group, its rule and the nodes of this chain that carry CASD. */
function CasdStrip({ casd, onSelect }: { casd: BopCasdSummary; onSelect: (id: string) => void }) {
  const { t } = useTranslation("pages");
  if (!casd.configured) return <div className="ds-bop-casdstrip ds-bop-casdstrip--none">{t("bop.casd.notConfigured")}</div>;
  const group = casd.group_label || t("bop.casd.noGroup");
  // upstream first, the order the part is built in (the same order the list below uses)
  const points = [...casd.points].sort((a, b) => b.level - a.level);
  const rule = casd.rule.length ? casd.rule.join(", ") : t("bop.casd.ruleNone");
  return (
    <div className={`ds-bop-casdstrip${casd.points.length ? "" : " ds-bop-casdstrip--none"}`}>
      <span className="ds-bop-casdstrip__badge">CASD</span>
      {casd.points.length ? (
        <>
          <span>{t("bop.casd.keptOn")}</span>
          {points.map((p) => (
            <button key={p.id} type="button" className="ds-bop-casdstrip__point" onClick={() => onSelect(p.id)} title={p.via ? t("bop.casd.viaTip", { item: p.via }) : undefined}>
              <Tag color="red">{p.stage}</Tag>
              <span>{p.part}</span>
            </button>
          ))}
        </>
      ) : (
        <span>{t("bop.casd.noStage")}</span>
      )}
      <span className="ds-bop-casdstrip__rule">{t("bop.casd.rule", { group, rule })}</span>
    </div>
  );
}

export default function BopPage() {
  const { t } = useTranslation("pages");
  const { sid, current, loaded, version } = useScenario();
  const [params, setParams] = useSearchParams();
  const part = params.get("part") ?? "";
  const site = params.get("site") ?? "";
  const split = parseSplit(params.get("split"));
  const kind = parseKind(params.get("kind"));
  // §85: opened from the SCM Planning BOM, the tree and the flow show the items only, the site left out
  const view: BopView = kind === "pbom" ? "items" : "parts";

  const setRoot = useCallback(
    (nextPart: string, nextSite: string, nextSplit = split, nextKind = kind) => {
      const sp = new URLSearchParams();
      if (nextPart) sp.set("part", nextPart);
      if (nextSite) sp.set("site", nextSite);
      if (nextSplit) sp.set("split", String(nextSplit));
      if (nextKind !== "end") sp.set("kind", nextKind);
      setParams(sp);
    },
    [setParams, split, kind],
  );

  // ------------------------------------------------------- end-part search
  const [q, setQ] = useState("");
  const [options, setOptions] = useState<BopEndPart[]>([]);
  const [searching, setSearching] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [noEndParts, setNoEndParts] = useState(false);
  const debounce = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    if (!loaded) return;
    if (debounce.current) clearTimeout(debounce.current);
    const ac = new AbortController();
    debounce.current = setTimeout(() => {
      setSearching(true);
      api
        .bopEndParts(sid, q, SEARCH_LIMIT, kind, ac.signal)
        .then((o) => {
          setOptions(o.endparts);
          setSearchError(null);
          if (!q) setNoEndParts(o.endparts.length === 0);
          // no root in the URL yet (or the kind was just switched): take the first candidate
          if (!part && !q && o.endparts.length) setRoot(o.endparts[0].part, o.endparts[0].site);
        })
        .catch((e: unknown) => {
          if (isAbort(e)) return;
          setSearchError(errorText(e));
        })
        .finally(() => {
          if (!ac.signal.aborted) setSearching(false);
        });
    }, SEARCH_DEBOUNCE_MS);
    return () => {
      ac.abort();
      if (debounce.current) clearTimeout(debounce.current);
    };
    // `part` is read once for the first-pick rule; a later root change must not re-search
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sid, q, kind, loaded, version]);

  /** §69.8 switching the root kind clears the selection and refetches the candidates (the effect above picks the first). */
  const changeKind = (next: BopRootKind) => {
    setOptions([]);
    setQ("");
    setSelectedId(null);
    setSelectedKey(null);
    setRoot("", "", split, next);
  };

  const rootId = part ? `${part}@${site}` : "";
  const selectOptions = useMemo(() => {
    const list = options.map((e) => ({ value: e.node, label: endPartLabel(e, (st) => (st.length ? t("bop.casd.optionAt", { stages: st.join(" + ") }) : t("bop.casd.optionNone"))) }));
    if (rootId && !options.some((e) => e.node === rootId)) list.unshift({ value: rootId, label: part });
    return list;
  }, [options, rootId, part, kind, t]);

  // ------------------------------------------------------------------ tree
  const [tree, setTree] = useState<BopTreeOut | null>(null);
  const [treeLoading, setTreeLoading] = useState(false);
  const [treeError, setTreeError] = useState<string | null>(null);

  useEffect(() => {
    if (!loaded || !part) {
      setTree(null);
      setTreeError(null);
      return;
    }
    const ac = new AbortController();
    setTreeLoading(true);
    api
      .bopTree(sid, part, site, TREE_LEVELS, split, ac.signal, view)
      .then((o) => {
        setTree(o);
        setTreeError(null);
      })
      .catch((e: unknown) => {
        if (isAbort(e)) return;
        setTree(null);
        setTreeError(errorText(e));
      })
      .finally(() => {
        if (!ac.signal.aborted) setTreeLoading(false);
      });
    return () => ac.abort();
  }, [sid, part, site, split, view, loaded, version]);

  // ------------------------------------------------------------- selection
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);

  // a fresh tree keeps the selection when the node is still there, else selects the root
  useEffect(() => {
    if (!tree) return;
    const keep = selectedId ? findKey(tree.root, selectedId) : null;
    if (keep) {
      setSelectedKey(keep);
      return;
    }
    setSelectedKey(tree.root.id);
    setSelectedId(tree.root.id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tree]);

  const selectNode = useCallback(
    (id: string) => {
      setSelectedId(id);
      setSelectedKey(tree ? findKey(tree.root, id) : null);
    },
    [tree],
  );

  const [detail, setDetail] = useState<BopNodeOut | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);

  useEffect(() => {
    if (!loaded || !selectedId) {
      setDetail(null);
      setDetailError(null);
      return;
    }
    const ac = new AbortController();
    setDetailLoading(true);
    api
      .bopNode(sid, selectedId, ac.signal)
      .then((o) => {
        setDetail(o);
        setDetailError(null);
      })
      .catch((e: unknown) => {
        if (isAbort(e)) return;
        setDetail(null);
        setDetailError(errorText(e));
      })
      .finally(() => {
        if (!ac.signal.aborted) setDetailLoading(false);
      });
    return () => ac.abort();
  }, [sid, selectedId, loaded, version]);

  // ------------------------------------------------------------------ view
  if (!loaded) {
    return (
      <div className="ds-page">
        <PageHeader kind="workbook" object={t("bop.object")} title={t("bop.title")} />
        <Card>
          <EmptyState title={t("bop.notLoaded")} text={t("bop.notLoadedText")} />
        </Card>
      </div>
    );
  }

  const splitOptions = [
    { value: 0, label: t("bop.split.asIs") },
    { value: 1, label: t("bop.split.l1") },
    { value: 2, label: t("bop.split.l2") },
    { value: 3, label: t("bop.split.l3") },
  ];
  const kindOptions = ROOT_KINDS.map((k) => ({ value: k, label: t(`bop.kind.${k}`) }));

  return (
    <div className="ds-page ds-page--fluid">
      <PageHeader
        kind="workbook"
        object={t("bop.object")}
        title={t("bop.title")}
        meta={
          <>
            {t("page.scenario", { ns: "workbooks" })}
            <b>{scenarioLabel(current, sid)}</b>
            {` · ${t("bop.meta")}`}
          </>
        }
      />
      <div className="ds-bop">
        <Card title={t("bop.tree.title")} flush>
          <div className="ds-bop__tools">
            <div className="ds-bop__tools-row">
              <span className="ds-bop__label">{t("bop.kind.label")}</span>
              <Segmented size="small" options={kindOptions} value={kind} onChange={(v) => changeKind(v as BopRootKind)} />
              <CasdPlacementButton sid={sid} />
            </div>
            <div className="ds-bop__tools-row">
              <span className="ds-bop__label">{t("bop.search.label")}</span>
              <Select
                showSearch
                value={rootId || undefined}
                placeholder={t("bop.search.placeholder")}
                options={selectOptions}
                filterOption={false}
                onSearch={setQ}
                onBlur={() => setQ("")}
                loading={searching}
                notFoundContent={searching ? <Spin size="small" /> : t("bop.search.empty")}
                onSelect={(value: string) => {
                  const e = options.find((o) => o.node === value);
                  if (e) setRoot(e.part, e.site);
                }}
              />
            </div>
            <div className="ds-bop__tools-row">
              <span className="ds-bop__label">{t("bop.split.label")}</span>
              <Segmented size="small" options={splitOptions} value={split} onChange={(v) => setRoot(part, site, Number(v))} />
              {tree ? <span className="ds-bop__meta">{t("bop.tree.meta", { total: tree.total, ms: tree.ms })}</span> : null}
            </div>
            <div className="ds-bop__meta">
              <span>{t("bop.tree.hint")}</span>
              <span>{t("bop.tree.legend")}</span>
              {split > 0 ? <span>{t("bop.tree.splitNote")}</span> : null}
            </div>
          </div>
          {searchError ? <Alert className="ds-bop__alert" type="error" showIcon message={t("bop.search.loadError")} description={searchError} /> : null}
          {noEndParts && !part ? <Alert className="ds-bop__alert" type="info" showIcon message={t("bop.search.noEndParts")} /> : null}
          {tree?.truncated ? <Alert className="ds-bop__alert" type="warning" showIcon message={t("bop.tree.truncated", { total: tree.total })} /> : null}
          {treeError ? <Alert className="ds-bop__alert" type="error" showIcon message={t("bop.tree.loadError")} description={treeError} /> : null}
          {tree?.casd ? <CasdStrip casd={tree.casd} onSelect={selectNode} /> : null}
          <div className="ds-bop__tree">
            {tree ? (
              <Spin spinning={treeLoading}>
                <BopTree
                  root={tree.root}
                  selectedKey={selectedKey}
                  onSelect={(key, node) => {
                    setSelectedKey(key);
                    setSelectedId(node.id);
                  }}
                  onRoot={(node) => setRoot(node.part, node.site)}
                />
              </Spin>
            ) : treeLoading ? (
              <div className="ds-bop__center">
                <Spin />
              </div>
            ) : treeError ? null : (
              <div className="ds-bop__center">
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t("bop.tree.empty")} />
              </div>
            )}
          </div>
        </Card>
        <Card title={t("bop.panel.title")}>
          <BopNodePanel data={detail} loading={detailLoading} error={detailError} nodeId={selectedId} onSelect={selectNode} onSetRoot={(p, s) => setRoot(p, s)} />
        </Card>
      </div>
      {/* §69.10 process flow: full width under the grid, same root and split as the tree */}
      <Card title={t("bop.flow.title")} flush className="ds-bop-flow-card">
        <BopFlow part={part} site={site} split={split} view={view} selectedId={selectedId} onSelect={selectNode} />
      </Card>
      {/* §84 every part and the stage where it keeps its CASD */}
      <Card title={t("bop.casd.title")} flush className="ds-bop-flow-card">
        <CasdByPart sid={sid} kind={kind} loaded={loaded} version={version} currentNode={rootId} onPick={(p, s) => setRoot(p, s)} />
      </Card>
    </div>
  );
}
