/* "Simulate": the pending edits collected by the worksheets are applied to
 * the current scenario in one batch (CONTRACTS.md §36). Users see only
 * "simulation complete" and the number applied — never engine facts.
 *
 * Also exports the branch modal (a what-if always starts by branching from
 * the base), so the base-data alert in a sheet and the header share one.
 */
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { App as AntApp, Button, Form, Input, Modal, Tooltip } from "antd";
import { api, errorText, type ChangeIn } from "../../api";
import { scenarioLabel, useScenario } from "../../app/scenario";
import { StatusBadge } from "../../components";

export interface PendingChange {
  table: string;
  key: string;
  col: string;
  before: unknown;
  after: unknown;
}

export type PendingMap = Record<string, PendingChange>;

export const pendingKey = (table: string, key: string, col: string): string => `${table}|${key}|${col}`;

// Pending edits outlive the page: they are kept per workbook × scenario for
// the life of the tab, so leaving a workbook (or switching scenarios) and
// coming back restores the yellow cells. Entries of a discarded scenario are
// simply never read again.
const EMPTY: PendingMap = Object.freeze({}) as PendingMap;
const pendingStore = new Map<string, PendingMap>();

export const pendingStoreKey = (workbookId: string, sid: string): string => `${workbookId}|${sid}`;

export function readPending(workbookId: string, sid: string): PendingMap {
  return pendingStore.get(pendingStoreKey(workbookId, sid)) ?? EMPTY;
}

export function writePending(workbookId: string, sid: string, map: PendingMap): void {
  const k = pendingStoreKey(workbookId, sid);
  if (Object.keys(map).length) pendingStore.set(k, map);
  else pendingStore.delete(k);
}

interface Props {
  sid: string;
  isBase: boolean;
  /** owner of the scenario when it is someone else's (the backend would refuse the run) */
  lockedBy?: string;
  pending: PendingMap;
  /** after a run: keep only these keys (the ones the backend rejected) */
  onKeep: (keys: Set<string>) => void;
  onDiscard: () => void;
  onBranch: () => void;
}

export default function SimulateBar({ sid, isBase, lockedBy = "", pending, onKeep, onDiscard, onBranch }: Props) {
  const { t } = useTranslation("workbooks");
  const { message, notification, modal } = AntApp.useApp();
  const { bump, refresh } = useScenario();
  const [busy, setBusy] = useState(false);
  const n = Object.keys(pending).length;

  const run = async () => {
    const list = Object.values(pending);
    const changes: ChangeIn[] = list.map((p) => ({ table: p.table, key: p.key, col: p.col, value: p.after }));
    setBusy(true);
    try {
      const out = await api.simulate(sid, changes);
      const failedKeys = new Set(out.failed.map((f) => pendingKey(f.table, f.key, f.col)));
      onKeep(failedKeys);
      if (out.failed.length) {
        notification.warning({
          message: t("simulate.failedTitle", { count: out.failed.length }),
          description: (
            <ul style={{ margin: 0, paddingLeft: 18 }}>
              {out.failed.map((f, i) => (
                <li key={i}>
                  {f.table} {f.key}.{f.col}: {f.error}
                </li>
              ))}
            </ul>
          ),
          // bottom-right: a top-right notice would sit on the page-header
          // actions and block the very button the user needs next
          placement: "bottomRight",
          duration: 15,
        });
      }
      message.success(t("simulate.done", { count: out.applied }));
      bump();
      void refresh();
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  const discard = () =>
    modal.confirm({
      title: t("simulate.discardTitle", { count: n }),
      content: t("simulate.discardContent"),
      okText: t("simulate.discardOk"),
      okButtonProps: { danger: true },
      cancelText: t("simulate.cancel"),
      onOk: onDiscard,
    });

  return (
    <>
      {n > 0 ? <StatusBadge kind="pending" label={t("simulate.pending", { count: n })} /> : null}
      {isBase || lockedBy ? <Button onClick={onBranch}>{t("simulate.branch")}</Button> : null}
      <Tooltip title={isBase ? t("simulate.baseTip") : lockedBy ? t("simulate.lockedTip", { owner: lockedBy }) : n === 0 ? t("simulate.zeroTip") : undefined}>
        <Button type="primary" disabled={n === 0 || isBase || !!lockedBy} loading={busy} onClick={run}>
          {n > 0 ? t("simulate.runCount", { count: n }) : t("simulate.run")}
        </Button>
      </Tooltip>
      {n > 0 ? (
        <Button onClick={discard} disabled={busy}>
          {t("simulate.discard")}
        </Button>
      ) : null}
    </>
  );
}

// ---------------------------------------------------------------- branch

interface BranchProps {
  open: boolean;
  parentSid: string;
  onClose: () => void;
}

export function BranchModal({ open, parentSid, onClose }: BranchProps) {
  const { t } = useTranslation("workbooks");
  const { message } = AntApp.useApp();
  const { refresh, setSid, byId } = useScenario();
  const [form] = Form.useForm<{ name: string; description?: string }>();
  const [busy, setBusy] = useState(false);
  const parent = byId(parentSid);

  const submit = async () => {
    const v = await form.validateFields();
    setBusy(true);
    try {
      const s = await api.newScenario(v.name.trim(), parentSid, (v.description ?? "").trim());
      await refresh();
      setSid(s.sid);
      message.success(t("simulate.branchModal.created", { name: s.name }));
      form.resetFields();
      onClose();
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      title={t("simulate.branchModal.title")}
      open={open}
      onOk={submit}
      onCancel={onClose}
      okText={t("simulate.branchModal.ok")}
      cancelText={t("simulate.cancel")}
      confirmLoading={busy}
      destroyOnClose
    >
      <p className="text2" style={{ marginTop: 0 }}>
        {t("simulate.branchModal.intro", { parent: scenarioLabel(parent, parentSid) })}
      </p>
      <Form form={form} layout="vertical">
        <Form.Item
          name="name"
          label={t("simulate.branchModal.name")}
          rules={[{ required: true, whitespace: true, message: t("simulate.branchModal.nameRequired") }]}
        >
          <Input placeholder={t("simulate.branchModal.namePlaceholder")} autoFocus maxLength={60} />
        </Form.Item>
        <Form.Item name="description" label={t("simulate.branchModal.description")}>
          <Input.TextArea rows={2} placeholder={t("simulate.branchModal.optional")} maxLength={200} />
        </Form.Item>
      </Form>
    </Modal>
  );
}
