/* CD to JD workspace (user tables cdjd_*; see logic.ts). Two screens on one route
 * family: /cdjd is the overview (what waits on whom, JD Current, recent submits)
 * and /cdjd/:batch is one batch (the five-step path, the allocation the AM
 * edits, the calculation behind it and the JD versions).
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { App as AntApp, Button, Input, Modal, Select, Spin, Tabs } from "antd";
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { errorText } from "../../api";
import { useAuth } from "../../app/auth";
import { CATEGORICAL } from "../../app/theme";
import { Card, EmptyState, PageHeader } from "../../components";
import {
  STAGE_LABEL, STEPS, addMapping, buildModel, createBatch, loadRaw, newVersion, nfmt, parseLines, saveEdits, setUnmappedAction,
  setVersionStatus, signed, submitVersion, type AllocRow, type Batch, type EditDraft, type Model, type StageKey, type Version,
} from "./logic";
import "./cdjd.css";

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

const CHIP: Record<StageKey, string> = { receive: "action", mapping: "action", review: "action", revising: "action", submitted: "ok", rejected: "bad" };

function StageChip({ stage }: { stage: StageKey }) {
  return <span className={`cdjd-chip cdjd-chip--${CHIP[stage]}`}>{STAGE_LABEL[stage]}</span>;
}

function Delta({ v }: { v: number }) {
  if (!v) return <span className="cdjd-mute">0</span>;
  return <span className={v > 0 ? "cdjd-up" : "cdjd-down"}>{signed(v)}</span>;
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

// --------------------------------------------------------------- overview

function Overview({ model, reload }: { model: Model; reload: () => Promise<void> }) {
  const nav = useNavigate();
  const [filter, setFilter] = useState<"all" | "action" | "submitted" | "rejected">("all");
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
  const counts = { all: batches.length, action: waiting.length, submitted: batches.filter((b) => b.stage === "submitted").length, rejected: batches.filter((b) => b.stage === "rejected").length };

  return (
    <div className="ds-page">
      <PageHeader
        kind="workbook"
        object="Demand"
        title="CD to JD"
        meta="Customer demand becomes JD: CPN to JDP, split to SNP by Planning BOM ratio, die to wafers, AM review, versioned submit."
        actions={
          <>
            <Button onClick={() => void reload()}>Refresh</Button>
            <Link to="/workbooks"><Button>Master data</Button></Link>
            {model.canEdit ? <Button type="primary" onClick={() => setCreating(true)}>New CD batch</Button> : null}
          </>
        }
      />

      <div className="ds-stack">
        <div className="ds-kpis">
          <div className="ds-kpi"><div className="ds-kpi__label">Batches waiting</div><div className="ds-kpi__value">{nfmt(waiting.length)}</div><div className="ds-kpi__delta">of {batches.length} batches</div></div>
          <div className="ds-kpi"><div className="ds-kpi__label">JD Current, die</div><div className="ds-kpi__value">{nfmt(jdDie)}</div><div className="ds-kpi__delta">{cur.length} batch{cur.length === 1 ? "" : "es"} submitted</div></div>
          <div className="ds-kpi"><div className="ds-kpi__label">JD Current, wafers</div><div className="ds-kpi__value">{nfmt(jdWafers)}</div><div className="ds-kpi__delta">{months.length ? `${months[0]} to ${months[months.length - 1]}` : "no months yet"}</div></div>
          <div className="ds-kpi"><div className="ds-kpi__label">In review, die</div><div className="ds-kpi__value">{nfmt(draftDie)}</div><div className="ds-kpi__delta">not in JD Current yet</div></div>
          <div className="ds-kpi"><div className="ds-kpi__label">Unmapped lines</div><div className="ds-kpi__value">{nfmt(unmappedLines)}</div><div className={`ds-kpi__delta${unmappedLines ? " ds-kpi__delta--bad" : ""}`}>{unmappedLines ? "need a mapping decision" : "all CPNs mapped"}</div></div>
        </div>

        <div className="cdjd-pipe" aria-label="Batches by step">
          {pipe.map((p, i) => (
            <div className="cdjd-pipe__step" key={p.name}>
              <div className="cdjd-pipe__name"><span className="cdjd-pipe__no">{i + 1}</span>{p.name}</div>
              <div className={`cdjd-pipe__count${p.list.length ? "" : " cdjd-pipe__count--zero"}`}>{p.list.length}</div>
              <div className="cdjd-pipe__bar"><i style={{ width: `${(p.list.length / most) * 100}%` }} /></div>
              <div className="cdjd-pipe__who">
                {p.list.slice(0, 4).map((b) => <Link key={b.id} to={`/cdjd/${encodeURIComponent(b.id)}`}>{b.customer}</Link>)}
                {p.list.length > 4 ? <span>+{p.list.length - 4}</span> : null}
              </div>
            </div>
          ))}
        </div>

        <div className="ds-grid-2-1">
          <Card title="JD Current, wafers by month" extra={<span className="cdjd-mute" style={{ fontSize: 13 }}>stacked by SNP</span>}>
            {chart.length ? (
              <div style={{ height: 280 }} data-ui="chart">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={chart} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
                    <CartesianGrid stroke="#F0F1F3" vertical={false} />
                    <XAxis dataKey="month" tickLine={false} axisLine={{ stroke: "#CFD3D9" }} tick={{ fontSize: 12, fill: "#5F6368" }} />
                    <YAxis tickLine={false} axisLine={false} width={48} tick={{ fontSize: 12, fill: "#5F6368" }} tickFormatter={(v: number) => nfmt(v)} />
                    <Tooltip formatter={(v: number) => nfmt(v)} cursor={{ fill: "#F2F4F7" }} />
                    <Legend iconType="square" iconSize={10} wrapperStyle={{ fontSize: 12 }} formatter={(v: string) => <span style={{ color: "#111111" }}>{v}</span>} />
                    {snps.map((s, i) => <Bar key={s} dataKey={s} stackId="w" fill={CATEGORICAL[i % CATEGORICAL.length]} maxBarSize={56} isAnimationActive={false} />)}
                  </BarChart>
                </ResponsiveContainer>
              </div>
            ) : (
              <EmptyState title="No JD submitted yet" text="Wafers by month appear here once an AM submits a JD version." />
            )}
          </Card>
          <Card title="Recent JD submissions" flush>
            {feed.length ? (
              <ul className="cdjd-feed">
                {feed.map(({ b, v, dDie, dWaf }) => (
                  <li key={`${b.id}|${v.ver}`}>
                    <span><Link to={`/cdjd/${encodeURIComponent(b.id)}`}>{b.customer}</Link> · v{v.ver}{v.isCurrent ? " · current" : ""}</span>
                    <span className="n" style={{ fontVariantNumeric: "tabular-nums" }}>{nfmt(v.wafers)} wafers</span>
                    <span className="cdjd-feed__sub">
                      {dDie === null ? `First submit, ${nfmt(v.die)} die` : <>vs v{v.ver - 1}: <Delta v={dDie} /> die, <Delta v={dWaf ?? 0} /> wafers</>}
                      {v.by ? ` · by ${v.by}` : ""}{v.note ? ` · ${v.note}` : ""}
                    </span>
                  </li>
                ))}
              </ul>
            ) : (
              <EmptyState title="Nothing submitted" text="Each AM submit is listed here with its change against the version before." />
            )}
          </Card>
        </div>

        <Card
          title="CD batches"
          count={shown.length}
          flush
          extra={
            <div className="cdjd-vtabs" role="group" aria-label="Filter batches">
              {(["all", "action", "submitted", "rejected"] as const).map((f) => (
                <button key={f} type="button" aria-pressed={filter === f} onClick={() => setFilter(f)}>
                  {{ all: "All", action: "Needs action", submitted: "Submitted", rejected: "Rejected" }[f]} {counts[f]}
                </button>
              ))}
            </div>
          }
        >
          {shown.length ? (
            <div className="cdjd-scroll">
              <table className="cdjd-table">
                <thead>
                  <tr>
                    <th>Batch</th><th>Customer</th><th>CD version</th><th>Stage</th><th>Next step</th><th className="n">CD lines</th><th className="n">CD die</th>
                    <th className="n">JD die</th><th className="n">Wafers</th><th>JD version</th><th className="n">Edited</th>
                  </tr>
                </thead>
                <tbody>
                  {shown.map((b) => {
                    const v = b.current ?? b.latest;
                    return (
                      <tr key={b.id} className="cdjd-row--link" onClick={() => nav(`/cdjd/${encodeURIComponent(b.id)}`)}>
                        <td className="id"><Link to={`/cdjd/${encodeURIComponent(b.id)}`} onClick={(e) => e.stopPropagation()}>{b.id}</Link></td>
                        <td>{b.customer}</td>
                        <td>{b.cdVersion}</td>
                        <td><StageChip stage={b.stage} /></td>
                        <td>{nextStep(b)}</td>
                        <td className="n">{nfmt(b.lines.length)}</td>
                        <td className="n">{nfmt(b.cdDie)}</td>
                        <td className="n">{nfmt(v.die)}</td>
                        <td className="n">{nfmt(v.wafers)}</td>
                        <td>{b.current ? `v${b.current.ver} current` : `v${b.latest.ver} draft`}{b.current && b.latest.ver > b.current.ver && b.latest.status === "Draft" ? `, v${b.latest.ver} draft` : ""}</td>
                        <td className="n">{v.editedRows || <span className="cdjd-mute">0</span>}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : (
            <EmptyState title="No batches here" text="Change the filter, or start with New CD batch." />
          )}
        </Card>
      </div>
      {creating ? <NewBatch model={model} onClose={() => setCreating(false)} onDone={async (id) => { setCreating(false); await reload(); nav(`/cdjd/${encodeURIComponent(id)}`); }} /> : null}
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
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12, marginBottom: 12 }}>
        <label>Customer<Input value={customer} onChange={(e) => setCustomer(e.target.value)} placeholder="Customer D" /></label>
        <label>CD version<Input value={cdVersion} onChange={(e) => setCdVersion(e.target.value)} placeholder="2026W49" /></label>
      </div>
      <label>Batch ID<Input value={id} onChange={(e) => setId(e.target.value)} placeholder={auto || "CDJD-D-2026W49"} status={exists ? "error" : undefined} /></label>
      {exists ? <div className="cdjd-down" style={{ fontSize: 13 }}>This batch ID already exists.</div> : null}
      <div style={{ marginTop: 12 }}>
        <label>Demand lines: CPN, month (YYYY-MM), die. Paste from Excel, one line each.
          <Input.TextArea rows={7} value={text} onChange={(e) => setText(e.target.value)} placeholder={"CPN-A-100\t2027-01\t150000\nCPN-A-200\t2027-01\t80000"} style={{ fontFamily: "Consolas, monospace", fontSize: 13 }} />
        </label>
      </div>
      <div style={{ fontSize: 13, marginTop: 8, color: "var(--ds-text2)" }}>
        {parsed.rows.length ? `${parsed.rows.length} lines, ${nfmt(parsed.rows.reduce((s, r) => s + r.qty, 0))} die.` : "No lines yet."}
        {unknown.length ? <span className="cdjd-down"> {unknown.length} CPN not in the mapping: {unknown.slice(0, 4).join(", ")}. The batch will wait for a mapping decision.</span> : null}
        {parsed.errors.slice(0, 3).map((e) => <div key={e} className="cdjd-down">{e}</div>)}
      </div>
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
    v.alloc.length ? `${nfmt(v.alloc.length)} SNP rows, ${nfmt(v.alloc.reduce((s, a) => s + a.wafers0, 0))} wafers` : "–",
    v.status === "Draft" ? `v${v.ver} draft, ${v.alloc.filter((a) => a.edited).length} rows edited` : v.status === "Rejected" ? `v${v.ver} rejected` : `v${v.ver} submitted${v.by ? ` by ${v.by}` : ""}`,
    b.current ? `v${b.current.ver} current: ${nfmt(b.current.die)} die, ${nfmt(b.current.wafers)} wafers` : "Not submitted",
  ];
  return (
    <div className="cdjd-path">
      {STEPS.map((name, i) => {
        const rejectedHere = b.stage === "rejected" && i === b.step;
        const done = b.stage === "submitted" ? true : i < b.step;
        const now = !rejectedHere && !done && i === b.step;
        const cls = rejectedHere ? "stop" : done ? "done" : now ? "now" : "todo";
        const state = rejectedHere ? "Rejected" : done ? "Done" : now ? (i === 1 ? "Decision needed" : i === 3 ? "Your turn" : "In progress") : "Waiting";
        return (
          <div key={name} className={`cdjd-path__step cdjd-path__step--${cls}`}>
            <div className="cdjd-path__head"><span className="cdjd-path__no">{i + 1}</span><span className="truncate">{name}</span><span className="cdjd-path__state">{state}</span></div>
            <div className="cdjd-path__sum">{sums[i]}</div>
          </div>
        );
      })}
    </div>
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

function Allocation({ b, v, editable, reload }: { b: Batch; v: Version; editable: boolean; reload: () => Promise<void> }) {
  const { message } = AntApp.useApp();
  const [drafts, setDrafts] = useState<Record<string, EditDraft>>({});
  const [busy, setBusy] = useState(false);
  useEffect(() => setDrafts({}), [b.id, v.ver]);
  const months = useMemo(() => monthsAround(v.alloc), [v.alloc]);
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
  const view = v.alloc.map((a) => {
    const d = drafts[a.id];
    const die = d?.die === undefined || d?.die === null ? a.die : Math.max(0, Math.round(d.die));
    return { a, d, die, month: d?.month || a.month, wafers: die > 0 && a.net > 0 ? Math.ceil(die / a.net - 1e-9) : 0 };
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
  if (!v.alloc.length) return <EmptyState title="No allocation yet" text="Allocation rows appear once at least one CD line maps to a JDP." />;
  let lastLine = -1;
  return (
    <>
      <div className="cdjd-scroll">
        <table className="cdjd-table">
          <thead>
            <tr>
              <th className="n">Line</th><th>CPN</th><th>JDP</th><th>SNP</th><th className="n">Ratio</th><th>CD month</th><th className="n">Converted die</th>
              <th className="n">Die</th><th>Month</th><th className="n">Wafers</th><th className="n">Die change</th><th>Reason</th>
            </tr>
          </thead>
          <tbody>
            {view.map(({ a, d, die, month, wafers }) => {
              const first = a.line !== lastLine;
              lastLine = a.line;
              const dieDirty = d?.die !== undefined && d.die !== null && die !== a.die;
              const monDirty = !!d?.month && d.month !== a.month;
              return (
                <tr key={a.id} className={first ? "cdjd-row--group" : undefined}>
                  <td className="n">{first ? a.line : ""}</td>
                  <td className="id">{first ? a.cpn : ""}</td>
                  <td className="id">{first ? a.jdp : ""}</td>
                  <td className="id">{a.snp}</td>
                  <td className="n">{nfmt(a.pct)}%</td>
                  <td>{a.cdMonth}</td>
                  <td className="n">{nfmt(a.die0)}</td>
                  <td className={`n ${editable ? "cdjd-cell--input" : ""} ${dieDirty ? "cdjd-cell--dirty" : die !== a.die0 ? "cdjd-cell--edited" : ""}`}>
                    {editable ? (
                      <input className="cdjd-in cdjd-in--num" inputMode="numeric" aria-label={`Die, line ${a.line} ${a.snp}`} value={d?.die === undefined || d?.die === null ? String(a.die) : String(d.die)}
                        onChange={(e) => { const t = e.target.value.replace(/[^\d]/g, ""); set(a, { die: t === "" ? 0 : Number(t) }); }} />
                    ) : nfmt(die)}
                  </td>
                  <td className={`${editable ? "cdjd-cell--input" : ""} ${monDirty ? "cdjd-cell--dirty" : month !== a.cdMonth ? "cdjd-cell--edited" : ""}`}>
                    {editable ? (
                      <select className="cdjd-in cdjd-in--month" aria-label={`Month, line ${a.line} ${a.snp}`} value={month} onChange={(e) => set(a, { month: e.target.value })}>
                        {months.map((m) => <option key={m} value={m}>{m}</option>)}
                      </select>
                    ) : month}
                  </td>
                  <td className="n">{nfmt(wafers)}</td>
                  <td className="n"><Delta v={die - a.die0} /></td>
                  <td className={editable ? "cdjd-cell--input" : ""}>
                    {editable ? (
                      <input className="cdjd-in cdjd-in--note" aria-label={`Reason, line ${a.line} ${a.snp}`} value={d?.note ?? a.note} placeholder={die !== a.die0 || month !== a.cdMonth ? "Why?" : ""} onChange={(e) => set(a, { note: e.target.value })} />
                    ) : (
                      <>{a.note}{a.edited && a.editVer ? <span className="cdjd-mute">{a.note ? " · " : ""}edited in v{a.editVer}</span> : null}</>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
          <tfoot>
            <tr>
              <td colSpan={6}>Total, {nfmt(view.length)} rows</td>
              <td className="n">{nfmt(tot.die0)}</td><td className="n">{nfmt(tot.die)}</td><td /><td className="n">{nfmt(tot.w)}</td><td className="n"><Delta v={tot.die - tot.die0} /></td>
              <td className="cdjd-mute">{tot.w !== tot.w0 ? <>wafers <Delta v={tot.w - tot.w0} /> vs converted</> : null}</td>
            </tr>
          </tfoot>
        </table>
      </div>
      {editable && dirty ? (
        <div className="cdjd-savebar">
          <strong>{dirty} unsaved change{dirty > 1 ? "s" : ""}</strong>
          <span className="cdjd-mute">Total becomes {nfmt(tot.die)} die, {nfmt(tot.w)} wafers.</span>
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
  return (
    <div className="cdjd-calc">
      <div>
        <div className="cdjd-formula">Die of a CD line is split to SNPs by the Planning BOM ratio. Each share is rounded down, then the die left over go one by one to the largest remainders, so the total never changes.</div>
        <div className="cdjd-scroll">
          <table className="cdjd-table">
            <thead><tr><th className="n">Line</th><th>CPN</th><th>JDP</th><th className="n">CD die</th><th>SNP</th><th className="n">Ratio</th><th className="n">Ratio × die</th><th className="n">Rounded down</th><th className="n">Remainder</th><th className="n">+1</th><th className="n">Die</th></tr></thead>
            <tbody>
              {v.alloc.map((a, i) => {
                const first = i === 0 || v.alloc[i - 1].line !== a.line;
                const line = b.lines.find((l) => l.line === a.line);
                return (
                  <tr key={a.id} className={first ? "cdjd-row--group" : undefined}>
                    <td className="n">{first ? a.line : ""}</td><td className="id">{first ? a.cpn : ""}</td><td className="id">{first ? a.jdp : ""}</td><td className="n">{first ? nfmt(line?.qty ?? 0) : ""}</td>
                    <td className="id">{a.snp}</td><td className="n">{nfmt(a.pct)}%</td><td className="n">{nfmt(a.raw, 2)}</td><td className="n">{nfmt(a.floor)}</td><td className="n">{nfmt(a.raw - a.floor, 2)}</td>
                    <td className="n">{a.bonus ? "+1" : <span className="cdjd-mute">–</span>}</td><td className="n"><strong>{nfmt(a.die0)}</strong></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>
      <div>
        <div className="cdjd-formula" style={{ borderTop: "1px solid var(--ds-rule)" }}>Wafers = die ÷ (GDPW × AS_Test × SortM), always rounded up. The parameters come from the TM6 of the SNP.</div>
        <div className="cdjd-scroll">
          <table className="cdjd-table">
            <thead><tr><th className="n">Line</th><th>SNP</th><th>TM6</th><th className="n">GDPW</th><th className="n">AS_Test</th><th className="n">SortM</th><th className="n">Net die per wafer</th><th className="n">Die</th><th className="n">Die ÷ net</th><th className="n">Wafers</th></tr></thead>
            <tbody>
              {v.alloc.map((a, i) => (
                <tr key={a.id} className={i === 0 || v.alloc[i - 1].line !== a.line ? "cdjd-row--group" : undefined}>
                  <td className="n">{a.line}</td><td className="id">{a.snp}</td><td className="id">{a.tm6}</td><td className="n">{nfmt(a.gdpw)}</td><td className="n">{nfmt(a.asTest, 2)}</td><td className="n">{nfmt(a.sortM, 2)}</td>
                  <td className="n">{nfmt(a.net, 1)}</td><td className="n">{nfmt(a.die)}</td><td className="n">{a.net ? nfmt(a.die / a.net, 2) : "–"}</td><td className="n"><strong>{nfmt(a.wafers)}</strong></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}

function Versions({ b }: { b: Batch }) {
  const subs = b.versions;
  const [pair, setPair] = useState<[number, number]>(() => (subs.length > 1 ? [subs[subs.length - 2].ver, subs[subs.length - 1].ver] : [subs[0].ver, subs[0].ver]));
  const [onlyChanged, setOnlyChanged] = useState(true);
  const va = subs.find((v) => v.ver === pair[0]) ?? subs[0];
  const vb = subs.find((v) => v.ver === pair[1]) ?? subs[subs.length - 1];
  const diff = useMemo(() => {
    const keys = new Map<string, { line: number; cpn: string; snp: string }>();
    for (const v of [va, vb]) for (const r of v.jd) keys.set(`${r.line}|${r.snp}`, { line: r.line, cpn: r.cpn, snp: r.snp });
    const get = (v: Version, k: string) => v.jd.find((r) => `${r.line}|${r.snp}` === k);
    return [...keys.entries()]
      .map(([k, h]) => { const x = get(va, k); const y = get(vb, k); return { k, ...h, x, y, dDie: (y?.die ?? 0) - (x?.die ?? 0), dWaf: (y?.wafers ?? 0) - (x?.wafers ?? 0), moved: (x?.month ?? "") !== (y?.month ?? "") }; })
      .sort((p, q) => p.line - q.line || p.snp.localeCompare(q.snp));
  }, [va, vb]);
  const rows = onlyChanged ? diff.filter((d) => d.dDie || d.dWaf || d.moved) : diff;
  let prev: Version | null = null;
  return (
    <div>
      <table className="cdjd-table">
        <thead><tr><th>Version</th><th>Status</th><th>Submitted by</th><th className="n">Rows</th><th className="n">Die</th><th className="n">Wafers</th><th className="n">Die vs previous</th><th className="n">Wafers vs previous</th><th className="n">Edited rows</th><th>Snapshot</th><th>Note</th></tr></thead>
        <tbody>
          {subs.map((v) => {
            const p = prev;
            prev = v;
            return (
              <tr key={v.ver}>
                <td><strong>v{v.ver}</strong>{v.isCurrent ? <span className="cdjd-chip cdjd-chip--ok" style={{ marginLeft: 8 }}>JD Current</span> : null}</td>
                <td><span className={`cdjd-chip cdjd-chip--${v.status === "Submitted" ? "line" : v.status === "Draft" ? "action" : "bad"}`}>{v.status}</span></td>
                <td>{v.by || <span className="cdjd-mute">–</span>}</td>
                <td className="n">{nfmt(v.jd.length)}</td><td className="n">{nfmt(v.die)}</td><td className="n">{nfmt(v.wafers)}</td>
                <td className="n">{p ? <Delta v={v.die - p.die} /> : <span className="cdjd-mute">–</span>}</td>
                <td className="n">{p ? <Delta v={v.wafers - p.wafers} /> : <span className="cdjd-mute">–</span>}</td>
                <td className="n">{v.editedRows || <span className="cdjd-mute">0</span>}</td>
                <td>{v.frozen ? `Frozen ${v.frozenAt ?? ""}` : v.status === "Submitted" ? "Not frozen, still calculated" : <span className="cdjd-mute">Draft, calculated live</span>}</td>
                <td>{v.note}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {subs.length > 1 ? (
        <>
          <div className="ds-toolbar" style={{ padding: "14px 20px", borderTop: "1px solid var(--ds-line)" }}>
            <strong>Compare</strong>
            <Select size="small" value={pair[0]} onChange={(x) => setPair([x, pair[1]])} options={subs.map((v) => ({ value: v.ver, label: `v${v.ver} ${v.status}` }))} style={{ width: 140 }} />
            <span className="cdjd-mute">with</span>
            <Select size="small" value={pair[1]} onChange={(x) => setPair([pair[0], x])} options={subs.map((v) => ({ value: v.ver, label: `v${v.ver} ${v.status}` }))} style={{ width: 140 }} />
            <label style={{ fontSize: 13, display: "inline-flex", gap: 6, alignItems: "center" }}><input type="checkbox" checked={onlyChanged} onChange={(e) => setOnlyChanged(e.target.checked)} />Changed rows only</label>
            <span className="ds-toolbar__spacer" />
            <span style={{ fontSize: 13 }}>Net: <Delta v={vb.die - va.die} /> die, <Delta v={vb.wafers - va.wafers} /> wafers</span>
          </div>
          {rows.length ? (
            <table className="cdjd-table">
              <thead><tr><th className="n">Line</th><th>CPN</th><th>SNP</th><th>Month v{va.ver}</th><th>Month v{vb.ver}</th><th className="n">Die v{va.ver}</th><th className="n">Die v{vb.ver}</th><th className="n">Die change</th><th className="n">Wafers v{va.ver}</th><th className="n">Wafers v{vb.ver}</th><th className="n">Wafer change</th></tr></thead>
              <tbody>
                {rows.map((d) => (
                  <tr key={d.k}>
                    <td className="n">{d.line}</td><td className="id">{d.cpn}</td><td className="id">{d.snp}</td>
                    <td>{d.x?.month ?? "–"}</td><td className={d.moved ? "cdjd-cell--edited" : ""}>{d.y?.month ?? "–"}</td>
                    <td className="n">{nfmt(d.x?.die ?? 0)}</td><td className="n">{nfmt(d.y?.die ?? 0)}</td><td className="n"><Delta v={d.dDie} /></td>
                    <td className="n">{nfmt(d.x?.wafers ?? 0)}</td><td className="n">{nfmt(d.y?.wafers ?? 0)}</td><td className="n"><Delta v={d.dWaf} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <div className="cdjd-formula" style={{ border: 0 }}>v{va.ver} and v{vb.ver} are identical.</div>
          )}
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
    <div className="cdjd-banner" role="status">
      <h3>{b.unmapped.length} of {b.lines.length} lines have no JDP</h3>
      <p>Map the CPN, skip those lines, or reject the batch. The other lines are already converted below.</p>
      <div className="cdjd-banner__rows">
        {cpns.map((c) => {
          const ls = b.unmapped.filter((l) => l.cpn === c);
          return (
            <div className="cdjd-banner__row" key={c}>
              <span className="id" style={{ fontFamily: "Consolas, monospace" }}>{c}</span>
              <span className="cdjd-mute">{ls.length} line{ls.length > 1 ? "s" : ""}, {nfmt(ls.reduce((s, l) => s + l.qty, 0))} die</span>
              {model.canEdit ? (
                <>
                  <Select size="small" placeholder="Map to JDP" value={pick[c]} onChange={(x) => setPick({ ...pick, [c]: x })} options={model.jdps.map((j) => ({ value: j, label: j }))} style={{ width: 150 }} />
                  <Button size="small" disabled={!pick[c]} loading={busy === c} onClick={() => void run(c, () => addMapping(c, pick[c]), `${c} mapped to ${pick[c]}`)}>Save mapping</Button>
                </>
              ) : null}
            </div>
          );
        })}
      </div>
      {model.canEdit ? (
        <div className="ds-toolbar">
          <Button type="primary" loading={busy === "skip"} onClick={() => void run("skip", () => setUnmappedAction(b, "Skip"), "Unmapped lines skipped")}>Skip unmapped lines</Button>
          <Button danger loading={busy === "reject"} onClick={() => void run("reject", () => setUnmappedAction(b, "Reject"), "Batch rejected")}>Reject batch</Button>
        </div>
      ) : null}
    </div>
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
      <Link to="/cdjd"><Button>All batches</Button></Link>
      <Button onClick={() => void reload()}>Refresh</Button>
      {model.canEdit && b.unmappedAction !== "Wait" && b.unmapped.length ? <Button onClick={() => void run("reopen", () => setUnmappedAction(b, "Wait"), "Mapping decision reopened")}>Reopen mapping decision</Button> : null}
      {canWork && draft ? (
        <>
          <Button danger loading={busy === "rej"} onClick={() => modal.confirm({ title: `Reject v${draft.ver}?`, content: b.current ? `JD Current stays at v${b.current.ver}.` : "Nothing will be published for this batch.", okText: "Reject version", okButtonProps: { danger: true }, onOk: () => run("rej", () => setVersionStatus(b, draft, "Rejected", who), `v${draft.ver} rejected`) })}>Reject</Button>
          <Button type="primary" onClick={() => { setNote(""); setAsking(true); }}>Submit JD v{draft.ver}</Button>
        </>
      ) : null}
      {model.canEdit && !draft && b.stage !== "mapping" && b.stage !== "receive" && !(b.unmapped.length && b.unmappedAction === "Reject") ? (
        <Button type="primary" loading={busy === "new"} onClick={() => void run("new", async () => { const n = await newVersion(b); setVer(n); }, `v${b.latest.ver + 1} opened as a draft`)}>New JD version</Button>
      ) : null}
    </>
  );
  const prevSubmitted = b.current && draft && b.current.ver !== draft.ver ? b.current : null;
  return (
    <div className="ds-page">
      <PageHeader
        kind="workbook"
        object="CD to JD"
        title={b.id}
        meta={<>{b.customer} · CD version {b.cdVersion} · <StageChip stage={b.stage} /></>}
        actions={actions}
      />
      <Path b={b} />
      {b.stage === "mapping" ? <MappingBanner b={b} model={model} reload={reload} /> : null}
      {b.stage === "rejected" ? (
        <div className="cdjd-banner cdjd-banner--info"><h3>This batch is rejected</h3><p style={{ margin: 0 }}>{b.unmapped.length && b.unmappedAction === "Reject" ? "It was rejected at the mapping step. Reopen the mapping decision to continue." : `v${b.latest.ver} was rejected and no earlier version was submitted. Open a new JD version to continue.`}</p></div>
      ) : null}
      <div className="ds-stack">
        <div className="ds-kpis">
          <div className="ds-kpi"><div className="ds-kpi__label">CD die</div><div className="ds-kpi__value">{nfmt(b.cdDie)}</div><div className="ds-kpi__delta">{b.lines.length} lines{b.unmapped.length ? `, ${b.unmapped.length} unmapped` : ""}</div></div>
          <div className="ds-kpi"><div className="ds-kpi__label">JD die, v{v.ver}</div><div className="ds-kpi__value">{nfmt(v.die)}</div><div className="ds-kpi__delta">{v.alloc.length ? <><Delta v={v.die - v.alloc.reduce((s, a) => s + a.die0, 0)} /> vs converted</> : "–"}</div></div>
          <div className="ds-kpi"><div className="ds-kpi__label">Wafers, v{v.ver}</div><div className="ds-kpi__value">{nfmt(v.wafers)}</div><div className="ds-kpi__delta">{prevSubmitted ? <><Delta v={v.wafers - prevSubmitted.wafers} /> vs v{prevSubmitted.ver} current</> : `${nfmt(v.jd.length)} SNP rows`}</div></div>
          <div className="ds-kpi"><div className="ds-kpi__label">AM edits</div><div className="ds-kpi__value">{nfmt(v.editedRows)}</div><div className="ds-kpi__delta">rows changed by hand</div></div>
          <div className="ds-kpi"><div className="ds-kpi__label">JD Current</div><div className="ds-kpi__value">{b.current ? `v${b.current.ver}` : "–"}</div><div className="ds-kpi__delta">{b.current ? `${nfmt(b.current.wafers)} wafers${b.current.by ? `, by ${b.current.by}` : ""}` : "not submitted yet"}</div></div>
        </div>
        <Card flush>
          <Tabs
            defaultActiveKey="alloc"
            tabBarStyle={{ padding: "0 20px", marginBottom: 0 }}
            tabBarExtraContent={
              <div className="ds-toolbar" style={{ paddingRight: 4 }}>
                <span className="cdjd-mute" style={{ fontSize: 13 }}>JD version</span>
                <div className="cdjd-vtabs" role="group" aria-label="JD version">
                  {b.versions.map((x) => <button key={x.ver} type="button" aria-pressed={x.ver === v.ver} onClick={() => setVer(x.ver)}>v{x.ver} {x.status === "Draft" ? "draft" : x.isCurrent ? "current" : x.status.toLowerCase()}</button>)}
                </div>
              </div>
            }
            items={[
              { key: "alloc", label: "Allocation", children: (
                <>
                  <div className="cdjd-formula">
                    {editable ? `v${v.ver} is a draft: change die or month in place, save, then submit. Edited cells are tinted.` : v.status === "Draft" ? `v${v.ver} is a draft. It can be edited once the mapping decision is made.` : v.frozen ? `v${v.ver} was submitted${v.by ? ` by ${v.by}` : ""} and frozen ${v.frozenAt ?? ""}. Open a new JD version to change it.` : `v${v.ver} is ${v.status.toLowerCase()}.`}
                  </div>
                  <Allocation b={b} v={v} editable={editable} reload={reload} />
                </>
              ) },
              { key: "calc", label: "Calculation", children: <Calculation b={b} v={v} /> },
              { key: "versions", label: `JD versions (${b.versions.length})`, children: <Versions b={b} /> },
              { key: "cd", label: `Customer demand (${b.lines.length})`, children: b.lines.length ? (
                <table className="cdjd-table">
                  <thead><tr><th className="n">Line</th><th>CPN</th><th>Month</th><th className="n">Die</th><th>JDP</th><th>Mapping</th></tr></thead>
                  <tbody>
                    {b.lines.map((l) => (
                      <tr key={l.line}>
                        <td className="n">{l.line}</td><td className="id">{l.cpn}</td><td>{l.month}</td><td className="n">{nfmt(l.qty)}</td><td className="id">{l.jdp ?? "–"}</td>
                        <td>{l.jdp ? <span className="cdjd-chip cdjd-chip--line">Mapped</span> : <span className={`cdjd-chip cdjd-chip--${b.unmappedAction === "Wait" ? "action" : "bad"}`}>{{ Wait: "Unmapped, waiting", Skip: "Unmapped, skipped", Reject: "Unmapped, rejected" }[b.unmappedAction]}</span>}</td>
                      </tr>
                    ))}
                  </tbody>
                  <tfoot><tr><td colSpan={3}>Total</td><td className="n">{nfmt(b.cdDie)}</td><td colSpan={2} /></tr></tfoot>
                </table>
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
          <label>Note for this version<Input value={note} onChange={(e) => setNote(e.target.value)} placeholder="What changed and why" maxLength={200} /></label>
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
