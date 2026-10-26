/* Scenario compare page (CONTRACTS.md §70.7): pick two scenarios A and B and
 * see (1) the KPI deltas, (2) the NET setting differences — which cells hold
 * different values, whoever changed them and however many times — and (3) the
 * decision tables (planned orders, allocation, deferrals) aligned by key with
 * only the differing rows. Deep link: /scenarios/compare?a=<sid>&b=<sid>.
 */
import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Alert, Button, Select, Spin, Tabs, Tag, Tooltip } from "antd";
import { SwapOutlined } from "@ant-design/icons";
import { api, errorText, isAbort, type DiffCell, type DiffDecisionTable, type DiffOut, type KpiNumbers } from "../../api";
import { BASE_SID, scenarioLabel, useScenario } from "../../app/scenario";
import { Card, EmptyState, ListView, PageHeader, StatusBadge, fmt } from "../../components";

type Lang = "zh" | "en";

function fmtVal(v: unknown, empty: string): string {
  if (v === null || v === undefined || v === "") return empty;
  if (typeof v === "number") return fmt(v);
  return String(v);
}

function tableLabel(d: DiffOut | null, table: string, lang: Lang): string {
  const l = d?.labels?.[table];
  if (!l) return table;
  return (lang === "zh" ? l.zh : l.en) || table;
}

const KPI_KEYS: (keyof KpiNumbers)[] = ["late_orders", "late_nodes", "max_late_days", "shortage_nodes", "planned_orders", "over_ceiling_rows"];

export default function ScenarioCompare() {
  const { t, i18n } = useTranslation("pages");
  const lang: Lang = i18n.language === "zh" ? "zh" : "en";
  const { scenarios, sid, byId, loaded, version } = useScenario();
  const [params, setParams] = useSearchParams();

  const current = byId(sid);
  const a = params.get("a") || sid;
  const b = params.get("b") || (byId(a)?.parent ?? current?.parent ?? BASE_SID);

  const [data, setData] = useState<DiffOut | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const setPair = (na: string, nb: string) => {
    const next = new URLSearchParams(params);
    next.set("a", na);
    next.set("b", nb);
    setParams(next, { replace: true });
  };

  useEffect(() => {
    if (!loaded || !a || !b) return;
    const ac = new AbortController();
    setBusy(true);
    setErr(null);
    api
      .diff(a, b, ac.signal)
      .then((d) => setData(d))
      .catch((e) => {
        if (!isAbort(e)) setErr(errorText(e, t("compare.loadError")));
      })
      .finally(() => setBusy(false));
    return () => ac.abort();
  }, [a, b, loaded, version, t]);

  const options = useMemo(
    () =>
      [...scenarios]
        .sort((x, y) => (x.parent === null ? -1 : y.parent === null ? 1 : x.name.localeCompare(y.name)))
        .map((s) => ({ value: s.sid, label: `${scenarioLabel(s)} (${s.sid})` })),
    [scenarios],
  );

  const labelA = scenarioLabel(byId(a), a);
  const labelB = scenarioLabel(byId(b), b);
  const empty = t("compare.emptyValue");

  const picker = (
    <div className="ds-toolbar" style={{ marginTop: 12, flexWrap: "wrap", gap: 8 }}>
      <span className="muted">{t("compare.pickA")}</span>
      <Select showSearch optionFilterProp="label" value={a} options={options} style={{ minWidth: 280 }} onChange={(v) => setPair(v, b)} />
      <Tooltip title={t("compare.swap")}>
        <Button icon={<SwapOutlined />} onClick={() => setPair(b, a)} />
      </Tooltip>
      <span className="muted">{t("compare.pickB")}</span>
      <Select showSearch optionFilterProp="label" value={b} options={options} style={{ minWidth: 280 }} onChange={(v) => setPair(a, v)} />
      <span className="ds-toolbar__spacer" />
      {byId(a) ? (
        <Link to={`/scenarios/${encodeURIComponent(a)}`}>{t("compare.openRecord", { name: labelA })}</Link>
      ) : null}
    </div>
  );

  // ------------------------------------------------------------ sections
  const kpiRows = data
    ? KPI_KEYS.map((k) => ({ key: k, metric: t(`compare.kpi.${k}`), a: data.kpis.a[k], b: data.kpis.b[k], delta: data.kpis.delta[k] }))
    : [];

  const deltaCell = (d: number | undefined, good: "down" | "up" = "down") => {
    if (d === undefined || d === null) return <span className="muted">—</span>;
    if (d === 0) return <span className="muted">{t("compare.same")}</span>;
    const better = good === "down" ? d < 0 : d > 0;
    return <span style={{ color: better ? "var(--ds-ok, #1a7f37)" : "var(--ds-late, #c0392b)", fontWeight: 600 }}>{`${d > 0 ? "▲" : "▼"} ${fmt(Math.abs(d))}`}</span>;
  };

  const sideTag = (side: DiffCell["side"]) => {
    const map = { a: { color: "blue", text: t("compare.side.a", { name: labelA }) }, b: { color: "gold", text: t("compare.side.b", { name: labelB }) }, both: { color: "purple", text: t("compare.side.both") } } as const;
    const m = map[side];
    return (
      <Tag color={m.color} bordered={false} style={{ marginInlineEnd: 0 }}>
        {m.text}
      </Tag>
    );
  };

  const decisionTab = (table: string, dt: DiffDecisionTable) => {
    if (dt.error) return <Alert type="warning" showIcon message={dt.error} />;
    const total = dt.changed.length + dt.only_a.length + dt.only_b.length;
    if (total === 0) return <EmptyState title={t("compare.decisions.same")} text={t("compare.decisions.sameText", { a: dt.total_a, b: dt.total_b })} />;
    const colIx = (c: string) => dt.columns.indexOf(c);
    const keyOf = (row: unknown[]) => dt.key.map((k) => fmtVal(row[colIx(k)], empty)).join(" · ");
    const changedRows = dt.changed.map((c, i) => ({ id: `c${i}`, kind: "changed", key: c.key, cols: c.cols, a: c.a, b: c.b }));
    const onlyA = dt.only_a.map((r, i) => ({ id: `a${i}`, kind: "only_a", key: keyOf(r), cols: [] as string[], a: r, b: null as unknown[] | null }));
    const onlyB = dt.only_b.map((r, i) => ({ id: `b${i}`, kind: "only_b", key: keyOf(r), cols: [] as string[], a: null as unknown[] | null, b: r }));
    const rows = [...changedRows, ...onlyA, ...onlyB];
    const show = (row: unknown[] | null, cols: string[]) => {
      if (!row) return <span className="muted">—</span>;
      const want = cols.length ? cols : dt.columns.filter((c) => !dt.key.includes(c));
      return (
        <span style={{ display: "inline-flex", flexWrap: "wrap", gap: "2px 10px" }}>
          {want.map((c) => (
            <span key={c}>
              <span className="muted">{c} </span>
              {fmtVal(row[colIx(c)], empty)}
            </span>
          ))}
        </span>
      );
    };
    return (
      <>
        <div className="muted" style={{ padding: "6px 12px" }}>
          {t("compare.decisions.summary", { changed: dt.changed.length, onlyA: dt.only_a.length, onlyB: dt.only_b.length, same: dt.same, a: labelA, b: labelB })}
          {dt.truncated ? ` · ${t("compare.truncated")}` : ""}
        </div>
        <ListView<(typeof rows)[number]>
          rowKey="id"
          dataSource={rows}
          size="small"
          pagination={rows.length > 50 ? { pageSize: 50 } : false}
          columns={[
            {
              title: t("compare.decisions.cols.kind"),
              dataIndex: "kind",
              width: 130,
              render: (k: string) => (
                <Tag color={k === "changed" ? "purple" : k === "only_a" ? "blue" : "gold"} bordered={false} style={{ marginInlineEnd: 0 }}>
                  {t(`compare.decisions.kind.${k}`, { a: labelA, b: labelB })}
                </Tag>
              ),
            },
            { title: dt.key.join(" · "), dataIndex: "key", width: 320, render: (v: string) => <code style={{ fontSize: 12 }}>{v}</code> },
            { title: labelA, key: "a", render: (_: unknown, r) => show(r.a, r.cols) },
            { title: labelB, key: "b", render: (_: unknown, r) => show(r.b, r.cols) },
          ]}
        />
        <div className="muted" style={{ padding: "6px 12px" }}>
          {t("compare.decisions.note", { table: tableLabel(data, table, lang) })}
        </div>
      </>
    );
  };

  return (
    <div className="ds-page">
      <PageHeader kind="scenario" object={t("compare.object")} title={t("compare.title")} meta={t("compare.meta")}>
        {picker}
      </PageHeader>

      {!loaded ? (
        <div className="ds-card">
          <EmptyState title={t("compare.notLoaded")} />
        </div>
      ) : err && !data ? (
        <Alert type="warning" showIcon message={err} />
      ) : !data ? (
        <div style={{ padding: 32, textAlign: "center" }}>
          <Spin />
        </div>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 16, opacity: busy ? 0.6 : 1 }}>
          {a === b ? <Alert type="info" showIcon message={t("compare.sameScenario")} /> : null}

          <Card title={t("compare.kpis.title")} flush>
            <ListView<(typeof kpiRows)[number]>
              rowKey="key"
              dataSource={kpiRows}
              size="small"
              pagination={false}
              columns={[
                { title: t("compare.kpis.metric"), dataIndex: "metric" },
                { title: labelA, dataIndex: "a", width: 160, align: "right", className: "num", render: (v: number) => fmt(v) },
                { title: labelB, dataIndex: "b", width: 160, align: "right", className: "num", render: (v: number) => fmt(v) },
                { title: t("compare.kpis.delta", { a: labelA, b: labelB }), dataIndex: "delta", width: 200, align: "right", className: "num", render: (v: number, r) => deltaCell(v, r.key === "planned_orders" ? "up" : "down") },
              ]}
            />
            <div className="muted" style={{ padding: "6px 12px" }}>
              {t("compare.kpis.note")}
            </div>
          </Card>

          <Card title={t("compare.cells.title")} count={data.cells.length} flush>
            {data.cells.length === 0 ? (
              <EmptyState title={t("compare.cells.none")} text={t("compare.cells.noneText")} />
            ) : (
              <ListView<DiffCell>
                rowKey={(c) => `${c.table}|${c.key}|${c.col}`}
                dataSource={data.cells}
                size="small"
                pagination={data.cells.length > 50 ? { pageSize: 50 } : false}
                columns={[
                  { title: t("compare.cells.cols.table"), dataIndex: "table", width: 200, render: (v: string) => tableLabel(data, v, lang) },
                  { title: t("compare.cells.cols.key"), dataIndex: "key", width: 220, render: (v: string) => <code style={{ fontSize: 12 }}>{v}</code> },
                  { title: t("compare.cells.cols.col"), dataIndex: "col", width: 180 },
                  { title: labelA, dataIndex: "a", render: (v: unknown) => <b>{fmtVal(v, empty)}</b> },
                  { title: labelB, dataIndex: "b", render: (v: unknown) => fmtVal(v, empty) },
                  {
                    title: t("compare.cells.cols.side"),
                    dataIndex: "side",
                    width: 280,
                    render: (s: DiffCell["side"], c: DiffCell) => (
                      <span style={{ display: "inline-flex", gap: 4, flexWrap: "wrap" }}>
                        {sideTag(s)}
                        {c.origin === "enterprise" ? (
                          <Tag bordered={false} style={{ marginInlineEnd: 0 }}>
                            {t("compare.origin.enterprise")}
                          </Tag>
                        ) : null}
                      </span>
                    ),
                  },
                ]}
              />
            )}
            <div className="muted" style={{ padding: "6px 12px" }}>
              {t("compare.cells.note")}
              {data.truncated ? ` · ${t("compare.truncated")}` : ""}
            </div>
          </Card>

          <Card title={t("compare.decisions.title")} flush>
            <Tabs
              style={{ padding: "0 12px" }}
              items={Object.entries(data.decisions).map(([table, dt]) => ({
                key: table,
                label: (
                  <span>
                    {tableLabel(data, table, lang)}
                    <span className="muted"> ({dt.error ? "!" : dt.changed.length + dt.only_a.length + dt.only_b.length})</span>
                  </span>
                ),
                children: decisionTab(table, dt),
              }))}
            />
          </Card>

          <div className="muted" style={{ display: "flex", gap: 12, alignItems: "center" }}>
            <StatusBadge kind="active" label={labelA} />
            <span>vs</span>
            <StatusBadge kind={b === BASE_SID ? "base" : "active"} label={labelB} />
          </div>
        </div>
      )}
    </div>
  );
}
