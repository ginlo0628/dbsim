/* App navigation. One list of objects (role-specific workspaces show for their
 * roles plus planners and admins; the admin entry only for admins), drawn two
 * ways: object tabs under the header (ledger style) or a side menu (Ant Design
 * style, see AppShell).
 */
import type { ReactNode } from "react";
import { NavLink } from "react-router-dom";
import {
  ApartmentOutlined, BarChartOutlined, BranchesOutlined, CheckCircleOutlined, ClusterOutlined, DashboardOutlined, FunctionOutlined,
  HomeOutlined, LineChartOutlined, SettingOutlined, SwapOutlined, TableOutlined,
} from "@ant-design/icons";
import { useTranslation } from "react-i18next";
import { useAuth } from "../app/auth";

export interface NavItem {
  to: string;
  label: string;
  icon: ReactNode;
  end?: boolean;
  /** side menu only: planning objects, demand, supply, build, admin */
  group: "plan" | "demand" | "supply" | "build" | "admin";
}

export function useNavItems(): NavItem[] {
  const { user, isAdmin } = useAuth();
  const { t } = useTranslation();
  const role = user?.role;
  const wide = isAdmin || role === "planner";
  const am = wide || role === "am";
  const supply = wide || role === "buod" || role === "ppd";
  const items: (NavItem | false)[] = [
    { to: "/", label: t("nav.home"), end: true, icon: <HomeOutlined />, group: "plan" },
    { to: "/scenarios", label: t("nav.scenarios"), icon: <BranchesOutlined />, group: "plan" },
    { to: "/workbooks", label: t("nav.workbooks"), icon: <TableOutlined />, group: "plan" },
    // section 69.6: BOM × BOP structure, every role
    { to: "/bop", label: t("nav.bop"), icon: <ApartmentOutlined />, group: "plan" },
    { to: "/dashboards", label: t("nav.dashboards"), icon: <DashboardOutlined />, group: "plan" },
    am && { to: "/demand", label: t("nav.demand"), icon: <LineChartOutlined />, group: "demand" },
    // CD to JD on user tables (pages/cdjd): the AM workspace after the Temporal demo, same roles as Demand
    am && { to: "/cdjd", label: t("nav.cdjd"), icon: <SwapOutlined />, group: "demand" },
    supply && { to: "/balance", label: t("nav.balance"), icon: <BarChartOutlined />, group: "supply" },
    // section 69.14: the same balance numbers down the CASDP → JDP → SNP tree, same roles
    supply && { to: "/hbalance", label: t("nav.hbalance"), icon: <ClusterOutlined />, group: "supply" },
    // section 78: availability (bottom-up after netting) and owner-filtered pegging
    supply && { to: "/promise", label: t("nav.promise"), icon: <CheckCircleOutlined />, group: "supply" },
    // section 67.6: planners build derived tables too; admins reach the same
    // page through the admin entry, so the extra link is for planners only
    role === "planner" && { to: "/derived", label: t("nav.derived"), icon: <FunctionOutlined />, group: "build" },
    isAdmin && { to: "/admin", label: t("nav.admin"), icon: <SettingOutlined />, group: "admin" },
  ];
  return items.filter(Boolean) as NavItem[];
}

export function AppNav() {
  const { t } = useTranslation();
  const items = useNavItems();
  return (
    <nav className="ds-nav" aria-label={t("nav.home")}>
      <span className="ds-nav__app">{t("app.product")}</span>
      {items.map((it) => (
        <NavLink key={it.to} to={it.to} end={it.end} className="ds-nav__item" style={it.group === "admin" ? { marginLeft: "auto" } : undefined}>
          {it.label}
        </NavLink>
      ))}
    </nav>
  );
}
