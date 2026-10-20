/* Runs a table worksheet (/api/worksheet/run) for a dashboard tile and
 * refetches whenever the scenario, its version or the tile's refresh key
 * changes. Shared by the KPI, chart and table widgets. */
import { useEffect, useState } from "react";
import { api, errorText, isAbort, type Worksheet, type WsRunOut } from "../../../api";
import { tw } from "../../workbooks/useWorkbooks";

export interface RunState {
  out: WsRunOut | null;
  error: string | null;
  loading: boolean;
}

export function useRun(ws: Worksheet, sid: string, refreshKey: string): RunState {
  const [out, setOut] = useState<WsRunOut | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    if (!ws.source) {
      setOut(null);
      setError(tw("widgets.noSource"));
      setLoading(false);
      return;
    }
    const ac = new AbortController();
    setLoading(true);
    api
      .runWorksheet(sid, ws, ac.signal)
      .then((o) => {
        setOut(o);
        setError(null);
      })
      .catch((e: unknown) => {
        if (isAbort(e)) return;
        setError(errorText(e));
      })
      .finally(() => {
        if (!ac.signal.aborted) setLoading(false);
      });
    return () => ac.abort();
  }, [ws, sid, refreshKey]);

  return { out, error, loading };
}

/** What a widget shows while it has nothing to draw. */
export function runMessage(s: RunState): string | null {
  if (s.error) return s.error;
  if (s.loading && !s.out) return tw("widgets.loading");
  return null;
}
