/* Maintenance grid over one user table (worksheet kind "datagrid",
 * CONTRACTS.md §77.6). Rows come from /api/ut/{table}/query a page at a time
 * (page size = the sheet's limit), sorted by the server. Edits never hit the
 * API by themselves: changed cells and new rows are pending (tinted) until
 * "Save" sends them as ONE batch — `update` ops carry the loaded value as
 * `old` (optimistic check), new rows go as `insert`. The batch is all or
 * nothing; when it fails the pending edits stay and the cells the errors
 * point at (op index + column) turn red with the message as tooltip.
 *
 * Toolbar: add row, delete checked rows (a delete batch after a confirm),
 * paste a block from Excel (Ctrl+V on a focused cell: TSV rows × cells,
 * across the visible editable columns; rows past the page become new rows),
 * bulk edit (set / add / multiply / clear over the filtered or checked rows,
 * previewed first), xlsx download, xlsx / csv upload (previewed first) and
 * the batch history with undo. A read-only sheet, a user whose role is not
 * in the table's edit_roles, and a dashboard tile (compact) get none of the
 * editing affordances.
 */
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { AgGridReact, type CustomInnerHeaderProps, type CustomNoRowsOverlayProps } from "ag-grid-react";
import type {
  CellClassParams,
  CellEditorSelectorResult,
  CellValueChangedEvent,
  ColDef,
  ICellEditorParams,
  ITooltipParams,
  SelectionChangedEvent,
  SortChangedEvent,
  ValueFormatterParams,
} from "ag-grid-community";
import { Alert, App as AntApp, Button, Input, InputNumber, Modal, Segmented, Select, Table, Tooltip } from "antd";
import type { ColumnsType } from "antd/es/table";
import {
  DeleteOutlined,
  DownloadOutlined,
  HistoryOutlined,
  KeyOutlined,
  MinusCircleOutlined,
  PlusOutlined,
  SearchOutlined,
  SettingOutlined,
  SnippetsOutlined,
  ThunderboltOutlined,
  UploadOutlined,
} from "@ant-design/icons";
import {
  api,
  errorText,
  isAbort,
  type UtBatchError,
  type UtBatchOut,
  type UtBulkOp,
  type UtBulkSpec,
  type UtColumn,
  type UtImportOut,
  type UtOp,
  type UtQueryOut,
  type UtRow,
  type UtTable,
  type UtWhere,
  type Worksheet,
} from "../../api";
import { agTheme } from "../../app/theme";
import { EmptyState, fmt, StatusBadge } from "../../components";
import { downloadFile, stamp } from "../admin/tabs/common";
import { BatchHistoryDrawer } from "./UtHistory";
import { fmtTs, isSystemCol, normalizeInput, parseTsv, sameValue, typeFormatHint, utColLabel, utTableLabel, utTypeLabel } from "./userTables";
import { numberFormat, tw } from "./useWorkbooks";
import "./workbooks.css";

// ------------------------------------------------------------- model

/** a grid row: the server row (or a new one) with its pending values laid over; __rk = "r<_id>" | "n<seq>" */
type GRow = Record<string, unknown> & { __rk: string; _id: number | null };

/** pending changes of one row: `set` = new values, `old` = what was loaded (existing rows only) */
interface PendingRow {
  id: number | null;
  set: Record<string, unknown>;
  old: Record<string, unknown>;
  /** creation order of a new row */
  seq: number;
  /** a new row made by a paste past the page: shown below the page instead of on top */
  bottom?: boolean;
}
type Pending = Record<string, PendingRow>;
/** row key → column (or "*" for the whole row) → message */
type CellErrors = Record<string, Record<string, string>>;

const DEFAULT_LIMIT = 500; // §77.6 limit 1..5000, default 500
const noopComparator = () => 0; // the endpoint sorts
const rkOf = (id: number) => `r${id}`;

/** Copy-on-write: put one value into the pending map. Unchanged values of existing rows drop out. */
function putCell(p: Pending, rk: string, col: string, v: unknown, server: UtRow | undefined, seq: () => number, bottom = false): void {
  const cur: PendingRow = p[rk] ? { ...p[rk], set: { ...p[rk].set }, old: { ...p[rk].old } } : { id: server ? server._id : null, set: {}, old: {}, seq: seq(), bottom };
  if (cur.id !== null) {
    const sv = server ? server[col] : cur.old[col];
    if (sameValue(sv, v)) {
      delete cur.set[col];
      delete cur.old[col];
    } else {
      cur.set[col] = v;
      if (!(col in cur.old)) cur.old[col] = sv ?? null;
    }
    if (!Object.keys(cur.set).length) {
      delete p[rk];
      return;
    }
  } else if (v === null || v === undefined) delete cur.set[col];
  else cur.set[col] = v;
  p[rk] = cur;
}

// ------------------------------------------------------------- grid bits

type Status = { kind: "ok" } | { kind: "empty" } | { kind: "error"; message: string };

interface OverlayParams {
  status: Status;
  onRetry: () => void;
}

function Overlay(p: CustomNoRowsOverlayProps<GRow> & OverlayParams) {
  const { t } = useTranslation("workbooks");
  if (p.status.kind === "error") {
    return (
      <div className="ds-sheet__overlay">
        <h4>{t("dg.loadFailed")}</h4>
        <p>{p.status.message}</p>
        <Button size="small" onClick={p.onRetry}>
          {t("dg.retry")}
        </Button>
      </div>
    );
  }
  if (p.status.kind === "empty") {
    return (
      <div className="ds-sheet__overlay">
        <h4>{t("dg.emptyTitle")}</h4>
        <p>{t("dg.emptyText")}</p>
      </div>
    );
  }
  return null;
}

/** header text with a key glyph: the column is (part of) the business key */
function KeyHead(p: CustomInnerHeaderProps<GRow>) {
  return (
    <span className="ds-head-mark">
      <KeyOutlined aria-hidden className="ds-head-mark__icon" />
      {p.displayName}
    </span>
  );
}

const numText = (v: unknown): string => {
  if (v === null || v === undefined || v === "") return "";
  if (typeof v === "number") return numberFormat(6).format(v);
  return String(v);
};

/** what a header tooltip says about a column: type and format, required, range, pick list, description */
function columnTip(c: UtColumn, isKey: boolean): string {
  const t = tw;
  const parts: string[] = [`${c.name} · ${utTypeLabel(c.type)}`];
  const f = typeFormatHint(c.type);
  if (f) parts.push(f);
  if (isKey) parts.push(t("dg.tip.key"));
  else if (c.required) parts.push(t("dg.tip.required"));
  if (c.min !== undefined && c.min !== null) parts.push(t("dg.tip.min", { v: c.min }));
  if (c.max !== undefined && c.max !== null) parts.push(t("dg.tip.max", { v: c.max }));
  if (c.choices?.length) parts.push(t("dg.tip.choices", { list: c.choices.slice(0, 12).join(", ") }));
  if (c.lookup) parts.push(t("dg.tip.lookup", { table: c.lookup.table, column: c.lookup.column }));
  if (c.description) parts.push(c.description);
  return parts.join(" · ");
}

// ------------------------------------------------------------- bulk edit

interface BulkRow {
  col: string;
  op: UtBulkOp;
  value: unknown;
  round: number | null;
}

interface BulkProps {
  open: boolean;
  meta: UtTable;
  columns: UtColumn[];
  q: string;
  where: UtWhere[];
  /** the checked rows (existing ones) */
  checkedIds: number[];
  total: number;
  onClose: () => void;
  onDone: () => void;
}

/** §77.3 bulk: one change per column over the filtered or checked rows; Preview = dry run, Apply writes. */
function BulkDialog({ open, meta, columns, q, where, checkedIds, total, onClose, onDone }: BulkProps) {
  const { t } = useTranslation("workbooks");
  const { message } = AntApp.useApp();
  const [target, setTarget] = useState<"filter" | "checked">("filter");
  const [rows, setRows] = useState<BulkRow[]>([]);
  const [note, setNote] = useState("");
  const [res, setRes] = useState<(UtBatchOut & { matched?: number }) | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!open) return;
    setTarget(checkedIds.length ? "checked" : "filter");
    setRows([{ col: "", op: "set", value: null, round: null }]);
    setNote("");
    setRes(null);
  }, [open]); // eslint-disable-line react-hooks/exhaustive-deps -- reset only when the dialog opens

  const byName = useMemo(() => new Map(columns.map((c) => [c.name, c])), [columns]);
  const patchRow = (i: number, p: Partial<BulkRow>) => {
    setRes(null);
    setRows((rs) => rs.map((r, k) => (k === i ? { ...r, ...p } : r)));
  };

  const spec = useMemo(() => {
    const out: Record<string, UtBulkSpec> = {};
    rows.forEach((r) => {
      if (!r.col) return;
      const c = byName.get(r.col);
      if (r.op === "clear") out[r.col] = { op: "clear" };
      else if (r.op === "set") out[r.col] = { op: "set", value: normalizeInput(c, r.value) };
      else out[r.col] = { op: r.op, value: r.value, ...(r.round !== null ? { round: r.round } : {}) };
    });
    return out;
  }, [rows, byName]);
  const incomplete = rows.some((r) => r.col && (r.op === "add" || r.op === "mul") && (r.value === null || r.value === undefined || r.value === ""));
  const ready = Object.keys(spec).length > 0 && !incomplete && (target === "filter" || checkedIds.length > 0);

  const run = async (dry: boolean) => {
    setBusy(true);
    try {
      const body = target === "checked" ? { set: spec, ids: checkedIds, note } : { set: spec, q, where, note };
      const out = await api.utBulk(meta.name, body, dry);
      if (dry || !out.ok) setRes(out);
      else {
        message.success(t("dg.bulk.applied", { updated: fmt(out.updated), unchanged: fmt(out.unchanged) }));
        onDone();
        onClose();
      }
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  const valueInput = (r: BulkRow, i: number) => {
    const c = byName.get(r.col);
    if (r.op === "clear") return <span className="muted ds-bulk__value">{t("dg.bulk.clearHint")}</span>;
    if (r.op === "add" || r.op === "mul" || c?.type === "int" || c?.type === "number") {
      return (
        <InputNumber
          className="ds-bulk__value"
          value={typeof r.value === "number" ? r.value : null}
          onChange={(v) => patchRow(i, { value: v })}
          placeholder={r.op === "mul" ? t("dg.bulk.factorPlaceholder") : t("dg.bulk.valuePlaceholder")}
        />
      );
    }
    if (c?.type === "bool") {
      return (
        <Select
          className="ds-bulk__value"
          allowClear
          value={typeof r.value === "boolean" ? String(r.value) : undefined}
          onChange={(v) => patchRow(i, { value: v === undefined ? null : v === "true" })}
          options={[
            { value: "true", label: t("dg.yes") },
            { value: "false", label: t("dg.no") },
          ]}
        />
      );
    }
    if (c?.choices?.length) {
      return (
        <Select
          className="ds-bulk__value"
          allowClear
          showSearch
          value={r.value === null || r.value === undefined ? undefined : String(r.value)}
          onChange={(v) => patchRow(i, { value: v ?? null })}
          options={c.choices.map((x) => ({ value: String(x), label: String(x) }))}
        />
      );
    }
    return (
      <Input
        className="ds-bulk__value"
        value={r.value === null || r.value === undefined ? "" : String(r.value)}
        onChange={(e) => patchRow(i, { value: e.target.value })}
        placeholder={typeFormatHint(c?.type ?? "text") || t("dg.bulk.valuePlaceholder")}
      />
    );
  };

  return (
    <Modal
      title={t("dg.bulk.title", { table: utTableLabel(meta) })}
      open={open}
      onCancel={onClose}
      width={720}
      destroyOnClose
      footer={
        <div className="ds-drawer-foot">
          <span className="ds-toolbar__spacer" />
          <Button onClick={onClose} disabled={busy}>
            {t("ut.cancel")}
          </Button>
          <Button onClick={() => run(true)} loading={busy} disabled={!ready}>
            {t("ut.preview")}
          </Button>
          <Button type="primary" onClick={() => run(false)} loading={busy} disabled={!ready || !res || !res.ok}>
            {t("ut.apply")}
          </Button>
        </div>
      }
    >
      <div className="ds-bulk">
        <div className="ds-join__label">{t("dg.bulk.target")}</div>
        <Segmented
          value={target}
          onChange={(v) => {
            setRes(null);
            setTarget(v as "filter" | "checked");
          }}
          options={[
            { value: "filter", label: q || where.length ? t("dg.bulk.targetFilter", { count: fmt(total) }) : t("dg.bulk.targetAll", { count: fmt(total) }) },
            { value: "checked", label: t("dg.bulk.targetChecked", { count: fmt(checkedIds.length) }), disabled: !checkedIds.length },
          ]}
        />
        <div className="ds-join__label">{t("dg.bulk.changes")}</div>
        {rows.map((r, i) => {
          const c = byName.get(r.col);
          const numeric = c?.type === "int" || c?.type === "number";
          return (
            <div className="ds-where-row" key={i}>
              <Select
                showSearch
                optionFilterProp="label"
                placeholder={t("dg.bulk.column")}
                value={r.col || undefined}
                onChange={(v) => {
                  const nc = byName.get(v);
                  const keepOp = nc && (nc.type === "int" || nc.type === "number") ? r.op : r.op === "add" || r.op === "mul" ? "set" : r.op;
                  patchRow(i, { col: v, op: keepOp, value: null });
                }}
                options={columns.filter((x) => !rows.some((o, k) => k !== i && o.col === x.name)).map((x) => ({ value: x.name, label: utColLabel(x) }))}
                style={{ width: 200 }}
                popupMatchSelectWidth={false}
              />
              <Select
                value={r.op}
                onChange={(v: UtBulkOp) => patchRow(i, { op: v, value: v === "clear" ? null : r.value })}
                options={(["set", "add", "mul", "clear"] as UtBulkOp[]).map((o) => ({ value: o, label: t(`dg.bulk.ops.${o}`), disabled: (o === "add" || o === "mul") && !numeric }))}
                style={{ width: 130 }}
              />
              {valueInput(r, i)}
              {r.op === "add" || r.op === "mul" ? (
                <Tooltip title={t("dg.bulk.roundTip")}>
                  <InputNumber min={0} max={9} value={r.round} onChange={(v) => patchRow(i, { round: v })} placeholder={t("dg.bulk.round")} style={{ width: 90 }} />
                </Tooltip>
              ) : null}
              <Button
                type="text"
                size="small"
                icon={<MinusCircleOutlined />}
                aria-label={t("dg.bulk.remove")}
                disabled={rows.length <= 1}
                onClick={() => {
                  setRes(null);
                  setRows((rs) => rs.filter((_, k) => k !== i));
                }}
              />
            </div>
          );
        })}
        <Button size="small" icon={<PlusOutlined />} onClick={() => setRows((rs) => [...rs, { col: "", op: "set", value: null, round: null }])} disabled={rows.length >= columns.length}>
          {t("dg.bulk.add")}
        </Button>
        <div className="ds-join__label">{t("ut.note")}</div>
        <Input value={note} onChange={(e) => setNote(e.target.value)} placeholder={t("ut.notePlaceholder")} maxLength={200} />
        <div className="ds-form-hint" style={{ margin: "8px 0 0" }}>
          {t("dg.bulk.hint")}
        </div>
        {res ? <BatchResult res={res} meta={meta} matched={res.matched} /> : null}
      </div>
    </Modal>
  );
}

// ------------------------------------------------------------- results

/** counts, errors and the first preview rows of a dry run (or a failed write) */
export function BatchResult({ res, meta, matched, extra }: { res: UtBatchOut; meta?: UtTable; matched?: number; extra?: ReactNode }) {
  const { t } = useTranslation("workbooks");
  const keyText = (r: UtBatchOut["preview"][number]) => (r.key?.length ? r.key.join(" / ") : r._id !== null ? `#${r._id}` : t("dg.newRowId"));
  const show = (v: unknown) => (v === null || v === undefined || v === "" ? "∅" : typeof v === "number" ? numText(v) : String(v));
  const cols: ColumnsType<UtBatchOut["preview"][number]> = [
    { title: t("ut.result.op"), dataIndex: "op", key: "op", width: 70, render: (o: string) => t(`ut.ops.${o}`, { defaultValue: o }) },
    { title: meta?.key.length ? meta.key.join(" / ") : "_id", key: "key", width: 160, render: (_: unknown, r) => keyText(r) },
    {
      title: t("ut.result.change"),
      key: "change",
      render: (_: unknown, r) => {
        const keys = Array.from(new Set([...Object.keys(r.before ?? {}), ...Object.keys(r.after ?? {})]));
        if (r.op !== "update") return keys.map((k) => `${k}=${show((r.after ?? r.before ?? {})[k])}`).join(", ");
        return keys.map((k) => `${k}: ${show(r.before?.[k])} → ${show(r.after?.[k])}`).join(", ");
      },
    },
  ];
  return (
    <div className="ds-ut-result">
      <div className="ds-ut-result__counts">
        {matched !== undefined ? <span>{t("ut.result.matched", { n: fmt(matched) })}</span> : null}
        <span>{t("ut.result.inserted", { n: fmt(res.inserted) })}</span>
        <span>{t("ut.result.updated", { n: fmt(res.updated) })}</span>
        <span>{t("ut.result.deleted", { n: fmt(res.deleted) })}</span>
        <span>{t("ut.result.unchanged", { n: fmt(res.unchanged) })}</span>
        {res.error_count ? <span className="ds-ut-result__bad">{t("ut.result.errors", { n: fmt(res.error_count) })}</span> : null}
        <span className="ds-toolbar__spacer" />
        <StatusBadge kind={res.ok ? "committed" : "discarded"} label={res.ok ? (res.dry_run ? t("ut.result.okDry") : t("ut.result.okWritten")) : t("ut.result.notWritten")} />
      </div>
      {extra}
      {res.errors.length ? (
        <ul className="ds-ut-result__errors">
          {res.errors.slice(0, 30).map((e, i) => (
            <li key={i}>
              {e.i !== null ? <span className="muted">{t("ut.result.item", { n: e.i + 1 })} </span> : null}
              {e.col && !e.message.startsWith(e.col) ? <b>{e.col}</b> : null} {e.message}
            </li>
          ))}
          {res.error_count > 30 ? <li className="muted">{t("ut.result.moreErrors", { n: fmt(res.error_count - 30) })}</li> : null}
        </ul>
      ) : null}
      {res.preview.length ? (
        <Table
          className="ds-ut-result__table"
          size="small"
          rowKey={(r) => `${r.op}-${r._id ?? ""}-${(r.key ?? []).join("|")}-${JSON.stringify(r.after ?? {}).length}`}
          columns={cols}
          dataSource={res.preview.slice(0, 50)}
          pagination={false}
          scroll={{ y: 240 }}
        />
      ) : null}
    </div>
  );
}

// ------------------------------------------------------------- upload

interface UploadProps {
  file: { name: string; data: ArrayBuffer } | null;
  meta: UtTable;
  onClose: () => void;
  onDone: () => void;
}

/** §77.3 import: the file is previewed (dry run) as soon as it is picked; Apply writes the same bytes. */
function UploadDialog({ file, meta, onClose, onDone }: UploadProps) {
  const { t } = useTranslation("workbooks");
  const { message } = AntApp.useApp();
  const [res, setRes] = useState<UtImportOut | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setRes(null);
    setErr(null);
    if (!file) return;
    let alive = true;
    setBusy(true);
    api
      .utImport(meta.name, file.name, file.data, true)
      .then((o) => alive && setRes(o))
      .catch((e: unknown) => alive && setErr(errorText(e)))
      .finally(() => alive && setBusy(false));
    return () => {
      alive = false;
    };
  }, [file, meta.name]);

  const apply = async () => {
    if (!file) return;
    setBusy(true);
    try {
      const out = await api.utImport(meta.name, file.name, file.data, false);
      if (out.ok) {
        message.success(t("dg.upload.applied", { ins: fmt(out.inserted), upd: fmt(out.updated), del: fmt(out.deleted) }));
        onDone();
        onClose();
      } else setRes(out);
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      title={t("dg.upload.title", { name: file?.name ?? "" })}
      open={!!file}
      onCancel={onClose}
      width={760}
      destroyOnClose
      footer={
        <div className="ds-drawer-foot">
          <span className="ds-toolbar__spacer" />
          <Button onClick={onClose} disabled={busy}>
            {t("ut.cancel")}
          </Button>
          <Button type="primary" onClick={apply} loading={busy} disabled={!res?.ok || res.inserted + res.updated + res.deleted === 0}>
            {t("ut.apply")}
          </Button>
        </div>
      }
    >
      <div className="ds-form-hint" style={{ margin: "0 0 8px" }}>
        {t("dg.upload.hint", { key: meta.key.length ? meta.key.join(" + ") : "_id" })}
      </div>
      {busy && !res ? <div className="muted">{t("dg.upload.checking")}</div> : null}
      {err ? <Alert type="error" showIcon message={err} /> : null}
      {res ? (
        <BatchResult
          res={res}
          meta={meta}
          extra={
            <div className="ds-ut-result__meta">
              {t("dg.upload.rowsRead", { n: fmt(res.rows_read) })}
              {res.ignored_columns.length ? ` · ${t("dg.upload.ignored", { cols: res.ignored_columns.join(", ") })}` : ""}
            </div>
          }
        />
      ) : null}
    </Modal>
  );
}

// ---------------------------------------------------------------- sheet

interface Props {
  ws: Worksheet;
  /** dashboards bump it on Refresh */
  refreshKey?: string;
  /** dashboard tile: read-only, no toolbar */
  compact?: boolean;
  onOpenSettings?: () => void;
}

export default function DataGridSheet({ ws, refreshKey, compact = false, onOpenSettings }: Props) {
  const { t } = useTranslation("workbooks");
  const { message, modal } = AntApp.useApp();
  const table = ws.table ?? "";
  const limit = Math.max(1, Math.min(5000, Math.round(ws.limit || DEFAULT_LIMIT)));
  const [out, setOut] = useState<UtQueryOut | null>(null);
  const [status, setStatus] = useState<Status>({ kind: "ok" });
  const [loading, setLoading] = useState(false);
  const [qInput, setQInput] = useState(ws.filter?.q ?? "");
  const [q, setQ] = useState(ws.filter?.q ?? "");
  const [sort, setSort] = useState<{ col: string; desc: boolean }>({ col: ws.sort?.col ?? "", desc: !!ws.sort?.desc });
  const [offset, setOffset] = useState(0);
  const [retry, setRetry] = useState(0);
  const [pending, setPending] = useState<Pending>({});
  const [errors, setErrors] = useState<CellErrors>({});
  const [errorList, setErrorList] = useState<{ where: string; message: string }[]>([]);
  const [checked, setChecked] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [opts, setOpts] = useState<Record<string, unknown[]>>({});
  const [bulkOpen, setBulkOpen] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [upload, setUpload] = useState<{ name: string; data: ArrayBuffer } | null>(null);
  const [downloading, setDownloading] = useState(false);
  const gridRef = useRef<AgGridReact<GRow>>(null);
  const boxRef = useRef<HTMLDivElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const seqRef = useRef(1);
  const nextSeq = useCallback(() => seqRef.current++, []);
  const pendingRef = useRef(pending);
  pendingRef.current = pending;
  const errorsRef = useRef(errors);
  errorsRef.current = errors;

  // the saved settings are the starting view
  useEffect(() => {
    setQInput(ws.filter?.q ?? "");
    setQ(ws.filter?.q ?? "");
    setSort({ col: ws.sort?.col ?? "", desc: !!ws.sort?.desc });
  }, [ws]);

  // another table = another set of rows: nothing pending carries over
  useEffect(() => {
    setPending({});
    setErrors({});
    setErrorList([]);
    setOpts({});
  }, [table]);

  useEffect(() => {
    if (qInput === q) return;
    const tm = setTimeout(() => setQ(qInput), 300);
    return () => clearTimeout(tm);
  }, [qInput, q]);

  useEffect(() => {
    setOffset(0);
  }, [table, q, sort, limit]);

  const where = useMemo(() => (ws.filter?.where ?? []) as UtWhere[], [ws.filter?.where]);

  useEffect(() => {
    if (!table) return;
    const ac = new AbortController();
    setLoading(true);
    api
      .utQuery(table, { q, where, sort: sort.col || null, desc: sort.desc, offset, limit }, ac.signal)
      .then((o) => {
        setOut(o);
        setStatus(o.rows.length ? { kind: "ok" } : { kind: "empty" });
      })
      .catch((e: unknown) => {
        if (isAbort(e)) return;
        setOut(null);
        setStatus({ kind: "error", message: errorText(e) });
      })
      .finally(() => {
        if (!ac.signal.aborted) setLoading(false);
      });
    return () => ac.abort();
  }, [table, q, where, sort, offset, limit, retry, refreshKey]);

  const meta = out?.meta;
  const canWrite = !compact && !ws.readonly && !!out?.can_edit;
  const keyCols = useMemo(() => new Set(meta?.key ?? []), [meta]);

  // the columns this sheet shows, in the sheet's own order (empty = every column)
  const shown = useMemo<UtColumn[]>(() => {
    const all = meta?.columns ?? [];
    if (!ws.columns?.length) return all;
    const picked = ws.columns.map((n) => all.find((c) => c.name === n)).filter((c): c is UtColumn => !!c);
    return picked.length ? picked : all;
  }, [meta, ws.columns]);
  const colByName = useMemo(() => new Map((meta?.columns ?? []).map((c) => [c.name, c])), [meta]);
  const editableCols = useMemo(() => new Set(canWrite ? shown.map((c) => c.name) : []), [canWrite, shown]);

  // lookup pick lists, once per table (choices come with the column)
  const lookupCols = useMemo(() => (canWrite ? shown.filter((c) => c.lookup && !c.choices?.length).map((c) => c.name) : []), [canWrite, shown]);
  useEffect(() => {
    if (!table || !lookupCols.length) return;
    const ac = new AbortController();
    lookupCols
      .filter((c) => !(c in opts))
      .forEach((c) => {
        api
          .utOptions(table, c, "", 2000, ac.signal)
          .then((o) => setOpts((m) => ({ ...m, [c]: o.values ?? [] })))
          .catch(() => {
            /* the cell falls back to a text editor; the batch still checks the lookup */
          });
      });
    return () => ac.abort();
  }, [table, lookupCols]); // eslint-disable-line react-hooks/exhaustive-deps -- opts is a cache, not a trigger

  const serverMap = useMemo(() => new Map((out?.rows ?? []).map((r) => [rkOf(r._id), r])), [out]);

  // what the grid shows: new rows on top (newest first), the page with pending
  // values laid over, rows pasted past the page below it. Always copies: AG-Grid
  // writes an edit into the row object before cellValueChanged fires.
  const rowData = useMemo<GRow[]>(() => {
    const fresh = Object.entries(pending).filter(([, p]) => p.id === null);
    const mk = ([rk, p]: [string, PendingRow]): GRow => ({ __rk: rk, _id: null, ...p.set });
    const top = fresh.filter(([, p]) => !p.bottom).sort((a, b) => b[1].seq - a[1].seq).map(mk);
    const bottom = fresh.filter(([, p]) => p.bottom).sort((a, b) => a[1].seq - b[1].seq).map(mk);
    const page = (out?.rows ?? []).map((r): GRow => ({ ...r, __rk: rkOf(r._id), ...(pending[rkOf(r._id)]?.set ?? {}) }));
    return [...top, ...page, ...bottom];
  }, [out, pending]);

  const pendingCells = useMemo(() => Object.values(pending).reduce((n, p) => n + (p.id === null ? (Object.keys(p.set).length ? 1 : 0) : Object.keys(p.set).length), 0), [pending]);
  const pendingRows = useMemo(() => Object.values(pending).filter((p) => p.id !== null || Object.keys(p.set).length).length, [pending]);
  const dirty = Object.keys(pending).length > 0;

  useEffect(() => {
    gridRef.current?.api?.refreshCells({ force: true });
  }, [pending, errors]);

  // leaving the page with unsaved edits asks first
  useEffect(() => {
    if (!dirty) return;
    const h = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", h);
    return () => window.removeEventListener("beforeunload", h);
  }, [dirty]);

  // ------------------------------------------------------------ columns
  const columnDefs = useMemo<ColDef<GRow>[]>(() => {
    if (!meta) return [];
    const isPending = (p: CellClassParams<GRow>, col: string) => {
      const pr = p.data ? pendingRef.current[p.data.__rk] : undefined;
      return !!pr && (pr.id === null || col in pr.set);
    };
    const errOf = (rk: string | undefined, col: string) => (rk ? errorsRef.current[rk]?.[col] ?? errorsRef.current[rk]?.["*"] : undefined);
    const sys = (c: string, width: number, extra: Partial<ColDef<GRow>> = {}): ColDef<GRow> => ({
      colId: c,
      field: c,
      headerName: t(`dg.sys.${c}`),
      headerTooltip: t(`dg.sysTip.${c}`),
      headerClass: "ds-head-sys",
      cellClass: "ds-cell-sys",
      sortable: true,
      comparator: noopComparator,
      initialSort: ws.sort?.col === c ? (ws.sort.desc ? "desc" : "asc") : undefined,
      cellDataType: false,
      editable: false,
      width,
      ...extra,
    });
    const user = (c: UtColumn): ColDef<GRow> => {
      const isNum = c.type === "int" || c.type === "number";
      const isKey = keyCols.has(c.name);
      const list = c.choices?.length ? c.choices : c.lookup ? opts[c.name] : undefined;
      const def: ColDef<GRow> = {
        colId: c.name,
        field: c.name,
        headerName: `${c.label || c.name}${c.required && !isKey ? " *" : ""}`,
        headerTooltip: columnTip(c, isKey),
        headerClass: [isNum ? "ds-head-num" : "", isKey ? "ds-head-key" : ""].filter(Boolean).join(" ") || undefined,
        headerComponentParams: isKey ? { innerHeaderComponent: KeyHead } : undefined,
        pinned: isKey ? "left" : undefined,
        sortable: true,
        comparator: noopComparator,
        initialSort: ws.sort?.col === c.name ? (ws.sort.desc ? "desc" : "asc") : undefined,
        cellDataType: false,
        width: isNum ? 120 : c.type === "long_text" ? 240 : c.type === "bool" ? 90 : 150,
        editable: editableCols.has(c.name),
        type: isNum ? "numericColumn" : undefined,
        cellClass: isNum ? "ds-cell-num" : undefined,
        cellClassRules: {
          "ds-cell-pending": (p: CellClassParams<GRow>) => isPending(p, c.name),
          "ds-cell-error": (p: CellClassParams<GRow>) => !!errOf(p.data?.__rk, c.name),
        },
        tooltipValueGetter: (p: ITooltipParams<GRow>) => errOf((p.data as GRow | undefined)?.__rk, c.name) ?? null,
        valueFormatter: isNum
          ? (p: ValueFormatterParams<GRow>) => numText(p.value)
          : c.type === "bool"
            ? (p: ValueFormatterParams<GRow>) => (p.value === true ? t("dg.yes") : p.value === false ? t("dg.no") : p.value === null || p.value === undefined ? "" : String(p.value))
            : undefined,
      };
      if (c.type === "bool") {
        def.cellEditor = "agSelectCellEditor";
        def.cellEditorParams = { values: ["", true, false] };
      } else if (list) {
        def.cellEditorSelector = (p: ICellEditorParams<GRow>): CellEditorSelectorResult => {
          const vals: unknown[] = ["", ...list];
          if (p.value !== null && p.value !== undefined && p.value !== "" && !list.some((x) => sameValue(x, p.value))) vals.push(p.value);
          return { component: "agSelectCellEditor", params: { values: vals } };
        };
      } else if (isNum) {
        def.cellEditor = "agNumberCellEditor";
        def.cellEditorParams = c.type === "int" ? { precision: 0 } : {};
      } else if (c.type === "long_text") {
        def.cellEditor = "agLargeTextCellEditor";
        def.cellEditorPopup = true;
        def.cellEditorParams = { maxLength: 65535, rows: 6, cols: 50 };
      } else def.cellEditor = "agTextCellEditor";
      return def;
    };
    return [
      sys("_id", 84, {
        pinned: "left",
        valueFormatter: (p: ValueFormatterParams<GRow>) => (p.value === null || p.value === undefined ? t("dg.newRowId") : String(p.value)),
      }),
      ...shown.map(user),
      sys("_updated_at", 150, { valueFormatter: (p: ValueFormatterParams<GRow>) => fmtTs(p.value as string | null) }),
      sys("_updated_by", 110),
    ];
  }, [meta, shown, keyCols, opts, editableCols, ws.sort, t]);

  const defaultColDef = useMemo<ColDef<GRow>>(() => ({ resizable: true, suppressHeaderMenuButton: true, minWidth: 60 }), []);

  const onSortChanged = useCallback((e: SortChangedEvent<GRow>) => {
    const st = e.api.getColumnState().find((c) => c.sort);
    setSort(st ? { col: st.colId, desc: st.sort === "desc" } : { col: "", desc: false });
  }, []);

  const clearCellError = (rk: string, col: string) => {
    if (!errorsRef.current[rk]?.[col]) return;
    setErrors((m) => {
      const row = { ...(m[rk] ?? {}) };
      delete row[col];
      const next = { ...m, [rk]: row };
      if (!Object.keys(row).length) delete next[rk];
      return next;
    });
  };

  const onCellValueChanged = useCallback(
    (e: CellValueChangedEvent<GRow>) => {
      const col = e.colDef.field;
      if (!col || !e.data || isSystemCol(col)) return;
      const rk = e.data.__rk;
      const v = normalizeInput(colByName.get(col), e.newValue);
      setPending((p) => {
        const next = { ...p };
        putCell(next, rk, col, v, serverMap.get(rk), () => 0);
        return next;
      });
      clearCellError(rk, col);
    },
    [colByName, serverMap], // eslint-disable-line react-hooks/exhaustive-deps -- clearCellError reads refs
  );

  const onSelectionChanged = useCallback((e: SelectionChangedEvent<GRow>) => {
    setChecked(e.api.getSelectedRows().map((r) => r.__rk));
  }, []);

  // ------------------------------------------------------------ actions
  const rowLabel = useCallback(
    (rk: string): string => {
      const p = pendingRef.current[rk];
      const r = serverMap.get(rk);
      const src = { ...(r ?? {}), ...(p?.set ?? {}) } as Record<string, unknown>;
      const key = (meta?.key ?? []).map((k) => src[k]).filter((v) => v !== null && v !== undefined && v !== "");
      if (key.length) return key.join(" / ");
      if (r) return `#${r._id}`;
      return t("dg.newRowLabel");
    },
    [serverMap, meta, t],
  );

  const addRow = () => {
    const seq = nextSeq();
    const rk = `n${seq}`;
    setPending((p) => ({ ...p, [rk]: { id: null, set: {}, old: {}, seq } }));
    // bring the new (top) row into view with its first editable cell focused
    window.setTimeout(() => {
      const gapi = gridRef.current?.api;
      const first = shown.find((c) => editableCols.has(c.name));
      if (!gapi || !first) return;
      gapi.ensureIndexVisible(0);
      gapi.setFocusedCell(0, first.name);
    }, 0);
  };

  const discard = () => {
    setPending({});
    setErrors({});
    setErrorList([]);
  };

  const save = async () => {
    if (!table) return;
    const ops: UtOp[] = [];
    const opRk: string[] = [];
    Object.entries(pending)
      .sort((a, b) => a[1].seq - b[1].seq)
      .forEach(([rk, p]) => {
        if (!Object.keys(p.set).length) return;
        if (p.id === null) ops.push({ op: "insert", row: p.set });
        else ops.push({ op: "update", _id: p.id, set: p.set, old: p.old });
        opRk.push(rk);
      });
    if (!ops.length) {
      discard();
      return;
    }
    setSaving(true);
    try {
      const res = await api.utBatch(table, ops, false);
      if (res.ok) {
        message.success(t("dg.saved", { ins: fmt(res.inserted), upd: fmt(res.updated), batch: res.batch_id ?? "–" }));
        discard();
        setRetry((n) => n + 1);
      } else {
        const errs: CellErrors = {};
        const list: { where: string; message: string }[] = [];
        res.errors.forEach((er: UtBatchError) => {
          const rk = er.i !== null && er.i !== undefined ? opRk[er.i] : undefined;
          if (rk) errs[rk] = { ...(errs[rk] ?? {}), [er.col && colByName.has(er.col) ? er.col : "*"]: er.message };
          list.push({ where: rk ? rowLabel(rk) : er.col ?? "", message: er.message });
        });
        setErrors(errs);
        setErrorList(list);
        message.error(t("dg.saveFailed", { count: res.error_count }));
      }
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setSaving(false);
    }
  };

  const deleteChecked = () => {
    const rks = checked.slice();
    const ids = rks.map((rk) => serverMap.get(rk)?._id ?? pendingRef.current[rk]?.id ?? null).filter((x): x is number => x !== null);
    const freshOnly = rks.filter((rk) => pendingRef.current[rk]?.id === null);
    const dropLocal = () =>
      setPending((p) => {
        const next = { ...p };
        rks.forEach((rk) => delete next[rk]);
        return next;
      });
    if (!ids.length) {
      dropLocal();
      gridRef.current?.api?.deselectAll();
      return;
    }
    modal.confirm({
      title: t("dg.deleteTitle", { count: ids.length }),
      content: freshOnly.length ? `${t("dg.deleteDesc")} ${t("dg.deleteNewToo", { count: freshOnly.length })}` : t("dg.deleteDesc"),
      okText: t("dg.deleteOk"),
      okButtonProps: { danger: true },
      cancelText: t("ut.cancel"),
      onOk: async () => {
        try {
          const res = await api.utBatch(table, ids.map((id) => ({ op: "delete" as const, _id: id })), false);
          if (res.ok) {
            message.success(t("dg.deleted", { count: res.deleted, batch: res.batch_id ?? "–" }));
            dropLocal();
            gridRef.current?.api?.deselectAll();
            setRetry((n) => n + 1);
          } else {
            modal.error({
              title: t("dg.deleteFailed"),
              content: (
                <ul className="ds-ut-result__errors">
                  {res.errors.slice(0, 20).map((er, i) => (
                    <li key={i}>{er.message}</li>
                  ))}
                </ul>
              ),
            });
          }
        } catch (e) {
          message.error(errorText(e));
        }
      },
    });
  };

  /** Put a TSV block into the grid from the focused cell (Excel copy → Ctrl+V). */
  const pasteText = useCallback(
    (text: string): boolean => {
      const gapi = gridRef.current?.api;
      if (!gapi || !canWrite) return false;
      const focused = gapi.getFocusedCell();
      if (!focused || focused.rowPinned) {
        message.info(t("dg.paste.focusFirst"));
        return false;
      }
      const block = parseTsv(text);
      if (!block.length) return false;
      const displayed = gapi.getAllDisplayedColumns().map((c) => c.getColId());
      const start = displayed.indexOf(focused.column.getColId());
      const targets = displayed.slice(Math.max(0, start)).filter((id) => editableCols.has(id));
      if (!targets.length) {
        message.info(t("dg.paste.noTarget"));
        return false;
      }
      let cells = 0;
      let added = 0;
      const next: Pending = { ...pendingRef.current };
      block.forEach((cellsInRow, r) => {
        const node = gapi.getDisplayedRowAtIndex(focused.rowIndex + r);
        let rk = node?.data?.__rk;
        if (!rk) {
          const seq = nextSeq();
          rk = `n${seq}`;
          next[rk] = { id: null, set: {}, old: {}, seq, bottom: true };
          added += 1;
        }
        const target = rk;
        cellsInRow.slice(0, targets.length).forEach((raw, j) => {
          const col = targets[j];
          putCell(next, target, col, normalizeInput(colByName.get(col), raw), serverMap.get(target), nextSeq);
          cells += 1;
        });
      });
      setPending(next);
      setErrors({});
      message.success(added ? t("dg.paste.doneNew", { cells: fmt(cells), rows: fmt(block.length), added: fmt(added) }) : t("dg.paste.done", { cells: fmt(cells), rows: fmt(block.length) }));
      return true;
    },
    [canWrite, editableCols, colByName, serverMap, nextSeq, message, t],
  );

  // Ctrl+V anywhere in the grid that is not an open cell editor
  useEffect(() => {
    const el = boxRef.current;
    if (!el || !canWrite) return;
    const h = (e: ClipboardEvent) => {
      const gapi = gridRef.current?.api;
      if (!gapi || gapi.getEditingCells().length) return;
      const tg = e.target as HTMLElement | null;
      if (tg?.closest("input, textarea, [contenteditable='true']")) return;
      const text = e.clipboardData?.getData("text/plain") ?? "";
      if (!text) return;
      e.preventDefault();
      pasteText(text);
    };
    el.addEventListener("paste", h);
    return () => el.removeEventListener("paste", h);
  }, [canWrite, pasteText]);

  /** the toolbar button: the async clipboard where the browser allows it, else how to use Ctrl+V */
  const pasteButton = async () => {
    if (!gridRef.current?.api?.getFocusedCell()) {
      message.info(t("dg.paste.focusFirst"));
      return;
    }
    try {
      if (!window.isSecureContext || !navigator.clipboard?.readText) throw new Error("no clipboard");
      const text = await navigator.clipboard.readText();
      if (!text) message.info(t("dg.paste.empty"));
      else pasteText(text);
    } catch {
      message.info(t("dg.paste.useKeys"));
    }
  };

  const download = async () => {
    if (!table) return;
    setDownloading(true);
    try {
      await downloadFile(api.utExportUrl(table, { q, where, sort: sort.col || undefined, desc: sort.desc }), `${table}-${stamp()}.xlsx`);
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setDownloading(false);
    }
  };

  const pickFile = async (f: File | undefined) => {
    if (!f) return;
    try {
      setUpload({ name: f.name, data: await f.arrayBuffer() });
    } catch (e) {
      message.error(errorText(e));
    } finally {
      if (fileRef.current) fileRef.current.value = "";
    }
  };

  const reload = useCallback(() => setRetry((n) => n + 1), []);
  const onRetry = reload;

  if (!table) {
    return (
      <div className="ds-sheet">
        <EmptyState
          title={t("dg.noTableTitle")}
          text={t("dg.noTableText")}
          action={onOpenSettings ? <Button onClick={onOpenSettings}>{t("dg.settings")}</Button> : undefined}
        />
      </div>
    );
  }

  const total = out?.total ?? 0;
  const pageOffset = out?.offset ?? offset;
  const n = out?.rows.length ?? 0;
  const from = n ? pageOffset + 1 : 0;
  const to = pageOffset + n;
  const checkedIds = checked.map((rk) => serverMap.get(rk)?._id).filter((x): x is number => typeof x === "number");
  const roReason = ws.readonly ? t("dg.readonlySheet") : out && !out.can_edit ? t("dg.readonlyRole") : "";
  const busyTip = dirty ? t("dg.saveFirst") : undefined;

  const grid = (
    <div className={`ds-sheet__grid${compact ? " ds-sheet__grid--compact" : ""}`} data-ui="" ref={boxRef}>
      <AgGridReact<GRow>
        ref={gridRef}
        theme={agTheme}
        suppressFieldDotNotation
        rowData={rowData}
        columnDefs={columnDefs}
        defaultColDef={defaultColDef}
        getRowId={(p) => p.data.__rk}
        rowSelection={canWrite ? { mode: "multiRow", checkboxes: true, headerCheckbox: true, enableClickSelection: false } : undefined}
        selectionColumnDef={canWrite ? { pinned: "left", width: 44, minWidth: 44, maxWidth: 44, resizable: false, suppressHeaderMenuButton: true } : undefined}
        onSelectionChanged={onSelectionChanged}
        onSortChanged={onSortChanged}
        onCellValueChanged={onCellValueChanged}
        loading={loading}
        noRowsOverlayComponent={Overlay}
        noRowsOverlayComponentParams={{ status, onRetry } satisfies OverlayParams}
        stopEditingWhenCellsLoseFocus
        singleClickEdit={false}
        rowHeight={compact ? 26 : 30}
        headerHeight={compact ? 28 : 32}
        animateRows={false}
        enableCellTextSelection
        tooltipShowDelay={300}
      />
    </div>
  );

  if (compact) {
    return (
      <div className="ds-sheet">
        {grid}
        {total > n ? <div className="ds-widget-foot">{t("dg.compactFoot", { shown: fmt(n), total: fmt(total) })}</div> : null}
      </div>
    );
  }

  return (
    <div className="ds-sheet ds-dg">
      <div className="ds-sheet__bar">
        <span className="ds-sheet__name">{ws.name}</span>
        <span className="muted">{meta ? utTableLabel(meta) : table}</span>
        {onOpenSettings ? (
          <Button size="small" icon={<SettingOutlined />} onClick={onOpenSettings}>
            {t("dg.settings")}
          </Button>
        ) : null}
        <Input
          size="small"
          allowClear
          prefix={<SearchOutlined style={{ color: "var(--ds-muted)" }} />}
          placeholder={t("dg.quickSearch")}
          value={qInput}
          onChange={(e) => setQInput(e.target.value)}
          onPressEnter={() => setQ(qInput)}
          style={{ width: 220 }}
        />
        <span className="ds-toolbar__spacer" />
        {roReason ? (
          <Tooltip title={roReason}>
            <span className="ds-join-stat">{t("dg.readonly")}</span>
          </Tooltip>
        ) : canWrite ? (
          <span className="muted">{t("dg.editHint")}</span>
        ) : null}
        <span className="muted">{t("dg.rows", { count: fmt(total) })}</span>
      </div>
      <div className="ds-sheet__bar ds-dg__actions">
        {canWrite ? (
          <>
            <Button size="small" icon={<PlusOutlined />} onClick={addRow}>
              {t("dg.addRow")}
            </Button>
            <Button size="small" icon={<DeleteOutlined />} onClick={deleteChecked} disabled={!checked.length}>
              {checked.length ? t("dg.deleteChecked", { count: checked.length }) : t("dg.deleteNone")}
            </Button>
            <Tooltip title={t("dg.paste.tip")}>
              <Button size="small" icon={<SnippetsOutlined />} onClick={pasteButton}>
                {t("dg.paste.button")}
              </Button>
            </Tooltip>
            <Tooltip title={busyTip}>
              <Button size="small" icon={<ThunderboltOutlined />} onClick={() => setBulkOpen(true)} disabled={dirty || !meta}>
                {t("dg.bulk.button")}
              </Button>
            </Tooltip>
            <span className="ds-sheet__sep">|</span>
          </>
        ) : null}
        <Button size="small" icon={<DownloadOutlined />} onClick={download} loading={downloading}>
          {t("dg.download")}
        </Button>
        {canWrite ? (
          <Tooltip title={busyTip ?? t("dg.upload.tip")}>
            <Button size="small" icon={<UploadOutlined />} onClick={() => fileRef.current?.click()} disabled={dirty || !meta}>
              {t("dg.upload.button")}
            </Button>
          </Tooltip>
        ) : null}
        <Button size="small" icon={<HistoryOutlined />} onClick={() => setHistoryOpen(true)}>
          {t("dg.history")}
        </Button>
        <input ref={fileRef} type="file" accept=".xlsx,.xlsm,.csv,.tsv,.txt" hidden onChange={(e) => pickFile(e.target.files?.[0])} />
        <span className="ds-toolbar__spacer" />
        {canWrite ? (
          <>
            {dirty ? <StatusBadge kind="pending" label={t("dg.pendingBadge", { cells: pendingCells, rows: pendingRows })} /> : null}
            <Button size="small" onClick={discard} disabled={!dirty || saving}>
              {t("dg.discard")}
            </Button>
            <Button size="small" type="primary" onClick={save} loading={saving} disabled={!dirty}>
              {t("dg.save", { count: pendingRows })}
            </Button>
          </>
        ) : null}
      </div>
      {errorList.length ? (
        <Alert
          className="ds-sheet__alert"
          type="error"
          showIcon
          closable
          onClose={() => setErrorList([])}
          message={t("dg.errorsTitle", { count: errorList.length })}
          description={
            <ul className="ds-ut-result__errors">
              {errorList.slice(0, 8).map((e, i) => (
                <li key={i}>
                  {e.where ? <b>{e.where}</b> : null} {e.message}
                </li>
              ))}
              {errorList.length > 8 ? <li className="muted">{t("ut.result.moreErrors", { n: fmt(errorList.length - 8) })}</li> : null}
            </ul>
          }
        />
      ) : null}
      {grid}
      <div className="ds-sheet__foot">
        <span>{t("dg.pageRange", { from: fmt(from), to: fmt(to), total: fmt(total) })}</span>
        <Button size="small" disabled={pageOffset === 0 || loading} onClick={() => setOffset(Math.max(0, pageOffset - limit))}>
          {t("dg.prev")}
        </Button>
        <Button size="small" disabled={to >= total || loading} onClick={() => setOffset(pageOffset + limit)}>
          {t("dg.next")}
        </Button>
        <span className="muted">{t("dg.perPage", { n: fmt(limit) })}</span>
        <span className="ds-toolbar__spacer" />
        {meta?.key.length ? <span className="muted">{t("dg.keyIs", { key: meta.key.join(" + ") })}</span> : null}
      </div>
      {meta ? (
        <BulkDialog
          open={bulkOpen}
          meta={meta}
          columns={shown}
          q={q}
          where={where}
          checkedIds={checkedIds}
          total={total}
          onClose={() => setBulkOpen(false)}
          onDone={reload}
        />
      ) : null}
      {meta ? <UploadDialog file={upload} meta={meta} onClose={() => setUpload(null)} onDone={reload} /> : null}
      <BatchHistoryDrawer
        open={historyOpen}
        onClose={() => setHistoryOpen(false)}
        title={t("dg.historyTitle", { table: meta ? utTableLabel(meta) : table })}
        table={table}
        canUndo={canWrite}
        onChanged={reload}
      />
    </div>
  );
}
