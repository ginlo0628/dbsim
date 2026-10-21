/* Login — a centred card, nothing else on the canvas. */
import { useState } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { Alert, Button, Form, Input } from "antd";
import { LockOutlined, UserOutlined } from "@ant-design/icons";
import { useTranslation } from "react-i18next";
import { errorText } from "../api";
import { useAuth } from "../app/auth";
import { BrandMark } from "../components";

export default function Login() {
  const { user, ready, login } = useAuth();
  const { t } = useTranslation();
  const nav = useNavigate();
  const loc = useLocation();
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const from = (loc.state as { from?: string } | null)?.from || "/";

  if (ready && user) return <Navigate to={from} replace />;

  const submit = async (v: { username: string; password: string }) => {
    setBusy(true);
    setErr(null);
    try {
      await login(v.username.trim(), v.password);
      nav(from, { replace: true });
    } catch (e) {
      setErr(errorText(e, t("login.failed")));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="ds-login">
      <div className="ds-login__card">
        <h1 className="ds-login__brand">
          <BrandMark />
          {t("app.brand")}
        </h1>
        <div className="ds-login__sub">{t("app.product")}</div>
        {err ? <Alert type="error" showIcon message={err} style={{ marginBottom: 16 }} /> : null}
        <Form layout="vertical" onFinish={submit} requiredMark={false} initialValues={{ username: "", password: "" }}>
          <Form.Item name="username" label={t("login.username")} rules={[{ required: true, message: t("login.usernameRequired") }]}>
            <Input prefix={<UserOutlined />} autoComplete="username" autoFocus size="large" />
          </Form.Item>
          <Form.Item name="password" label={t("login.password")} rules={[{ required: true, message: t("login.passwordRequired") }]}>
            <Input.Password prefix={<LockOutlined />} autoComplete="current-password" size="large" />
          </Form.Item>
          <Button type="primary" htmlType="submit" block size="large" loading={busy}>
            {t("login.signIn")}
          </Button>
        </Form>
        <div className="text2" style={{ marginTop: 16, fontSize: 13, textAlign: "center" }}>
          {t("login.forgot")}
        </div>
      </div>
    </div>
  );
}
