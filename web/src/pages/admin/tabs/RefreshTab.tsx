/* §73 Master-data refresh — the admin's one place for the outside feed:
 * the staging tables (stage_<Table>) the outside job fills, a preview of what
 * applying them would change, the apply itself (a new master version), the
 * version log with its cell-by-cell changes, the per-table retention of the
 * history tables (hist_<Table>), the per-user scenario limit, and which
 * scenarios are still reading an older version.
 */
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, App as AntApp, Button, Input, InputNumber, Modal, Popconfirm, Select, Tag } from "antd";
import { ReloadOutlined } from "@ant-design/icons";
import {
  api,
  errorText,
  type HistoryReport,
  type MasterVersion,
  type RefreshChangesOut,
  type RefreshOverview,
  type RefreshPreview,
  type RetentionRow,
  type StageStatus,
} from "../../../api";
import { fmtTime, useScenario } from "../../../app/scenario";
import { Card, ListView, fmt } from "../../../components";
import i18n from "../../../i18n";
import { LoadError, Loading, Stat, fmtMs, useLoad } from "./common";

function fmtVal(v: unknown): string {
  if (v === null || v === undefined || v === "") return "—";
  if (typeof v === "number") return fmt(v);
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
}

function fmtBytes(b: number): string {
  if (b >= 1048576) return `${(b / 1048576).toFixed(1)} MB`;
  if (b >= 1024) return `${(b / 1024).toFixed(0)} KB`;
  return `${b} B`;
}

function ChangesModal({ ver, open, onClose, labels }: { ver: number; open: boolean; onClose: () => void; labels: Record<string, { zh: string; en: string }> }) {
  const { t } = useTranslation("pages");
  const lang = i18n.language.startsWith("zh") ? "zh" : "en";
  const [page, setPage] = useState(1);
  const { data, err, busy } = useLoad<RefreshChangesOut | null>((s) => (open ? api.adminRefreshChanges(ver, { limit: 100, offset: (page - 1) * 100 }, s) : Promise.resolve(null)), [open, ver, page]);
  return (
    <Modal title={t("admin.refresh.versions.changesTitle", { ver })} open={open} onCancel={onClose} footer={null} width={900}>
      {busy ? (
        <Loading />
      ) : err ? (
        <Alert type="error" showIcon message={err} />
      ) : data ? (
        <ListView
          rowKey={(c: RefreshChangesOut["changes"][number]) => String(c.id)}
          size="small"
          dataSource={data.changes}
          scroll={{ x: "max-content" }}
          pagination={{ current: page, pageSize: 100, total: data.total, onChange: setPage, showSizeChanger: false }}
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
            { title: t("update.cols.table"), dataIndex: "table", width: 160, render: (v: string) => labels[v]?.[lang] ?? v },
            { title: t("update.cols.key"), dataIndex: "key", width: 200, render: (v: string) => <code style={{ fontSize: 12 }}>{v}</code> },
            { title: t("update.cols.col"), dataIndex: "col", width: 150, render: (v: string) => v || "—" },
            {
              title: t("update.cols.diff"),
              key: "diff",
              render: (_: unknown, c: RefreshChangesOut["changes"][number]) =>
                c.kind === "cell" ? (
                  <span>
                    <span className="muted">{fmtVal(c.old)}</span> → <b>{fmtVal(c.new)}</b>
                  </span>
                ) : (
                  <span className="muted" style={{ fontSize: 12 }}>
                    {fmtVal(c.kind === "added" ? c.new : c.old).slice(0, 200)}
                  </span>
                ),
            },
          ]}
        />
      ) : null}
    </Modal>
  );
}

export default function RefreshTab() {
  const { t } = useTranslation("pages");
  const { message } = AntApp.useApp();
  const { refresh: refreshState, bump } = useScenario();
  const lang = i18n.language.startsWith("zh") ? "zh" : "en";
  const ov = useLoad<RefreshOverview>((s) => api.adminRefresh(s));
  const [busy, setBusy] = useState<string | null>(null);
  const [preset, setPreset] = useState<string>("");
  const [note, setNote] = useState("");
  const [preview, setPreview] = useState<RefreshPreview | null>(null);
  const [retention, setRetention] = useState<RetentionRow[] | null>(null);
  const [limit, setLimit] = useState<number | null>(null);
  const [changesVer, setChangesVer] = useState<number | null>(null);

  if (ov.err && !ov.data) return <LoadError err={ov.err} onRetry={ov.reload} />;
  if (!ov.data) return <Loading />;
  const d = ov.data;
  const labels = d.labels ?? {};
  const tableLabel = (name: string) => labels[name]?.[lang] ?? name;
  const stagedRows = d.stage.reduce((n, s) => n + s.rows, 0);
  const staleCount = d.scenarios.filter((s) => s.stale).length;
  const rows = retention ?? d.retention;
  const limitValue = limit ?? d.scenario_limit;
  const modeOf = (table: string) => rows.find((r) => r.table === table)?.mode ?? "replace";
  const presets = [...d.presets, ...d.datasets];
  const chosen = preset || d.preset || presets[0] || "";

  const run = async (key: string, fn: () => Promise<void>) => {
    setBusy(key);
    try {
      await fn();
    } catch (e) {
      message.error(errorText(e, t("admin.refresh.stage.failed")));
    } finally {
      setBusy(null);
    }
  };

  const doInit = () =>
    run("init", async () => {
      const out = await api.adminRefreshStageInit();
      message.success(t("admin.refresh.stage.inited", { count: out.created.length }));
      ov.reload();
    });
  const doLoad = () =>
    run("load", async () => {
      const out = await api.adminRefreshStageLoad(chosen);
      message.success(t("admin.refresh.stage.loaded", { preset: chosen, rows: fmt(Object.values(out.written).reduce((a, b) => a + b, 0)) }));
      setPreview(null);
      ov.reload();
    });
  const doClear = () =>
    run("clear", async () => {
      const out = await api.adminRefreshStageClear();
      message.success(t("admin.refresh.stage.cleared", { count: out.cleared }));
      setPreview(null);
      ov.reload();
    });
  const doPreview = () =>
    run("preview", async () => {
      setPreview(await api.adminRefreshPreview());
    });
  const doApply = () =>
    run("apply", async () => {
      const out = await api.adminRefreshApply(note);
      message.success(t("admin.refresh.stage.applied", { ver: out.ver, cells: fmt(out.cells), added: fmt(out.added), deleted: fmt(out.deleted), ms: fmtMs(out.ms) }), 6);
      if (out.warnings.length) message.warning(out.warnings.slice(0, 3).join(" · "), 8);
      setPreview(null);
      setNote("");
      ov.reload();
      await refreshState();
      bump();
    });
  const doSaveRetention = () =>
    run("retention", async () => {
      await api.adminRefreshRetention(rows, limitValue);
      message.success(t("admin.refresh.retention.saved"));
      setRetention(null);
      setLimit(null);
      ov.reload();
      await refreshState();
    });
  const doPurge = () =>
    run("purge", async () => {
      const out = await api.adminRefreshPurge();
      message.success(t("admin.refresh.retention.purged", { count: fmt(Object.values(out.purged).reduce((a, b) => a + b, 0)) }));
      ov.reload();
    });

  const editRow = (table: string, patch: Partial<RetentionRow>) => setRetention(rows.map((r) => (r.table === table ? { ...r, ...patch } : r)));

  type PreviewRow = { table: string } & RefreshPreview["tables"][string];
  const previewTables: PreviewRow[] = preview ? Object.entries(preview.tables).map(([table, p]) => ({ table, ...p })) : [];

  return (
    <div>
      <div className="ds-stats">
        <Stat label={t("admin.refresh.stats.ver")} value={`v${d.master_ver}`} hint={t("admin.refresh.stats.verHint")} />
        <Stat label={t("admin.refresh.stats.versions")} value={fmt(d.versions.length)} hint={d.versions[0] ? fmtTime(d.versions[0].ts) : "—"} />
        <Stat label={t("admin.refresh.stats.staged")} value={fmt(stagedRows)} hint={t("admin.refresh.stats.stagedHint")} />
        <Stat label={t("admin.refresh.stats.stale")} value={fmt(staleCount)} hint={t("admin.refresh.stats.staleHint")} />
      </div>

      <div className="ds-grid-2-1">
        <Card
          title={t("admin.refresh.stage.title")}
          count={d.stage.length}
          flush
          extra={<Button size="small" icon={<ReloadOutlined />} onClick={ov.reload} loading={ov.busy} aria-label={t("admin.common.refresh")} />}
        >
          <div style={{ padding: "12px 16px 0" }}>
            <Alert type="info" showIcon message={t("admin.refresh.stage.intro")} style={{ marginBottom: 12 }} />
            <div className="ds-toolbar" style={{ marginBottom: 12 }}>
              <Button onClick={doInit} loading={busy === "init"}>
                {t("admin.refresh.stage.init")}
              </Button>
              <Select value={chosen} onChange={setPreset} options={presets.map((p) => ({ value: p, label: d.dataset_labels?.[p] ?? p }))} style={{ minWidth: 220 }} />
              <Button onClick={doLoad} loading={busy === "load"} disabled={!chosen}>
                {t("admin.refresh.stage.load")}
              </Button>
              <Popconfirm title={t("admin.refresh.stage.clear")} onConfirm={doClear} okButtonProps={{ danger: true }}>
                <Button danger loading={busy === "clear"} disabled={stagedRows === 0}>
                  {t("admin.refresh.stage.clear")}
                </Button>
              </Popconfirm>
            </div>
          </div>
          <ListView<StageStatus>
            rowKey="table"
            size="small"
            dataSource={d.stage}
            pagination={false}
            scroll={{ x: "max-content" }}
            columns={[
              { title: t("admin.refresh.stage.cols.table"), dataIndex: "table", width: 200, render: (v: string) => <span>{tableLabel(v)} <code className="muted" style={{ fontSize: 11 }}>{v}</code></span> },
              { title: t("admin.refresh.stage.cols.stage"), dataIndex: "stage", width: 220, render: (v: string, s) => (s.exists ? <code style={{ fontSize: 12 }}>{v}</code> : <span className="muted">—</span>) },
              { title: t("admin.refresh.stage.cols.mode"), key: "mode", width: 100, render: (_: unknown, s) => <Tag bordered={false}>{modeOf(s.table)}</Tag> },
              { title: t("admin.refresh.stage.cols.rows"), dataIndex: "rows", width: 90, align: "right", className: "num", render: (v: number) => (v ? <b>{fmt(v)}</b> : <span className="muted">0</span>) },
              { title: t("admin.refresh.stage.cols.batches"), dataIndex: "batches", width: 80, align: "right", className: "num", render: (v: number) => fmt(v) },
              { title: t("admin.refresh.stage.cols.last"), dataIndex: "last_batch", render: (v: string | null) => v || <span className="muted">—</span> },
            ]}
          />
          <div style={{ padding: 16 }}>
            <div className="ds-toolbar">
              <Button onClick={doPreview} loading={busy === "preview"} disabled={stagedRows === 0}>
                {t("admin.refresh.stage.preview")}
              </Button>
              <Input value={note} onChange={(e) => setNote(e.target.value)} placeholder={t("admin.refresh.stage.notePlaceholder")} style={{ maxWidth: 320 }} />
              <Popconfirm
                title={t("admin.refresh.stage.confirmTitle", { ver: d.master_ver + 1 })}
                description={t("admin.refresh.stage.confirmText", { count: d.scenarios.filter((s) => s.parent === "s0").length })}
                onConfirm={doApply}
                okText={t("admin.refresh.stage.apply")}
              >
                <Button type="primary" loading={busy === "apply"} disabled={stagedRows === 0}>
                  {t("admin.refresh.stage.apply")}
                </Button>
              </Popconfirm>
              {stagedRows === 0 ? <span className="muted">{t("admin.refresh.stage.empty")}</span> : null}
            </div>
            {preview ? (
              <div style={{ marginTop: 16 }}>
                <div style={{ fontWeight: 700, marginBottom: 8 }}>{t("admin.refresh.preview.title", { ver: preview.next_ver })}</div>
                {preview.warnings.length ? <Alert type="warning" showIcon message={t("admin.refresh.preview.warnings", { count: preview.warnings.length })} description={preview.warnings.slice(0, 5).join(" · ")} style={{ marginBottom: 8 }} /> : null}
                {previewTables.length === 0 ? (
                  <div className="muted">{t("admin.refresh.preview.none")}</div>
                ) : (
                  <ListView<PreviewRow>
                    rowKey="table"
                    size="small"
                    dataSource={previewTables}
                    pagination={false}
                    expandable={{
                      expandedRowRender: (p) => (
                        <ul style={{ margin: 0, paddingLeft: 18, fontSize: 12, lineHeight: 1.7 }}>
                          {p.sample.map((s, i) => (
                            <li key={i}>
                              <Tag bordered={false} style={{ fontSize: 11 }}>{t(`update.kind.${s.kind}`)}</Tag> <code>{s.key}</code> {s.col ? <span>{s.col}: <span className="muted">{fmtVal(s.old)}</span> → <b>{fmtVal(s.new)}</b></span> : <span className="muted">{fmtVal(s.kind === "added" ? s.new : s.old).slice(0, 160)}</span>}
                            </li>
                          ))}
                        </ul>
                      ),
                    }}
                    columns={[
                      { title: t("admin.refresh.preview.cols.table"), dataIndex: "table", render: (v: string) => tableLabel(v) },
                      { title: t("admin.refresh.preview.cols.staged"), dataIndex: "staged", align: "right", className: "num", render: (v: number) => fmt(v) },
                      { title: t("admin.refresh.preview.cols.cells"), dataIndex: "cells", align: "right", className: "num", render: (v: number) => fmt(v) },
                      { title: t("admin.refresh.preview.cols.added"), dataIndex: "added", align: "right", className: "num", render: (v: number) => fmt(v) },
                      { title: t("admin.refresh.preview.cols.deleted"), dataIndex: "deleted", align: "right", className: "num", render: (v: number) => fmt(v) },
                    ]}
                  />
                )}
              </div>
            ) : null}
          </div>
        </Card>

        <div style={{ display: "grid", gap: "var(--ds-gap)", alignContent: "start" }}>
          <Card title={t("admin.refresh.api.title")}>
            <div style={{ lineHeight: 1.8, fontSize: 13 }}>
              <div>{t("admin.refresh.api.step1")}</div>
              <div>{t("admin.refresh.api.step2")}</div>
              <div>{t("admin.refresh.api.step3")}</div>
              <pre style={{ marginTop: 8, fontSize: 12, whiteSpace: "pre-wrap" }}>{`INSERT INTO stage_IndependentDemand (_batch, id, PartName, Site, Quantity, DueDate)\nVALUES ('2026-10-26', 'D0000001', 'A7K2Q9-01', 'F1', '120', '2026-11-15');\n\nPOST /api/admin/refresh/apply  {"note": "weekly feed"}`}</pre>
            </div>
          </Card>
          <Card title={t("admin.refresh.scenarios.title")} count={d.scenarios.length} flush>
            <ListView
              rowKey="sid"
              size="small"
              dataSource={d.scenarios}
              pagination={false}
              columns={[
                { title: t("admin.refresh.scenarios.cols.name"), dataIndex: "name", render: (v: string, s: RefreshOverview["scenarios"][number]) => <span>{v} <code className="muted" style={{ fontSize: 11 }}>{s.sid}</code></span> },
                { title: t("admin.refresh.scenarios.cols.owner"), dataIndex: "owner", width: 110 },
                { title: t("admin.refresh.scenarios.cols.ver"), dataIndex: "base_ver", width: 70, render: (v: number) => <Tag bordered={false}>v{v}</Tag> },
                {
                  title: t("admin.refresh.scenarios.cols.state"),
                  key: "state",
                  render: (_: unknown, s: RefreshOverview["scenarios"][number]) =>
                    s.stale && s.behind ? (
                      <Tag color={s.behind.conflicts ? "red" : "orange"} bordered={false}>
                        {t("admin.refresh.scenarios.stale", { count: s.behind.versions, cells: fmt(s.behind.cells), conflicts: fmt(s.behind.conflicts) })}
                      </Tag>
                    ) : (
                      <Tag color="green" bordered={false}>
                        {t("admin.refresh.scenarios.upToDate")}
                      </Tag>
                    ),
                },
              ]}
            />
          </Card>
        </div>
      </div>

      <Card title={t("admin.refresh.versions.title")} count={d.versions.length} flush className="ds-admin-section">
        <ListView<MasterVersion>
          rowKey="ver"
          size="small"
          dataSource={d.versions}
          pagination={d.versions.length > 20 ? { pageSize: 20 } : false}
          scroll={{ x: "max-content" }}
          columns={[
            { title: t("admin.refresh.versions.cols.ver"), dataIndex: "ver", width: 80, render: (v: number) => <Tag bordered={false} color={v === d.master_ver ? "blue" : undefined}>v{v}</Tag> },
            { title: t("admin.refresh.versions.cols.time"), dataIndex: "ts", width: 160, render: (v: string) => fmtTime(v) },
            { title: t("admin.refresh.versions.cols.by"), dataIndex: "by", width: 110, render: (v: string) => v || t("admin.common.system") },
            { title: t("admin.refresh.versions.cols.note"), dataIndex: "note", render: (v: string) => v || <span className="muted">—</span> },
            { title: t("admin.refresh.versions.cols.cells"), dataIndex: "cells", width: 80, align: "right", className: "num", render: (v: number) => fmt(v) },
            { title: t("admin.refresh.versions.cols.added"), dataIndex: "added", width: 80, align: "right", className: "num", render: (v: number) => fmt(v) },
            { title: t("admin.refresh.versions.cols.deleted"), dataIndex: "deleted", width: 80, align: "right", className: "num", render: (v: number) => fmt(v) },
            {
              title: t("admin.refresh.versions.cols.tables"),
              dataIndex: "tables",
              render: (tables: MasterVersion["tables"], v) =>
                v.ver === 0 ? <span className="muted">{t("admin.refresh.versions.load")}</span> : Object.keys(tables).map((k) => <Tag key={k} bordered={false} style={{ fontSize: 11 }}>{tableLabel(k)}</Tag>),
            },
            { title: t("admin.refresh.versions.cols.ms"), dataIndex: "ms", width: 90, align: "right", className: "num", render: (v: number) => (v ? `${fmtMs(v)} ms` : "—") },
            {
              title: "",
              key: "actions",
              width: 100,
              render: (_: unknown, v) =>
                v.ver > 0 ? (
                  <Button size="small" onClick={() => setChangesVer(v.ver)}>
                    {t("admin.refresh.versions.changes")}
                  </Button>
                ) : null,
            },
          ]}
        />
      </Card>

      <div className="ds-grid-2-1">
        <Card
          title={t("admin.refresh.retention.title")}
          flush
          extra={
            <span style={{ display: "inline-flex", gap: 8, alignItems: "center" }}>
              <span className="muted" style={{ fontSize: 12 }}>{t("admin.refresh.retention.limit")}</span>
              <InputNumber size="small" min={1} max={999} value={limitValue} onChange={(v) => setLimit(v ?? 1)} style={{ width: 80 }} />
              <Button size="small" type="primary" onClick={doSaveRetention} loading={busy === "retention"} disabled={retention === null && limit === null}>
                {t("admin.refresh.retention.save")}
              </Button>
            </span>
          }
        >
          <div className="muted" style={{ padding: "10px 16px 0", fontSize: 12 }}>{t("admin.refresh.retention.intro")}</div>
          <ListView<RetentionRow>
            rowKey="table"
            size="small"
            dataSource={rows}
            pagination={false}
            scroll={{ x: "max-content" }}
            columns={[
              { title: t("admin.refresh.retention.cols.table"), dataIndex: "table", width: 220, render: (v: string) => <span>{tableLabel(v)} <code className="muted" style={{ fontSize: 11 }}>{v}</code></span> },
              {
                title: t("admin.refresh.retention.cols.mode"),
                dataIndex: "mode",
                width: 220,
                render: (v: RetentionRow["mode"], r) => (
                  <Select
                    size="small"
                    value={v}
                    onChange={(m) => editRow(r.table, { mode: m })}
                    options={[
                      { value: "replace", label: t("admin.refresh.retention.mode.replace") },
                      { value: "upsert", label: t("admin.refresh.retention.mode.upsert") },
                    ]}
                    style={{ width: "100%" }}
                  />
                ),
              },
              { title: t("admin.refresh.retention.cols.versions"), dataIndex: "keep_versions", width: 120, render: (v: number, r) => <InputNumber size="small" min={0} max={999} value={v} onChange={(n) => editRow(r.table, { keep_versions: n ?? 0 })} style={{ width: 90 }} /> },
              { title: t("admin.refresh.retention.cols.days"), dataIndex: "keep_days", width: 120, render: (v: number, r) => <InputNumber size="small" min={0} max={3650} value={v} onChange={(n) => editRow(r.table, { keep_days: n ?? 0 })} style={{ width: 90 }} /> },
            ]}
          />
        </Card>

        <Card
          title={t("admin.refresh.history.title")}
          count={d.history.length}
          flush
          extra={
            <Popconfirm title={t("admin.refresh.retention.purge")} onConfirm={doPurge}>
              <Button size="small" loading={busy === "purge"} disabled={d.history.length === 0}>
                {t("admin.refresh.retention.purge")}
              </Button>
            </Popconfirm>
          }
        >
          {d.history.length === 0 ? (
            <div className="muted" style={{ padding: 16 }}>{t("admin.refresh.history.none")}</div>
          ) : (
            <ListView<HistoryReport>
              rowKey="table"
              size="small"
              dataSource={d.history}
              pagination={false}
              columns={[
                { title: t("admin.refresh.history.cols.table"), dataIndex: "table", render: (v: string) => tableLabel(v) },
                { title: t("admin.refresh.history.cols.versions"), dataIndex: "versions", render: (vs: HistoryReport["versions"]) => vs.map((x) => <Tag key={x.ver} bordered={false} style={{ fontSize: 11 }}>v{x.ver} · {fmt(x.rows)}</Tag>) },
                { title: t("admin.refresh.history.cols.rows"), dataIndex: "rows", width: 90, align: "right", className: "num", render: (v: number) => fmt(v) },
                { title: t("admin.refresh.history.cols.bytes"), dataIndex: "bytes", width: 90, align: "right", className: "num", render: (v: number) => fmtBytes(v) },
              ]}
            />
          )}
        </Card>
      </div>

      {changesVer !== null ? <ChangesModal ver={changesVer} open onClose={() => setChangesVer(null)} labels={labels} /> : null}
    </div>
  );
}
