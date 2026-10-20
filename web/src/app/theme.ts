/* Lightning-style design tokens (CONTRACTS.md §40.2), applied to Ant Design
 * through ConfigProvider and to AG-Grid through the Quartz theme parameters.
 * Light only — the same values live as CSS custom properties in
 * styles/slds.css so plain markup and the two libraries agree on every colour.
 */
import type { ThemeConfig } from "antd";
import { themeQuartz } from "ag-grid-community";

export const FONT =
  '"Segoe UI","Noto Sans TC","Microsoft JhengHei",system-ui,-apple-system,Roboto,sans-serif';

export const slds = {
  canvas: "#F3F3F3",
  card: "#FFFFFF",
  tableHead: "#FAFAF9",
  line: "#E5E5E5",
  lineStrong: "#C9C9C9",
  text: "#181818",
  text2: "#444444",
  muted: "#747474",
  brand: "#0176D3",
  brandHover: "#014486",
  brandSoft: "#EEF4FF",
  link: "#0B5CAB",
  success: "#2E844A",
  successSoft: "#EBF7E6",
  warning: "#DD7A01",
  warningSoft: "#FEF4E6",
  error: "#BA0517",
  errorSoft: "#FEF1EE",
  info: "#0176D3",
  pendingSoft: "#FFF7D6",
} as const;

/** Icon tile colours per object, the way Lightning colours its object icons. */
export const OBJECT_COLOR = {
  home: "#0176D3",
  scenario: "#7F8DE1",
  workbook: "#06A59A",
  dashboard: "#DD7A01",
  balance: "#2E844A",
  admin: "#5867E8",
  user: "#747474",
} as const;

export const CATEGORICAL = [
  "#0176D3", "#06A59A", "#DD7A01", "#7F8DE1", "#2E844A", "#BA0517", "#5867E8", "#747474",
] as const;

export const LAMP = { ok: slds.success, warn: slds.warning, late: slds.error } as const;

export const antdConfig: ThemeConfig = {
  token: {
    colorPrimary: slds.brand,
    colorInfo: slds.info,
    colorLink: slds.link,
    colorSuccess: slds.success,
    colorWarning: slds.warning,
    colorError: slds.error,
    colorBgLayout: slds.canvas,
    colorBgContainer: slds.card,
    colorBorder: slds.lineStrong,
    colorBorderSecondary: slds.line,
    colorText: slds.text,
    colorTextSecondary: slds.text2,
    colorTextTertiary: slds.muted,
    fontFamily: FONT,
    fontSize: 13,
    borderRadius: 4,
    borderRadiusSM: 4,
    borderRadiusLG: 4,
    controlHeight: 32,
    controlHeightSM: 26,
    lineWidth: 1,
    motion: false,
    boxShadow: "0 2px 2px rgba(0,0,0,.05)",
  },
  components: {
    Button: { fontWeight: 400, defaultBorderColor: slds.lineStrong, defaultColor: slds.link },
    Table: { headerBg: slds.tableHead, headerColor: slds.text2, rowHoverBg: slds.canvas, cellPaddingBlock: 8 },
    Tabs: { itemSelectedColor: slds.text, inkBarColor: slds.brand, horizontalMargin: "0", titleFontSize: 13 },
    Card: { headerFontSize: 13, headerHeight: 44 },
    Select: { optionSelectedBg: slds.brandSoft },
    Tag: { defaultBg: "#F3F3F3" },
    Modal: { titleFontSize: 16 },
    Drawer: { paddingLG: 16 },
    Menu: { itemSelectedBg: slds.brandSoft },
  },
};

/** AG-Grid Quartz aligned to the same tokens (white, grey header, hairlines). */
export const agTheme = themeQuartz.withParams({
  fontFamily: FONT,
  fontSize: 13,
  headerFontSize: 12,
  headerFontWeight: 600,
  spacing: 6,
  rowHeight: 30,
  headerHeight: 32,
  wrapperBorderRadius: 0,
  wrapperBorder: false,
  columnBorder: true,
  headerColumnBorder: true,
  pinnedColumnBorder: true,
  browserColorScheme: "light",
  backgroundColor: slds.card,
  foregroundColor: slds.text,
  headerBackgroundColor: slds.tableHead,
  headerTextColor: slds.text2,
  borderColor: slds.line,
  accentColor: slds.brand,
  chromeBackgroundColor: slds.tableHead,
  oddRowBackgroundColor: slds.card,
  rowHoverColor: slds.canvas,
  selectedRowBackgroundColor: slds.brandSoft,
  subtleTextColor: slds.muted,
  cellHorizontalPaddingScale: 0.9,
});
