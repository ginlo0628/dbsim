/* Batch history of the user tables (CONTRACTS.md §77.3): every write is one
 * batch (edit / bulk / import / pivot / undo) with who, when, counts and a
 * note; a row expands into the rows it changed (before → after), and Undo
 * writes the inverse as a new batch. Undo refuses when a row was changed
 * since — the conflicting row ids are shown. Used by DataGridSheet's
 * "History" drawer (one table) and the admin "User tables" tab (all tables).
 */
import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { App as AntApp, Button, Drawer, Popconfirm, Spin, Table, Tag, Tooltip } from "antd";
import type { ColumnsType } from "antd/es/table";
import { ReloadOutlined, UndoOutlined } from "@ant-design/icons";
import { api, errorText, isAbort, type UtBatch, type UtBatchDetail } from "../../api";
import { fmt } from "../../components";
import { batchCounts, batchKindLabel, fmtTs } from "./userTables";
import "./workbooks.css";

/** "a → b" for one changed row; columns that did not change are left out. */
function changeText(before: Record<string, unknown> | null, after: Record<string, unknown> | null): string {
  const show = (v: unknown) => (v === null || v === undefined || v === "" ? "∅" : String(v));
  if (!before) return Object.entries(after ?? {}).map(([k, v]) => `${k}=${show(v)}`).join(", ");
  if (!after) return Object.entries(before).map(([k, v]) => `${k}=${show(v)}`).join(", ");
  const keys = Array.from(new Set([...Object.keys(before), ...Object.keys(after)]));
  return keys
    .filter((k) => show(before[k]) !== show(after[k]))
    .map((k) => `${k}: ${show(before[k])} → ${show(after[k])}`)
    .join(", ");
}

function BatchChanges({ id }: { id: number }) {
  const { t } = useTranslation("workbooks");
  const [d, setD] = useState<UtBatchDetail | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    const ac = new AbortController();
    api
      .utBatchDetail(id, ac.signal)
      .then(setD)
      .catch((e: unknown) => {
        if (!isAbort(e)) setErr(errorText(e));
      });
    return () => ac.abort();
  }, [id]);
  if (err) return <div className="ds-preview__err">{err}</div>;
  if (!d) return <Spin size="small" />;
  if (!d.changes.length) return <span className="muted">{t("ut.history.noChanges")}</span>;
  return (
    <ul className="ds-ut-changes">
      {d.changes.slice(0, 200).map((c, i) => (
        <li key={`${c._id}-${i}`}>
          <span className="ds-ut-changes__op">{t(`ut.ops.${c.op}`, { defaultValue: c.op })}</span>
          <span className="muted">#{c._id}</span> {changeText(c.before, c.after)}
        </li>
      ))}
      {d.changes.length > 200 ? <li className="muted">{t("ut.history.moreChanges", { count: d.changes.length - 200 })}</li> : null}
    </ul>
  );
}

interface TableProps {
  /** one table, or every table when empty (admin) */
  table?: string;
  /** offer Undo (the user may write the table) */
  canUndo: boolean;
  /** called after an undo so the caller can refetch its rows */
  onChanged?: () => void;
  limit?: number;
}

/** Recent batches, newest first; expand a row for its changes. */
export function BatchTable({ table, canUndo, onChanged, limit = 100 }: TableProps) {
  const { t } = useTranslation("workbooks");
  const { message, modal } = AntApp.useApp();
  const [rows, setRows] = useState<UtBatch[]>([]);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState<number | null>(null);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    const ac = new AbortController();
    setLoading(true);
    api
      .utBatches(table || undefined, limit, ac.signal)
      .then((o) => {
        setRows(o.batches ?? []);
        setErr(null);
      })
      .catch((e: unknown) => {
        if (!isAbort(e)) setErr(errorText(e));
      })
      .finally(() => {
        if (!ac.signal.aborted) setLoading(false);
      });
    return () => ac.abort();
  }, [table, limit, reload]);

  const undo = useCallback(
    async (b: UtBatch) => {
      setBusy(b.id);
      try {
        const r = await api.utUndo(b.id, false);
        if (r.ok) {
          message.success(t("ut.history.undone", { id: b.id, batch: r.batch_id ?? "" }));
          setReload((n) => n + 1);
          onChanged?.();
        } else {
          modal.error({
            title: t("ut.history.undoFailed", { id: b.id }),
            content: (
              <div>
                {(r.errors ?? []).map((e, i) => (
                  <p key={i}>{e.message}</p>
                ))}
                {r.conflicts?.length ? <p className="muted">{t("ut.history.conflictIds", { ids: r.conflicts.slice(0, 30).join(", ") })}</p> : null}
              </div>
            ),
          });
        }
      } catch (e) {
        message.error(errorText(e));
      } finally {
        setBusy(null);
      }
    },
    [message, modal, onChanged, t],
  );

  const columns: ColumnsType<UtBatch> = [
    { title: "#", dataIndex: "id", key: "id", width: 64, className: "ds-cell-num" },
    ...(table ? [] : [{ title: t("ut.history.table"), dataIndex: "table_name", key: "table_name", width: 140 } as const]),
    {
      title: t("ut.history.kind"),
      dataIndex: "kind",
      key: "kind",
      width: 100,
      render: (k: string) => <Tag bordered={false}>{batchKindLabel(k)}</Tag>,
    },
    { title: t("ut.history.user"), dataIndex: "user", key: "user", width: 100 },
    { title: t("ut.history.time"), dataIndex: "ts", key: "ts", width: 150, render: (v: string) => fmtTs(v) },
    {
      title: t("ut.history.counts"),
      key: "counts",
      width: 120,
      render: (_: unknown, b) => (
        <Tooltip title={t("ut.history.countsTip", { ins: fmt(b.n_insert), upd: fmt(b.n_update), del: fmt(b.n_delete) })}>
          <span className="num">{batchCounts(b)}</span>
        </Tooltip>
      ),
    },
    {
      title: t("ut.history.note"),
      key: "note",
      ellipsis: true,
      render: (_: unknown, b) => (
        <span>
          {b.note}
          {b.undo_of ? <span className="muted"> {t("ut.history.undoOf", { id: b.undo_of })}</span> : null}
          {b.undone_by ? <span className="muted"> {t("ut.history.undoneBy", { id: b.undone_by })}</span> : null}
        </span>
      ),
    },
    ...(canUndo
      ? [
          {
            title: "",
            key: "undo",
            width: 96,
            render: (_: unknown, b: UtBatch) =>
              b.undone_by ? null : (
                <Popconfirm
                  title={t("ut.history.undoTitle", { id: b.id })}
                  description={t("ut.history.undoDesc")}
                  okText={t("ut.history.undo")}
                  cancelText={t("ut.cancel")}
                  onConfirm={() => undo(b)}
                >
                  <Button size="small" icon={<UndoOutlined />} loading={busy === b.id}>
                    {t("ut.history.undo")}
                  </Button>
                </Popconfirm>
              ),
          },
        ]
      : []),
  ];

  return (
    <div>
      <div className="ds-ut-history__bar">
        <span className="muted">{t("ut.history.hint")}</span>
        <span className="ds-toolbar__spacer" />
        <Button size="small" icon={<ReloadOutlined />} onClick={() => setReload((n) => n + 1)}>
          {t("ut.history.reload")}
        </Button>
      </div>
      {err ? <div className="ds-preview__err">{err}</div> : null}
      <Table<UtBatch>
        size="small"
        rowKey="id"
        loading={loading}
        columns={columns}
        dataSource={rows}
        pagination={{ pageSize: 20, size: "small", hideOnSinglePage: true }}
        expandable={{ expandedRowRender: (b) => <BatchChanges id={b.id} /> }}
        locale={{ emptyText: t("ut.history.empty") }}
        scroll={{ x: "max-content" }}
      />
    </div>
  );
}

interface DrawerProps extends TableProps {
  open: boolean;
  onClose: () => void;
  title: string;
}

export function BatchHistoryDrawer({ open, onClose, title, ...rest }: DrawerProps) {
  return (
    <Drawer title={title} open={open} onClose={onClose} width={860} destroyOnClose>
      {open ? <BatchTable {...rest} /> : null}
    </Drawer>
  );
}
