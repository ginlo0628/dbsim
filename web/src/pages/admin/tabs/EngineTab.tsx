/* Engine — the one place engine facts (ms, memory, recompute counts) may appear. */
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Button } from "antd";
import { ReloadOutlined } from "@ant-design/icons";
import { api, type Scenario } from "../../../api";
import { fmtTime, scenarioLabel } from "../../../app/scenario";
import { Card, ListView, StatusBadge, fmt } from "../../../components";
import { KV, LoadError, Loading, Stat, YesNo, fmtAny, fmtBytes, fmtMs, useLoad } from "./common";

export default function EngineTab() {
  const { t } = useTranslation("pages");
  const { data, err, busy, reload } = useLoad((s) => api.adminEngine(s));

  if (err && !data) return <LoadError err={err} onRetry={reload} />;
  if (!data) return <Loading />;

  const counts = Object.entries(data.counts ?? {});
  const graph = Object.entries(data.graph ?? {});
  const p = data.persistence ?? null;
  const dash = <span className="muted">—</span>;

  return (
    <div>
      <div className="ds-toolbar ds-admin-section">
        <span className="muted">{t("admin.engine.planningDate", { date: data.today })}</span>
        <span className="ds-toolbar__spacer" />
        <Button size="small" icon={<ReloadOutlined />} onClick={reload} loading={busy}>
          {t("admin.common.refresh")}
        </Button>
      </div>

      <div className="ds-stats">
        <Stat
          label={t("admin.engine.stats.dataset")}
          value={data.loaded ? data.preset ?? "—" : t("admin.engine.stats.notLoaded")}
          hint={data.loaded ? t("admin.engine.stats.datasetHint") : t("admin.engine.stats.datasetHintLoad")}
        />
        <Stat label={t("admin.engine.stats.nodes")} value={fmt(data.nodes)} hint={t("admin.engine.stats.nodesHint")} />
        <Stat label={t("admin.engine.stats.baseMem")} value={fmt(data.base_mem_mb)} unit="MB" hint={t("admin.engine.stats.baseMemHint")} />
        <Stat label={t("admin.engine.stats.loadTime")} value={fmtMs(data.load_ms)} unit="ms" hint={t("admin.engine.stats.loadTimeHint")} />
        <Stat label={t("admin.engine.stats.fullPlan")} value={fmtMs(data.full_ms)} unit="ms" hint={t("admin.engine.stats.fullPlanHint")} />
        <Stat label={t("admin.engine.stats.scenarios")} value={fmt(data.scenarios?.length ?? 0)} hint={t("admin.engine.stats.scenariosHint")} />
      </div>

      <div className="ds-grid-1-1 ds-admin-section">
        <Card title={t("admin.engine.tableCounts")} count={counts.length} flush>
          <KV rows={counts.map(([k, v]) => [k, fmt(v)])} />
        </Card>
        <Card title={t("admin.engine.graphStats")} count={graph.length} flush>
          <KV rows={graph.map(([k, v]) => [k, fmtAny(v)])} />
        </Card>
      </div>

      <Card title={t("admin.engine.scenarios")} count={data.scenarios?.length ?? 0} flush className="ds-admin-section">
        <ListView<Scenario>
          rowKey="sid"
          size="small"
          dataSource={data.scenarios ?? []}
          pagination={false}
          columns={[
            { title: t("admin.engine.cols.sid"), dataIndex: "sid", width: 70, render: (v: string) => <code style={{ fontSize: 12 }}>{v}</code> },
            {
              title: t("admin.engine.cols.name"),
              dataIndex: "name",
              render: (_: unknown, s) => (
                <span style={{ display: "inline-flex", gap: 8, alignItems: "center" }}>
                  <Link to={`/scenarios/${encodeURIComponent(s.sid)}`}>{scenarioLabel(s)}</Link>
                  {s.parent === null ? <StatusBadge kind="base" /> : s.status ? <StatusBadge kind={s.status === "committed" ? "committed" : "active"} /> : null}
                </span>
              ),
            },
            {
              title: t("admin.engine.cols.owner"),
              dataIndex: "owner",
              width: 120,
              render: (v: string, s) => (s.parent === null ? <span className="muted">{t("admin.common.system")}</span> : v || "—"),
            },
            { title: t("admin.engine.cols.changes"), dataIndex: "changes", width: 80, align: "right", className: "num", render: (v: number) => fmt(v ?? 0) },
            { title: t("admin.engine.cols.deltaCells"), dataIndex: "delta_cells", width: 110, align: "right", className: "num", render: (v: number) => fmt(v ?? 0) },
            { title: t("admin.engine.cols.memKb"), dataIndex: "mem_kb", width: 110, align: "right", className: "num", render: (v: number) => fmt(v ?? 0) },
            {
              title: t("admin.engine.cols.lastRecompute"),
              dataIndex: "last_recompute",
              render: (r: Scenario["last_recompute"]) =>
                r ? (
                  <span className="num">{t("admin.engine.recomputeFmt", { mode: r.mode ?? "—", nodes: fmt(r.recomputed ?? 0), ms: fmtMs(r.ms) })}</span>
                ) : (
                  dash
                ),
            },
            { title: t("admin.engine.cols.updated"), dataIndex: "updated_at", width: 150, render: (v: string) => fmtTime(v) || dash },
          ]}
        />
      </Card>

      <Card
        title={t("admin.engine.persistence.title")}
        flush
        className="ds-admin-section"
        extra={
          p ? (
            p.db_ok ? (
              <span style={{ color: "var(--ds-success)", fontSize: 12 }}>{t("admin.engine.persistence.dbOk")}</span>
            ) : (
              <span style={{ color: "var(--ds-error)", fontSize: 12 }}>{t("admin.engine.persistence.dbBad")}</span>
            )
          ) : null
        }
      >
        {!p ? (
          <div className="muted" style={{ padding: 16 }}>{t("admin.engine.persistence.missing")}</div>
        ) : (
          <div className="ds-grid-1-1" style={{ gap: 0 }}>
            <KV
              rows={[
                [t("admin.engine.persistence.file"), <code style={{ fontSize: 12 }}>{p.path}</code>],
                [t("admin.engine.persistence.size"), fmtBytes(p.size_bytes)],
                [t("admin.engine.persistence.journal"), p.journal_mode || "—"],
                [t("admin.engine.persistence.dbAvailable"), <YesNo v={p.db_ok} />],
                [t("admin.engine.persistence.autoload"), <YesNo v={p.autoload} />],
              ]}
            />
            <KV
              rows={[
                [t("admin.engine.persistence.loads"), fmt(p.counts?.loads ?? 0)],
                [t("admin.engine.persistence.scenarioRows"), fmt(p.counts?.scenarios ?? 0)],
                [t("admin.engine.persistence.events"), fmt(p.counts?.events ?? 0)],
                [t("admin.engine.persistence.auditRows"), fmt(p.counts?.audit ?? 0)],
                [
                  t("admin.engine.persistence.lastLoad"),
                  p.last_load ? (
                    <span>
                      {t("admin.engine.persistence.lastLoadFmt", {
                        id: p.last_load.id,
                        preset: p.last_load.preset,
                        time: fmtTime(p.last_load.loaded_at) || "—",
                        by: p.last_load.by || t("admin.common.system"),
                      })}
                    </span>
                  ) : (
                    <span className="muted">{t("admin.engine.persistence.lastLoadNone")}</span>
                  ),
                ],
              ]}
            />
          </div>
        )}
      </Card>

      <div className="ds-grid-1-1">
        <Card title={t("admin.engine.controlFile.title")} flush>
          <KV
            rows={[
              [t("admin.engine.controlFile.saved"), <YesNo v={data.control?.exists} />],
              [t("admin.engine.controlFile.path"), <code style={{ fontSize: 12 }}>{data.control?.path ?? "—"}</code>],
              [t("admin.engine.controlFile.lastSaved"), fmtTime(data.control?.saved_at) || "—"],
              [t("admin.engine.controlFile.rows"), fmt(data.control?.rows ?? 0)],
              [t("admin.engine.controlFile.tables"), (data.control?.tables ?? []).join(", ") || "—"],
              ...(data.control?.error
                ? ([[t("admin.engine.controlFile.error"), <span style={{ color: "var(--ds-error)" }}>{data.control.error}</span>]] as [string, ReactNode][])
                : []),
            ]}
          />
        </Card>
        <Card title={t("admin.engine.workbooksFile.title")} flush>
          <KV
            rows={[
              [t("admin.engine.workbooksFile.saved"), <YesNo v={data.workbooks_file?.exists} />],
              [t("admin.engine.workbooksFile.path"), <code style={{ fontSize: 12 }}>{data.workbooks_file?.path ?? "—"}</code>],
              [t("admin.engine.workbooksFile.lastSaved"), fmtTime(data.workbooks_file?.saved_at) || "—"],
            ]}
          />
        </Card>
      </div>
    </div>
  );
}
