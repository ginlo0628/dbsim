/* Audit log — who did what, newest first. v9: server-side filters (time
 * range, user, kind, scenario, keyword), current vs all load generations,
 * server paging and CSV export.
 */
import { useState } from "react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { AutoComplete, Button, Select, Tag } from "antd";
import { ReloadOutlined } from "@ant-design/icons";
import { api, type AuditEvent, type AuditKind, type AuditQuery, type LoadScope } from "../../../api";
import { fmtTime, scenarioLabel, useScenario } from "../../../app/scenario";
import { Card, EmptyState, ListView } from "../../../components";
import { DateRangeFilter, ExportButton, FilterField, GenerationSwitch, LoadError, TextFilter, serverPagination, stamp, useLoad } from "./common";

export const AUDIT_KINDS: AuditKind[] = ["login", "load", "restore", "change", "commit", "discard", "branch", "control", "user"];

const KIND_COLOR: Record<AuditKind, string> = {
  login: "default",
  load: "volcano",
  restore: "cyan",
  change: "blue",
  commit: "green",
  discard: "red",
  branch: "geekblue",
  control: "purple",
  user: "gold",
};

type Filters = Omit<AuditQuery, "limit" | "offset">;

export default function AuditTab() {
  const { t } = useTranslation("pages");
  const { byId, scenarios } = useScenario();
  const [filters, setFilters] = useState<Filters>({ load: "current" });
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(50);
  const { data, err, busy, reload } = useLoad(
    (s) => api.adminAuditQuery({ ...filters, limit: pageSize, offset: (page - 1) * pageSize }, s),
    [filters, page, pageSize],
  );

  const patch = (p: Partial<Filters>) => {
    setFilters((f) => ({ ...f, ...p }));
    setPage(1);
  };

  const kindLabel = (k: AuditKind) => t(`admin.audit.kinds.${k}`, { defaultValue: k });
  const sidOptions = scenarios.map((s) => ({ value: s.sid, label: `${scenarioLabel(s)} (${s.sid})` }));
  const rows = data?.events ?? [];
  const total = data?.total ?? 0;
  const showGen = filters.load === "all";

  return (
    <Card
      title={t("admin.audit.title")}
      count={data ? total : undefined}
      flush
      extra={
        <span className="ds-toolbar">
          <GenerationSwitch value={filters.load ?? "current"} onChange={(load: LoadScope) => patch({ load })} />
          <ExportButton url={api.adminAuditCsvUrl(filters)} filename={`deltasim-audit-${stamp()}.csv`} disabled={!data || total === 0} />
          <Button size="small" icon={<ReloadOutlined />} onClick={reload} loading={busy} aria-label={t("admin.common.refresh")} />
        </span>
      }
    >
      <div className="ds-filterbar">
        <FilterField label={t("admin.filters.timeRange")}>
          <DateRangeFilter onChange={(since, until) => patch({ since, until })} />
        </FilterField>
        <FilterField label={t("admin.filters.user")}>
          <TextFilter value={filters.user} onCommit={(user) => patch({ user })} placeholder={t("admin.filters.userPlaceholder")} width={120} />
        </FilterField>
        <FilterField label={t("admin.filters.kind")}>
          <Select<AuditKind | "">
            size="small"
            value={filters.kind ?? ""}
            onChange={(kind) => patch({ kind })}
            style={{ width: 150 }}
            options={[{ value: "", label: t("admin.audit.allKinds") }, ...AUDIT_KINDS.map((k) => ({ value: k, label: kindLabel(k) }))]}
          />
        </FilterField>
        <FilterField label={t("admin.filters.scenario")}>
          <AutoComplete
            size="small"
            allowClear
            value={filters.sid ?? ""}
            options={sidOptions}
            filterOption={(input, o) => String(o?.label ?? "").toLowerCase().includes(input.toLowerCase()) || String(o?.value ?? "").includes(input)}
            onSelect={(v: string) => patch({ sid: v })}
            onChange={(v: string) => {
              if (!v) patch({ sid: "" });
            }}
            placeholder={t("admin.filters.scenarioPlaceholder")}
            style={{ width: 170 }}
          />
        </FilterField>
        <FilterField label={t("admin.filters.keyword")}>
          <TextFilter value={filters.q} onCommit={(q) => patch({ q })} placeholder={t("admin.audit.keywordPlaceholder")} width={180} />
        </FilterField>
        <span className="ds-toolbar__spacer" />
        {Object.entries(filters).some(([k, v]) => k !== "load" && v) ? (
          <Button size="small" type="link" onClick={() => patch({ user: "", kind: "", sid: "", q: "", since: undefined, until: undefined })}>
            {t("admin.common.clearFilters")}
          </Button>
        ) : null}
      </div>

      {err && !data ? (
        <div style={{ padding: 16 }}>
          <LoadError err={err} onRetry={reload} />
        </div>
      ) : data && rows.length === 0 && !busy ? (
        <EmptyState title={t("admin.audit.empty")} text={filters.load === "current" ? t("admin.audit.emptyHintCurrent") : t("admin.audit.emptyHintAll")} />
      ) : (
        <ListView<AuditEvent>
          rowKey={(e, i) => (e.id !== undefined ? String(e.id) : `${e.ts}-${i ?? 0}`)}
          size="small"
          loading={busy}
          dataSource={rows}
          pagination={serverPagination(
            page,
            pageSize,
            total,
            (p, ps) => {
              if (ps !== pageSize) {
                setPageSize(ps);
                setPage(1);
              } else setPage(p);
            },
            (n) => t("admin.common.totalRows", { count: n }),
          )}
          columns={[
            { title: t("admin.audit.cols.time"), dataIndex: "ts", width: 150, render: (v: string) => fmtTime(v) },
            { title: t("admin.audit.cols.user"), dataIndex: "user", width: 120 },
            {
              title: t("admin.audit.cols.kind"),
              dataIndex: "kind",
              width: 120,
              render: (k: AuditKind) => (
                <Tag color={KIND_COLOR[k] ?? "default"} bordered={false} style={{ marginInlineEnd: 0 }}>
                  {kindLabel(k)}
                </Tag>
              ),
            },
            {
              title: t("admin.audit.cols.scenario"),
              dataIndex: "sid",
              width: 170,
              render: (sid?: string | null) => {
                if (!sid) return <span className="muted">—</span>;
                const s = byId(sid);
                return s ? <Link to={`/scenarios/${encodeURIComponent(sid)}`}>{scenarioLabel(s)}</Link> : <code style={{ fontSize: 12 }}>{sid}</code>;
              },
            },
            { title: t("admin.audit.cols.detail"), dataIndex: "detail" },
            ...(showGen
              ? [{ title: t("admin.common.generation"), dataIndex: "load_id", width: 90, align: "right" as const, className: "num", render: (v?: number | null) => (v ? `#${v}` : "—") }]
              : []),
          ]}
        />
      )}
    </Card>
  );
}
