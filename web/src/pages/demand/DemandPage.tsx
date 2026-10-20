/* Demand Conversion — the Account Manager workspace (CONTRACTS.md §56.3).
 *
 * Customer demand (Inbox) is converted into JDP / SNP allocations
 * (Allocation), which the AM may trim or shift before publishing them into
 * the forecast. Allocation edits go through the normal what-if flow: they
 * collect in the shared pending store (slot "demand" × scenario) and are
 * applied by "Simulate", exactly like a workbook. Convert and Publish only
 * make sense on a branch — Enterprise Data is read-only here as everywhere.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import type { CellClassParams, ColDef, ValueFormatterParams, ValueGetterParams } from "ag-grid-community";
import type { CustomCellRendererProps } from "ag-grid-react";
import { Alert, App as AntApp, Badge, Button, Dropdown, Popconfirm, Tabs, Tooltip } from "antd";
import { DownOutlined, ReloadOutlined, SendOutlined, SyncOutlined } from "@ant-design/icons";
import { api, errorText, isAbort, type DemandSummaryOut, type DemandSummaryRow, type DemandUnmapped, type Worksheet } from "../../api";
import { scenarioLabel, useScenario } from "../../app/scenario";
import { Card, EmptyState, KpiTile, ListView, PageHeader, StatusBadge, fmt } from "../../components";
import CrosstabSheet from "../workbooks/CrosstabSheet";
import SimulateBar, { BranchModal, pendingStoreKey, readPending, writePending, type PendingChange, type PendingMap } from "../workbooks/SimulateBar";
import TableSheet, { type Rec } from "../workbooks/TableSheet";
import { useTables } from "../workbooks/useWorkbooks";
import "../workbooks/workbooks.css";
import "./demand.css";

/** Pending-store slot shared by the grids on this page (per scenario). */
const STORE_ID = "demand";
const ALLOC_TABLE = "DemandAllocation";
const INBOX_TABLE = "CustomerDemand";

const INBOX_COLUMNS = ["CustomerId", "CustomerSite", "Product", "Category", "Month", "InputUoM", "Quantity", "Version", "Status", "ReceivedAt"];
const ALLOC_COLUMNS = [
  "CustomerId",
  "Product",
  "JDP",
  "CASDP",
  "SNP",
  "TM6",
  "Month",
  "RequestedQty",
  "RequestedWafers",
  "AllocatedQty",
  "AllocatedWafers",
  "AllocMonth",
  "Note",
  "Status",
  "UpdatedBy",
];

// ------------------------------------------------------------- helpers

function num(v: unknown): number | null {
  if (v === null || v === undefined || v === "") return null;
  const n = typeof v === "number" ? v : Number(v);
  return Number.isFinite(n) ? n : null;
}

/** (requested − allocated) / requested, in percent with one decimal; null when there is nothing to compare. */
export function cutPct(r: Rec | undefined): number | null {
  if (!r) return null;
  const req = num(r.RequestedQty);
  const alloc = num(r.AllocatedQty);
  if (req === null || alloc === null || req <= 0) return null;
  return Math.round(((req - alloc) / req) * 1000) / 10;
}

const isShifted = (r: Rec | undefined): boolean => !!r && !!r.AllocMonth && !!r.Month && String(r.AllocMonth) !== String(r.Month);

const pct = (v: number | null | undefined): string => (v === null || v === undefined || !Number.isFinite(v) ? "–" : `${fmt(v)}%`);

function ShiftedCell(p: CustomCellRendererProps<Rec>) {
  const { t } = useTranslation("planning");
  return p.value ? <StatusBadge kind="pending" label={t("demand.alloc.shiftedBadge")} /> : null;
}

/** The contract leaves `unmapped` loosely typed; accept strings or objects and show what is there. */
function unmappedRows(list: DemandUnmapped[]): Record<string, unknown>[] {
  return list.map((u, i) => (typeof u === "string" ? { product: u, __i: i } : { ...u, __i: i }));
}

const UNMAPPED_ORDER = ["customer", "CustomerId", "product", "Product", "month", "Month", "quantity", "Quantity", "reason", "error", "text"];

type PendingUpdate = PendingMap | ((p: PendingMap) => PendingMap);

// ----------------------------------------------------------------- page

export default function DemandPage() {
  const { t } = useTranslation("planning");
  const { message, notification, modal } = AntApp.useApp();
  const { sid, current, isBase, lockedBy, loaded, version, bump, refresh } = useScenario();
  const tables = useTables(sid);
  const metaOf = useCallback((name: string) => tables?.tables.find((x) => x.name === name), [tables]);

  // Pending edits — same slot discipline as WorkbookPage: state mirrors the
  // store for this page × scenario and writes through, so a scenario switch
  // never shows another scenario's yellow cells.
  const storeKey = pendingStoreKey(STORE_ID, sid);
  const [slot, setSlot] = useState(() => ({ key: storeKey, map: readPending(STORE_ID, sid) }));
  const pending = slot.key === storeKey ? slot.map : readPending(STORE_ID, sid);
  useEffect(() => {
    setSlot((s) => (s.key === storeKey ? s : { key: storeKey, map: readPending(STORE_ID, sid) }));
  }, [storeKey, sid]);
  const setPending = useCallback(
    (upd: PendingUpdate) => {
      setSlot((s) => {
        const cur = s.key === storeKey ? s.map : readPending(STORE_ID, sid);
        const next = typeof upd === "function" ? upd(cur) : upd;
        writePending(STORE_ID, sid, next);
        return { key: storeKey, map: next };
      });
    },
    [storeKey, sid],
  );
  const onPending = useCallback(
    (key: string, change: PendingChange | null) => {
      setPending((p) => {
        if (!change) {
          if (!(key in p)) return p;
          const rest = { ...p };
          delete rest[key];
          return rest;
        }
        return { ...p, [key]: change };
      });
    },
    [setPending],
  );
  const onKeep = useCallback(
    (keys: Set<string>) => setPending((p) => Object.fromEntries(Object.entries(p).filter(([k]) => keys.has(k)))),
    [setPending],
  );
  const pendingCount = Object.keys(pending).length;
  const pendingAlloc = useMemo(() => Object.values(pending).filter((p) => p.table === ALLOC_TABLE).length, [pending]);

  useEffect(() => {
    if (!pendingCount) return;
    const h = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", h);
    return () => window.removeEventListener("beforeunload", h);
  }, [pendingCount]);

  // Summary (KPIs, detail rows, unmapped) — refetched with the scenario version.
  const [summary, setSummary] = useState<{ sid: string; data: DemandSummaryOut } | null>(null);
  const [sumErr, setSumErr] = useState<string | null>(null);
  const [sumBusy, setSumBusy] = useState(false);
  const [tick, setTick] = useState(0);
  const reloadSummary = useCallback(() => setTick((x) => x + 1), []);
  useEffect(() => {
    if (!loaded) return;
    const ac = new AbortController();
    setSumBusy(true);
    api
      .demandSummary(sid, {}, ac.signal)
      .then((s) => {
        setSummary({ sid, data: s });
        setSumErr(null);
      })
      .catch((e) => {
        if (!isAbort(e)) setSumErr(errorText(e, t("demand.summaryError")));
      })
      .finally(() => {
        if (!ac.signal.aborted) setSumBusy(false);
      });
    return () => ac.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sid, loaded, version, tick]);
  const sum = summary && summary.sid === sid ? summary.data : null;
  const totals = sum?.totals;
  const unmapped = useMemo(() => unmappedRows(sum?.unmapped ?? []), [sum]);

  const [tab, setTab] = useState("inbox");
  const [branchOpen, setBranchOpen] = useState(false);
  const [converting, setConverting] = useState(false);
  const [publishing, setPublishing] = useState(false);

  // ------------------------------------------------------------ actions

  const runConvert = async (force: boolean) => {
    setConverting(true);
    try {
      const out = await api.demandConvert(sid, { force });
      message.success(t("demand.convert.done", { converted: fmt(out.converted), allocations: fmt(out.allocations) }));
      if (out.kept_edits) message.info(t("demand.convert.kept", { count: out.kept_edits }));
      if (out.warnings?.length) {
        notification.warning({
          message: t("demand.convert.warningsTitle", { count: out.warnings.length }),
          description: (
            <ul style={{ margin: 0, paddingLeft: 18, maxHeight: 240, overflow: "auto" }}>
              {out.warnings.slice(0, 50).map((w, i) => (
                <li key={i}>
                  {w.id ? <code style={{ fontSize: 12 }}>{w.id}</code> : null} {w.text}
                </li>
              ))}
            </ul>
          ),
          placement: "bottomRight",
          duration: 15,
        });
      }
      bump();
      void refresh();
      reloadSummary();
      setTab("allocation");
    } catch (e) {
      message.error(errorText(e, t("demand.convert.failed")));
    } finally {
      setConverting(false);
    }
  };

  const convert = (force: boolean) => {
    if (pendingAlloc > 0) {
      modal.confirm({
        title: t("demand.convert.confirmTitle", { count: pendingAlloc }),
        content: t("demand.convert.confirmText"),
        okText: t("demand.convert.ok"),
        cancelText: t("demand.cancel"),
        onOk: () => runConvert(force),
      });
    } else void runConvert(force);
  };

  const publish = async () => {
    setPublishing(true);
    try {
      const out = await api.demandPublish(sid, {});
      message.success(t("demand.publish.done", { published: fmt(out.published), rows: fmt(out.forecast_rows) }));
      bump();
      void refresh();
      reloadSummary();
    } catch (e) {
      message.error(errorText(e, t("demand.publish.failed")));
    } finally {
      setPublishing(false);
    }
  };

  // --------------------------------------------------------- worksheets

  const inboxWs = useMemo<Worksheet>(
    () => ({ id: "demand-inbox", name: t("demand.inbox.name"), kind: "table", source: INBOX_TABLE, columns: INBOX_COLUMNS, sort: { col: "Month", desc: false }, limit: 200 }),
    [t],
  );
  const allocWs = useMemo<Worksheet>(
    () => ({ id: "demand-alloc", name: t("demand.alloc.name"), kind: "table", source: ALLOC_TABLE, columns: ALLOC_COLUMNS, sort: { col: "Month", desc: false }, limit: 200 }),
    [t],
  );
  const summaryWs = useMemo<Worksheet>(
    () => ({
      id: "demand-summary",
      name: t("demand.summary.crosstabName"),
      kind: "crosstab",
      source: ALLOC_TABLE,
      crosstab: {
        rows: ["CustomerId", "Product"],
        cols: ["Month"],
        values: [
          { col: "RequestedQty", agg: "sum" },
          { col: "AllocatedQty", agg: "sum" },
        ],
        totals: true,
        limit: 500,
      },
    }),
    [t],
  );

  const allocRules = useMemo<Record<string, Record<string, (p: CellClassParams<Rec>) => boolean>>>(
    () => ({
      AllocatedQty: {
        "ds-cell-cut": (p) => {
          const c = cutPct(p.data);
          return c !== null && c > 0;
        },
        "ds-cell-over": (p) => {
          const c = cutPct(p.data);
          return c !== null && c < 0;
        },
      },
      AllocMonth: { "ds-cell-shifted": (p) => isShifted(p.data) },
    }),
    [],
  );

  const allocExtra = useMemo<ColDef<Rec>[]>(
    () => [
      {
        colId: "__cut",
        headerName: t("demand.alloc.cutPct"),
        width: 90,
        type: "numericColumn",
        cellClass: "ds-cell-num",
        headerClass: "ds-head-num",
        cellDataType: false,
        sortable: false,
        valueGetter: (p: ValueGetterParams<Rec>) => cutPct(p.data),
        valueFormatter: (p: ValueFormatterParams<Rec>) => pct(p.value as number | null),
        cellClassRules: {
          "ds-cell-cut": (p: CellClassParams<Rec>) => typeof p.value === "number" && p.value > 0,
          "ds-cell-over": (p: CellClassParams<Rec>) => typeof p.value === "number" && p.value < 0,
        },
      },
      {
        colId: "__shifted",
        headerName: t("demand.alloc.shifted"),
        width: 100,
        cellDataType: false,
        sortable: false,
        valueGetter: (p: ValueGetterParams<Rec>) => isShifted(p.data),
        cellRenderer: ShiftedCell,
      },
    ],
    [t],
  );

  // --------------------------------------------------------------- view

  if (!loaded) {
    return (
      <div className="ds-page">
        <PageHeader kind="scenario" object={t("demand.object")} title={t("demand.title")} />
        <Card>
          <EmptyState title={t("demand.notLoaded")} text={t("demand.notLoadedText")} />
        </Card>
      </div>
    );
  }

  const blocked = isBase ? t("demand.actions.baseTip") : lockedBy ? t("demand.actions.lockedTip", { owner: lockedBy }) : undefined;
  const publishBlocked = blocked ?? (pendingAlloc > 0 ? t("demand.actions.pendingTip") : undefined);

  const unmappedCols = (() => {
    const keys = new Set<string>();
    unmapped.forEach((r) => Object.keys(r).forEach((k) => k !== "__i" && keys.add(k)));
    const ordered = [...UNMAPPED_ORDER.filter((k) => keys.has(k)), ...[...keys].filter((k) => !UNMAPPED_ORDER.includes(k))];
    return ordered.map((k) => ({
      title: t(`demand.unmapped.cols.${k.toLowerCase()}`, { defaultValue: k }),
      dataIndex: k,
      key: k,
      render: (v: unknown) => (v === null || v === undefined || v === "" ? <span className="muted">—</span> : typeof v === "object" ? JSON.stringify(v) : String(v)),
    }));
  })();

  const detailRows = sum?.rows ?? [];

  return (
    <div className="ds-page ds-page--fluid ds-page--fill">
      <PageHeader
        kind="scenario"
        object={t("demand.object")}
        title={t("demand.title")}
        meta={
          <>
            {t("demand.meta", { scenario: scenarioLabel(current, sid) })}
            {totals ? <span className="muted"> · {t("demand.kpi.scope", { customers: fmt(totals.customers), products: fmt(totals.products) })}</span> : null}
          </>
        }
        actions={
          <>
            <Button icon={<ReloadOutlined />} onClick={reloadSummary} loading={sumBusy}>
              {t("demand.actions.refresh")}
            </Button>
            <Tooltip title={blocked ?? t("demand.actions.convertTip")}>
              <Dropdown.Button
                onClick={() => convert(false)}
                loading={converting}
                disabled={!!blocked}
                icon={<DownOutlined />}
                menu={{ items: [{ key: "force", label: t("demand.actions.convertForce"), onClick: () => convert(true) }] }}
              >
                <SyncOutlined /> {t("demand.actions.convert")}
              </Dropdown.Button>
            </Tooltip>
            <Tooltip title={publishBlocked ?? t("demand.actions.publishTip")}>
              <span>
                <Popconfirm
                  title={t("demand.publish.title")}
                  description={t("demand.publish.text")}
                  okText={t("demand.publish.ok")}
                  cancelText={t("demand.cancel")}
                  onConfirm={publish}
                  disabled={!!publishBlocked}
                >
                  <Button type="primary" icon={<SendOutlined />} disabled={!!publishBlocked} loading={publishing}>
                    {t("demand.actions.publish")}
                  </Button>
                </Popconfirm>
              </span>
            </Tooltip>
            <SimulateBar sid={sid} isBase={isBase} lockedBy={lockedBy} pending={pending} onKeep={onKeep} onDiscard={() => setPending({})} onBranch={() => setBranchOpen(true)} />
          </>
        }
      />

      {sumErr ? <Alert type="warning" showIcon message={sumErr} style={{ marginBottom: 12 }} /> : null}
      {unmapped.length ? (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 12 }}
          message={t("demand.unmapped.alertTitle", { count: unmapped.length })}
          description={t("demand.unmapped.alertText")}
          action={
            <Button size="small" onClick={() => setTab("unmapped")}>
              {t("demand.tabs.unmapped")}
            </Button>
          }
        />
      ) : null}

      <div className="ds-kpis" style={{ marginBottom: 12 }}>
        <KpiTile label={t("demand.kpi.requested")} value={totals?.requested} good="up" />
        <KpiTile label={t("demand.kpi.allocated")} value={totals?.allocated} good="up" />
        <KpiTile label={t("demand.kpi.cutPct")} value={totals?.cut_pct} suffix="%" />
        <KpiTile label={t("demand.kpi.wafersReq")} value={totals?.wafers_req} good="up" />
        <KpiTile label={t("demand.kpi.wafersAlloc")} value={totals?.wafers_alloc} good="up" />
      </div>

      <Tabs
        className="ds-wb-tabs"
        activeKey={tab}
        onChange={setTab}
        items={[
          {
            key: "inbox",
            label: t("demand.tabs.inbox"),
            children: (
              <Card fill flush>
                <TableSheet
                  ws={inboxWs}
                  sid={sid}
                  isBase={isBase}
                  lockedBy={lockedBy}
                  version={version}
                  meta={metaOf(INBOX_TABLE)}
                  pending={pending}
                  onPending={onPending}
                  onBranch={() => setBranchOpen(true)}
                  readOnly
                />
              </Card>
            ),
          },
          {
            key: "allocation",
            label: (
              <span>
                {t("demand.tabs.allocation")}
                {pendingAlloc ? <Badge className="ds-wb-tab__count" count={pendingAlloc} size="small" color="#DD7A01" title={t("demand.pendingTab", { count: pendingAlloc })} /> : null}
              </span>
            ),
            children: (
              <Card fill flush>
                <div className="ds-demand-legend">
                  <span className="ds-swatch" style={{ background: "var(--ds-warning)" }} />
                  {t("demand.alloc.legendCut")}
                  <span className="ds-swatch" style={{ background: "var(--ds-success)" }} />
                  {t("demand.alloc.legendOver")}
                  <span className="ds-swatch" style={{ background: "var(--ds-warning-soft)", border: "1px solid var(--ds-warning)" }} />
                  {t("demand.alloc.legendShifted")}
                  <span className="muted"> · {t("demand.alloc.legendEdit")}</span>
                </div>
                <TableSheet
                  ws={allocWs}
                  sid={sid}
                  isBase={isBase}
                  lockedBy={lockedBy}
                  version={version}
                  meta={metaOf(ALLOC_TABLE)}
                  pending={pending}
                  onPending={onPending}
                  onBranch={() => setBranchOpen(true)}
                  extraCellClassRules={allocRules}
                  extraColumns={allocExtra}
                />
              </Card>
            ),
          },
          {
            key: "summary",
            label: t("demand.tabs.summary"),
            children: (
              <div className="ds-stack">
                <Card fill flush>
                  <CrosstabSheet ws={summaryWs} sid={sid} version={version} refreshKey={String(tick)} />
                </Card>
                <Card title={t("demand.summary.detailTitle")} count={detailRows.length} flush>
                  {detailRows.length === 0 ? (
                    <EmptyState title={t("demand.summary.empty")} text={t("demand.summary.emptyText")} />
                  ) : (
                    <ListView<DemandSummaryRow>
                      rowKey={(r, i) => `${r.customer}|${r.product}|${r.month}|${i ?? 0}`}
                      size="small"
                      loading={sumBusy}
                      dataSource={detailRows}
                      pagination={{ pageSize: 25, showSizeChanger: false, hideOnSinglePage: true, size: "small" }}
                      columns={[
                        { title: t("demand.summary.cols.customer"), dataIndex: "customer", width: 130 },
                        { title: t("demand.summary.cols.product"), dataIndex: "product", width: 150 },
                        { title: t("demand.summary.cols.jdp"), dataIndex: "jdp", width: 130, render: (v: string) => v || <span className="muted">—</span> },
                        { title: t("demand.summary.cols.casdp"), dataIndex: "casdp", width: 130, render: (v: string) => v || <span className="muted">—</span> },
                        { title: t("demand.summary.cols.month"), dataIndex: "month", width: 90 },
                        { title: t("demand.summary.cols.requested"), dataIndex: "requested", width: 110, align: "right", className: "num", render: (v: number) => fmt(v) },
                        {
                          title: t("demand.summary.cols.allocated"),
                          dataIndex: "allocated",
                          width: 110,
                          align: "right",
                          className: "num",
                          render: (v: number, r) => <span className={r.allocated < r.requested ? "ds-cell-cut" : undefined}>{fmt(v)}</span>,
                        },
                        {
                          title: t("demand.summary.cols.cutPct"),
                          dataIndex: "cut_pct",
                          width: 90,
                          align: "right",
                          className: "num",
                          render: (v: number) => <span className={v > 0 ? "ds-cell-cut" : undefined}>{pct(v)}</span>,
                        },
                        { title: t("demand.summary.cols.wafersReq"), dataIndex: "wafers_req", width: 110, align: "right", className: "num", render: (v: number | null) => fmt(v) },
                        { title: t("demand.summary.cols.wafersAlloc"), dataIndex: "wafers_alloc", width: 110, align: "right", className: "num", render: (v: number | null) => fmt(v) },
                        {
                          title: t("demand.summary.cols.status"),
                          key: "status",
                          width: 170,
                          render: (_: unknown, r) => (
                            <span style={{ display: "inline-flex", gap: 6 }}>
                              {r.published ? <StatusBadge kind="committed" label={t("demand.summary.published")} /> : <StatusBadge kind="active" label={t("demand.summary.draft")} />}
                              {r.shifted ? <StatusBadge kind="pending" label={t("demand.summary.shifted")} /> : null}
                            </span>
                          ),
                        },
                      ]}
                    />
                  )}
                </Card>
              </div>
            ),
          },
          {
            key: "unmapped",
            label: (
              <span>
                {t("demand.tabs.unmapped")}
                {unmapped.length ? <Badge className="ds-wb-tab__count" count={unmapped.length} size="small" color="#BA0517" /> : null}
              </span>
            ),
            children: (
              <Card title={t("demand.unmapped.title")} count={unmapped.length} flush>
                {unmapped.length === 0 ? (
                  <EmptyState title={t("demand.unmapped.empty")} text={t("demand.unmapped.emptyText")} icon="✓" />
                ) : (
                  <ListView<Record<string, unknown>>
                    rowKey={(r) => String(r.__i)}
                    size="small"
                    dataSource={unmapped}
                    pagination={{ pageSize: 50, showSizeChanger: false, hideOnSinglePage: true, size: "small" }}
                    columns={unmappedCols}
                  />
                )}
              </Card>
            ),
          },
        ]}
      />

      <BranchModal open={branchOpen} parentSid={sid} onClose={() => setBranchOpen(false)} />
    </div>
  );
}
