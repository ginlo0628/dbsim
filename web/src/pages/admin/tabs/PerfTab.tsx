/* Performance — runs POST /api/benchmark (BenchIn: preset, mutations) on a
 * throwaway copy of a dataset and explains each number in one line.
 */
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, App as AntApp, Button, InputNumber, Select, Spin } from "antd";
import { PlayCircleOutlined } from "@ant-design/icons";
import { api, errorText } from "../../../api";
import { useScenario } from "../../../app/scenario";
import { Card, ListView, fmt } from "../../../components";
import { localeTag } from "../../../i18n";
import { KV, Stat, fmtMs } from "./common";

interface IncrRow {
  mutation: string;
  dirty: number;
  recomputed: number;
  ms: number;
}

interface MemRow {
  n: number;
  mb: number;
  base_mb: number;
}

interface Bench {
  preset: string;
  counts: Record<string, number>;
  load_ms: number;
  full_ms: number;
  nodes: number;
  incr: IncrRow[];
  avg_incr_ms: number;
  speedup: number | null;
  scenarios_mem: MemRow[];
  base_mem_mb: number;
}

export default function PerfTab() {
  const { t } = useTranslation("pages");
  const { state } = useScenario();
  const { message } = AntApp.useApp();
  const presets = state?.presets ?? ["small", "medium", "large"];
  const [preset, setPreset] = useState<string>(state?.preset ?? presets[0] ?? "medium");
  const [mutations, setMutations] = useState<number>(12);
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState<Bench | null>(null);
  const [startedAt, setStartedAt] = useState<number | null>(null);

  useEffect(() => {
    if (presets.length && !presets.includes(preset)) setPreset(state?.preset ?? presets[0]);
  }, [presets, preset, state?.preset]);

  const run = async () => {
    setBusy(true);
    setStartedAt(Date.now());
    try {
      const out = (await api.benchmark({ preset, mutations })) as unknown as Bench;
      setRes(out);
      message.success(t("admin.perf.done"));
    } catch (e) {
      message.error(errorText(e, t("admin.perf.failed")));
    } finally {
      setBusy(false);
    }
  };

  const timeFmt = new Intl.DateTimeFormat(localeTag(), { timeStyle: "medium" });

  return (
    <div>
      <Card title={t("admin.perf.title")} className="ds-admin-section">
        <Alert type="info" showIcon style={{ marginBottom: 16 }} message={t("admin.perf.alertTitle")} description={t("admin.perf.alertText")} />
        <div className="ds-toolbar">
          <span className="text2">{t("admin.perf.dataset")}</span>
          <Select value={preset} onChange={setPreset} options={presets.map((p) => ({ value: p, label: p }))} style={{ minWidth: 160 }} disabled={busy} />
          <span className="text2">{t("admin.perf.mutations")}</span>
          <InputNumber min={1} max={60} value={mutations} onChange={(v) => setMutations(typeof v === "number" ? v : 12)} disabled={busy} style={{ width: 90 }} />
          <Button type="primary" icon={<PlayCircleOutlined />} onClick={run} loading={busy}>
            {t("admin.perf.run")}
          </Button>
          {busy ? (
            <span className="muted">
              <Spin size="small" style={{ marginRight: 6 }} />
              {t("admin.perf.running")}
            </span>
          ) : null}
        </div>
      </Card>

      {res ? (
        <>
          <div className="ds-stats">
            <Stat label={t("admin.perf.stats.dataset")} value={res.preset} hint={startedAt ? t("admin.perf.stats.ranAt", { time: timeFmt.format(new Date(startedAt)) }) : undefined} />
            <Stat label={t("admin.perf.stats.nodes")} value={fmt(res.nodes)} hint={t("admin.perf.stats.nodesHint")} />
            <Stat label={t("admin.perf.stats.load")} value={fmtMs(res.load_ms)} unit="ms" hint={t("admin.perf.stats.loadHint")} />
            <Stat label={t("admin.perf.stats.fullPlan")} value={fmtMs(res.full_ms)} unit="ms" hint={t("admin.perf.stats.fullPlanHint")} />
            <Stat label={t("admin.perf.stats.avgIncr")} value={fmtMs(res.avg_incr_ms)} unit="ms" hint={t("admin.perf.stats.avgIncrHint")} />
            <Stat label={t("admin.perf.stats.speedup")} value={res.speedup === null ? "–" : `${fmt(res.speedup)}×`} hint={t("admin.perf.stats.speedupHint")} />
            <Stat label={t("admin.perf.stats.baseMem")} value={fmt(res.base_mem_mb)} unit="MB" hint={t("admin.perf.stats.baseMemHint")} />
          </div>

          <div className="ds-grid-2-1">
            <Card title={t("admin.perf.incr.title")} count={res.incr.length} flush>
              <div className="muted" style={{ padding: "8px 16px 0", fontSize: 12 }}>
                {t("admin.perf.incr.note")}
              </div>
              <ListView<IncrRow>
                rowKey={(r, i) => `${i ?? 0}-${r.mutation}`}
                size="small"
                dataSource={res.incr}
                pagination={false}
                columns={[
                  { title: "#", key: "i", width: 50, render: (_: unknown, __: IncrRow, i: number) => i + 1 },
                  { title: t("admin.perf.incr.cols.mutation"), dataIndex: "mutation", render: (v: string) => <code style={{ fontSize: 12 }}>{v}</code> },
                  { title: t("admin.perf.incr.cols.recomputed"), dataIndex: "recomputed", width: 130, align: "right", className: "num", render: (v: number) => fmt(v) },
                  { title: t("admin.perf.incr.cols.ms"), dataIndex: "ms", width: 100, align: "right", className: "num", render: (v: number) => fmtMs(v) },
                ]}
              />
            </Card>

            <div className="ds-stack">
              <Card title={t("admin.perf.mem.title")} flush>
                <div className="muted" style={{ padding: "8px 16px 0", fontSize: 12 }}>
                  {t("admin.perf.mem.note")}
                </div>
                <ListView<MemRow>
                  rowKey="n"
                  size="small"
                  dataSource={res.scenarios_mem}
                  pagination={false}
                  columns={[
                    { title: t("admin.perf.mem.cols.n"), dataIndex: "n", width: 90, align: "right", className: "num" },
                    { title: t("admin.perf.mem.cols.mb"), dataIndex: "mb", align: "right", className: "num", render: (v: number) => fmt(Math.round(v * 1000) / 1000) },
                    { title: t("admin.perf.mem.cols.baseMb"), dataIndex: "base_mb", align: "right", className: "num", render: (v: number) => fmt(v) },
                  ]}
                />
              </Card>
              <Card title={t("admin.perf.countsTitle")} flush>
                <KV rows={Object.entries(res.counts ?? {}).map(([k, v]) => [k, fmt(v)])} />
              </Card>
            </div>
          </div>
        </>
      ) : null}
    </div>
  );
}
