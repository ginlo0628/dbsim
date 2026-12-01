/* App navigation bar: the Lightning app name on the left and the object
 * tabs. Role-specific workspaces (Demand for AMs, Balance for BUOD) show for
 * their roles plus planners and admins; the admin tab only for admins.
 */
import { NavLink } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { useAuth } from "../app/auth";

export function AppNav() {
  const { user, isAdmin } = useAuth();
  const { t } = useTranslation();
  const role = user?.role;
  const wide = isAdmin || role === "planner";
  const items = [
    { to: "/", label: t("nav.home"), end: true },
    { to: "/scenarios", label: t("nav.scenarios") },
    { to: "/workbooks", label: t("nav.workbooks") },
    // section 69.6: BOM × BOP structure, every role
    { to: "/bop", label: t("nav.bop") },
    { to: "/dashboards", label: t("nav.dashboards") },
    ...(wide || role === "am" ? [{ to: "/demand", label: t("nav.demand") }] : []),
    // CD to JD on user tables (pages/cdjd): the AM workspace after the Temporal demo, same roles as Demand
    ...(wide || role === "am" ? [{ to: "/cdjd", label: t("nav.cdjd") }] : []),
    ...(wide || role === "buod" || role === "ppd"
      ? [
          { to: "/balance", label: t("nav.balance") },
          // section 69.14: the same balance numbers down the CASDP → JDP → SNP tree, same roles
          { to: "/hbalance", label: t("nav.hbalance") },
          // section 78: availability (bottom-up after netting) and owner-filtered pegging
          { to: "/promise", label: t("nav.promise") },
        ]
      : []),
    // section 67.6: planners build derived tables too; admins reach the same
    // page through the admin tab, so the extra link is for planners only
    ...(role === "planner" ? [{ to: "/derived", label: t("nav.derived") }] : []),
  ];
  return (
    <nav className="ds-nav" aria-label={t("nav.home")}>
      <span className="ds-nav__app">{t("app.product")}</span>
      {items.map((it) => (
        <NavLink key={it.to} to={it.to} end={it.end} className="ds-nav__item">
          {it.label}
        </NavLink>
      ))}
      {isAdmin ? (
        <NavLink to="/admin" className="ds-nav__item" style={{ marginLeft: "auto" }}>
          {t("nav.admin")}
        </NavLink>
      ) : null}
    </nav>
  );
}
