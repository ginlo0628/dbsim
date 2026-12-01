/* /hbalance — hierarchy balance (CONTRACTS.md §69.14): the Balance page's
 * monthly cells laid down the SCM Planning BOM (§83: an item under the item it goes into), one row per node, one
 * column per month. The measure selector picks demand / supply / balance;
 * "element rows" inserts the §57.1 elements under each node. Every control
 * lives in the URL so a view can be shared. Read-only.
 */
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Alert, DatePicker, Empty, Input, InputNumber, Segmented, Select, Spin, Switch, Table, Tag, Tooltip } from "antd";
import type { ColumnsType } from "antd/es/table";
import dayjs from "dayjs";
import { api, errorText, isAbort, type BalanceCell, type BopEndPart, type HbNode, type HbTier, type HbalanceOut } from "../../api";
import { scenarioLabel, useScenario } from "../../app/scenario";
import { Card, EmptyState, PageHeader } from "../../components";
import { localeTag } from "../../i18n";
import { stageColor } from "../bop/BopTree";
import { CasdPlacementButton, CasdTag } from "../workbooks/CasdPlacement";
import "../workbooks/workbooks.css";
import "./hbalance.css";

// ------------------------------------------------------------- constants

type Kind = "pbom";
type Measure = "demand" | "supply" | "balance";
/** the §57.1 elements shown as pseudo-rows, in display order */
type Elem = "orders" | "forecast" | "onhand" | "sr" | "fe_supply" | "wip" | "planned" | "supply" | "demand" | "balance" | "casd";

const MEASURES: Measure[] = ["demand", "supply", "balance"];
const ELEMENTS: Elem[] = ["orders", "forecast", "onhand", "sr", "fe_supply", "wip", "planned", "supply", "demand", "balance", "casd"];
const MONTHS = { min: 1, max: 36, def: 12 };
/** expand everything up to this many nodes; above it only the roots */
const EXPAND_ALL_UNTIL = 60;
const SEARCH_DEBOUNCE_MS = 300;
const COL_W = { title: 360, shortage: 110, month: 110 };

/** §83: one structure only — the SCM Planning BOM (the CASDP / JDP tiers are gone from the page) */
const parseKind = (_v: string | null): Kind => "pbom";
const parseMeasure = (v: string | null): Measure => (MEASURES.includes(v as Measure) ? (v as Measure) : "balance");
const parseMonths = (v: string | null): number => {
  const n = Math.round(Number(v));
  return Number.isFinite(n) && n >= MONTHS.min && n <= MONTHS.max ? n : MONTHS.def;
};
const isMonth = (v: string): boolean => /^\d{4}-\d{2}$/.test(v);

// ------------------------------------------------------------ formatting

const formatters = new Map<string, Intl.NumberFormat>();
function fmtCell(v: number | null | undefined): ReactNode {
  if (v === null || v === undefined || !Number.isFinite(v)) return <span className="ds-hb__num ds-hb__num--none">–</span>;
  if (v === 0) return <span className="ds-hb__num ds-hb__num--zero">0</span>;
  const tag = localeTag();
  let f = formatters.get(tag);
  if (!f) {
    f = new Intl.NumberFormat(tag, { maximumFractionDigits: 1 });
    formatters.set(tag, f);
  }
  return <span className="ds-hb__num">{f.format(v)}</span>;
}

// ------------------------------------------------------------------ rows

interface Row {
  key: string;
  node: string;
  part: string;
  tier: HbTier | null;
  uom: string | null;
  /** §83: the item's stage and the stages it carries CASD for */
  stage?: string | null;
  casd_at?: string[];
  repeat?: boolean;
  tm6: string;
  cells: Record<string, BalanceCell>;
  shortage_total: number | null;
  /** set on the pseudo-rows the "element rows" switch inserts */
  element?: Elem;
  children?: Row[];
}

/** Tree → table rows with path-scoped keys; element pseudo-rows go before the child nodes. */
function buildRows(tree: HbNode[], elements: boolean): { rows: Row[]; branchKeys: string[]; rootKeys: string[] } {
  const branchKeys: string[] = [];
  const rootKeys: string[] = [];
  const walk = (n: HbNode, parentKey: string, depth: number): Row => {
    const key = parentKey ? `${parentKey}/${n.node}` : n.node;
    const base: Omit<Row, "children" | "key"> = {
      node: n.node,
      part: n.part,
      tier: n.tier,
      uom: n.uom,
      stage: n.stage,
      casd_at: n.casd_at,
      repeat: n.repeat,
      tm6: n.tm6,
      cells: n.cells ?? {},
      shortage_total: n.shortage_total,
    };
    const elemRows: Row[] = elements
      ? ELEMENTS.map((e) => ({ ...base, key: `${key}#${e}`, tier: null, uom: null, stage: null, casd_at: undefined, repeat: false, element: e }))
      : [];
    const childRows = (n.children ?? []).map((c) => walk(c, key, depth + 1));
    const children = [...elemRows, ...childRows];
    if (children.length) branchKeys.push(key);
    if (depth === 0) rootKeys.push(key);
    return { ...base, key, children: children.length ? children : undefined };
  };
  const rows = tree.map((n) => walk(n, "", 0));
  return { rows, branchKeys, rootKeys };
}

// ------------------------------------------------------------------ page

export default function HbalancePage() {
  const { t } = useTranslation("pages");
  const { sid, current, loaded, version } = useScenario();
  const [params, setParams] = useSearchParams();
  const kind = parseKind(params.get("kind"));
  const root = params.get("root") ?? "";
  const months = parseMonths(params.get("months"));
  const fromRaw = params.get("from") ?? "";
  const from = isMonth(fromRaw) ? fromRaw : "";
  const measure = parseMeasure(params.get("measure"));
  const elements = params.get("elements") === "1";

  const update = useCallback(
    (patch: Partial<{ kind: Kind; root: string; months: number; from: string; measure: Measure; elements: boolean }>) => {
      const next = { kind, root, months, from, measure, elements, ...patch };
      const sp = new URLSearchParams();
      if (next.root) sp.set("root", next.root);
      if (next.months !== MONTHS.def) sp.set("months", String(next.months));
      if (next.from) sp.set("from", next.from);
      if (next.measure !== "balance") sp.set("measure", next.measure);
      if (next.elements) sp.set("elements", "1");
      setParams(sp);
    },
    [kind, root, months, from, measure, elements, setParams],
  );

  // ---------------------------------------------------------- quick search
  const [qInput, setQInput] = useState("");
  const [q, setQ] = useState("");
  useEffect(() => {
    if (qInput === q) return;
    const tm = setTimeout(() => setQ(qInput), SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(tm);
  }, [qInput, q]);

  // ----------------------------------------------------------- root search
  const [rootQ, setRootQ] = useState("");
  const [rootOptions, setRootOptions] = useState<BopEndPart[]>([]);
  const [rootSearching, setRootSearching] = useState(false);
  const rootDebounce = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    if (!loaded) return;
    if (rootDebounce.current) clearTimeout(rootDebounce.current);
    const ac = new AbortController();
    rootDebounce.current = setTimeout(() => {
      setRootSearching(true);
      api
        .bopEndParts(sid, rootQ, 200, kind, ac.signal)
        .then((o) => setRootOptions(o.endparts))
        .catch((e: unknown) => {
          if (!isAbort(e)) setRootOptions([]);
        })
        .finally(() => {
          if (!ac.signal.aborted) setRootSearching(false);
        });
    }, SEARCH_DEBOUNCE_MS);
    return () => {
      ac.abort();
      if (rootDebounce.current) clearTimeout(rootDebounce.current);
    };
  }, [sid, rootQ, kind, loaded, version]);

  const rootSelectOptions = useMemo(() => {
    const list = rootOptions.map((e) => ({ value: e.node, label: [e.part, e.casdp].filter(Boolean).join(" · ") }));
    if (root && !rootOptions.some((e) => e.node === root)) list.unshift({ value: root, label: root });
    return list;
  }, [rootOptions, root]);

  // ------------------------------------------------------------------ data
  const [data, setData] = useState<HbalanceOut | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!loaded) {
      setData(null);
      return;
    }
    const ac = new AbortController();
    setLoading(true);
    api
      .hbalance(sid, { root, kind, months, from, q }, ac.signal)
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
  }, [sid, root, kind, months, from, q, loaded, version]);

  const built = useMemo(() => buildRows(data?.tree ?? [], elements), [data, elements]);
  const [expanded, setExpanded] = useState<string[]>([]);
  useEffect(() => {
    if (!data) {
      setExpanded([]);
      return;
    }
    setExpanded(data.total <= EXPAND_ALL_UNTIL ? built.branchKeys : built.rootKeys);
  }, [data, built]);

  // --------------------------------------------------------------- columns
  const monthCols = data?.months ?? [];
  const columns = useMemo<ColumnsType<Row>>(() => {
    const cols: ColumnsType<Row> = [
      {
        key: "title",
        title: t("hbalance.cols.node"),
        fixed: "left",
        width: COL_W.title,
        render: (_v, r) =>
          r.element ? (
            <span className="ds-hb__elem">{t(`hbalance.elem.${r.element}`)}</span>
          ) : (
            <span className="ds-hb__title">
              <Tooltip title={`${r.node}${r.tm6 ? ` · ${r.tm6}` : ""}`}>
                <span className="ds-hb__part">{r.part}</span>
              </Tooltip>
              {r.stage ? <Tag color={stageColor(r.stage)}>{r.stage}</Tag> : null}
              <CasdTag codes={r.casd_at} />
              {r.repeat ? (
                <Tooltip title={t("hbalance.repeatTip")}>
                  <span className="ds-hb__repeat">{t("hbalance.repeat")}</span>
                </Tooltip>
              ) : null}
              {r.uom ? <Tag>{r.uom}</Tag> : null}
            </span>
          ),
      },
      {
        key: "shortage",
        title: t("hbalance.cols.shortage"),
        fixed: "left",
        width: COL_W.shortage,
        align: "right",
        onCell: (r) => ({
          className: `ds-hb__cell--shortage${!r.element && (r.shortage_total ?? 0) > 0 ? " ds-hb__cell--bad" : ""}`,
        }),
        render: (_v, r) => (r.element ? null : fmtCell(r.shortage_total)),
      },
      ...monthCols.map<ColumnsType<Row>[number]>((m) => ({
        key: m,
        title: m,
        width: COL_W.month,
        align: "right",
        onCell: (r) => {
          const c = r.cells[m];
          return { className: !r.element && measure === "balance" && c?.short ? "ds-hb__cell--short" : "" };
        },
        render: (_v, r) => {
          const c = r.cells[m];
          if (!c) return fmtCell(null);
          return fmtCell(r.element ? c[r.element] : c[measure]);
        },
      })),
    ];
    return cols;
  }, [monthCols, measure, t]);

  // ------------------------------------------------------------------ view
  if (!loaded) {
    return (
      <div className="ds-page">
        <PageHeader kind="balance" object={t("hbalance.object")} title={t("hbalance.title")} />
        <Card>
          <EmptyState title={t("hbalance.notLoaded")} text={t("hbalance.notLoadedText")} />
        </Card>
      </div>
    );
  }

  const scrollX = COL_W.title + COL_W.shortage + monthCols.length * COL_W.month;

  return (
    <div className="ds-page ds-page--fluid">
      <PageHeader
        kind="balance"
        object={t("hbalance.object")}
        title={t("hbalance.title")}
        meta={
          <>
            {t("page.scenario", { ns: "workbooks" })}
            <b>{scenarioLabel(current, sid)}</b>
            {` · ${t("hbalance.meta")}`}
          </>
        }
      />
      <Card
        flush
        foot={
          <div className="ds-hb__foot">
            <span>{t("hbalance.foot.note")}</span>
            {data?.truncated ? <span className="ds-hb__warn">{t("hbalance.truncated")}</span> : null}
            {data ? <span>{t("hbalance.foot.meta", { total: data.total, ms: data.ms })}</span> : null}
          </div>
        }
      >
        <div className="ds-hb__tools">
          <span className="ds-hb__tool">
            <CasdPlacementButton sid={sid} />
          </span>
          <span className="ds-hb__tool">
            {t("hbalance.root.label")}
            <Select
              size="small"
              showSearch
              allowClear
              value={root || undefined}
              placeholder={t("hbalance.root.placeholder")}
              options={rootSelectOptions}
              filterOption={false}
              onSearch={setRootQ}
              onBlur={() => setRootQ("")}
              loading={rootSearching}
              notFoundContent={rootSearching ? <Spin size="small" /> : t("hbalance.root.empty")}
              onChange={(v?: string) => update({ root: v ?? "" })}
            />
          </span>
          <span className="ds-hb__tool">
            {t("hbalance.months")}
            <InputNumber size="small" min={MONTHS.min} max={MONTHS.max} value={months} style={{ width: 70 }} onChange={(v) => update({ months: parseMonths(v === null ? null : String(v)) })} />
          </span>
          <span className="ds-hb__tool">
            {t("hbalance.from")}
            <DatePicker
              size="small"
              picker="month"
              value={from ? dayjs(from, "YYYY-MM") : null}
              placeholder={dayjs().format("YYYY-MM")}
              onChange={(d) => update({ from: d ? d.format("YYYY-MM") : "" })}
              style={{ width: 120 }}
            />
          </span>
          <span className="ds-hb__tool">
            {t("hbalance.measure.label")}
            <Segmented
              size="small"
              value={measure}
              options={MEASURES.map((m) => ({ value: m, label: t(`hbalance.measure.${m}`) }))}
              onChange={(v) => update({ measure: v as Measure })}
            />
          </span>
          <span className="ds-hb__tool">
            <Switch size="small" checked={elements} onChange={(v) => update({ elements: v })} />
            {t("hbalance.elements")}
          </span>
          <span className="ds-hb__tool">
            <Input size="small" allowClear placeholder={t("hbalance.search.placeholder")} value={qInput} onChange={(e) => setQInput(e.target.value)} style={{ width: 200 }} />
          </span>
          <span className="ds-hb__tool" style={{ color: "var(--ds-muted)" }}>
            {t("hbalance.hint")}
          </span>
        </div>
        {error ? <Alert className="ds-hb__alert" type="error" showIcon message={t("hbalance.loadError")} description={error} /> : null}
        {!data && loading ? (
          <div className="ds-hb__center">
            <Spin />
          </div>
        ) : data && built.rows.length === 0 ? (
          <div className="ds-hb__center">
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t("hbalance.empty")} />
          </div>
        ) : data ? (
          <Table<Row>
            className="ds-hb__table"
            size="small"
            loading={loading}
            columns={columns}
            dataSource={built.rows}
            rowKey="key"
            pagination={false}
            sticky
            scroll={{ x: scrollX }}
            rowClassName={(r) => (r.element ? "ds-hb__row--elem" : "")}
            expandable={{
              expandedRowKeys: expanded,
              onExpandedRowsChange: (keys) => setExpanded(keys.map(String)),
            }}
            onRow={(r) => ({
              onDoubleClick: () => {
                if (!r.element) update({ root: r.node });
              },
            })}
          />
        ) : null}
      </Card>
    </div>
  );
}
