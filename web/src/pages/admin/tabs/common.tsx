/* Small helpers shared by the admin tabs: an abortable loader hook, stat
 * tiles, key/value tables, loading/error states, and (v9) the filter-bar
 * widgets, lifecycle badges and CSV download used by the history tabs.
 * All user-facing text comes from the "pages" dictionary (admin.*).
 */
import { useEffect, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Alert, App as AntApp, Button, DatePicker, Input, Segmented, Spin, type GetProps } from "antd";
import { DownloadOutlined } from "@ant-design/icons";
import { ApiError, errorText, getToken, isAbort, type LoadScope, type ScenarioLifecycle } from "../../../api";
import { StatusBadge, fmt } from "../../../components";
import i18n from "../../../i18n";

export function useLoad<T>(fn: (signal: AbortSignal) => Promise<T>, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(true);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    const ac = new AbortController();
    setBusy(true);
    fn(ac.signal)
      .then((d) => {
        setData(d);
        setErr(null);
      })
      .catch((e) => {
        if (!isAbort(e)) setErr(errorText(e));
      })
      .finally(() => {
        if (!ac.signal.aborted) setBusy(false);
      });
    return () => ac.abort();
    // `fn` is intentionally not a dependency: callers pass inline closures.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick]);
  return { data, err, busy, reload: () => setTick((t) => t + 1) };
}

export function Stat({ label, value, unit, hint }: { label: string; value: ReactNode; unit?: string; hint?: string }) {
  return (
    <div className="ds-card ds-stat">
      <div className="ds-stat__label">{label}</div>
      <div className="ds-stat__value" title={typeof value === "string" ? value : undefined}>
        {value}
        {unit ? <small>{unit}</small> : null}
      </div>
      {hint ? <div className="ds-stat__hint">{hint}</div> : null}
    </div>
  );
}

export function KV({ rows }: { rows: [string, ReactNode][] }) {
  const { t } = useTranslation("pages");
  if (rows.length === 0) return <div className="muted" style={{ padding: 16 }}>{t("admin.common.noData")}</div>;
  return (
    <table className="ds-kv">
      <tbody>
        {rows.map(([k, v]) => (
          <tr key={k}>
            <th>{k}</th>
            <td>{v}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function Loading() {
  return (
    <div style={{ padding: 40, textAlign: "center" }}>
      <Spin />
    </div>
  );
}

export function LoadError({ err, onRetry }: { err: string; onRetry?: () => void }) {
  const { t } = useTranslation("pages");
  return (
    <Alert
      type="warning"
      showIcon
      message={err}
      action={onRetry ? <Button size="small" onClick={onRetry}>{t("admin.common.retry")}</Button> : undefined}
      style={{ marginBottom: 12 }}
    />
  );
}

export const fmtMs = (v: number | null | undefined): string => (typeof v === "number" && Number.isFinite(v) ? fmt(Math.round(v * 10) / 10) : "–");

export function fmtBytes(v: number | null | undefined): string {
  if (typeof v !== "number" || !Number.isFinite(v)) return "–";
  if (v < 1024) return `${fmt(v)} B`;
  if (v < 1024 * 1024) return `${fmt(Math.round(v / 102.4) / 10)} KB`;
  return `${fmt(Math.round(v / 104857.6) / 10)} MB`;
}

export function YesNo({ v }: { v: boolean | undefined }) {
  const { t } = useTranslation("pages");
  return v ? <span style={{ color: "var(--ds-success)" }}>{t("admin.common.yes")}</span> : <span className="muted">{t("admin.common.no")}</span>;
}

/** Plain-text rendering of an arbitrary backend value (graph stats, etc.). */
export function fmtAny(v: unknown): string {
  if (v === null || v === undefined || v === "") return "–";
  if (typeof v === "number") return fmt(v);
  if (typeof v === "boolean") return v ? i18n.t("pages:admin.common.yes") : i18n.t("pages:admin.common.no");
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
}

/** A cell value in a before → after diff. */
export function fmtCell(v: unknown): string {
  if (v === null || v === undefined || v === "") return i18n.t("pages:admin.common.emptyValue");
  if (typeof v === "number") return fmt(v);
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
}

// ------------------------------------------------------- lifecycle badge

export const LIFECYCLES: ScenarioLifecycle[] = ["active", "committed", "discarded", "archived"];

/** The shared StatusBadge knows all four lifecycle states (and their translations). */
export function LifecycleBadge({ status }: { status: ScenarioLifecycle | string | null | undefined }) {
  if (status === "active" || status === "committed" || status === "discarded" || status === "archived") return <StatusBadge kind={status} />;
  return <span className="muted">—</span>;
}

// ------------------------------------------------------------ filter bar

export function FilterField({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="ds-filter">
      <span className="ds-filter__label">{label}</span>
      {children}
    </div>
  );
}

/** Text filter that commits on Enter, blur or clear, not on every keystroke. */
export function TextFilter({
  value,
  onCommit,
  placeholder,
  width = 140,
}: {
  value: string | undefined;
  onCommit: (v: string) => void;
  placeholder?: string;
  width?: number;
}) {
  const outer = value ?? "";
  const [v, setV] = useState(outer);
  useEffect(() => setV(outer), [outer]);
  return (
    <Input
      size="small"
      allowClear
      value={v}
      placeholder={placeholder}
      style={{ width }}
      onChange={(e) => {
        setV(e.target.value);
        if (e.target.value === "" && outer !== "") onCommit("");
      }}
      onBlur={() => {
        if (v.trim() !== outer) onCommit(v.trim());
      }}
      onPressEnter={() => onCommit(v.trim())}
    />
  );
}

export function GenerationSwitch({ value, onChange }: { value: LoadScope; onChange: (v: LoadScope) => void }) {
  const { t } = useTranslation("pages");
  return (
    <Segmented
      size="small"
      value={value}
      onChange={(v) => onChange(v as LoadScope)}
      options={[
        { label: t("admin.common.thisLoad"), value: "current" },
        { label: t("admin.common.allGenerations"), value: "all" },
      ]}
    />
  );
}

type RangePickerProps = GetProps<typeof DatePicker.RangePicker>;

/** UTC "YYYY-MM-DDTHH:MM:SS" the backend parses as UTC (§47). */
function toUtc(d: { toDate(): Date } | null | undefined): string | undefined {
  if (!d) return undefined;
  return d.toDate().toISOString().slice(0, 19);
}

/** Date range → since/until in UTC; whole local days are selected. */
export function DateRangeFilter({ onChange }: { onChange: (since: string | undefined, until: string | undefined) => void }) {
  const handle: RangePickerProps["onChange"] = (v) => {
    onChange(toUtc(v?.[0]?.startOf("day")), toUtc(v?.[1]?.endOf("day")));
  };
  return <DatePicker.RangePicker size="small" allowEmpty={[true, true]} onChange={handle} style={{ width: 240 }} />;
}

// ------------------------------------------------------------ CSV export

/** Fetch with the session (Bearer + cookie) and hand the file to the browser.
 * Fetching rather than window.open means no popup blocker and a real filename. */
export async function downloadFile(url: string, filename: string): Promise<void> {
  const headers: Record<string, string> = {};
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  const res = await fetch(url, { headers, credentials: "same-origin" });
  if (!res.ok) {
    let detail = res.statusText || `HTTP ${res.status}`;
    try {
      const j = (await res.json()) as { detail?: unknown };
      if (typeof j.detail === "string") detail = j.detail;
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, detail, url);
  }
  const blob = await res.blob();
  const href = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = href;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(href), 1000);
}

export function stamp(): string {
  const d = new Date();
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}`;
}

export function ExportButton({ url, filename, disabled }: { url: string; filename: string; disabled?: boolean }) {
  const { t } = useTranslation("pages");
  const { message } = AntApp.useApp();
  const [busy, setBusy] = useState(false);
  const run = async () => {
    setBusy(true);
    try {
      await downloadFile(url, filename);
    } catch (e) {
      message.error(errorText(e, t("admin.common.exportFailed")));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Button size="small" icon={<DownloadOutlined />} onClick={run} loading={busy} disabled={disabled}>
      {t("admin.common.exportCsv")}
    </Button>
  );
}

/** antd Table pagination for a server-paged list. */
export function serverPagination(
  page: number,
  pageSize: number,
  total: number,
  onChange: (page: number, pageSize: number) => void,
  showTotal: (total: number) => string,
) {
  return {
    current: page,
    pageSize,
    total,
    size: "small" as const,
    showSizeChanger: true,
    pageSizeOptions: [25, 50, 100, 200],
    showTotal,
    onChange,
  };
}
