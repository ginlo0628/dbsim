/* CD to JD workspace (user tables cdjd_*; see logic.ts). Two screens on one route
 * family: /cdjd is the overview (what waits on whom, JD Current, recent submits)
 * and /cdjd/:batch is one batch (the five-step path, the allocation the AM
 * edits, the calculation behind it and the JD versions).
 *
 * The screen is built from Ant Design components (Card, Statistic, Steps, Table,
 * Segmented, Alert, Tag, List, Form); cdjd.css only adds the cell tints and the
 * small layout grids.
 */
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  Alert, App as AntApp, Button, Card, Checkbox, Form, Input, InputNumber, List, Modal, Progress, Segmented, Select, Space, Spin, Statistic,
  Steps, Table, Tabs, Tag, Typography,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import { ArrowLeftOutlined, DatabaseOutlined, PlusOutlined, ReloadOutlined } from "@ant-design/icons";
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { errorText } from "../../api";
import { useAuth } from "../../app/auth";
import { CATEGORICAL, slds } from "../../app/theme";
import { EmptyState, PageHeader } from "../../components";
import {
  STAGE_LABEL, STEPS, addMapping, buildModel, createBatch, loadRaw, newVersion, nfmt, parseLines, saveEdits, setUnmappedAction,
  setVersionStatus, signed, submitVersion, type AllocRow, type Batch, type CdLine, type EditDraft, type JdRow, type Model, type StageKey,
  type Version,
} from "./logic";
import "./cdjd.css";

const { Text } = Typography;

// ------------------------------------------------------------- data hook

function useCdjd() {
  const [model, setModel] = useState<Model | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const reload = useCallback(async () => {
    setLoading(true);
    try {
      const { raw, canEdit, missing } = await loadRaw();
      setModel(buildModel(raw, canEdit, missing));
      setError(null);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setLoading(false);
    }
  }, []);
  useEffect(() => {
    void reload();
  }, [reload]);
  return { model, error, loading, reload };
}

// ---------------------------------------------------------- small pieces

const STAGE_COLOR: Record<StageKey, string> = { receive: "warning", mapping: "warning", review: "processing", revising: "processing", submitted: "success", rejected: "error" };
const NO_GAP = { marginInlineEnd: 0 } as const;

function StageChip({ stage }: { stage: StageKey }) {
  return <Tag color={STAGE_COLOR[stage]} style={NO_GAP}>{STAGE_LABEL[stage]}</Tag>;
}

function Delta({ v }: { v: number }) {
  if (!v) return <Text type="secondary">0</Text>;
  return <span className={v > 0 ? "cdjd-up" : "cdjd-down"}>{signed(v)}</span>;
}

const Id = ({ children }: { children: ReactNode }) => <span className="cdjd-id">{children}</span>;
const Dash = () => <Text type="secondary">–</Text>;

interface Kpi {
  label: string;
  value: string;
  sub: ReactNode;
  bad?: boolean;
}

function Kpis({ items }: { items: Kpi[] }) {
  return (
    <div className="cdjd-kpis">
      {items.map((k) => (
        <Card key={k.label} size="small" styles={{ body: { padding: "16px 20px" } }}>
          <Statistic title={k.label} value={k.value} />
          <div className={`cdjd-kpi__sub${k.bad ? " cdjd-down" : ""}`}>{k.sub}</div>
        </Card>
      ))}
    </div>
  );
}

function nextStep(b: Batch): string {
  switch (b.stage) {
    case "receive": return "Add the customer demand lines";
    case "mapping": return `Decide on ${b.unmapped.length} unmapped line${b.unmapped.length > 1 ? "s" : ""}`;
    case "review": return `Review and submit v${b.latest.ver}`;
    case "revising": return `Submit v${b.latest.ver} to replace v${b.current?.ver}`;
    case "submitted": return "–";
    default: return "Nothing is published";
  }
}

const batchUrl = (id: string) => `/cdjd/${encodeURIComponent(id)}`;
const FLUSH = { body: { padding: 0 } } as const;

// --------------------------------------------------------------- overview

type Filter = "all" | "action" | "submitted" | "rejected";

function Overview({ model, reload }: { model: Model; reload: () => Promise<void> }) {
  const nav = useNavigate();
  const [filter, setFilter] = useState<Filter>("all");
  const [creating, setCreating] = useState(false);
  const { batches } = model;

  const cur = batches.filter((b) => b.current).map((b) => ({ b, v: b.current as Version }));
  const jdDie = cur.reduce((s, x) => s + x.v.die, 0);
  const jdWafers = cur.reduce((s, x) => s + x.v.wafers, 0);
  const waiting = batches.filter((b) => b.needsAction);
  const unmappedLines = batches.filter((b) => b.stage === "mapping").reduce((s, b) => s + b.unmapped.length, 0);
  const draftDie = batches.filter((b) => b.stage === "review" || b.stage === "revising").reduce((s, b) => s + b.latest.die, 0);

  const pipe = STEPS.map((name, i) => ({ name, list: batches.filter((b) => b.stage !== "rejected" && b.step === i) }));
  const most = Math.max(1, ...pipe.map((p) => p.list.length));

  const { months, snps, chart } = useMemo(() => {
    const cell = new Map<string, Map<string, number>>();
    const snpSet = new Set<string>();
    for (const { v } of cur) {
      for (const r of v.jd) {
        snpSet.add(r.snp);
        if (!cell.has(r.month)) cell.set(r.month, new Map());
        const m = cell.get(r.month) as Map<string, number>;
        m.set(r.snp, (m.get(r.snp) ?? 0) + r.wafers);
      }
    }
    const ms = [...cell.keys()].sort();
    const ss = [...snpSet].sort();
    return { months: ms, snps: ss, chart: ms.map((m) => ({ month: m, ...Object.fromEntries(ss.map((s) => [s, cell.get(m)?.get(s) ?? 0])) })) };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [model]);

  const feed = useMemo(() => {
    const out: { b: Batch; v: Version; dDie: number | null; dWaf: number | null }[] = [];
    for (const b of batches) {
      let prev: Version | null = null;
      for (const v of b.versions) {
        if (v.status !== "Submitted") continue;
        out.push({ b, v, dDie: prev ? v.die - prev.die : null, dWaf: prev ? v.wafers - prev.wafers : null });
        prev = v;
      }
    }
    return out.sort((x, y) => String(y.v.frozenAt ?? "").localeCompare(String(x.v.frozenAt ?? "")) || y.v.ver - x.v.ver).slice(0, 6);
  }, [batches]);

  const shown = batches.filter((b) => (filter === "all" ? true : filter === "action" ? b.needsAction : filter === "submitted" ? b.stage === "submitted" : b.stage === "rejected"));
  const counts: Record<Filter, number> = { all: batches.length, action: waiting.length, submitted: batches.filter((b) => b.stage === "submitted").length, rejected: batches.filter((b) => b.stage === "rejected").length };
  const filterName: Record<Filter, string> = { all: "All", action: "Needs action", submitted: "Submitted", rejected: "Rejected" };

  const columns: ColumnsType<Batch> = [
    { title: "Batch", key: "id", render: (_, b) => <Link to={batchUrl(b.id)} onClick={(e) => e.stopPropagation()}><Id>{b.id}</Id></Link> },
    { title: "Customer", dataIndex: "customer" },
    { title: "CD version", dataIndex: "cdVersion" },
    { title: "Stage", key: "stage", render: (_, b) => <StageChip stage={b.stage} /> },
    { title: "Next step", key: "next", render: (_, b) => nextStep(b) },
    { title: "CD lines", key: "lines", align: "right", render: (_, b) => nfmt(b.lines.length) },
    { title: "CD die", key: "cdDie", align: "right", render: (_, b) => nfmt(b.cdDie) },
    { title: "JD die", key: "jdDie", align: "right", render: (_, b) => nfmt((b.current ?? b.latest).die) },
    { title: "Wafers", key: "wafers", align: "right", render: (_, b) => nfmt((b.current ?? b.latest).wafers) },
    {
      title: "JD version", key: "jdv",
      render: (_, b) => (
        <Space size={4}>
          {b.current ? <Tag color="success" style={NO_GAP}>v{b.current.ver} current</Tag> : null}
          {b.latest.status === "Draft" ? <Tag style={NO_GAP}>v{b.latest.ver} draft</Tag> : null}
          {!b.current && b.latest.status !== "Draft" ? <Tag color={b.latest.status === "Rejected" ? "error" : undefined} style={NO_GAP}>v{b.latest.ver} {b.latest.status.toLowerCase()}</Tag> : null}
        </Space>
      ),
    },
    { title: "Edited", key: "edited", align: "right", render: (_, b) => (b.current ?? b.latest).editedRows || <Text type="secondary">0</Text> },
  ];

  return (
    <div className="ds-page">
      <PageHeader
        kind="workbook"
        object="Demand"
        title="CD to JD"
        meta="Customer demand becomes JD: CPN to product, split across the SCM Planning BOM by ratio, die to wafers, AM review, versioned submit."
        actions={
          <>
            <Button icon={<ReloadOutlined />} onClick={() => void reload()}>Refresh</Button>
            <Link to="/workbooks"><Button icon={<DatabaseOutlined />}>Master data</Button></Link>
            {model.canEdit ? <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreating(true)}>New CD batch</Button> : null}
          </>
        }
      />

      <div className="ds-stack">
        <Kpis
          items={[
            { label: "Batches waiting", value: nfmt(waiting.length), sub: `of ${batches.length} batches` },
            { label: "JD Current, die", value: nfmt(jdDie), sub: `${cur.length} batch${cur.length === 1 ? "" : "es"} submitted` },
            { label: "JD Current, wafers", value: nfmt(jdWafers), sub: months.length ? `${months[0]} to ${months[months.length - 1]}` : "no months yet" },
            { label: "In review, die", value: nfmt(draftDie), sub: "not in JD Current yet" },
            { label: "Unmapped lines", value: nfmt(unmappedLines), sub: unmappedLines ? "need a mapping decision" : "all CPNs mapped", bad: unmappedLines > 0 },
          ]}
        />

        <Card title="Batches by step" size="small" styles={FLUSH}>
          <div className="cdjd-pipe" aria-label="Batches by step">
            {pipe.map((p, i) => (
              <div className="cdjd-pipe__step" key={p.name}>
                <Statistic title={<><span className="cdjd-pipe__no">{i + 1}</span> {p.name}</>} value={p.list.length} valueStyle={p.list.length ? undefined : { color: slds.lineStrong }} />
                <Progress percent={(p.list.length / most) * 100} showInfo={false} size="small" strokeColor={slds.brand} />
                <div className="cdjd-pipe__who">
                  {p.list.slice(0, 4).map((b) => <Link key={b.id} to={batchUrl(b.id)}>{b.customer}</Link>)}
                  {p.list.length > 4 ? <span>+{p.list.length - 4}</span> : null}
                </div>
              </div>
            ))}
          </div>
        </Card>

        <div className="ds-grid-2-1">
          <Card title="JD Current, wafers by month" extra={<Text type="secondary">stacked by SCM Planning BOM item</Text>}>
            {chart.length ? (
              <div style={{ height: 280 }} data-ui="chart">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={chart} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
                    <CartesianGrid stroke={slds.rule} vertical={false} />
                    <XAxis dataKey="month" tickLine={false} axisLine={{ stroke: slds.lineStrong }} tick={{ fontSize: 12, fill: slds.text2 }} />
                    <YAxis tickLine={false} axisLine={false} width={48} tick={{ fontSize: 12, fill: slds.text2 }} tickFormatter={(v: number) => nfmt(v)} />
                    <Tooltip formatter={(v: number) => nfmt(v)} cursor={{ fill: slds.canvas }} />
                    <Legend iconType="square" iconSize={10} wrapperStyle={{ fontSize: 12 }} formatter={(v: string) => <span style={{ color: slds.text }}>{v}</span>} />
                    {snps.map((s, i) => <Bar key={s} dataKey={s} stackId="w" fill={CATEGORICAL[i % CATEGORICAL.length]} maxBarSize={56} isAnimationActive={false} />)}
                  </BarChart>
                </ResponsiveContainer>
              </div>
            ) : (
              <EmptyState title="No JD submitted yet" text="Wafers by month appear here once an AM submits a JD version." />
            )}
          </Card>
          <Card title="Recent JD submissions" styles={FLUSH}>
            {feed.length ? (
              <List
                dataSource={feed}
                rowKey={(x) => `${x.b.id}|${x.v.ver}`}
                renderItem={({ b, v, dDie, dWaf }) => (
                  <List.Item style={{ padding: "12px 24px" }} extra={<Text strong style={{ fontVariantNumeric: "tabular-nums" }}>{nfmt(v.wafers)} wafers</Text>}>
                    <List.Item.Meta
                      title={<Space size={8}><Link to={batchUrl(b.id)}>{b.customer}</Link><span>v{v.ver}</span>{v.isCurrent ? <Tag color="success" style={NO_GAP}>current</Tag> : null}</Space>}
                      description={
                        <>
                          {dDie === null ? `First submit, ${nfmt(v.die)} die` : <>vs v{v.ver - 1}: <Delta v={dDie} /> die, <Delta v={dWaf ?? 0} /> wafers</>}
                          {v.by ? ` · by ${v.by}` : ""}{v.note ? ` · ${v.note}` : ""}
                        </>
                      }
                    />
                  </List.Item>
                )}
              />
            ) : (
              <EmptyState title="Nothing submitted" text="Each AM submit is listed here with its change against the version before." />
            )}
          </Card>
        </div>

        <Card
          title={<>CD batches <Text type="secondary" style={{ fontWeight: 400 }}>({shown.length})</Text></>}
          styles={FLUSH}
          extra={
            <Segmented<Filter>
              aria-label="Filter batches"
              value={filter}
              onChange={setFilter}
              options={(["all", "action", "submitted", "rejected"] as const).map((f) => ({ value: f, label: `${filterName[f]} ${counts[f]}` }))}
            />
          }
        >
          <Table<Batch>
            rowKey="id"
            columns={columns}
            dataSource={shown}
            pagination={false}
            scroll={{ x: "max-content" }}
            rowClassName={() => "cdjd-row--link"}
            onRow={(b) => ({ onClick: () => nav(batchUrl(b.id)) })}
            locale={{ emptyText: <EmptyState title="No batches here" text="Change the filter, or start with New CD batch." /> }}
          />
        </Card>
      </div>
      {creating ? <NewBatch model={model} onClose={() => setCreating(false)} onDone={async (id) => { setCreating(false); await reload(); nav(batchUrl(id)); }} /> : null}
    </div>
  );
}

// -------------------------------------------------------------- new batch

function NewBatch({ model, onClose, onDone }: { model: Model; onClose: () => void; onDone: (id: string) => Promise<void> }) {
  const { message } = AntApp.useApp();
  const [customer, setCustomer] = useState("");
  const [cdVersion, setCdVersion] = useState("");
  const [id, setId] = useState("");
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const parsed = useMemo(() => parseLines(text), [text]);
  const auto = customer && cdVersion ? `CDJD-${customer.replace(/^customer\s*/i, "").replace(/\s+/g, "").toUpperCase()}-${cdVersion.replace(/\s+/g, "")}` : "";
  const batchId = (id || auto).trim();
  const exists = model.batches.some((b) => b.id === batchId);
  const unknown = [...new Set(parsed.rows.map((r) => r.cpn).filter((c) => !model.cpnMap.has(c)))];
  const ok = !!batchId && !exists && !!customer.trim() && !!cdVersion.trim() && parsed.rows.length > 0 && parsed.errors.length === 0;
  const go = async () => {
    setBusy(true);
    try {
      await createBatch({ id: batchId, customer: customer.trim(), cdVersion: cdVersion.trim(), note: "" }, parsed.rows);
      message.success(`Batch ${batchId} created with ${parsed.rows.length} lines`);
      await onDone(batchId);
    } catch (e) {
      message.error(errorText(e));
      setBusy(false);
    }
  };
  return (
    <Modal open title="New CD batch" onCancel={onClose} onOk={() => void go()} okText="Create batch" okButtonProps={{ disabled: !ok, loading: busy }} width={640}>
      <Form layout="vertical" style={{ marginTop: 12 }}>
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
          <Form.Item label="Customer" required style={{ marginBottom: 12 }}>
            <Input aria-label="Customer" value={customer} onChange={(e) => setCustomer(e.target.value)} placeholder="Customer D" />
          </Form.Item>
          <Form.Item label="CD version" required style={{ marginBottom: 12 }}>
            <Input aria-label="CD version" value={cdVersion} onChange={(e) => setCdVersion(e.target.value)} placeholder="2026W49" />
          </Form.Item>
        </div>
        <Form.Item label="Batch ID" validateStatus={exists ? "error" : undefined} help={exists ? "This batch ID already exists." : undefined} style={{ marginBottom: 12 }}>
          <Input aria-label="Batch ID" value={id} onChange={(e) => setId(e.target.value)} placeholder={auto || "CDJD-D-2026W49"} />
        </Form.Item>
        <Form.Item label="Demand lines" required extra="CPN, month (YYYY-MM), die. Paste from Excel, one line each." style={{ marginBottom: 8 }}>
          <Input.TextArea aria-label="Demand lines" rows={7} value={text} onChange={(e) => setText(e.target.value)} placeholder={"CPN-A-100\t2027-01\t150000\nCPN-A-200\t2027-01\t80000"} style={{ fontFamily: "Consolas, monospace", fontSize: 13 }} />
        </Form.Item>
      </Form>
      <Text type="secondary">{parsed.rows.length ? `${parsed.rows.length} lines, ${nfmt(parsed.rows.reduce((s, r) => s + r.qty, 0))} die.` : "No lines yet."}</Text>
      {unknown.length ? <Alert style={{ marginTop: 8 }} type="warning" showIcon message={`${unknown.length} CPN not in the mapping: ${unknown.slice(0, 4).join(", ")}. The batch will wait for a mapping decision.`} /> : null}
      {parsed.errors.length ? <Alert style={{ marginTop: 8 }} type="error" showIcon message={parsed.errors.slice(0, 3).map((e) => <div key={e}>{e}</div>)} /> : null}
    </Modal>
  );
}

// ------------------------------------------------------------ batch page

function Path({ b }: { b: Batch }) {
  const v = b.latest;
  const mapped = b.lines.length - b.unmapped.length;
  const sums = [
    b.lines.length ? `${nfmt(b.lines.length)} lines, ${nfmt(b.cdDie)} die` : "No demand lines yet",
    !b.lines.length ? "–" : b.unmapped.length ? `${mapped}/${b.lines.length} mapped; ${b.unmapped.length} unmapped ${{ Wait: "waiting", Skip: "skipped", Reject: "rejected" }[b.unmappedAction]}` : `All ${b.lines.length} lines mapped`,
    v.alloc.length ? `${nfmt(v.alloc.length)} Planning BOM rows, ${nfmt(v.alloc.reduce((s, a) => s + a.wafers0, 0))} wafers` : "–",
    v.status === "Draft" ? `v${v.ver} draft, ${v.alloc.filter((a) => a.edited).length} rows edited` : v.status === "Rejected" ? `v${v.ver} rejected` : `v${v.ver} submitted${v.by ? ` by ${v.by}` : ""}`,
    b.current ? `v${b.current.ver} current: ${nfmt(b.current.die)} die, ${nfmt(b.current.wafers)} wafers` : "Not submitted",
  ];
  return (
    <Card size="small" style={{ marginBottom: 16 }} styles={{ body: { padding: "16px 20px" } }}>
      <Steps
        size="small"
        items={STEPS.map((name, i) => {
          const rejectedHere = b.stage === "rejected" && i === b.step;
          const done = b.stage === "submitted" ? true : i < b.step;
          const now = !rejectedHere && !done && i === b.step;
          const state = rejectedHere ? "Rejected" : done ? "Done" : now ? (i === 1 ? "Decision needed" : i === 3 ? "Your turn" : "In progress") : "Waiting";
          return {
            title: name,
            subTitle: now || rejectedHere ? state : undefined,
            description: sums[i],
            status: rejectedHere ? ("error" as const) : done ? ("finish" as const) : now ? ("process" as const) : ("wait" as const),
          };
        })}
      />
    </Card>
  );
}

function monthsAround(rows: AllocRow[]): string[] {
  const all = rows.flatMap((r) => [r.cdMonth, r.month]).filter(Boolean).sort();
  if (!all.length) return [];
  const [y0, m0] = all[0].split("-").map(Number);
  const [y1, m1] = all[all.length - 1].split("-").map(Number);
  const out: string[] = [];
  for (let k = y0 * 12 + m0 - 1 - 3; k <= y1 * 12 + m1 - 1 + 6; k += 1) out.push(`${Math.floor(k / 12)}-${String((k % 12) + 1).padStart(2, "0")}`);
  return out;
}

interface ViewRow {
  a: AllocRow;
  d?: EditDraft;
  die: number;
  month: string;
  wafers: number;
  first: boolean;
}

const groupRow = (first: boolean) => (first ? "cdjd-row--group" : "");

function Allocation({ b, v, editable, reload }: { b: Batch; v: Version; editable: boolean; reload: () => Promise<void> }) {
  const { message } = AntApp.useApp();
  const [drafts, setDrafts] = useState<Record<string, EditDraft>>({});
  const [busy, setBusy] = useState(false);
  useEffect(() => setDrafts({}), [b.id, v.ver]);
  const months = useMemo(() => monthsAround(v.alloc).map((m) => ({ value: m, label: m })), [v.alloc]);
  const set = (a: AllocRow, patch: EditDraft) =>
    setDrafts((d) => {
      const next = { ...d[a.id], ...patch };
      const same = (next.die === undefined || next.die === null || next.die === a.die) && (!next.month || next.month === a.month) && (next.note === undefined || next.note === a.note);
      const out = { ...d };
      if (same) delete out[a.id];
      else out[a.id] = next;
      return out;
    });
  const dirty = Object.keys(drafts).length;
  const view: ViewRow[] = v.alloc.map((a, i) => {
    const d = drafts[a.id];
    const die = d?.die === undefined || d?.die === null ? a.die : Math.max(0, Math.round(d.die));
    return { a, d, die, month: d?.month || a.month, wafers: die > 0 && a.net > 0 ? Math.ceil(die / a.net - 1e-9) : 0, first: i === 0 || v.alloc[i - 1].line !== a.line };
  });
  const tot = view.reduce((s, r) => ({ die0: s.die0 + r.a.die0, die: s.die + r.die, w0: s.w0 + r.a.wafers0, w: s.w + r.wafers }), { die0: 0, die: 0, w0: 0, w: 0 });
  const save = async () => {
    setBusy(true);
    try {
      const n = await saveEdits(b, v, drafts);
      message.success(n ? `Saved ${n} change${n > 1 ? "s" : ""} to v${v.ver}` : "Nothing to save");
      setDrafts({});
      await reload();
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  if (!v.alloc.length) return <EmptyState title="No allocation yet" text="Allocation rows appear once at least one CD line maps to a product." />;

  const dieDirty = (r: ViewRow) => r.d?.die !== undefined && r.d.die !== null && r.die !== r.a.die;
  const monDirty = (r: ViewRow) => !!r.d?.month && r.d.month !== r.a.month;
  const tint = (isDirty: boolean, isEdited: boolean) => (isDirty ? "cdjd-cell--dirty" : isEdited ? "cdjd-cell--edited" : "");
  const columns: ColumnsType<ViewRow> = [
    { title: "Line", key: "line", align: "right", width: 64, render: (_, r) => (r.first ? r.a.line : "") },
    { title: "CPN", key: "cpn", render: (_, r) => (r.first ? <Id>{r.a.cpn}</Id> : "") },
    { title: "Product", key: "jdp", render: (_, r) => (r.first ? <Id>{r.a.jdp}</Id> : "") },
    { title: "SCM Planning BOM", key: "snp", render: (_, r) => <Id>{r.a.snp}</Id> },
    { title: "Ratio", key: "pct", align: "right", render: (_, r) => `${nfmt(r.a.pct)}%` },
    { title: "CD month", key: "cdMonth", render: (_, r) => r.a.cdMonth },
    { title: "Converted die", key: "die0", align: "right", render: (_, r) => nfmt(r.a.die0) },
    {
      title: "Die", key: "die", align: "right", width: 150,
      onCell: (r) => ({ className: tint(dieDirty(r), r.die !== r.a.die0) }),
      render: (_, r) =>
        editable ? (
          <InputNumber
            size="small" min={0} precision={0} controls={false} className="cdjd-in--num" aria-label={`Die, line ${r.a.line} ${r.a.snp}`}
            value={r.d?.die === undefined || r.d?.die === null ? r.a.die : r.d.die}
            formatter={(x) => (x === undefined || x === null ? "" : nfmt(Number(x)))}
            parser={(x) => Number((x ?? "").replace(/[^\d]/g, ""))}
            onChange={(x) => set(r.a, { die: x === null ? 0 : Number(x) })}
          />
        ) : nfmt(r.die),
    },
    {
      title: "Month", key: "month", width: 130,
      onCell: (r) => ({ className: tint(monDirty(r), r.month !== r.a.cdMonth) }),
      render: (_, r) => (editable ? <Select size="small" aria-label={`Month, line ${r.a.line} ${r.a.snp}`} value={r.month} options={months} onChange={(x) => set(r.a, { month: x })} style={{ width: 106 }} /> : r.month),
    },
    { title: "Wafers", key: "wafers", align: "right", render: (_, r) => nfmt(r.wafers) },
    { title: "Die change", key: "chg", align: "right", render: (_, r) => <Delta v={r.die - r.a.die0} /> },
    {
      title: "Reason", key: "note",
      render: (_, r) =>
        editable ? (
          <Input size="small" aria-label={`Reason, line ${r.a.line} ${r.a.snp}`} value={r.d?.note ?? r.a.note} placeholder={r.die !== r.a.die0 || r.month !== r.a.cdMonth ? "Why?" : ""} onChange={(e) => set(r.a, { note: e.target.value })} style={{ minWidth: 160 }} />
        ) : (
          <>{r.a.note}{r.a.edited && r.a.editVer ? <Text type="secondary">{r.a.note ? " · " : ""}edited in v{r.a.editVer}</Text> : null}</>
        ),
    },
  ];
  return (
    <>
      <Table<ViewRow>
        className="cdjd-atable"
        size="small"
        rowKey={(r) => r.a.id}
        columns={columns}
        dataSource={view}
        pagination={false}
        scroll={{ x: "max-content" }}
        rowClassName={(r) => groupRow(r.first)}
        summary={() => (
          <Table.Summary>
            <Table.Summary.Row>
              <Table.Summary.Cell index={0} colSpan={6}><Text strong>Total, {nfmt(view.length)} rows</Text></Table.Summary.Cell>
              <Table.Summary.Cell index={6} align="right"><Text strong>{nfmt(tot.die0)}</Text></Table.Summary.Cell>
              <Table.Summary.Cell index={7} align="right"><Text strong>{nfmt(tot.die)}</Text></Table.Summary.Cell>
              <Table.Summary.Cell index={8} />
              <Table.Summary.Cell index={9} align="right"><Text strong>{nfmt(tot.w)}</Text></Table.Summary.Cell>
              <Table.Summary.Cell index={10} align="right"><Delta v={tot.die - tot.die0} /></Table.Summary.Cell>
              <Table.Summary.Cell index={11}>{tot.w !== tot.w0 ? <Text type="secondary">wafers <Delta v={tot.w - tot.w0} /> vs converted</Text> : null}</Table.Summary.Cell>
            </Table.Summary.Row>
          </Table.Summary>
        )}
      />
      {editable && dirty ? (
        <div className="cdjd-savebar">
          <Text strong>{dirty} unsaved change{dirty > 1 ? "s" : ""}</Text>
          <Text type="secondary">Total becomes {nfmt(tot.die)} die, {nfmt(tot.w)} wafers.</Text>
          <span style={{ flex: 1 }} />
          <Button onClick={() => setDrafts({})} disabled={busy}>Discard</Button>
          <Button type="primary" loading={busy} onClick={() => void save()}>Save to v{v.ver}</Button>
        </div>
      ) : null}
    </>
  );
}

function Calculation({ b, v }: { b: Batch; v: Version }) {
  if (!v.alloc.length) return <EmptyState title="Nothing calculated yet" text="The split and the wafer conversion show here once a line is mapped." />;
  const rows = v.alloc.map((a, i) => ({ a, first: i === 0 || v.alloc[i - 1].line !== a.line }));
  type R = (typeof rows)[number];
  const split: ColumnsType<R> = [
    { title: "Line", key: "line", align: "right", width: 64, render: (_, r) => (r.first ? r.a.line : "") },
    { title: "CPN", key: "cpn", render: (_, r) => (r.first ? <Id>{r.a.cpn}</Id> : "") },
    { title: "Product", key: "jdp", render: (_, r) => (r.first ? <Id>{r.a.jdp}</Id> : "") },
    { title: "CD die", key: "cd", align: "right", render: (_, r) => (r.first ? nfmt(b.lines.find((l) => l.line === r.a.line)?.qty ?? 0) : "") },
    { title: "SCM Planning BOM", key: "snp", render: (_, r) => <Id>{r.a.snp}</Id> },
    { title: "Ratio", key: "pct", align: "right", render: (_, r) => `${nfmt(r.a.pct)}%` },
    { title: "Ratio × die", key: "raw", align: "right", render: (_, r) => nfmt(r.a.raw, 2) },
    { title: "Rounded down", key: "floor", align: "right", render: (_, r) => nfmt(r.a.floor) },
    { title: "Remainder", key: "rem", align: "right", render: (_, r) => nfmt(r.a.raw - r.a.floor, 2) },
    { title: "+1", key: "bonus", align: "right", render: (_, r) => (r.a.bonus ? "+1" : <Dash />) },
    { title: "Die", key: "die", align: "right", render: (_, r) => <Text strong>{nfmt(r.a.die0)}</Text> },
  ];
  const wafer: ColumnsType<R> = [
    { title: "Line", key: "line", align: "right", width: 64, render: (_, r) => r.a.line },
    { title: "SCM Planning BOM", key: "snp", render: (_, r) => <Id>{r.a.snp}</Id> },
    { title: "TM6", key: "tm6", render: (_, r) => <Id>{r.a.tm6}</Id> },
    { title: "GDPW", key: "gdpw", align: "right", render: (_, r) => nfmt(r.a.gdpw) },
    { title: "AS_Test", key: "as", align: "right", render: (_, r) => nfmt(r.a.asTest, 2) },
    { title: "SortM", key: "sm", align: "right", render: (_, r) => nfmt(r.a.sortM, 2) },
    { title: "Net die per wafer", key: "net", align: "right", render: (_, r) => nfmt(r.a.net, 1) },
    { title: "Die", key: "die", align: "right", render: (_, r) => nfmt(r.a.die) },
    { title: "Die ÷ net", key: "div", align: "right", render: (_, r) => (r.a.net ? nfmt(r.a.die / r.a.net, 2) : "–") },
    { title: "Wafers", key: "w", align: "right", render: (_, r) => <Text strong>{nfmt(r.a.wafers)}</Text> },
  ];
  const common = { size: "small" as const, pagination: false as const, scroll: { x: "max-content" as const }, className: "cdjd-atable", rowKey: (r: R) => r.a.id, rowClassName: (r: R) => groupRow(r.first) };
  return (
    <div className="cdjd-calc">
      <div>
        <div className="cdjd-formula"><Text strong>1. Split across the SCM Planning BOM.</Text> Die of a CD line is split across its SCM Planning BOM items by ratio. Each share is rounded down, then the die left over go one by one to the largest remainders, so the total never changes.</div>
        <Table<R> {...common} columns={split} dataSource={rows} />
      </div>
      <div>
        <div className="cdjd-formula"><Text strong>2. Die to wafers.</Text> Wafers = die ÷ (GDPW × AS_Test × SortM), always rounded up. The parameters come from the TM6 of the SCM Planning BOM item.</div>
        <Table<R> {...common} columns={wafer} dataSource={rows} />
      </div>
    </div>
  );
}

interface DiffRow {
  k: string;
  line: number;
  cpn: string;
  snp: string;
  x?: JdRow;
  y?: JdRow;
  dDie: number;
  dWaf: number;
  moved: boolean;
}

function Versions({ b }: { b: Batch }) {
  const subs = b.versions;
  const [pair, setPair] = useState<[number, number]>(() => (subs.length > 1 ? [subs[subs.length - 2].ver, subs[subs.length - 1].ver] : [subs[0].ver, subs[0].ver]));
  const [onlyChanged, setOnlyChanged] = useState(true);
  const va = subs.find((v) => v.ver === pair[0]) ?? subs[0];
  const vb = subs.find((v) => v.ver === pair[1]) ?? subs[subs.length - 1];
  const diff = useMemo<DiffRow[]>(() => {
    const keys = new Map<string, { line: number; cpn: string; snp: string }>();
    for (const v of [va, vb]) for (const r of v.jd) keys.set(`${r.line}|${r.snp}`, { line: r.line, cpn: r.cpn, snp: r.snp });
    const get = (v: Version, k: string) => v.jd.find((r) => `${r.line}|${r.snp}` === k);
    return [...keys.entries()]
      .map(([k, h]) => { const x = get(va, k); const y = get(vb, k); return { k, ...h, x, y, dDie: (y?.die ?? 0) - (x?.die ?? 0), dWaf: (y?.wafers ?? 0) - (x?.wafers ?? 0), moved: (x?.month ?? "") !== (y?.month ?? "") }; })
      .sort((p, q) => p.line - q.line || p.snp.localeCompare(q.snp));
  }, [va, vb]);
  const rows = onlyChanged ? diff.filter((d) => d.dDie || d.dWaf || d.moved) : diff;
  const list = subs.map((v, i) => ({ v, p: i > 0 ? subs[i - 1] : null }));
  type L = (typeof list)[number];
  const vcols: ColumnsType<L> = [
    { title: "Version", key: "ver", render: (_, { v }) => <Space size={8}><Text strong>v{v.ver}</Text>{v.isCurrent ? <Tag color="success" style={NO_GAP}>JD Current</Tag> : null}</Space> },
    { title: "Status", key: "status", render: (_, { v }) => <Tag color={v.status === "Submitted" ? "blue" : v.status === "Draft" ? "warning" : "error"} style={NO_GAP}>{v.status}</Tag> },
    { title: "Submitted by", key: "by", render: (_, { v }) => v.by || <Dash /> },
    { title: "Rows", key: "rows", align: "right", render: (_, { v }) => nfmt(v.jd.length) },
    { title: "Die", key: "die", align: "right", render: (_, { v }) => nfmt(v.die) },
    { title: "Wafers", key: "waf", align: "right", render: (_, { v }) => nfmt(v.wafers) },
    { title: "Die vs previous", key: "dd", align: "right", render: (_, { v, p }) => (p ? <Delta v={v.die - p.die} /> : <Dash />) },
    { title: "Wafers vs previous", key: "dw", align: "right", render: (_, { v, p }) => (p ? <Delta v={v.wafers - p.wafers} /> : <Dash />) },
    { title: "Edited rows", key: "ed", align: "right", render: (_, { v }) => v.editedRows || <Text type="secondary">0</Text> },
    { title: "Snapshot", key: "snap", render: (_, { v }) => (v.frozen ? `Frozen ${v.frozenAt ?? ""}` : v.status === "Submitted" ? "Not frozen, still calculated" : <Text type="secondary">Draft, calculated live</Text>) },
    { title: "Note", key: "note", render: (_, { v }) => v.note },
  ];
  const dcols: ColumnsType<DiffRow> = [
    { title: "Line", key: "line", align: "right", width: 64, render: (_, d) => d.line },
    { title: "CPN", key: "cpn", render: (_, d) => <Id>{d.cpn}</Id> },
    { title: "SCM Planning BOM", key: "snp", render: (_, d) => <Id>{d.snp}</Id> },
    { title: `Month v${va.ver}`, key: "mx", render: (_, d) => d.x?.month ?? "–" },
    { title: `Month v${vb.ver}`, key: "my", onCell: (d) => ({ className: d.moved ? "cdjd-cell--edited" : "" }), render: (_, d) => d.y?.month ?? "–" },
    { title: `Die v${va.ver}`, key: "dx", align: "right", render: (_, d) => nfmt(d.x?.die ?? 0) },
    { title: `Die v${vb.ver}`, key: "dy", align: "right", render: (_, d) => nfmt(d.y?.die ?? 0) },
    { title: "Die change", key: "dd", align: "right", render: (_, d) => <Delta v={d.dDie} /> },
    { title: `Wafers v${va.ver}`, key: "wx", align: "right", render: (_, d) => nfmt(d.x?.wafers ?? 0) },
    { title: `Wafers v${vb.ver}`, key: "wy", align: "right", render: (_, d) => nfmt(d.y?.wafers ?? 0) },
    { title: "Wafer change", key: "dw", align: "right", render: (_, d) => <Delta v={d.dWaf} /> },
  ];
  const opts = subs.map((v) => ({ value: v.ver, label: `v${v.ver} ${v.status}` }));
  return (
    <div>
      <Table<L> size="small" rowKey={(r) => r.v.ver} columns={vcols} dataSource={list} pagination={false} scroll={{ x: "max-content" }} />
      {subs.length > 1 ? (
        <>
          <div className="ds-toolbar cdjd-compare">
            <Text strong>Compare</Text>
            <Select size="small" aria-label="Compare from" value={pair[0]} onChange={(x) => setPair([x, pair[1]])} options={opts} style={{ width: 140 }} />
            <Text type="secondary">with</Text>
            <Select size="small" aria-label="Compare to" value={pair[1]} onChange={(x) => setPair([pair[0], x])} options={opts} style={{ width: 140 }} />
            <Checkbox checked={onlyChanged} onChange={(e) => setOnlyChanged(e.target.checked)}>Changed rows only</Checkbox>
            <span className="ds-toolbar__spacer" />
            <span>Net: <Delta v={vb.die - va.die} /> die, <Delta v={vb.wafers - va.wafers} /> wafers</span>
          </div>
          <Table<DiffRow>
            size="small" rowKey="k" columns={dcols} dataSource={rows} pagination={false} scroll={{ x: "max-content" }}
            locale={{ emptyText: `v${va.ver} and v${vb.ver} are identical.` }}
          />
        </>
      ) : null}
    </div>
  );
}

function MappingBanner({ b, model, reload }: { b: Batch; model: Model; reload: () => Promise<void> }) {
  const { message } = AntApp.useApp();
  const [pick, setPick] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState("");
  const cpns = [...new Set(b.unmapped.map((l) => l.cpn))];
  const run = async (key: string, fn: () => Promise<void>, done: string) => {
    setBusy(key);
    try {
      await fn();
      message.success(done);
      await reload();
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setBusy("");
    }
  };
  return (
    <Alert
      type="warning"
      showIcon
      style={{ marginBottom: 16 }}
      message={<Text strong>{b.unmapped.length} of {b.lines.length} lines have no product</Text>}
      description={
        <>
          <div style={{ marginBottom: 10 }}>Map the CPN, skip those lines, or reject the batch. The other lines are already converted below.</div>
          <div className="cdjd-banner__rows">
            {cpns.map((c) => {
              const ls = b.unmapped.filter((l) => l.cpn === c);
              return (
                <div className="cdjd-banner__row" key={c}>
                  <Id>{c}</Id>
                  <Text type="secondary">{ls.length} line{ls.length > 1 ? "s" : ""}, {nfmt(ls.reduce((s, l) => s + l.qty, 0))} die</Text>
                  {model.canEdit ? (
                    <>
                      <Select size="small" placeholder="Map to product" value={pick[c]} onChange={(x) => setPick({ ...pick, [c]: x })} options={model.jdps.map((j) => ({ value: j, label: j }))} style={{ width: 150 }} />
                      <Button size="small" disabled={!pick[c]} loading={busy === c} onClick={() => void run(c, () => addMapping(c, pick[c]), `${c} mapped to ${pick[c]}`)}>Save mapping</Button>
                    </>
                  ) : null}
                </div>
              );
            })}
          </div>
          {model.canEdit ? (
            <Space>
              <Button type="primary" loading={busy === "skip"} onClick={() => void run("skip", () => setUnmappedAction(b, "Skip"), "Unmapped lines skipped")}>Skip unmapped lines</Button>
              <Button danger loading={busy === "reject"} onClick={() => void run("reject", () => setUnmappedAction(b, "Reject"), "Batch rejected")}>Reject batch</Button>
            </Space>
          ) : null}
        </>
      }
    />
  );
}

function BatchView({ model, id, reload }: { model: Model; id: string; reload: () => Promise<void> }) {
  const { message, modal } = AntApp.useApp();
  const { user } = useAuth();
  const b = model.batches.find((x) => x.id === id);
  const [ver, setVer] = useState<number | null>(null);
  const [busy, setBusy] = useState("");
  const [note, setNote] = useState("");
  const [asking, setAsking] = useState(false);
  useEffect(() => setVer(null), [id]);
  if (!b) {
    return (
      <div className="ds-page">
        <PageHeader kind="workbook" object="CD to JD" title={id} />
        <Card><EmptyState title="Batch not found" text="It may have been removed." action={<Link to="/cdjd"><Button>Back to CD to JD</Button></Link>} /></Card>
      </div>
    );
  }
  const v = b.versions.find((x) => x.ver === ver) ?? b.latest;
  const who = user?.username ?? "";
  const canWork = model.canEdit && b.stage !== "rejected" && b.stage !== "mapping" && b.stage !== "receive";
  const editable = canWork && v.status === "Draft" && v.ver === b.latest.ver;
  const run = async (key: string, fn: () => Promise<unknown>, done: string) => {
    setBusy(key);
    try {
      await fn();
      message.success(done);
      await reload();
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setBusy("");
    }
  };
  const draft = b.latest.status === "Draft" ? b.latest : null;
  const actions = (
    <>
      <Link to="/cdjd"><Button icon={<ArrowLeftOutlined />}>All batches</Button></Link>
      <Button icon={<ReloadOutlined />} onClick={() => void reload()}>Refresh</Button>
      {model.canEdit && b.unmappedAction !== "Wait" && b.unmapped.length ? <Button onClick={() => void run("reopen", () => setUnmappedAction(b, "Wait"), "Mapping decision reopened")}>Reopen mapping decision</Button> : null}
      {canWork && draft ? (
        <>
          <Button danger loading={busy === "rej"} onClick={() => modal.confirm({ title: `Reject v${draft.ver}?`, content: b.current ? `JD Current stays at v${b.current.ver}.` : "Nothing will be published for this batch.", okText: "Reject version", okButtonProps: { danger: true }, onOk: () => run("rej", () => setVersionStatus(b, draft, "Rejected", who), `v${draft.ver} rejected`) })}>Reject</Button>
          <Button type="primary" onClick={() => { setNote(""); setAsking(true); }}>Submit JD v{draft.ver}</Button>
        </>
      ) : null}
      {model.canEdit && !draft && b.stage !== "mapping" && b.stage !== "receive" && !(b.unmapped.length && b.unmappedAction === "Reject") ? (
        <Button type="primary" icon={<PlusOutlined />} loading={busy === "new"} onClick={() => void run("new", async () => { const n = await newVersion(b); setVer(n); }, `v${b.latest.ver + 1} opened as a draft`)}>New JD version</Button>
      ) : null}
    </>
  );
  const prevSubmitted = b.current && draft && b.current.ver !== draft.ver ? b.current : null;
  const cdCols: ColumnsType<CdLine> = [
    { title: "Line", dataIndex: "line", align: "right", width: 64 },
    { title: "CPN", key: "cpn", render: (_, l) => <Id>{l.cpn}</Id> },
    { title: "Month", dataIndex: "month" },
    { title: "Die", key: "qty", align: "right", render: (_, l) => nfmt(l.qty) },
    { title: "Product", key: "jdp", render: (_, l) => (l.jdp ? <Id>{l.jdp}</Id> : <Dash />) },
    {
      title: "Mapping", key: "map",
      render: (_, l) => (l.jdp ? <Tag color="success" style={NO_GAP}>Mapped</Tag> : <Tag color={b.unmappedAction === "Wait" ? "warning" : "error"} style={NO_GAP}>{{ Wait: "Unmapped, waiting", Skip: "Unmapped, skipped", Reject: "Unmapped, rejected" }[b.unmappedAction]}</Tag>),
    },
  ];
  const allocNote = editable
    ? `v${v.ver} is a draft: change die or month in place, save, then submit. Edited cells are tinted.`
    : v.status === "Draft"
      ? `v${v.ver} is a draft. It can be edited once the mapping decision is made.`
      : v.frozen
        ? `v${v.ver} was submitted${v.by ? ` by ${v.by}` : ""} and frozen ${v.frozenAt ?? ""}. Open a new JD version to change it.`
        : `v${v.ver} is ${v.status.toLowerCase()}.`;
  return (
    <div className="ds-page">
      <PageHeader
        kind="workbook"
        object="CD to JD"
        title={b.id}
        meta={<Space size={8} wrap><span>{b.customer}</span><span>CD version {b.cdVersion}</span><StageChip stage={b.stage} /></Space>}
        actions={actions}
      />
      <Path b={b} />
      {b.stage === "mapping" ? <MappingBanner b={b} model={model} reload={reload} /> : null}
      {b.stage === "rejected" ? (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 16 }}
          message="This batch is rejected"
          description={b.unmapped.length && b.unmappedAction === "Reject" ? "It was rejected at the mapping step. Reopen the mapping decision to continue." : `v${b.latest.ver} was rejected and no earlier version was submitted. Open a new JD version to continue.`}
        />
      ) : null}
      <div className="ds-stack">
        <Kpis
          items={[
            { label: "CD die", value: nfmt(b.cdDie), sub: `${b.lines.length} lines${b.unmapped.length ? `, ${b.unmapped.length} unmapped` : ""}` },
            { label: `JD die, v${v.ver}`, value: nfmt(v.die), sub: v.alloc.length ? <><Delta v={v.die - v.alloc.reduce((s, a) => s + a.die0, 0)} /> vs converted</> : "–" },
            { label: `Wafers, v${v.ver}`, value: nfmt(v.wafers), sub: prevSubmitted ? <><Delta v={v.wafers - prevSubmitted.wafers} /> vs v{prevSubmitted.ver} current</> : `${nfmt(v.jd.length)} Planning BOM rows` },
            { label: "AM edits", value: nfmt(v.editedRows), sub: "rows changed by hand" },
            { label: "JD Current", value: b.current ? `v${b.current.ver}` : "–", sub: b.current ? `${nfmt(b.current.wafers)} wafers${b.current.by ? `, by ${b.current.by}` : ""}` : "not submitted yet" },
          ]}
        />
        <Card styles={FLUSH}>
          <Tabs
            defaultActiveKey="alloc"
            tabBarStyle={{ padding: "0 20px", marginBottom: 0 }}
            tabBarExtraContent={
              <Space size={8}>
                <Text type="secondary">JD version</Text>
                <Segmented<number>
                  aria-label="JD version"
                  size="small"
                  value={v.ver}
                  onChange={setVer}
                  options={b.versions.map((x) => ({ value: x.ver, label: `v${x.ver} ${x.status === "Draft" ? "draft" : x.isCurrent ? "current" : x.status.toLowerCase()}` }))}
                />
              </Space>
            }
            items={[
              { key: "alloc", label: "Allocation", children: (
                <>
                  <Alert banner type={editable ? "info" : v.status === "Draft" ? "warning" : v.status === "Rejected" ? "error" : "success"} showIcon message={allocNote} />
                  <Allocation b={b} v={v} editable={editable} reload={reload} />
                </>
              ) },
              { key: "calc", label: "Calculation", children: <Calculation b={b} v={v} /> },
              { key: "versions", label: `JD versions (${b.versions.length})`, children: <Versions b={b} /> },
              { key: "cd", label: `Customer demand (${b.lines.length})`, children: b.lines.length ? (
                <Table<CdLine>
                  size="small" rowKey="line" columns={cdCols} dataSource={b.lines} pagination={false}
                  summary={() => (
                    <Table.Summary>
                      <Table.Summary.Row>
                        <Table.Summary.Cell index={0} colSpan={3}><Text strong>Total</Text></Table.Summary.Cell>
                        <Table.Summary.Cell index={3} align="right"><Text strong>{nfmt(b.cdDie)}</Text></Table.Summary.Cell>
                        <Table.Summary.Cell index={4} colSpan={2} />
                      </Table.Summary.Row>
                    </Table.Summary>
                  )}
                />
              ) : <EmptyState title="No demand lines" text="Add them in the workbook CD to JD Conversion, sheet Customer Demand." /> },
            ]}
          />
        </Card>
      </div>
      {asking && draft ? (
        <Modal
          open
          title={`Submit JD v${draft.ver} for ${b.customer}`}
          okText={`Submit v${draft.ver}`}
          onCancel={() => setAsking(false)}
          confirmLoading={busy === "sub"}
          onOk={() => void run("sub", () => submitVersion(b, draft, who, note), `JD v${draft.ver} submitted and frozen`).then(() => setAsking(false))}
        >
          <p style={{ marginTop: 0 }}>
            {nfmt(draft.die)} die, {nfmt(draft.wafers)} wafers in {nfmt(draft.jd.length)} rows; {draft.editedRows} edited by hand.
            {b.current ? <> It replaces v{b.current.ver} as JD Current: <Delta v={draft.die - b.current.die} /> die, <Delta v={draft.wafers - b.current.wafers} /> wafers.</> : " It becomes JD Current."}
          </p>
          <p>The rows are frozen as submitted. Later changes to master data will not move them.</p>
          <Form layout="vertical">
            <Form.Item label="Note for this version" style={{ marginBottom: 0 }}>
              <Input aria-label="Note for this version" value={note} onChange={(e) => setNote(e.target.value)} placeholder="What changed and why" maxLength={200} showCount />
            </Form.Item>
          </Form>
        </Modal>
      ) : null}
    </div>
  );
}

// ------------------------------------------------------------------ page

export default function CdjdPage() {
  const { batch } = useParams();
  const { model, error, loading, reload } = useCdjd();
  if (!model) {
    return (
      <div className="ds-page">
        <PageHeader kind="workbook" object="Demand" title="CD to JD" />
        <Card>{loading ? <div style={{ display: "grid", placeItems: "center", minHeight: 160 }}><Spin /></div> : <EmptyState title="Could not load CD to JD" text={error ?? ""} action={<Button onClick={() => void reload()}>Try again</Button>} />}</Card>
      </div>
    );
  }
  if (model.missing.includes("cdjd_batch")) {
    return (
      <div className="ds-page">
        <PageHeader kind="workbook" object="Demand" title="CD to JD" />
        <Card><EmptyState title="The CD to JD tables are not set up" text={`Missing user tables: ${model.missing.join(", ")}. An admin creates them through the DbSim app builder.`} /></Card>
      </div>
    );
  }
  return batch ? <BatchView model={model} id={batch} reload={reload} /> : <Overview model={model} reload={reload} />;
}
