/* Global header: brand, global search, the scenario switcher, notifications,
 * help and the user menu (password, language, admin, sign out). Engine facts
 * never appear here.
 */
import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { App as AntApp, Dropdown, Form, Input, Modal, Popover, Select, type MenuProps } from "antd";
import { BellOutlined, BgColorsOutlined, GlobalOutlined, LockOutlined, LogoutOutlined, QuestionCircleOutlined, SearchOutlined, SettingOutlined } from "@ant-design/icons";
import { useTranslation } from "react-i18next";
import { api, errorText } from "../api";
import { initials, useAuth } from "../app/auth";
import { scenarioLabel, useScenario } from "../app/scenario";
import { IS_ANTD, UI, setUi } from "../app/ui";
import { BrandMark, StatusBadge } from "../components";
import { currentLang, setLang } from "../i18n";

function ScenarioSwitcher() {
  const { scenarios, sid, setSid, loaded } = useScenario();
  const { t } = useTranslation();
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
  return (
    <div className="ds-scenario-chip" title={t("header.scenarioTip")}>
      <span className="ds-scenario-chip__label">{t("header.scenario")}</span>
      <Select
        size="small"
        variant="borderless"
        value={loaded ? sid : undefined}
        placeholder={loaded ? t("scenario.base") : t("header.notLoaded")}
        options={options}
        onChange={setSid}
        showSearch
        optionFilterProp="search"
        popupMatchSelectWidth={320}
        disabled={!loaded}
      />
    </div>
  );
}

function PasswordModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [form] = Form.useForm<{ old: string; new1: string; new2: string }>();
  const { message } = AntApp.useApp();
  const { t } = useTranslation();
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    const v = await form.validateFields();
    setBusy(true);
    try {
      await api.changeMyPassword(v.old, v.new1);
      message.success(t("password.updated"));
      form.resetFields();
      onClose();
    } catch (e) {
      message.error(errorText(e, t("errors.generic")));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal
      title={t("password.title")}
      open={open}
      onOk={submit}
      onCancel={onClose}
      okText={t("password.ok")}
      cancelText={t("password.cancel")}
      confirmLoading={busy}
      destroyOnHidden
    >
      <Form form={form} layout="vertical" style={{ marginTop: 12 }}>
        <Form.Item name="old" label={t("password.current")} rules={[{ required: true, message: t("password.required") }]}>
          <Input.Password autoComplete="current-password" />
        </Form.Item>
        <Form.Item name="new1" label={t("password.new")} rules={[{ required: true, min: 6, message: t("password.min") }]}>
          <Input.Password autoComplete="new-password" />
        </Form.Item>
        <Form.Item
          name="new2"
          label={t("password.repeat")}
          dependencies={["new1"]}
          rules={[
            { required: true, message: t("password.required") },
            ({ getFieldValue }) => ({
              validator: (_, v) => (v === getFieldValue("new1") ? Promise.resolve() : Promise.reject(new Error(t("password.mismatch")))),
            }),
          ]}
        >
          <Input.Password autoComplete="new-password" />
        </Form.Item>
      </Form>
    </Modal>
  );
}

export function GlobalHeader() {
  const { user, isAdmin, logout } = useAuth();
  const { t } = useTranslation();
  const nav = useNavigate();
  const [q, setQ] = useState("");
  const [pwOpen, setPwOpen] = useState(false);
  const lang = currentLang();

  const menu: MenuProps["items"] = [
    {
      key: "who",
      disabled: true,
      label: (
        <div style={{ lineHeight: 1.3, padding: "2px 0" }}>
          <div style={{ fontWeight: 600, color: "var(--ds-text)" }}>{user?.name || user?.username}</div>
          <div style={{ marginTop: 4 }}>
            <StatusBadge kind={isAdmin ? "admin" : "planner"} />
          </div>
        </div>
      ),
    },
    { type: "divider" },
    { key: "pw", icon: <LockOutlined />, label: t("header.changePassword"), onClick: () => setPwOpen(true) },
    {
      key: "lang",
      icon: <GlobalOutlined />,
      label: t("header.language"),
      children: [
        { key: "lang-en", label: <span style={{ fontWeight: lang === "en" ? 600 : 400 }}>English</span>, onClick: () => setLang("en") },
        { key: "lang-zh", label: <span style={{ fontWeight: lang === "zh" ? 600 : 400 }}>繁體中文</span>, onClick: () => setLang("zh") },
      ],
    },
    {
      key: "ui",
      icon: <BgColorsOutlined />,
      label: t("header.uiStyle"),
      children: [
        { key: "ui-antd", label: <span style={{ fontWeight: UI === "antd" ? 600 : 400 }}>{t("header.uiAntd")}</span>, onClick: () => setUi("antd") },
        { key: "ui-ledger", label: <span style={{ fontWeight: UI === "ledger" ? 600 : 400 }}>{t("header.uiLedger")}</span>, onClick: () => setUi("ledger") },
      ],
    },
    ...(isAdmin ? [{ key: "admin", icon: <SettingOutlined />, label: t("header.admin"), onClick: () => nav("/admin") }] : []),
    { type: "divider" },
    { key: "out", icon: <LogoutOutlined />, label: t("header.logout"), onClick: () => void logout().then(() => nav("/login")) },
  ];

  return (
    <header className="ds-header">
      {IS_ANTD ? null : (
        <Link to="/" className="ds-brand">
          <BrandMark />
          {t("app.brand")}
          <span className="ds-brand__sub">{t("app.product")}</span>
        </Link>
      )}
      <div className="ds-header__search">
        <Input
          allowClear
          prefix={<SearchOutlined style={{ color: "var(--ds-muted)" }} />}
          placeholder={t("header.searchPlaceholder")}
          value={q}
          onChange={(e) => setQ(e.target.value)}
          onPressEnter={() => {
            const s = q.trim();
            if (s) nav(`/workbooks?q=${encodeURIComponent(s)}`);
          }}
        />
      </div>
      <div className="ds-header__right">
        <ScenarioSwitcher />
        <Popover placement="bottomRight" title={t("header.notifications")} content={<div className="muted" style={{ width: 260 }}>{t("header.noNotifications")}</div>}>
          <button type="button" className="ds-header__icon" aria-label={t("header.notifications")}><BellOutlined /></button>
        </Popover>
        <Popover
          placement="bottomRight"
          title={t("header.howTo")}
          content={<div style={{ width: 300, lineHeight: 1.6, whiteSpace: "pre-line" }}>{t("header.howToSteps")}</div>}
        >
          <button type="button" className="ds-header__icon" aria-label={t("header.help")}><QuestionCircleOutlined /></button>
        </Popover>
        <Dropdown menu={{ items: menu }} trigger={["click"]} placement="bottomRight">
          <span className="ds-avatar" role="button" aria-label={t("header.userMenu")}>{initials(user)}</span>
        </Dropdown>
      </div>
      <PasswordModal open={pwOpen} onClose={() => setPwOpen(false)} />
    </header>
  );
}
