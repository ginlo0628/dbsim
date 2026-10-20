/* Users — list, create, reset password, delete. The backend refuses to
 * delete yourself or the last admin; its message is shown as-is.
 */
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { App as AntApp, Button, Form, Input, Modal, Popconfirm, Select, Tooltip } from "antd";
import { PlusOutlined, ReloadOutlined } from "@ant-design/icons";
import { api, errorText, type User } from "../../../api";
import { useAuth } from "../../../app/auth";
import { fmtTime } from "../../../app/scenario";
import { Card, ListView, StatusBadge } from "../../../components";
import { LoadError, Loading, useLoad } from "./common";

function CreateModal({ open, onClose, onDone }: { open: boolean; onClose: () => void; onDone: () => void }) {
  const { t } = useTranslation("pages");
  const { t: tc } = useTranslation("common");
  const [form] = Form.useForm<{ username: string; name: string; role: string; password: string }>();
  const { message } = AntApp.useApp();
  const [busy, setBusy] = useState(false);
  const roleOptions = [
    { value: "planner", label: tc("status.planner") },
    { value: "am", label: tc("status.am") },
    { value: "buod", label: tc("status.buod") },
    { value: "ppd", label: tc("status.ppd") },
    { value: "admin", label: tc("status.admin") },
  ];
  const submit = async () => {
    const v = await form.validateFields();
    setBusy(true);
    try {
      await api.createUser({ username: v.username.trim(), name: v.name.trim(), role: v.role, password: v.password });
      message.success(t("admin.users.created", { username: v.username.trim() }));
      form.resetFields();
      onClose();
      onDone();
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal
      title={t("admin.users.create.title")}
      open={open}
      onOk={submit}
      onCancel={onClose}
      okText={t("admin.users.create.ok")}
      cancelText={t("admin.common.cancel")}
      confirmLoading={busy}
      destroyOnHidden
    >
      <Form form={form} layout="vertical" requiredMark={false} initialValues={{ role: "planner" }} style={{ marginTop: 12 }}>
        <Form.Item
          name="username"
          label={t("admin.users.create.username")}
          rules={[
            { required: true, message: t("admin.users.create.usernameRequired") },
            { pattern: /^[A-Za-z0-9_.-]{2,32}$/, message: t("admin.users.create.usernamePattern") },
          ]}
        >
          <Input autoFocus autoComplete="off" />
        </Form.Item>
        <Form.Item name="name" label={t("admin.users.create.name")} rules={[{ required: true, whitespace: true, message: t("admin.users.create.nameRequired") }]}>
          <Input autoComplete="off" />
        </Form.Item>
        <Form.Item name="role" label={t("admin.users.create.role")} rules={[{ required: true }]}>
          <Select options={roleOptions} />
        </Form.Item>
        <Form.Item name="password" label={t("admin.users.create.password")} rules={[{ required: true, min: 6, message: t("admin.users.create.passwordMin") }]}>
          <Input.Password autoComplete="new-password" />
        </Form.Item>
      </Form>
    </Modal>
  );
}

function ResetModal({ user, onClose }: { user: User | null; onClose: () => void }) {
  const { t } = useTranslation("pages");
  const [form] = Form.useForm<{ new1: string; new2: string }>();
  const { message } = AntApp.useApp();
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    if (!user) return;
    const v = await form.validateFields();
    setBusy(true);
    try {
      await api.resetPassword(user.username, v.new1);
      message.success(t("admin.users.reset.done", { username: user.username }));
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
      title={user ? t("admin.users.reset.title", { name: user.name, username: user.username }) : t("admin.users.reset.titleShort")}
      open={!!user}
      onOk={submit}
      onCancel={onClose}
      okText={t("admin.users.reset.ok")}
      cancelText={t("admin.common.cancel")}
      confirmLoading={busy}
      destroyOnHidden
    >
      <Form form={form} layout="vertical" requiredMark={false} style={{ marginTop: 12 }}>
        <Form.Item name="new1" label={t("admin.users.reset.new")} rules={[{ required: true, min: 6, message: t("admin.users.create.passwordMin") }]}>
          <Input.Password autoFocus autoComplete="new-password" />
        </Form.Item>
        <Form.Item
          name="new2"
          label={t("admin.users.reset.repeat")}
          dependencies={["new1"]}
          rules={[
            { required: true, message: t("admin.users.reset.repeatRequired") },
            ({ getFieldValue }) => ({
              validator: (_, v) => (v === getFieldValue("new1") ? Promise.resolve() : Promise.reject(new Error(t("admin.users.reset.mismatch")))),
            }),
          ]}
        >
          <Input.Password autoComplete="new-password" />
        </Form.Item>
      </Form>
    </Modal>
  );
}

export default function UsersTab() {
  const { t } = useTranslation("pages");
  const { user: me } = useAuth();
  const { message } = AntApp.useApp();
  const { data, err, busy, reload } = useLoad((s) => api.users(s));
  const [createOpen, setCreateOpen] = useState(false);
  const [resetUser, setResetUser] = useState<User | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);

  const remove = async (u: User) => {
    setDeleting(u.username);
    try {
      await api.deleteUser(u.username);
      message.success(t("admin.users.deleted", { username: u.username }));
      reload();
    } catch (e) {
      message.error(errorText(e, t("admin.users.deleteFailed")));
    } finally {
      setDeleting(null);
    }
  };

  const users = data?.users ?? [];

  return (
    <div>
      {err && !data ? <LoadError err={err} onRetry={reload} /> : null}
      <Card
        title={t("admin.users.title")}
        count={users.length}
        flush
        extra={
          <span style={{ display: "inline-flex", gap: 6 }}>
            <Button size="small" icon={<ReloadOutlined />} onClick={reload} loading={busy}>
              {t("admin.common.refresh")}
            </Button>
            <Button size="small" type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>
              {t("admin.users.add")}
            </Button>
          </span>
        }
      >
        {busy && !data ? (
          <Loading />
        ) : (
          <ListView<User>
            rowKey="username"
            size="small"
            dataSource={users}
            pagination={false}
            columns={[
              {
                title: t("admin.users.cols.username"),
                dataIndex: "username",
                render: (v: string) => (
                  <span style={{ fontWeight: 600 }}>
                    {v}
                    {me?.username === v ? <span className="muted" style={{ fontWeight: 400 }}> {t("admin.users.me")}</span> : null}
                  </span>
                ),
              },
              { title: t("admin.users.cols.name"), dataIndex: "name" },
              { title: t("admin.users.cols.role"), dataIndex: "role", width: 130, render: (r: User["role"]) => <StatusBadge kind={r === "admin" ? "admin" : "planner"} /> },
              { title: t("admin.users.cols.created"), dataIndex: "created_at", width: 160, render: (v?: string) => fmtTime(v) || <span className="muted">—</span> },
              {
                title: t("admin.users.cols.actions"),
                key: "actions",
                width: 230,
                render: (_: unknown, u) => (
                  <span style={{ display: "inline-flex", gap: 6 }}>
                    <Button size="small" onClick={() => setResetUser(u)}>
                      {t("admin.users.resetButton")}
                    </Button>
                    {me?.username === u.username ? (
                      <Tooltip title={t("admin.users.cannotDeleteSelf")}>
                        <Button size="small" danger disabled>
                          {t("admin.users.deleteButton")}
                        </Button>
                      </Tooltip>
                    ) : (
                      <Popconfirm
                        title={t("admin.users.deleteConfirm.title", { username: u.username })}
                        description={t("admin.users.deleteConfirm.text")}
                        okText={t("admin.users.deleteConfirm.ok")}
                        okButtonProps={{ danger: true }}
                        cancelText={t("admin.common.cancel")}
                        onConfirm={() => remove(u)}
                      >
                        <Button size="small" danger loading={deleting === u.username}>
                          {t("admin.users.deleteButton")}
                        </Button>
                      </Popconfirm>
                    )}
                  </span>
                ),
              },
            ]}
          />
        )}
      </Card>

      <CreateModal open={createOpen} onClose={() => setCreateOpen(false)} onDone={reload} />
      <ResetModal user={resetUser} onClose={() => setResetUser(null)} />
    </div>
  );
}
