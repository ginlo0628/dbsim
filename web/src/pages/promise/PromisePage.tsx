/* /promise — availability and pegging (CONTRACTS.md §78). The bottom-up pass
 * after netting (the vendor's capable-to-promise): per independent demand the
 * date its supplies allow, the on-time quantity and the gating part; for the
 * selected demand every supply it consumed level by level (owner =
 * IndependentDemand) and its late supplies; for a late supply, which demands
 * it ends up serving (owner = Part@Site). Nothing here changes the scenario;
 * the search, the late-only switch and the selection live in the URL.
 */
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Alert, Button, Input, Switch, Table, Tag, Tooltip } from "antd";
import type { ColumnsType } from "antd/es/table";
import {
  api,
  errorText,
  isAbort,
  type AvailDemand,
  type AvailableDemandOut,
  type AvailableOut,
  type AvailableSupplyOut,
  type ConsumedRow,
  type WhereConsumedRow,
} from "../../api";
import { scenarioLabel, useScenario } from "../../app/scenario";
import { Card, EmptyState, PageHeader, fmt } from "../../components";
import "./promise.css";

const SEARCH_DEBOUNCE_MS = 300;

function DateCell({ date, due }: { date: string | null; due?: string | null }): ReactNode {
  const { t } = useTranslation("pages");
  if (date === null) return <Tag color="red">{t("promise.never")}</Tag>;
  const late = due ? date > due : false;
  return <span className={late ? "ds-pr__late" : "ds-pr__ok"}>{date}</span>;
}

function ReasonTag({ reason }: { reason: string | null }): ReactNode {
  const { t } = useTranslation("pages");
  if (!reason) return null;
  const color = reason === "capacity" ? "orange" : reason === "fence" ? "volcano" : reason === "no_supply" ? "red" : "default";
  return (
    <Tooltip title={t(`promise.reasonHelp.${reason}`, { defaultValue: "" })}>
      <Tag color={color}>{t(`promise.reason.${reason}`, { defaultValue: reason })}</Tag>
    </Tooltip>
  );
}

function Segments({ segs, due }: { segs: AvailDemand["segments"]; due: string }): ReactNode {
  const { t } = useTranslation("pages");
  return (
    <span className="ds-pr__segs">
      {segs.map((s, i) => (
        <span key={i} className={s.date === null || s.date > due ? "ds-pr__seg ds-pr__seg--late" : "ds-pr__seg"}>
          {fmt(s.qty)} @ {s.date ?? t("promise.never")}
        </span>
      ))}
    </span>
  );
}

export default function PromisePage() {
  const { t } = useTranslation("pages");
  const { sid, current, loaded, version } = useScenario();
  const [params, setParams] = useSearchParams();
  const q = params.get("q") ?? "";
  const lateOnly = params.get("late") === "1";
  const selected = params.get("d") ?? "";
  const [qText, setQText] = useState(q);
  const [data, setData] = useState<AvailableOut | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [detail, setDetail] = useState<AvailableDemandOut | null>(null);
  const [detailErr, setDetailErr] = useState<string | null>(null);
  const [used, setUsed] = useState<{ node: string; supply: string; out: AvailableSupplyOut } | null>(null);
  const [usedLoading, setUsedLoading] = useState(false);

  const update = useCallback(
    (patch: Record<string, string>) => {
      const next = new URLSearchParams(params);
      for (const [k, v] of Object.entries(patch)) {
        if (v) next.set(k, v);
        else next.delete(k);
      }
      setParams(next, { replace: true });
    },
    [params, setParams],
  );

  useEffect(() => {
    const h = setTimeout(() => {
      if (qText !== q) update({ q: qText });
    }, SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(h);
  }, [qText, q, update]);

  useEffect(() => {
    if (!loaded) return;
    const ac = new AbortController();
    setLoading(true);
    setError(null);
    api
      .available(sid, { q, late_only: lateOnly, limit: 500 }, ac.signal)
      .then(setData)
      .catch((e) => {
        if (!isAbort(e)) setError(errorText(e));
      })
      .finally(() => setLoading(false));
    return () => ac.abort();
  }, [sid, q, lateOnly, loaded, version]);

  useEffect(() => {
    setUsed(null);
    if (!loaded || !selected) {
      setDetail(null);
      return;
    }
    const ac = new AbortController();
    setDetailErr(null);
    api
      .availableDemand(sid, selected, ac.signal)
      .then(setDetail)
      .catch((e) => {
        if (!isAbort(e)) {
          setDetail(null);
          setDetailErr(errorText(e));
        }
      });
    return () => ac.abort();
  }, [sid, selected, loaded, version]);

  const showUsed = useCallback(
    (node: string, supply: string) => {
      setUsedLoading(true);
      api
        .availableSupply(sid, { node, supply })
        .then((out) => setUsed({ node, supply, out }))
        .catch((e) => setDetailErr(errorText(e)))
        .finally(() => setUsedLoading(false));
    },
    [sid],
  );

  const columns: ColumnsType<AvailDemand> = useMemo(
    () => [
      { title: t("promise.cols.demand"), dataIndex: "demand", width: 190, ellipsis: true },
      { title: t("promise.cols.node"), dataIndex: "node", width: 260, ellipsis: true },
      { title: t("promise.cols.due"), dataIndex: "due", width: 110 },
      { title: t("promise.cols.qty"), dataIndex: "qty", width: 90, align: "right", render: (v: number) => fmt(v) },
      { title: t("promise.cols.priority"), dataIndex: "priority", width: 80, align: "right" },
      {
        title: t("promise.cols.available"),
        dataIndex: "available_date",
        width: 120,
        render: (v: string | null, r) => <DateCell date={v} due={r.due} />,
      },
      { title: t("promise.cols.onTime"), dataIndex: "on_time_qty", width: 100, align: "right", render: (v: number) => fmt(v) },
      { title: t("promise.cols.late"), dataIndex: "late_qty", width: 90, align: "right", render: (v: number) => fmt(v) },
      {
        title: t("promise.cols.lateDays"),
        dataIndex: "late_days",
        width: 90,
        align: "right",
        render: (v: number | null) => (v === null ? "–" : v > 0 ? <b className="ds-pr__late">{v}</b> : 0),
      },
      {
        title: t("promise.cols.gating"),
        key: "gating",
        width: 260,
        render: (_v, r) =>
          r.gating_node ? (
            <span>
              <span className="ds-pr__mono">{r.gating_node}</span> <ReasonTag reason={r.gating_reason} />
              {r.gating_constraint ? <Tag>{r.gating_constraint}</Tag> : null}
            </span>
          ) : (
            "–"
          ),
      },
      {
        title: t("promise.cols.segments"),
        key: "segments",
        render: (_v, r) => <Segments segs={r.segments} due={r.due} />,
      },
    ],
    [t],
  );

  const chainCols: ColumnsType<ConsumedRow> = useMemo(
    () => [
      {
        title: t("promise.chain.level"),
        dataIndex: "level",
        width: 70,
        render: (v: number) => <span className="ds-pr__lvl">{v}</span>,
      },
      {
        title: t("promise.chain.node"),
        dataIndex: "node",
        ellipsis: true,
        render: (v: string, r) => <span style={{ paddingLeft: r.level * 14 }} className="ds-pr__mono">{v}</span>,
      },
      { title: t("promise.chain.supply"), dataIndex: "supply", width: 200, ellipsis: true },
      {
        title: t("promise.chain.kind"),
        dataIndex: "kind",
        width: 90,
        render: (v: string) => t(`promise.kind.${v}`, { defaultValue: v }),
      },
      { title: t("promise.chain.qty"), dataIndex: "qty", width: 90, align: "right", render: (v: number) => fmt(v) },
      { title: t("promise.chain.need"), dataIndex: "need_date", width: 110 },
      {
        title: t("promise.chain.available"),
        dataIndex: "available_date",
        width: 120,
        render: (v: string | null, r) => <DateCell date={v} due={r.need_date} />,
      },
      {
        title: "",
        key: "act",
        width: 120,
        render: (_v, r) =>
          r.supply !== "None" ? (
            <Button size="small" type="link" onClick={() => showUsed(r.node, r.supply)}>
              {t("promise.chain.whoUses")}
            </Button>
          ) : null,
      },
    ],
    [t, showUsed],
  );

  const usedCols: ColumnsType<WhereConsumedRow> = useMemo(
    () => [
      { title: t("promise.used.demand"), dataIndex: "demand", ellipsis: true },
      { title: t("promise.used.qty"), dataIndex: "qty", width: 110, align: "right", render: (v: number) => fmt(v) },
      { title: t("promise.used.level"), dataIndex: "level", width: 80, align: "right" },
      { title: t("promise.used.need"), dataIndex: "need_date", width: 110 },
      {
        title: t("promise.used.available"),
        dataIndex: "available_date",
        width: 120,
        render: (v: string | null, r) => <DateCell date={v} due={r.need_date} />,
      },
    ],
    [t],
  );

  if (!loaded) {
    return (
      <div className="ds-page">
        <PageHeader kind="balance" object={t("promise.object")} title={t("promise.title")} />
        <Card>
          <EmptyState title={t("promise.notLoaded")} text={t("promise.notLoadedText")} />
        </Card>
      </div>
    );
  }

  const d = detail?.demand;
  return (
    <div className="ds-page ds-page--fluid">
      <PageHeader
        kind="balance"
        object={t("promise.object")}
        title={t("promise.title")}
        meta={
          <>
            {t("page.scenario", { ns: "workbooks" })}
            <b>{scenarioLabel(current, sid)}</b>
            {` · ${t("promise.meta")}`}
          </>
        }
        highlights={
          data
            ? [
                { label: t("promise.kpi.demands"), value: fmt(data.demands) },
                { label: t("promise.kpi.late"), value: fmt(data.late_demands) },
                { label: t("promise.kpi.ms"), value: `${fmt(data.ms)} ms` },
              ]
            : []
        }
      />
      {error ? <Alert type="error" showIcon message={t("promise.loadError")} description={error} /> : null}
      <Card
        title={t("promise.list.title")}
        count={data?.total}
        flush
        extra={
          <span className="ds-pr__tools">
            <Input.Search
              size="small"
              allowClear
              value={qText}
              placeholder={t("promise.search")}
              onChange={(e) => setQText(e.target.value)}
              style={{ width: 280 }}
            />
            <span className="ds-pr__tool">
              <Switch size="small" checked={lateOnly} onChange={(v) => update({ late: v ? "1" : "" })} />
              {t("promise.lateOnly")}
            </span>
          </span>
        }
        foot={<span className="ds-pr__foot">{t("promise.list.foot")}</span>}
      >
        <Table<AvailDemand>
          size="small"
          rowKey="demand"
          loading={loading}
          columns={columns}
          dataSource={data?.rows ?? []}
          pagination={{ pageSize: 12, showSizeChanger: false }}
          scroll={{ x: 1700 }}
          className="ds-pr__clickable"
          rowClassName={(r) => (r.demand === selected ? "ds-pr__row--sel" : "")}
          onRow={(r) => ({ onClick: () => update({ d: r.demand === selected ? "" : r.demand }) })}
          locale={{ emptyText: t("promise.list.empty") }}
        />
      </Card>
      {detailErr ? <Alert type="warning" showIcon message={detailErr} /> : null}
      {d ? (
        <div className="ds-pr__grid">
          <Card
            title={t("promise.chain.title", { demand: d.demand })}
            count={detail?.consumed.length}
            flush
            foot={<span className="ds-pr__foot">{t("promise.chain.foot")}</span>}
          >
            <div className="ds-pr__summary">
              <span>
                {t("promise.summary.due")} <b>{d.due}</b>
              </span>
              <span>
                {t("promise.summary.available")} <DateCell date={d.available_date} due={d.due} />
              </span>
              <span>
                {t("promise.summary.onTime")} <b>{fmt(d.on_time_qty)}</b> / {fmt(d.qty)}
              </span>
              {d.gating_node ? (
                <span>
                  {t("promise.summary.gating")} <b className="ds-pr__mono">{d.gating_part}</b> <ReasonTag reason={d.gating_reason} />
                </span>
              ) : null}
              <Segments segs={d.segments} due={d.due} />
            </div>
            <Table<ConsumedRow>
              size="small"
              rowKey={(r, i) => `${r.level}|${r.node}|${r.supply}|${i}`}
              columns={chainCols}
              dataSource={detail?.consumed ?? []}
              pagination={{ pageSize: 15, showSizeChanger: false }}
              rowClassName={(r) => (r.late ? "ds-pr__row--late" : "")}
            />
          </Card>
          <div className="ds-pr__side">
            <Card title={t("promise.lateSupply.title")} count={detail?.late.length} flush>
              <Table<ConsumedRow>
                size="small"
                rowKey={(r, i) => `${r.node}|${r.supply}|${i}`}
                columns={chainCols}
                dataSource={detail?.late ?? []}
                pagination={false}
                locale={{ emptyText: t("promise.lateSupply.empty") }}
              />
            </Card>
            <Card
              title={used ? t("promise.used.title", { supply: used.supply }) : t("promise.used.titleEmpty")}
              count={used?.out.rows.length}
              flush
              foot={<span className="ds-pr__foot">{t("promise.used.foot")}</span>}
            >
              {used ? (
                <Table<WhereConsumedRow>
                  size="small"
                  loading={usedLoading}
                  rowKey={(r, i) => `${r.demand}|${i}`}
                  columns={usedCols}
                  dataSource={used.out.rows}
                  pagination={false}
                />
              ) : (
                <EmptyState title={t("promise.used.pick")} text={t("promise.used.pickText")} />
              )}
            </Card>
          </div>
        </div>
      ) : (
        <Card>
          <EmptyState title={t("promise.chain.pick")} text={t("promise.chain.pickText")} />
        </Card>
      )}
    </div>
  );
}
