/* Derived tables (CONTRACTS.md §67): user-defined tables materialised from a
 * query (source + joins + filter → group_by / aggregates → pick & rename). The
 * list shows each definition's status in the current scenario; the drawer edits
 * one definition form-style, previews the first 50 rows and (admin) sets the
 * publish destination. Dependencies come from /api/derived/graph as a text list.
 * All text comes from the "pages" dictionary (derived.*).
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, App as AntApp, Button, Drawer, Form, Input, Popconfirm, Segmented, Select, Switch, Table, Tag, Tooltip } from "antd";
import type { ColumnsType } from "antd/es/table";
import { ApartmentOutlined, EditOutlined, MinusCircleOutlined, PlusOutlined, ReloadOutlined } from "@ant-design/icons";
import {
  api,
  ApiError,
  errorText,
  type DerivedAgg,
  type DerivedDef,
  type DerivedGraph,
  type DerivedPreviewOut,
  type DerivedQuery,
  type DerivedRefresh,
  type Join,
  type JoinAgg,
  type JoinAggregate,
  type JoinMode,
  type JoinType,
  type Layer,
  type TableMeta,
  type Where,
  type WhereOp,
} from "../../../api";
import { useAuth } from "../../../app/auth";
import { fmtTime, useScenario } from "../../../app/scenario";
import { Card, fmt, fmtNum, StatusBadge } from "../../../components";
import { joinModeLabel, joinPrefix, joinTypeLabel } from "../../workbooks/TableSheet";
import { aggLabel, layerLabel, tableLabel, useTables } from "../../workbooks/useWorkbooks";
import { fmtMs, Loading, LoadError, Stat, useLoad } from "./common";
import DerivedLineage from "./DerivedLineage";
import "../../workbooks/workbooks.css";

const OPS: WhereOp[] = ["=", "!=", ">", ">=", "<", "<=", "contains"];
const OP_SYMBOL: Record<Exclude<WhereOp, "contains">, string> = { "=": "=", "!=": "≠", ">": ">", ">=": "≥", "<": "<", "<=": "≤" };
const AGGS: DerivedAgg[] = ["sum", "count", "avg", "max", "min", "distinct", "first"];
const JOIN_TYPES: JoinType[] = ["left", "inner"];
const JOIN_MODES: JoinMode[] = ["first", "expand", "aggregate"];
const LAYER_ORDER: Layer[] = ["input", "control", "calculated", "derived"];
const REFRESHES: DerivedRefresh[] = ["auto", "manual"];

type Opt = { value: string; label: string };
type OptGroup = { label: string; options: Opt[] };

interface Draft {
  id?: string;
  name: string;
  description: string;
  source: string;
  joins: Join[];
  q: string;
  where: Where[];
  columns: { col: string; as: string }[];
  group_by: string[];
  aggregates: { col: string; agg: DerivedAgg; as: string }[];
  key: string;
  visible: boolean;
  refresh: DerivedRefresh;
  publishOn: boolean;
  publishTable: string;
  publishMap: { dest: string; src: string }[];
}

function newJoin(table = ""): Join {
  return { table, on: [["", ""]], columns: [], prefix: table ? `${table}.` : undefined, type: "left", mode: "first", order: null, aggregates: [] };
}

function fromDef(def: DerivedDef | null): Draft {
  const q = def?.query;
  return {
    id: def?.id,
    name: def?.name ?? "",
    description: def?.description ?? "",
    source: q?.source ?? "",
    joins: (q?.joins ?? []).map((j) => ({ ...newJoin(j.table), ...j, on: (j.on ?? []).map(([l, r]) => [l ?? "", r ?? ""] as [string, string]) })),
    q: q?.filter?.q ?? "",
    where: (q?.filter?.where ?? []).map((w) => ({ ...w })),
    columns: (q?.columns ?? []).map((c) => ({ col: c.col, as: c.as ?? "" })),
    group_by: [...(q?.group_by ?? [])],
    aggregates: (q?.aggregates ?? []).map((a) => ({ col: a.col ?? "", agg: a.agg, as: a.as ?? "" })),
    key: def?.key ?? "",
    visible: def?.visible !== false,
    refresh: def?.refresh === "manual" ? "manual" : "auto",
    publishOn: !!def?.publish,
    publishTable: def?.publish?.table ?? "",
    publishMap: Object.entries(def?.publish?.map ?? {}).map(([dest, src]) => ({ dest, src })),
  };
}

/** complete joins only, defaults implicit (same rules as the worksheet editor, §49) */
function cleanJoins(joins: Join[]): Join[] {
  return joins
    .filter((j) => j.table)
    .map((j) => {
      const mode = j.mode ?? "first";
      const out: Join = {
        table: j.table,
        on: j.on.filter(([l, r]) => l && r),
        type: j.type === "inner" ? "inner" : "left",
        mode,
        columns: mode === "aggregate" ? [] : j.columns ?? [],
        prefix: j.prefix === undefined || j.prefix === "" || j.prefix === `${j.table}.` ? undefined : j.prefix,
      };
      if (mode === "first" && j.order?.col) out.order = { col: j.order.col, desc: !!j.order.desc };
      if (mode === "aggregate") {
        out.aggregates = (j.aggregates ?? [])
          .filter((a) => a.agg && (a.col || a.agg === "count"))
          .map((a) => ({ agg: a.agg, col: a.col || undefined, as: a.as?.trim() || undefined }));
      }
      return out;
    })
    .filter((j) => j.on.length);
}

const aggName = (a: { col: string; agg: string; as: string }) => a.as.trim() || (a.col ? `${a.agg}_${a.col}` : a.agg);

function toQuery(d: Draft): DerivedQuery {
  const grouped = d.group_by.length > 0;
  return {
    source: d.source,
    joins: cleanJoins(d.joins),
    filter: { q: d.q.trim(), where: d.where.filter((w) => w.col) },
    columns: d.columns.filter((c) => c.col).map((c) => (c.as.trim() ? { col: c.col, as: c.as.trim() } : { col: c.col })),
    group_by: d.group_by,
    aggregates: grouped ? d.aggregates.filter((a) => a.col || a.agg === "count").map((a) => ({ col: a.col, agg: a.agg, as: aggName(a) })) : [],
  };
}

function toDef(d: Draft, original: DerivedDef | null, isAdmin: boolean): DerivedDef {
  const def: DerivedDef = {
    ...(original ?? {}),
    id: d.id || undefined,
    name: d.name.trim(),
    description: d.description.trim(),
    query: toQuery(d),
    key: d.key || undefined,
    visible: d.visible,
    refresh: d.refresh,
  };
  delete def.status;
  if (isAdmin) {
    def.publish = d.publishOn && d.publishTable ? { table: d.publishTable, mode: "replace", map: Object.fromEntries(d.publishMap.filter((m) => m.dest && m.src).map((m) => [m.dest, m.src])) } : null;
  }
  return def;
}

/** Output column names of one join, mirroring the backend defaults (§49). */
function joinOutputCols(j: Join, right: TableMeta | undefined): string[] {
  const pre = joinPrefix(j);
  if (j.mode === "aggregate") {
    return (j.aggregates ?? [])
      .filter((a) => a.agg && (a.col || a.agg === "count"))
      .map((a) => `${pre}${a.as?.trim() || (a.col ? `${a.agg}_${a.col}` : a.agg)}`);
  }
  if (j.columns?.length) return j.columns.map((c) => `${pre}${c}`);
  const onRight = new Set(j.on.map(([, r]) => r).filter(Boolean));
  return (right?.columns ?? []).filter((c) => c !== "id" && !onRight.has(c)).map((c) => `${pre}${c}`);
}

/** The columns the derived table will have, from the editor's own knowledge (§67.3). */
function outputCols(d: Draft, available: string[]): string[] {
  if (d.group_by.length) {
    const renamed = d.group_by.map((g) => d.columns.find((c) => c.col === g)?.as.trim() || g);
    return [...renamed, ...d.aggregates.filter((a) => a.col || a.agg === "count").map(aggName)];
  }
  if (d.columns.some((c) => c.col)) return d.columns.filter((c) => c.col).map((c) => c.as.trim() || c.col);
  return available;
}

/** 409 derived.in_use: the backend's detail may be a JSON object listing the dependents. */
function dependentsFromError(e: unknown): string[] {
  if (!(e instanceof ApiError) || e.status !== 409) return [];
  try {
    const j = JSON.parse(e.message) as Record<string, unknown>;
    for (const k of ["dependents", "used_by", "derived", "by"]) {
      const v = j[k];
      if (Array.isArray(v)) return v.map((x) => (typeof x === "string" ? x : JSON.stringify(x)));
    }
  } catch {
    /* plain text detail */
  }
  return [];
}

// ------------------------------------------------------------------ editor

interface EditorProps {
  open: boolean;
  def: DerivedDef | null;
  sid: string;
  tables: TableMeta[];
  layers: Partial<Record<Layer, { zh: string; label?: unknown }>>;
  onClose: () => void;
  onSaved: () => void;
}

function DerivedEditor({ open, def, sid, tables, layers, onClose, onSaved }: EditorProps) {
  const { t, i18n } = useTranslation("pages");
  const { message } = AntApp.useApp();
  const { isAdmin } = useAuth();
  const [d, setD] = useState<Draft>(() => fromDef(def));
  const [busy, setBusy] = useState(false);
  const [touched, setTouched] = useState(false);
  const [preview, setPreview] = useState<DerivedPreviewOut | null>(null);
  const [previewErr, setPreviewErr] = useState<string | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const [suggestNote, setSuggestNote] = useState<Record<string, string>>({});
  const lang = i18n.language;

  useEffect(() => {
    if (open) {
      setD(fromDef(def));
      setTouched(false);
      setPreview(null);
      setPreviewErr(null);
      setSuggestNote({});
    }
  }, [open, def]);

  const patch = (p: Partial<Draft>) => setD((x) => ({ ...x, ...p }));
  const setJoin = (i: number, p: Partial<Join>) => setD((x) => ({ ...x, joins: x.joins.map((j, k) => (k === i ? { ...j, ...p } : j)) }));

  const tableMeta = useCallback((name?: string) => tables.find((tb) => tb.name === name), [tables]);
  const sourceMeta = tableMeta(d.source);
  const baseCols = sourceMeta?.columns ?? [];
  const tableOpt = (tb: TableMeta): Opt => ({ value: tb.name, label: `${tableLabel(tb)} (${tb.name})` });

  // a derived table cannot use itself as source or join target (the backend rejects the cycle anyway)
  const sourceOptions = useMemo<OptGroup[]>(
    () =>
      LAYER_ORDER.map((l) => ({
        label: layerLabel(layers[l], l),
        options: tables.filter((tb) => tb.layer === l && tb.name !== d.id).map(tableOpt),
      })).filter((g) => g.options.length),
    [tables, layers, d.id, lang], // eslint-disable-line react-hooks/exhaustive-deps -- labels follow the language
  );
  const destOptions = useMemo<Opt[]>(() => tables.filter((tb) => tb.layer === "input" && !tb.engine_output).map(tableOpt), [tables]);
  const destMeta = tableMeta(d.publishTable);

  const colGroups = useCallback(
    (upTo: number): OptGroup[] => {
      const groups: OptGroup[] = [];
      if (sourceMeta) groups.push({ label: `${tableLabel(sourceMeta)} (${sourceMeta.name})`, options: baseCols.map((c) => ({ value: c, label: c })) });
      d.joins.slice(0, upTo).forEach((j) => {
        const tb = tableMeta(j.table);
        if (!tb) return;
        groups.push({ label: `${t("derived.editor.joinGroupPrefix")}${tableLabel(tb)} (${j.table})`, options: joinOutputCols(j, tb).map((c) => ({ value: c, label: c })) });
      });
      return groups;
    },
    [sourceMeta, baseCols, d.joins, tableMeta, t],
  );
  const allColGroups = useMemo(() => colGroups(d.joins.length), [colGroups, d.joins.length]);
  const allCols = useMemo(() => allColGroups.flatMap((g) => g.options.map((o) => o.value)), [allColGroups]);
  const hasCols = allCols.length > 0;
  const outCols = outputCols(d, allCols);
  const outOptions = outCols.map((c) => ({ value: c, label: c }));

  const nameErr = touched && !d.name.trim();
  const sourceErr = touched && !d.source;

  const chooseJoinTable = (i: number, table: string) => {
    const lefts = colGroups(i).flatMap((g) => g.options.map((o) => o.value));
    setJoin(i, newJoin(table));
    const noteKey = `${i}|${table}`;
    setSuggestNote((n) => ({ ...n, [noteKey]: "" }));
    api
      .joinSuggest(table, lefts)
      .then((s) => {
        const pairs = (s.pairs ?? []).filter(([l, r]) => l && r);
        if (!pairs.length) {
          setSuggestNote((n) => ({ ...n, [noteKey]: t("derived.editor.noSuggestion") }));
          return;
        }
        setD((x) => ({ ...x, joins: x.joins.map((j, k) => (k === i && j.table === table ? { ...j, on: pairs.map(([l, r]) => [l, r] as [string, string]) } : j)) }));
        setSuggestNote((n) => ({ ...n, [noteKey]: t("derived.editor.suggested", { pairs: pairs.map(([l, r]) => `${l} = ${r}`).join(", ") }) }));
      })
      .catch((e: unknown) => setSuggestNote((n) => ({ ...n, [noteKey]: errorText(e) })));
  };

  const runPreview = async () => {
    if (!d.source) {
      setTouched(true);
      return;
    }
    setPreviewing(true);
    setPreviewErr(null);
    try {
      setPreview(await api.derivedPreview(sid, toQuery(d), 50));
    } catch (e) {
      setPreview(null);
      setPreviewErr(errorText(e));
    } finally {
      setPreviewing(false);
    }
  };

  const save = async () => {
    setTouched(true);
    if (!d.name.trim() || !d.source) return;
    setBusy(true);
    try {
      const saved = await api.derivedSave(toDef(d, def, isAdmin));
      message.success(def ? t("derived.saved", { name: saved.name }) : t("derived.created", { name: saved.name, id: saved.id ?? "" }));
      onSaved();
      onClose();
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  const previewColumns: ColumnsType<Record<string, unknown>> =
    preview?.columns.map((c, i) => ({
      title: c,
      dataIndex: String(i),
      key: c,
      ellipsis: true,
      render: (v: unknown) => (v === null || v === undefined ? "" : typeof v === "number" ? fmtNum(v) : String(v)),
    })) ?? [];
  const previewRows = preview?.rows.map((r, i) => ({ key: i, ...Object.fromEntries(r.map((v, j) => [String(j), v])) })) ?? [];

  const joinsBlock = (
    <Form.Item label={t("derived.editor.joins")} extra={t("derived.editor.joinsExtra")}>
      {d.joins.map((j, i) => {
        const right = tableMeta(j.table);
        const rightCols = (right?.columns ?? []).map((c) => ({ value: c, label: c }));
        const leftGroups = colGroups(i);
        const note = suggestNote[`${i}|${j.table}`];
        const mode = j.mode ?? "first";
        return (
          <div className="ds-join" key={i}>
            <div className="ds-join__head">
              <Select showSearch optionFilterProp="label" placeholder={t("derived.editor.joinTable")} value={j.table || undefined} options={sourceOptions} onChange={(v) => chooseJoinTable(i, v)} style={{ flex: 1 }} />
              <Input placeholder={t("derived.editor.prefix")} value={j.prefix ?? (j.table ? `${j.table}.` : "")} onChange={(e) => setJoin(i, { prefix: e.target.value })} style={{ width: 140 }} />
              <Button type="text" size="small" icon={<MinusCircleOutlined />} aria-label={t("derived.editor.removeJoin")} onClick={() => patch({ joins: d.joins.filter((_, k) => k !== i) })} />
            </div>
            {j.table ? (
              <>
                <div className="ds-join__label">{t("derived.editor.on")}</div>
                {note !== undefined ? <div className="ds-form-hint" style={{ margin: "0 0 6px" }}>{note || t("derived.editor.suggesting")}</div> : null}
                {j.on.map(([l, r], k) => (
                  <div className="ds-where-row" key={k}>
                    <Select showSearch placeholder={t("derived.editor.left")} value={l || undefined} options={leftGroups} onChange={(v) => setJoin(i, { on: j.on.map((p, m) => (m === k ? [v, p[1]] : p)) })} style={{ flex: 1 }} popupMatchSelectWidth={false} />
                    <span className="muted">=</span>
                    <Select showSearch placeholder={t("derived.editor.right")} value={r || undefined} options={rightCols} onChange={(v) => setJoin(i, { on: j.on.map((p, m) => (m === k ? [p[0], v] : p)) })} style={{ flex: 1 }} disabled={!right} popupMatchSelectWidth={false} />
                    <Button type="text" size="small" icon={<MinusCircleOutlined />} aria-label={t("derived.editor.removePair")} disabled={j.on.length <= 1} onClick={() => setJoin(i, { on: j.on.filter((_, m) => m !== k) })} />
                  </div>
                ))}
                <Button size="small" icon={<PlusOutlined />} onClick={() => setJoin(i, { on: [...j.on, ["", ""]] })} disabled={!right}>
                  {t("derived.editor.addPair")}
                </Button>
                <div style={{ display: "flex", gap: 16, marginTop: 8, flexWrap: "wrap" }}>
                  <div>
                    <div className="ds-join__label">{t("derived.editor.joinType")}</div>
                    <Segmented size="small" value={j.type ?? "left"} onChange={(v) => setJoin(i, { type: v as JoinType })} options={JOIN_TYPES.map((ty) => ({ value: ty, label: joinTypeLabel(ty) }))} />
                  </div>
                  <div>
                    <div className="ds-join__label">{t("derived.editor.joinMode")}</div>
                    <Segmented
                      size="small"
                      value={mode}
                      onChange={(v) => setJoin(i, { mode: v as JoinMode, aggregates: v === "aggregate" && !j.aggregates?.length ? [{ col: undefined, agg: "count", as: "" }] : j.aggregates })}
                      options={JOIN_MODES.map((m) => ({ value: m, label: joinModeLabel(m) }))}
                    />
                  </div>
                  {mode === "first" ? (
                    <div>
                      <div className="ds-join__label">{t("derived.editor.firstBy")}</div>
                      <div style={{ display: "flex", gap: 8 }}>
                        <Select
                          size="small"
                          showSearch
                          allowClear
                          placeholder={t("derived.editor.firstByPlaceholder")}
                          value={j.order?.col || undefined}
                          options={rightCols}
                          onChange={(v) => setJoin(i, { order: v ? { col: v, desc: !!j.order?.desc } : null })}
                          style={{ minWidth: 160 }}
                          popupMatchSelectWidth={false}
                          disabled={!right}
                        />
                        <Segmented
                          size="small"
                          value={j.order?.desc ? "desc" : "asc"}
                          disabled={!j.order?.col}
                          onChange={(v) => setJoin(i, { order: j.order?.col ? { col: j.order.col, desc: v === "desc" } : null })}
                          options={[
                            { value: "asc", label: t("derived.editor.firstAsc") },
                            { value: "desc", label: t("derived.editor.firstDesc") },
                          ]}
                        />
                      </div>
                    </div>
                  ) : null}
                </div>
                {mode === "aggregate" ? (
                  <>
                    <div className="ds-join__label">{t("derived.editor.joinAggregates")}</div>
                    {(j.aggregates ?? []).map((a, k) => (
                      <div className="ds-where-row" key={k}>
                        <Select size="small" showSearch allowClear placeholder={t("derived.editor.aggCol")} value={a.col || undefined} options={rightCols} onChange={(v) => setJoin(i, { aggregates: (j.aggregates ?? []).map((x, m) => (m === k ? { ...x, col: v } : x)) })} style={{ flex: 1 }} popupMatchSelectWidth={false} />
                        <Select size="small" value={a.agg} options={AGGS.map((g) => ({ value: g, label: aggLabel(g) }))} onChange={(v) => setJoin(i, { aggregates: (j.aggregates ?? []).map((x, m) => (m === k ? { ...x, agg: v as JoinAgg } : x)) })} style={{ width: 120 }} />
                        <Input size="small" placeholder={a.col ? `${a.agg}_${a.col}` : a.agg} value={a.as ?? ""} onChange={(e) => setJoin(i, { aggregates: (j.aggregates ?? []).map((x, m) => (m === k ? { ...x, as: e.target.value } : x)) })} style={{ width: 130 }} />
                        <Button type="text" size="small" icon={<MinusCircleOutlined />} aria-label={t("derived.editor.removeAgg")} onClick={() => setJoin(i, { aggregates: (j.aggregates ?? []).filter((_, m) => m !== k) })} />
                      </div>
                    ))}
                    <Button size="small" icon={<PlusOutlined />} onClick={() => setJoin(i, { aggregates: [...(j.aggregates ?? []), { col: undefined, agg: "sum", as: "" } as JoinAggregate] })}>
                      {t("derived.editor.addAgg")}
                    </Button>
                  </>
                ) : (
                  <>
                    <div className="ds-join__label">{t("derived.editor.joinColumns")}</div>
                    <Select mode="multiple" allowClear placeholder={t("derived.editor.joinColumnsPlaceholder")} value={j.columns ?? []} options={rightCols} onChange={(v) => setJoin(i, { columns: v })} disabled={!right} maxTagCount="responsive" style={{ width: "100%" }} />
                  </>
                )}
              </>
            ) : null}
          </div>
        );
      })}
      <Button size="small" icon={<PlusOutlined />} onClick={() => patch({ joins: [...d.joins, newJoin()] })} disabled={!sourceMeta}>
        {t("derived.editor.addJoin")}
      </Button>
    </Form.Item>
  );

  return (
    <Drawer
      title={def ? t("derived.editor.titleEdit", { name: def.name }) : t("derived.editor.titleNew")}
      open={open}
      onClose={onClose}
      width={680}
      destroyOnClose
      footer={
        <div className="ds-drawer-foot">
          <Button onClick={runPreview} loading={previewing} disabled={!d.source}>
            {t("derived.editor.preview")}
          </Button>
          <span className="ds-toolbar__spacer" />
          <Button onClick={onClose} disabled={busy}>
            {t("derived.editor.cancel")}
          </Button>
          <Button type="primary" onClick={save} loading={busy}>
            {t("derived.editor.save")}
          </Button>
        </div>
      }
    >
      <Form layout="vertical" size="small">
        <div style={{ display: "flex", gap: 12 }}>
          <Form.Item label={t("derived.editor.name")} required validateStatus={nameErr ? "error" : undefined} help={nameErr ? t("derived.editor.nameRequired") : undefined} style={{ flex: 1 }}>
            <Input value={d.name} onChange={(e) => patch({ name: e.target.value })} placeholder={t("derived.editor.namePlaceholder")} maxLength={60} autoFocus />
          </Form.Item>
          <Form.Item label={t("derived.editor.id")} extra={def ? undefined : t("derived.editor.idExtra")} style={{ width: 220 }}>
            <Input value={d.id ?? ""} disabled placeholder={t("derived.editor.idPlaceholder")} />
          </Form.Item>
        </div>
        <Form.Item label={t("derived.editor.description")}>
          <Input value={d.description} onChange={(e) => patch({ description: e.target.value })} maxLength={200} />
        </Form.Item>

        <Form.Item label={t("derived.editor.source")} required validateStatus={sourceErr ? "error" : undefined} help={sourceErr ? t("derived.editor.sourceRequired") : undefined}>
          <Select
            showSearch
            optionFilterProp="label"
            placeholder={t("derived.editor.sourcePlaceholder")}
            value={d.source || undefined}
            options={sourceOptions}
            onChange={(v) => patch({ source: v, joins: [], where: [], columns: [], group_by: [], aggregates: [], key: "", publishMap: [] })}
          />
        </Form.Item>
        {joinsBlock}

        <Form.Item label={t("derived.editor.quickSearch")}>
          <Input value={d.q} onChange={(e) => patch({ q: e.target.value })} allowClear placeholder={t("derived.editor.quickSearchPlaceholder")} />
        </Form.Item>
        <Form.Item label={t("derived.editor.where")}>
          {d.where.map((w, i) => (
            <div className="ds-where-row" key={i}>
              <Select showSearch placeholder={t("derived.editor.whereCol")} value={w.col || undefined} options={allColGroups} onChange={(v) => patch({ where: d.where.map((x, j) => (j === i ? { ...x, col: v } : x)) })} style={{ width: 200 }} disabled={!hasCols} popupMatchSelectWidth={false} />
              <Select value={w.op} options={OPS.map((o) => ({ value: o, label: o === "contains" ? t("derived.editor.contains") : OP_SYMBOL[o] }))} onChange={(v) => patch({ where: d.where.map((x, j) => (j === i ? { ...x, op: v } : x)) })} style={{ width: 100 }} />
              <Input placeholder={t("derived.editor.whereValue")} value={String(w.value ?? "")} onChange={(e) => patch({ where: d.where.map((x, j) => (j === i ? { ...x, value: e.target.value } : x)) })} style={{ flex: 1 }} />
              <Button type="text" size="small" icon={<MinusCircleOutlined />} aria-label={t("derived.editor.removeCondition")} onClick={() => patch({ where: d.where.filter((_, j) => j !== i) })} />
            </div>
          ))}
          <Button size="small" icon={<PlusOutlined />} onClick={() => patch({ where: [...d.where, { col: "", op: "=", value: "" }] })} disabled={!hasCols}>
            {t("derived.editor.addCondition")}
          </Button>
        </Form.Item>

        <Form.Item label={t("derived.editor.groupBy")} extra={t("derived.editor.groupByExtra")}>
          <Select mode="multiple" allowClear showSearch placeholder={t("derived.editor.groupByPlaceholder")} value={d.group_by} options={allColGroups} onChange={(v) => patch({ group_by: v })} disabled={!hasCols} maxTagCount="responsive" />
        </Form.Item>
        {d.group_by.length ? (
          <Form.Item label={t("derived.editor.aggregates")} extra={t("derived.editor.aggregatesExtra")}>
            {d.aggregates.map((a, i) => (
              <div className="ds-where-row" key={i}>
                <Select showSearch allowClear placeholder={a.agg === "count" ? t("derived.editor.aggCountPlaceholder") : t("derived.editor.aggCol")} value={a.col || undefined} options={allColGroups} onChange={(v) => patch({ aggregates: d.aggregates.map((x, j) => (j === i ? { ...x, col: v ?? "" } : x)) })} style={{ flex: 1 }} disabled={!hasCols} popupMatchSelectWidth={false} />
                <Select value={a.agg} options={AGGS.map((g) => ({ value: g, label: aggLabel(g) }))} onChange={(v) => patch({ aggregates: d.aggregates.map((x, j) => (j === i ? { ...x, agg: v } : x)) })} style={{ width: 130 }} />
                <Input placeholder={a.col ? `${a.agg}_${a.col}` : a.agg} value={a.as} onChange={(e) => patch({ aggregates: d.aggregates.map((x, j) => (j === i ? { ...x, as: e.target.value } : x)) })} style={{ width: 150 }} />
                <Button type="text" size="small" icon={<MinusCircleOutlined />} aria-label={t("derived.editor.removeAgg")} onClick={() => patch({ aggregates: d.aggregates.filter((_, j) => j !== i) })} />
              </div>
            ))}
            <Button size="small" icon={<PlusOutlined />} onClick={() => patch({ aggregates: [...d.aggregates, { col: "", agg: "sum", as: "" }] })} disabled={!hasCols}>
              {t("derived.editor.addAgg")}
            </Button>
          </Form.Item>
        ) : null}

        <Form.Item label={t("derived.editor.columns")} extra={d.group_by.length ? t("derived.editor.columnsExtraGrouped") : t("derived.editor.columnsExtra")}>
          {d.columns.map((c, i) => (
            <div className="ds-where-row" key={i}>
              <Select showSearch placeholder={t("derived.editor.column")} value={c.col || undefined} options={d.group_by.length ? [{ label: t("derived.editor.groupCols"), options: d.group_by.map((g) => ({ value: g, label: g })) }] : allColGroups} onChange={(v) => patch({ columns: d.columns.map((x, j) => (j === i ? { ...x, col: v } : x)) })} style={{ flex: 1 }} disabled={!hasCols} popupMatchSelectWidth={false} />
              <Input placeholder={t("derived.editor.rename")} value={c.as} onChange={(e) => patch({ columns: d.columns.map((x, j) => (j === i ? { ...x, as: e.target.value } : x)) })} style={{ width: 180 }} />
              <Button type="text" size="small" icon={<MinusCircleOutlined />} aria-label={t("derived.editor.removeColumn")} onClick={() => patch({ columns: d.columns.filter((_, j) => j !== i) })} />
            </div>
          ))}
          <Button size="small" icon={<PlusOutlined />} onClick={() => patch({ columns: [...d.columns, { col: "", as: "" }] })} disabled={!hasCols}>
            {t("derived.editor.addColumn")}
          </Button>
        </Form.Item>

        <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
          <Form.Item label={t("derived.editor.key")} extra={t("derived.editor.keyExtra")} style={{ flex: 1, minWidth: 200 }}>
            <Select allowClear showSearch placeholder={t("derived.editor.keyPlaceholder")} value={d.key || undefined} options={outOptions} onChange={(v) => patch({ key: v ?? "" })} disabled={!hasCols} />
          </Form.Item>
          <Form.Item label={t("derived.editor.visible")} extra={t("derived.editor.visibleExtra")}>
            <Switch checked={d.visible} onChange={(v) => patch({ visible: v })} />
          </Form.Item>
          <Form.Item label={t("derived.editor.refresh")} extra={t(`derived.editor.refreshExtra.${d.refresh}`)}>
            <Segmented value={d.refresh} onChange={(v) => patch({ refresh: v as DerivedRefresh })} options={REFRESHES.map((r) => ({ value: r, label: t(`derived.refresh.${r}`) }))} />
          </Form.Item>
        </div>

        {isAdmin ? (
          <div className="ds-join" style={{ marginTop: 4 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
              <b>{t("derived.editor.publish")}</b>
              <Switch size="small" checked={d.publishOn} onChange={(v) => patch({ publishOn: v })} />
              <span className="muted" style={{ fontSize: 12 }}>
                {t("derived.editor.publishHint")}
              </span>
            </div>
            {d.publishOn ? (
              <div style={{ marginTop: 10 }}>
                <Form.Item label={t("derived.editor.publishTable")} extra={t("derived.editor.publishTableExtra")}>
                  <Select showSearch optionFilterProp="label" placeholder={t("derived.editor.publishTablePlaceholder")} value={d.publishTable || undefined} options={destOptions} onChange={(v) => patch({ publishTable: v, publishMap: [] })} />
                </Form.Item>
                <Form.Item label={t("derived.editor.publishMap")} extra={t("derived.editor.publishMapExtra")}>
                  {d.publishMap.map((m, i) => (
                    <div className="ds-where-row" key={i}>
                      <Select showSearch placeholder={t("derived.editor.destCol")} value={m.dest || undefined} options={(destMeta?.columns ?? []).map((c) => ({ value: c, label: c }))} onChange={(v) => patch({ publishMap: d.publishMap.map((x, j) => (j === i ? { ...x, dest: v } : x)) })} style={{ flex: 1 }} disabled={!destMeta} popupMatchSelectWidth={false} />
                      <span className="muted">←</span>
                      <Select showSearch placeholder={t("derived.editor.srcCol")} value={m.src || undefined} options={outOptions} onChange={(v) => patch({ publishMap: d.publishMap.map((x, j) => (j === i ? { ...x, src: v } : x)) })} style={{ flex: 1 }} popupMatchSelectWidth={false} />
                      <Button type="text" size="small" icon={<MinusCircleOutlined />} aria-label={t("derived.editor.removeMap")} onClick={() => patch({ publishMap: d.publishMap.filter((_, j) => j !== i) })} />
                    </div>
                  ))}
                  <Button size="small" icon={<PlusOutlined />} onClick={() => patch({ publishMap: [...d.publishMap, { dest: "", src: "" }] })} disabled={!destMeta}>
                    {t("derived.editor.addMap")}
                  </Button>
                </Form.Item>
              </div>
            ) : null}
          </div>
        ) : null}
      </Form>

      {previewErr ? <Alert type="error" showIcon message={previewErr} style={{ marginTop: 12 }} /> : null}
      {preview ? (
        <div className="ds-preview" style={{ marginTop: 12 }}>
          <div className="ds-preview__head">
            {t("derived.editor.previewTitle")}
            <span className="ds-toolbar__spacer" />
            <span className="muted">{t("derived.editor.previewMeta", { shown: fmt(preview.rows.length), total: fmt(preview.total), ms: fmtMs(preview.ms) })}</span>
          </div>
          <Table size="small" columns={previewColumns} dataSource={previewRows} pagination={false} scroll={{ x: "max-content", y: 260 }} locale={{ emptyText: t("derived.editor.previewEmpty") }} />
        </div>
      ) : null}
    </Drawer>
  );
}

// -------------------------------------------------------------------- tab

export default function DerivedTab() {
  const { t } = useTranslation("pages");
  const { message, modal } = AntApp.useApp();
  const { isAdmin } = useAuth();
  const { sid, bump } = useScenario();
  const tablesOut = useTables(sid);
  const list = useLoad((s) => api.derived(sid, s), [sid]);
  const graph = useLoad((s) => api.derivedGraph(s), []);
  const [editorOpen, setEditorOpen] = useState(false);
  const [editing, setEditing] = useState<DerivedDef | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [lineageDef, setLineageDef] = useState<DerivedDef | null>(null);

  const defs = list.data?.derived ?? [];
  const tables = tablesOut?.tables ?? [];
  const layers = tablesOut?.layers ?? {};
  const tableName = (name: string) => {
    const m = tables.find((tb) => tb.name === name);
    return m ? tableLabel(m) : name;
  };

  const reloadAll = () => {
    list.reload();
    graph.reload();
  };

  const openNew = () => {
    setEditing(null);
    setEditorOpen(true);
  };
  const openEdit = (def: DerivedDef) => {
    setEditing(def);
    setEditorOpen(true);
  };

  const dependentsOf = (id: string, g: DerivedGraph | null): string[] => (g?.edges ?? []).filter(([from]) => from === id).map(([, to]) => to);

  const toggleVisible = async (def: DerivedDef, visible: boolean) => {
    if (!def.id) return;
    setBusyId(def.id);
    try {
      const { status: _s, ...rest } = def;
      void _s;
      await api.derivedSave({ ...rest, visible });
      list.reload();
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setBusyId(null);
    }
  };

  const recompute = async (def: DerivedDef) => {
    if (!def.id) return;
    setBusyId(def.id);
    try {
      const st = await api.derivedRecompute(def.id, sid);
      message.success(t("derived.recomputed", { name: def.name, rows: fmt(st.rows), ms: fmtMs(st.ms) }));
      list.reload();
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setBusyId(null);
    }
  };

  const publish = async (def: DerivedDef) => {
    if (!def.id) return;
    setBusyId(def.id);
    try {
      const out = await api.derivedPublish(def.id);
      message.success(t("derived.published", { table: out.table, rows: fmt(out.published_rows), ms: fmtMs(out.replanned_ms) }));
      bump();
      list.reload();
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setBusyId(null);
    }
  };

  const remove = async (def: DerivedDef) => {
    if (!def.id) return;
    setBusyId(def.id);
    try {
      await api.derivedDelete(def.id);
      message.success(t("derived.deleted", { name: def.name }));
      reloadAll();
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        const deps = dependentsFromError(e);
        const fromGraph = dependentsOf(def.id, graph.data).filter((x) => graph.data?.nodes.find((n) => n.id === x)?.kind === "derived");
        const shown = deps.length ? deps : fromGraph;
        modal.error({
          title: t("derived.inUseTitle", { name: def.name }),
          content: (
            <div>
              <div>{t("derived.inUseText")}</div>
              {shown.length ? (
                <ul style={{ margin: "8px 0 0", paddingLeft: 20 }}>
                  {shown.map((x) => (
                    <li key={x}>{x}</li>
                  ))}
                </ul>
              ) : (
                <div className="muted" style={{ marginTop: 8 }}>{e.message}</div>
              )}
            </div>
          ),
        });
      } else {
        message.error(errorText(e));
      }
    } finally {
      setBusyId(null);
    }
  };

  const columns: ColumnsType<DerivedDef> = [
    {
      title: t("derived.cols.name"),
      key: "name",
      render: (_, r) => (
        <div>
          <div style={{ fontWeight: 600 }}>{r.name}</div>
          <div className="muted" style={{ fontSize: 12 }}>
            {r.id}
            {r.description ? ` · ${r.description}` : ""}
          </div>
        </div>
      ),
    },
    {
      title: t("derived.cols.source"),
      key: "source",
      render: (_, r) => (
        <span>
          {tableName(r.query.source)}
          {r.query.joins?.length ? <span className="muted"> {t("derived.cols.joinsN", { count: r.query.joins.length })}</span> : null}
          {r.query.group_by?.length ? <span className="muted"> · {t("derived.cols.groupedBy", { cols: r.query.group_by.join(", ") })}</span> : null}
        </span>
      ),
    },
    { title: t("derived.cols.rows"), key: "rows", align: "right", render: (_, r) => (r.status ? fmt(r.status.rows) : "–") },
    { title: t("derived.cols.computedAt"), key: "computed_at", render: (_, r) => fmtTime(r.status?.computed_at) || "–" },
    { title: t("derived.cols.ms"), key: "ms", align: "right", render: (_, r) => (r.status ? fmtMs(r.status.ms) : "–") },
    {
      title: t("derived.cols.status"),
      key: "status",
      render: (_, r) =>
        r.status?.stale ? (
          <Tooltip title={t("derived.staleTip")}>
            <Tag color="warning">{t("derived.stale")}</Tag>
          </Tooltip>
        ) : (
          <Tag color="success">{t("derived.fresh")}</Tag>
        ),
    },
    {
      title: t("derived.cols.visible"),
      key: "visible",
      render: (_, r) => <Switch size="small" checked={r.visible !== false} loading={busyId === r.id} onChange={(v) => toggleVisible(r, v)} />,
    },
    {
      title: t("derived.cols.refresh"),
      key: "refresh",
      render: (_, r) => (
        <>
          <Tag>{t(`derived.refresh.${r.refresh === "manual" ? "manual" : "auto"}`)}</Tag>
          {r.status?.snapshot ? <Tag>{t("derived.snapshot")}</Tag> : null}
        </>
      ),
    },
    { title: t("derived.cols.publish"), key: "publish", render: (_, r) => (r.publish ? tableName(r.publish.table) : <span className="muted">–</span>) },
    {
      title: "",
      key: "actions",
      align: "right",
      render: (_, r) => (
        <div className="ds-toolbar" style={{ justifyContent: "flex-end", flexWrap: "nowrap" }}>
          <Button size="small" icon={<EditOutlined />} onClick={() => openEdit(r)}>
            {t("derived.actions.edit")}
          </Button>
          <Button size="small" icon={<ApartmentOutlined />} onClick={() => setLineageDef(r)}>
            {t("derived.actions.lineage")}
          </Button>
          <Tooltip title={t("derived.actions.recomputeTip")}>
            <Button size="small" icon={<ReloadOutlined />} loading={busyId === r.id} onClick={() => recompute(r)}>
              {t("derived.actions.recompute")}
            </Button>
          </Tooltip>
          {isAdmin && r.publish ? (
            <Popconfirm title={t("derived.actions.publishConfirm", { table: r.publish.table })} okText={t("derived.actions.publish")} cancelText={t("derived.editor.cancel")} onConfirm={() => publish(r)}>
              <Button size="small" loading={busyId === r.id}>
                {t("derived.actions.publish")}
              </Button>
            </Popconfirm>
          ) : null}
          <Popconfirm title={t("derived.actions.deleteConfirm", { name: r.name })} okText={t("derived.actions.delete")} okButtonProps={{ danger: true }} cancelText={t("derived.editor.cancel")} onConfirm={() => remove(r)}>
            <Button size="small" danger loading={busyId === r.id}>
              {t("derived.actions.delete")}
            </Button>
          </Popconfirm>
        </div>
      ),
    },
  ];

  const staleCount = defs.filter((d) => d.status?.stale).length;
  const manualCount = defs.filter((d) => d.refresh === "manual").length;
  const publishCount = defs.filter((d) => d.publish).length;

  // dependency list: for each derived table, what it reads and who reads it
  const kindOf = (id: string) => graph.data?.nodes.find((n) => n.id === id)?.kind ?? "table";
  const graphRows = defs.map((d) => {
    const id = d.id ?? "";
    const inputs = (graph.data?.edges ?? []).filter(([, to]) => to === id).map(([from]) => from);
    const readers = (graph.data?.edges ?? []).filter(([from]) => from === id).map(([, to]) => to);
    return { id, name: d.name, inputs, readers };
  });
  const nodeLabel = (id: string) => {
    const k = kindOf(id);
    if (k === "worksheet") return `${t("derived.graph.worksheet")} ${id}`;
    if (k === "derived") return defs.find((d) => d.id === id)?.name ?? id;
    return tableName(id);
  };

  return (
    <div>
      <div className="ds-stats">
        <Stat label={t("derived.stats.count")} value={fmt(defs.length)} hint={t("derived.stats.countHint")} />
        <Stat label={t("derived.stats.stale")} value={fmt(staleCount)} hint={t("derived.stats.staleHint")} />
        <Stat label={t("derived.stats.manual")} value={fmt(manualCount)} hint={t("derived.stats.manualHint")} />
        <Stat label={t("derived.stats.published")} value={fmt(publishCount)} hint={t("derived.stats.publishedHint")} />
      </div>

      <Card
        title={t("derived.listTitle")}
        count={defs.length}
        flush
        extra={
          <div className="ds-toolbar">
            <span className="muted">{t("derived.scenarioNote", { sid })}</span>
            <Button size="small" icon={<ReloadOutlined />} onClick={reloadAll}>
              {t("derived.actions.refreshList")}
            </Button>
            <Button size="small" type="primary" icon={<PlusOutlined />} onClick={openNew}>
              {t("derived.actions.new")}
            </Button>
          </div>
        }
      >
        {list.err ? <LoadError err={list.err} onRetry={list.reload} /> : null}
        {list.busy && !list.data ? (
          <Loading />
        ) : (
          <Table<DerivedDef> size="small" rowKey={(r) => r.id ?? r.name} columns={columns} dataSource={defs} pagination={false} locale={{ emptyText: t("derived.empty") }} scroll={{ x: "max-content" }} />
        )}
      </Card>

      <div style={{ height: 12 }} />
      <Card title={t("derived.graph.title")} extra={<StatusBadge kind="derived" />}>
        {graph.err ? <LoadError err={graph.err} onRetry={graph.reload} /> : null}
        {graphRows.length === 0 ? (
          <div className="muted">{t("derived.graph.empty")}</div>
        ) : (
          <table className="ds-kv">
            <tbody>
              {graphRows.map((g) => (
                <tr key={g.id}>
                  <th>
                    <Button type="link" size="small" style={{ padding: 0, height: "auto", fontWeight: 600 }} onClick={() => setLineageDef(defs.find((d) => d.id === g.id) ?? null)}>
                      {g.name}
                    </Button>
                    <div className="muted" style={{ fontWeight: 400, fontSize: 12 }}>{g.id}</div>
                  </th>
                  <td>
                    <div>
                      <span className="muted">{t("derived.graph.reads")}</span> {g.inputs.length ? g.inputs.map(nodeLabel).join(", ") : "–"}
                    </div>
                    <div>
                      <span className="muted">{t("derived.graph.readBy")}</span> {g.readers.length ? g.readers.map(nodeLabel).join(", ") : t("derived.graph.nobody")}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>

      <DerivedLineage open={!!lineageDef} def={lineageDef} tables={tables} layers={layers} onClose={() => setLineageDef(null)} />
      <DerivedEditor
        open={editorOpen}
        def={editing}
        sid={sid}
        tables={tables}
        layers={layers}
        onClose={() => setEditorOpen(false)}
        onSaved={reloadAll}
      />
    </div>
  );
}
