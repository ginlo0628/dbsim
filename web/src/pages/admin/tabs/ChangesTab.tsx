/* Change history — every cell change (and customer-demand insert) across
 * all scenarios, including discarded and archived ones, from the event log.
 * Server-side filters, generation switch, paging and CSV export.
 */
import { useState } from "react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { AutoComplete, Button, Select, Tag } from "antd";
import { ReloadOutlined } from "@ant-design/icons";
import { api, type AdminChange, type ChangesQuery, type LoadScope } from "../../../api";
import { fmtTime, scenarioLabel, useScenario } from "../../../app/scenario";
import { Card, EmptyState, ListView, fmt } from "../../../components";
import {
  DateRangeFilter,
  ExportButton,
  FilterField,
  GenerationSwitch,
  LifecycleBadge,
  LoadError,
  TextFilter,
  fmtCell,
  serverPagination,
  stamp,
  useLoad,
} from "./common";

type Filters = Omit<ChangesQuery, "limit" | "offset">;

export default function ChangesTab() {
  const { t } = useTranslation("pages");
  const { byId, scenarios, state } = useScenario();
  const [filters, setFilters] = useState<Filters>({ load: "current" });
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(50);
  const { data, err, busy, reload } = useLoad(
    (s) => api.adminChanges({ ...filters, limit: pageSize, offset: (page - 1) * pageSize }, s),
    [filters, page, pageSize],
  );

  const patch = (p: Partial<Filters>) => {
    setFilters((f) => ({ ...f, ...p }));
    setPage(1);
  };

  const sidOptions = scenarios.map((s) => ({ value: s.sid, label: `${scenarioLabel(s)} (${s.sid})` }));
  const tableOptions = (state?.tables ?? []).map((tb) => ({ value: tb, label: tb }));
  const rows = data?.changes ?? [];
  const total = data?.total ?? 0;
  const showGen = filters.load === "all";
  const hasFilter = Object.entries(filters).some(([k, v]) => k !== "load" && v);

  return (
    <Card
      title={t("admin.changes.title")}
      count={data ? total : undefined}
      flush
      extra={
        <span className="ds-toolbar">
          <GenerationSwitch value={filters.load ?? "current"} onChange={(load: LoadScope) => patch({ load })} />
          <ExportButton url={api.adminChangesCsvUrl(filters)} filename={`deltasim-changes-${stamp()}.csv`} disabled={!data || total === 0} />
          <Button size="small" icon={<ReloadOutlined />} onClick={reload} loading={busy} aria-label={t("admin.common.refresh")} />
        </span>
      }
    >
      <div className="ds-filterbar">
        <FilterField label={t("admin.filters.timeRange")}>
          <DateRangeFilter onChange={(since, until) => patch({ since, until })} />
        </FilterField>
        <FilterField label={t("admin.filters.user")}>
          <TextFilter value={filters.user} onCommit={(user) => patch({ user })} placeholder={t("admin.filters.userPlaceholder")} width={110} />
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
        <FilterField label={t("admin.filters.table")}>
          <Select
            size="small"
            allowClear
            showSearch
            value={filters.table || undefined}
            onChange={(table?: string) => patch({ table: table ?? "" })}
            options={tableOptions}
            placeholder={t("admin.filters.allTables")}
            style={{ width: 160 }}
          />
        </FilterField>
        <FilterField label={t("admin.filters.key")}>
          <TextFilter value={filters.key} onCommit={(key) => patch({ key })} placeholder={t("admin.filters.keyPlaceholder")} width={130} />
        </FilterField>
        <FilterField label={t("admin.filters.column")}>
          <TextFilter value={filters.col} onCommit={(col) => patch({ col })} placeholder={t("admin.filters.columnPlaceholder")} width={120} />
        </FilterField>
        <FilterField label={t("admin.filters.keyword")}>
          <TextFilter value={filters.q} onCommit={(q) => patch({ q })} placeholder={t("admin.changes.keywordPlaceholder")} width={160} />
        </FilterField>
        <span className="ds-toolbar__spacer" />
        {hasFilter ? (
          <Button
            size="small"
            type="link"
            onClick={() => patch({ user: "", sid: "", table: "", key: "", col: "", q: "", since: undefined, until: undefined })}
          >
            {t("admin.common.clearFilters")}
          </Button>
        ) : null}
      </div>

      {err && !data ? (
        <div style={{ padding: 16 }}>
          <LoadError err={err} onRetry={reload} />
        </div>
      ) : data && rows.length === 0 && !busy ? (
        <EmptyState title={t("admin.changes.empty")} text={filters.load === "current" ? t("admin.changes.emptyHintCurrent") : t("admin.changes.emptyHintAll")} />
      ) : (
        <ListView<AdminChange>
          rowKey={(r, i) => (r.id !== undefined ? String(r.id) : `${r.ts}-${i ?? 0}`)}
          size="small"
          loading={busy}
          dataSource={rows}
          scroll={{ x: 1200 }}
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
            { title: t("admin.changes.cols.time"), dataIndex: "ts", width: 150, render: (v: string) => fmtTime(v) },
            { title: t("admin.changes.cols.user"), dataIndex: "user", width: 100 },
            {
              title: t("admin.changes.cols.scenario"),
              dataIndex: "scenario",
              width: 230,
              render: (_: unknown, r) => {
                const live = byId(r.sid);
                const name = r.scenario || (live ? scenarioLabel(live) : r.sid);
                return (
                  <span style={{ display: "inline-flex", gap: 6, alignItems: "center", minWidth: 0 }}>
                    {live ? (
                      <Link to={`/scenarios/${encodeURIComponent(r.sid)}`} className="truncate" style={{ maxWidth: 130 }}>
                        {name}
                      </Link>
                    ) : (
                      <span className="muted truncate" style={{ maxWidth: 130 }} title={r.sid}>
                        {name}
                      </span>
                    )}
                    <LifecycleBadge status={r.scenario_status} />
                  </span>
                );
              },
            },
            {
              title: t("admin.changes.cols.kind"),
              dataIndex: "kind",
              width: 110,
              render: (k: AdminChange["kind"]) => (
                <Tag color={k === "demand" ? "geekblue" : "blue"} bordered={false} style={{ marginInlineEnd: 0 }}>
                  {t(`admin.changes.kinds.${k}`, { defaultValue: k })}
                </Tag>
              ),
            },
            { title: t("admin.changes.cols.table"), dataIndex: "table", width: 150 },
            { title: t("admin.changes.cols.key"), dataIndex: "key", width: 150, render: (v: string) => <code style={{ fontSize: 12 }}>{v}</code> },
            { title: t("admin.changes.cols.column"), dataIndex: "col", width: 130 },
            {
              title: t("admin.changes.cols.diff"),
              key: "diff",
              render: (_: unknown, r) => (
                <span className="num">
                  <span className="muted">{fmtCell(r.before)}</span> → <span style={{ fontWeight: 600 }}>{fmtCell(r.after)}</span>
                </span>
              ),
            },
            { title: t("admin.changes.cols.recomputed"), dataIndex: "recomputed", width: 130, align: "right", className: "num", render: (v: number) => fmt(v ?? 0) },
            ...(showGen
              ? [{ title: t("admin.common.generation"), dataIndex: "load_id", width: 90, align: "right" as const, className: "num", render: (v?: number | null) => (v ? `#${v}` : "—") }]
              : []),
          ]}
        />
      )}
    </Card>
  );
}
