/* Algorithms (CONTRACTS.md §61.5): the knob registry of §61.3 grouped into the
 * twenty Maestro families of §61.4. Left column = families with their
 * implemented / partial / planned counts; right side = one card per knob
 * (Maestro name, scope, description in the UI language, status badge, wave,
 * current value). A knob stored in a control table is edited inline — every
 * row of that table gets a Select / InputNumber / Input on the knob's column,
 * written through the existing cell endpoint, so the same dirty badge and
 * "Save to disk" button as the Control tables tab apply. A knob stored on an
 * input row (part / source / order / BOM) shows "per part" and links to the
 * table. The search covers name, Maestro name and both descriptions; the
 * "Catalog" view lists the 633 Maestro entries read-only with the knob each
 * one maps to. The family rail stays in both views — knob status counts in
 * the Knobs view, registered / total entry counts in the Catalog view — so
 * the family filter is always visible while it applies. §63 / §64: an
 * implemented knob read by a global pass (read_by "global") carries a
 * "Decision" badge — its outcome is a decision table (ConstraintDeferral,
 * SubstitutionDecision, AllocationDecision, MlsDecision) recomputed on every
 * plan, not a stored value; a planned knob with the same read_by is not yet a
 * decision anywhere, so it gets no badge — and scope "site" joins the scope list.
 */
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { Alert, App as AntApp, Button, Input, InputNumber, Segmented, Select, Tag, Tooltip } from "antd";
import type { ColumnsType } from "antd/es/table";
import { LinkOutlined, ReloadOutlined, SaveOutlined, SearchOutlined } from "@ant-design/icons";
import {
  api,
  errorText,
  KNOB_FAMILIES,
  type KnobCatalogEntry,
  type KnobCurrent,
  type KnobFamilyOut,
  type KnobOut,
  type KnobReadBy,
  type KnobScope,
  type KnobStatus,
  type KnobValues,
  type KnobsCatalogOut,
  type Layer,
  type TableOut,
} from "../../../api";
import { BASE_SID, fmtTime, useScenario } from "../../../app/scenario";
import { Card, ListView, StatusBadge, fmt, type BadgeKind } from "../../../components";
import { currentLang } from "../../../i18n";
import { LoadError, Loading, fmtCell, useLoad } from "./common";

const ALL = "all";
const STATUSES: KnobStatus[] = ["implemented", "partial", "planned"];
/** The shared badge already has a green / amber / grey trio; the label is overridden with the knob status. */
const STATUS_BADGE: Record<KnobStatus, BadgeKind> = { implemented: "committed", partial: "pending", planned: "base" };
/** KnobScope values with a dictionary entry (scope.* / perRow.*); any other scope string is shown as is. */
const SCOPES = new Set<KnobScope | string>(["global", "part", "partsource", "order", "bom", "group", "customer", "site"]);
/** Knobs read by this pass are decisions (§63 / §64): recomputed on every plan, written as decision tables. */
const DECISION_READ_BY: KnobReadBy = "global";
/** Control tables named by §22 / §60 / §61.3 / §63 / §64 — the fallback when /api/tables cannot tell the layer. */
const CONTROL_FALLBACK = new Set([
  "PartType",
  "DemandType",
  "BOMType",
  "ForecastCategory",
  "ConversionPolicy",
  "ProductGroup",
  "OrderPolicy",
  "SupplyType",
  "SupplyStatus",
  "SafetyStockPolicy",
  "OrderPriority",
  "GlobalSetting",
  "ConstraintType",
  "AlternatePartType",
  "SubstituteGroupType",
  // §64.5 / §64.6
  "MultiLevelSearchRule",
  "DaysSupplyPolicy",
  // §74
  "AttributeMapType",
]);

type View = "knobs" | "catalog";
type Row = Record<string, unknown>;

// ------------------------------------------------------------ formatting

const isStatus = (s: unknown): s is KnobStatus => s === "implemented" || s === "partial" || s === "planned";

function isRange(v: KnobValues | string | undefined): v is [number, number] {
  return Array.isArray(v) && v.length === 2 && typeof v[0] === "number" && typeof v[1] === "number";
}

function enumValues(v: KnobValues | string | undefined): string[] | null {
  if (!Array.isArray(v) || isRange(v)) return null;
  return v.map(String);
}

/** enum values as "A | B | C", an int range as "min … max", a plain string as is. */
function fmtValues(v: KnobValues | string | undefined): string {
  if (v === null || v === undefined) return "";
  if (typeof v === "string") return v;
  if (isRange(v)) return `${fmt(v[0])} … ${fmt(v[1])}`;
  return v.map(String).join(" | ");
}

/** The §61.5 "current" summary in one line, whatever shape the backend chose for it. */
function fmtCurrent(c: KnobCurrent | undefined): string {
  if (c === null || c === undefined || c === "") return "";
  if (typeof c !== "object") return fmtCell(c);
  const entries: [string, unknown][] = Array.isArray(c)
    ? c.map((x, i): [string, unknown] => {
        if (Array.isArray(x) && x.length === 2) return [String(x[0]), x[1]];
        if (x && typeof x === "object") {
          const o = x as Record<string, unknown>;
          const k = o.id ?? o.key ?? o.row ?? o.value ?? i;
          return [String(k), "current" in o ? o.current : (o.val ?? o.value ?? JSON.stringify(o))];
        }
        return [String(i), x];
      })
    : Object.entries(c as Record<string, unknown>);
  if (entries.length === 1 && entries[0][0] === "rows" && typeof entries[0][1] === "object") return fmtCurrent(entries[0][1] as KnobCurrent);
  const shown = entries.slice(0, 6).map(([k, v]) => `${k}: ${fmtCell(v)}`);
  return entries.length > 6 ? `${shown.join(" · ")} · +${fmt(entries.length - 6)}` : shown.join(" · ");
}

/**
 * The catalog file as a flat list. The file is {source, fields, count, mapped,
 * entries}: `entries` is the list; `fields` is also an array (of column names)
 * and precedes it, so it must never be mistaken for the entries. A bare list
 * is accepted too.
 */
function catalogEntries(out: KnobsCatalogOut | null): KnobCatalogEntry[] {
  if (!out) return [];
  if (Array.isArray(out)) return out;
  if (Array.isArray(out.entries)) return out.entries;
  const list = Object.values(out as unknown as Record<string, unknown>).find(
    (v) => Array.isArray(v) && v.every((x) => x && typeof x === "object" && "name" in (x as object)),
  );
  return list ? (list as KnobCatalogEntry[]) : [];
}

const lower = (s: unknown): string => (s === null || s === undefined ? "" : String(s).toLowerCase());

function knobMatches(k: KnobOut, q: string): boolean {
  return !q || [k.name, k.maestro, k.en, k.zh, k.table, k.column].some((s) => lower(s).includes(q));
}

function catalogMatches(e: KnobCatalogEntry, q: string): boolean {
  return !q || [e.name, e.family, e.kind, e.our_knob, fmtValues(e.values)].some((s) => lower(s).includes(q));
}

// ------------------------------------------------------------ table cache

interface TableState {
  data: TableOut | null;
  err: string | null;
  busy: boolean;
}

/**
 * Control-table rows shared by every knob card of the same table, so PartType
 * is fetched once for ProcessingRule, ExplodeRule and SafetyStockRule alike,
 * and a cell written through one card shows in the others.
 */
function useTableCache() {
  const [tables, setTables] = useState<Record<string, TableState>>({});
  const requested = useRef(new Set<string>());
  const load = useCallback((name: string, force = false) => {
    if (!force && requested.current.has(name)) return;
    requested.current.add(name);
    setTables((m) => ({ ...m, [name]: { data: m[name]?.data ?? null, err: null, busy: true } }));
    api
      .table(name, { sid: BASE_SID, limit: 500 })
      .then((d) => setTables((m) => ({ ...m, [name]: { data: d, err: null, busy: false } })))
      .catch((e: unknown) => setTables((m) => ({ ...m, [name]: { data: m[name]?.data ?? null, err: errorText(e), busy: false } })));
  }, []);
  const patch = useCallback((name: string, key: string, col: string, value: unknown) => {
    setTables((m) => {
      const t = m[name]?.data;
      if (!t) return m;
      const ki = t.columns.indexOf(t.key);
      const ci = t.columns.indexOf(col);
      if (ki < 0 || ci < 0) return m;
      const rows = t.rows.map((r) => (String(r[ki]) === key ? r.map((v, i) => (i === ci ? value : v)) : r));
      return { ...m, [name]: { ...m[name], data: { ...t, rows } } };
    });
  }, []);
  const reset = useCallback(() => {
    requested.current.clear();
    setTables({});
  }, []);
  return { tables, load, patch, reset };
}

// ---------------------------------------------------------------- cells

/**
 * Writes one cell; resolves true when the write was accepted. On false the
 * server value did not change, so a cell holding local state falls back to
 * its prop itself (the prop does not change, so no effect fires for it).
 */
type Commit = (value: unknown) => Promise<boolean>;

function TextCell({ value, placeholder, onCommit }: { value: unknown; placeholder?: string; onCommit: Commit }) {
  const outer = value === null || value === undefined ? "" : String(value);
  const [v, setV] = useState(outer);
  useEffect(() => setV(outer), [outer]);
  return (
    <Input
      size="small"
      value={v}
      placeholder={placeholder}
      onChange={(e) => setV(e.target.value)}
      onBlur={() => {
        if (v === outer) return;
        void onCommit(v).then((ok) => {
          if (!ok) setV(outer);
        });
      }}
      onPressEnter={(e) => (e.target as HTMLInputElement).blur()}
    />
  );
}

function NumberCell({
  value,
  integer,
  range,
  placeholder,
  onCommit,
}: {
  value: unknown;
  integer: boolean;
  range: [number, number] | null;
  placeholder?: string;
  onCommit: Commit;
}) {
  const n = typeof value === "number" ? value : value === null || value === undefined || value === "" ? null : Number(value);
  const outer = n !== null && Number.isFinite(n) ? n : null;
  const [v, setV] = useState<number | null>(outer);
  useEffect(() => setV(outer), [outer]);
  const commit = () => {
    if (v === null || !Number.isFinite(v)) {
      setV(outer);
      return;
    }
    const next = integer ? Math.round(v) : v;
    if (next === outer) return;
    void onCommit(next).then((ok) => {
      if (!ok) setV(outer);
    });
  };
  return (
    <InputNumber
      size="small"
      min={range ? range[0] : undefined}
      max={range ? range[1] : undefined}
      precision={integer ? 0 : undefined}
      value={v}
      placeholder={placeholder}
      onChange={(x) => setV(x)}
      onBlur={commit}
      onPressEnter={(e) => (e.target as HTMLInputElement).blur()}
      style={{ width: "100%" }}
    />
  );
}

/** The built-in default the resolver falls back to for a blank cell of this row (§61.2 tier 5). */
function defaultFor(knob: KnobOut, rowKey: string): unknown {
  const by = knob.defaults_by_value;
  return by && rowKey in by ? by[rowKey] : knob.default;
}

/**
 * The editor for one cell of the knob's column, by the knob's kind (ControlTab's
 * pattern: enum → Select, number → InputNumber, else Input). A blank cell
 * shows the knob's default as the placeholder, because that is what the
 * engine reads for it.
 */
function KnobEditor({
  knob,
  options,
  value,
  fallback,
  loading,
  onCommit,
}: {
  knob: KnobOut;
  options: string[] | null;
  value: unknown;
  /** the default that applies while the cell is blank */
  fallback: unknown;
  loading: boolean;
  onCommit: Commit;
}) {
  const { t } = useTranslation("pages");
  const blank = value === null || value === undefined || value === "";
  const noDefault = fallback === null || fallback === undefined || fallback === "";
  // a list knob whose default is empty means "no filter" (every value counts), not "nothing"
  const placeholder = !blank
    ? undefined
    : knob.kind === "list" && noDefault
      ? t("admin.algorithms.blankList")
      : fallback !== null && fallback !== undefined
        ? t("admin.algorithms.blankCell", { value: fmtCell(fallback) })
        : undefined;
  if (knob.kind === "enum" || knob.kind === "yn" || options) {
    const opts = options ?? (knob.kind === "yn" ? ["Y", "N"] : []);
    const cur = blank ? undefined : String(value);
    const all = cur !== undefined && !opts.includes(cur) ? [...opts, cur] : opts;
    return (
      <Select
        size="small"
        value={cur}
        placeholder={placeholder}
        options={all.map((o) => ({ value: o, label: o }))}
        onChange={(v) => void onCommit(v)}
        loading={loading}
        style={{ width: "100%" }}
      />
    );
  }
  if (knob.kind === "int" || knob.kind === "number") {
    return (
      <NumberCell
        value={value}
        integer={knob.kind === "int"}
        range={isRange(knob.values) ? knob.values : null}
        placeholder={placeholder}
        onCommit={onCommit}
      />
    );
  }
  return <TextCell value={value} placeholder={placeholder} onCommit={onCommit} />;
}

// ------------------------------------------------------------ knob card

interface CardCtx {
  layerOf: (table: string) => Layer | null;
  tables: Record<string, TableState>;
  loadTable: (name: string, force?: boolean) => void;
  saving: string | null;
  save: (table: string, key: string, col: string, value: unknown) => Promise<boolean>;
}

/** Every row of the knob's control table with an editor on the knob's column. */
function ControlRows({ knob, ctx }: { knob: KnobOut; ctx: CardCtx }) {
  const { t } = useTranslation("pages");
  const table = knob.table as string;
  const col = knob.column as string;
  const st = ctx.tables[table];
  // (re)fetch whenever the cache has no entry — on first mount and after a reset by "Refresh"
  useEffect(() => {
    if (!st) ctx.loadTable(table);
  }, [table, st, ctx.loadTable]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!st || (st.busy && !st.data)) return <Loading />;
  if (st.err && !st.data) return <LoadError err={st.err} onRetry={() => ctx.loadTable(table, true)} />;
  const meta = st.data as TableOut;
  const rows: Row[] = meta.rows.map((r) => {
    const o: Row = {};
    meta.columns.forEach((c, i) => {
      o[c] = r[i];
    });
    return o;
  });
  const keyCol = meta.key;
  const options = enumValues(knob.values) ?? meta.enums?.[col] ?? null;
  const hasValueCol = meta.columns.includes("value") && keyCol !== "value";
  const columns: ColumnsType<Row> = [
    {
      title: t("admin.algorithms.rowHeader"),
      key: "row",
      width: 200,
      render: (_: unknown, r: Row) => {
        const key = fmtCell(r[keyCol]);
        const label = hasValueCol ? fmtCell(r.value) : "";
        return (
          <span className="ds-knob-row">
            <span style={{ fontWeight: 600 }}>{key}</span>
            {label && label !== key ? <code className="muted">{label}</code> : null}
          </span>
        );
      },
    },
    {
      title: (
        <span>
          {col}
          {options ? (
            <Tag bordered={false} style={{ marginInlineStart: 6, fontSize: 11 }}>
              {t("admin.control.enumTag")}
            </Tag>
          ) : null}
        </span>
      ),
      key: "value",
      render: (_: unknown, r: Row) => {
        const key = String(r[keyCol]);
        return (
          <KnobEditor
            knob={knob}
            options={options}
            value={r[col]}
            fallback={defaultFor(knob, key)}
            loading={ctx.saving === `${table}:${key}:${col}`}
            onCommit={(v) => ctx.save(table, key, col, v)}
          />
        );
      },
    },
  ];
  if (!meta.columns.includes(col)) {
    return (
      <div className="muted" style={{ fontSize: 12 }}>
        {t("admin.algorithms.noTable")} <code>{`${table}.${col}`}</code>
      </div>
    );
  }
  return (
    <ListView<Row>
      className="ds-listview ds-knob-rows"
      rowKey={(r) => String(r[keyCol])}
      size="small"
      dataSource={rows}
      columns={columns}
      pagination={rows.length > 12 ? { pageSize: 12, size: "small", showSizeChanger: false } : false}
    />
  );
}

function KnobCard({ knob, ctx }: { knob: KnobOut; ctx: CardCtx }) {
  const { t } = useTranslation("pages");
  const lang = currentLang();
  const desc = (lang === "zh" ? knob.zh || knob.en : knob.en || knob.zh) ?? "";
  const status: KnobStatus = isStatus(knob.status) ? knob.status : "planned";
  const scopeLabel = SCOPES.has(knob.scope) ? t(`admin.algorithms.scope.${knob.scope}`) : knob.scope;
  const perRow = SCOPES.has(knob.scope) ? t(`admin.algorithms.perRow.${knob.scope}`) : knob.scope;
  const wave = typeof knob.wave === "number" ? knob.wave : Number(knob.wave);
  // §63 / §64: read by a global pass = the knob steers a decision table rebuilt on
  // every plan — but only once the engine actually reads it (implemented); a
  // planned global knob produces no decision rows yet
  const isDecision = knob.read_by === DECISION_READ_BY && status === "implemented";
  const stored = knob.table && knob.column ? `${knob.table}.${knob.column}` : null;
  // control-table knob: the backend says so (`control`); otherwise the table's layer from /api/tables, then the §22/§60/§61.3 list
  const layer = knob.table ? ctx.layerOf(knob.table) : null;
  const isControl =
    !!stored &&
    (typeof knob.control === "boolean"
      ? knob.control
      : layer === "control" || (layer === null && CONTROL_FALLBACK.has(knob.table as string)));
  // the backend's generic "per part" marker says no more than the scope tag already does
  const current = typeof knob.current === "string" && /^per\s/i.test(knob.current) ? "" : fmtCurrent(knob.current);

  let value: ReactNode;
  if (!stored) {
    value = (
      <div className="muted" style={{ fontSize: 12 }}>
        {t("admin.algorithms.noTable")}
      </div>
    );
  } else if (isControl) {
    value = <ControlRows knob={knob} ctx={ctx} />;
  } else {
    value = (
      <div className="ds-knob-perrow">
        <div>
          <Tag bordered={false}>{perRow}</Tag>
          {current ? (
            <span className="muted">
              {t("admin.algorithms.current")}: {current}
            </span>
          ) : null}
        </div>
        <div className="muted" style={{ fontSize: 12 }}>
          {t("admin.algorithms.perRowHint", { table: knob.table, column: knob.column })}{" "}
          <a href={`/data#t=${encodeURIComponent(knob.table as string)}`} target="_blank" rel="noopener noreferrer">
            <LinkOutlined /> {t("admin.algorithms.openTable", { table: knob.table })}
          </a>
        </div>
      </div>
    );
  }

  return (
    <article className={`ds-knob ds-knob--${status}`} data-knob={knob.name}>
      <div className="ds-knob__head">
        <div className="ds-knob__names">
          <span className="ds-knob__name" title={knob.maestro ? t("admin.algorithms.maestro") : t("admin.algorithms.ours")}>
            {knob.maestro || knob.name}
          </span>
          {knob.maestro && knob.name && knob.name !== knob.maestro ? (
            <code className="muted" title={t("admin.algorithms.ours")}>
              {knob.name}
            </code>
          ) : null}
        </div>
        <div className="ds-knob__tags">
          <Tag bordered={false}>{scopeLabel}</Tag>
          {isDecision ? (
            <Tooltip title={t("admin.algorithms.decisionTip")}>
              <Tag bordered={false} color="purple" className="ds-knob__decision">
                {t("admin.algorithms.decision")}
              </Tag>
            </Tooltip>
          ) : null}
          <StatusBadge kind={STATUS_BADGE[status]} label={t(`admin.algorithms.status.${status}`)} />
          <Tag bordered={false} color={wave === 0 ? undefined : "blue"}>
            {wave === 0 ? t("admin.algorithms.wave0") : t("admin.algorithms.wave", { n: Number.isFinite(wave) ? wave : "?" })}
          </Tag>
        </div>
      </div>
      {desc ? <div className="ds-knob__desc">{desc}</div> : null}
      <div className="ds-knob__facts">
        <span>
          {t("admin.algorithms.kind")}: <code>{knob.kind}</code>
          {fmtValues(knob.values) ? <code className="muted"> {fmtValues(knob.values)}</code> : null}
        </span>
        <span>
          {t("admin.algorithms.default")}: <code>{fmtCell(knob.default)}</code>
        </span>
        {knob.read_by ? (
          <span>
            {t("admin.algorithms.readBy")}: <code>{knob.read_by}</code>
          </span>
        ) : null}
        {stored ? (
          <span>
            {t("admin.algorithms.stored")}: <code>{stored}</code>
            {knob.table === "ProductGroup" ? (
              <>
                {" · "}
                <Link to="/admin/groups">{t("admin.algorithms.openGroups")}</Link>
              </>
            ) : null}
          </span>
        ) : null}
      </div>
      <div className="ds-knob__value">{value}</div>
    </article>
  );
}

// ------------------------------------------------------------- families

interface FamilyEntry {
  id: string;
  label: string;
  knobs: KnobOut[];
  counts: Record<KnobStatus, number>;
}

function countStatuses(knobs: KnobOut[]): Record<KnobStatus, number> {
  const c: Record<KnobStatus, number> = { implemented: 0, partial: 0, planned: 0 };
  for (const k of knobs) c[isStatus(k.status) ? k.status : "planned"] += 1;
  return c;
}

function Counts({ counts, title }: { counts: Record<KnobStatus, number>; title?: (s: KnobStatus) => string }) {
  return (
    <span className="ds-algo-counts">
      {STATUSES.map((s) => (
        <b key={s} className={`is-${s}`} title={title?.(s)}>
          {fmt(counts[s])}
        </b>
      ))}
    </span>
  );
}

/** One family's share of the catalog: entries, those mapped to a registered knob, those matching the search. */
interface CatalogCount {
  entries: number;
  mapped: number;
  matches: number;
}

const NO_CATALOG: CatalogCount = { entries: 0, mapped: 0, matches: 0 };

/** The rail's numbers in the Catalog view: registered (green) / all entries (grey), same chips as the status trio. */
function CatalogCounts({ counts }: { counts: CatalogCount }) {
  const { t } = useTranslation("pages");
  return (
    <span className="ds-algo-counts">
      <b className="is-implemented" title={t("admin.algorithms.catalogCounts.mapped")}>
        {fmt(counts.mapped)}
      </b>
      <b className="is-planned" title={t("admin.algorithms.catalogCounts.entries")}>
        {fmt(counts.entries)}
      </b>
    </span>
  );
}

// ------------------------------------------------------------------ tab

export default function AlgorithmsTab() {
  const { t } = useTranslation("pages");
  const { message } = AntApp.useApp();
  const { bump } = useScenario();
  const lang = currentLang();
  const status = useLoad(() => api.controlStatus());
  const knobs = useLoad((s) => api.knobs(s));
  const tablesMeta = useLoad((s) => api.tables(BASE_SID, s));
  const cache = useTableCache();
  const [view, setView] = useState<View>("knobs");
  const [catalogWanted, setCatalogWanted] = useState(false);
  const catalog = useLoad((s) => (catalogWanted ? api.knobsCatalog(s) : Promise.resolve(null)), [catalogWanted]);
  const [family, setFamily] = useState<string>(ALL);
  const [q, setQ] = useState("");
  const [saving, setSaving] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [dirty, setDirty] = useState(false);

  /** the catalog is fetched the first time its view opens, then kept */
  const switchView = (v: View) => {
    setView(v);
    if (v === "catalog") setCatalogWanted(true);
  };

  const layers = useMemo(() => {
    const m: Record<string, Layer> = {};
    for (const tb of tablesMeta.data?.tables ?? []) m[tb.name] = tb.layer;
    return m;
  }, [tablesMeta.data]);
  const layerOf = useCallback((table: string): Layer | null => layers[table] ?? null, [layers]);

  /** The twenty fixed families (§61.4) in order, then any extra family the backend sent. */
  const families = useMemo((): FamilyEntry[] => {
    const byId = new Map<string, KnobFamilyOut>();
    for (const f of knobs.data?.families ?? []) byId.set(f.id, f);
    const fixed = KNOB_FAMILIES as readonly string[];
    const ids = [...fixed, ...[...byId.keys()].filter((id) => !fixed.includes(id))];
    return ids.map((id) => {
      const f = byId.get(id);
      const label = fixed.includes(id) ? t(`admin.algorithms.families.${id}`) : (lang === "zh" ? f?.zh || f?.en : f?.en || f?.zh) || id;
      const ks = f?.knobs ?? [];
      return { id, label, knobs: ks, counts: countStatuses(ks) };
    });
  }, [knobs.data, t, lang]);

  const familyLabel = useCallback((id: string) => families.find((f) => f.id === id)?.label ?? id, [families]);
  const totals = useMemo(() => countStatuses(families.flatMap((f) => f.knobs)), [families]);
  const needle = q.trim().toLowerCase();

  /** families to show on the right, each with its matching knobs */
  const shown = useMemo(() => {
    const picked = family === ALL ? families : families.filter((f) => f.id === family);
    return picked.map((f) => ({ ...f, knobs: f.knobs.filter((k) => knobMatches(k, needle)) }));
  }, [families, family, needle]);
  const shownCount = shown.reduce((n, f) => n + f.knobs.length, 0);
  const matchCounts = useMemo(() => {
    if (!needle) return null;
    const m: Record<string, number> = {};
    for (const f of families) m[f.id] = f.knobs.filter((k) => knobMatches(k, needle)).length;
    return m;
  }, [families, needle]);

  const entries = useMemo(() => catalogEntries(catalog.data), [catalog.data]);
  const catalogRows = useMemo(
    () => entries.filter((e) => (family === ALL || e.family === family) && catalogMatches(e, needle)),
    [entries, family, needle],
  );
  const knobFamily = useMemo(() => {
    const m = new Map<string, string>();
    for (const f of families) for (const k of f.knobs) m.set(k.name, f.id);
    return m;
  }, [families]);
  /** per family: catalog entries, those registered, those matching the search (the rail's numbers in the Catalog view) */
  const catalogCounts = useMemo(() => {
    const m: Record<string, CatalogCount> = {};
    for (const e of entries) {
      const c = m[e.family] ?? (m[e.family] = { entries: 0, mapped: 0, matches: 0 });
      c.entries += 1;
      if (e.our_knob) c.mapped += 1;
      if (catalogMatches(e, needle)) c.matches += 1;
    }
    return m;
  }, [entries, needle]);
  const catalogTotals = useMemo(
    () =>
      Object.values(catalogCounts).reduce(
        (a, c) => ({ entries: a.entries + c.entries, mapped: a.mapped + c.mapped, matches: a.matches + c.matches }),
        { ...NO_CATALOG },
      ),
    [catalogCounts],
  );

  const changed = () => {
    setDirty(true);
    bump();
  };

  const saveToDisk = async () => {
    setBusy(true);
    try {
      const out = await api.controlSave();
      message.success(t("admin.control.savedMsg", { count: fmt(out.saved), path: out.path }));
      setDirty(false);
      status.reload();
    } catch (e) {
      message.error(errorText(e, t("admin.control.saveFailed")));
    } finally {
      setBusy(false);
    }
  };

  /** Write one cell through the control-table endpoint; resolves true when accepted (the rows then show the server's value). */
  const save = async (table: string, key: string, col: string, value: unknown): Promise<boolean> => {
    const id = `${table}:${key}:${col}`;
    setSaving(id);
    try {
      const out = await api.tableCell(table, { sid: BASE_SID, key, col, value });
      cache.patch(table, key, col, out.after);
      message.success(t("admin.control.updated", { table, key, col, before: fmtCell(out.before), after: fmtCell(out.after) }));
      changed();
      knobs.reload();
      return true;
    } catch (e) {
      message.error(errorText(e, t("admin.control.updateFailed")));
      cache.load(table, true);
      return false;
    } finally {
      setSaving(null);
    }
  };

  const reloadAll = () => {
    knobs.reload();
    tablesMeta.reload();
    cache.reset();
    if (catalogWanted) catalog.reload();
  };

  const showKnob = (name: string) => {
    switchView("knobs");
    setFamily(knobFamily.get(name) ?? ALL);
    setQ(name);
  };

  const ctx: CardCtx = { layerOf, tables: cache.tables, loadTable: cache.load, saving, save };

  const catalogColumns: ColumnsType<KnobCatalogEntry> = [
    { title: t("admin.algorithms.catalogCols.name"), dataIndex: "name", width: 320, render: (v: unknown) => <code>{String(v ?? "")}</code> },
    { title: t("admin.algorithms.catalogCols.family"), dataIndex: "family", width: 180, render: (v: unknown) => familyLabel(String(v ?? "")) },
    { title: t("admin.algorithms.catalogCols.kind"), dataIndex: "kind", width: 150, render: (v: unknown) => <span className="muted">{String(v ?? "")}</span> },
    { title: t("admin.algorithms.catalogCols.values"), dataIndex: "values", render: (v: unknown) => <span className="muted">{fmtValues(v as KnobValues | string | undefined)}</span> },
    {
      title: t("admin.algorithms.catalogCols.ours"),
      dataIndex: "our_knob",
      width: 300,
      render: (v: unknown) =>
        v ? (
          <Tooltip title={t("admin.algorithms.showKnob")}>
            <Button type="link" size="small" style={{ padding: 0, height: "auto" }} onClick={() => showKnob(String(v))}>
              <code>{String(v)}</code>
            </Button>
          </Tooltip>
        ) : (
          <span className="muted">{t("admin.algorithms.notRegistered")}</span>
        ),
    },
  ];

  const st = status.data;
  const legend = (
    <div className="ds-algo-legend">
      <span style={{ fontWeight: 600 }}>{t("admin.algorithms.legend.title")}</span>
      {STATUSES.map((s) => (
        <span key={s} className="ds-algo-legend__item">
          <StatusBadge kind={STATUS_BADGE[s]} label={t(`admin.algorithms.status.${s}`)} />
          <span>{t(`admin.algorithms.legend.${s}`)}</span>
        </span>
      ))}
    </div>
  );

  const statusTitle = (s: KnobStatus) => t(`admin.algorithms.status.${s}`);

  /** The family rail — shown in both views, so the family filter is never applied invisibly. */
  const rail = (
    <nav className="ds-algo__families" aria-label={t("admin.algorithms.allFamilies")}>
      <button type="button" className={`ds-algo-family${family === ALL ? " is-active" : ""}`} onClick={() => setFamily(ALL)}>
        <span className="ds-algo-family__label">{t("admin.algorithms.allFamilies")}</span>
        {view === "catalog" ? <CatalogCounts counts={catalogTotals} /> : <Counts counts={totals} title={statusTitle} />}
      </button>
      {families.map((f) => {
        const cat = catalogCounts[f.id] ?? NO_CATALOG;
        const empty = view === "catalog" ? cat.entries === 0 : f.knobs.length === 0;
        const matched = view === "catalog" ? (needle ? cat.matches : null) : matchCounts ? (matchCounts[f.id] ?? 0) : null;
        return (
          <button
            type="button"
            key={f.id}
            className={`ds-algo-family${family === f.id ? " is-active" : ""}${empty ? " is-empty" : ""}`}
            onClick={() => setFamily(f.id)}
            title={f.id}
          >
            <span className="ds-algo-family__label">
              {f.label}
              {matched !== null ? <small className="muted"> · {t("admin.algorithms.matches", { count: matched })}</small> : null}
            </span>
            {view === "catalog" ? <CatalogCounts counts={cat} /> : <Counts counts={f.counts} title={statusTitle} />}
          </button>
        );
      })}
    </nav>
  );

  let main: ReactNode;
  if (view === "catalog") {
    main =
      catalog.err && entries.length === 0 ? (
        <div style={{ padding: 16 }}>
          <LoadError err={catalog.err} onRetry={catalog.reload} />
        </div>
      ) : !catalog.data ? (
        <Loading />
      ) : (
        <ListView<KnobCatalogEntry>
          className="ds-listview ds-algo-catalog"
          rowKey={(e, i) => `${e.name}#${i ?? 0}`}
          size="small"
          dataSource={catalogRows}
          columns={catalogColumns}
          scroll={{ x: "max-content" }}
          locale={{ emptyText: t("admin.algorithms.catalogEmpty") }}
          pagination={{
            pageSize: 50,
            size: "small",
            showSizeChanger: false,
            showTotal: (n) => t("admin.common.totalRows", { count: n }),
          }}
        />
      );
  } else if (knobs.err && !knobs.data) {
    main = (
      <div style={{ padding: 16 }}>
        <LoadError err={knobs.err} onRetry={knobs.reload} />
      </div>
    );
  } else if (!knobs.data) {
    main = <Loading />;
  } else if (shownCount === 0) {
    main = (
      <div className="muted" style={{ padding: "24px 0", textAlign: "center" }}>
        {needle ? t("admin.algorithms.noKnobs") : t("admin.algorithms.emptyFamily")}
      </div>
    );
  } else {
    main = shown
      .filter((f) => f.knobs.length > 0)
      .map((f) => (
        <section key={f.id}>
          {family === ALL ? (
            <h3 className="ds-algo-section">
              {f.label}
              <code className="muted">{f.id}</code>
              <span className="muted" style={{ fontWeight: 400 }}>
                {t("admin.algorithms.knobs", { count: f.knobs.length })}
              </span>
            </h3>
          ) : null}
          {f.knobs.map((k) => (
            <KnobCard key={k.name} knob={k} ctx={ctx} />
          ))}
        </section>
      ));
  }

  const body = (
    <div className="ds-algo">
      {view === "knobs" && knobs.data?.loaded === false ? (
        <div className="ds-algo__notice">
          <Alert type="info" showIcon message={t("admin.algorithms.notLoaded")} />
        </div>
      ) : null}
      {rail}
      <div className={`ds-algo__main${view === "catalog" ? " ds-algo__main--catalog" : ""}`}>{main}</div>
    </div>
  );

  return (
    <div>
      <Card title={t("admin.control.save.title")} className="ds-admin-section">
        <div className="ds-toolbar">
          <div style={{ flex: 1, minWidth: 240, lineHeight: 1.7 }}>
            <div>{t("admin.control.save.explain")}</div>
            <div className="muted" style={{ fontSize: 12 }}>
              {st
                ? st.exists
                  ? t("admin.control.save.status", { time: fmtTime(st.saved_at) || "—", rows: fmt(st.rows), path: st.path })
                  : t("admin.control.save.neverSaved")
                : status.err
                  ? status.err
                  : t("admin.control.save.reading")}
              {st?.error ? <span style={{ color: "var(--ds-error)" }}> · {st.error}</span> : null}
            </div>
          </div>
          {dirty ? <StatusBadge kind="pending" label={t("admin.control.save.unsaved")} /> : null}
          <Button type="primary" icon={<SaveOutlined />} onClick={saveToDisk} loading={busy}>
            {t("admin.control.save.button")}
          </Button>
        </div>
      </Card>

      <Card
        title={
          <span style={{ display: "inline-flex", gap: 8, alignItems: "center" }}>
            {t("admin.algorithms.title")}
            <StatusBadge kind="control" />
          </span>
        }
        count={view === "catalog" ? (catalog.data ? catalogRows.length : undefined) : knobs.data ? shownCount : undefined}
        flush
        className="ds-admin-section"
        extra={
          <span style={{ display: "inline-flex", gap: 8, alignItems: "center" }}>
            {knobs.data ? <Counts counts={knobs.data.counts ?? totals} title={(s) => t(`admin.algorithms.status.${s}`)} /> : null}
            <Button size="small" icon={<ReloadOutlined />} onClick={reloadAll} loading={knobs.busy} aria-label={t("admin.common.refresh")} />
          </span>
        }
      >
        <div className="ds-algo-toolbar">
          <Input
            size="small"
            allowClear
            prefix={<SearchOutlined className="muted" />}
            placeholder={t("admin.algorithms.search")}
            value={q}
            onChange={(e) => setQ(e.target.value)}
            style={{ width: 340, maxWidth: "100%" }}
          />
          <Segmented
            size="small"
            value={view}
            onChange={(v) => switchView(v as View)}
            options={[
              { label: t("admin.algorithms.view.knobs"), value: "knobs" },
              { label: t("admin.algorithms.view.catalog"), value: "catalog" },
            ]}
          />
          <span className="ds-toolbar__spacer" />
          {legend}
        </div>
        <div className="ds-algo-intro">{view === "catalog" ? t("admin.algorithms.catalogIntro") : t("admin.algorithms.intro")}</div>
        {body}
      </Card>
    </div>
  );
}
