/* Header + nav + routed page. A dataset that is not loaded yet is a
 * system condition, not something a planner can fix, so the shell says so
 * once instead of every page showing its own empty grid.
 *
 * Two frames for the same pages (app/ui.ts): the Ant Design style puts the
 * objects in a collapsible side menu next to a white header; the ledger style
 * keeps the header with the object tabs under it.
 */
import { Suspense, useState, type ReactNode } from "react";
import { Link, Outlet, useLocation, useNavigate } from "react-router-dom";
import { Alert, Layout, Menu, Spin, type MenuProps } from "antd";
import { useTranslation } from "react-i18next";
import { useAuth } from "../app/auth";
import { useScenario } from "../app/scenario";
import { IS_ANTD } from "../app/ui";
import { BrandMark } from "../components";
import { AppNav, useNavItems } from "./AppNav";
import { GlobalHeader } from "./GlobalHeader";

const COLLAPSE_KEY = "dbsim.sider";

function SideMenu() {
  const items = useNavItems();
  const { t } = useTranslation();
  const nav = useNavigate();
  const { pathname } = useLocation();
  const [collapsed, setCollapsed] = useState(() => {
    try {
      return window.localStorage.getItem(COLLAPSE_KEY) === "1";
    } catch {
      return false;
    }
  });
  const toggle = (c: boolean) => {
    setCollapsed(c);
    try {
      window.localStorage.setItem(COLLAPSE_KEY, c ? "1" : "0");
    } catch {
      /* not remembered */
    }
  };
  // the entry whose path is the longest prefix of the address is the selected one
  const selected = items
    .filter((it) => (it.to === "/" ? pathname === "/" : pathname === it.to || pathname.startsWith(`${it.to}/`)))
    .sort((a, b) => b.to.length - a.to.length)[0]?.to;
  const menu: MenuProps["items"] = [];
  items.forEach((it, i) => {
    if (i > 0 && items[i - 1].group !== it.group) menu.push({ type: "divider", key: `d-${it.to}` });
    menu.push({ key: it.to, icon: it.icon, label: it.label });
  });
  return (
    <Layout.Sider className="ads-sider" theme="light" width={248} collapsedWidth={64} collapsible collapsed={collapsed} onCollapse={toggle} breakpoint="lg">
      <Link to="/" className="ads-logo" title={`${t("app.brand")} ${t("app.product")}`}>
        <BrandMark />
        {collapsed ? null : (
          <span>
            {t("app.brand")} <span className="ads-logo__sub">{t("app.product")}</span>
          </span>
        )}
      </Link>
      <Menu className="ads-menu" mode="inline" items={menu} selectedKeys={selected ? [selected] : []} onClick={(e) => nav(e.key)} />
    </Layout.Sider>
  );
}

export function AppShell() {
  const { state } = useScenario();
  const { isAdmin } = useAuth();
  const { t } = useTranslation();
  const main: ReactNode = (
    <main className="ds-main">
      {state && !state.loaded ? (
        <Alert type="warning" showIcon banner message={isAdmin ? t("shell.notLoadedAdmin") : t("shell.notLoadedUser")} />
      ) : null}
      <Suspense
        fallback={
          <div style={{ padding: 48, textAlign: "center" }}>
            <Spin />
          </div>
        }
      >
        <Outlet />
      </Suspense>
    </main>
  );
  if (IS_ANTD) {
    return (
      <Layout className="ads-layout" hasSider>
        <SideMenu />
        <Layout>
          <GlobalHeader />
          {main}
        </Layout>
      </Layout>
    );
  }
  return (
    <div className="ds-shell">
      <GlobalHeader />
      <AppNav />
      {main}
    </div>
  );
}
