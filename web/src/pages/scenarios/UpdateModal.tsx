/* §73 "Update to the latest master data": the preview of what the base changed
 * since this scenario's version (cells, rows added / deleted), the cells both
 * sides changed with a mine / theirs choice per cell (git-style conflicts),
 * and the apply. A row the base deleted is always gone; the modal says so.
 */
import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, App as AntApp, Button, Modal, Radio, Spin, Tag } from "antd";
import { api, ApiError, errorText, isAbort, type UpdateConflict, type UpdatePreview } from "../../api";
import { fmtTime, useScenario } from "../../app/scenario";
import { ListView, fmt } from "../../components";
import i18n from "../../i18n";

function fmtVal(v: unknown): string {
  if (v === null || v === undefined || v === "") return i18n.t("pages:update.empty");
  if (typeof v === "number") return fmt(v);
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
}

const keyOf = (c: UpdateConflict) => `${c.table}|${c.key}|${c.col}`;

export default function UpdateModal({ sid, open, onClose, onDone }: { sid: string; open: boolean; onClose: () => void; onDone?: () => void }) {
  const { t } = useTranslation("pages");
  const { message } = AntApp.useApp();
  const { refresh, bump } = useScenario();
  const lang = i18n.language.startsWith("zh") ? "zh" : "en";
  const [data, setData] = useState<UpdatePreview | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [choice, setChoice] = useState<Record<string, "mine" | "theirs">>({});

  useEffect(() => {
    if (!open) return;
    const ac = new AbortController();
    setLoading(true);
    setData(null);
    setErr(null);
    setChoice({});
    api
      .updatePreview(sid, ac.signal)
      .then((d) => setData(d))
      .catch((e) => {
        if (!isAbort(e)) setErr(errorText(e, t("update.loadFailed")));
      })
      .finally(() => {
        if (!ac.signal.aborted) setLoading(false);
      });
    return () => ac.abort();
  }, [open, sid, t]);

  const cellConflicts = useMemo(() => (data?.conflicts ?? []).filter((c) => c.kind === "cell"), [data]);
  const rowConflicts = useMemo(() => (data?.conflicts ?? []).filter((c) => c.kind === "row_deleted"), [data]);
  const unresolved = cellConflicts.filter((c) => !choice[keyOf(c)]).length;
  const tableLabel = (name: string) => data?.labels?.[name]?.[lang] ?? name;

  const setAll = (v: "mine" | "theirs") => {
    const next: Record<string, "mine" | "theirs"> = {};
    for (const c of cellConflicts) next[keyOf(c)] = v;
    setChoice(next);
  };

  const doUpdate = async () => {
    if (!data) return;
    setBusy(true);
    try {
      const out = await api.applyUpdate(sid, choice);
      message.success(t("update.done", { ver: out.to_ver, cells: fmt(out.cells) }));
      await refresh();
      bump();
      onDone?.();
      onClose();
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) message.error(errorText(e, t("update.failed")));
      else message.error(errorText(e, t("update.failed")));
    } finally {
      setBusy(false);
    }
  };

  const stale = !!data?.stale;

  return (
    <Modal
      title={data ? `${t("update.title")} · ${t("update.versions", { from: data.base_ver, to: data.master_ver })}` : t("update.title")}
      open={open}
      onCancel={() => {
        if (!busy) onClose();
      }}
      width={1040}
      okText={t("update.ok")}
      cancelText={t("update.cancel")}
      onOk={doUpdate}
      okButtonProps={{ disabled: !data || !stale || unresolved > 0, loading: busy }}
      maskClosable={!busy}
    >
      {loading ? (
        <div style={{ padding: 32, textAlign: "center" }}>
          <Spin />
        </div>
      ) : err ? (
        <Alert type="error" showIcon message={err} />
      ) : data ? (
        <div style={{ display: "grid", gap: 16, gridTemplateColumns: "minmax(0, 1fr)" }}>
          {!stale ? <Alert type="success" showIcon message={t("update.notStale")} /> : null}
          <div style={{ lineHeight: 1.7 }}>{t("update.intro", { from: data.base_ver, to: data.master_ver })}</div>
          <div className="ds-card" style={{ boxShadow: "none", padding: 12 }}>
            <b>{t("update.incoming", { cells: fmt(data.incoming.cells), added: fmt(data.incoming.added), deleted: fmt(data.incoming.deleted) })}</b>
            {data.versions.length ? (
              <ul style={{ margin: "8px 0 0", paddingLeft: 18, lineHeight: 1.7 }}>
                {data.versions.map((v) => (
                  <li key={v.ver}>
                    <Tag bordered={false}>v{v.ver}</Tag> {fmtTime(v.ts)} · {v.by || "—"} · {v.note || "—"} ·{" "}
                    <span className="muted">
                      {fmt(v.cells)} / +{fmt(v.added)} / −{fmt(v.deleted)}
                    </span>
                  </li>
                ))}
              </ul>
            ) : null}
          </div>

          <div>
            <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 8 }}>
              <b>{t("update.conflictsTitle")}</b>
              <span className="muted">({cellConflicts.length})</span>
              <span style={{ flex: 1 }} />
              {cellConflicts.length ? (
                <>
                  <Button size="small" onClick={() => setAll("mine")}>
                    {t("update.allMine")}
                  </Button>
                  <Button size="small" onClick={() => setAll("theirs")}>
                    {t("update.allTheirs")}
                  </Button>
                </>
              ) : null}
            </div>
            {cellConflicts.length === 0 && rowConflicts.length === 0 ? (
              <div className="muted">{t("update.noConflicts")}</div>
            ) : (
              <ListView<UpdateConflict>
                rowKey={(c) => keyOf(c)}
                size="small"
                dataSource={cellConflicts}
                pagination={false}
                scroll={{ x: "max-content" }}
                columns={[
                  { title: t("update.cols.table"), dataIndex: "table", width: 130, render: (v: string) => tableLabel(v) },
                  { title: t("update.cols.key"), dataIndex: "key", width: 170, render: (v: string) => <code style={{ fontSize: 12 }}>{v}</code> },
                  { title: t("update.cols.col"), dataIndex: "col", width: 130 },
                  { title: t("update.cols.base"), dataIndex: "base", width: 110, render: (v: unknown) => <span className="muted">{fmtVal(v)}</span> },
                  { title: t("update.cols.mine"), dataIndex: "mine", width: 100, render: (v: unknown) => <b>{fmtVal(v)}</b> },
                  { title: t("update.cols.theirs"), dataIndex: "theirs", width: 100, render: (v: unknown) => <b>{fmtVal(v)}</b> },
                  {
                    title: t("update.cols.choice"),
                    key: "choice",
                    width: 190,
                    render: (_: unknown, c) => (
                      <Radio.Group
                        size="small"
                        value={choice[keyOf(c)]}
                        onChange={(e) => setChoice((prev) => ({ ...prev, [keyOf(c)]: e.target.value }))}
                        options={[
                          { label: t("update.mine"), value: "mine" },
                          { label: t("update.theirs"), value: "theirs" },
                        ]}
                        optionType="button"
                      />
                    ),
                  },
                ]}
              />
            )}
            {rowConflicts.map((c) => (
              <Alert
                key={`${c.table}|${c.key}`}
                type="warning"
                showIcon
                style={{ marginTop: 8 }}
                message={`${tableLabel(c.table)} · ${c.key}`}
                description={t("update.rowDeleted", { cols: (Array.isArray(c.mine) ? c.mine : []).join(", ") })}
              />
            ))}
            {unresolved > 0 ? <div style={{ marginTop: 8, color: "var(--ds-late, #c0392b)" }}>{t("update.unresolved", { count: unresolved })}</div> : null}
          </div>

          <div>
            <div style={{ marginBottom: 8 }}>
              <b>{t("update.changesTitle")}</b>{" "}
              <span className="muted">{data.truncated ? t("update.changesTruncated", { n: data.changes.length, total: data.changes_total }) : `(${data.changes_total})`}</span>
            </div>
            <ListView
              rowKey={(c: UpdatePreview["changes"][number]) => `${c.kind}|${c.table}|${c.key}|${c.col}`}
              size="small"
              dataSource={data.changes}
              pagination={data.changes.length > 25 ? { pageSize: 25 } : false}
              scroll={{ x: "max-content" }}
              columns={[
                {
                  title: t("update.cols.kind"),
                  dataIndex: "kind",
                  width: 90,
                  render: (k: string) => (
                    <Tag bordered={false} color={k === "cell" ? "blue" : k === "added" ? "green" : "red"} style={{ marginInlineEnd: 0 }}>
                      {t(`update.kind.${k}`)}
                    </Tag>
                  ),
                },
                { title: t("update.cols.table"), dataIndex: "table", width: 150, render: (v: string) => tableLabel(v) },
                { title: t("update.cols.key"), dataIndex: "key", width: 180, render: (v: string) => <code style={{ fontSize: 12 }}>{v}</code> },
                { title: t("update.cols.col"), dataIndex: "col", width: 150, render: (v: string) => v || <span className="muted">—</span> },
                {
                  title: t("update.cols.diff"),
                  key: "diff",
                  render: (_: unknown, c: UpdatePreview["changes"][number]) =>
                    c.kind === "cell" ? (
                      <span>
                        <span className="muted">{fmtVal(c.old)}</span> → <b>{fmtVal(c.new)}</b>
                      </span>
                    ) : (
                      <span className="muted" style={{ fontSize: 12 }}>
                        {fmtVal(c.kind === "added" ? c.new : c.old).slice(0, 160)}
                      </span>
                    ),
                },
              ]}
            />
          </div>
        </div>
      ) : null}
    </Modal>
  );
}
