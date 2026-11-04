/* SQL worksheet (kind "sql", CONTRACTS.md §77.4, §77.6): one SELECT over the
 * app database (user tables + ref_ copies of DbSim tables), run by
 * /api/sqlsheet/run — a saved sheet by id, an unsaved one inline. The answer
 * decides the drawing:
 *   table → a read-only grid, paged by the server;
 *   chart → the dashboard ChartWidget / KpiWidget, fed this run (no second fetch);
 *   pivot → a §43 grid like CrosstabSheet whose write-back values (editable[vi]
 *           non-null, pencil in the header) can be typed in, pasted from Excel
 *           or bulk-edited; edits are pending until Save sends them to
 *           /api/sqlsheet/write (one batch per target table, all or nothing,
 *           errors marked on their cells), then the sheet runs again.
 * Totals are always read-only. A footer line says which ref_ tables the run
 * read and when they were copied; a banner warns when the statement returned
 * more than the 50,000-row cap. `compact` = dashboard tile, no editing.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { AgGridReact, type CustomInnerHeaderProps, type CustomNoRowsOverlayProps } from "ag-grid-react";
import type { CellClassParams, CellValueChangedEvent, ColDef, ColGroupDef, EditableCallbackParams, ITooltipParams, ValueFormatterParams } from "ag-grid-community";
import { Alert, App as AntApp, Button, Input, InputNumber, Modal, Segmented, Select, Tooltip } from "antd";
import { EditOutlined, SearchOutlined, SettingOutlined, SnippetsOutlined, ThunderboltOutlined } from "@ant-design/icons";
import {
  api,
  errorText,
  isAbort,
  type SqlSheetOut,
  type SqlSheetPivotOut,
  type SqlSheetTableOut,
  type SqlWriteChange,
  type SqlWriteOut,
  type Worksheet,
} from "../../api";
import { agTheme } from "../../app/theme";
import { pickLabel } from "../../i18n";
import { EmptyState, fmt, fmtNum, StatusBadge } from "../../components";
import ChartWidget from "../dashboards/widgets/ChartWidget";
import KpiWidget from "../dashboards/widgets/KpiWidget";
import type { RunState } from "../dashboards/widgets/useRun";
import { inferNumeric, toRecords, type Rec } from "./TableSheet";
import { BatchResult } from "./DataGridSheet";
import { fmtTs, normalizeInput, parseTsv, sameValue, sqlLayout } from "./userTables";
import "./workbooks.css";

const SEP = "\u001f";
const MAX_LIMIT = 1000; // §77.4 limit 1..1000, default 200
/** the backend's labels for a blank column key (i18n.py ct.blank); such a column cannot be written back */
const BLANK_KEYS = new Set(["(Blank)", "（空白）"]);

type Status = { kind: "ok" } | { kind: "empty" } | { kind: "error"; message: string };

interface OverlayParams {
  status: Status;
  onRetry: () => void;
}

function Overlay(p: CustomNoRowsOverlayProps & OverlayParams) {
  const { t } = useTranslation("workbooks");
  if (p.status.kind === "error") {
    return (
      <div className="ds-sheet__overlay">
        <h4>{t("sqlsheet.loadFailed")}</h4>
        <p>{p.status.message}</p>
        <Button size="small" onClick={p.onRetry}>
          {t("sqlsheet.retry")}
        </Button>
      </div>
    );
  }
  if (p.status.kind === "empty") {
    return (
      <div className="ds-sheet__overlay">
        <h4>{t("sqlsheet.emptyTitle")}</h4>
        <p>{t("sqlsheet.emptyText")}</p>
      </div>
    );
  }
  return null;
}

/** header text with a pencil: this value writes back to a user table */
function EditHead(p: CustomInnerHeaderProps) {
  return (
    <span className="ds-head-mark">
      <EditOutlined aria-hidden className="ds-head-mark__icon" />
      {p.displayName}
    </span>
  );
}

/**
 * The optimistic check of a pivot cell. A cell that aggregated one NULL shows 0
 * (the §43 sum of nothing), so a loaded 0 cannot tell "0" from "empty" and
 * would always conflict on an empty row; for 0 the check is left out.
 */
function oldOf(v: number | null | undefined): { old?: unknown } {
  if (v === 0) return {};
  return { old: v ?? null };
}

const round6 = (x: number) => Math.round(x * 1e6) / 1e6;

// ---------------------------------------------------------------- pivot

type PRow = Record<string, unknown> & { __id: string; __keys: (string | null)[] };
/** where a value column sits: column key + value index (totals: ck null) */
interface CellCtx {
  ck: string | null;
  vi: number;
}
/** one pending pivot cell */
type PEdit = SqlWriteChange & { rowId: string };

const fieldOf = (ck: string, vi: number) => `c${SEP}${ck}${SEP}${vi}`;
const totalField = (vi: number) => `t${SEP}${vi}`;
const editKey = (rowId: string, ck: string, vi: number) => `${rowId}${SEP}${ck}${SEP}${vi}`;
const keysOk = (keys: (string | null)[]) => keys.every((k) => k !== null && k !== undefined && k !== "" && !BLANK_KEYS.has(String(k)));

function pivotRows(out: SqlSheetPivotOut): PRow[] {
  return out.data.map((d) => {
    const r: PRow = { __id: d.keys.map((k) => (k === null ? "" : String(k))).join(SEP), __keys: d.keys as (string | null)[] };
    d.keys.forEach((k, i) => {
      r[`k${i}`] = k;
    });
    out.cols.forEach((c) => {
      const cells = d.cells[c];
      out.values.forEach((_, vi) => {
        r[fieldOf(c, vi)] = cells ? cells[vi] ?? null : null;
      });
    });
    out.values.forEach((_, vi) => {
      r[totalField(vi)] = d.total?.[vi] ?? null;
    });
    return r;
  });
}

function pivotTotalRow(out: SqlSheetPivotOut, label: string): PRow {
  const r: PRow = { __id: "__total", __keys: [], k0: label };
  out.cols.forEach((c) => {
    const cells = out.col_totals[c];
    out.values.forEach((_, vi) => {
      r[fieldOf(c, vi)] = cells ? cells[vi] ?? null : null;
    });
  });
  out.values.forEach((_, vi) => {
    r[totalField(vi)] = out.grand_total?.[vi] ?? null;
  });
  return r;
}

const numFmt = (p: ValueFormatterParams) => (p.value === null || p.value === undefined ? "–" : fmtNum(p.value));

// ------------------------------------------------------------ pivot bulk

type BulkOp = "set" | "add" | "mul" | "copy";

interface PivotBulkProps {
  open: boolean;
  wsId: string;
  out: SqlSheetPivotOut;
  noColDim: boolean;
  onClose: () => void;
  onDone: () => void;
}

/**
 * §77.6 pivot bulk edit: one write-back value × a column-key range × the rows
 * shown (after the quick search). "Copy previous column" carries the value of
 * the column before each one forward, so the whole range ends up equal to the
 * column just before it. The changes are built here and sent as one write
 * (Preview = dry run).
 */
function PivotBulkDialog({ open, wsId, out, noColDim, onClose, onDone }: PivotBulkProps) {
  const { t } = useTranslation("workbooks");
  const { message } = AntApp.useApp();
  const editableVis = useMemo(() => out.values.map((_, vi) => vi).filter((vi) => !!out.editable?.[vi]), [out]);
  const colKeys = useMemo(() => out.cols.filter((c) => noColDim || !BLANK_KEYS.has(c)), [out, noColDim]);
  const [vi, setVi] = useState<number>(editableVis[0] ?? 0);
  const [from, setFrom] = useState<string>(colKeys[0] ?? "");
  const [to, setTo] = useState<string>(colKeys[colKeys.length - 1] ?? "");
  const [op, setOp] = useState<BulkOp>("set");
  const [value, setValue] = useState<number | null>(null);
  const [res, setRes] = useState<SqlWriteOut | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!open) return;
    setVi(editableVis[0] ?? 0);
    setFrom(colKeys[0] ?? "");
    setTo(colKeys[colKeys.length - 1] ?? "");
    setOp("set");
    setValue(null);
    setRes(null);
  }, [open]); // eslint-disable-line react-hooks/exhaustive-deps -- reset only when the dialog opens

  const changes = useMemo<SqlWriteChange[]>(() => {
    if (!open || !out.editable?.[vi]) return [];
    if (op !== "copy" && op !== "set" && (value === null || !Number.isFinite(value))) return [];
    const all = out.cols;
    let a = all.indexOf(from);
    let b = all.indexOf(to);
    if (noColDim) {
      a = 0;
      b = all.length - 1;
    }
    if (a < 0 || b < 0) return [];
    if (a > b) [a, b] = [b, a];
    const list: SqlWriteChange[] = [];
    out.data.forEach((d) => {
      const keys = d.keys as (string | null)[];
      if (!keysOk(keys)) return;
      const cellOf = (ck: string): number | null => {
        const v = d.cells[ck]?.[vi];
        return v === undefined ? null : v;
      };
      let prev: number | null | undefined = a > 0 ? cellOf(all[a - 1]) : undefined;
      for (let i = a; i <= b; i++) {
        const ck = all[i];
        const cur = cellOf(ck);
        if (!noColDim && BLANK_KEYS.has(ck)) {
          prev = cur;
          continue;
        }
        let nv: number | null | undefined;
        if (op === "set") nv = value;
        else if (op === "add") nv = round6((cur ?? 0) + (value as number));
        else if (op === "mul") nv = cur === null ? null : round6(cur * (value as number));
        else nv = prev;
        if (nv !== undefined && !sameValue(nv, cur)) list.push({ keys, col: ck, vi, ...oldOf(cur), new: nv });
        prev = op === "copy" && nv !== undefined ? nv : cur;
      }
    });
    return list;
  }, [open, out, vi, from, to, op, value, noColDim]);
  const rowsTouched = useMemo(() => new Set(changes.map((c) => c.keys.join(SEP))).size, [changes]);

  const run = async (dry: boolean) => {
    if (!changes.length) return;
    setBusy(true);
    try {
      const r = await api.writeSqlSheet(wsId, changes, dry);
      if (dry || !r.ok) setRes(r);
      else {
        const n = r.batches.reduce((s, b) => s + b.inserted + b.updated, 0);
        message.success(t("sqlsheet.saved", { count: fmt(n) }));
        onDone();
        onClose();
      }
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  const reset = () => setRes(null);
  const target = out.editable?.[vi];
  return (
    <Modal
      title={t("sqlsheet.bulk.title")}
      open={open}
      onCancel={onClose}
      width={680}
      destroyOnClose
      footer={
        <div className="ds-drawer-foot">
          <span className="muted">{t("sqlsheet.bulk.summary", { cells: fmt(changes.length), rows: fmt(rowsTouched) })}</span>
          <span className="ds-toolbar__spacer" />
          <Button onClick={onClose} disabled={busy}>
            {t("ut.cancel")}
          </Button>
          <Button onClick={() => run(true)} loading={busy} disabled={!changes.length}>
            {t("ut.preview")}
          </Button>
          <Button type="primary" onClick={() => run(false)} loading={busy} disabled={!changes.length || !res?.ok}>
            {t("ut.apply")}
          </Button>
        </div>
      }
    >
      <div className="ds-bulk">
        <div className="ds-join__label">{t("sqlsheet.bulk.value")}</div>
        <Select
          value={vi}
          onChange={(v) => {
            reset();
            setVi(v);
          }}
          options={editableVis.map((i) => ({ value: i, label: pickLabel(out.values[i].label) || out.values[i].col }))}
          style={{ width: "100%" }}
        />
        {target ? <div className="ds-form-hint" style={{ margin: "4px 0 0" }}>{t("sqlsheet.editableTip", { table: target.table, column: target.column })}</div> : null}
        {noColDim ? null : (
          <>
            <div className="ds-join__label">{t("sqlsheet.bulk.range")}</div>
            <div className="ds-where-row">
              <Select
                showSearch
                value={from || undefined}
                onChange={(v) => {
                  reset();
                  setFrom(v);
                }}
                options={colKeys.map((c) => ({ value: c, label: c }))}
                style={{ flex: 1 }}
                placeholder={t("sqlsheet.bulk.from")}
              />
              <span className="muted">→</span>
              <Select
                showSearch
                value={to || undefined}
                onChange={(v) => {
                  reset();
                  setTo(v);
                }}
                options={colKeys.map((c) => ({ value: c, label: c }))}
                style={{ flex: 1 }}
                placeholder={t("sqlsheet.bulk.to")}
              />
            </div>
          </>
        )}
        <div className="ds-join__label">{t("sqlsheet.bulk.rows", { count: fmt(out.data.length) })}</div>
        <div className="ds-join__label">{t("sqlsheet.bulk.op")}</div>
        <div className="ds-where-row">
          <Segmented
            value={op}
            onChange={(v) => {
              reset();
              setOp(v as BulkOp);
            }}
            options={(["set", "add", "mul", "copy"] as BulkOp[]).map((o) => ({ value: o, label: t(`sqlsheet.bulk.ops.${o}`) }))}
          />
          {op === "copy" ? null : (
            <InputNumber
              value={value}
              onChange={(v) => {
                reset();
                setValue(typeof v === "number" ? v : null);
              }}
              placeholder={op === "mul" ? t("dg.bulk.factorPlaceholder") : op === "set" ? t("sqlsheet.bulk.setPlaceholder") : t("dg.bulk.valuePlaceholder")}
              style={{ width: 160 }}
            />
          )}
        </div>
        <div className="ds-form-hint" style={{ margin: "8px 0 0" }}>
          {t(`sqlsheet.bulk.hints.${op}`)}
        </div>
        {res
          ? res.batches.map((b) => (
              <div key={b.table}>
                <div className="ds-join__label">{b.table}</div>
                <BatchResult res={b} />
              </div>
            ))
          : null}
      </div>
    </Modal>
  );
}

// ------------------------------------------------------------ pivot grid

interface PivotProps {
  ws: Worksheet;
  out: SqlSheetPivotOut | null;
  loading: boolean;
  status: Status;
  onRetry: () => void;
  compact: boolean;
  /** after a successful write: run the sheet again */
  onWritten: () => void;
}

function PivotView({ ws, out, loading, status, onRetry, compact, onWritten }: PivotProps) {
  const { t } = useTranslation("workbooks");
  const { message } = AntApp.useApp();
  const [edits, setEdits] = useState<Record<string, PEdit>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [errorList, setErrorList] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [bulkOpen, setBulkOpen] = useState(false);
  const gridRef = useRef<AgGridReact<PRow>>(null);
  const boxRef = useRef<HTMLDivElement>(null);
  const editsRef = useRef(edits);
  editsRef.current = edits;
  const errorsRef = useRef(errors);
  errorsRef.current = errors;

  const noColDim = !ws.crosstab?.cols?.length;
  const totals = !!ws.crosstab?.totals;
  const canWrite = !compact && !!ws.id && !!out?.editable?.some((e) => !!e);
  const dirty = Object.keys(edits).length > 0;

  const base = useMemo(() => (out ? pivotRows(out) : []), [out]);
  const baseById = useMemo(() => new Map(base.map((r) => [r.__id, r])), [base]);
  // pending values laid over copies of the loaded rows (AG-Grid writes into the row object)
  const rows = useMemo(() => {
    const byRow = new Map<string, PEdit[]>();
    Object.values(edits).forEach((e) => {
      const l = byRow.get(e.rowId) ?? [];
      l.push(e);
      byRow.set(e.rowId, l);
    });
    return base.map((r) => {
      const r2: PRow = { ...r };
      byRow.get(r.__id)?.forEach((e) => {
        r2[fieldOf(e.col, e.vi)] = e.new;
      });
      return r2;
    });
  }, [base, edits]);
  const bottom = useMemo(() => (out && totals && out.data.length ? [pivotTotalRow(out, t("crosstab.grandTotal"))] : []), [out, totals, t]);

  useEffect(() => {
    gridRef.current?.api?.refreshCells({ force: true });
  }, [edits, errors]);

  useEffect(() => {
    if (!dirty) return;
    const h = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", h);
    return () => window.removeEventListener("beforeunload", h);
  }, [dirty]);

  /** may this cell be written: an editable value, a real column key, a row whose keys are all set */
  const cellWritable = useCallback(
    (row: PRow | undefined, ctx: CellCtx | undefined): boolean => {
      if (!canWrite || !row || !ctx || ctx.ck === null || row.__id === "__total") return false;
      if (!out?.editable?.[ctx.vi]) return false;
      if (!noColDim && BLANK_KEYS.has(ctx.ck)) return false;
      return keysOk(row.__keys);
    },
    [canWrite, out, noColDim],
  );

  const columnDefs = useMemo<(ColDef<PRow> | ColGroupDef<PRow>)[]>(() => {
    if (!out) return [];
    const keys: ColDef<PRow>[] = out.rows.map((name, i) => ({
      colId: `k${i}`,
      field: `k${i}`,
      headerName: name,
      pinned: "left",
      lockPinned: true,
      width: compact ? 120 : 150,
      cellClass: i === 0 ? "ds-xt-key0" : undefined,
    }));
    const valueCol = (ck: string | null, vi: number, label: string): ColDef<PRow> => {
      const target = out.editable?.[vi];
      const reason = out.editable_reason?.[vi];
      const writable = !!target && canWrite && ck !== null;
      const ctx: CellCtx = { ck, vi };
      const k = ck === null ? null : ck;
      return {
        colId: ck === null ? totalField(vi) : fieldOf(ck, vi),
        field: ck === null ? totalField(vi) : fieldOf(ck, vi),
        headerName: label,
        headerTooltip: target ? t("sqlsheet.editableTip", { table: target.table, column: target.column }) : reason ?? undefined,
        headerComponentParams: writable ? { innerHeaderComponent: EditHead } : undefined,
        type: "numericColumn",
        cellClass: "ds-cell-num",
        headerClass: "ds-head-num",
        cellDataType: false,
        width: compact ? 92 : 112,
        minWidth: 70,
        valueFormatter: numFmt,
        context: ctx,
        pinned: ck === null ? "right" : undefined,
        lockPinned: ck === null,
        editable: writable ? (p: EditableCallbackParams<PRow>) => cellWritable(p.data, ctx) : false,
        cellEditor: "agNumberCellEditor",
        cellClassRules:
          k === null
            ? undefined
            : {
                "ds-cell-pending": (p: CellClassParams<PRow>) => !!p.data && editKey(p.data.__id, k, vi) in editsRef.current,
                "ds-cell-error": (p: CellClassParams<PRow>) => !!p.data && !!errorsRef.current[editKey(p.data.__id, k, vi)],
              },
        tooltipValueGetter:
          k === null ? undefined : (p: ITooltipParams<PRow>) => ((p.data as PRow | undefined) ? errorsRef.current[editKey((p.data as PRow).__id, k, vi)] ?? null : null),
      };
    };
    const groups: ColGroupDef<PRow>[] = out.cols.map((c) => ({
      headerName: noColDim ? t("crosstab.all") : c,
      marryChildren: true,
      children: out.values.map((v, vi) => valueCol(c, vi, pickLabel(v.label) || v.col)),
    }));
    const tot: ColGroupDef<PRow>[] = totals
      ? [{ headerName: t("crosstab.total"), marryChildren: true, children: out.values.map((v, vi) => valueCol(null, vi, pickLabel(v.label) || v.col)) }]
      : [];
    return [{ headerName: "", children: keys, marryChildren: true }, ...groups, ...tot];
  }, [out, totals, compact, noColDim, canWrite, cellWritable, t]);

  const defaultColDef = useMemo<ColDef<PRow>>(() => ({ resizable: true, sortable: false, suppressHeaderMenuButton: true }), []);

  const putEdit = (next: Record<string, PEdit>, row: PRow, ck: string, vi: number, v: unknown) => {
    const k = editKey(row.__id, ck, vi);
    const loaded = baseById.get(row.__id)?.[fieldOf(ck, vi)] as number | null | undefined;
    if (sameValue(loaded ?? null, v)) delete next[k];
    else next[k] = { rowId: row.__id, keys: row.__keys, col: ck, vi, ...oldOf(loaded), new: v };
  };

  const onCellValueChanged = (e: CellValueChangedEvent<PRow>) => {
    const ctx = e.colDef.context as CellCtx | undefined;
    if (!e.data || !ctx || ctx.ck === null) return;
    const ck = ctx.ck;
    const v = normalizeInput({ type: "number" }, e.newValue);
    setEdits((m) => {
      const next = { ...m };
      putEdit(next, e.data as PRow, ck, ctx.vi, v);
      return next;
    });
    const k = editKey(e.data.__id, ck, ctx.vi);
    if (errorsRef.current[k]) {
      setErrors((m) => {
        const n2 = { ...m };
        delete n2[k];
        return n2;
      });
    }
  };

  /** TSV from Excel into the write-back cells, from the focused cell across the editable value columns */
  const pasteText = useCallback(
    (text: string) => {
      const gapi = gridRef.current?.api;
      if (!gapi || !canWrite) return;
      const focused = gapi.getFocusedCell();
      if (!focused || focused.rowPinned) {
        message.info(t("sqlsheet.paste.focusFirst"));
        return;
      }
      const block = parseTsv(text);
      if (!block.length) return;
      const displayed = gapi.getAllDisplayedColumns();
      const start = displayed.findIndex((c) => c.getColId() === focused.column.getColId());
      const targets = displayed
        .slice(Math.max(0, start))
        .map((c) => c.getColDef().context as CellCtx | undefined)
        .filter((ctx): ctx is CellCtx => !!ctx && ctx.ck !== null && !!out?.editable?.[ctx.vi] && (noColDim || !BLANK_KEYS.has(ctx.ck)));
      if (!targets.length) {
        message.info(t("sqlsheet.paste.noTarget"));
        return;
      }
      const next = { ...editsRef.current };
      let cells = 0;
      let skipped = 0;
      block.forEach((line, r) => {
        const node = gapi.getDisplayedRowAtIndex(focused.rowIndex + r);
        const row = node?.data as PRow | undefined;
        if (!row || !keysOk(row.__keys)) {
          skipped += 1;
          return;
        }
        line.slice(0, targets.length).forEach((raw, j) => {
          const ctx = targets[j];
          putEdit(next, row, ctx.ck as string, ctx.vi, normalizeInput({ type: "number" }, raw));
          cells += 1;
        });
      });
      setEdits(next);
      setErrors({});
      message.success(skipped ? t("sqlsheet.paste.doneSkipped", { cells: fmt(cells), skipped: fmt(skipped) }) : t("sqlsheet.paste.done", { cells: fmt(cells) }));
    },
    [canWrite, out, noColDim, message, t], // eslint-disable-line react-hooks/exhaustive-deps -- putEdit reads the loaded rows of this render
  );

  useEffect(() => {
    const el = boxRef.current;
    if (!el || !canWrite) return;
    const h = (e: ClipboardEvent) => {
      const gapi = gridRef.current?.api;
      if (!gapi || gapi.getEditingCells().length) return;
      const tg = e.target as HTMLElement | null;
      if (tg?.closest("input, textarea, [contenteditable='true']")) return;
      const text = e.clipboardData?.getData("text/plain") ?? "";
      if (!text) return;
      e.preventDefault();
      pasteText(text);
    };
    el.addEventListener("paste", h);
    return () => el.removeEventListener("paste", h);
  }, [canWrite, pasteText]);

  const pasteButton = async () => {
    if (!gridRef.current?.api?.getFocusedCell()) {
      message.info(t("sqlsheet.paste.focusFirst"));
      return;
    }
    try {
      if (!window.isSecureContext || !navigator.clipboard?.readText) throw new Error("no clipboard");
      const text = await navigator.clipboard.readText();
      if (text) pasteText(text);
    } catch {
      message.info(t("dg.paste.useKeys"));
    }
  };

  const discard = () => {
    setEdits({});
    setErrors({});
    setErrorList([]);
  };

  const save = async () => {
    if (!ws.id || !out) return;
    const list = Object.entries(edits);
    if (!list.length) return;
    // the backend groups the cells per target table in this order; the error index i is within that group
    const groupKeys: Record<string, string[]> = {};
    list.forEach(([k, e]) => {
      const tb = out.editable?.[e.vi]?.table ?? "";
      (groupKeys[tb] ??= []).push(k);
    });
    const changes: SqlWriteChange[] = list.map(([, e]) => {
      const { rowId: _rowId, ...c } = e;
      void _rowId;
      return c;
    });
    setSaving(true);
    try {
      const r = await api.writeSqlSheet(ws.id, changes, false);
      if (r.ok) {
        const n = r.batches.reduce((s, b) => s + b.inserted + b.updated, 0);
        message.success(t("sqlsheet.saved", { count: fmt(n) }));
        discard();
        onWritten();
      } else {
        const errs: Record<string, string> = {};
        const msgs: string[] = [];
        r.batches.forEach((b) =>
          b.errors.forEach((er) => {
            const k = er.i !== null && er.i !== undefined ? groupKeys[b.table]?.[er.i] : undefined;
            if (k) errs[k] = er.message;
            const e = k ? edits[k] : undefined;
            msgs.push(e ? `${e.keys.join(" / ")} · ${e.col}: ${er.message}` : er.message);
          }),
        );
        setErrors(errs);
        setErrorList(msgs);
        message.error(t("sqlsheet.saveFailed", { count: msgs.length }));
      }
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setSaving(false);
    }
  };

  const shown = out?.data.length ?? 0;
  const totalRows = out?.total_rows ?? 0;
  const pendingN = Object.keys(edits).length;

  return (
    <>
      {canWrite ? (
        <div className="ds-sheet__bar ds-dg__actions">
          <Tooltip title={t("sqlsheet.paste.tip")}>
            <Button size="small" icon={<SnippetsOutlined />} onClick={pasteButton}>
              {t("dg.paste.button")}
            </Button>
          </Tooltip>
          <Tooltip title={dirty ? t("dg.saveFirst") : undefined}>
            <Button size="small" icon={<ThunderboltOutlined />} onClick={() => setBulkOpen(true)} disabled={dirty || !shown}>
              {t("dg.bulk.button")}
            </Button>
          </Tooltip>
          <span className="muted">{t("sqlsheet.editHint")}</span>
          <span className="ds-toolbar__spacer" />
          {dirty ? <StatusBadge kind="pending" label={t("sqlsheet.pendingBadge", { count: pendingN })} /> : null}
          <Button size="small" onClick={discard} disabled={!dirty || saving}>
            {t("dg.discard")}
          </Button>
          <Button size="small" type="primary" onClick={save} loading={saving} disabled={!dirty}>
            {t("dg.save", { count: pendingN })}
          </Button>
        </div>
      ) : null}
      {errorList.length ? (
        <Alert
          className="ds-sheet__alert"
          type="error"
          showIcon
          closable
          onClose={() => setErrorList([])}
          message={t("sqlsheet.errorsTitle", { count: errorList.length })}
          description={
            <ul className="ds-ut-result__errors">
              {errorList.slice(0, 8).map((m, i) => (
                <li key={i}>{m}</li>
              ))}
              {errorList.length > 8 ? <li className="muted">{t("ut.result.moreErrors", { n: fmt(errorList.length - 8) })}</li> : null}
            </ul>
          }
        />
      ) : null}
      <div className={`ds-sheet__grid${compact ? " ds-sheet__grid--compact" : ""}`} data-ui="" ref={boxRef}>
        <AgGridReact<PRow>
          ref={gridRef}
          theme={agTheme}
          suppressFieldDotNotation
          rowData={rows}
          pinnedBottomRowData={bottom}
          columnDefs={columnDefs}
          defaultColDef={defaultColDef}
          getRowId={(p) => p.data.__id}
          rowHeight={compact ? 26 : 30}
          headerHeight={compact ? 26 : 32}
          groupHeaderHeight={compact ? 22 : 28}
          loading={loading}
          noRowsOverlayComponent={Overlay}
          noRowsOverlayComponentParams={{ status, onRetry } satisfies OverlayParams}
          onCellValueChanged={onCellValueChanged}
          stopEditingWhenCellsLoseFocus
          animateRows={false}
          enableCellTextSelection
          tooltipShowDelay={300}
        />
      </div>
      {compact ? (
        out?.truncated || totalRows > shown ? <div className="ds-widget-foot">{t("crosstab.compactFoot", { shown: fmt(shown), total: fmt(totalRows) })}</div> : null
      ) : out?.truncated ? (
        <div className="ds-sheet__foot">
          <span className="muted">{t("crosstab.truncated", { shown: fmt(shown), total: fmt(totalRows) })}</span>
        </div>
      ) : null}
      {canWrite && out && ws.id ? <PivotBulkDialog open={bulkOpen} wsId={ws.id} out={out} noColDim={noColDim} onClose={() => setBulkOpen(false)} onDone={onWritten} /> : null}
    </>
  );
}

// ------------------------------------------------------------ table grid

interface TableProps {
  out: SqlSheetTableOut | null;
  loading: boolean;
  status: Status;
  onRetry: () => void;
  compact: boolean;
}

function TableView({ out, loading, status, onRetry, compact }: TableProps) {
  const rows = useMemo<Rec[]>(() => (out ? toRecords(out.columns, out.rows, "", out.offset ?? 0) : []), [out]);
  const columnDefs = useMemo<ColDef<Rec>[]>(() => {
    if (!out) return [];
    const numeric = inferNumeric(out.columns, out.rows);
    return out.columns.map((c) => {
      const isNum = numeric.has(c);
      return {
        colId: c,
        field: c,
        headerName: c,
        cellDataType: false,
        width: isNum ? 110 : 150,
        type: isNum ? "numericColumn" : undefined,
        cellClass: isNum ? "ds-cell-num" : undefined,
        headerClass: isNum ? "ds-head-num" : undefined,
        valueFormatter: isNum ? (p: ValueFormatterParams<Rec>) => fmtNum(p.value) : undefined,
      };
    });
  }, [out]);
  // the server applies the saved sort; a header click must not pretend to sort the whole result
  const defaultColDef = useMemo<ColDef<Rec>>(() => ({ resizable: true, sortable: false, suppressHeaderMenuButton: true, minWidth: 60 }), []);
  return (
    <div className={`ds-sheet__grid${compact ? " ds-sheet__grid--compact" : ""}`} data-ui="">
      <AgGridReact<Rec>
        theme={agTheme}
        suppressFieldDotNotation
        rowData={rows}
        columnDefs={columnDefs}
        defaultColDef={defaultColDef}
        getRowId={(p) => p.data.__id}
        rowHeight={compact ? 26 : 30}
        headerHeight={compact ? 28 : 32}
        loading={loading}
        noRowsOverlayComponent={Overlay}
        noRowsOverlayComponentParams={{ status, onRetry } satisfies OverlayParams}
        animateRows={false}
        enableCellTextSelection
      />
    </div>
  );
}

// ---------------------------------------------------------------- sheet

interface Props {
  ws: Worksheet;
  /** bumps after a simulation / commit (ref_ copies follow the base scenario) */
  version?: number;
  refreshKey?: string;
  /** dashboard tile: no bar, no editing */
  compact?: boolean;
  onOpenSettings?: () => void;
}

export default function SqlSheet({ ws, version = 0, refreshKey, compact = false, onOpenSettings }: Props) {
  const { t } = useTranslation("workbooks");
  const [out, setOut] = useState<SqlSheetOut | null>(null);
  const [status, setStatus] = useState<Status>({ kind: "ok" });
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [qInput, setQInput] = useState(ws.filter?.q ?? "");
  const [q, setQ] = useState(ws.filter?.q ?? "");
  const [offset, setOffset] = useState(0);
  const [retry, setRetry] = useState(0);

  const ready = !!ws.sql?.trim();
  const planned = sqlLayout(ws);
  const limit = Math.max(1, Math.min(MAX_LIMIT, Math.round(ws.limit || 200)));

  useEffect(() => {
    setQInput(ws.filter?.q ?? "");
    setQ(ws.filter?.q ?? "");
  }, [ws]);

  useEffect(() => {
    if (qInput === q) return;
    const tm = setTimeout(() => setQ(qInput), 300);
    return () => clearTimeout(tm);
  }, [qInput, q]);

  useEffect(() => {
    setOffset(0);
  }, [ws, q]);

  useEffect(() => {
    if (!ready) return;
    const ac = new AbortController();
    setLoading(true);
    const page = { q, offset: planned === "table" ? offset : 0, limit };
    // a saved sheet runs by id (the backend reads its saved definition); only an unsaved one goes inline
    api
      .runSqlSheet(ws.id ? { id: ws.id, ...page } : { worksheet: ws, ...page }, ac.signal)
      .then((o) => {
        setOut(o);
        setError(null);
        const n = o.layout === "pivot" ? o.data.length : o.rows.length;
        setStatus(n || o.layout === "chart" ? { kind: "ok" } : { kind: "empty" });
      })
      .catch((e: unknown) => {
        if (isAbort(e)) return;
        setOut(null);
        setError(errorText(e));
        setStatus({ kind: "error", message: errorText(e) });
      })
      .finally(() => {
        if (!ac.signal.aborted) setLoading(false);
      });
    return () => ac.abort();
  }, [ws, q, offset, limit, planned, ready, version, refreshKey, retry]);

  const onRetry = useCallback(() => setRetry((n) => n + 1), []);

  if (!ready) {
    return (
      <div className="ds-sheet">
        <EmptyState
          title={t("sqlsheet.notReadyTitle")}
          text={t("sqlsheet.notReadyText")}
          action={onOpenSettings ? <Button onClick={onOpenSettings}>{t("sqlsheet.settings")}</Button> : undefined}
        />
      </div>
    );
  }

  const layout = out?.layout ?? planned;
  const pivotOut = out?.layout === "pivot" ? out : null;
  const tableOut = out && out.layout !== "pivot" ? out : null;

  let body;
  if (layout === "pivot") {
    body = <PivotView ws={ws} out={pivotOut} loading={loading} status={status} onRetry={onRetry} compact={compact} onWritten={onRetry} />;
  } else if (layout === "chart") {
    const preset: RunState = { out: tableOut, error, loading };
    const widget = ws.viz === "kpi" ? <KpiWidget ws={ws} sid="" refreshKey="" preset={preset} /> : <ChartWidget ws={ws} sid="" refreshKey="" preset={preset} />;
    body = compact ? widget : <div className="ds-sheet__grid" data-ui="">{widget}</div>;
  } else {
    body = <TableView out={tableOut} loading={loading} status={status} onRetry={onRetry} compact={compact} />;
  }

  if (compact) {
    return (
      <div className="ds-sheet">
        {body}
        {tableOut && layout === "table" && tableOut.total > tableOut.rows.length ? (
          <div className="ds-widget-foot">{t("widgets.showingFirst", { shown: fmt(tableOut.rows.length), total: fmt(tableOut.total) })}</div>
        ) : null}
      </div>
    );
  }

  const total = tableOut?.total ?? 0;
  const pageOffset = tableOut?.offset ?? offset;
  const n = tableOut?.rows.length ?? 0;
  const counts =
    layout === "pivot" && pivotOut
      ? pivotOut.total_rows > pivotOut.data.length
        ? t("crosstab.countsOf", { shown: fmt(pivotOut.data.length), total: fmt(pivotOut.total_rows), cols: fmt(pivotOut.cols.length) })
        : t("crosstab.counts", { shown: fmt(pivotOut.data.length), cols: fmt(pivotOut.cols.length) })
      : tableOut
        ? t("sqlsheet.rows", { count: fmt(total) })
        : "";
  const refs = out?.refs ?? [];

  return (
    <div className="ds-sheet ds-xt ds-sql">
      <div className="ds-sheet__bar">
        <span className="ds-sheet__name">{ws.name}</span>
        {ws.description ? <span className="muted ds-sql__desc">{ws.description}</span> : null}
        {onOpenSettings ? (
          <Button size="small" icon={<SettingOutlined />} onClick={onOpenSettings}>
            {t("sqlsheet.settings")}
          </Button>
        ) : null}
        <Input
          size="small"
          allowClear
          prefix={<SearchOutlined style={{ color: "var(--ds-muted)" }} />}
          placeholder={t("sqlsheet.quickSearch")}
          value={qInput}
          onChange={(e) => setQInput(e.target.value)}
          onPressEnter={() => setQ(qInput)}
          style={{ width: 220 }}
        />
        <span className="ds-toolbar__spacer" />
        {counts ? <span className="muted">{counts}</span> : null}
        {out?.sql_ms !== undefined ? <span className="muted">{t("sqlsheet.ms", { ms: fmt(out.sql_ms) })}</span> : null}
      </div>
      {out?.source_truncated ? <Alert className="ds-sheet__alert" type="warning" showIcon message={t("sqlsheet.sourceTruncated")} /> : null}
      {body}
      {layout === "table" || refs.length ? (
        <div className="ds-sheet__foot">
          {layout === "table" ? (
            <>
              <span>{t("sqlsheet.pageRange", { from: fmt(n ? pageOffset + 1 : 0), to: fmt(pageOffset + n), total: fmt(total) })}</span>
              <Button size="small" disabled={pageOffset === 0 || loading} onClick={() => setOffset(Math.max(0, pageOffset - limit))}>
                {t("sqlsheet.prev")}
              </Button>
              <Button size="small" disabled={pageOffset + n >= total || loading} onClick={() => setOffset(pageOffset + limit)}>
                {t("sqlsheet.next")}
              </Button>
            </>
          ) : null}
          <span className="ds-toolbar__spacer" />
          {refs.length ? (
            <Tooltip title={t("sqlsheet.refsTip")}>
              <span className="muted ds-sql__refs">
                {t("sqlsheet.refs", {
                  list: refs.map((r) => t("sqlsheet.refItem", { name: r.name, rows: fmt(r.rows), time: fmtTs(r.refreshed_at) })).join(" · "),
                })}
              </span>
            </Tooltip>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
