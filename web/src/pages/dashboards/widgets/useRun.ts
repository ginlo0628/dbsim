/* Runs a table worksheet (/api/worksheet/run) — or a §77.4 SQL worksheet
 * (/api/sqlsheet/run, same answer shape) — for a dashboard tile and
 * refetches whenever the scenario, its version or the tile's refresh key
 * changes. Shared by the KPI, chart and table widgets. A caller that already
 * ran the sheet (SqlSheet) hands its result in as `preset` and nothing is
 * fetched twice. */
import { useEffect, useState } from "react";
import { api, errorText, isAbort, type Worksheet, type WsRunOut } from "../../../api";
import { sheetKind, tw } from "../../workbooks/useWorkbooks";

export interface RunState {
  out: WsRunOut | null;
  error: string | null;
  loading: boolean;
}

export function useRun(ws: Worksheet, sid: string, refreshKey: string, preset?: RunState): RunState {
  const [out, setOut] = useState<WsRunOut | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(!preset);
  const skip = !!preset;

  useEffect(() => {
    if (skip) return;
    const isSql = sheetKind(ws) === "sql";
    if (!isSql && !ws.source) {
      setOut(null);
      setError(tw("widgets.noSource"));
      setLoading(false);
      return;
    }
    const ac = new AbortController();
    setLoading(true);
    // SQL sheets read the saved definition by id (anyone may run a saved one); an unsaved one goes inline
    const run: Promise<WsRunOut | null> = isSql
      ? api.runSqlSheet(ws.id ? { id: ws.id } : { worksheet: ws }, ac.signal).then((o) => {
          if (o.layout !== "pivot") return o;
          setError(tw("widgets.sqlPivot"));
          return null;
        })
      : api.runWorksheet(sid, ws, ac.signal);
    run
      .then((o) => {
        setOut(o);
        if (o) setError(null);
      })
      .catch((e: unknown) => {
        if (isAbort(e)) return;
        setError(errorText(e));
      })
      .finally(() => {
        if (!ac.signal.aborted) setLoading(false);
      });
    return () => ac.abort();
  }, [ws, sid, refreshKey, skip]);

  return preset ?? { out, error, loading };
}

/** What a widget shows while it has nothing to draw. */
export function runMessage(s: RunState): string | null {
  if (s.error) return s.error;
  if (s.loading && !s.out) return tw("widgets.loading");
  return null;
}
