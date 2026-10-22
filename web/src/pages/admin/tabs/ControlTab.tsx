/* Control tables — every control-layer table edited in the base scenario.
 * The list comes from the backend (§61.3 generates the control schema from the
 * knob registry: PartType, DemandType, BOMType, ForecastCategory,
 * ConversionPolicy, OrderPolicy, SupplyType, …), so a table added to the
 * registry shows up here without a front-end change; names and descriptions
 * come from /api/tables, which carries them in both languages. ProductGroup
 * is left out because it has its own tab. Enum columns are a Select, the rest an Input;
 * the key column is read-only. Edits apply at once (and replan); "Save to
 * disk" makes them survive a restart.
 */
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { App as AntApp, Button, Input, Select, Tag } from "antd";
import { ReloadOutlined, SaveOutlined } from "@ant-design/icons";
import { api, errorText, tableRecords, type TableMeta, type TableOut } from "../../../api";
import { BASE_SID, fmtTime, useScenario } from "../../../app/scenario";
import { Card, ListView, StatusBadge, fmt } from "../../../components";
import { pickLabel } from "../../../i18n";
import { LoadError, Loading, fmtCell, useLoad } from "./common";

/** Control tables with a tab of their own (§60.5 Product groups) are not repeated here. */
const OWN_TAB = new Set(["ProductGroup"]);

/**
 * The tables to show: the backend's `/api/control/status` list (the control
 * schema, in registry order), else the control layer of `/api/tables` for a
 * backend that does not report the list. null while neither is known.
 */
export function controlTableNames(fromStatus: unknown, fromTables: TableMeta[] | undefined): string[] | null {
  const list = Array.isArray(fromStatus) && fromStatus.length > 0 ? fromStatus.map(String) : fromTables ? fromTables.filter((t) => t.layer === "control").map((t) => t.name) : null;
  if (!list) return null;
  return [...new Set(list)].filter((n) => !OWN_TAB.has(n));
}

type Row = Record<string, unknown>;

/**
 * The table's display name in the UI language: the bilingual label of
 * /api/tables (§53), else whatever /api/table carries (a `label` object on
 * newer backends, only the `zh` string on older ones), else the name.
 */
function tableLabel(data: TableOut, meta: TableMeta | undefined): string {
  const withLabel = data as TableOut & { label?: unknown };
  return pickLabel(meta?.label) || pickLabel(withLabel.label) || pickLabel(meta?.zh) || pickLabel(data.zh) || data.name;
}

function tableDesc(data: TableOut, meta: TableMeta | undefined): string {
  return pickLabel(meta?.desc) || pickLabel(data.desc);
}

function TextCell({ value, onCommit }: { value: unknown; onCommit: (v: string) => void }) {
  const outer = value === null || value === undefined ? "" : String(value);
  const [v, setV] = useState(outer);
  useEffect(() => setV(outer), [outer]);
  return (
    <Input
      size="small"
      value={v}
      onChange={(e) => setV(e.target.value)}
      onBlur={() => {
        if (v !== outer) onCommit(v);
      }}
      onPressEnter={(e) => (e.target as HTMLInputElement).blur()}
    />
  );
}

function ControlTable({ name, info, onChanged }: { name: string; info: TableMeta | undefined; onChanged: () => void }) {
  const { t } = useTranslation("pages");
  const { message } = AntApp.useApp();
  const { data, err, busy, reload } = useLoad((s) => api.table(name, { sid: BASE_SID, limit: 500 }, s), [name]);
  const [rows, setRows] = useState<Row[]>([]);
  const [saving, setSaving] = useState<string | null>(null);

  useEffect(() => {
    if (data) setRows(tableRecords(data));
  }, [data]);

  if (err && !data) return <LoadError err={err} onRetry={reload} />;
  if (!data) return <Loading />;

  const meta: TableOut = data;
  const keyCol = meta.key;
  const label = tableLabel(meta, info);

  const save = async (row: Row, col: string, value: unknown) => {
    const key = String(row[keyCol]);
    setSaving(`${key}:${col}`);
    try {
      const out = await api.tableCell(name, { sid: BASE_SID, key, col, value });
      setRows((rs) => rs.map((r) => (String(r[keyCol]) === key ? { ...r, [col]: out.after } : r)));
      message.success(t("admin.control.updated", { table: label, key, col, before: fmtCell(out.before), after: fmtCell(out.after) }));
      onChanged();
    } catch (e) {
      message.error(errorText(e, t("admin.control.updateFailed")));
      reload();
    } finally {
      setSaving(null);
    }
  };

  return (
    <Card
      title={
        <span style={{ display: "inline-flex", gap: 8, alignItems: "center" }}>
          {label}
          <code style={{ fontSize: 12, fontWeight: 400 }} className="muted">
            {name}
          </code>
          <StatusBadge kind="control" />
        </span>
      }
      count={rows.length}
      flush
      className="ds-admin-section"
      extra={
        <span style={{ display: "inline-flex", gap: 12, alignItems: "center" }}>
          <span className="muted" style={{ fontSize: 12 }}>
            {tableDesc(meta, info)}
          </span>
          <Button size="small" icon={<ReloadOutlined />} onClick={reload} loading={busy} aria-label={t("admin.common.refresh")} />
        </span>
      }
    >
      <ListView<Row>
        className="ds-listview ds-control-table"
        rowKey={(r) => String(r[keyCol])}
        size="small"
        dataSource={rows}
        pagination={false}
        scroll={{ x: "max-content" }}
        columns={meta.columns.map((col) => {
          const options = meta.enums?.[col];
          if (col === keyCol) {
            return {
              title: col,
              dataIndex: col,
              width: 140,
              fixed: "left",
              render: (v: unknown) => <span style={{ fontWeight: 600 }}>{fmtCell(v)}</span>,
            };
          }
          if (options) {
            return {
              title: (
                <span>
                  {col}{" "}
                  <Tag bordered={false} style={{ marginInlineStart: 4, fontSize: 11 }}>
                    {t("admin.control.enumTag")}
                  </Tag>
                </span>
              ),
              dataIndex: col,
              width: 170,
              render: (v: unknown, r: Row) => (
                <Select
                  size="small"
                  value={v === null || v === undefined ? undefined : String(v)}
                  options={options.map((o) => ({ value: o, label: o }))}
                  onChange={(nv) => save(r, col, nv)}
                  loading={saving === `${String(r[keyCol])}:${col}`}
                  style={{ width: "100%" }}
                />
              ),
            };
          }
          // Free-text columns: a fixed width too, else a wide table (PartType has 28
          // columns) squeezes them to nothing; description-like columns get more room.
          return {
            title: col,
            dataIndex: col,
            width: /desc|note|comment|remark/i.test(col) ? 280 : 160,
            render: (v: unknown, r: Row) => <TextCell value={v} onCommit={(nv) => save(r, col, nv)} />,
          };
        })}
      />
    </Card>
  );
}

const anchorId = (name: string) => `ctl-${name}`;

export default function ControlTab() {
  const { t } = useTranslation("pages");
  const { message } = AntApp.useApp();
  const { bump } = useScenario();
  const status = useLoad(() => api.controlStatus());
  // /api/tables gives the bilingual labels, and the table list itself for a backend whose /api/control/status has none
  const tablesMeta = useLoad((s) => api.tables(BASE_SID, s));
  const names = useMemo(() => controlTableNames(status.data?.tables, tablesMeta.data?.tables), [status.data, tablesMeta.data]);
  const infoByName = useMemo(() => {
    const m: Record<string, TableMeta> = {};
    for (const tb of tablesMeta.data?.tables ?? []) m[tb.name] = tb;
    return m;
  }, [tablesMeta.data]);
  const [saving, setSaving] = useState(false);
  const [dirty, setDirty] = useState(false);

  const saveToDisk = async () => {
    setSaving(true);
    try {
      const out = await api.controlSave();
      message.success(t("admin.control.savedMsg", { count: fmt(out.saved), path: out.path }));
      setDirty(false);
      status.reload();
    } catch (e) {
      message.error(errorText(e, t("admin.control.saveFailed")));
    } finally {
      setSaving(false);
    }
  };

  const onChanged = () => {
    setDirty(true);
    bump();
  };

  const jumpTo = (name: string) => {
    document.getElementById(anchorId(name))?.scrollIntoView({ behavior: "smooth", block: "start" });
  };

  const st = status.data;

  let tables: ReactNode;
  if (names === null) {
    tables =
      status.busy || tablesMeta.busy ? (
        <Loading />
      ) : (
        <LoadError
          err={status.err ?? tablesMeta.err ?? t("admin.control.noTables")}
          onRetry={() => {
            status.reload();
            tablesMeta.reload();
          }}
        />
      );
  } else if (names.length === 0) {
    tables = (
      <div className="muted" style={{ padding: "24px 0", textAlign: "center" }}>
        {t("admin.control.noTables")}
      </div>
    );
  } else {
    tables = (
      <>
        <nav className="ds-control-nav" aria-label={t("admin.control.jump")}>
          <span className="muted">{t("admin.control.jump")}</span>
          {names.map((name) => (
            <a
              key={name}
              href={`#${anchorId(name)}`}
              onClick={(e) => {
                e.preventDefault();
                jumpTo(name);
              }}
            >
              <code>{name}</code>
            </a>
          ))}
        </nav>
        {names.map((name) => (
          <div key={name} id={anchorId(name)} className="ds-control-anchor">
            <ControlTable name={name} info={infoByName[name]} onChanged={onChanged} />
          </div>
        ))}
      </>
    );
  }

  return (
    <div>
      <Card title={t("admin.control.save.title")} className="ds-admin-section">
        <div className="ds-toolbar">
          <div style={{ flex: 1, minWidth: 240, lineHeight: 1.7 }}>
            <div>{t("admin.control.save.explain")}</div>
            <div className="muted" style={{ fontSize: 12 }}>
              {st
                ? st.exists
                  ? t("admin.control.save.status", { time: fmtTime(st.saved_at) || "—", rows: fmt(st.rows), path: st.path })
                  : t("admin.control.save.neverSaved")
                : status.err
                  ? status.err
                  : t("admin.control.save.reading")}
              {st?.error ? <span style={{ color: "var(--ds-error)" }}> · {st.error}</span> : null}
            </div>
          </div>
          {dirty ? <StatusBadge kind="pending" label={t("admin.control.save.unsaved")} /> : null}
          <Button type="primary" icon={<SaveOutlined />} onClick={saveToDisk} loading={saving}>
            {t("admin.control.save.button")}
          </Button>
        </div>
      </Card>

      {tables}
    </div>
  );
}
