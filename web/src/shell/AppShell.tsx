/* Header + nav + routed page. A dataset that is not loaded yet is a
 * system condition, not something a planner can fix, so the shell says so
 * once instead of every page showing its own empty grid.
 */
import { Suspense } from "react";
import { Outlet } from "react-router-dom";
import { Alert, Spin } from "antd";
import { useTranslation } from "react-i18next";
import { useAuth } from "../app/auth";
import { useScenario } from "../app/scenario";
import { AppNav } from "./AppNav";
import { GlobalHeader } from "./GlobalHeader";

export function AppShell() {
  const { state } = useScenario();
  const { isAdmin } = useAuth();
  const { t } = useTranslation();
  return (
    <div className="ds-shell">
      <GlobalHeader />
      <AppNav />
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
    </div>
  );
}
