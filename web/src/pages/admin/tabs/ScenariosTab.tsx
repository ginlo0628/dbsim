/* Scenario overview — every scenario from the event log (v9), filtered by
 * lifecycle status and load generation, joined with what is currently in
 * memory for the "current" tag, memory/delta figures and the admin discard
 * action. Rows that are no longer in memory are muted and tagged.
 */
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { App as AntApp, Button, Popconfirm, Select, Tag } from "antd";
import { ReloadOutlined } from "@ant-design/icons";
import { api, errorText, type AdminScenario, type LoadScope, type Scenario, type ScenarioLifecycle } from "../../../api";
import { BASE_SID, fmtTime, scenarioLabel, useScenario } from "../../../app/scenario";
import { Card, EmptyState, ListView, StatusBadge, fmt } from "../../../components";
import { GenerationSwitch, LIFECYCLES, LifecycleBadge, LoadError, Stat, useLoad } from "./common";

type StatusFilter = ScenarioLifecycle | "all";

export default function ScenariosTab() {
  const { t } = useTranslation("pages");
  const { t: tc } = useTranslation("common");
  const { scenarios, sid, setSid, refresh, bump, byId, loaded } = useScenario();
  const { message } = AntApp.useApp();
  const [status, setStatus] = useState<StatusFilter>("all");
  const [load, setLoad] = useState<LoadScope>("current");
  const [busy, setBusy] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const { data, err, busy: loading, reload } = useLoad((s) => api.adminScenarios({ status, load }, s), [status, load]);

  const live = useMemo(() => new Map(scenarios.map((s) => [s.sid, s])), [scenarios]);

  const rows = useMemo(() => {
    const list = data?.scenarios ?? [];
    return [...list].sort((a, b) => {
      if (a.in_memory !== b.in_memory) return a.in_memory ? -1 : 1;
      return (b.updated_at ?? "").localeCompare(a.updated_at ?? "");
    });
  }, [data]);

  const branches = scenarios.filter((s) => s.parent !== null);
  const totalMem = branches.reduce((n, s) => n + (s.mem_kb ?? 0), 0);
  const totalCells = branches.reduce((n, s) => n + (s.delta_cells ?? 0), 0);
  const owners = new Set(branches.map((s) => s.owner)).size;
  const notInMemory = rows.filter((r) => !r.in_memory).length;
  const dash = <span className="muted">—</span>;

  const statusOptions: { value: StatusFilter; label: string }[] = [
    { value: "all", label: t("admin.scenarios.allStatuses") },
    ...LIFECYCLES.map((k) => ({ value: k, label: tc(`status.${k}`) })),
  ];

  const doRefresh = async () => {
    setRefreshing(true);
    try {
      await refresh();
      reload();
    } finally {
      setRefreshing(false);
    }
  };

  const discard = async (r: AdminScenario, mem: Scenario | undefined) => {
    setBusy(r.sid);
    try {
      await api.deleteScenario(r.sid);
      if (sid === r.sid) setSid(BASE_SID);
      await refresh();
      bump();
      reload();
      message.success(t("admin.scenarios.discarded", { name: mem?.name ?? r.name }));
    } catch (e) {
      message.error(errorText(e, t("admin.scenarios.discardFailed")));
    } finally {
      setBusy(null);
    }
  };

  const showGen = load === "all";

  return (
    <div>
      <div className="ds-stats">
        <Stat label={t("admin.scenarios.stats.branches")} value={fmt(branches.length)} hint={t("admin.scenarios.stats.branchesHint")} />
        <Stat label={t("admin.scenarios.stats.planners")} value={fmt(owners)} hint={t("admin.scenarios.stats.plannersHint")} />
        <Stat label={t("admin.scenarios.stats.deltaCells")} value={fmt(totalCells)} hint={t("admin.scenarios.stats.deltaCellsHint")} />
        <Stat label={t("admin.scenarios.stats.branchMem")} value={fmt(Math.round(totalMem))} unit="KB" hint={t("admin.scenarios.stats.branchMemHint")} />
        <Stat
          label={t("admin.scenarios.stats.history")}
          value={data ? fmt(rows.length) : "–"}
          hint={data ? t("admin.scenarios.stats.historyHint", { count: notInMemory }) : t("admin.common.loading")}
        />
      </div>

      <Card
        title={t("admin.scenarios.title")}
        count={data ? rows.length : undefined}
        flush
        extra={
          <span className="ds-toolbar">
            <Select<StatusFilter> size="small" value={status} onChange={setStatus} options={statusOptions} style={{ width: 130 }} />
            <GenerationSwitch value={load} onChange={setLoad} />
            <Button size="small" icon={<ReloadOutlined />} onClick={doRefresh} loading={refreshing || loading}>
              {t("admin.common.refresh")}
            </Button>
          </span>
        }
      >
        {err && !data ? (
          <div style={{ padding: 16 }}>
            <LoadError err={err} onRetry={reload} />
          </div>
        ) : !loaded && rows.length === 0 ? (
          <EmptyState title={t("admin.scenarios.notLoaded")} text={t("admin.scenarios.notLoadedText")} />
        ) : data && rows.length === 0 ? (
          <EmptyState title={t("admin.scenarios.noMatch")} text={load === "current" ? t("admin.scenarios.noMatchHintCurrent") : t("admin.scenarios.noMatchHintAll")} />
        ) : (
          <ListView<AdminScenario>
            rowKey={(r) => `${r.load_id}-${r.sid}-${r.id}`}
            size="small"
            loading={loading}
            dataSource={rows}
            rowClassName={(r) => (r.in_memory ? "" : "ds-row-muted")}
            scroll={{ x: 1200 }}
            columns={[
              { title: t("admin.scenarios.cols.sid"), dataIndex: "sid", width: 70, render: (v: string) => <code style={{ fontSize: 12 }}>{v}</code> },
              {
                title: t("admin.scenarios.cols.name"),
                dataIndex: "name",
                width: 280,
                render: (_: unknown, r) => {
                  const mem = live.get(r.sid);
                  return (
                    <span style={{ display: "inline-flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                      {r.in_memory && mem ? (
                        <Link to={`/scenarios/${encodeURIComponent(r.sid)}`}>{scenarioLabel(mem)}</Link>
                      ) : (
                        <span title={r.description || undefined}>{r.parent === null ? tc("scenario.base") : r.name}</span>
                      )}
                      {r.parent === null ? <StatusBadge kind="base" /> : null}
                      {r.in_memory && r.sid === sid ? (
                        <Tag color="blue" bordered={false} style={{ marginInlineEnd: 0 }}>
                          {t("admin.scenarios.currentTag")}
                        </Tag>
                      ) : null}
                      {!r.in_memory ? (
                        <Tag bordered={false} style={{ marginInlineEnd: 0, color: "var(--ds-muted)" }}>
                          {t("admin.scenarios.notInMemory")}
                        </Tag>
                      ) : null}
                    </span>
                  );
                },
              },
              {
                title: t("admin.scenarios.cols.owner"),
                dataIndex: "owner",
                width: 110,
                render: (v: string, r) => (r.parent === null ? <span className="muted">{t("admin.common.system")}</span> : v || "—"),
              },
              { title: t("admin.scenarios.cols.status"), dataIndex: "status", width: 110, render: (s: ScenarioLifecycle) => <LifecycleBadge status={s} /> },
              {
                title: t("admin.scenarios.cols.parent"),
                dataIndex: "parent",
                width: 150,
                render: (p: string | null) => {
                  if (!p) return dash;
                  const mem = byId(p);
                  return mem ? <Link to={`/scenarios/${encodeURIComponent(p)}`}>{scenarioLabel(mem)}</Link> : <code style={{ fontSize: 12 }}>{p}</code>;
                },
              },
              {
                title: t("admin.scenarios.cols.changes"),
                dataIndex: "changes",
                width: 90,
                align: "right",
                className: "num",
                render: (v: number, r) => (r.parent === null ? "—" : fmt(v ?? 0)),
              },
              {
                title: t("admin.scenarios.cols.deltaCells"),
                key: "delta_cells",
                width: 110,
                align: "right",
                className: "num",
                render: (_: unknown, r) => (r.in_memory ? fmt(live.get(r.sid)?.delta_cells ?? 0) : dash),
              },
              {
                title: t("admin.scenarios.cols.memKb"),
                key: "mem_kb",
                width: 110,
                align: "right",
                className: "num",
                render: (_: unknown, r) => (r.in_memory ? fmt(live.get(r.sid)?.mem_kb ?? 0) : dash),
              },
              { title: t("admin.scenarios.cols.created"), dataIndex: "created_at", width: 150, render: (v: string) => fmtTime(v) || dash },
              { title: t("admin.scenarios.cols.updated"), dataIndex: "updated_at", width: 150, render: (v: string) => fmtTime(v) || dash },
              {
                title: t("admin.scenarios.cols.ended"),
                key: "ended",
                width: 160,
                render: (_: unknown, r) =>
                  r.status === "committed" && r.committed_at ? (
                    <span title={tc("status.committed")}>{fmtTime(r.committed_at)}</span>
                  ) : r.status === "discarded" && r.discarded_at ? (
                    <span title={tc("status.discarded")}>{fmtTime(r.discarded_at)}</span>
                  ) : (
                    dash
                  ),
              },
              ...(showGen
                ? [
                    {
                      title: t("admin.common.generation"),
                      key: "gen",
                      width: 120,
                      render: (_: unknown, r: AdminScenario) => (
                        <span className="num">
                          #{r.load_id} <span className="muted">{r.preset}</span>
                        </span>
                      ),
                    },
                  ]
                : []),
              {
                title: t("admin.scenarios.cols.actions"),
                key: "actions",
                width: 100,
                fixed: "right",
                render: (_: unknown, r) => {
                  if (!r.in_memory || r.parent === null || (r.status !== "active" && r.status !== "committed")) return null;
                  const mem = live.get(r.sid);
                  const kids = mem?.children?.length ?? 0;
                  const name = mem?.name ?? r.name;
                  return (
                    <Popconfirm
                      title={t("admin.scenarios.discardConfirm.title", { name })}
                      description={
                        kids
                          ? t("admin.scenarios.discardConfirm.withChildren", { count: kids, owner: r.owner })
                          : t("admin.scenarios.discardConfirm.text", { owner: r.owner })
                      }
                      okText={t("admin.scenarios.discardConfirm.ok")}
                      okButtonProps={{ danger: true }}
                      cancelText={t("admin.common.cancel")}
                      onConfirm={() => discard(r, mem)}
                    >
                      <Button size="small" danger loading={busy === r.sid}>
                        {t("admin.scenarios.discardButton")}
                      </Button>
                    </Popconfirm>
                  );
                },
              },
            ]}
          />
        )}
      </Card>
    </div>
  );
}
