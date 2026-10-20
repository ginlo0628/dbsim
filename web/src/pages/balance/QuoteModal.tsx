/* Quote (CONTRACTS.md §64.1): one node, quantity and requested date →
 * available-to-promise (POST /api/scenario/{sid}/atp: how much of the
 * unconsumed supply can be promised by that date, and by which dates) and
 * capable-to-promise (POST /api/scenario/{sid}/ctp: a throw-away branch takes
 * the order, replans, answers the promise date, the batches when
 * Part.IncrementalRule = On, and the late planned orders behind it). Neither
 * call changes the scenario, so the action is offered on Enterprise Data too.
 * The two calls run side by side and each side reports its own error, so a
 * backend without ATP still answers the CTP half.
 */
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, AutoComplete, Button, DatePicker, Form, InputNumber, Modal, Spin, Tag, Tooltip } from "antd";
import type { ColumnsType } from "antd/es/table";
import dayjs, { type Dayjs } from "dayjs";
import { api, ApiError, errorText, isAbort, type AtpByDate, type AtpOut, type CtpBottleneck, type CtpOut, type CtpSegment } from "../../api";
import { scenarioLabel, useScenario } from "../../app/scenario";
import { Lamp, ListView, fmt } from "../../components";
import "../workbooks/workbooks.css";

interface Props {
  open: boolean;
  sid: string;
  /** node to start with (e.g. from the balance drawer); "" = empty field */
  initialNode?: string;
  onClose: () => void;
}

interface FormValues {
  node: string;
  qty: number;
  date: Dayjs;
}

type Outcome<T> = { kind: "idle" } | { kind: "busy" } | { kind: "ok"; data: T } | { kind: "error"; message: string; status?: number };

const IDLE = { kind: "idle" } as const;

/** "PART@SITE" → part and site; a node without "@" is all part. */
export function splitNode(node: string): { part: string; site: string } {
  const at = node.lastIndexOf("@");
  return at > 0 ? { part: node.slice(0, at), site: node.slice(at + 1) } : { part: node, site: "" };
}

const num = (v: unknown): number | null => {
  if (v === null || v === undefined || v === "") return null;
  const n = typeof v === "number" ? v : Number(v);
  return Number.isFinite(n) ? n : null;
};

/** A source entry of the ATP answer as one line, whatever shape the backend chose. */
function sourceLine(s: unknown): string {
  if (s === null || s === undefined) return "";
  if (typeof s !== "object") return String(s);
  return Object.entries(s as Record<string, unknown>)
    .filter(([, v]) => v !== null && v !== undefined && v !== "")
    .map(([k, v]) => `${k}: ${typeof v === "number" ? fmt(v) : String(v)}`)
    .join(" · ");
}

function Failure({ text }: { text: string }) {
  return <Alert type="warning" showIcon message={text} style={{ marginTop: 4 }} />;
}

export default function QuoteModal({ open, sid, initialNode = "", onClose }: Props) {
  // every string of the modal lives under workbooks:balance.quote.*
  const { t } = useTranslation("workbooks", { keyPrefix: "balance.quote" });
  const { current, state } = useScenario();
  const [form] = Form.useForm<FormValues>();
  const [options, setOptions] = useState<{ value: string }[]>([]);
  const [nodeQ, setNodeQ] = useState("");
  const [atp, setAtp] = useState<Outcome<AtpOut>>(IDLE);
  const [ctp, setCtp] = useState<Outcome<CtpOut>>(IDLE);
  const [asked, setAsked] = useState<{ node: string; qty: number; date: string } | null>(null);
  const acRef = useRef<AbortController | null>(null);
  const busy = atp.kind === "busy" || ctp.kind === "busy";

  // a fresh form per opening: the node handed in, a round quantity, two weeks out
  useEffect(() => {
    if (!open) {
      acRef.current?.abort();
      return;
    }
    const today = state?.today ? dayjs(state.today) : dayjs();
    form.setFieldsValue({ node: initialNode, qty: 100, date: today.add(14, "day") });
    setNodeQ(initialNode);
    setAtp(IDLE);
    setCtp(IDLE);
    setAsked(null);
  }, [open, initialNode, form, state?.today]);

  // node picker: parts whose node id contains the typed text (debounced)
  useEffect(() => {
    if (!open) return;
    const ac = new AbortController();
    const tm = setTimeout(() => {
      api
        .parts(sid, nodeQ.trim(), 20, ac.signal)
        .then((list) => setOptions(list.map((p) => ({ value: p.id }))))
        .catch(() => {
          /* the field still accepts a typed node */
        });
    }, 250);
    return () => {
      clearTimeout(tm);
      ac.abort();
    };
  }, [open, sid, nodeQ]);

  const run = async () => {
    const v = await form.validateFields();
    const node = v.node.trim();
    const qty = v.qty;
    const date = v.date.format("YYYY-MM-DD");
    const { part, site } = splitNode(node);
    acRef.current?.abort();
    const ac = new AbortController();
    acRef.current = ac;
    setAsked({ node, qty, date });
    setAtp({ kind: "busy" });
    setCtp({ kind: "busy" });
    const fail = (e: unknown): Outcome<never> | null =>
      isAbort(e) ? null : { kind: "error", message: errorText(e), status: e instanceof ApiError ? e.status : undefined };
    void api
      .atp(sid, { node, qty, date }, ac.signal)
      .then((d) => setAtp({ kind: "ok", data: d }))
      .catch((e: unknown) => {
        const f = fail(e);
        if (f) setAtp(f);
      });
    void api
      .ctp(sid, { node, part, site, qty, date, due_date: date }, ac.signal)
      .then((d) => setCtp({ kind: "ok", data: d }))
      .catch((e: unknown) => {
        const f = fail(e);
        if (f) setCtp(f);
      });
  };

  const close = () => {
    acRef.current?.abort();
    onClose();
  };

  const dateCols: ColumnsType<AtpByDate | CtpSegment> = [
    { title: t("atp.date"), dataIndex: "date", width: 130 },
    { title: t("atp.qty"), dataIndex: "qty", align: "right", render: (v: unknown) => fmt(num(v)) },
  ];
  const bottleneckCols: ColumnsType<CtpBottleneck> = [
    { title: t("ctp.node"), dataIndex: "node", ellipsis: true },
    { title: t("ctp.qty"), dataIndex: "qty", width: 90, align: "right", render: (v: unknown) => fmt(num(v)) },
    { title: t("ctp.late"), dataIndex: "late_days", width: 90, render: (v: unknown) => <Lamp days={num(v) ?? 0} /> },
  ];

  let atpBody = null;
  if (atp.kind === "busy") atpBody = <Spin size="small" />;
  else if (atp.kind === "error") atpBody = <Failure text={t("atp.unavailable", { error: atp.message })} />;
  else if (atp.kind === "ok" && asked) {
    const d = atp.data;
    const available = num(d.available) ?? 0;
    const byDate = Array.isArray(d.by_date) ? d.by_date.filter((x) => x && typeof x === "object") : [];
    const sources = Array.isArray(d.source) ? d.source.map(sourceLine).filter(Boolean) : [];
    const gap = asked.qty - available;
    atpBody = (
      <>
        <div className="ds-quote__big">{fmt(available)}</div>
        <div className="ds-quote__sub">
          {t("atp.available", { date: asked.date })}
          {" · "}
          {gap <= 0 ? <Tag color="green">{t("atp.covers")}</Tag> : <Tag color="red">{t("atp.shortBy", { qty: fmt(gap) })}</Tag>}
        </div>
        {byDate.length ? (
          <>
            <div className="ds-quote__section">{t("atp.byDate")}</div>
            <ListView<AtpByDate>
              className="ds-listview ds-quote__table"
              size="small"
              rowKey={(r, i) => `${r.date}#${i ?? 0}`}
              dataSource={byDate}
              columns={dateCols as ColumnsType<AtpByDate>}
              pagination={byDate.length > 8 ? { pageSize: 8, size: "small", showSizeChanger: false } : false}
            />
          </>
        ) : available <= 0 ? (
          <div className="ds-quote__sub">{t("atp.none")}</div>
        ) : null}
        {sources.length ? (
          <>
            <div className="ds-quote__section">{t("atp.source")}</div>
            <ul className="ds-quote__src">
              {sources.slice(0, 8).map((s, i) => (
                <li key={i}>{s}</li>
              ))}
            </ul>
          </>
        ) : null}
      </>
    );
  }

  let ctpBody = null;
  if (ctp.kind === "busy") ctpBody = <Spin size="small" />;
  else if (ctp.kind === "error") ctpBody = <Failure text={t("ctp.unavailable", { error: ctp.message })} />;
  else if (ctp.kind === "ok" && asked) {
    const d = ctp.data;
    const late = num(d.late_days) ?? 0;
    const segments = Array.isArray(d.segments) ? d.segments.filter((x) => x && typeof x === "object") : [];
    const bottlenecks = Array.isArray(d.bottlenecks) ? d.bottlenecks.filter((x) => x && typeof x === "object") : [];
    const reqLate = num(d.request_late_days);
    const recomputed = num(d.nodes_recomputed);
    ctpBody = (
      <>
        <div className="ds-quote__big">{d.promise_date || "–"}</div>
        <div className="ds-quote__sub">
          {t("ctp.asked", { qty: fmt(num(d.qty) ?? asked.qty), date: d.due_date || asked.date })}
          {" · "}
          {late > 0 ? <Tag color="red">{t("ctp.lateDays", { days: fmt(late) })}</Tag> : <Tag color="green">{t("ctp.onTime")}</Tag>}
          {reqLate !== null ? (
            <span>
              {" · "}
              {t("ctp.requestLate")}: <b>{fmt(reqLate)}</b>
            </span>
          ) : null}
        </div>
        {segments.length ? (
          <>
            <Tooltip title={t("ctp.segmentsHint")}>
              <div className="ds-quote__section">{t("ctp.segments")}</div>
            </Tooltip>
            <ListView<CtpSegment>
              className="ds-listview ds-quote__table"
              size="small"
              rowKey={(r, i) => `${r.date}#${i ?? 0}`}
              dataSource={segments}
              columns={dateCols as ColumnsType<CtpSegment>}
              pagination={false}
            />
          </>
        ) : null}
        <div className="ds-quote__section">{t("ctp.bottlenecks")}</div>
        {bottlenecks.length ? (
          <ListView<CtpBottleneck>
            className="ds-listview ds-quote__table"
            size="small"
            rowKey={(r, i) => `${r.node}#${i ?? 0}`}
            dataSource={bottlenecks}
            columns={bottleneckCols}
            pagination={false}
          />
        ) : (
          <div className="ds-quote__sub">{t("ctp.noBottlenecks")}</div>
        )}
        {recomputed !== null ? <div className="ds-quote__foot">{t("ctp.recomputed", { count: fmt(recomputed), ms: fmt(num(d.ms) ?? 0) })}</div> : null}
      </>
    );
  }

  return (
    <Modal
      title={t("title")}
      open={open}
      onCancel={close}
      width={760}
      destroyOnClose
      footer={
        <>
          <Button onClick={close}>{t("close")}</Button>
          <Button type="primary" onClick={() => void run()} loading={busy}>
            {busy ? t("running") : t("run")}
          </Button>
        </>
      }
    >
      <p className="text2" style={{ marginTop: 0 }}>
        {t("intro")} <span className="muted">{t("scenario", { scenario: scenarioLabel(current, sid) })}</span>
      </p>
      <Form form={form} layout="inline" onFinish={() => void run()} style={{ rowGap: 8 }}>
        <Form.Item name="node" label={t("node")} rules={[{ required: true, whitespace: true, message: t("nodeRequired") }]} style={{ flex: 1, minWidth: 240 }}>
          <AutoComplete options={options} onSearch={setNodeQ} placeholder={t("nodePlaceholder")} allowClear autoFocus />
        </Form.Item>
        <Form.Item name="qty" label={t("qty")} rules={[{ required: true, type: "number", min: 1e-9, message: t("qtyRequired") }]}>
          <InputNumber min={0} precision={0} style={{ width: 110 }} />
        </Form.Item>
        <Form.Item name="date" label={t("date")} rules={[{ required: true, message: t("dateRequired") }]}>
          <DatePicker allowClear={false} style={{ width: 140 }} />
        </Form.Item>
      </Form>
      {asked ? (
        <div className="ds-quote">
          <section className="ds-quote__card">
            <div className="ds-quote__title">{t("atp.title")}</div>
            {atpBody}
          </section>
          <section className="ds-quote__card">
            <div className="ds-quote__title">{t("ctp.title")}</div>
            {ctpBody}
          </section>
        </div>
      ) : null}
    </Modal>
  );
}
