/* All scenarios as a Lightning list view: search, "New scenario", and a row
 * per scenario with its owner, parent, status, change count and a quick
 * "Set current" action. `?new=1` opens the create modal straight away.
 */
import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Button, Input, Tag } from "antd";
import { DiffOutlined, PlusOutlined, ReloadOutlined, SearchOutlined } from "@ant-design/icons";
import type { Scenario } from "../../api";
import { fmtTime, scenarioLabel, useScenario } from "../../app/scenario";
import { EmptyState, ListView, PageHeader, StatusBadge, fmt } from "../../components";
import NewScenarioModal from "./NewScenarioModal";

export default function ScenarioList() {
  const { t } = useTranslation("pages");
  const { scenarios, sid, setSid, byId, loaded, refresh } = useScenario();
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const [q, setQ] = useState("");
  const [newOpen, setNewOpen] = useState(params.get("new") === "1");
  const [refreshing, setRefreshing] = useState(false);

  // A deep link with ?new=1 opens the modal once, then drops the flag.
  useEffect(() => {
    if (params.get("new") === "1") {
      setNewOpen(true);
      const next = new URLSearchParams(params);
      next.delete("new");
      setParams(next, { replace: true });
    }
  }, [params, setParams]);

  const rows = useMemo(() => {
    const needle = q.trim().toLowerCase();
    const sorted = [...scenarios].sort((a, b) => {
      if (a.parent === null) return -1;
      if (b.parent === null) return 1;
      return (b.updated_at ?? "").localeCompare(a.updated_at ?? "");
    });
    if (!needle) return sorted;
    return sorted.filter((s) =>
      `${scenarioLabel(s)} ${s.owner} ${s.sid} ${s.description ?? ""}`.toLowerCase().includes(needle),
    );
  }, [scenarios, q]);

  const doRefresh = async () => {
    setRefreshing(true);
    try {
      await refresh();
    } finally {
      setRefreshing(false);
    }
  };

  const dash = <span className="muted">—</span>;

  return (
    <div className="ds-page">
      <PageHeader
        kind="scenario"
        object={t("scenarios.object")}
        title={t("scenarios.title")}
        meta={t("scenarios.meta", { count: scenarios.length })}
        actions={
          <>
            <Button icon={<ReloadOutlined />} onClick={doRefresh} loading={refreshing}>
              {t("scenarios.refresh")}
            </Button>
            <Button
              icon={<DiffOutlined />}
              disabled={!loaded}
              onClick={() => navigate(`/scenarios/compare?a=${encodeURIComponent(sid)}&b=${encodeURIComponent(byId(sid)?.parent ?? "s0")}`)}
            >
              {t("compare.action")}
            </Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setNewOpen(true)} disabled={!loaded}>
              {t("scenarios.new")}
            </Button>
          </>
        }
      >
        <div className="ds-toolbar" style={{ marginTop: 12 }}>
          <Input
            allowClear
            prefix={<SearchOutlined style={{ color: "var(--ds-muted)" }} />}
            placeholder={t("scenarios.searchPlaceholder")}
            value={q}
            onChange={(e) => setQ(e.target.value)}
            style={{ maxWidth: 360 }}
          />
          <span className="ds-toolbar__spacer" />
          {q ? <span className="muted">{t("scenarios.matches", { count: rows.length })}</span> : null}
        </div>
      </PageHeader>

      <div className="ds-card">
        {!loaded ? (
          <EmptyState title={t("scenarios.notLoaded")} text={t("scenarios.notLoadedText")} />
        ) : rows.length === 0 ? (
          <EmptyState title={t("scenarios.noMatch")} text={t("scenarios.noMatchText")} />
        ) : (
          <ListView<Scenario>
            rowKey="sid"
            dataSource={rows}
            columns={[
              {
                title: t("scenarios.cols.name"),
                dataIndex: "name",
                render: (_: unknown, s) => (
                  <span style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
                    <Link to={`/scenarios/${encodeURIComponent(s.sid)}`}>{scenarioLabel(s)}</Link>
                    {s.parent === null ? <StatusBadge kind="base" /> : null}
                  </span>
                ),
              },
              {
                title: t("scenarios.cols.status"),
                dataIndex: "status",
                width: 110,
                render: (_: unknown, s) => (s.parent === null ? dash : <StatusBadge kind={s.status === "committed" ? "committed" : "active"} />),
              },
              {
                title: t("scenarios.cols.owner"),
                dataIndex: "owner",
                width: 140,
                render: (v: string, s) => (s.parent === null ? <span className="muted">{t("scenarios.system")}</span> : v || "—"),
              },
              {
                title: t("scenarios.cols.parent"),
                dataIndex: "parent",
                width: 180,
                render: (p: string | null) => (p ? <Link to={`/scenarios/${encodeURIComponent(p)}`}>{scenarioLabel(byId(p), p)}</Link> : dash),
              },
              {
                title: t("scenarios.cols.changes"),
                dataIndex: "changes",
                width: 90,
                align: "right",
                className: "num",
                render: (v: number, s) => (s.parent === null ? dash : fmt(v ?? 0)),
              },
              {
                title: t("scenarios.cols.updated"),
                dataIndex: "updated_at",
                width: 150,
                render: (v: string) => fmtTime(v) || dash,
              },
              {
                title: t("scenarios.cols.actions"),
                key: "actions",
                width: 200,
                render: (_: unknown, s) => (
                  <span style={{ display: "inline-flex", gap: 6, alignItems: "center" }}>
                    {s.sid === sid ? (
                      <Tag color="blue" bordered={false} style={{ marginInlineEnd: 0 }}>
                        {t("scenarios.current")}
                      </Tag>
                    ) : (
                      <Button size="small" onClick={() => setSid(s.sid)}>
                        {t("scenarios.setCurrent")}
                      </Button>
                    )}
                    {s.parent !== null ? (
                      <Link to={`/scenarios/compare?a=${encodeURIComponent(s.sid)}&b=${encodeURIComponent(s.parent)}`}>{t("compare.action")}</Link>
                    ) : null}
                  </span>
                ),
              },
            ]}
          />
        )}
      </div>

      <NewScenarioModal open={newOpen} onClose={() => setNewOpen(false)} />
    </div>
  );
}
