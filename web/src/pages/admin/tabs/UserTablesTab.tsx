/* User tables (CONTRACTS.md §77): what lives in the app database next to the
 * planning data — the user tables (name, label, rows, key, columns, who may
 * edit; a row expands into its column definitions), the most recent write
 * batches of every table with undo, and the ref_<Table> copies SQL
 * worksheets read (with a forced re-copy). Tables are created and changed by
 * Claude through the DbSim MCP or the admin API; this tab only looks and undoes.
 */
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { App as AntApp, Button, Table, Tag, Tooltip } from "antd";
import type { ColumnsType } from "antd/es/table";
import { KeyOutlined, ReloadOutlined, SyncOutlined } from "@ant-design/icons";
import { api, errorText, type SqlRefCopy, type UtColumn, type UtTable } from "../../../api";
import { Card, ListView, fmt } from "../../../components";
import { BatchTable } from "../../workbooks/UtHistory";
import { fmtTs, utTypeLabel } from "../../workbooks/userTables";
import { LoadError, Loading, fmtMs, useLoad } from "./common";

function ColumnList({ tb }: { tb: UtTable }) {
  const { t } = useTranslation("pages");
  const keys = new Set(tb.key);
  const cols: ColumnsType<UtColumn> = [
    {
      title: t("admin.usertables.colCols.name"),
      dataIndex: "name",
      width: 180,
      render: (v: string) => (
        <span>
          {keys.has(v) ? <KeyOutlined style={{ marginRight: 4, color: "var(--ds-text2)" }} /> : null}
          <code>{v}</code>
        </span>
      ),
    },
    { title: t("admin.usertables.colCols.label"), dataIndex: "label", width: 160, render: (v?: string) => v || <span className="muted">—</span> },
    { title: t("admin.usertables.colCols.type"), dataIndex: "type", width: 110, render: (v: string) => utTypeLabel(v) },
    {
      title: t("admin.usertables.colCols.required"),
      key: "required",
      width: 90,
      render: (_: unknown, c) => (keys.has(c.name) || c.required ? t("admin.common.yes") : <span className="muted">{t("admin.common.no")}</span>),
    },
    {
      title: t("admin.usertables.colCols.rule"),
      key: "rule",
      render: (_: unknown, c) => {
        const parts: string[] = [];
        if (c.choices?.length) parts.push(t("admin.usertables.rule.choices", { list: c.choices.slice(0, 10).join(", ") }));
        if (c.lookup) parts.push(t("admin.usertables.rule.lookup", { table: c.lookup.table, column: c.lookup.column }));
        if (c.min !== undefined && c.min !== null) parts.push(`≥ ${c.min}`);
        if (c.max !== undefined && c.max !== null) parts.push(`≤ ${c.max}`);
        if (c.default !== undefined && c.default !== null && c.default !== "") parts.push(t("admin.usertables.rule.default", { v: String(c.default) }));
        return parts.length ? parts.join(" · ") : <span className="muted">—</span>;
      },
    },
    { title: t("admin.usertables.colCols.description"), dataIndex: "description", render: (v?: string) => v || <span className="muted">—</span> },
  ];
  return <Table<UtColumn> size="small" rowKey="name" columns={cols} dataSource={tb.columns} pagination={false} />;
}

export default function UserTablesTab() {
  const { t } = useTranslation("pages");
  const { message } = AntApp.useApp();
  const tables = useLoad((signal) => api.utTables(signal));
  const refs = useLoad((signal) => api.sqlRefs(signal));
  const [busyRef, setBusyRef] = useState<string | null>(null);

  const recopy = async (r: SqlRefCopy) => {
    setBusyRef(r.name);
    try {
      const o = await api.sqlRefRefresh(r.name);
      const n = o.refs?.[0]?.rows ?? r.rows;
      message.success(t("admin.usertables.refreshed", { name: r.name, rows: fmt(n) }));
      refs.reload();
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setBusyRef(null);
    }
  };

  const list = tables.data?.tables ?? [];
  const copies = refs.data?.copies ?? [];

  return (
    <div>
      {tables.err && !tables.data ? <LoadError err={tables.err} onRetry={tables.reload} /> : null}
      <Card
        className="ds-admin-section"
        title={t("admin.usertables.tables")}
        count={list.length}
        flush
        extra={
          <span style={{ display: "inline-flex", gap: 8, alignItems: "center" }}>
            {tables.data?.database ? <span className="muted">{t("admin.usertables.database", { db: tables.data.database })}</span> : null}
            <Button size="small" icon={<ReloadOutlined />} onClick={tables.reload} loading={tables.busy}>
              {t("admin.common.refresh")}
            </Button>
          </span>
        }
      >
        <div className="ds-form-hint" style={{ margin: 0, padding: "8px 12px 0" }}>
          {t("admin.usertables.intro")}
        </div>
        {tables.busy && !tables.data ? (
          <Loading />
        ) : (
          <ListView<UtTable>
            rowKey="name"
            size="small"
            dataSource={list}
            pagination={false}
            locale={{ emptyText: t("admin.usertables.empty") }}
            expandable={{ expandedRowRender: (tb) => <ColumnList tb={tb} /> }}
            columns={[
              { title: t("admin.usertables.cols.name"), dataIndex: "name", render: (v: string) => <code style={{ fontWeight: 600 }}>{v}</code> },
              { title: t("admin.usertables.cols.label"), dataIndex: "label", render: (v?: string) => v || <span className="muted">—</span> },
              { title: t("admin.usertables.cols.rows"), dataIndex: "rows", width: 100, align: "right", render: (v?: number | null) => (typeof v === "number" ? fmt(v) : <span className="muted">—</span>) },
              { title: t("admin.usertables.cols.key"), dataIndex: "key", render: (v: string[]) => (v?.length ? v.join(" + ") : <span className="muted">—</span>) },
              {
                title: t("admin.usertables.cols.columns"),
                key: "columns",
                width: 100,
                align: "right",
                render: (_: unknown, tb) => (
                  <Tooltip title={tb.columns.map((c) => c.name).join(", ")}>
                    <span className="num">{fmt(tb.columns.length)}</span>
                  </Tooltip>
                ),
              },
              {
                title: t("admin.usertables.cols.roles"),
                dataIndex: "edit_roles",
                render: (v?: string[]) => (v?.length ? v : ["admin", "planner"]).map((r) => <Tag key={r} bordered={false}>{r}</Tag>),
              },
              { title: t("admin.usertables.cols.owner"), dataIndex: "owner", width: 110, render: (v?: string) => v || <span className="muted">—</span> },
              { title: t("admin.usertables.cols.updated"), dataIndex: "updated_at", width: 150, render: (v?: string) => fmtTs(v) || <span className="muted">—</span> },
            ]}
          />
        )}
      </Card>

      <Card
        className="ds-admin-section"
        title={t("admin.usertables.batches")}
        extra={
          <span className="muted" style={{ fontSize: 12 }}>
            {t("admin.usertables.batchesHint")}
          </span>
        }
      >
        <BatchTable canUndo limit={200} />
      </Card>

      <Card
        className="ds-admin-section"
        title={t("admin.usertables.refs")}
        count={copies.length}
        flush
        extra={
          <Button size="small" icon={<ReloadOutlined />} onClick={refs.reload} loading={refs.busy}>
            {t("admin.common.refresh")}
          </Button>
        }
      >
        {refs.err && !refs.data ? <LoadError err={refs.err} onRetry={refs.reload} /> : null}
        <div className="ds-form-hint" style={{ margin: 0, padding: "8px 12px 0" }}>
          {t("admin.usertables.refsIntro")}
        </div>
        {refs.busy && !refs.data ? (
          <Loading />
        ) : (
          <ListView<SqlRefCopy>
            rowKey="name"
            size="small"
            dataSource={copies}
            pagination={false}
            locale={{ emptyText: t("admin.usertables.refsEmpty") }}
            columns={[
              { title: t("admin.usertables.refCols.name"), dataIndex: "name", render: (v: string) => <code>{v}</code> },
              { title: t("admin.usertables.refCols.source"), dataIndex: "source" },
              { title: t("admin.usertables.refCols.rows"), dataIndex: "rows", width: 100, align: "right", render: (v: number) => fmt(v) },
              {
                title: t("admin.usertables.refCols.columns"),
                dataIndex: "columns",
                width: 100,
                align: "right",
                render: (v: string[]) => (
                  <Tooltip title={(v ?? []).join(", ")}>
                    <span className="num">{fmt(v?.length ?? 0)}</span>
                  </Tooltip>
                ),
              },
              { title: t("admin.usertables.refCols.refreshed"), dataIndex: "refreshed_at", width: 150, render: (v: string) => fmtTs(v) },
              { title: t("admin.usertables.refCols.ms"), dataIndex: "ms", width: 90, align: "right", render: (v: number) => fmtMs(v) },
              {
                title: "",
                key: "actions",
                width: 110,
                render: (_: unknown, r) => (
                  <Button size="small" icon={<SyncOutlined />} loading={busyRef === r.name} onClick={() => recopy(r)}>
                    {t("admin.usertables.refresh")}
                  </Button>
                ),
              },
            ]}
          />
        )}
      </Card>
    </div>
  );
}
