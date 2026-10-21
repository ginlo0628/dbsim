/* /derived — the derived-tables workspace for planners (CONTRACTS.md §67.6).
 * Admins reach the same tab inside the admin page; this route exists because
 * /admin is admin-only while §67 lets planners build derived tables too. */
import { Navigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { PageHeader } from "../components";
import { useAuth } from "../app/auth";
import DerivedTab from "./admin/tabs/DerivedTab";

export default function DerivedPage() {
  const { user, isAdmin } = useAuth();
  const { t } = useTranslation("pages");
  const { t: tc } = useTranslation("common");
  if (!user) return null;
  if (!isAdmin && user.role !== "planner") return <Navigate to="/" replace />;
  return (
    <div className="ds-page">
      <PageHeader kind="admin" object={tc("nav.derived")} title={t("derived.pageTitle")} meta={t("derived.pageMeta")} />
      <DerivedTab />
    </div>
  );
}
