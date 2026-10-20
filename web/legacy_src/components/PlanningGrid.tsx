/* The heart of the workspace: Kinaxis' "Summary (By Part)" as an AG-Grid.
 * Rows are part×site nodes, columns are time buckets, cells are one measure
 * (§31) — or {a, b, d} against the base scenario in compare mode (§32).
 *
 * Paging and sorting are server-side: offset/limit/sort/desc go to the
 * endpoint and the grid only ever holds one page. Row and column
 * virtualisation are AG-Grid defaults and stay on.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { AgGridReact, type CustomCellRendererProps, type CustomNoRowsOverlayProps } from "ag-grid-react";
import type {
  CellClassParams,
  ColDef,
  ColGroupDef,
  ITooltipParams,
  RowClickedEvent,
  SelectionChangedEvent,
  SortChangedEvent,
  ValueFormatterParams,
  ValueGetterParams,
} from "ag-grid-community";
import { Button, Select } from "antd";
import {
  api,
  ApiError,
  isAbort,
  type CompareCell,
  type PivotOut,
  type PivotRow,
  type PivotSort,
} from "../api";
import { agTheme } from "../theme";
import { BUCKET_LABEL, MEASURE_LABEL, type Prompts } from "./PromptsBar";

// ----------------------------------------------------------- formatting

const nf = new Intl.NumberFormat("zh-TW", { maximumFractionDigits: 1 });

export function fmtNum(v: unknown): string {
  if (v === null || v === undefined || v === "") return "";
  const n = typeof v === "number" ? v : Number(v);
  if (!Number.isFinite(n)) return String(v);
  if (n === 0) return "–";
  return nf.format(n);
}

function isCmp(v: unknown): v is CompareCell {
  return typeof v === "object" && v !== null && "d" in v;
}

const noopComparator = () => 0; // sorting is done by the endpoint, never in the browser

const numFmt = (p: ValueFormatterParams<PivotRow>) => fmtNum(p.value);
const zeroRule = (p: CellClassParams<PivotRow>) => typeof p.value === "number" && p.value === 0;

// ------------------------------------------------------------ renderers

const lampClass = (v: number) => (v <= 0 ? "lamp-ok" : v <= 7 ? "lamp-warn" : "lamp-late");

function LateLamp(p: CustomCellRendererProps<PivotRow, number>) {
  const v = p.value ?? 0;
  const title = v <= 0 ? "準時" : `最晚的計畫單遲 ${v} 天`;
  // late_days_b only arrives on compare responses. When it differs, the lamp
  // is the headline of the what-if: a lead-time change moves lateness long
  // before it moves any per-period balance (lot-for-lot refills every bucket).
  const b = p.data?.late_days_b;
  const moved = typeof b === "number" && b !== v;
  return (
    <span
      title={moved ? `${title}（基準 s0：${b} 天）` : title}
      className={moved ? (v > b ? "lamp-worse" : "lamp-better") : undefined}
    >
      <span className={`lamp ${lampClass(v)}`} aria-hidden="true" />
      {v}
      {moved ? <span className="lamp-b">←{b}</span> : null}
    </span>
  );
}

function CompareRenderer(p: CustomCellRendererProps<PivotRow, CompareCell>) {
  const c = p.value;
  if (!isCmp(c)) return <span className="cell-zero">–</span>;
  const sign = c.d > 0 ? "+" : "";
  return (
    <span className="cmp">
      <span className="ab">
        {fmtNum(c.a) || "–"} · {fmtNum(c.b) || "–"}
      </span>
      <span className="d">{c.d === 0 ? "–" : sign + nf.format(c.d)}</span>
    </span>
  );
}

// -------------------------------------------------------------- overlay

type GridStatus =
  | { kind: "idle" }
  | { kind: "ok" }
  | { kind: "empty" }
  | { kind: "notLoaded" }
  | { kind: "notReady"; path: string }
  | { kind: "error"; status?: number; message: string };

interface OverlayParams {
  status: GridStatus;
  onRetry: () => void;
}

function Overlay(p: CustomNoRowsOverlayProps<PivotRow> & OverlayParams) {
  const s = p.status;
  switch (s.kind) {
    case "notLoaded":
      return (
        <div className="overlay">
          <h4>尚未載入資料集</h4>
          <p>
            引擎記憶體裡還沒有資料。請在頂列選一個 preset 載入，或到{" "}
            <a href="/">總覽頁</a> 操作；載入會合成資料並跑一次全量計畫。
          </p>
        </div>
      );
    case "notReady":
      return (
        <div className="overlay">
          <h4>樞紐端點尚未就緒</h4>
          <p>
            <code>GET {s.path.split("?")[0]}</code> 回應 404。這一頁不顯示假資料——後端補上
            CONTRACTS.md §31／§32 的 <code>/pivot</code> 與 <code>/pivot/compare</code>{" "}
            之後，按「重試」即可看到網格。
          </p>
          <div className="actions">
            <Button size="small" type="primary" onClick={p.onRetry}>
              重試
            </Button>
          </div>
        </div>
      );
    case "empty":
      return (
        <div className="overlay">
          <h4>目前條件下沒有節點</h4>
          <p>沒有任何事件的節點不會出現在樞紐裡；放寬 Prompts 或關掉「只看遲交」再試。</p>
        </div>
      );
    case "error":
      return (
        <div className="overlay">
          <h4>讀取失敗{s.status ? `（HTTP ${s.status}）` : ""}</h4>
          <p>{s.message}</p>
          <div className="actions">
            <Button size="small" onClick={p.onRetry}>
              重試
            </Button>
          </div>
        </div>
      );
    default:
      return null;
  }
}

// ----------------------------------------------------------------- grid

const PAGE_SIZES = [100, 200, 500, 1000];
const SORT_LABEL: Record<PivotSort, string> = { node: "節點", late_days: "遲交天數", onhand: "在手量" };

interface Props {
  sid: string;
  scenarioName: string;
  compare: boolean;
  prompts: Prompts;
  reloadKey: number;
  loaded: boolean;
  onRowSelected: (row: PivotRow | null) => void;
}

export function PlanningGrid({ sid, scenarioName, compare, prompts, reloadKey, loaded, onRowSelected }: Props) {
  const [data, setData] = useState<PivotOut | null>(null);
  const [status, setStatus] = useState<GridStatus>({ kind: "idle" });
  const [loading, setLoading] = useState(false);
  const [offset, setOffset] = useState(0);
  const [limit, setLimit] = useState(200);
  const [sort, setSort] = useState<{ sort: PivotSort; desc: boolean }>({ sort: "node", desc: false });
  const [retry, setRetry] = useState(0);

  const { q, site, type, onlyLate, bucket, measure } = prompts;

  // Any change to what is being asked for starts again from the first page.
  useEffect(() => {
    setOffset(0);
  }, [sid, compare, q, site, type, onlyLate, bucket, measure, sort.sort, sort.desc, limit]);

  useEffect(() => {
    if (!loaded) {
      setData(null);
      setStatus({ kind: "notLoaded" });
      setLoading(false);
      return;
    }
    const ac = new AbortController();
    setLoading(true);
    const params = {
      measure, bucket, q, type, site,
      only_late: onlyLate, sort: sort.sort, desc: sort.desc, offset, limit,
    };
    const req = compare
      ? api.pivotCompare(sid, "s0", params, ac.signal)
      : api.pivot(sid, params, ac.signal);
    req
      .then((out) => {
        setData(out);
        setStatus(out.rows.length ? { kind: "ok" } : { kind: "empty" });
      })
      .catch((e: unknown) => {
        if (isAbort(e)) return;
        setData(null);
        if (e instanceof ApiError) {
          // FastAPI answers an unrouted path with exactly "Not Found"; a
          // missing scenario says so in Chinese/English with the sid.
          if (e.status === 404 && /^not found$/i.test(e.message)) setStatus({ kind: "notReady", path: e.path });
          else if (e.status === 409) setStatus({ kind: "notLoaded" });
          else setStatus({ kind: "error", status: e.status, message: e.message });
        } else {
          setStatus({ kind: "error", message: e instanceof Error ? e.message : String(e) });
        }
      })
      .finally(() => {
        if (!ac.signal.aborted) setLoading(false);
      });
    return () => ac.abort();
  }, [loaded, sid, compare, q, site, type, onlyLate, bucket, measure, sort, offset, limit, reloadKey, retry]);

  const onRetry = useCallback(() => setRetry((n) => n + 1), []);

  const columnDefs = useMemo<(ColDef<PivotRow> | ColGroupDef<PivotRow>)[]>(() => {
    const pinned: Partial<ColDef<PivotRow>> = { pinned: "left", lockPinned: true };
    const left: ColDef<PivotRow>[] = [
      { field: "node", headerName: "節點", width: 200, sortable: true, comparator: noopComparator,
        cellClass: "cell-node", tooltipField: "node", ...pinned },
      { field: "part", headerName: "料號", width: 150, ...pinned },
      { field: "site", headerName: "廠區", width: 74, ...pinned },
      { field: "type", headerName: "類型", width: 84, ...pinned },
      { field: "family", headerName: "產品家族", width: 86, ...pinned },
      { field: "onhand", headerName: "在手量", width: 94, type: "numericColumn", sortable: true,
        comparator: noopComparator, valueFormatter: numFmt, cellClassRules: { "cell-zero": zeroRule }, ...pinned },
      { field: "late_days", headerName: "遲交天數", width: 98, sortable: true, comparator: noopComparator,
        cellRenderer: LateLamp, cellClass: "cell-num", headerTooltip: "0 綠、1–7 黃、>7 紅", ...pinned },
    ];

    const buckets: ColDef<PivotRow>[] = (data?.columns ?? []).map((c): ColDef<PivotRow> => {
      const base: ColDef<PivotRow> = {
        colId: `t_${c}`,
        headerName: c === "past" ? "過去" : c,
        headerClass: c === "past" ? "hdr-past" : undefined,
        headerTooltip: c === "past" ? "基準日之前所有事件的合計" : `桶起始日 ${c}`,
        width: compare ? 120 : 98,
        minWidth: 80,
        type: "numericColumn",
        sortable: false,
        cellDataType: false,
        valueGetter: (p: ValueGetterParams<PivotRow>) => p.data?.cells[c],
      };
      if (compare) {
        return {
          ...base,
          cellRenderer: CompareRenderer,
          cellClassRules: {
            "cell-d-neg": (p: CellClassParams<PivotRow>) => isCmp(p.value) && p.value.d < 0,
            "cell-d-pos": (p: CellClassParams<PivotRow>) => isCmp(p.value) && p.value.d > 0,
          },
          tooltipValueGetter: (p: ITooltipParams<PivotRow>) =>
            isCmp(p.value)
              ? `${scenarioName}（${sid}）：${fmtNum(p.value.a) || 0}　基準 s0：${fmtNum(p.value.b) || 0}　差異 d：${
                  p.value.d === 0 ? 0 : (p.value.d > 0 ? "+" : "") + nf.format(p.value.d)
                }`
              : undefined,
        };
      }
      return {
        ...base,
        valueFormatter: numFmt,
        cellClassRules: {
          "cell-zero": zeroRule,
          "cell-neg": (p: CellClassParams<PivotRow>) =>
            measure === "projected" && typeof p.value === "number" && p.value < 0,
        },
      };
    });

    return [
      { headerName: "料號", children: left, marryChildren: true },
      {
        headerName: `時間桶 · ${MEASURE_LABEL[measure]}（${BUCKET_LABEL[bucket]}）${compare ? ` · ${sid} vs s0` : ""}`,
        headerClass: "hdr-group-left",
        children: buckets,
        marryChildren: true,
      },
    ];
  }, [data?.columns, compare, measure, bucket, sid, scenarioName]);

  const defaultColDef = useMemo<ColDef<PivotRow>>(
    () => ({ sortable: false, resizable: true, suppressHeaderMenuButton: true }),
    [],
  );

  const onSortChanged = useCallback((e: SortChangedEvent<PivotRow>) => {
    const st = e.api.getColumnState().find((c) => c.sort);
    if (!st) {
      setSort({ sort: "node", desc: false });
      return;
    }
    if (st.colId === "node" || st.colId === "late_days" || st.colId === "onhand") {
      setSort({ sort: st.colId, desc: st.sort === "desc" });
    }
  }, []);

  // Selection covers keyboard navigation; the click handler covers clicking a
  // row that is already selected (which fires no selection change) so the
  // what-if panel can be reopened after it was closed.
  const onSelectionChanged = useCallback(
    (e: SelectionChangedEvent<PivotRow>) => {
      onRowSelected(e.api.getSelectedRows()[0] ?? null);
    },
    [onRowSelected],
  );
  const onRowClicked = useCallback(
    (e: RowClickedEvent<PivotRow>) => {
      if (e.data) onRowSelected(e.data);
    },
    [onRowSelected],
  );

  const rows = data?.rows ?? [];
  const total = data?.total ?? 0;
  const from = rows.length ? offset + 1 : 0;
  const to = offset + rows.length;

  return (
    <div className="grid-wrap">
      <div className="grid-body">
        <AgGridReact<PivotRow>
          theme={agTheme}
          rowData={rows}
          columnDefs={columnDefs}
          defaultColDef={defaultColDef}
          getRowId={(p) => p.data.node}
          rowHeight={compare ? 38 : 28}
          rowSelection={{ mode: "singleRow", checkboxes: false, enableClickSelection: true }}
          onSelectionChanged={onSelectionChanged}
          onRowClicked={onRowClicked}
          onSortChanged={onSortChanged}
          loading={loading}
          noRowsOverlayComponent={Overlay}
          noRowsOverlayComponentParams={{ status, onRetry } satisfies OverlayParams}
          tooltipShowDelay={300}
          animateRows={false}
          enableCellTextSelection
          suppressCellFocus={false}
        />
      </div>
      <div className="grid-footer">
        <span>
          第 <b>{nf.format(from)}</b>–<b>{nf.format(to)}</b> 列，共 <b>{nf.format(total)}</b> 列
        </span>
        <Button size="small" disabled={offset === 0 || loading} onClick={() => setOffset(Math.max(0, offset - limit))}>
          上一頁
        </Button>
        <Button size="small" disabled={to >= total || loading} onClick={() => setOffset(offset + limit)}>
          下一頁
        </Button>
        <Select
          size="small"
          value={limit}
          onChange={setLimit}
          options={PAGE_SIZES.map((n) => ({ value: n, label: `${n} 列／頁` }))}
          style={{ width: 110 }}
        />
        <span className="spacer" />
        <span>
          排序 <b>{SORT_LABEL[sort.sort]}</b> {sort.desc ? "↓" : "↑"}
        </span>
        {data ? (
          <span>
            伺服器 <b>{data.ms.toFixed(1)}</b> ms
          </span>
        ) : null}
        {compare ? (
          <span>
            比對 <b>{sid}</b> vs <b>s0</b>
            {typeof data?.changed_cells === "number" ? (
              <>
                {" "}· 變動格 <b>{nf.format(data.changed_cells)}</b> · 變動列{" "}
                <b>{nf.format(data.rows_changed ?? 0)}</b>
              </>
            ) : null}
          </span>
        ) : null}
      </div>
      {compare && data?.hint ? <div className="grid-hint">{data.hint}</div> : null}
    </div>
  );
}
