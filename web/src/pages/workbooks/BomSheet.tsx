/* BOM view worksheet (CONTRACTS.md §50, §51): the bill of material of one
 * part as a tree — down = explode components, up = where-used. Rows come flat
 * with parent_id; the tree is rebuilt here. Clicking a part re-roots (not in
 * the compact dashboard tile).
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, Button, Input, InputNumber, Popconfirm, Segmented, Select, Switch, Table, Tag, Tooltip } from "antd";
import type { ColumnsType } from "antd/es/table";
import { SearchOutlined, SettingOutlined } from "@ant-design/icons";
import { api, errorText, isAbort, type BomConfig, type BomDirection, type BomOut, type BomRow, type Worksheet } from "../../api";
import { EmptyState, fmt, fmtNum, Lamp } from "../../components";
import { PartSearch, useSites } from "./NetworkSheet";
import { numberFormat, tw } from "./useWorkbooks";
import "./workbooks.css";

// ------------------------------------------------------------- config

export const BOM_LEVELS = { min: 1, max: 12, def: 8 };
export const BOM_DIRECTIONS: BomDirection[] = ["down", "up"];
export const directionLabel = (d: BomDirection): string => tw(`bom.directions.${d}`);

export function normalizeBom(b?: BomConfig): Required<BomConfig> {
  const lv = typeof b?.levels === "number" && Number.isFinite(b.levels) ? Math.round(b.levels) : BOM_LEVELS.def;
  return {
    part: (b?.part ?? "").trim(),
    site: (b?.site ?? "").trim(),
    direction: b?.direction === "up" ? "up" : "down",
    levels: Math.max(BOM_LEVELS.min, Math.min(BOM_LEVELS.max, lv)),
    include_expired: b?.include_expired ?? true,
  };
}

// --------------------------------------------------------------- tree

/** A BomRow as antd's tree table wants it: `children` is the child array, the API's child count moves to `childCount`. */
type TreeRow = Omit<BomRow, "children"> & { key: string; childCount: number; children?: TreeRow[] };

/** Flat depth-first rows → nested tree; rows whose parent is missing become roots. */
function buildTree(rows: BomRow[], keep?: Set<string>): TreeRow[] {
  const nodes = new Map<string, TreeRow>();
  rows.forEach((r) => {
    if (keep && !keep.has(r.id)) return;
    const { children: childCount, ...rest } = r;
    nodes.set(r.id, { ...rest, key: r.id, childCount });
  });
  const roots: TreeRow[] = [];
  nodes.forEach((n) => {
    const parent = n.parent_id ? nodes.get(n.parent_id) : undefined;
    if (parent) (parent.children ??= []).push(n);
    else roots.push(n);
  });
  return roots;
}

/** Ids matching the filter plus all their ancestors (so the path stays visible). */
function matchSet(rows: BomRow[], q: string): Set<string> | undefined {
  const s = q.trim().toLowerCase();
  if (!s) return undefined;
  const byId = new Map(rows.map((r) => [r.id, r]));
  const keep = new Set<string>();
  rows.forEach((r) => {
    if (!`${r.part} ${r.site} ${r.node}`.toLowerCase().includes(s)) return;
    let cur: BomRow | undefined = r;
    while (cur && !keep.has(cur.id)) {
      keep.add(cur.id);
      cur = cur.parent_id ? byId.get(cur.parent_id) : undefined;
    }
  });
  return keep;
}

const fmtQ = (v: number | null | undefined, digits = 3): string => {
  if (v === null || v === undefined) return "";
  if (v === 0) return "0";
  return numberFormat(digits).format(v);
};

const fmtPct = (v: number | null | undefined): string => (v === null || v === undefined ? "" : `${fmtQ(v * 100, 1)}%`);

// -------------------------------------------------------------- sheet

interface Props {
  ws: Worksheet;
  sid: string;
  version: number;
  refreshKey?: string;
  /** dashboard tile: no bar, fewer columns, no re-rooting */
  compact?: boolean;
  /** opens the sheet editor with the bar's current (unsaved) config */
  onOpenSettings?: (cfg: BomConfig) => void;
}

export default function BomSheet({ ws, sid, version, refreshKey, compact = false, onOpenSettings }: Props) {
  const { t } = useTranslation("workbooks");
  const [cfg, setCfg] = useState<Required<BomConfig>>(() => normalizeBom(ws.bom));
  const [data, setData] = useState<BomOut | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [retry, setRetry] = useState(0);
  const [qInput, setQInput] = useState("");
  const [q, setQ] = useState("");
  const [expanded, setExpanded] = useState<string[]>([]);
  const wrapRef = useRef<HTMLDivElement>(null);
  const sites = useSites(sid);

  useEffect(() => setCfg(normalizeBom(ws.bom)), [ws]);

  useEffect(() => {
    if (qInput === q) return;
    const tm = setTimeout(() => setQ(qInput), 250);
    return () => clearTimeout(tm);
  }, [qInput, q]);

  useEffect(() => {
    if (!cfg.part) {
      setData(null);
      setError(null);
      return;
    }
    const ac = new AbortController();
    setLoading(true);
    api
      .bom(sid, { part: cfg.part, site: cfg.site, direction: cfg.direction, levels: cfg.levels, include_expired: cfg.include_expired }, ac.signal)
      .then((o) => {
        setData(o);
        setError(null);
      })
      .catch((e: unknown) => {
        if (isAbort(e)) return;
        setData(null);
        setError(errorText(e));
      })
      .finally(() => {
        if (!ac.signal.aborted) setLoading(false);
      });
    return () => ac.abort();
  }, [sid, cfg, version, refreshKey, retry]);

  const rows = useMemo(() => data?.rows ?? [], [data]);
  const keep = useMemo(() => matchSet(rows, q), [rows, q]);
  const tree = useMemo(() => buildTree(rows, keep), [rows, keep]);
  const allIds = useMemo(() => rows.filter((r) => r.children > 0).map((r) => r.id), [rows]);

  // default: two levels open; a filter opens everything that matched
  useEffect(() => {
    setExpanded(keep ? Array.from(keep) : rows.filter((r) => r.level < 2 && r.children > 0).map((r) => r.id));
  }, [rows, keep]);

  const patch = useCallback((p: Partial<BomConfig>) => setCfg((c) => normalizeBom({ ...c, ...p })), []);

  const stats = useMemo(() => {
    const depth = rows.reduce((m, r) => Math.max(m, r.level), 0);
    const expired = rows.filter((r) => !r.effective).length;
    const shortage = rows.filter((r) => r.shortage).length;
    return { depth, expired, shortage };
  }, [rows]);

  const effText = useCallback(
    (r: Pick<BomRow, "effective_in" | "effective_out">): string => {
      if (!r.effective_in && !r.effective_out) return t("bom.open");
      return `${r.effective_in ?? "…"} – ${r.effective_out ?? "…"}`;
    },
    [t],
  );

  const columns = useMemo<ColumnsType<TreeRow>>(() => {
    const typeChip = (ty: string) => <span className="ds-net-type">{ty || "—"}</span>;
    const partCell = (r: TreeRow) => {
      const isRoot = r.level === 0;
      const name = (
        <span className={isRoot ? "ds-bom-root" : undefined}>
          {r.part}
          {r.cycle ? (
            <Tag className="ds-bom-cycle" color="warning" bordered={false}>
              {t("bom.cycle")}
            </Tag>
          ) : null}
          {!r.effective ? (
            <Tag className="ds-bom-cycle" bordered={false}>
              {t("bom.expired")}
            </Tag>
          ) : null}
        </span>
      );
      if (compact || isRoot) return name;
      return (
        <Popconfirm
          title={t("bom.rerootTitle", { part: r.part, site: r.site })}
          okText={t("bom.rerootOk")}
          cancelText={t("bom.cancel")}
          icon={null}
          onConfirm={() => patch({ part: r.part, site: r.site })}
        >
          <span className="ds-bom-part" title={t("bom.rerootTip")}>
            {name}
          </span>
        </Popconfirm>
      );
    };
    const num = (title: string, key: keyof TreeRow, render: (r: TreeRow) => string, width = 90): ColumnsType<TreeRow>[number] => ({
      title,
      key,
      width,
      align: "right",
      className: "num",
      render: (_, r) => render(r),
    });
    const full: ColumnsType<TreeRow> = [
      { title: t("bom.cols.part"), key: "part", width: compact ? 200 : 260, ellipsis: true, render: (_, r) => partCell(r) },
      { title: t("bom.cols.site"), dataIndex: "site", key: "site", width: 70 },
      ...(compact ? [] : [{ title: t("bom.cols.type"), key: "type", width: 90, render: (_: unknown, r: TreeRow) => typeChip(r.type) }]),
      num(t("bom.cols.qty"), "qty_per", (r) => fmtQ(r.qty_per)),
      num(t("bom.cols.cumQty"), "cum_qty", (r) => fmtQ(r.cum_qty, 4), 110),
      ...(compact
        ? []
        : [
            num(t("bom.cols.scrap"), "scrap", (r) => fmtPct(r.scrap), 70),
            num(t("bom.cols.yield"), "yield", (r) => fmtPct(r.yield), 70),
            { title: t("bom.cols.bomType"), dataIndex: "bom_type", key: "bom_type", width: 90, render: (v: string | null) => v ?? "" },
            num(t("bom.cols.optionRatio"), "option_ratio", (r) => (r.option_ratio === null || r.option_ratio === undefined ? "" : fmtQ(r.option_ratio, 2)), 100),
            { title: t("bom.cols.alternate"), dataIndex: "alternate", key: "alternate", width: 80, render: (v: string | null) => v ?? "" },
            {
              title: t("bom.cols.effective"),
              key: "eff",
              width: 190,
              render: (_: unknown, r: TreeRow) => <span className={r.effective ? undefined : "muted"}>{effText(r)}</span>,
            },
            num(t("bom.cols.leadTime"), "lead_time", (r) => (r.lead_time === null ? "" : t("bom.days", { v: fmtQ(r.lead_time, 1) })), 90),
          ]),
      num(t("bom.cols.onhand"), "onhand", (r) => fmtNum(r.onhand) || "–", 90),
      {
        title: t("bom.cols.late"),
        key: "late",
        width: 90,
        render: (_, r) => (
          <span className={r.shortage ? "ds-lamp--moved-worse" : undefined}>
            <Lamp days={r.late_days} />
          </span>
        ),
      },
    ];
    return full;
  }, [compact, patch, t, effText]);

  const rootLabel = data ? `${data.root.part} @ ${data.root.site}` : cfg.part;

  return (
    <div className="ds-sheet ds-bom">
      {compact ? null : (
        <div className="ds-sheet__bar">
          <span className="ds-sheet__name">{ws.name}</span>
          {onOpenSettings ? (
            <Button size="small" icon={<SettingOutlined />} onClick={() => onOpenSettings(cfg)}>
              {t("bom.settings")}
            </Button>
          ) : null}
          <span className="ds-sheet__sep">|</span>
          <span className="muted">{t("bom.part")}</span>
          <PartSearch sid={sid} value={cfg.part} onPick={(part, site) => patch({ part, site })} />
          <span className="muted">{t("bom.site")}</span>
          <Select
            size="small"
            allowClear
            showSearch
            placeholder={t("bom.firstSite")}
            value={cfg.site || undefined}
            options={Array.from(new Set([...sites, ...(cfg.site ? [cfg.site] : [])]))
              .sort()
              .map((s) => ({ value: s, label: s }))}
            onChange={(v) => patch({ site: v ?? "" })}
            style={{ width: 110 }}
            popupMatchSelectWidth={false}
          />
          <Segmented
            size="small"
            value={cfg.direction}
            onChange={(v) => patch({ direction: v as BomDirection })}
            options={BOM_DIRECTIONS.map((k) => ({ value: k, label: directionLabel(k) }))}
          />
          <span className="muted">{t("bom.levels")}</span>
          <InputNumber size="small" min={BOM_LEVELS.min} max={BOM_LEVELS.max} value={cfg.levels} onChange={(v) => patch({ levels: v ?? BOM_LEVELS.def })} style={{ width: 60 }} />
          <span className="muted">{t("bom.includeExpired")}</span>
          <Switch size="small" checked={cfg.include_expired} onChange={(v) => patch({ include_expired: v })} />
          <Input
            size="small"
            allowClear
            prefix={<SearchOutlined style={{ color: "var(--ds-muted)" }} />}
            placeholder={t("bom.filterPlaceholder")}
            value={qInput}
            onChange={(e) => setQInput(e.target.value)}
            style={{ width: 170 }}
          />
          <span className="ds-toolbar__spacer" />
          <Button size="small" onClick={() => setExpanded(allIds)} disabled={!allIds.length}>
            {t("bom.expandAll")}
          </Button>
          <Button size="small" onClick={() => setExpanded([])} disabled={!allIds.length}>
            {t("bom.collapseAll")}
          </Button>
        </div>
      )}

      {!cfg.part ? (
        <EmptyState
          title={t("bom.emptyTitle")}
          text={compact ? t("bom.emptyTextCompact") : t("bom.emptyText")}
          action={!compact && onOpenSettings ? <Button onClick={() => onOpenSettings(cfg)}>{t("bom.settings")}</Button> : undefined}
          icon="⋮"
        />
      ) : (
        <>
          {error ? (
            <Alert
              className="ds-sheet__alert"
              type="error"
              showIcon
              message={error}
              action={
                <Button size="small" onClick={() => setRetry((n) => n + 1)}>
                  {t("bom.retry")}
                </Button>
              }
            />
          ) : null}
          <div className={`ds-sheet__grid${compact ? " ds-sheet__grid--compact" : ""}`} data-ui="">
            <div className="ds-bom-scroll" ref={wrapRef}>
              <Table<TreeRow>
                size="small"
                rowKey="key"
                columns={columns}
                dataSource={tree}
                loading={loading}
                pagination={false}
                sticky={{ getContainer: () => wrapRef.current ?? window }}
                expandable={{
                  expandedRowKeys: expanded,
                  onExpandedRowsChange: (keys) => setExpanded(keys.map(String)),
                  indentSize: 16,
                }}
                rowClassName={(r) => [r.effective ? "" : "ds-bom-row--expired", r.level === 0 ? "ds-bom-row--root" : ""].filter(Boolean).join(" ")}
                locale={{ emptyText: loading ? " " : q ? t("bom.noMatch") : t("bom.noBom") }}
                scroll={{ x: "max-content" }}
              />
            </div>
          </div>
          {compact ? (
            data && (data.truncated || stats.expired) ? (
              <div className="ds-widget-foot">
                {data.truncated ? t("bom.truncatedShort") : ""}
                {data.truncated && stats.expired ? " · " : ""}
                {stats.expired ? t("bom.expiredRows", { count: fmt(stats.expired) }) : ""}
              </div>
            ) : null
          ) : (
            <div className="ds-sheet__foot">
              {data ? (
                <span>
                  {t("bom.foot", { root: rootLabel, direction: directionLabel(data.direction), total: fmt(data.total), depth: stats.depth })}
                  {stats.shortage ? (
                    <>
                      {" · "}
                      {t("bom.shortRows")} <b className="ds-lamp--moved-worse">{fmt(stats.shortage)}</b>
                    </>
                  ) : null}
                  {stats.expired ? ` · ${t("bom.expiredRows", { count: fmt(stats.expired) })}` : ""}
                </span>
              ) : null}
              {data?.truncated ? <span className="muted">{t("bom.truncated")}</span> : null}
              <span className="ds-toolbar__spacer" />
              {data ? (
                <Tooltip title={t("bom.asOfTip")}>
                  <span className="muted">{t("bom.asOf", { date: data.as_of })}</span>
                </Tooltip>
              ) : null}
            </div>
          )}
        </>
      )}
    </div>
  );
}
