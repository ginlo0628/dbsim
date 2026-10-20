/* 春日 Spring palette — the same tokens static/_theme.css uses, mapped onto
 * Ant Design's ConfigProvider tokens and AG-Grid's Quartz theme parameters
 * (which the Theming API emits as --ag-* CSS variables), one set per mode.
 *
 * Mode lives on <html data-theme> (shared with the PoC pages through the
 * localStorage key "deltasim.theme") and on <html data-ag-theme-mode>, which
 * is what AG-Grid reads to pick the light or dark parameter set.
 */
import { useCallback, useEffect, useState } from "react";
import { theme as antdTheme, type ThemeConfig } from "antd";
import { themeQuartz } from "ag-grid-community";

export type Mode = "light" | "dark";
export const STORAGE_KEY = "deltasim.theme";

export const FONT =
  '"Noto Sans TC","Microsoft JhengHei",system-ui,-apple-system,"Segoe UI",Roboto,sans-serif';

/** Categorical ramp shared by both modes (chart series keep their meaning). */
export const CATEGORICAL = [
  "#04699F", "#4D96C1", "#55A4A1", "#FE7F82", "#6FD0ED", "#73A2E3", "#95B3DA", "#668A9F",
] as const;

export const palette = {
  light: {
    bg: "#eef2f7", card: "#ffffff", panel: "#f7f9fc",
    line: "#dfe6ef", lineStrong: "#c7d3e0", grid: "#e8edf4",
    text: "#1f2d3d", ink2: "#35485e", muted: "#7a8ca0",
    accent: "#04699F", accent2: "#03567f", soft: "#e6f1f8",
    blue: "#4D96C1", green: "#55A4A1", danger: "#FE7F82", warn: "#d98c2b",
  },
  dark: {
    bg: "#1b2437", card: "#222c42", panel: "#27324a",
    line: "#31405c", lineStrong: "#41536f", grid: "#2c3850",
    text: "#e6ecf3", ink2: "#c3d0de", muted: "#90a2ba",
    accent: "#3e9ad0", accent2: "#6FD0ED", soft: "#1b3348",
    blue: "#73A2E3", green: "#5fb5b1", danger: "#FE7F82", warn: "#e0a24e",
  },
} as const;

/** Status lamp colours for late_days (0 / 1–7 / >7). */
export const LAMP = { ok: "#55A4A1", warn: "#d98c2b", late: "#FE7F82" } as const;

// ------------------------------------------------------------- Ant Design

export function antdConfig(mode: Mode): ThemeConfig {
  const p = palette[mode];
  const dark = mode === "dark";
  return {
    algorithm: dark ? antdTheme.darkAlgorithm : antdTheme.defaultAlgorithm,
    token: {
      colorPrimary: p.accent,
      colorInfo: p.accent,
      colorLink: p.accent,
      colorSuccess: p.green,
      colorWarning: p.warn,
      colorError: p.danger,
      colorBgLayout: p.bg,
      colorBgContainer: p.card,
      colorBgElevated: dark ? p.panel : p.card,
      colorBorder: p.lineStrong,
      colorBorderSecondary: p.line,
      colorText: p.text,
      colorTextSecondary: p.ink2,
      colorTextTertiary: p.muted,
      colorTextQuaternary: p.muted,
      fontFamily: FONT,
      fontSize: 13,
      borderRadius: 6,
      borderRadiusSM: 4,
      controlHeight: 28,
      controlHeightSM: 24,
      lineWidth: 1,
      motion: false,
    },
    components: {
      Tabs: {
        cardBg: p.panel,
        cardHeight: 32,
        cardPadding: "4px 12px",
        horizontalMargin: "0",
        itemSelectedColor: p.accent,
        itemHoverColor: p.accent,
      },
      Select: { optionSelectedBg: p.soft },
      Button: { fontWeight: 500 },
      Drawer: { paddingLG: 16 },
      Tag: { defaultBg: p.soft },
    },
  };
}

// ---------------------------------------------------------------- AG-Grid

const agCommon = {
  fontFamily: FONT,
  fontSize: 12.5,
  headerFontSize: 12,
  headerFontWeight: 600,
  spacing: 5,
  rowHeight: 28,
  headerHeight: 30,
  wrapperBorderRadius: 0,
  wrapperBorder: false,
  columnBorder: true,
  headerColumnBorder: true,
  pinnedColumnBorder: true,
  cellHorizontalPaddingScale: 0.8,
} as const;

/** Quartz with both palettes; AG-Grid switches on <html data-ag-theme-mode>. */
export const agTheme = themeQuartz
  .withParams(
    {
      ...agCommon,
      browserColorScheme: "light",
      backgroundColor: palette.light.card,
      foregroundColor: palette.light.text,
      headerBackgroundColor: palette.light.panel,
      headerTextColor: palette.light.ink2,
      borderColor: palette.light.line,
      accentColor: palette.light.accent,
      chromeBackgroundColor: palette.light.panel,
      oddRowBackgroundColor: "rgba(4, 105, 159, 0.03)",
      rowHoverColor: "rgba(4, 105, 159, 0.08)",
      selectedRowBackgroundColor: "rgba(4, 105, 159, 0.14)",
      subtleTextColor: palette.light.muted,
    },
    "light",
  )
  .withParams(
    {
      ...agCommon,
      browserColorScheme: "dark",
      backgroundColor: palette.dark.card,
      foregroundColor: palette.dark.text,
      headerBackgroundColor: palette.dark.panel,
      headerTextColor: palette.dark.ink2,
      borderColor: palette.dark.line,
      accentColor: palette.dark.accent,
      chromeBackgroundColor: palette.dark.panel,
      oddRowBackgroundColor: "rgba(255, 255, 255, 0.03)",
      rowHoverColor: "rgba(62, 154, 208, 0.16)",
      selectedRowBackgroundColor: "rgba(62, 154, 208, 0.26)",
      subtleTextColor: palette.dark.muted,
    },
    "dark",
  );

// ------------------------------------------------------------ mode state

function readStored(): Mode | null {
  try {
    const v = localStorage.getItem(STORAGE_KEY);
    return v === "dark" || v === "light" ? v : null;
  } catch {
    return null;
  }
}

function currentMode(): Mode {
  const attr = document.documentElement.getAttribute("data-theme");
  if (attr === "dark" || attr === "light") return attr;
  const stored = readStored();
  if (stored) return stored;
  try {
    return matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  } catch {
    return "light";
  }
}

/** Write the mode onto <html> (both attributes) and into every same-origin iframe. */
export function applyMode(mode: Mode): void {
  const h = document.documentElement;
  h.setAttribute("data-theme", mode);
  h.setAttribute("data-ag-theme-mode", mode);
  h.style.colorScheme = mode;
  // The embedded PoC pages read the same key on load; push the live value so
  // an already-open tab follows the toggle without a reload.
  document.querySelectorAll("iframe").forEach((f) => {
    try {
      f.contentDocument?.documentElement.setAttribute("data-theme", mode);
    } catch {
      /* cross-origin or not yet loaded */
    }
  });
}

/** The app's single source of truth for light/dark; persists and syncs across tabs. */
export function useThemeMode(): [Mode, (m: Mode) => void] {
  const [mode, setModeState] = useState<Mode>(() => currentMode());

  const setMode = useCallback((m: Mode) => {
    try {
      localStorage.setItem(STORAGE_KEY, m);
    } catch {
      /* storage blocked; the attribute still switches */
    }
    applyMode(m);
    setModeState(m);
  }, []);

  useEffect(() => {
    applyMode(mode);
  }, [mode]);

  // Another document on this origin (a PoC page in an iframe or another tab)
  // flipped the switch: follow it.
  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key !== STORAGE_KEY) return;
      if (e.newValue === "dark" || e.newValue === "light") {
        applyMode(e.newValue);
        setModeState(e.newValue);
      }
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  return [mode, setMode];
}
