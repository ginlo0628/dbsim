/* Database tables (CONTRACTS.md §86): every MariaDB table the system uses in
 * its two databases — what each one is for, which module creates it and when,
 * and its DDL as the database has it, ready to copy: one table, the tables on
 * screen, or the statements that create the databases and accounts. The
 * program creates all of them by itself; the page is for whoever takes the
 * system over and has to know what is there or build it somewhere else.
 * Read-only.
 */
import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { App as AntApp, Button, Input, Select, Tag, Tooltip } from "antd";
import { CopyOutlined, ReloadOutlined, SearchOutlined } from "@ant-design/icons";
import { api, type DbSchemaGroup, type DbSchemaTable } from "../../../api";
import { Card, ListView, fmt } from "../../../components";
import { pickLabel } from "../../../i18n";
import { LoadError, Loading, Stat, fmtBytes, useLoad } from "./common";

/** the async clipboard where the browser allows it, else a selection copy */
async function copyText(text: string): Promise<boolean> {
  try {
    if (window.isSecureContext && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* fall through to the selection copy */
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "");
  ta.style.position = "fixed";
  ta.style.top = "-1000px";
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try {
    ok = document.execCommand("copy");
  } catch {
    ok = false;
  }
  document.body.removeChild(ta);
  return ok;
}

const oneLine = (s: string): string => s.replace(/\s+/g, " ").trim();

/** one table: what it is for as a comment, then its DDL */
function tableSql(tb: DbSchemaTable): string {
  return `-- ${tb.name}: ${oneLine(pickLabel(tb.purpose))}\n${tb.ddl}`;
}

/** several tables as one script, per database, foreign-key checks off while it runs */
function scriptOf(tables: DbSchemaTable[]): string {
  const out: string[] = [];
  for (const db of [...new Set(tables.map((tb) => tb.db))]) {
    out.push(`USE \`${db}\`;`, "SET FOREIGN_KEY_CHECKS = 0;", "");
    for (const tb of tables.filter((x) => x.db === db)) out.push(tableSql(tb), "");
    out.push("SET FOREIGN_KEY_CHECKS = 1;", "");
  }
  return out.join("\n");
}

export default function DbSchemaTab() {
  const { t } = useTranslation("pages");
  const { message } = AntApp.useApp();
  const { data, err, busy, reload } = useLoad((signal) => api.adminDbSchema(signal));
  const [q, setQ] = useState("");
  const [db, setDb] = useState("all");
  const [group, setGroup] = useState("all");

  const tables = useMemo(() => data?.tables ?? [], [data]);
  const groups = useMemo(() => data?.groups ?? [], [data]);
  const groupLabel = useMemo(() => new Map(groups.map((g) => [g.key, pickLabel(g.label)])), [groups]);
  const shown = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return tables.filter(
      (tb) =>
        (db === "all" || tb.db === db) &&
        (group === "all" || tb.group === group) &&
        (!needle || `${tb.name}\n${pickLabel(tb.purpose)}\n${tb.ddl}`.toLowerCase().includes(needle)),
    );
  }, [tables, q, db, group]);

  const copy = async (text: string, done: string) => {
    if (await copyText(text)) message.success(done);
    else message.warning(t("admin.dbschema.copyFailed"));
  };

  if (err && !data) return <LoadError err={err} onRetry={reload} />;
  if (!data) return <Loading />;

  const [main, app] = [data.databases.find((d) => d.role === "main"), data.databases.find((d) => d.role === "app")];
  const setup = pickLabel(data.setup_sql);
  const folded = Number(data.server.lower_case_table_names ?? 0) !== 0;

  return (
    <div>
      <div className="ds-form-hint ds-admin-section" style={{ marginTop: 0 }}>
        {t("admin.dbschema.intro")}
      </div>
      <div className="ds-stats">
        <Stat
          label={t("admin.dbschema.stats.databases")}
          value={fmt(data.databases.filter((d) => d.exists).length)}
          hint={t("admin.dbschema.stats.databasesHint", { main: main?.name ?? "–", app: app?.name ?? "–" })}
        />
        <Stat label={t("admin.dbschema.stats.tables")} value={fmt(data.counts.tables)} hint={t("admin.dbschema.stats.tablesHint")} />
        <Stat label={t("admin.dbschema.stats.fixed")} value={fmt(data.counts.fixed)} hint={t("admin.dbschema.stats.fixedHint")} />
        <Stat label={t("admin.dbschema.stats.generated")} value={fmt(data.counts.generated)} hint={t("admin.dbschema.stats.generatedHint")} />
        <Stat label={t("admin.dbschema.stats.server")} value={data.server.version ?? "–"} hint={t("admin.dbschema.stats.serverHint")} />
      </div>
      {data.databases
        .filter((d) => !d.exists)
        .map((d) => (
          <LoadError key={d.name} err={t("admin.dbschema.noDatabase", { db: d.name, error: d.error ?? "" })} />
        ))}

      <Card
        className="ds-admin-section"
        title={t("admin.dbschema.setup.title")}
        extra={
          <Button size="small" icon={<CopyOutlined />} onClick={() => copy(setup, t("admin.dbschema.copiedSetup"))}>
            {t("admin.dbschema.copy")}
          </Button>
        }
      >
        <div className="ds-form-hint" style={{ margin: "0 0 8px" }}>
          {t("admin.dbschema.setup.hint")}
        </div>
        <pre className="ds-ddl" data-testid="dbschema-setup">
          {setup}
        </pre>
      </Card>

      <Card className="ds-admin-section" title={t("admin.dbschema.groups.title")} count={groups.length} flush>
        <ListView<DbSchemaGroup>
          rowKey="key"
          size="small"
          dataSource={groups}
          pagination={false}
          expandable={{
            rowExpandable: (g) => Boolean(g.template),
            expandedRowRender: (g) => (
              <div className="ds-ddl-box">
                <div className="ds-form-hint" style={{ margin: "0 0 8px" }}>
                  {t("admin.dbschema.groups.template")}
                </div>
                <pre className="ds-ddl">{g.template}</pre>
              </div>
            ),
          }}
          columns={[
            {
              title: t("admin.dbschema.groups.cols.group"),
              key: "group",
              width: 380,
              render: (_: unknown, g) => (
                <div className="ds-dbs-text">
                  <a
                    role="button"
                    style={{ fontWeight: 600 }}
                    onClick={() => {
                      setGroup(g.key);
                      setDb("all");
                      setQ("");
                    }}
                    title={t("admin.dbschema.groups.show")}
                  >
                    {pickLabel(g.label)}
                  </a>
                  {g.name_rule ? <code style={{ marginLeft: 8 }}>{g.name_rule}</code> : null}
                  <div className="ds-dbs-note">{pickLabel(g.desc)}</div>
                </div>
              ),
            },
            { title: t("admin.dbschema.groups.cols.database"), dataIndex: "db", width: 120, render: (v?: string | null) => (v ? <code>{v}</code> : <span className="muted">—</span>) },
            { title: t("admin.dbschema.groups.cols.tables"), dataIndex: "tables", width: 70, align: "right", render: (v: number) => <span className="num">{fmt(v)}</span> },
            { title: t("admin.dbschema.groups.cols.module"), dataIndex: "module", width: 210, render: (v: string) => (v ? <code>{v}</code> : <span className="muted">—</span>) },
            { title: t("admin.dbschema.groups.cols.created"), key: "created", render: (_: unknown, g) => <div className="ds-dbs-text">{pickLabel(g.created)}</div> },
          ]}
        />
      </Card>

      <Card
        className="ds-admin-section"
        title={t("admin.dbschema.tables.title")}
        count={shown.length}
        flush
        extra={
          <Button size="small" icon={<ReloadOutlined />} onClick={reload} loading={busy}>
            {t("admin.common.refresh")}
          </Button>
        }
      >
        <div className="ds-dbs-bar">
          <Input
            allowClear
            size="small"
            style={{ width: 280 }}
            prefix={<SearchOutlined />}
            placeholder={t("admin.dbschema.tables.search")}
            value={q}
            onChange={(e) => setQ(e.target.value)}
          />
          <Select
            size="small"
            style={{ width: 200 }}
            value={db}
            onChange={setDb}
            options={[
              { value: "all", label: t("admin.dbschema.tables.allDatabases") },
              ...data.databases.map((d) => ({ value: d.name, label: `${d.name}（${fmt(d.tables ?? 0)}）` })),
            ]}
          />
          <Select
            size="small"
            style={{ width: 260 }}
            value={group}
            onChange={setGroup}
            options={[
              { value: "all", label: t("admin.dbschema.tables.allGroups") },
              ...groups.map((g) => ({ value: g.key, label: `${pickLabel(g.label)}（${fmt(g.tables)}）` })),
            ]}
          />
          <span style={{ flex: 1 }} />
          <Button
            size="small"
            type="primary"
            icon={<CopyOutlined />}
            disabled={shown.length === 0}
            onClick={() => copy(scriptOf(shown), t("admin.dbschema.copiedMany", { n: shown.length }))}
          >
            {t("admin.dbschema.tables.copyShown", { n: shown.length })}
          </Button>
        </div>
        {folded ? (
          <div className="ds-form-hint" style={{ margin: 0, padding: "0 12px 8px" }}>
            {t("admin.dbschema.lowerCase", { v: String(data.server.lower_case_table_names) })}
          </div>
        ) : null}
        <ListView<DbSchemaTable>
          rowKey={(tb) => `${tb.db}.${tb.name}`}
          size="small"
          dataSource={shown}
          pagination={false}
          locale={{ emptyText: t("admin.dbschema.tables.empty") }}
          expandable={{
            expandedRowRender: (tb) => (
              <div className="ds-ddl-box">
                <div className="ds-dbs-note" style={{ margin: "0 0 6px" }}>
                  {tb.source === "code" ? t("admin.dbschema.tables.sourceCode") : t("admin.dbschema.tables.sourceDb")}
                  {tb.created_at ? ` · ${t("admin.dbschema.tables.createdAt", { ts: tb.created_at })}` : ""}
                </div>
                <pre className="ds-ddl">{tb.ddl}</pre>
              </div>
            ),
          }}
          columns={[
            {
              title: t("admin.dbschema.tables.cols.name"),
              dataIndex: "name",
              width: 230,
              render: (v: string, tb) => (
                <span>
                  <code style={{ fontWeight: 600 }}>{v}</code>
                  {tb.exists ? null : (
                    <Tag bordered={false} color="warning" style={{ marginLeft: 6 }}>
                      {t("admin.dbschema.tables.missing")}
                    </Tag>
                  )}
                </span>
              ),
            },
            { title: t("admin.dbschema.tables.cols.database"), dataIndex: "db", width: 110, render: (v: string) => <span className="muted">{v}</span> },
            { title: t("admin.dbschema.tables.cols.group"), dataIndex: "group", width: 170, render: (v: string) => groupLabel.get(v) ?? v },
            {
              title: t("admin.dbschema.tables.cols.purpose"),
              key: "purpose",
              render: (_: unknown, tb) => (
                <div className="ds-dbs-text">
                  {pickLabel(tb.purpose)}
                  {tb.note ? <div className="ds-dbs-note">{pickLabel(tb.note)}</div> : null}
                </div>
              ),
            },
            {
              title: <Tooltip title={t("admin.dbschema.tables.rowsHint")}>{t("admin.dbschema.tables.cols.rows")}</Tooltip>,
              dataIndex: "rows",
              width: 100,
              align: "right",
              render: (v?: number | null) => (typeof v === "number" ? <span className="num">{fmt(v)}</span> : <span className="muted">—</span>),
            },
            { title: t("admin.dbschema.tables.cols.size"), dataIndex: "bytes", width: 90, align: "right", render: (v?: number | null) => <span className="num">{fmtBytes(v)}</span> },
            {
              title: t("admin.dbschema.tables.cols.columns"),
              dataIndex: "columns",
              width: 70,
              align: "right",
              render: (v?: number | null) => (typeof v === "number" ? <span className="num">{fmt(v)}</span> : <span className="muted">—</span>),
            },
            {
              title: "",
              key: "actions",
              width: 120,
              render: (_: unknown, tb) => (
                <Button size="small" icon={<CopyOutlined />} onClick={() => copy(tableSql(tb), t("admin.dbschema.copied", { name: tb.name }))}>
                  {t("admin.dbschema.tables.copy")}
                </Button>
              ),
            },
          ]}
        />
      </Card>
    </div>
  );
}
