/* Home — greeting, the current scenario and its four KPIs against the base,
 * the worst late nodes, my scenarios, recently used workbooks/dashboards and
 * quick actions. Refetches whenever the current scenario or its version changes.
 */
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Alert, Button, List, Spin, Tag } from "antd";
import { api, errorText, isAbort, type Kpis, type Scenario, type Workbook } from "../api";
import { useAuth } from "../app/auth";
import { BASE_SID, fmtTime, scenarioLabel, useScenario } from "../app/scenario";
import { OBJECT_COLOR } from "../app/theme";
import { Card, EmptyState, KpiTile, Lamp, ListView, PageHeader, StatusBadge, fmt } from "../components";
import { localeTag } from "../i18n";
import NewScenarioModal from "./scenarios/NewScenarioModal";

function greetingSlot(d = new Date()): "night" | "morning" | "afternoon" | "evening" {
  const h = d.getHours();
  if (h < 5) return "night";
  if (h < 12) return "morning";
  if (h < 18) return "afternoon";
  return "evening";
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="ds-highlight">
      <div className="ds-highlight__label">{label}</div>
      <div className="ds-highlight__value">{children}</div>
    </div>
  );
}

export default function Home() {
  const { t } = useTranslation("pages");
  const { user } = useAuth();
  const { sid, current, isBase, loaded, version, scenarios, byId, setSid } = useScenario();
  const nav = useNavigate();
  // KPIs are stored with the sid they were fetched for, so switching the
  // scenario in the header never shows the previous scenario's numbers.
  const [kpiState, setKpiState] = useState<{ sid: string; data: Kpis } | null>(null);
  const [kpiErr, setKpiErr] = useState<string | null>(null);
  const [kpiBusy, setKpiBusy] = useState(false);
  const [books, setBooks] = useState<Workbook[]>([]);
  const [newOpen, setNewOpen] = useState(false);
  const kpis = kpiState && kpiState.sid === sid ? kpiState.data : null;

  // KPIs of the current scenario, compared with the base when it is a branch.
  useEffect(() => {
    if (!loaded) return;
    const ac = new AbortController();
    setKpiBusy(true);
    setKpiErr(null);
    api
      .kpis(sid, isBase ? undefined : BASE_SID, ac.signal)
      .then((k) => {
        setKpiState({ sid, data: k });
        setKpiErr(null);
      })
      .catch((e) => {
        if (isAbort(e)) return;
        setKpiErr(errorText(e, t("home.kpiError")));
      })
      .finally(() => {
        if (!ac.signal.aborted) setKpiBusy(false);
      });
    return () => ac.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sid, isBase, loaded, version]);

  useEffect(() => {
    const ac = new AbortController();
    api
      .workbooks(ac.signal)
      .then((w) => setBooks(w.workbooks))
      .catch(() => {
        /* the card simply stays empty */
      });
    return () => ac.abort();
  }, [version]);

  const mine = useMemo(() => {
    const u = user?.username ?? "";
    return scenarios
      .filter((s) => s.parent !== null && s.owner === u)
      .sort((a, b) => {
        if (a.status !== b.status) return a.status === "active" ? -1 : 1;
        return (b.updated_at ?? "").localeCompare(a.updated_at ?? "");
      });
  }, [scenarios, user]);

  const recent = useMemo(
    () => [...books].sort((a, b) => (b.updated_at ?? "").localeCompare(a.updated_at ?? "")).slice(0, 8),
    [books],
  );

  const label = scenarioLabel(current, sid);
  const parentSid = current?.parent ?? null;
  const parentLabel = parentSid ? scenarioLabel(byId(parentSid), parentSid) : null;
  const vsLabel = t("home.kpi.vsBase");
  const today = new Intl.DateTimeFormat(localeTag(), { dateStyle: "full" }).format(new Date());
  const dash = "—";

  return (
    <div className="ds-page">
      <PageHeader
        kind="home"
        object={t("home.object")}
        title={t("home.title", { greeting: t(`home.greeting.${greetingSlot()}`), name: user?.name || user?.username || "" })}
        meta={t("home.meta", { date: today })}
        actions={
          <>
            <Button type="primary" onClick={() => setNewOpen(true)} disabled={!loaded}>
              {t("home.actions.newScenario")}
            </Button>
            <Button onClick={() => nav("/workbooks")}>{t("home.actions.openWorkbooks")}</Button>
            <Button onClick={() => nav("/dashboards")}>{t("home.actions.dashboards")}</Button>
          </>
        }
      />

      <div className="ds-kpis" style={{ marginBottom: 12 }}>
        <KpiTile label={t("home.kpi.lateOrders")} value={kpis?.late_orders} vs={kpis?.vs?.late_orders} vsLabel={vsLabel} />
        <KpiTile label={t("home.kpi.lateNodes")} value={kpis?.late_nodes} vs={kpis?.vs?.late_nodes} vsLabel={vsLabel} />
        <KpiTile label={t("home.kpi.shortageNodes")} value={kpis?.shortage_nodes} vs={kpis?.vs?.shortage_nodes} vsLabel={vsLabel} />
        <KpiTile label={t("home.kpi.overCeiling")} value={kpis?.over_ceiling_rows} vs={kpis?.vs?.over_ceiling_rows} vsLabel={vsLabel} />
      </div>
      {kpiErr ? <Alert type="warning" showIcon message={kpiErr} style={{ marginBottom: 12 }} /> : null}

      <div className="ds-grid-2-1">
        <div className="ds-stack">
          <Card
            title={t("home.current.title")}
            extra={
              loaded ? (
                <>
                  <Link to={`/scenarios/${encodeURIComponent(sid)}`}>{t("home.current.viewRecord")}</Link>
                  {isBase ? (
                    <Button size="small" type="primary" style={{ marginLeft: 8 }} onClick={() => setNewOpen(true)}>
                      {t("home.current.branch")}
                    </Button>
                  ) : null}
                </>
              ) : null
            }
          >
            {!loaded ? (
              <EmptyState title={t("home.current.notLoaded")} text={t("home.current.notLoadedText")} />
            ) : (
              <>
                <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 12 }}>
                  <Link to={`/scenarios/${encodeURIComponent(sid)}`} style={{ fontSize: 16, fontWeight: 700 }}>
                    {label}
                  </Link>
                  <StatusBadge kind={isBase ? "base" : current?.status === "committed" ? "committed" : "active"} />
                </div>
                <div style={{ display: "flex", flexWrap: "wrap", gap: "8px 32px" }}>
                  <Field label={t("home.current.owner")}>{isBase ? t("home.current.system") : current?.owner || dash}</Field>
                  <Field label={t("home.current.changes")}>{isBase ? dash : fmt(current?.changes ?? 0)}</Field>
                  {parentSid && parentLabel ? (
                    <Field label={t("home.current.parent")}>
                      <Link to={`/scenarios/${encodeURIComponent(parentSid)}`}>{parentLabel}</Link>
                    </Field>
                  ) : null}
                  <Field label={t("home.current.updated")}>{isBase ? dash : fmtTime(current?.updated_at) || dash}</Field>
                </div>
                {isBase ? (
                  <div className="muted" style={{ marginTop: 12 }}>
                    {t("home.current.baseHint")}
                  </div>
                ) : null}
              </>
            )}
          </Card>

          <Card title={t("home.worstLate.title")} count={kpis?.top_late.length} flush>
            {kpiBusy && !kpis ? (
              <div style={{ padding: 24, textAlign: "center" }}>
                <Spin />
              </div>
            ) : !kpis || kpis.top_late.length === 0 ? (
              <EmptyState title={t("home.worstLate.none")} text={t("home.worstLate.noneText")} icon="✓" />
            ) : (
              <ListView
                rowKey="node"
                size="small"
                pagination={false}
                dataSource={kpis.top_late}
                columns={[
                  { title: t("home.worstLate.cols.node"), dataIndex: "node", render: (v: string) => <span style={{ fontWeight: 600 }}>{v}</span> },
                  { title: t("home.worstLate.cols.part"), dataIndex: "part" },
                  { title: t("home.worstLate.cols.site"), dataIndex: "site" },
                  { title: t("home.worstLate.cols.late"), dataIndex: "late_days", render: (d: number) => <Lamp days={d} /> },
                  { title: t("home.worstLate.cols.orders"), dataIndex: "orders", align: "right", className: "num", render: (v: number) => fmt(v) },
                ]}
              />
            )}
          </Card>
        </div>

        <div className="ds-stack">
          <Card
            title={t("home.mine.title")}
            count={mine.length}
            flush
            extra={<Link to="/scenarios">{t("home.mine.all")}</Link>}
            foot={
              <a
                href="#new"
                onClick={(e) => {
                  e.preventDefault();
                  setNewOpen(true);
                }}
              >
                {t("home.mine.add")}
              </a>
            }
          >
            {mine.length === 0 ? (
              <EmptyState title={t("home.mine.empty")} text={t("home.mine.emptyText")} />
            ) : (
              <List<Scenario>
                size="small"
                dataSource={mine}
                renderItem={(s) => (
                  <List.Item
                    style={{ padding: "8px 16px" }}
                    actions={[
                      s.sid === sid ? (
                        <Tag key="cur" color="blue" bordered={false}>
                          {t("home.mine.current")}
                        </Tag>
                      ) : (
                        <a key="use" onClick={() => setSid(s.sid)}>
                          {t("home.mine.setCurrent")}
                        </a>
                      ),
                    ]}
                  >
                    <List.Item.Meta
                      title={<Link to={`/scenarios/${encodeURIComponent(s.sid)}`}>{s.name}</Link>}
                      description={
                        <span style={{ display: "inline-flex", gap: 8, alignItems: "center" }}>
                          <StatusBadge kind={s.status === "committed" ? "committed" : "active"} />
                          <span>{t("home.mine.changes", { count: s.changes ?? 0 })}</span>
                          <span>· {fmtTime(s.updated_at)}</span>
                        </span>
                      }
                    />
                  </List.Item>
                )}
              />
            )}
          </Card>

          <Card title={t("home.recent.title")} count={recent.length} flush>
            {recent.length === 0 ? (
              <EmptyState title={t("home.recent.empty")} />
            ) : (
              <List<Workbook>
                size="small"
                dataSource={recent}
                renderItem={(w) => {
                  const isDash = w.kind === "dashboard";
                  const to = `${isDash ? "/dashboards" : "/workbooks"}/${encodeURIComponent(w.id)}`;
                  const kind = isDash ? t("home.recent.dashboard") : t("home.recent.workbook");
                  const owner = w.owner === "system" ? t("home.recent.systemDefault") : w.owner;
                  return (
                    <List.Item style={{ padding: "8px 16px" }}>
                      <List.Item.Meta
                        avatar={
                          <span
                            aria-hidden="true"
                            style={{
                              width: 28,
                              height: 28,
                              borderRadius: 6,
                              background: isDash ? OBJECT_COLOR.dashboard : OBJECT_COLOR.workbook,
                              color: "#fff",
                              display: "grid",
                              placeItems: "center",
                              fontSize: 14,
                            }}
                          >
                            {isDash ? "◪" : "▦"}
                          </span>
                        }
                        title={<Link to={to}>{w.name}</Link>}
                        description={`${kind} · ${owner}${w.updated_at ? ` · ${fmtTime(w.updated_at)}` : ""}`}
                      />
                    </List.Item>
                  );
                }}
              />
            )}
          </Card>
        </div>
      </div>

      <NewScenarioModal open={newOpen} onClose={() => setNewOpen(false)} />
    </div>
  );
}
