/* Admin console. The tab strip sits in the page header and mirrors the URL
 * (/admin/engine … /admin/algorithms … /admin/diag) so each tab is a bookmarkable address; only
 * the active tab is mounted, so a tab fetches when it is opened.
 */
import { useEffect } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Tabs } from "antd";
import { PageHeader } from "../../components";
import AlgorithmsTab from "./tabs/AlgorithmsTab";
import AuditTab from "./tabs/AuditTab";
import ChangesTab from "./tabs/ChangesTab";
import ControlTab from "./tabs/ControlTab";
import DbSchemaTab from "./tabs/DbSchemaTab";
import DatasetTab from "./tabs/DatasetTab";
import DerivedTab from "./tabs/DerivedTab";
import DiagTab from "./tabs/DiagTab";
import EngineTab from "./tabs/EngineTab";
import GroupsTab from "./tabs/GroupsTab";
import MemoryTab from "./tabs/MemoryTab";
import PerfTab from "./tabs/PerfTab";
import RefreshTab from "./tabs/RefreshTab";
import ScenariosTab from "./tabs/ScenariosTab";
import UsersTab from "./tabs/UsersTab";
import UserTablesTab from "./tabs/UserTablesTab";
import "./admin.css";

const TABS = [
  { key: "engine", el: <EngineTab /> },
  // section 71: where the RAM goes, per scenario
  { key: "memory", el: <MemoryTab /> },
  { key: "dataset", el: <DatasetTab /> },
  // section 73: the outside feed -> versioned base, scenarios pinned until they update
  { key: "refresh", el: <RefreshTab /> },
  { key: "scenarios", el: <ScenariosTab /> },
  { key: "users", el: <UsersTab /> },
  { key: "algorithms", el: <AlgorithmsTab /> },
  { key: "control", el: <ControlTab /> },
  { key: "groups", el: <GroupsTab /> },
  { key: "derived", el: <DerivedTab /> },
  // section 77: user tables, their write batches and the ref_ copies SQL sheets read
  { key: "usertables", el: <UserTablesTab /> },
  // section 86: every MariaDB table in use, what it is for and its DDL to copy
  { key: "dbschema", el: <DbSchemaTab /> },
  { key: "audit", el: <AuditTab /> },
  { key: "changes", el: <ChangesTab /> },
  { key: "perf", el: <PerfTab /> },
  { key: "diag", el: <DiagTab /> },
] as const;

type TabKey = (typeof TABS)[number]["key"];
const DEFAULT_TAB: TabKey = "engine";

export default function AdminPage() {
  const { t } = useTranslation("pages");
  const loc = useLocation();
  const nav = useNavigate();
  const seg = loc.pathname.replace(/^\/admin\/?/, "").split("/")[0] ?? "";
  const active: TabKey = TABS.some((tab) => tab.key === seg) ? (seg as TabKey) : DEFAULT_TAB;

  // /admin and unknown sub-paths resolve to the default tab's address.
  useEffect(() => {
    if (seg !== active) nav(`/admin/${active}`, { replace: true });
  }, [seg, active, nav]);

  const cur = TABS.find((tab) => tab.key === active) ?? TABS[0];

  return (
    <div className="ds-page">
      <PageHeader kind="admin" object={t("admin.object")} title={t("admin.title")} meta={t("admin.meta")}>
        <Tabs
          className="ds-admin-tabs"
          activeKey={active}
          onChange={(k) => nav(`/admin/${k}`)}
          items={TABS.map((tab) => ({ key: tab.key, label: t(`admin.tabs.${tab.key}`) }))}
        />
      </PageHeader>
      <div key={active}>{cur.el}</div>
    </div>
  );
}
