/* Right-hand what-if drawer: pick a row in the grid, see the parameters the
 * engine actually reads for that node, change one, and watch how many nodes
 * the incremental planner had to touch (§5 of the contract is the whole
 * reason this number is interesting).
 *
 * Row keys are resolved through the data browser (§24): the lowest-Priority
 * PartSource row whose PartName@Site matches, every OnHand row of the node,
 * and the Part row whose id is the node itself.
 */
import { useCallback, useEffect, useState } from "react";
import { Alert, Button, Drawer, InputNumber, Spin, Tag, Typography } from "antd";
import { api, ApiError, asNumber, tableRecords, type ChangeOut, type PivotRow } from "../api";

const nf = new Intl.NumberFormat("zh-TW", { maximumFractionDigits: 4 });
const fmt = (v: number | null | undefined) => (v === null || v === undefined ? "—" : nf.format(v));

interface SourceParams {
  key: string;
  priority: number | null;
  type: string;
  fixedLeadTime: number | null;
  yield: number | null;
  candidates: number;
}

interface OnHandParam {
  key: string;
  type: string;
  location: string;
  quantity: number | null;
}

interface Loaded {
  source: SourceParams | null;
  onhand: OnHandParam[];
  partKey: string | null;
  safetyStock: number | null;
  truncated: boolean;
}

async function loadParams(sid: string, row: PivotRow, signal: AbortSignal): Promise<Loaded> {
  // `q` is a substring match across every column, so "TM32-00001" also hits
  // "TM32-00001-SORT": filter on the exact PartName + Site before choosing.
  const [ps, oh, pt] = await Promise.all([
    api.table("PartSource", { sid, q: row.part, limit: 500 }, signal),
    api.table("OnHand", { sid, q: row.part, limit: 500 }, signal),
    api.table("Part", { sid, q: row.node, limit: 50 }, signal),
  ]);

  const sources = tableRecords(ps)
    .filter((r) => r.PartName === row.part && r.Site === row.site)
    .sort((a, b) => (asNumber(a.Priority) ?? Infinity) - (asNumber(b.Priority) ?? Infinity));
  const s = sources[0];
  const source: SourceParams | null = s
    ? {
        key: String(s.id),
        priority: asNumber(s.Priority),
        type: String(s.Type ?? ""),
        fixedLeadTime: asNumber(s.FixedLeadTime),
        yield: asNumber(s.Yield),
        candidates: sources.length,
      }
    : null;

  const onhand: OnHandParam[] = tableRecords(oh)
    .filter((r) => r.PartName === row.part && r.Site === row.site)
    .map((r) => ({
      key: String(r.id),
      type: String(r.Type ?? ""),
      location: String(r.Location ?? ""),
      quantity: asNumber(r.Quantity),
    }));

  const part = tableRecords(pt).find((r) => r.id === row.node);

  return {
    source,
    onhand,
    partKey: part ? String(part.id) : null,
    safetyStock: part ? asNumber(part.SafetyStock) : null,
    truncated: ps.total > ps.rows.length || oh.total > oh.rows.length,
  };
}

// ---------------------------------------------------------- param editor

interface ParamEditorProps {
  label: string;
  sub?: string;
  current: number | null;
  step?: number;
  min?: number;
  max?: number;
  disabled?: boolean;
  onApply: (value: number) => Promise<void>;
}

function ParamEditor({ label, sub, current, step, min, max, disabled, onApply }: ParamEditorProps) {
  const [v, setV] = useState<number | null>(current);
  const [busy, setBusy] = useState(false);
  useEffect(() => setV(current), [current]);
  const changed = v !== null && v !== current;

  const apply = async () => {
    if (v === null || !changed || disabled) return;
    setBusy(true);
    try {
      await onApply(v);
    } catch {
      /* the panel shows the error; keep the typed value so it can be retried */
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="param">
      <div className="lbl">
        {label}
        {sub ? <small>{sub}</small> : null}
      </div>
      <div className="cur">目前 {fmt(current)}</div>
      <div className="ctl">
        <InputNumber
          size="small"
          value={v}
          onChange={(n) => setV(typeof n === "number" ? n : null)}
          step={step}
          min={min}
          max={max}
          disabled={disabled || busy}
          onPressEnter={() => void apply()}
          controls
        />
        <Button size="small" type="primary" disabled={disabled || !changed} loading={busy} onClick={() => void apply()}>
          套用
        </Button>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- panel

interface LogEntry {
  at: string;
  table: string;
  key: string;
  col: string;
  before: unknown;
  after: unknown;
  recomputed: number;
  ms: number;
}

interface Props {
  open: boolean;
  onClose: () => void;
  sid: string;
  scenarioName: string;
  row: PivotRow | null;
  onApplied: (r: ChangeOut) => void;
  onBranch: () => void;
}

export function WhatIfPanel({ open, onClose, sid, scenarioName, row, onApplied, onBranch }: Props) {
  const isBase = sid === "s0";
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [result, setResult] = useState<ChangeOut | null>(null);
  const [log, setLog] = useState<LogEntry[]>([]);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    if (!open || !row) return;
    const ac = new AbortController();
    setLoading(true);
    setErr(null);
    loadParams(sid, row, ac.signal)
      .then(setLoaded)
      .catch((e: unknown) => {
        if (e instanceof DOMException && e.name === "AbortError") return;
        setLoaded(null);
        setErr(e instanceof ApiError ? `${e.message}（HTTP ${e.status}）` : String(e));
      })
      .finally(() => {
        if (!ac.signal.aborted) setLoading(false);
      });
    return () => ac.abort();
  }, [open, row, sid, reload]);

  // A new node or scenario means the last result no longer describes what is on screen.
  useEffect(() => setResult(null), [row?.node, sid]);

  const change = useCallback(
    async (table: string, key: string, col: string, value: number) => {
      setErr(null);
      try {
        const r = await api.change(sid, { table, key, col, value });
        setResult(r);
        setLog((l) =>
          [
            {
              at: new Date().toLocaleTimeString("zh-TW", { hour12: false }),
              table, key, col, before: r.before, after: r.after,
              recomputed: r.recomputed, ms: r.ms,
            },
            ...l,
          ].slice(0, 40),
        );
        onApplied(r);
        setReload((n) => n + 1);
      } catch (e) {
        setErr(e instanceof ApiError ? `${e.message}（HTTP ${e.status}）` : String(e));
        throw e;
      }
    },
    [sid, onApplied],
  );

  const disabled = isBase || loading;
  const onhandSum = loaded?.onhand.reduce((s, o) => s + (o.quantity ?? 0), 0) ?? 0;

  return (
    <Drawer
      title="What-If 模擬"
      placement="right"
      width={420}
      open={open}
      onClose={onClose}
      mask={false}
      styles={{ body: { paddingTop: 12 } }}
    >
      {!row ? (
        <Typography.Text type="secondary">在規劃表點選一列，這裡會列出可調整的參數。</Typography.Text>
      ) : (
        <>
          <div className="wi-node">
            <div className="id">{row.node}</div>
            <div className="meta">
              <span>
                類型 <b>{row.type}</b>
              </span>
              <span>
                家族 <b>{row.family}</b>
              </span>
              <span>
                在手 <b>{fmt(row.onhand)}</b> {row.uom}
              </span>
              <span>
                遲交 <b>{row.late_days}</b> 天
              </span>
              <span>
                計畫單 <b>{row.planned_orders}</b>
              </span>
              <span>
                情境 <b>{sid}</b> {scenarioName}
              </span>
            </div>
          </div>

          {isBase ? (
            <Alert
              type="warning"
              showIcon
              message="基準情境（s0）是 Enterprise Data，不能直接改——請先開分支再模擬。"
              action={
                <Button size="small" type="primary" onClick={onBranch}>
                  開分支
                </Button>
              }
            />
          ) : null}

          {result ? (
            <div className="wi-result" role="status">
              <div className="big">
                重算 {nf.format(result.recomputed)} / 總節點 {nf.format(result.total_nodes)} 個 ·{" "}
                <span className="ms">{result.ms.toFixed(1)} ms</span>
              </div>
              <div className="small">
                {result.table}.{result.col}［{result.key}］：{String(result.before)} → {String(result.after)}
                {result.dirty.length ? (
                  <>
                    　髒節點 {result.dirty.slice(0, 5).join("、")}
                    {result.dirty.length > 5 ? ` …（${result.dirty.length}+）` : ""}
                  </>
                ) : null}
              </div>
            </div>
          ) : null}

          {err ? <Alert type="error" showIcon message={err} closable onClose={() => setErr(null)} style={{ margin: "8px 0" }} /> : null}

          <Spin spinning={loading}>
            <section className="wi-section">
              <h4>
                供應來源 PartSource
                {loaded?.source ? (
                  <>
                    {" "}
                    · <Tag>{loaded.source.key}</Tag>
                    Priority {fmt(loaded.source.priority)} · {loaded.source.type}
                    {loaded.source.candidates > 1 ? `（${loaded.source.candidates} 條來源，取最低優先序）` : ""}
                  </>
                ) : null}
              </h4>
              {loaded?.source ? (
                <>
                  <ParamEditor
                    label="FixedLeadTime"
                    sub="固定前置時間（日曆日）；release_date = receipt_date − 此值"
                    current={loaded.source.fixedLeadTime}
                    step={1}
                    min={0}
                    disabled={disabled}
                    onApply={(v) => change("PartSource", loaded.source!.key, "FixedLeadTime", v)}
                  />
                  <ParamEditor
                    label="Yield"
                    sub="良率 0–1；子件需求 = qty ÷ yield × QuantityPer × (1+Scrap)"
                    current={loaded.source.yield}
                    step={0.01}
                    min={0.0001}
                    max={1}
                    disabled={disabled}
                    onApply={(v) => change("PartSource", loaded.source!.key, "Yield", v)}
                  />
                </>
              ) : loaded ? (
                <div className="hint">此節點沒有 PartSource 列；引擎視為前置 0、良率 1、無批量限制。</div>
              ) : null}
            </section>

            <section className="wi-section">
              <h4>料號 Part{loaded?.partKey ? <> · <Tag>{loaded.partKey}</Tag></> : null}</h4>
              {loaded?.partKey ? (
                <ParamEditor
                  label="SafetyStock"
                  sub="安全庫存：結存低於此水位就開計畫單補到此水位"
                  current={loaded.safetyStock}
                  step={10}
                  min={0}
                  disabled={disabled}
                  onApply={(v) => change("Part", loaded.partKey!, "SafetyStock", v)}
                />
              ) : loaded ? (
                <div className="hint">在 Part 表找不到 id = {row.node}。</div>
              ) : null}
            </section>

            <section className="wi-section">
              <h4>
                現有庫存 OnHand
                {loaded ? ` · ${loaded.onhand.length} 列，合計 ${fmt(onhandSum)}` : ""}
              </h4>
              {loaded?.onhand.map((o) => (
                <ParamEditor
                  key={o.key}
                  label={`Quantity · ${o.key}`}
                  sub={`${o.type || "—"} / ${o.location || "—"}；節點期初庫存 = 所有列的總和`}
                  current={o.quantity}
                  step={10}
                  min={0}
                  disabled={disabled}
                  onApply={(v) => change("OnHand", o.key, "Quantity", v)}
                />
              ))}
              {loaded && loaded.onhand.length === 0 ? <div className="hint">此節點沒有 OnHand 列，期初庫存為 0。</div> : null}
              {loaded?.truncated ? (
                <div className="hint">注意：資料瀏覽回傳被截斷（超過 500 列），參數可能不完整。</div>
              ) : null}
            </section>
          </Spin>

          {log.length ? (
            <section className="wi-section">
              <h4>本次工作階段的改動</h4>
              <ul className="wi-log">
                {log.map((e, i) => (
                  <li key={i}>
                    <span className="t">{e.at}</span>
                    <b>{e.table}.{e.col}</b> {String(e.before)} → {String(e.after)} · 重算 {e.recomputed} · {e.ms.toFixed(1)} ms
                  </li>
                ))}
              </ul>
            </section>
          ) : null}
        </>
      )}
    </Drawer>
  );
}
