import React from "react";
import ReactDOM from "react-dom/client";
import { App as AntApp, ConfigProvider } from "antd";
import zhTW from "antd/locale/zh_TW";
import { AllCommunityModule, ModuleRegistry } from "ag-grid-community";
import App from "./App";
import { antdConfig, useThemeMode } from "./theme";
import "./styles.css";

// Community edition only (MIT); every feature the grid uses is in this bundle.
ModuleRegistry.registerModules([AllCommunityModule]);

function Root() {
  const [mode, setMode] = useThemeMode();
  return (
    <ConfigProvider
      locale={zhTW}
      theme={antdConfig(mode)}
      componentSize="small"
      button={{ autoInsertSpace: false }}
    >
      <AntApp>
        <App mode={mode} setMode={setMode} />
      </AntApp>
    </ConfigProvider>
  );
}

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <Root />
  </React.StrictMode>,
);
