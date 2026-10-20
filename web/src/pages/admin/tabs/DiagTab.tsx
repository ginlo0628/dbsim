/* Diagnostics — links to the legacy PoC pages the backend still serves.
 * They are plain anchors (outside the /app router), rely on the session
 * cookie, and are in Chinese only (CONTRACTS.md §52).
 */
import { useTranslation } from "react-i18next";
import { Alert } from "antd";
import { Card } from "../../../components";

/** id → path; titles and one-line descriptions live in the dictionary (admin.diag.pages.<id>). */
const PAGES: { id: string; href: string }[] = [
  { id: "overview", href: "/overview" },
  { id: "scenarios", href: "/scenarios" },
  { id: "demand", href: "/demand" },
  { id: "concurrent", href: "/concurrent" },
  { id: "ctp", href: "/ctp" },
  { id: "bench", href: "/bench" },
  { id: "network", href: "/network" },
  { id: "arch", href: "/arch" },
  { id: "data", href: "/data" },
  { id: "workbook", href: "/workbook" },
];

export default function DiagTab() {
  const { t } = useTranslation("pages");
  return (
    <div>
      <Alert type="info" showIcon style={{ marginBottom: 12 }} message={t("admin.diag.alertTitle")} description={t("admin.diag.alertText")} />
      <Card title={t("admin.diag.title")} count={PAGES.length} flush>
        <ul className="ds-link-list">
          {PAGES.map((p) => (
            <li key={p.id}>
              <a href={p.href} target="_blank" rel="noopener noreferrer">
                {t(`admin.diag.pages.${p.id}.title`)} ↗
              </a>
              <span className="text2">{t(`admin.diag.pages.${p.id}.desc`)}</span>
              <code>{p.href}</code>
            </li>
          ))}
        </ul>
      </Card>
    </div>
  );
}
