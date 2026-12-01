/* The right half of /bop (CONTRACTS.md §69.6): one node's card — attributes,
 * the BOP rule chain as a step bar (current segment highlighted, alternative
 * routes as tags), the four master-data tables, plan numbers, parents and the
 * raw TM32 row. Everything comes from one /bop/node call made by the page.
 */
import { type ReactNode, useMemo } from "react";
import { useTranslation } from "react-i18next";
import { Alert, Button, Collapse, Descriptions, Empty, Spin, Steps, Table, Tag, Tooltip } from "antd";
import type { ColumnsType } from "antd/es/table";
import { StarFilled } from "@ant-design/icons";
import type { BopMapping, BopNodeOut, BopParentRef, BopPlan, BopPolicy, BopRule, BopSegment } from "../../api";
import { BopNodeTags, LinkTag, fmtQty, isEndPart } from "./BopTree";

/** Rows per small table before the "+N more" line. */
const MAX_ROWS = 8;

type Rec = Record<string, unknown>;

// ------------------------------------------------------------ formatting

function cell(v: unknown): ReactNode {
  if (v === null || v === undefined || v === "") return <span style={{ color: "var(--ds-muted)" }}>–</span>;
  if (typeof v === "number") return fmtQty(v);
  if (typeof v === "boolean") return v ? "Y" : "N";
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
}

/** The primary route (§69.4): "All", else the policy's alt_default, else the smallest route string. */
export function primaryRoute(rule: BopRule, policy: BopPolicy | null): string {
  const routes = Array.from(new Set(rule.segments.map((s) => s.route)));
  if (routes.includes("All")) return "All";
  if (policy?.alt_default && routes.includes(policy.alt_default)) return policy.alt_default;
  return routes.slice().sort()[0] ?? "";
}

const segLevels = (s: BopSegment): string => [s.l1, s.l2, s.l3].filter(Boolean).join(" / ");

// ------------------------------------------------------------ small table

interface SmallTableProps {
  title: string;
  rows: Rec[];
  columns: { key: string; title: string }[];
}

function SmallTable({ title, rows, columns }: SmallTableProps) {
  const { t } = useTranslation("pages");
  const cols: ColumnsType<Rec> = columns.map((c) => ({
    key: c.key,
    title: c.title,
    dataIndex: c.key,
    render: (v: unknown) => cell(v),
  }));
  const shown = rows.slice(0, MAX_ROWS);
  return (
    <div className="ds-bop-panel__table">
      <h3>{title}</h3>
      {rows.length === 0 ? (
        <div className="ds-bop-panel__empty-rows">{t("bop.panel.noRows")}</div>
      ) : (
        <>
          <Table<Rec> size="small" pagination={false} columns={cols} dataSource={shown} rowKey={(_r, i) => String(i)} />
          {rows.length > MAX_ROWS ? <div className="ds-bop-panel__more">{t("bop.panel.more", { n: rows.length - MAX_ROWS })}</div> : null}
        </>
      )}
    </div>
  );
}

// ------------------------------------------------------------ rule chain

function RuleChain({ rule, policy }: { rule: BopRule | null; policy: BopPolicy | null }) {
  const { t } = useTranslation("pages");
  const view = useMemo(() => {
    if (!rule) return null;
    const route = primaryRoute(rule, policy);
    const primary = rule.segments.filter((s) => s.route === route).sort((a, b) => a.seq - b.seq);
    const currentIdx = primary.findIndex((s) => s.current);
    const alts = new Map<string, BopSegment[]>();
    rule.segments
      .filter((s) => s.route !== route)
      .sort((a, b) => a.seq - b.seq)
      .forEach((s) => {
        const list = alts.get(s.route) ?? [];
        list.push(s);
        alts.set(s.route, list);
      });
    return { route, primary, currentIdx, alts };
  }, [rule, policy]);

  if (!rule || !view) return <div className="ds-bop-panel__muted">{t("bop.panel.chainNone")}</div>;

  const items = view.primary.map((s, i) => ({
    title: s.code,
    description: (
      <>
        {segLevels(s)}
        {s.site_type ? <div>{s.site_type}</div> : null}
      </>
    ),
    status: (view.currentIdx < 0 ? "wait" : i < view.currentIdx ? "finish" : i === view.currentIdx ? "process" : "wait") as
      | "wait"
      | "finish"
      | "process",
  }));

  return (
    <div className="ds-bop-panel__chain">
      <div className="ds-bop-panel__muted" style={{ marginTop: 0, marginBottom: 8 }}>
        {t("bop.panel.ruleMeta", {
          id: rule.id,
          technology: rule.technology || "–",
          stage: rule.service_stage || "–",
          bsm: rule.bsm || "–",
          resolution: rule.resolution || "–",
          value: rule.value || "–",
        })}
        {" · "}
        {t("bop.panel.primaryRoute", { route: view.route || "–" })}
      </div>
      <Steps size="small" direction="horizontal" items={items} />
      {view.alts.size > 0 ? (
        <div className="ds-bop-panel__alts">
          <span>{t("bop.panel.altRoutes")}:</span>
          {Array.from(view.alts.entries()).map(([route, segs]) => (
            <Tooltip key={route} title={segs.map((s) => `${s.seq}. ${s.code} (${segLevels(s)}${s.site_type ? `, ${s.site_type}` : ""})`).join("\n")}>
              <Tag>
                {route}: {segs.map((s) => s.code).join(" → ")}
              </Tag>
            </Tooltip>
          ))}
        </div>
      ) : null}
      <div className="ds-bop-panel__muted">
        {policy
          ? t("bop.panel.policy", { split: policy.split_level, altRule: policy.alt_rule || "Default", altDefault: policy.alt_default || "–" })
          : t("bop.panel.policyNone")}
      </div>
    </div>
  );
}

// ------------------------------------------------------------ trunk mapping (§69.8)

const MAPPING_KEYS: { key: keyof Pick<BopMapping, "tm6" | "snp">; label: string }[] = [
  { key: "tm6", label: "TM6" },
  { key: "snp", label: "SCM Planning BOM" },
];

function MappingBlock({ mapping, onSelect, onSetRoot }: { mapping: BopMapping | null; onSelect: (name: string) => void; onSetRoot: (name: string) => void }) {
  const { t } = useTranslation("pages");
  if (!mapping) return <div className="ds-bop-panel__muted" style={{ marginTop: 0 }}>{t("bop.panel.mappingNone")}</div>;
  const items = MAPPING_KEYS.map(({ key, label }) => {
    const name = mapping[key];
    return {
      key,
      label,
      children: name ? (
        <span className="ds-bop-panel__map-value">
          <Button type="link" size="small" onClick={() => onSelect(name)}>
            {name}
          </Button>
          <Button type="link" size="small" className="ds-bop-panel__map-root" onClick={() => onSetRoot(name)}>
            {t("bop.panel.setRoot")}
          </Button>
        </span>
      ) : (
        cell(null)
      ),
    };
  });
  return (
    <>
      <Descriptions size="small" column={1} bordered items={items} />
      {mapping.src_parts ? <div className="ds-bop-panel__muted">{t("bop.panel.srcParts", { n: mapping.src_parts.length })}</div> : null}
    </>
  );
}

// ------------------------------------------------------------ plan numbers

const PLAN_KEYS: (keyof BopPlan)[] = ["onhand", "demand", "sched_receipt", "planned_receipt", "projected_min", "late_days", "planned_orders"];

function PlanRow({ plan }: { plan: BopPlan | null | undefined }) {
  const { t } = useTranslation("pages");
  return (
    <div className="ds-bop-panel__stats">
      {PLAN_KEYS.map((k) => {
        const v = plan?.[k] ?? null;
        const late = k === "late_days" && typeof v === "number" && v > 0;
        return (
          <div className="ds-bop-panel__stat" key={k}>
            <div className="ds-bop-panel__stat-label">{t(`bop.panel.planKeys.${k}`)}</div>
            <div className={`ds-bop-panel__stat-value${late ? " ds-bop-panel__stat-value--late" : ""}`}>{cell(v)}</div>
          </div>
        );
      })}
    </div>
  );
}

// ------------------------------------------------------------------ panel

interface Props {
  data: BopNodeOut | null;
  loading: boolean;
  error: string | null;
  /** the id the page asked for (shown while loading) */
  nodeId: string | null;
  /** a node id, or (from the mapping block) a bare part name the backend resolves to its first site */
  onSelect: (nodeId: string) => void;
  /** site "" = let the backend pick the part's first site */
  onSetRoot: (part: string, site: string) => void;
}

export default function BopNodePanel({ data, loading, error, nodeId, onSelect, onSetRoot }: Props) {
  const { t } = useTranslation("pages");

  if (!nodeId) {
    return (
      <div className="ds-bop__center">
        <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t("bop.panel.empty")} />
      </div>
    );
  }
  if (error) return <Alert type="error" showIcon message={t("bop.panel.loadError")} description={error} />;
  if (!data) {
    return (
      <div className="ds-bop__center">
        <Spin />
      </div>
    );
  }

  const n = data.node;
  // §83: the CASDP / JDP parts are no longer a tier of the pages, so they are not listed as parents
  const shownParents = (data.parents ?? []).filter((x: BopParentRef) => !/^(CASDP|JDP)-/.test(x.node));
  const yesNo = (b: boolean) => (b ? t("bop.panel.yes") : t("bop.panel.no"));
  const attrs = [
    { key: "type", label: t("bop.panel.type"), value: n.type },
    { key: "uom", label: t("bop.panel.uom"), value: n.uom },
    { key: "service_stage", label: t("bop.panel.serviceStage"), value: n.service_stage },
    { key: "segment", label: t("bop.panel.segment"), value: n.segment },
    { key: "rule", label: t("bop.panel.rule"), value: n.rule },
    { key: "technology", label: t("bop.panel.technology"), value: n.technology },
    { key: "material_category", label: t("bop.panel.materialCategory"), value: n.material_category },
    { key: "comp_type", label: t("bop.panel.compType"), value: n.comp_type },
    { key: "site", label: t("bop.panel.site"), value: n.site },
    { key: "end_part", label: t("bop.panel.endPart"), value: yesNo(isEndPart(n)) },
  ];
  const cols = (keys: [string, string][]) => keys.map(([key, label]) => ({ key, title: t(`bop.panel.cols.${label}`) }));
  const rawEntries = data.raw ? Object.entries(data.raw) : [];

  return (
    <Spin spinning={loading}>
      <div className="ds-bop-panel">
        <div className="ds-bop-panel__head">
          {isEndPart(n) ? <StarFilled className="ds-bop-title__star" /> : null}
          <span className="ds-bop-panel__id">{n.id}</span>
          <BopNodeTags node={n} />
          {n.link ? <LinkTag /> : null}
          {n.virtual ? (
            <Tooltip title={t("bop.node.virtualTip")}>
              <Tag style={{ borderStyle: "dashed" }}>{t("bop.node.virtual")}</Tag>
            </Tooltip>
          ) : null}
          <span className="ds-bop-panel__spacer" />
          <Button size="small" onClick={() => onSetRoot(n.part, n.site)}>
            {t("bop.panel.setRoot")}
          </Button>
        </div>
        {n.pgroup !== undefined && n.pgroup !== null ? (
          <div className="ds-bop-panel__casd">
            {t("bop.casd.panelGroup", { group: n.pgroup || t("bop.casd.noGroup") })}
            {" · "}
            {n.casd?.length
              ? n.casd_via
                ? t("bop.casd.panelHereVia", { codes: n.casd.join(", "), item: n.casd_via })
                : t("bop.casd.panelHere", { codes: n.casd.join(", ") })
              : t("bop.casd.panelNot")}
          </div>
        ) : null}

        <section>
          <h3>{t("bop.panel.attrs")}</h3>
          <Descriptions size="small" column={2} bordered items={attrs.map((a) => ({ key: a.key, label: a.label, children: cell(a.value) }))} />
        </section>

        <section>
          <h3>{t("bop.panel.mapping")}</h3>
          <MappingBlock mapping={data.mapping ?? null} onSelect={onSelect} onSetRoot={(name) => onSetRoot(name, "")} />
        </section>

        <section>
          <h3>{t("bop.panel.chain")}</h3>
          <RuleChain rule={data.rule} policy={data.policy} />
        </section>

        <section className="ds-bop-panel__tables">
          <SmallTable
            title={t("bop.panel.sources")}
            rows={data.sources ?? []}
            columns={cols([
              ["Type", "type"],
              ["SupplierId", "supplier"],
              ["Priority", "priority"],
              ["FixedLeadTime", "leadTime"],
              ["Yield", "yield"],
            ])}
          />
          <SmallTable
            title={t("bop.panel.constraints")}
            rows={data.constraints ?? []}
            columns={cols([
              ["ConstraintName", "constraintName"],
              ["ConstraintSite", "constraintSite"],
              ["ConstraintFactor", "factor"],
            ])}
          />
          <SmallTable
            title={t("bop.panel.yields")}
            rows={data.yields ?? []}
            columns={cols([
              ["YieldItem", "yieldItem"],
              ["EffectiveDate", "effectiveDate"],
              ["YieldValue", "yieldValue"],
            ])}
          />
          <SmallTable
            title={t("bop.panel.leadTimes")}
            rows={data.lead_times ?? []}
            columns={cols([
              ["EffectiveDate", "effectiveDate"],
              ["LeadTime", "leadTimeValue"],
            ])}
          />
        </section>

        <section>
          <h3>{t("bop.panel.plan")}</h3>
          <PlanRow plan={data.plan} />
        </section>

        <section>
          <h3>{t("bop.panel.parents")}</h3>
          {shownParents.length ? (
            <div className="ds-bop-panel__parents">
              {shownParents.map((p: BopParentRef) => (
                <Button key={p.node} size="small" type="link" className="ds-bop-panel__parent" onClick={() => onSelect(p.node)} style={{ padding: 0, height: "auto" }}>
                  {p.node}
                  {p.link ? <LinkTag /> : fmtQty(p.qty_per) ? <span className="ds-bop-title__qty">×{fmtQty(p.qty_per)}</span> : null}
                </Button>
              ))}
            </div>
          ) : (
            <div className="ds-bop-panel__muted" style={{ marginTop: 0 }}>
              {t("bop.panel.parentsNone")}
            </div>
          )}
        </section>

        <Collapse
          size="small"
          className="ds-bop-panel__raw"
          items={[
            {
              key: "raw",
              label: t("bop.panel.raw"),
              children: rawEntries.length ? (
                <Descriptions size="small" column={2} bordered items={rawEntries.map(([k, v]) => ({ key: k, label: k, children: cell(v) }))} />
              ) : (
                <div className="ds-bop-panel__muted" style={{ marginTop: 0 }}>
                  {t("bop.panel.rawNone")}
                </div>
              ),
            },
          ]}
        />
      </div>
    </Spin>
  );
}
