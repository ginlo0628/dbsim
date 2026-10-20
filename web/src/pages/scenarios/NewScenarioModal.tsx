/* "Branch" — create a scenario under a parent. Used from Home, the scenario
 * list and the record page. On success the new scenario becomes the current
 * one and we land on its record, the way RapidResponse opens a fresh scenario.
 */
import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { App as AntApp, Form, Input, Modal, Select } from "antd";
import { api, errorText } from "../../api";
import { scenarioLabel, useScenario } from "../../app/scenario";

interface Props {
  open: boolean;
  onClose: () => void;
  /** parent to preselect; defaults to the current scenario */
  parent?: string;
}

interface FormValues {
  name: string;
  parent: string;
  description?: string;
}

export default function NewScenarioModal({ open, onClose, parent }: Props) {
  const { t } = useTranslation("pages");
  const { scenarios, sid, setSid, refresh } = useScenario();
  const { message } = AntApp.useApp();
  const nav = useNavigate();
  const [form] = Form.useForm<FormValues>();
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (open) form.setFieldsValue({ name: "", parent: parent ?? sid, description: "" });
  }, [open, parent, sid, form]);

  const options = scenarios.map((s) => ({
    value: s.sid,
    label: (
      <span>
        {scenarioLabel(s)}
        {s.parent !== null ? <span className="muted"> · {s.owner}</span> : null}
      </span>
    ),
    search: `${scenarioLabel(s)} ${s.owner} ${s.sid}`.toLowerCase(),
  }));

  const submit = async () => {
    const v = await form.validateFields();
    setBusy(true);
    try {
      const created = await api.newScenario(v.name.trim(), v.parent, (v.description ?? "").trim());
      await refresh();
      setSid(created.sid);
      message.success(t("newScenario.created"));
      onClose();
      nav(`/scenarios/${encodeURIComponent(created.sid)}`);
    } catch (e) {
      message.error(errorText(e, t("newScenario.createFailed")));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      title={t("newScenario.title")}
      open={open}
      onOk={submit}
      onCancel={onClose}
      okText={t("newScenario.ok")}
      cancelText={t("newScenario.cancel")}
      confirmLoading={busy}
      destroyOnHidden
    >
      <div className="muted" style={{ marginBottom: 12 }}>
        {t("newScenario.intro")}
      </div>
      <Form form={form} layout="vertical" requiredMark={false} initialValues={{ parent: parent ?? sid }}>
        <Form.Item name="name" label={t("newScenario.name")} rules={[{ required: true, whitespace: true, message: t("newScenario.nameRequired") }]}>
          <Input autoFocus maxLength={60} placeholder={t("newScenario.namePlaceholder")} onPressEnter={submit} />
        </Form.Item>
        <Form.Item name="parent" label={t("newScenario.parent")} rules={[{ required: true, message: t("newScenario.parentRequired") }]}>
          <Select options={options} showSearch optionFilterProp="search" />
        </Form.Item>
        <Form.Item name="description" label={t("newScenario.description")}>
          <Input.TextArea rows={3} maxLength={500} placeholder={t("newScenario.descriptionPlaceholder")} />
        </Form.Item>
      </Form>
    </Modal>
  );
}
