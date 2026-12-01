/* Header + nav + routed page. A dataset that is not loaded yet is a
 * system condition, not something a planner can fix, so the shell says so
 * once instead of every page showing its own empty grid.
 *
 * Two frames for the same pages (app/ui.ts): the Ant Design style puts the
 * objects in a collapsible side menu next to a white header; the ledger style
 * keeps the header with the object tabs under it. The side menu is a greyed
 * navy by default and can be switched to light (remembered per browser).
 */
import { Suspense, useState, type ReactNode } from "react";
import { Link, Outlet, useLocation, useNavigate } from "react-router-dom";
import { Alert, ConfigProvider, Layout, Menu, Spin, Tooltip, type MenuProps } from "antd";
import { DeploymentUnitOutlined, MoonOutlined, SunOutlined } from "@ant-design/icons";
import { useTranslation } from "react-i18next";
import { useAuth } from "../app/auth";
import { useScenario } from "../app/scenario";
import { IS_ANTD } from "../app/ui";
import { BrandMark } from "../components";
import { AppNav, useNavItems } from "./AppNav";
import { GlobalHeader } from "./GlobalHeader";

const COLLAPSE_KEY = "dbsim.sider";
const THEME_KEY = "dbsim.siderTheme";

/** the dark side menu: navy pulled toward grey */
const NAVY = { bg: "#263347", trigger: "#1F2A3B", selected: "#3A4C68", hover: "rgba(255,255,255,0.08)", text: "rgba(255,255,255,0.74)" };
const DARK_NAV = {
  components: {
    Layout: { siderBg: NAVY.bg, triggerBg: NAVY.trigger, triggerColor: "#fff" },
    Menu: {
      darkItemBg: NAVY.bg,
      darkSubMenuItemBg: NAVY.bg,
      darkPopupBg: NAVY.bg,
      darkItemColor: NAVY.text,
      darkItemHoverBg: NAVY.hover,
      darkItemHoverColor: "#fff",
      darkItemSelectedBg: NAVY.selected,
      darkItemSelectedColor: "#fff",
    },
  },
};

function remembered(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}
function remember(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    /* not remembered */
  }
}

function SideMenu() {
  const items = useNavItems();
  const { t } = useTranslation();
  const nav = useNavigate();
  const { pathname } = useLocation();
  const [collapsed, setCollapsed] = useState(() => remembered(COLLAPSE_KEY) === "1");
  const [dark, setDark] = useState(() => remembered(THEME_KEY) !== "light");
  const toggle = (c: boolean) => {
    setCollapsed(c);
    remember(COLLAPSE_KEY, c ? "1" : "0");
  };
  const flip = () => {
    setDark((d) => {
      remember(THEME_KEY, d ? "light" : "dark");
      return !d;
    });
  };
  // the entry whose path is the longest prefix of the address is the selected one
  const selected = items
    .filter((it) => (it.to === "/" ? pathname === "/" : pathname === it.to || pathname.startsWith(`${it.to}/`)))
    .sort((a, b) => b.to.length - a.to.length)[0]?.to;
  // the Demand to Support entries sit in one submenu; the other groups are split by a divider
  const menu: NonNullable<MenuProps["items"]> = [];
  const d2s = items.filter((it) => it.group === "d2s");
  items.forEach((it, i) => {
    if (i > 0 && items[i - 1].group !== it.group) menu.push({ type: "divider", key: `d-${it.to}` });
    if (it.group !== "d2s") menu.push({ key: it.to, icon: it.icon, label: it.label });
    else if (it === d2s[0]) menu.push({ key: "d2s", icon: <DeploymentUnitOutlined />, label: t("nav.d2s"), children: d2s.map((c) => ({ key: c.to, icon: c.icon, label: c.label })) });
  });
  const flipLabel = dark ? t("header.navLight") : t("header.navDark");
  const sider = (
    <Layout.Sider
      className={`ads-sider${dark ? " ads-sider--dark" : ""}`}
      theme={dark ? "dark" : "light"}
      width={264}
      collapsedWidth={64}
      collapsible
      collapsed={collapsed}
      onCollapse={toggle}
      breakpoint="lg"
    >
      <Link to="/" className="ads-logo" title={`${t("app.brand")} ${t("app.product")}`}>
        <BrandMark />
        {collapsed ? null : (
          <span>
            {t("app.brand")} <span className="ads-logo__sub">{t("app.product")}</span>
          </span>
        )}
      </Link>
      <Menu className="ads-menu" mode="inline" inlineIndent={18} theme={dark ? "dark" : "light"} items={menu} defaultOpenKeys={collapsed ? [] : ["d2s"]} selectedKeys={selected ? [selected] : []} onClick={(e) => nav(e.key)} />
      <Tooltip title={collapsed ? flipLabel : undefined} placement="right">
        <button type="button" className="ads-navtheme" onClick={flip} aria-label={flipLabel} aria-pressed={dark}>
          {dark ? <SunOutlined /> : <MoonOutlined />}
          {collapsed ? null : <span>{flipLabel}</span>}
        </button>
      </Tooltip>
    </Layout.Sider>
  );
  return dark ? <ConfigProvider theme={DARK_NAV}>{sider}</ConfigProvider> : sider;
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
