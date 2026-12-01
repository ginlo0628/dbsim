/* Design tokens (CONTRACTS.md §40.2; docs/UI-STYLE.md), applied to Ant Design
 * through ConfigProvider and to AG-Grid through the Quartz theme parameters.
 * Light only. The same values live as CSS custom properties in styles/slds.css
 * so plain markup and the two libraries agree on every colour.
 *
 * The style is an "achromatic ledger": the chrome holds no colour, the primary
 * action is near-black, the one data hue (`brand`) goes on the main data element
 * (chart series, the root node, joined columns), status hues only on status.
 */
import type { ThemeConfig } from "antd";
import { themeQuartz } from "ag-grid-community";
import { IS_ANTD } from "./ui";

export const FONT =
  '"Segoe UI","Noto Sans TC","Microsoft JhengHei",system-ui,-apple-system,Roboto,sans-serif';

const ledger = {
  canvas: "#F2F4F7",
  card: "#FFFFFF",
  tableHead: "#FAFAFA",
  active: "#ECEEF1",
  line: "#E6E8EB",
  rule: "#F0F1F3",
  lineStrong: "#CFD3D9",
  text: "#111111",
  text2: "#5F6368",
  muted: "#686C72",
  primary: "#1D1F20",
  brand: "#0176D3",
  brandHover: "#014486",
  brandSoft: "#E8F0FB",
  link: "#0B5CAB",
  success: "#247B50",
  successSoft: "#DCFAE5",
  warning: "#B45309",
  warningSoft: "#FFFBEB",
  error: "#C4242A",
  errorSoft: "#FFEDEA",
  info: "#0176D3",
  pendingSoft: "#FFF7D6",
};

/** The stock Ant Design palette (v5 seed colours and neutrals) under the same names. */
const ant: typeof ledger = {
  canvas: "#F5F5F5",
  card: "#FFFFFF",
  tableHead: "#FAFAFA",
  active: "#E6F4FF",
  line: "#F0F0F0",
  rule: "#F0F0F0",
  lineStrong: "#D9D9D9",
  text: "#1F1F1F",
  text2: "#595959",
  muted: "#737373",
  primary: "#1677FF",
  brand: "#1677FF",
  brandHover: "#0958D9",
  brandSoft: "#E6F4FF",
  link: "#1677FF",
  success: "#389E0D",
  successSoft: "#F6FFED",
  warning: "#D48806",
  warningSoft: "#FFFBE6",
  error: "#CF1322",
  errorSoft: "#FFF1F0",
  info: "#1677FF",
  pendingSoft: "#FFFBE6",
};

export const slds: Readonly<typeof ledger> = IS_ANTD ? ant : ledger;

/** Object kinds a page header can name (the glyph tiles are gone; the kind
 *  still types the header and keeps the old call sites compiling). */
export const OBJECT_COLOR = {
  home: slds.text,
  scenario: slds.text,
  workbook: slds.text,
  dashboard: slds.text,
  balance: slds.text,
  admin: slds.text,
  user: slds.text,
} as const;

/** Chart series: the data hue first, then ink and greys, status hues last. */
/** chart series: the data hue first, then ink and greys (docs/UI-STYLE.md: colour belongs to data and
 * status, never to decoration); status colours stay out of the categorical run so a "third series" never
 * reads as "bad" */
export const CATEGORICAL: readonly string[] = IS_ANTD
  ? ["#1677FF", "#5AD8A6", "#5D7092", "#F6BD16", "#6F5EF9", "#6DC8EC", "#945FB9", "#FF9845"]
  : ["#0176D3", "#1D1F20", "#8A8F98", "#6F9FD8", "#4A4E55", "#B8BCC4", "#0B5CAB", "#CFD3D9"];

export const LAMP = { ok: slds.success, warn: "#D97706", late: slds.error } as const;

const ledgerConfig: ThemeConfig = {
  token: {
    colorPrimary: slds.primary,
    colorInfo: slds.info,
    colorLink: slds.link,
    colorLinkHover: slds.brandHover,
    colorSuccess: slds.success,
    colorWarning: slds.warning,
    colorError: slds.error,
    colorBgLayout: slds.canvas,
    colorBgContainer: slds.card,
    colorBorder: slds.lineStrong,
    colorBorderSecondary: slds.line,
    colorSplit: slds.rule,
    colorText: slds.text,
    colorTextSecondary: slds.text2,
    colorTextTertiary: slds.muted,
    colorTextPlaceholder: slds.muted,
    fontFamily: FONT,
    fontSize: 14,
    borderRadius: 6,
    borderRadiusSM: 4,
    borderRadiusLG: 8,
    controlHeight: 32,
    controlHeightSM: 26,
    lineWidth: 1,
    motion: false,
    boxShadow: "none",
    boxShadowSecondary: "0 8px 24px rgba(17,17,17,.08)",
  },
  components: {
    Button: {
      fontWeight: 500,
      defaultBorderColor: slds.lineStrong,
      defaultColor: slds.text,
      primaryShadow: "none",
      defaultShadow: "none",
      dangerShadow: "none",
    },
    Table: {
      headerBg: slds.card,
      headerColor: slds.text2,
      headerSplitColor: "transparent",
      borderColor: slds.rule,
      rowHoverBg: slds.tableHead,
      rowSelectedBg: slds.active,
      rowSelectedHoverBg: slds.active,
      cellPaddingBlock: 10,
      headerBorderRadius: 0,
    },
    Tabs: { itemSelectedColor: slds.text, itemColor: slds.text2, itemHoverColor: slds.text, inkBarColor: slds.text, horizontalMargin: "0", titleFontSize: 14 },
    Card: { headerFontSize: 15, headerHeight: 48 },
    Select: { optionSelectedBg: slds.active, optionSelectedFontWeight: 600 },
    Tag: { defaultBg: slds.active, defaultColor: slds.text },
    Modal: { titleFontSize: 16 },
    Drawer: { paddingLG: 20 },
    Menu: { itemSelectedBg: slds.active, itemSelectedColor: slds.text },
    Input: { activeBorderColor: slds.text, hoverBorderColor: slds.text2, activeShadow: "none" },
    Alert: { withDescriptionPadding: "12px 16px" },
    Tree: { nodeSelectedBg: slds.active, nodeSelectedColor: slds.text, nodeHoverBg: slds.tableHead, directoryNodeSelectedBg: slds.active, directoryNodeSelectedColor: slds.text },
  },
};

/** Stock Ant Design: the default algorithm and seed colours, only the font and the
 *  layout surfaces are named so the side menu and the header are white sheets. */
const antConfig: ThemeConfig = {
  token: { colorPrimary: ant.primary, colorInfo: ant.primary, colorLink: ant.primary, fontFamily: FONT, fontSize: 14, borderRadius: 6, colorBgLayout: ant.canvas },
  components: {
    Layout: { headerBg: "#FFFFFF", siderBg: "#FFFFFF", lightSiderBg: "#FFFFFF", lightTriggerBg: "#FFFFFF", lightTriggerColor: ant.text2, headerHeight: 56, headerPadding: "0 24px", bodyBg: ant.canvas },
    Menu: { itemBorderRadius: 6, activeBarBorderWidth: 0, itemMarginInline: 8 },
    Table: { headerBg: ant.tableHead, headerBorderRadius: 0 },
    Card: { headerFontSize: 16 },
  },
};

export const antdConfig: ThemeConfig = IS_ANTD ? antConfig : ledgerConfig;

/** AG-Grid Quartz aligned to the same tokens: white, a grey regular header, light rules. */
export const agTheme = themeQuartz.withParams({
  fontFamily: FONT,
  fontSize: 13,
  headerFontSize: 12,
  spacing: 6,
  rowHeight: 32,
  headerHeight: 36,
  wrapperBorderRadius: 0,
  wrapperBorder: false,
  columnBorder: true,
  headerColumnBorder: true,
  pinnedColumnBorder: true,
  browserColorScheme: "light",
  backgroundColor: slds.card,
  foregroundColor: slds.text,
  headerBackgroundColor: IS_ANTD ? slds.tableHead : slds.card,
  headerTextColor: slds.text2,
  borderColor: slds.rule,
  accentColor: slds.primary,
  headerFontWeight: IS_ANTD ? 600 : 500,
  chromeBackgroundColor: slds.tableHead,
  oddRowBackgroundColor: slds.card,
  rowHoverColor: slds.tableHead,
  selectedRowBackgroundColor: slds.active,
  subtleTextColor: slds.muted,
  cellHorizontalPaddingScale: 0.9,
});
