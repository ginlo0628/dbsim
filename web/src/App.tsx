/* Route table and providers (CONTRACTS.md §40.1). Pages are lazy so the
 * login screen does not pay for AG-Grid and recharts.
 */
import { lazy } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { App as AntApp, ConfigProvider } from "antd";
import enUS from "antd/locale/en_US";
import zhTW from "antd/locale/zh_TW";
import { useTranslation } from "react-i18next";
import { AuthProvider, RequireAdmin, RequireAuth } from "./app/auth";
import { ScenarioProvider } from "./app/scenario";
import { antdConfig } from "./app/theme";
import { AppShell } from "./shell/AppShell";

const Login = lazy(() => import("./pages/Login"));
const Home = lazy(() => import("./pages/Home"));
const ScenarioList = lazy(() => import("./pages/scenarios/ScenarioList"));
const ScenarioRecord = lazy(() => import("./pages/scenarios/ScenarioRecord"));
const ScenarioCompare = lazy(() => import("./pages/scenarios/ScenarioCompare"));
const WorkbookList = lazy(() => import("./pages/workbooks/WorkbookList"));
const WorkbookPage = lazy(() => import("./pages/workbooks/WorkbookPage"));
const DashboardList = lazy(() => import("./pages/dashboards/DashboardList"));
const DashboardPage = lazy(() => import("./pages/dashboards/DashboardPage"));
const AdminPage = lazy(() => import("./pages/admin/AdminPage"));
const DemandPage = lazy(() => import("./pages/demand/DemandPage"));
const BalancePage = lazy(() => import("./pages/balance/BalancePage"));
const DerivedPage = lazy(() => import("./pages/DerivedPage"));
const BopPage = lazy(() => import("./pages/bop/BopPage"));
const HbalancePage = lazy(() => import("./pages/hbalance/HbalancePage"));
const PromisePage = lazy(() => import("./pages/promise/PromisePage"));
const CdjdPage = lazy(() => import("./pages/cdjd/CdjdPage"));

export default function App() {
  // re-renders on changeLanguage so AntD's own texts (pagination, pickers) follow
  const { i18n } = useTranslation();
  return (
    <ConfigProvider locale={i18n.language === "zh" ? zhTW : enUS} theme={antdConfig} button={{ autoInsertSpace: false }}>
      <AntApp>
        <BrowserRouter basename="/app">
          <AuthProvider>
            <ScenarioProvider>
              <Routes>
                <Route path="/login" element={<Login />} />
                <Route
                  element={
                    <RequireAuth>
                      <AppShell />
                    </RequireAuth>
                  }
                >
                  <Route index element={<Home />} />
                  <Route path="scenarios" element={<ScenarioList />} />
                  <Route path="scenarios/compare" element={<ScenarioCompare />} />
                  <Route path="scenarios/:sid" element={<ScenarioRecord />} />
                  <Route path="workbooks" element={<WorkbookList />} />
                  <Route path="workbooks/:id" element={<WorkbookPage />} />
                  <Route path="dashboards" element={<DashboardList />} />
                  <Route path="dashboards/:id" element={<DashboardPage />} />
                  <Route path="demand" element={<DemandPage />} />
                  <Route path="balance" element={<BalancePage />} />
                  <Route path="derived" element={<DerivedPage />} />
                  <Route path="bop" element={<BopPage />} />
                  <Route path="hbalance" element={<HbalancePage />} />
                  <Route path="promise" element={<PromisePage />} />
                  <Route path="cdjd" element={<CdjdPage />} />
                  <Route path="cdjd/:batch" element={<CdjdPage />} />
                  <Route
                    path="admin/*"
                    element={
                      <RequireAdmin>
                        <AdminPage />
                      </RequireAdmin>
                    }
                  />
                  <Route path="*" element={<Navigate to="/" replace />} />
                </Route>
              </Routes>
            </ScenarioProvider>
          </AuthProvider>
        </BrowserRouter>
      </AntApp>
    </ConfigProvider>
  );
}
