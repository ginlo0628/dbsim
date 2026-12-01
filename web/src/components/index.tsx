/* Shared building blocks in the Lightning idiom: page header with icon tile
 * and highlights, card, KPI tile, status badges, late lamp, list view and
 * empty state. Pages compose these; they never restyle them. All text comes
 * from the "common" dictionary; numbers follow the UI language.
 */
import type { CSSProperties, ReactNode } from "react";
import { Empty, Table, Tag, type TableProps } from "antd";
import { useTranslation } from "react-i18next";
import i18n, { localeTag } from "../i18n";
import type { OBJECT_COLOR } from "../app/theme";
import { IS_ANTD } from "../app/ui";

// ------------------------------------------------------------ BrandMark

/** The mark of the product: a delta (the Δ of DeltaSim) drawn as a stroke in ink. */
export function BrandMark() {
  return (
    <span className="ds-brand__mark" aria-hidden="true">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinejoin="round">
        <path d="M12 3.5 L21 20.5 H3 Z" />
      </svg>
    </span>
  );
}

// ----------------------------------------------------------- PageHeader

export type ObjectKind = keyof typeof OBJECT_COLOR;

export interface Highlight {
  label: string;
  value: ReactNode;
}

interface PageHeaderProps {
  kind: ObjectKind;
  object?: string;
  title: ReactNode;
  meta?: ReactNode;
  actions?: ReactNode;
  highlights?: Highlight[];
  children?: ReactNode;
}

/** The title row sits on the ground: the object type in grey, then the page as the
 *  one h1 (a breadcrumb), one grey sentence under it, the real actions on the right. */
export function PageHeader({ kind, object, title, meta, actions, highlights, children }: PageHeaderProps) {
  return (
    <div className={`ds-page-header ds-page-header--${kind}`}>
      <div className="ds-page-header__row">
        <div className="ds-page-header__titles">
          <div className="ds-page-header__crumb">
            {object ? <span className="ds-page-header__object">{object}</span> : null}
            <h1 className="ds-page-header__title truncate">{title}</h1>
          </div>
          {meta ? <div className="ds-page-header__meta">{meta}</div> : null}
        </div>
        {actions ? <div className="ds-page-header__actions">{actions}</div> : null}
      </div>
      {highlights?.length ? (
        <div className="ds-highlights">
          {highlights.map((h) => (
            <div className="ds-highlight" key={h.label}>
              <div className="ds-highlight__label">{h.label}</div>
              <div className="ds-highlight__value">{h.value}</div>
            </div>
          ))}
        </div>
      ) : null}
      {children}
    </div>
  );
}

// ----------------------------------------------------------------- Card

interface CardProps {
  title?: ReactNode;
  count?: number | string;
  extra?: ReactNode;
  flush?: boolean;
  fill?: boolean;
  foot?: ReactNode;
  style?: CSSProperties;
  className?: string;
  children?: ReactNode;
}

export function Card({ title, count, extra, flush, fill, foot, style, className, children }: CardProps) {
  return (
    <section className={`ds-card${fill ? " ds-card--fill" : ""}${className ? ` ${className}` : ""}`} style={style}>
      {title !== undefined || extra ? (
        <header className="ds-card__head">
          <h2 className="ds-card__title truncate">
            {title}
            {count !== undefined ? <span className="ds-card__count">({count})</span> : null}
          </h2>
          {extra}
        </header>
      ) : null}
      <div className={`ds-card__body${flush ? " ds-card__body--flush" : ""}`}>{children}</div>
      {foot ? <footer className="ds-card__foot">{foot}</footer> : null}
    </section>
  );
}

// ----------------------------------------------------------- formatting

const formatters = new Map<string, Intl.NumberFormat>();
function nf(): Intl.NumberFormat {
  const tag = localeTag();
  let f = formatters.get(tag);
  if (!f) {
    f = new Intl.NumberFormat(tag, { maximumFractionDigits: 1 });
    formatters.set(tag, f);
  }
  return f;
}

export const fmt = (v: number | null | undefined): string =>
  v === null || v === undefined || !Number.isFinite(v) ? "–" : nf().format(v);

export function fmtNum(v: unknown): string {
  if (v === null || v === undefined || v === "") return "";
  const n = typeof v === "number" ? v : Number(v);
  if (!Number.isFinite(n)) return String(v);
  if (n === 0) return "–";
  return nf().format(n);
}

// -------------------------------------------------------------- KpiTile

interface KpiTileProps {
  label: string;
  value: number | null | undefined;
  suffix?: string;
  /** value in the comparison scenario; delta = value − vs */
  vs?: number | null;
  vsLabel?: string;
  /** which direction is good news (late counts: "down") */
  good?: "down" | "up";
  onClick?: () => void;
}

export function KpiTile({ label, value, suffix, vs, vsLabel, good = "down", onClick }: KpiTileProps) {
  const { t } = useTranslation();
  let delta: ReactNode = null;
  if (typeof vs === "number" && typeof value === "number") {
    const d = value - vs;
    const cls = d === 0 ? "flat" : (d < 0) === (good === "down") ? "good" : "bad";
    delta = (
      <div className={`ds-kpi__delta ds-kpi__delta--${cls}`}>
        {d === 0 ? t("kpi.sameAsBase") : `${d > 0 ? "▲" : "▼"} ${fmt(Math.abs(d))} ${vsLabel ?? t("kpi.vsBase")}`}
      </div>
    );
  }
  return (
    <div className="ds-card ds-kpi" onClick={onClick} style={onClick ? { cursor: "pointer" } : undefined}>
      <div className="ds-kpi__label">{label}</div>
      <div className="ds-kpi__value">
        {fmt(value)}
        {suffix ? <span style={{ fontSize: 13, fontWeight: 400, marginLeft: 4 }}>{suffix}</span> : null}
      </div>
      {delta}
    </div>
  );
}

// ---------------------------------------------------------- StatusBadge

export type BadgeKind =
  | "active"
  | "committed"
  | "base"
  | "admin"
  | "planner"
  | "pending"
  | "input"
  | "control"
  | "calculated"
  | "derived"
  | "discarded"
  | "archived";

/** Translated label for a badge kind (also usable outside React, e.g. in grid renderers). */
export function badgeLabel(kind: BadgeKind): string {
  return i18n.t(`status.${kind}`, { ns: "common" });
}

/** Ant Design tag colour per kind (Ant Design style only). */
const TAG_COLOR: Record<BadgeKind, string | undefined> = {
  active: "processing", committed: "success", base: undefined, admin: "blue", planner: undefined, pending: "warning",
  input: undefined, control: "purple", calculated: undefined, derived: "cyan", discarded: undefined, archived: undefined,
};

export function StatusBadge({ kind, label }: { kind: BadgeKind; label?: string }) {
  const { t } = useTranslation();
  if (IS_ANTD) return <Tag color={TAG_COLOR[kind]} style={{ marginInlineEnd: 0 }}>{label ?? t(`status.${kind}`)}</Tag>;
  return <span className={`ds-badge ds-badge--${kind}`}>{label ?? t(`status.${kind}`)}</span>;
}

// ----------------------------------------------------------------- Lamp

export function lampLevel(days: number): "ok" | "warn" | "late" {
  return days <= 0 ? "ok" : days <= 7 ? "warn" : "late";
}

export function Lamp({ days, showText = true }: { days: number; showText?: boolean }) {
  const { t } = useTranslation();
  const lvl = lampLevel(days);
  const title = days <= 0 ? t("lamp.onTime") : t("lamp.lateDays", { days });
  return (
    <span className={`ds-lamp ds-lamp--${lvl}`} title={title}>
      <span className="ds-lamp__dot" aria-hidden="true" />
      {showText ? (days <= 0 ? t("lamp.onTime") : t("lamp.late", { days })) : null}
    </span>
  );
}

// ------------------------------------------------------------- ListView

/** AntD table in the Lightning list-view idiom; pass columns/rows as usual. */
export function ListView<T extends object>(props: TableProps<T>) {
  return (
    <Table<T>
      size="middle"
      className="ds-listview"
      pagination={props.pagination ?? { pageSize: 25, showSizeChanger: false, hideOnSinglePage: true }}
      {...props}
    />
  );
}

// ------------------------------------------------------------ EmptyState

export function EmptyState({ title, text, action, icon }: { title: string; text?: string; action?: ReactNode; icon?: string }) {
  if (IS_ANTD) {
    return (
      <div className="ds-empty">
        <Empty
          image={Empty.PRESENTED_IMAGE_SIMPLE}
          description={
            <>
              <div style={{ fontWeight: 600, color: "var(--ds-text)" }}>{title}</div>
              {text ? <div style={{ color: "var(--ds-text2)" }}>{text}</div> : null}
            </>
          }
        >
          {action}
        </Empty>
      </div>
    );
  }
  return (
    <div className="ds-empty">
      {icon ? <div className="ds-empty__icon" aria-hidden="true">{icon}</div> : null}
      <h4>{title}</h4>
      {text ? <p>{text}</p> : null}
      {action}
    </div>
  );
}
