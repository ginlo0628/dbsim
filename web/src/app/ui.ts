/* Interface style. "antd" is the stock Ant Design look (blue primary, side menu,
 * default component styling); "ledger" is the earlier achromatic style
 * (docs/UI-STYLE.md). The choice is read once at load, because the tokens feed
 * Ant Design, AG-Grid and the CSS variables together; changing it reloads the page.
 * `?ui=antd` or `?ui=ledger` in the address sets it too.
 */
export type UiStyle = "antd" | "ledger";

const KEY = "dbsim.ui";

function read(): UiStyle {
  try {
    const q = new URLSearchParams(window.location.search).get("ui");
    if (q === "antd" || q === "ledger") {
      window.localStorage.setItem(KEY, q);
      return q;
    }
    const s = window.localStorage.getItem(KEY);
    if (s === "antd" || s === "ledger") return s;
  } catch {
    /* private window: fall through to the default */
  }
  return "antd";
}

export const UI: UiStyle = read();
export const IS_ANTD = UI === "antd";
document.documentElement.setAttribute("data-ui", UI);

export function setUi(next: UiStyle): void {
  try {
    window.localStorage.setItem(KEY, next);
  } catch {
    /* nothing to remember it in */
  }
  const url = new URL(window.location.href);
  url.searchParams.set("ui", next);
  window.location.replace(url.toString());
}
