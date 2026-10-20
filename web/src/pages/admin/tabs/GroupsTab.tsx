/* Product groups (CONTRACTS.md §60.6): the ProductGroup control table as a
 * matrix. Columns are the groups ("default" first — the fallback for parts
 * without a group, not deletable), rows are the switches of the balance check
 * (§60.2). A cell edits at once (PATCH → replan, the message shows how many
 * nodes were replanned); "Save to disk" persists the table like the other
 * control tables. The toolbar adds / deletes groups and loads the six example
 * profiles of §60.5.
 */
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { App as AntApp, Button, Form, Input, InputNumber, Modal, Popconfirm, Select, Tag, Tooltip } from "antd";
import type { ColumnsType } from "antd/es/table";
import { DeleteOutlined, PlusOutlined, QuestionCircleOutlined, ReloadOutlined, SaveOutlined, ThunderboltOutlined } from "@ant-design/icons";
import {
  api,
  errorText,
  type ProductGroupChoices,
  type ProductGroupCol,
  type ProductGroupPatch,
  type ProductGroupRow,
  type ProductGroupsOut,
} from "../../../api";
import { fmtTime, useScenario } from "../../../app/scenario";
import { Card, ListView, StatusBadge, fmt } from "../../../components";
import { LoadError, Loading, useLoad } from "./common";

export const DEFAULT_GROUP = "default";
/** the backend clamps horizon_months to 1..36 (the balance endpoint's own months cap) */
const HORIZON = { min: 1, max: 36, def: 12 };

// ----------------------------------------------------------- parameters

type ParamType = "yn" | "list" | "int" | "text";
type Section = "meta" | "demand" | "supply" | "view";

interface Param {
  col: ProductGroupCol;
  type: ParamType;
  section: Section;
  /** pick list offered by a list cell (from the endpoint's `choices`) */
  choices?: keyof ProductGroupChoices;
  /** keep only FE* entries of the pick list */
  feOnly?: boolean;
  /** what an empty list means, shown as the placeholder */
  empty?: "all" | "none";
}

/** The rows of the matrix, in display order (§60.2). */
const PARAMS: Param[] = [
  { col: "description", type: "text", section: "meta" },
  { col: "orders_count", type: "yn", section: "demand" },
  { col: "orders_consume", type: "yn", section: "demand" },
  { col: "forecast_categories", type: "list", section: "demand", choices: "forecast_categories", empty: "all" },
  { col: "ceiling_categories", type: "list", section: "demand", choices: "ceiling_categories", empty: "all" },
  { col: "onhand_types", type: "list", section: "supply", choices: "onhand_types", empty: "all" },
  { col: "fe_types", type: "list", section: "supply", choices: "sr_types", feOnly: true, empty: "all" },
  { col: "wip_types", type: "list", section: "supply", choices: "sr_types", empty: "none" },
  { col: "sr_ignore_types", type: "list", section: "supply", choices: "sr_types", empty: "none" },
  { col: "planned_count", type: "yn", section: "view" },
  { col: "horizon_months", type: "int", section: "view" },
];

/** A table row: a section header spanning every column, or one parameter. */
type MatrixRow = { kind: "section"; key: string; section: Section } | { kind: "param"; key: string; param: Param };

function matrixRows(): MatrixRow[] {
  const out: MatrixRow[] = [];
  let last: Section | null = null;
  for (const p of PARAMS) {
    if (p.section !== last) {
      out.push({ kind: "section", key: `section:${p.section}`, section: p.section });
      last = p.section;
    }
    out.push({ kind: "param", key: p.col, param: p });
  }
  return out;
}

/** "A, b ,C" → ["A", "b", "C"]; the backend trims and compares case-insensitively. */
function splitList(v: unknown): string[] {
  if (v === null || v === undefined) return [];
  return String(v)
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
}

const joinList = (xs: string[]): string => xs.map((s) => s.trim()).filter(Boolean).join(",");

/** Comparable form of a cell value (for the "differs from default" tint). */
function normValue(p: Param, v: unknown): string {
  if (p.type === "list")
    return splitList(v)
      .map((s) => s.toLowerCase())
      .sort()
      .join(",");
  if (v === null || v === undefined) return "";
  return String(v).trim();
}

/** default first, then the backend's order */
function orderRows(rows: ProductGroupRow[]): ProductGroupRow[] {
  return [...rows.filter((r) => r.id === DEFAULT_GROUP), ...rows.filter((r) => r.id !== DEFAULT_GROUP)];
}

// ---------------------------------------------------------------- cells

/**
 * Writes one cell; resolves true when the PATCH was accepted. On false the
 * server value was not changed, so a cell holding local state must fall back
 * to its prop (the prop does not change, so no effect fires for it).
 */
type Commit = (value: string | number) => Promise<boolean>;

function TextCell({ value, onCommit }: { value: unknown; onCommit: Commit }) {
  const outer = value === null || value === undefined ? "" : String(value);
  const [v, setV] = useState(outer);
  useEffect(() => setV(outer), [outer]);
  return (
    <Input
      size="small"
      value={v}
      onChange={(e) => setV(e.target.value)}
      onBlur={() => {
        if (v === outer) return;
        void onCommit(v).then((ok) => {
          if (!ok) setV(outer);
        });
      }}
      onPressEnter={(e) => (e.target as HTMLInputElement).blur()}
    />
  );
}

function IntCell({ value, onCommit }: { value: unknown; onCommit: Commit }) {
  const n = typeof value === "number" ? value : Number(value);
  const outer = Number.isFinite(n) && n > 0 ? Math.round(n) : HORIZON.def;
  const [v, setV] = useState<number | null>(outer);
  useEffect(() => setV(outer), [outer]);
  const commit = () => {
    if (v === null || !Number.isFinite(v)) {
      setV(outer);
      return;
    }
    const r = Math.round(v);
    if (r === outer) return;
    void onCommit(r).then((ok) => {
      if (!ok) setV(outer);
    });
  };
  return (
    <InputNumber
      size="small"
      min={HORIZON.min}
      max={HORIZON.max}
      precision={0}
      value={v}
      onChange={(x) => setV(x)}
      onBlur={commit}
      onPressEnter={(e) => (e.target as HTMLInputElement).blur()}
      style={{ width: "100%" }}
    />
  );
}

function YnCell({ value, options, onCommit, loading }: { value: unknown; options: string[]; onCommit: Commit; loading: boolean }) {
  const { t } = useTranslation("pages");
  const label = (o: string) => (o === "Y" ? t("admin.groups.yes") : o === "N" ? t("admin.groups.no") : o);
  return (
    <Select
      size="small"
      value={value === null || value === undefined || value === "" ? undefined : String(value)}
      options={options.map((o) => ({ value: o, label: label(o) }))}
      onChange={(v) => onCommit(v)}
      loading={loading}
      style={{ width: "100%" }}
    />
  );
}

/** Comma list as tags; commits when the dropdown closes or the cell blurs (one PATCH per edit, not per tag). */
function ListCell({
  value,
  choices,
  placeholder,
  onCommit,
  loading,
}: {
  value: unknown;
  choices: string[];
  placeholder: string;
  onCommit: Commit;
  loading: boolean;
}) {
  const outer = joinList(splitList(value));
  const [v, setV] = useState<string[]>(() => splitList(value));
  const lastSent = useRef<string | null>(null);
  useEffect(() => {
    setV(splitList(outer));
    lastSent.current = null;
  }, [outer]);
  const commit = () => {
    const next = joinList(v);
    if (next === outer || next === lastSent.current) return;
    lastSent.current = next;
    void onCommit(next).then((ok) => {
      if (ok) return;
      // rejected: show the server's tokens again and allow the same list to be resent
      setV(splitList(outer));
      lastSent.current = null;
    });
  };
  const known = new Set(choices);
  const options = [...choices, ...v.filter((x) => !known.has(x))].map((c) => ({ value: c, label: c }));
  return (
    <Select
      size="small"
      mode="tags"
      allowClear
      value={v}
      options={options}
      tokenSeparators={[",", " "]}
      placeholder={placeholder}
      maxTagCount="responsive"
      onChange={(xs) => setV(xs as string[])}
      onBlur={commit}
      onOpenChange={(open) => {
        if (!open) commit();
      }}
      loading={loading}
      style={{ width: "100%" }}
    />
  );
}

// ------------------------------------------------------------------ tab

export default function GroupsTab() {
  const { t } = useTranslation("pages");
  const { message } = AntApp.useApp();
  const { bump } = useScenario();
  const status = useLoad(() => api.controlStatus());
  const groups = useLoad((s) => api.productGroups(s));
  const [rows, setRows] = useState<ProductGroupRow[]>([]);
  /** "group:col" of the cell whose PATCH is in flight */
  const [saving, setSaving] = useState<string | null>(null);
  const [busy, setBusy] = useState<"save" | "add" | "delete" | "example" | null>(null);
  const [dirty, setDirty] = useState(false);
  const [addOpen, setAddOpen] = useState(false);
  const [addName, setAddName] = useState("");
  const [addFrom, setAddFrom] = useState(DEFAULT_GROUP);
  const [addErr, setAddErr] = useState<string | null>(null);

  useEffect(() => {
    if (groups.data) setRows(orderRows(groups.data.rows ?? []));
  }, [groups.data]);

  const matrix = useMemo(matrixRows, []);
  const data: ProductGroupsOut | null = groups.data;
  const defaultRow = rows.find((r) => r.id === DEFAULT_GROUP);

  const changed = () => {
    setDirty(true);
    bump();
  };

  const saveToDisk = async () => {
    setBusy("save");
    try {
      const out = await api.controlSave();
      message.success(t("admin.control.savedMsg", { count: fmt(out.saved), path: out.path }));
      setDirty(false);
      status.reload();
    } catch (e) {
      message.error(errorText(e, t("admin.control.saveFailed")));
    } finally {
      setBusy(null);
    }
  };

  /** PATCH one cell; resolves true on success (the cell then shows the server's row). */
  const saveCell = async (id: string, p: Param, value: string | number): Promise<boolean> => {
    const key = `${id}:${p.col}`;
    setSaving(key);
    try {
      const out = await api.productGroupPatch(id, { [p.col]: value } as ProductGroupPatch);
      // the response carries the whole row after the write; shallow copies, never mutate the rendered row
      setRows((rs) => rs.map((r) => (r.id === id ? { ...r, ...out.row } : r)));
      const col = t(`admin.groups.params.${p.col}.label`);
      message.success(t("admin.groups.updated", { group: id, col, recomputed: fmt(out.recomputed) }));
      changed();
      return true;
    } catch (e) {
      message.error(errorText(e, t("admin.groups.updateFailed")));
      groups.reload();
      return false;
    } finally {
      setSaving(null);
    }
  };

  const openAdd = () => {
    setAddName("");
    setAddFrom(DEFAULT_GROUP);
    setAddErr(null);
    setAddOpen(true);
  };

  const addGroup = async () => {
    const id = addName.trim();
    if (!id) {
      setAddErr(t("admin.groups.addNameRequired"));
      return;
    }
    if (rows.some((r) => r.id.toLowerCase() === id.toLowerCase())) {
      setAddErr(t("admin.groups.addNameExists"));
      return;
    }
    setBusy("add");
    try {
      await api.productGroupCreate({ id, copy_from: addFrom || null });
      message.success(t("admin.groups.added", { id }));
      setAddOpen(false);
      groups.reload();
      changed();
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setBusy(null);
    }
  };

  const deleteGroup = async (id: string) => {
    setBusy("delete");
    try {
      await api.productGroupDelete(id);
      message.success(t("admin.groups.deleted", { id }));
      groups.reload();
      changed();
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setBusy(null);
    }
  };

  const loadExample = async () => {
    setBusy("example");
    try {
      const out = await api.productGroupsExample();
      message.success(t("admin.groups.exampleLoaded", { count: fmt(out.written) }));
      groups.reload();
      changed();
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setBusy(null);
    }
  };

  const renderCell = (g: ProductGroupRow, p: Param): ReactNode => {
    const loading = saving === `${g.id}:${p.col}`;
    const commit: Commit = (v) => saveCell(g.id, p, v);
    const value = g[p.col];
    switch (p.type) {
      case "yn":
        return <YnCell value={value} options={data?.enums?.[p.col] ?? ["Y", "N"]} onCommit={commit} loading={loading} />;
      case "list": {
        let choices = (p.choices && data?.choices?.[p.choices]) || [];
        if (p.feOnly) choices = choices.filter((c) => /^fe/i.test(c));
        return (
          <ListCell
            value={value}
            choices={choices}
            placeholder={t(p.empty === "none" ? "admin.groups.emptyNone" : "admin.groups.emptyAll")}
            onCommit={commit}
            loading={loading}
          />
        );
      }
      case "int":
        return <IntCell value={value} onCommit={commit} />;
      default:
        return <TextCell value={value} onCommit={commit} />;
    }
  };

  const groupHeader = (g: ProductGroupRow): ReactNode => {
    const isDefault = g.id === DEFAULT_GROUP;
    return (
      <div className="ds-groups-head">
        <div className="ds-groups-head__row">
          <span className="ds-groups-head__name" title={g.description || undefined}>
            {g.id}
          </span>
          {isDefault ? (
            <Tag bordered={false} style={{ fontSize: 11, marginInlineEnd: 0 }}>
              {t("admin.groups.fallback")}
            </Tag>
          ) : null}
          {isDefault ? (
            <Tooltip title={t("admin.groups.defaultLocked")}>
              <Button type="text" size="small" icon={<DeleteOutlined />} disabled aria-label={t("admin.groups.delete")} />
            </Tooltip>
          ) : (
            <Popconfirm
              title={t("admin.groups.deleteTitle", { id: g.id })}
              description={t("admin.groups.deleteDesc")}
              okText={t("admin.groups.deleteOk")}
              okButtonProps={{ danger: true, loading: busy === "delete" }}
              cancelText={t("admin.groups.cancel")}
              onConfirm={() => deleteGroup(g.id)}
            >
              <Button type="text" size="small" danger icon={<DeleteOutlined />} aria-label={t("admin.groups.delete")} disabled={busy !== null} />
            </Popconfirm>
          )}
        </div>
        <div className="ds-groups-head__nodes muted">{t("admin.groups.nodes", { count: data?.node_counts?.[g.id] ?? 0 })}</div>
      </div>
    );
  };

  const columns: ColumnsType<MatrixRow> = [
    {
      title: t("admin.groups.setting"),
      key: "setting",
      width: 250,
      fixed: "left",
      onCell: (r) => (r.kind === "section" ? { colSpan: rows.length + 1 } : {}),
      render: (_: unknown, r: MatrixRow) =>
        r.kind === "section" ? (
          t(`admin.groups.sections.${r.section}`)
        ) : (
          <span className="ds-groups-label">
            <span>
              {t(`admin.groups.params.${r.param.col}.label`)}
              <Tooltip title={t(`admin.groups.params.${r.param.col}.tip`)}>
                <QuestionCircleOutlined className="ds-groups-help" />
              </Tooltip>
            </span>
            <code>{r.param.col}</code>
          </span>
        ),
    },
    ...rows.map(
      (g): ColumnsType<MatrixRow>[number] => ({
        title: groupHeader(g),
        key: g.id,
        width: 210,
        onCell: (r) => {
          if (r.kind === "section") return { colSpan: 0 };
          const differs = g.id !== DEFAULT_GROUP && defaultRow && normValue(r.param, g[r.param.col]) !== normValue(r.param, defaultRow[r.param.col]);
          return differs ? { className: "ds-groups-diff", title: t("admin.groups.differs") } : {};
        },
        render: (_: unknown, r: MatrixRow) => (r.kind === "param" ? renderCell(g, r.param) : null),
      }),
    ),
  ];

  const exampleGroups = Object.keys(data?.example ?? {});
  const st = status.data;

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
          <Button type="primary" icon={<SaveOutlined />} onClick={saveToDisk} loading={busy === "save"}>
            {t("admin.control.save.button")}
          </Button>
        </div>
      </Card>

      <Card
        title={
          <span style={{ display: "inline-flex", gap: 8, alignItems: "center" }}>
            {t("admin.groups.title")}
            <code style={{ fontSize: 12, fontWeight: 400 }} className="muted">
              ProductGroup
            </code>
            <StatusBadge kind="control" />
          </span>
        }
        count={data ? rows.length : undefined}
        flush
        className="ds-admin-section"
        extra={
          <span style={{ display: "inline-flex", gap: 8, alignItems: "center" }}>
            <Button size="small" icon={<PlusOutlined />} onClick={openAdd} disabled={!data || busy !== null}>
              {t("admin.groups.add")}
            </Button>
            <Popconfirm
              title={t("admin.groups.exampleTitle")}
              description={<div style={{ maxWidth: 360 }}>{t("admin.groups.exampleDesc", { groups: exampleGroups.join(", ") || "—" })}</div>}
              okText={t("admin.groups.exampleOk")}
              okButtonProps={{ loading: busy === "example" }}
              cancelText={t("admin.groups.cancel")}
              onConfirm={loadExample}
              disabled={!data || busy !== null}
            >
              <Button size="small" icon={<ThunderboltOutlined />} disabled={!data || busy !== null}>
                {t("admin.groups.example")}
              </Button>
            </Popconfirm>
            <Button size="small" icon={<ReloadOutlined />} onClick={groups.reload} loading={groups.busy} aria-label={t("admin.common.refresh")} />
          </span>
        }
      >
        <div className="ds-groups-intro">{t("admin.groups.intro")}</div>
        {groups.err && !data ? (
          <div style={{ padding: 16 }}>
            <LoadError err={groups.err} onRetry={groups.reload} />
          </div>
        ) : !data ? (
          <Loading />
        ) : (
          <ListView<MatrixRow>
            className="ds-listview ds-groups-table"
            rowKey="key"
            size="small"
            dataSource={matrix}
            columns={columns}
            pagination={false}
            scroll={{ x: "max-content" }}
            rowClassName={(r) => (r.kind === "section" ? "ds-groups-section-row" : "")}
          />
        )}
      </Card>

      <Modal
        open={addOpen}
        title={t("admin.groups.addTitle")}
        okText={t("admin.groups.addOk")}
        cancelText={t("admin.groups.cancel")}
        onOk={addGroup}
        onCancel={() => setAddOpen(false)}
        confirmLoading={busy === "add"}
        destroyOnHidden
      >
        <Form layout="vertical" size="small">
          <Form.Item label={t("admin.groups.addName")} required validateStatus={addErr ? "error" : undefined} help={addErr ?? undefined}>
            <Input
              value={addName}
              onChange={(e) => {
                setAddName(e.target.value);
                setAddErr(null);
              }}
              onPressEnter={() => void addGroup()}
              placeholder={t("admin.groups.addNamePlaceholder")}
              maxLength={60}
              autoFocus
            />
          </Form.Item>
          <Form.Item label={t("admin.groups.addCopyFrom")}>
            <Select value={addFrom} options={rows.map((r) => ({ value: r.id, label: r.id }))} onChange={(v) => setAddFrom(v)} />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  );
}
