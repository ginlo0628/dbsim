/* Scenario record page — Lightning record layout: header with highlights
 * and actions, 2/3 tabs (Summary / Change log / Workbooks) and 1/3 related
 * cards (Child scenarios / Description). The base scenario is read-only
 * here: no commit, discard or edit.
 */
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Alert, App as AntApp, Button, Form, Input, List, Modal, Popconfirm, Spin, Tabs, Tag, Tooltip } from "antd";
import {
  api,
  ApiError,
  errorText,
  isAbort,
  type ChangeLogEntry,
  type Kpis,
  type Scenario,
  type Workbook,
} from "../../api";
import { useAuth } from "../../app/auth";
import { BASE_SID, fmtTime, scenarioLabel, useScenario } from "../../app/scenario";
import { Card, EmptyState, KpiTile, Lamp, ListView, PageHeader, StatusBadge, fmt } from "../../components";
import i18n from "../../i18n";
import NewScenarioModal from "./NewScenarioModal";
import UpdateModal from "./UpdateModal";

function fmtVal(v: unknown): string {
  if (v === null || v === undefined || v === "") return i18n.t("pages:record.changes.emptyValue");
  if (typeof v === "number") return fmt(v);
  return String(v);
}

function Centered({ children }: { children: ReactNode }) {
  return <div style={{ padding: 32, textAlign: "center" }}>{children}</div>;
}

// --------------------------------------------------------------- Summary

function SummaryTab({ rec, version }: { rec: Scenario; version: number }) {
  const { t } = useTranslation("pages");
  const { byId } = useScenario();
  const [kpis, setKpis] = useState<Kpis | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(true);
  const parent = rec.parent ?? undefined;
  const parentLabel = parent ? scenarioLabel(byId(parent), parent) : null;

  useEffect(() => {
    const ac = new AbortController();
    setBusy(true);
    api
      .kpis(rec.sid, parent, ac.signal)
      .then((k) => {
        setKpis(k);
        setErr(null);
      })
      .catch((e) => {
        if (!isAbort(e)) setErr(errorText(e, t("record.summary.kpiError")));
      })
      .finally(() => {
        if (!ac.signal.aborted) setBusy(false);
      });
    return () => ac.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rec.sid, parent, version]);

  if (busy && !kpis) {
    return (
      <Centered>
        <Spin />
      </Centered>
    );
  }
  if (err && !kpis) return <Alert type="warning" showIcon message={err} />;
  const vsLabel = parentLabel ? t("record.summary.vsParent", { parent: parentLabel }) : undefined;
  return (
    <div className="ds-stack">
      {parentLabel ? <div className="muted">{t("record.summary.compareNote", { parent: parentLabel })}</div> : null}
      <div className="ds-kpis">
        <KpiTile label={t("home.kpi.lateOrders")} value={kpis?.late_orders} vs={kpis?.vs?.late_orders} vsLabel={vsLabel} />
        <KpiTile label={t("home.kpi.lateNodes")} value={kpis?.late_nodes} vs={kpis?.vs?.late_nodes} vsLabel={vsLabel} />
        <KpiTile label={t("home.kpi.shortageNodes")} value={kpis?.shortage_nodes} vs={kpis?.vs?.shortage_nodes} vsLabel={vsLabel} />
        <KpiTile label={t("home.kpi.overCeiling")} value={kpis?.over_ceiling_rows} vs={kpis?.vs?.over_ceiling_rows} vsLabel={vsLabel} />
      </div>
      <Card title={t("home.worstLate.title")} count={kpis?.top_late.length ?? 0} flush>
        {!kpis || kpis.top_late.length === 0 ? (
          <EmptyState title={t("home.worstLate.none")} text={t("record.summary.noneText")} />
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
  );
}

// ------------------------------------------------------------ Change log

function ChangesTab({ sid, version }: { sid: string; version: number }) {
  const { t } = useTranslation("pages");
  const [rows, setRows] = useState<ChangeLogEntry[] | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    const ac = new AbortController();
    api
      .changes(sid, 200, ac.signal)
      .then((o) => {
        setRows(o.changes);
        setErr(null);
      })
      .catch((e) => {
        if (!isAbort(e)) setErr(errorText(e, t("record.changes.loadError")));
      });
    return () => ac.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sid, version]);

  if (err) return <Alert type="warning" showIcon message={err} />;
  if (!rows) {
    return (
      <Centered>
        <Spin />
      </Centered>
    );
  }
  if (rows.length === 0) return <EmptyState title={t("record.changes.empty")} text={t("record.changes.emptyText")} />;
  return (
    <ListView<ChangeLogEntry>
      rowKey={(r, i) => `${r.ts}-${r.table}-${r.key}-${r.col}-${i ?? 0}`}
      size="small"
      dataSource={rows}
      pagination={{ pageSize: 25, showSizeChanger: false, hideOnSinglePage: true, size: "small" }}
      columns={[
        { title: t("record.changes.cols.time"), dataIndex: "ts", width: 150, render: (v: string) => fmtTime(v) },
        { title: t("record.changes.cols.user"), dataIndex: "user", width: 110 },
        { title: t("record.changes.cols.table"), dataIndex: "table", width: 150 },
        { title: t("record.changes.cols.key"), dataIndex: "key", width: 160, render: (v: string) => <code style={{ fontSize: 12 }}>{v}</code> },
        { title: t("record.changes.cols.column"), dataIndex: "col", width: 130 },
        {
          title: t("record.changes.cols.diff"),
          key: "diff",
          render: (_: unknown, r) => (
            <span className="num">
              <span className="muted">{fmtVal(r.before)}</span> → <span style={{ fontWeight: 600 }}>{fmtVal(r.after)}</span>
            </span>
          ),
        },
      ]}
    />
  );
}

// ------------------------------------------------------------- Workbooks

function WorkbooksTab({ sid }: { sid: string }) {
  const { t } = useTranslation("pages");
  const { setSid } = useScenario();
  const nav = useNavigate();
  const [books, setBooks] = useState<Workbook[] | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    const ac = new AbortController();
    api
      .workbooks(ac.signal)
      .then((o) => setBooks(o.workbooks.filter((w) => w.kind === "workbook")))
      .catch((e) => {
        if (!isAbort(e)) setErr(errorText(e, t("record.workbooks.loadError")));
      });
    return () => ac.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  if (err) return <Alert type="warning" showIcon message={err} />;
  if (!books) {
    return (
      <Centered>
        <Spin />
      </Centered>
    );
  }
  if (books.length === 0) return <EmptyState title={t("record.workbooks.empty")} action={<Link to="/workbooks">{t("record.workbooks.goTo")}</Link>} />;
  return (
    <List<Workbook>
      size="small"
      dataSource={books}
      renderItem={(w) => (
        <List.Item
          style={{ padding: "8px 0" }}
          actions={[
            <Button
              key="open"
              size="small"
              type="primary"
              onClick={() => {
                setSid(sid);
                nav(`/workbooks/${encodeURIComponent(w.id)}`);
              }}
            >
              {t("record.workbooks.open")}
            </Button>,
          ]}
        >
          <List.Item.Meta
            title={<Link to={`/workbooks/${encodeURIComponent(w.id)}`}>{w.name}</Link>}
            description={w.description || t("record.workbooks.sheets", { count: w.sheets?.length ?? 0 })}
          />
        </List.Item>
      )}
    />
  );
}

// ------------------------------------------------------------------ Edit

function EditModal({ rec, open, onClose, onSaved }: { rec: Scenario; open: boolean; onClose: () => void; onSaved: () => void }) {
  const { t } = useTranslation("pages");
  const [form] = Form.useForm<{ name: string; description: string }>();
  const { message } = AntApp.useApp();
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (open) form.setFieldsValue({ name: rec.name, description: rec.description ?? "" });
  }, [open, rec, form]);
  const submit = async () => {
    const v = await form.validateFields();
    setBusy(true);
    try {
      await api.updateScenario(rec.sid, { name: v.name.trim(), description: (v.description ?? "").trim() });
      message.success(t("record.editModal.saved"));
      onClose();
      onSaved();
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal
      title={t("record.editModal.title")}
      open={open}
      onOk={submit}
      onCancel={onClose}
      okText={t("record.editModal.ok")}
      cancelText={t("record.editModal.cancel")}
      confirmLoading={busy}
      destroyOnHidden
    >
      <Form form={form} layout="vertical" requiredMark={false} style={{ marginTop: 12 }}>
        <Form.Item name="name" label={t("record.editModal.name")} rules={[{ required: true, whitespace: true, message: t("record.editModal.nameRequired") }]}>
          <Input maxLength={60} />
        </Form.Item>
        <Form.Item name="description" label={t("record.editModal.description")}>
          <Input.TextArea rows={4} maxLength={500} />
        </Form.Item>
      </Form>
    </Modal>
  );
}

// ------------------------------------------------------------------ page

export default function ScenarioRecord() {
  const { t } = useTranslation("pages");
  const { sid = "" } = useParams();
  const { user, isAdmin } = useAuth();
  const { sid: curSid, setSid, refresh, bump, byId, scenarios, version } = useScenario();
  const { message } = AntApp.useApp();
  const nav = useNavigate();

  const [rawRec, setRec] = useState<Scenario | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [tick, setTick] = useState(0);
  const [tab, setTab] = useState("summary");
  const [branchOpen, setBranchOpen] = useState(false);
  const [editOpen, setEditOpen] = useState(false);
  const [updateOpen, setUpdateOpen] = useState(false);          // §73
  const [committing, setCommitting] = useState(false);
  const [discarding, setDiscarding] = useState(false);

  const scenariosRef = useRef(scenarios);
  scenariosRef.current = scenarios;
  const reload = () => setTick((x) => x + 1);

  useEffect(() => {
    const ac = new AbortController();
    setLoading(true);
    api
      .scenario(sid, ac.signal)
      .then((s) => {
        setRec(s);
        setErr(null);
      })
      .catch((e) => {
        if (isAbort(e)) return;
        // Anything but a real 404 falls back to the list we already hold.
        const fb = e instanceof ApiError && e.status === 404 ? undefined : scenariosRef.current.find((s) => s.sid === sid);
        if (fb) {
          setRec(fb);
          setErr(null);
        } else {
          setRec(null);
          setErr(errorText(e, t("record.notFoundTitle")));
        }
      })
      .finally(() => {
        if (!ac.signal.aborted) setLoading(false);
      });
    return () => ac.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sid, version, tick]);

  // A record fetched for another sid is stale the moment the route changes:
  // treat it as absent so the spinner shows, not the previous scenario. A
  // same-sid refetch (version bump, after commit/edit) keeps the record on
  // screen, so there is no flash.
  const rec = rawRec && rawRec.sid === sid ? rawRec : null;
  const pending = loading || (rawRec !== null && rawRec.sid !== sid);
  const dash = <span className="muted">—</span>;

  if (pending && !rec) {
    return (
      <div className="ds-page">
        <Centered>
          <Spin size="large" />
        </Centered>
      </div>
    );
  }
  if (!rec) {
    return (
      <div className="ds-page">
        <PageHeader kind="scenario" object={t("record.object")} title={t("record.notFound")} />
        <div className="ds-card">
          <EmptyState
            title={t("record.notFoundTitle")}
            text={err ?? undefined}
            action={
              <Button type="primary" onClick={() => nav("/scenarios")}>
                {t("record.backToList")}
              </Button>
            }
          />
        </div>
      </div>
    );
  }

  const isBaseRec = rec.parent === null;
  const label = scenarioLabel(rec);
  const isCurrent = curSid === rec.sid;
  const canManage = isAdmin || (!!user && user.username === rec.owner);
  const parentLabel = rec.parent ? scenarioLabel(byId(rec.parent), rec.parent) : null;
  const parentName = parentLabel ?? t("record.parentFallback");
  const children = (rec.children ?? []).map((id) => byId(id) ?? ({ sid: id, name: id } as Partial<Scenario> & { sid: string; name: string }));
  const changes = rec.changes ?? 0;

  const doCommit = async () => {
    setCommitting(true);
    try {
      const out = await api.commit(rec.sid);
      message.success(t("record.committed", { count: out.cells, parent: parentName }));
      await refresh();
      bump();
      reload();
    } catch (e) {
      message.error(errorText(e, t("record.commitFailed")));
    } finally {
      setCommitting(false);
    }
  };

  const doDiscard = async () => {
    setDiscarding(true);
    try {
      await api.deleteScenario(rec.sid);
      if (isCurrent) setSid(BASE_SID);
      await refresh();
      bump();
      message.success(t("record.discarded", { name: label }));
      nav("/scenarios");
    } catch (e) {
      message.error(errorText(e, t("record.discardFailed")));
      setDiscarding(false);
    }
  };

  const guarded = (text: string, inner: ReactNode) =>
    canManage ? (
      inner
    ) : (
      <Tooltip title={t("record.actions.ownerOnly")}>
        <Button disabled>{text}</Button>
      </Tooltip>
    );

  const actions = (
    <>
      <Button
        type="primary"
        disabled={isCurrent}
        onClick={() => {
          setSid(rec.sid);
          message.success(t("record.switched", { name: label }));
        }}
      >
        {isCurrent ? t("record.actions.current") : t("record.actions.setCurrent")}
      </Button>
      <Button onClick={() => setBranchOpen(true)}>{t("record.actions.branch")}</Button>
      <Button onClick={() => nav(`/scenarios/compare?a=${encodeURIComponent(rec.sid)}&b=${encodeURIComponent(rec.parent ?? BASE_SID)}`)}>
        {t("compare.action")}
      </Button>
      {!isBaseRec ? (
        <>
          {rec.stale
            ? guarded(
                t("record.actions.update"),
                <Button type="primary" ghost onClick={() => setUpdateOpen(true)}>
                  {t("record.actions.update")}
                </Button>,
              )
            : null}
          {guarded(
            t("record.actions.commit"),
            <Popconfirm
              title={t("record.commitConfirm.title")}
              description={t("record.commitConfirm.text", { count: changes, parent: parentName })}
              okText={t("record.commitConfirm.ok")}
              cancelText={t("record.cancel")}
              onConfirm={doCommit}
            >
              <Button loading={committing}>{t("record.actions.commit")}</Button>
            </Popconfirm>,
          )}
          {guarded(
            t("record.actions.discard"),
            <Popconfirm
              title={t("record.discardConfirm.title")}
              description={children.length ? t("record.discardConfirm.withChildren", { count: children.length }) : t("record.discardConfirm.text")}
              okText={t("record.discardConfirm.ok")}
              okButtonProps={{ danger: true }}
              cancelText={t("record.cancel")}
              onConfirm={doDiscard}
            >
              <Button danger loading={discarding}>
                {t("record.actions.discard")}
              </Button>
            </Popconfirm>,
          )}
          {guarded(t("record.actions.edit"), <Button onClick={() => setEditOpen(true)}>{t("record.actions.edit")}</Button>)}
        </>
      ) : null}
    </>
  );

  const statusBadge = isBaseRec ? <StatusBadge kind="base" /> : <StatusBadge kind={rec.status === "committed" ? "committed" : "active"} />;

  return (
    <div className="ds-page">
      <PageHeader
        kind="scenario"
        object={t("record.object")}
        title={
          <span style={{ display: "inline-flex", alignItems: "center", gap: 10 }}>
            {label}
            {isCurrent ? <StatusBadge kind="active" label={t("record.currentBadge")} /> : null}
          </span>
        }
        meta={isBaseRec ? t("record.metaBase") : t("record.meta", { owner: rec.owner || "—", time: fmtTime(rec.created_at) || "—" })}
        actions={actions}
        highlights={[
          { label: t("record.hl.status"), value: statusBadge },
          {
            label: t("record.hl.version"),
            value: (
              <span style={{ display: "inline-flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
                <Tag bordered={false} style={{ marginInlineEnd: 0 }}>
                  v{isBaseRec ? rec.master_ver ?? rec.base_ver ?? 0 : rec.base_ver ?? 0}
                </Tag>
                {rec.stale && rec.behind ? (
                  <Tag color={rec.behind.conflicts ? "red" : "orange"} bordered={false} style={{ marginInlineEnd: 0 }}>
                    {t("scenarios.stale", { count: rec.behind.versions, cells: fmt(rec.behind.cells) })}
                    {rec.behind.conflicts ? ` · ${t("scenarios.conflicts", { count: rec.behind.conflicts })}` : ""}
                  </Tag>
                ) : null}
              </span>
            ),
          },
          {
            label: t("record.hl.parent"),
            value: rec.parent ? <Link to={`/scenarios/${encodeURIComponent(rec.parent)}`}>{parentLabel}</Link> : dash,
          },
          { label: t("record.hl.owner"), value: isBaseRec ? t("record.system") : rec.owner || "—" },
          { label: t("record.hl.changes"), value: isBaseRec ? dash : fmt(changes) },
          { label: t("record.hl.created"), value: fmtTime(rec.created_at) || dash },
          { label: t("record.hl.updated"), value: fmtTime(rec.updated_at) || dash },
        ]}
      />

      <div className="ds-grid-2-1">
        <Card flush>
          <Tabs
            activeKey={tab}
            onChange={setTab}
            tabBarStyle={{ padding: "0 16px" }}
            items={[
              {
                key: "summary",
                label: t("record.tabs.summary"),
                children: tab === "summary" ? <div style={{ padding: 16 }}><SummaryTab key={rec.sid} rec={rec} version={version} /></div> : null,
              },
              { key: "changes", label: t("record.tabs.changes"), children: tab === "changes" ? <ChangesTab key={rec.sid} sid={rec.sid} version={version} /> : null },
              {
                key: "workbooks",
                label: t("record.tabs.workbooks"),
                children: tab === "workbooks" ? <div style={{ padding: "4px 16px" }}><WorkbooksTab key={rec.sid} sid={rec.sid} /></div> : null,
              },
            ]}
          />
        </Card>

        <div className="ds-stack">
          <Card
            title={t("record.children.title")}
            count={children.length}
            flush
            extra={
              <a
                href="#branch"
                onClick={(e) => {
                  e.preventDefault();
                  setBranchOpen(true);
                }}
              >
                {t("record.children.branch")}
              </a>
            }
          >
            {children.length === 0 ? (
              <EmptyState title={t("record.children.empty")} text={t("record.children.emptyText")} />
            ) : (
              <List
                size="small"
                dataSource={children}
                renderItem={(c) => (
                  <List.Item style={{ padding: "8px 16px" }}>
                    <List.Item.Meta
                      title={<Link to={`/scenarios/${encodeURIComponent(c.sid)}`}>{c.name}</Link>}
                      description={
                        <span style={{ display: "inline-flex", gap: 8, alignItems: "center" }}>
                          {c.status ? <StatusBadge kind={c.status === "committed" ? "committed" : "active"} /> : null}
                          {c.owner ? <span>{c.owner}</span> : null}
                          {typeof c.changes === "number" ? <span>· {t("record.children.changes", { count: c.changes })}</span> : null}
                        </span>
                      }
                    />
                  </List.Item>
                )}
              />
            )}
          </Card>

          <Card
            title={t("record.description.title")}
            extra={
              !isBaseRec && canManage ? (
                <a
                  href="#edit"
                  onClick={(e) => {
                    e.preventDefault();
                    setEditOpen(true);
                  }}
                >
                  {t("record.description.edit")}
                </a>
              ) : null
            }
          >
            {isBaseRec ? (
              <div className="text2">{t("record.description.base")}</div>
            ) : rec.description ? (
              <div style={{ whiteSpace: "pre-wrap" }}>{rec.description}</div>
            ) : (
              <div className="muted">{t("record.description.none")}</div>
            )}
          </Card>
        </div>
      </div>

      <NewScenarioModal open={branchOpen} onClose={() => setBranchOpen(false)} parent={rec.sid} />
      <UpdateModal sid={rec.sid} open={updateOpen} onClose={() => setUpdateOpen(false)} onDone={reload} />
      {!isBaseRec ? (
        <EditModal
          rec={rec}
          open={editOpen}
          onClose={() => setEditOpen(false)}
          onSaved={() => {
            void refresh();
            reload();
          }}
        />
      ) : null}
    </div>
  );
}
