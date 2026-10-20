/* Workbook list view (CONTRACTS.md §40.1 /workbooks). The same component
 * serves /dashboards with kind="dashboard"; both are §38 containers.
 */
import { useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Alert, App as AntApp, Button, Form, Input, Modal } from "antd";
import type { ColumnsType } from "antd/es/table";
import { SearchOutlined } from "@ant-design/icons";
import { errorText, type Workbook } from "../../api";
import { fmtTime } from "../../app/scenario";
import { Card, EmptyState, ListView, PageHeader } from "../../components";
import { compareNames, useWorkbooks } from "./useWorkbooks";
import "./workbooks.css";

const PATH = { workbook: "workbooks", dashboard: "dashboards" } as const;

export function ContainerList({ kind }: { kind: "workbook" | "dashboard" }) {
  const { t } = useTranslation("workbooks");
  const path = PATH[kind];
  const [sp, setSp] = useSearchParams();
  const q = sp.get("q") ?? "";
  const nav = useNavigate();
  const { message } = AntApp.useApp();
  const { workbooks, loading, error, saveWorkbook } = useWorkbooks();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [form] = Form.useForm<{ name: string; description?: string }>();
  const nounVars = { noun: t(`nouns.${kind}`), Noun: t(`Nouns.${kind}`), nounsPlural: t(`nounsPlural.${kind}`) };

  const items = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return workbooks
      .filter((w) => w.kind === kind)
      .filter((w) => !needle || [w.name, w.description, w.owner].some((s) => (s ?? "").toLowerCase().includes(needle)))
      .sort((a, b) => compareNames(a.name, b.name));
  }, [workbooks, kind, q]);

  const setQ = (v: string) => {
    const n = new URLSearchParams(sp);
    if (v) n.set("q", v);
    else n.delete("q");
    setSp(n, { replace: true });
  };

  const create = async () => {
    const v = await form.validateFields();
    setBusy(true);
    try {
      const body: Partial<Workbook> =
        kind === "workbook"
          ? { kind: "workbook", name: v.name.trim(), description: (v.description ?? "").trim(), sheets: [] }
          : { kind: "dashboard", name: v.name.trim(), description: (v.description ?? "").trim(), tiles: [] };
      const saved = await saveWorkbook(body);
      message.success(t("list.created", { ...nounVars, name: saved.name }));
      form.resetFields();
      setOpen(false);
      nav(`/${path}/${saved.id}`);
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  const columns: ColumnsType<Workbook> = [
    {
      title: t("list.cols.name"),
      dataIndex: "name",
      key: "name",
      render: (_, w) => <Link to={`/${path}/${w.id}`}>{w.name}</Link>,
      sorter: (a, b) => compareNames(a.name, b.name),
    },
    {
      title: t("list.cols.description"),
      dataIndex: "description",
      key: "description",
      ellipsis: true,
      render: (v: string | undefined) => v || <span className="muted">—</span>,
    },
    {
      title: t("list.cols.owner"),
      dataIndex: "owner",
      key: "owner",
      width: 140,
      render: (v: string) => (v === "system" ? t("list.system") : v || <span className="muted">—</span>),
    },
    {
      title: t(`list.countCol.${kind}`),
      key: "n",
      width: 110,
      align: "right",
      className: "num",
      render: (_, w) => (kind === "workbook" ? w.sheets?.length ?? 0 : w.tiles?.length ?? 0),
    },
    {
      title: t("list.cols.updated"),
      dataIndex: "updated_at",
      key: "updated_at",
      width: 160,
      render: (v: string | undefined) => fmtTime(v) || <span className="muted">—</span>,
      sorter: (a, b) => (a.updated_at ?? "").localeCompare(b.updated_at ?? ""),
    },
  ];

  return (
    <div className="ds-page">
      <PageHeader
        kind={kind}
        object={t(`Nouns.${kind}`)}
        title={t(`list.title.${kind}`)}
        meta={`${t("list.meta", { count: items.length })}${q ? t("list.metaSearch", { q }) : ""}`}
        actions={<Button onClick={() => setOpen(true)}>{t(`list.new.${kind}`)}</Button>}
      />
      {error ? <Alert type="error" showIcon message={error} style={{ marginBottom: 12 }} /> : null}
      <Card
        flush
        title={t(`list.listTitle.${kind}`)}
        count={items.length}
        extra={
          <Input
            allowClear
            size="small"
            prefix={<SearchOutlined style={{ color: "var(--ds-muted)" }} />}
            placeholder={t(`list.search.${kind}`)}
            value={q}
            onChange={(e) => setQ(e.target.value)}
            style={{ width: 240 }}
          />
        }
      >
        {!loading && items.length === 0 ? (
          <EmptyState
            title={q ? t("list.noMatch", { ...nounVars, q }) : t("list.emptyTitle", nounVars)}
            text={q ? t("list.tryOther") : t(`list.hint.${kind}`)}
            action={
              q ? (
                <Button onClick={() => setQ("")}>{t("list.clearSearch")}</Button>
              ) : (
                <Button type="primary" onClick={() => setOpen(true)}>
                  {t(`list.new.${kind}`)}
                </Button>
              )
            }
          />
        ) : (
          <ListView<Workbook> rowKey="id" columns={columns} dataSource={items} loading={loading && !workbooks.length} />
        )}
      </Card>

      <Modal
        title={t(`list.new.${kind}`)}
        open={open}
        onOk={create}
        onCancel={() => setOpen(false)}
        okText={t("list.create")}
        cancelText={t("list.cancel")}
        confirmLoading={busy}
        destroyOnClose
      >
        <Form form={form} layout="vertical" style={{ marginTop: 12 }}>
          <Form.Item name="name" label={t("list.name")} rules={[{ required: true, whitespace: true, message: t("list.nameRequired") }]}>
            <Input autoFocus maxLength={60} placeholder={t(`list.namePlaceholder.${kind}`)} />
          </Form.Item>
          <Form.Item name="description" label={t("list.description")}>
            <Input.TextArea rows={2} maxLength={200} placeholder={t("list.optional")} />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  );
}

export default function WorkbookList() {
  return <ContainerList kind="workbook" />;
}
