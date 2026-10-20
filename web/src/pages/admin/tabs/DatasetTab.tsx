/* Dataset — pick a preset and (re)load it. Since v9 a load can replay the
 * previous generation's scenarios (restore) when the preset is unchanged;
 * otherwise a new generation starts and the old scenarios are archived but
 * stay queryable. Either way the session goes back to the base scenario.
 */
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, App as AntApp, Button, Checkbox, Modal, Select } from "antd";
import { api, errorText, type LoadOut } from "../../../api";
import { BASE_SID, fmtTime, useScenario } from "../../../app/scenario";
import { Card, fmt } from "../../../components";
import { KV, Stat, fmtMs, useLoad } from "./common";

interface LoadResult extends LoadOut {
  preset: string;
  restore: boolean;
}

function LoadConfirm({
  open,
  preset,
  canRestore,
  lastPreset,
  busy,
  onCancel,
  onOk,
}: {
  open: boolean;
  preset: string;
  canRestore: boolean;
  lastPreset: string | null;
  busy: boolean;
  onCancel: () => void;
  onOk: (restore: boolean) => void;
}) {
  const { t } = useTranslation("pages");
  const [restore, setRestore] = useState(canRestore);
  useEffect(() => {
    if (open) setRestore(canRestore);
  }, [open, canRestore]);
  const willRestore = restore && canRestore;

  return (
    <Modal
      title={t("admin.dataset.confirm.title", { preset })}
      open={open}
      onCancel={onCancel}
      onOk={() => onOk(willRestore)}
      okText={willRestore ? t("admin.dataset.confirm.okRestore") : t("admin.dataset.confirm.okNew")}
      okButtonProps={{ danger: !willRestore }}
      cancelText={t("admin.dataset.confirm.cancel")}
      confirmLoading={busy}
      maskClosable={!busy}
      closable={!busy}
    >
      <div style={{ lineHeight: 1.7, marginTop: 8 }}>{t("admin.dataset.confirm.intro", { preset })}</div>
      <div className="ds-card" style={{ boxShadow: "none", padding: 12, marginTop: 12 }}>
        <Checkbox checked={willRestore} disabled={!canRestore} onChange={(e) => setRestore(e.target.checked)}>
          <b>{t("admin.dataset.confirm.restoreLabel")}</b>
        </Checkbox>
        <div style={{ marginTop: 8, paddingLeft: 24, lineHeight: 1.7 }}>
          <div>{t("admin.dataset.confirm.checked")}</div>
          <div>{t("admin.dataset.confirm.unchecked")}</div>
          {!canRestore ? (
            <div className="muted" style={{ marginTop: 6 }}>
              {lastPreset ? t("admin.dataset.confirm.cannotRestoreDiff", { last: lastPreset }) : t("admin.dataset.confirm.cannotRestoreNone")}
            </div>
          ) : null}
        </div>
      </div>
    </Modal>
  );
}

export default function DatasetTab() {
  const { t } = useTranslation("pages");
  const { state, refresh, setSid, bump } = useScenario();
  const { message } = AntApp.useApp();
  const persistence = useLoad((s) => api.adminPersistence(s));
  const synthetic = state?.presets ?? [];
  const datasets = state?.datasets ?? [];
  const datasetLabels = state?.dataset_labels ?? {};
  const datasetToday = state?.dataset_today ?? {};
  // one choice list: the synthetic presets, then the real data sets (Maestro exports)
  const presets = [...synthetic, ...datasets];
  const lastPreset = state?.preset ?? persistence.data?.last_load?.preset ?? null;
  const [preset, setPreset] = useState<string>(state?.preset ?? presets[0] ?? "medium");
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<LoadResult | null>(null);

  // /api/state may arrive after this tab mounted (deep link): pick a real preset then.
  useEffect(() => {
    if (presets.length && !presets.includes(preset)) setPreset(state?.preset ?? presets[0]);
  }, [presets, preset, state?.preset]);

  const optionLabel = (p: string) => {
    const base = datasets.includes(p) ? `${datasetLabels[p] ?? p}` : p;
    return p === state?.preset ? t("admin.dataset.load.currentOption", { preset: base }) : base;
  };
  const selectedToday = datasets.includes(preset) ? datasetToday[preset] ?? null : null;
  const todayMismatch = !!selectedToday && !!state?.today && selectedToday !== state.today;

  const canRestore = !!lastPreset && preset === lastPreset;

  const doLoad = async (restore: boolean) => {
    setBusy(true);
    try {
      const out = await api.load(preset, restore);
      setResult({ ...out, preset, restore });
      setConfirmOpen(false);
      await refresh();
      setSid(BASE_SID);
      bump();
      persistence.reload();
      const r = out.restored;
      message.success(r ? t("admin.dataset.loadedRestored", { preset, count: r.scenarios }) : t("admin.dataset.loadedNew", { preset }));
    } catch (e) {
      message.error(errorText(e, t("admin.dataset.loadFailed")));
    } finally {
      setBusy(false);
    }
  };

  const counts = Object.entries(state?.counts ?? {});
  const last = persistence.data?.last_load ?? null;

  return (
    <div>
      <div className="ds-stats">
        <Stat
          label={t("admin.dataset.stats.current")}
          value={state?.loaded ? state.preset ?? "—" : t("admin.dataset.stats.notLoaded")}
          hint={state?.loaded ? t("admin.dataset.stats.currentHint") : t("admin.dataset.stats.notLoadedHint")}
        />
        <Stat label={t("admin.dataset.stats.scenarios")} value={fmt(state?.scenarios.length ?? 0)} hint={t("admin.dataset.stats.scenariosHint")} />
        <Stat label={t("admin.dataset.stats.loadTime")} value={fmtMs(state?.load_ms)} unit="ms" hint={t("admin.dataset.stats.loadTimeHint")} />
        <Stat label={t("admin.dataset.stats.fullPlan")} value={fmtMs(state?.full_ms)} unit="ms" hint={t("admin.dataset.stats.fullPlanHint")} />
        <Stat
          label={t("admin.dataset.stats.lastGen")}
          value={last ? `#${last.id}` : "—"}
          hint={
            last
              ? t("admin.dataset.stats.lastGenFmt", { preset: last.preset, time: fmtTime(last.loaded_at) || "—", by: last.by || t("admin.common.system") })
              : persistence.err
                ? t("admin.dataset.stats.noPersistence")
                : t("admin.dataset.stats.noRecord")
          }
        />
      </div>

      <div className="ds-grid-2-1">
        <Card title={t("admin.dataset.load.title")}>
          <Alert type="warning" showIcon style={{ marginBottom: 16 }} message={t("admin.dataset.load.alertTitle")} description={t("admin.dataset.load.alertText")} />
          <div className="ds-toolbar">
            <span className="text2">{t("admin.dataset.load.dataset")}</span>
            <Select
              value={preset}
              onChange={setPreset}
              options={[
                ...synthetic.map((p) => ({ value: p, label: optionLabel(p) })),
                ...datasets.map((p) => ({ value: p, label: `${t("admin.dataset.load.groupDatasets")} · ${optionLabel(p)}` })),
              ]}
              style={{ minWidth: 280 }}
              disabled={busy || presets.length === 0}
            />
            <Button type="primary" onClick={() => setConfirmOpen(true)} loading={busy} disabled={presets.length === 0}>
              {t("admin.dataset.load.button")}
            </Button>
            {busy ? <span className="muted">{t("admin.dataset.load.loading")}</span> : null}
          </div>
          <div className="muted" style={{ marginTop: 8, fontSize: 12 }}>
            {canRestore
              ? t("admin.dataset.load.hintRestore", { preset })
              : lastPreset
                ? t("admin.dataset.load.hintNew", { preset, last: lastPreset })
                : t("admin.dataset.load.hintFirst")}
          </div>
          {todayMismatch ? (
            <Alert
              type="info"
              showIcon
              style={{ marginTop: 12 }}
              message={t("admin.dataset.load.todayMismatch", { dataToday: selectedToday, engineToday: state?.today })}
            />
          ) : null}
          {presets.length === 0 ? <div className="muted" style={{ marginTop: 12 }}>{t("admin.dataset.load.noPresets")}</div> : null}

          {result ? (
            <div style={{ marginTop: 16 }}>
              <div style={{ fontWeight: 700, marginBottom: 8 }}>{t("admin.dataset.result.title")}</div>
              <div className="ds-card" style={{ boxShadow: "none" }}>
                <KV
                  rows={[
                    [t("admin.dataset.result.dataset"), result.preset],
                    [
                      t("admin.dataset.result.restore"),
                      result.restored ? (
                        <span>
                          {t("admin.dataset.result.restoredFmt", {
                            scenarios: fmt(result.restored.scenarios),
                            events: fmt(result.restored.events),
                            ms: fmtMs(result.restored.ms),
                          })}
                        </span>
                      ) : (
                        <span className="muted">{result.restore ? t("admin.dataset.result.noneToRestore") : t("admin.dataset.result.notRestored")}</span>
                      ),
                    ],
                    [t("admin.dataset.result.nodes"), fmt(result.nodes)],
                    [t("admin.dataset.result.loadTime"), `${fmtMs(result.load_ms)} ms`],
                    [t("admin.dataset.result.fullPlan"), `${fmtMs(result.full_ms)} ms`],
                    ...Object.entries(result.counts ?? {}).map(([k, v]) => [t("admin.dataset.result.rowsOf", { table: k }), fmt(v)] as [string, string]),
                  ]}
                />
              </div>
            </div>
          ) : null}
        </Card>

        <Card title={t("admin.dataset.rowCounts")} count={counts.length} flush>
          <KV rows={counts.map(([k, v]) => [k, fmt(v)])} />
        </Card>
      </div>

      <LoadConfirm
        open={confirmOpen}
        preset={preset}
        canRestore={canRestore}
        lastPreset={lastPreset}
        busy={busy}
        onCancel={() => {
          if (!busy) setConfirmOpen(false);
        }}
        onOk={doLoad}
      />
    </div>
  );
}
