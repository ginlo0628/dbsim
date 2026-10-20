/* i18n bootstrap (CONTRACTS.md §52). English is the default UI language;
 * Traditional Chinese stays available behind the user-menu switch. The choice
 * is per browser (localStorage "ds.lang") and goes to the backend as
 * Accept-Language so its messages and labels come back in the same language.
 *
 * Dictionaries are split by area so parallel work never collides:
 *   common    — shell, shared components, auth, login, scenario context
 *   pages     — home, scenarios, admin
 *   workbooks — workbooks, worksheets, dashboards
 */
import i18n from "i18next";
import { initReactI18next } from "react-i18next";
import { setAcceptLanguage } from "../api/client";
import enCommon from "./en/common";
import enPages from "./en/pages";
import enPlanning from "./en/planning";
import enWorkbooks from "./en/workbooks";
import zhCommon from "./zh/common";
import zhPages from "./zh/pages";
import zhPlanning from "./zh/planning";
import zhWorkbooks from "./zh/workbooks";

export type Lang = "en" | "zh";
export const LANG_KEY = "ds.lang";

export function readLang(): Lang {
  try {
    const v = localStorage.getItem(LANG_KEY);
    return v === "zh" ? "zh" : "en";
  } catch {
    return "en";
  }
}

void i18n.use(initReactI18next).init({
  resources: {
    en: { common: enCommon, pages: enPages, workbooks: enWorkbooks, planning: enPlanning },
    zh: { common: zhCommon, pages: zhPages, workbooks: zhWorkbooks, planning: zhPlanning },
  },
  lng: readLang(),
  fallbackLng: "en",
  defaultNS: "common",
  ns: ["common", "pages", "workbooks", "planning"],
  interpolation: { escapeValue: false },
  returnNull: false,
});

export function currentLang(): Lang {
  return i18n.language === "zh" ? "zh" : "en";
}

/** The BCP-47 tag used for Intl formatting and Accept-Language. */
export function localeTag(lang: Lang = currentLang()): string {
  return lang === "zh" ? "zh-TW" : "en-US";
}

function applyLang(lang: Lang): void {
  document.documentElement.lang = lang === "zh" ? "zh-Hant-TW" : "en";
  setAcceptLanguage(lang === "zh" ? "zh-TW" : "en");
}
applyLang(currentLang());

export function setLang(lang: Lang): void {
  try {
    localStorage.setItem(LANG_KEY, lang);
  } catch {
    /* storage blocked; the in-memory language still switches */
  }
  void i18n.changeLanguage(lang);
  applyLang(lang);
}

/** A backend label object {en, zh} (or a plain string) in the current language. */
export function pickLabel(v: unknown, lang: Lang = currentLang()): string {
  if (v === null || v === undefined) return "";
  if (typeof v === "string") return v;
  if (typeof v === "object") {
    const o = v as Record<string, unknown>;
    const pick = o[lang] ?? o.en ?? o.zh;
    return typeof pick === "string" ? pick : "";
  }
  return String(v);
}

export default i18n;
