/* §83 CASD placement: which stage of the SCM Planning BOM keeps the CASD of
 * each planning group. One group can keep it on RW, another on RDL, and a
 * group can keep it on several stages at once. A button that opens the
 * editor; the Balance Check sheet, the hierarchy page and the Planning BOM
 * Explorer all use it. The setting is not scenario data: saving replans
 * nothing, it only decides where CASD is typed, shown and checked.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, App as AntApp, Button, Modal, Select, Spin, Switch, Table, Tooltip } from "antd";
import type { ColumnsType } from "antd/es/table";
import { PushpinOutlined } from "@ant-design/icons";
import { api, errorText, type CasdPlacementBy, type CasdPlacementGroup, type CasdPlacementOut } from "../../api";
import { useScenario } from "../../app/scenario";
import { fmt } from "../../components";
import "./workbooks.css";

interface ButtonProps {
  sid: string;
  /** called after a save, so the page can read its rows again */
  onSaved?: () => void;
  size?: "small" | "middle";
}

export function CasdPlacementButton({ sid, onSaved, size = "small" }: ButtonProps) {
  const { t } = useTranslation("workbooks");
  const [open, setOpen] = useState(false);
  return (
    <>
      <Tooltip title={t("casdPlace.buttonTip")}>
        <Button size={size} icon={<PushpinOutlined />} onClick={() => setOpen(true)}>
          {t("casdPlace.button")}
        </Button>
      </Tooltip>
      {open ? <CasdPlacementModal sid={sid} onClose={() => setOpen(false)} onSaved={onSaved} /> : null}
    </>
  );
}

/** The red chip a CASD point is drawn with; `codes` are the stages the group placed CASD on that this node answers to. */
export function CasdTag({ codes, via }: { codes: string[] | undefined; via?: string | null }) {
  const { t } = useTranslation("workbooks");
  if (!codes?.length) return null;
  return (
    <Tooltip title={via ? t("casdPlace.tagTipVia", { codes: codes.join(", "), item: via }) : t("casdPlace.tagTip", { codes: codes.join(", ") })}>
      <span className="ds-casd-tag">CASD</span>
    </Tooltip>
  );
}

function CasdPlacementModal({ sid, onClose, onSaved }: { sid: string; onClose: () => void; onSaved?: () => void }) {
  const { t } = useTranslation("workbooks");
  const { message } = AntApp.useApp();
  const { bump } = useScenario();
  const [data, setData] = useState<CasdPlacementOut | null>(null);
  const [by, setBy] = useState<CasdPlacementBy | null>(null);
  const [def, setDef] = useState<string[]>([]);
  /** groups with a rule of their own; a group that is not here follows the default */
  const [rules, setRules] = useState<Record<string, string[]>>({});
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [dirty, setDirty] = useState(false);

  const load = useCallback(
    (preview?: CasdPlacementBy) => {
      setLoading(true);
      api
        .casdPlacement(sid, preview)
        .then((o) => {
          setData(o);
          setBy(o.by);
          setError("");
          if (preview === undefined) {
            setDef(o.default);
            setRules(Object.fromEntries(o.groups.filter((g) => g.own).map((g) => [g.id, g.points])));
            setDirty(false);
          } else {
            // another grouping has other groups: the rules start empty, the default stays
            setRules({});
            setDirty(true);
          }
        })
        .catch((e: unknown) => setError(errorText(e)))
        .finally(() => setLoading(false));
    },
    [sid],
  );
  useEffect(() => load(), [load]);

  const canEdit = !!data?.can_edit;
  const options = useMemo(
    () =>
      (data?.choices ?? []).map((c) => ({
        value: c.code,
        label: c.code,
        note: c.within.length ? t("casdPlace.within", { stage: c.within.join(", "), count: c.nodes }) : t("casdPlace.items", { count: c.nodes }),
      })),
    [data, t],
  );
  const stageSelect = (value: string[], onChange: (v: string[]) => void, disabled: boolean, label: string) => (
    <Select
      mode="multiple"
      size="small"
      allowClear
      value={value}
      onChange={onChange}
      disabled={disabled}
      options={options}
      aria-label={label}
      placeholder={t("casdPlace.none")}
      optionRender={(o) => (
        <span className="ds-casd-opt">
          <b>{o.data.value}</b>
          <span>{o.data.note}</span>
        </span>
      )}
      style={{ width: "100%" }}
    />
  );

  const setOwn = (id: string, on: boolean) => {
    setRules((r) => {
      const next = { ...r };
      if (on) next[id] = [...def];
      else delete next[id];
      return next;
    });
    setDirty(true);
  };

  const columns: ColumnsType<CasdPlacementGroup> = [
    { key: "group", title: t(`casdPlace.by.${by ?? "family"}`), width: 190, render: (_v, g) => (g.id ? g.label : <span className="muted">{t("casdPlace.noGroup")}</span>) },
    { key: "items", title: t("casdPlace.cols.items"), width: 70, align: "right", render: (_v, g) => fmt(g.items) },
    {
      key: "own",
      title: t("casdPlace.cols.own"),
      width: 96,
      render: (_v, g) => <Switch size="small" checked={g.id in rules} disabled={!canEdit} onChange={(on) => setOwn(g.id, on)} aria-label={t("casdPlace.cols.own")} />,
    },
    {
      key: "points",
      title: t("casdPlace.cols.stages"),
      render: (_v, g) =>
        g.id in rules
          ? stageSelect(rules[g.id], (v) => { setRules((r) => ({ ...r, [g.id]: v })); setDirty(true); }, !canEdit, t("casdPlace.cols.stages"))
          : stageSelect(def, () => undefined, true, t("casdPlace.cols.stages")),
    },
    {
      key: "matched",
      title: t("casdPlace.cols.matched"),
      width: 104,
      align: "right",
      render: (_v, g) => (dirty ? <Tooltip title={t("casdPlace.matchedStale")}><span className="muted">…</span></Tooltip> : fmt(g.matched)),
    },
  ];

  const save = () => {
    setSaving(true);
    api
      .casdPlacementSave(sid, { by, default: def, rules })
      .then((o) => {
        void message.success(t("casdPlace.saved", { count: o.points }));
        bump(); // every open view reads its rows again: the marks moved
        onSaved?.();
        onClose();
      })
      .catch((e: unknown) => void message.error(errorText(e)))
      .finally(() => setSaving(false));
  };

  return (
    <Modal
      open
      width={860}
      title={t("casdPlace.title")}
      onCancel={onClose}
      footer={
        <>
          <Button onClick={onClose}>{t("casdPlace.close")}</Button>
          {canEdit ? (
            <Button type="primary" onClick={save} loading={saving} disabled={!dirty || loading}>
              {t("casdPlace.save")}
            </Button>
          ) : null}
        </>
      }
    >
      <p className="ds-casd-intro">{t("casdPlace.intro")}</p>
      {error ? <Alert type="error" showIcon message={error} style={{ marginBottom: 12 }} /> : null}
      {!data ? (
        loading ? <div style={{ padding: 32, textAlign: "center" }}><Spin /></div> : null
      ) : (
        <Spin spinning={loading}>
          {!canEdit ? <Alert type="info" showIcon message={t("casdPlace.readonly")} style={{ marginBottom: 12 }} /> : null}
          {!data.choices.length ? <Alert type="warning" showIcon message={t("casdPlace.noStages")} style={{ marginBottom: 12 }} /> : null}
          <div className="ds-casd-form">
            <label>
              <span>{t("casdPlace.groupBy")}</span>
              <Select
                size="small"
                value={by ?? data.by}
                disabled={!canEdit}
                options={data.by_options.map((b) => ({ value: b, label: t(`casdPlace.by.${b}`) }))}
                onChange={(v) => load(v)}
                style={{ width: 200 }}
              />
            </label>
            <label className="ds-casd-form__wide">
              <span>{t("casdPlace.default")}</span>
              {stageSelect(def, (v) => { setDef(v); setDirty(true); }, !canEdit, t("casdPlace.default"))}
            </label>
          </div>
          <Table<CasdPlacementGroup>
            size="small"
            rowKey="id"
            columns={columns}
            dataSource={data.groups}
            pagination={false}
            scroll={{ y: 340 }}
          />
          <p className="ds-casd-foot">{t("casdPlace.scope", { count: data.items, dataset: data.dataset, points: dirty ? "…" : fmt(data.points) })}</p>
        </Spin>
      )}
    </Modal>
  );
}
