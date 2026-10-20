/* The "current scenario" — the one global piece of planning context, the way
 * RapidResponse pins a scenario to the session. Every workbook, dashboard and
 * KPI reads through it. Stored per browser in localStorage ("ds.sid"), and
 * falls back to the base when the stored one no longer exists.
 *
 * `version` is bumped after anything that changes planning results (a
 * simulation, a commit, a discard) so grids and widgets refetch without each
 * of them having to know what happened.
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { api, type Scenario, type StateOut } from "../api";
import i18n, { localeTag } from "../i18n";
import { useAuth } from "./auth";

const SID_KEY = "ds.sid";
export const BASE_SID = "s0";
/** @deprecated use baseLabel() — this constant cannot follow the language switch */
export const BASE_LABEL = "Enterprise Data";
/** What users call the base scenario, in the current language. */
export function baseLabel(): string {
  return i18n.t("scenario.base", { ns: "common" });
}

function readSid(): string {
  try {
    return localStorage.getItem(SID_KEY) || BASE_SID;
  } catch {
    return BASE_SID;
  }
}

interface ScenarioValue {
  state: StateOut | null;
  scenarios: Scenario[];
  sid: string;
  current: Scenario | null;
  isBase: boolean;
  /** the login may change this scenario (owner or admin; never the base) — mirrors the backend's owner rule */
  canEdit: boolean;
  /** owner's username when the scenario is someone else's and the login is not an admin; "" otherwise */
  lockedBy: string;
  loaded: boolean;
  version: number;
  setSid: (sid: string) => void;
  refresh: () => Promise<void>;
  bump: () => void;
  byId: (sid: string) => Scenario | undefined;
}

const Ctx = createContext<ScenarioValue | null>(null);

export function ScenarioProvider({ children }: { children: ReactNode }) {
  const { user } = useAuth();
  const [state, setState] = useState<StateOut | null>(null);
  const [sid, setSidState] = useState<string>(() => readSid());
  const [version, setVersion] = useState(0);

  const refresh = useCallback(async () => {
    if (!user) return;
    try {
      const s = await api.state();
      setState(s);
    } catch {
      /* a 401 is handled by AuthProvider; other errors leave the last state */
    }
  }, [user]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  // The stored scenario may have been discarded (or the dataset reloaded):
  // fall back to the base rather than showing an empty workspace.
  useEffect(() => {
    if (!state?.loaded) return;
    if (!state.scenarios.some((s) => s.sid === sid)) setSidState(BASE_SID);
  }, [state, sid]);

  const setSid = useCallback((next: string) => {
    setSidState(next);
    try {
      localStorage.setItem(SID_KEY, next);
    } catch {
      /* ignore */
    }
  }, []);

  const bump = useCallback(() => setVersion((v) => v + 1), []);

  const value = useMemo<ScenarioValue>(() => {
    const scenarios = state?.scenarios ?? [];
    const current = scenarios.find((s) => s.sid === sid) ?? null;
    const isBase = sid === BASE_SID;
    const mine = !!user && (user.role === "admin" || !current?.owner || current.owner === user.username);
    const lockedBy = !isBase && current && !mine ? current.owner : "";
    return {
      state,
      scenarios,
      sid,
      current,
      isBase,
      canEdit: !isBase && !!current && mine,
      lockedBy,
      loaded: !!state?.loaded,
      version,
      setSid,
      refresh,
      bump,
      byId: (id: string) => scenarios.find((s) => s.sid === id),
    };
  }, [state, sid, version, setSid, refresh, bump, user]);

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useScenario(): ScenarioValue {
  const v = useContext(Ctx);
  if (!v) throw new Error("useScenario outside ScenarioProvider");
  return v;
}

/** Display name: the base scenario is always "Enterprise Data" (translated) for users. */
export function scenarioLabel(s: Scenario | null | undefined, sid?: string): string {
  if (!s) return sid === BASE_SID ? baseLabel() : (sid ?? "");
  return s.parent === null ? baseLabel() : s.name;
}

const timeFormatters = new Map<string, Intl.DateTimeFormat>();

/** Local date-time in the UI language (e.g. "Oct 9, 2026, 14:40" / "2026/10/09 14:40"). */
export function fmtTime(iso?: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const tag = localeTag();
  let f = timeFormatters.get(tag);
  if (!f) {
    f = new Intl.DateTimeFormat(tag, { year: "numeric", month: tag === "en-US" ? "short" : "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false });
    timeFormatters.set(tag, f);
  }
  return f.format(d);
}
