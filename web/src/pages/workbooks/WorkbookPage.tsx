/* A workbook: its worksheets as tabs over the current scenario. Edits made
 * in table sheets collect in one pending map (shared across sheets, kept per
 * workbook × scenario in a module store so navigation never loses them) and
 * are applied by SimulateBar's "Simulate".
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Alert, App as AntApp, Badge, Button, Form, Input, Modal, Popconfirm, Spin, Tabs, Tag, Tooltip } from "antd";
import { FullscreenExitOutlined, FullscreenOutlined, NodeIndexOutlined, PlusOutlined } from "@ant-design/icons";
import { api, errorText, type SheetLineageSummary, type Workbook, type Worksheet } from "../../api";
import { useAuth } from "../../app/auth";
import { scenarioLabel, useScenario } from "../../app/scenario";
import { Card, EmptyState, PageHeader } from "../../components";
import BalanceSheet from "./BalanceSheet";
import BomSheet from "./BomSheet";
import CrosstabSheet from "./CrosstabSheet";
import DataGridSheet from "./DataGridSheet";
import NetworkSheet from "./NetworkSheet";
import PivotSheet from "./PivotSheet";
import SheetEditor from "./SheetEditor";
import SheetLineage from "./SheetLineage";
import SqlSheet from "./SqlSheet";
import SimulateBar, { BranchModal, pendingStoreKey, readPending, writePending, type PendingChange, type PendingMap } from "./SimulateBar";
import TableSheet from "./TableSheet";
import { sheetKind, useTables, useWorkbooks } from "./useWorkbooks";
import "./workbooks.css";

export type ContainerKind = "workbook" | "dashboard";

// --------------------------------------------------------------- ownership

/** A workbook / dashboard / worksheet may be changed by its owner or an admin.
 *  An object without an owner (older seeds) is treated as everyone's. */
export function useCanManage(owner: string | undefined): boolean {
  const { user, isAdmin } = useAuth();
  return isAdmin || (!!user && (!owner || owner === user.username));
}

/** Meta-line note shown on a shared container the user does not own. */
export function SharedNote({ owner }: { owner: string | undefined }) {
  const { t } = useTranslation("workbooks");
  return <span className="muted">{t("page.sharedNote", { owner: owner || "system" })}</span>;
}

/** Copy a worksheet under the current user: a new id, no owner/timestamp. */
export function worksheetCopy(ws: Worksheet): Partial<Worksheet> {
  return { ...ws, id: undefined, owner: undefined, updated_at: undefined };
}

// --------------------------------------------------- container settings

interface SettingsProps {
  open: boolean;
  wb: Workbook;
  kind: ContainerKind;
  onClose: () => void;
  /** optional "save as": the parent knows how to duplicate its contents */
  onSaveAs?: () => Promise<void>;
}

/** Rename / describe / delete a workbook or dashboard; shared by both pages. */
export function ContainerSettingsModal({ open, wb, kind, onClose, onSaveAs }: SettingsProps) {
  const { t } = useTranslation("workbooks");
  const { message } = AntApp.useApp();
  const nav = useNavigate();
  const { saveWorkbook, deleteWorkbook } = useWorkbooks();
  const [form] = Form.useForm<{ name: string; description?: string }>();
  const [busy, setBusy] = useState(false);
  const vars = { noun: t(`nouns.${kind}`), Noun: t(`Nouns.${kind}`) };

  useEffect(() => {
    if (open) form.setFieldsValue({ name: wb.name, description: wb.description ?? "" });
  }, [open, wb, form]);

  const save = async () => {
    const v = await form.validateFields();
    setBusy(true);
    try {
      await saveWorkbook({ ...wb, name: v.name.trim(), description: (v.description ?? "").trim() });
      message.success(t("page.settings.saved", vars));
      onClose();
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    setBusy(true);
    try {
      await deleteWorkbook(wb.id);
      message.success(t("page.settings.deleted", { ...vars, name: wb.name }));
      onClose();
      nav(kind === "dashboard" ? "/dashboards" : "/workbooks");
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  const saveAs = async () => {
    if (!onSaveAs) return;
    setBusy(true);
    try {
      await onSaveAs();
      onClose();
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      title={t("page.settings.title", vars)}
      open={open}
      onCancel={onClose}
      destroyOnClose
      footer={
        <div className="ds-drawer-foot">
          <Popconfirm
            title={t("page.settings.deleteTitle", vars)}
            description={t(`page.settings.deleteDesc.${kind}`)}
            okText={t("editor.deleteOk")}
            okButtonProps={{ danger: true }}
            cancelText={t("page.settings.cancel")}
            onConfirm={remove}
          >
            <Button danger disabled={busy}>
              {t("page.settings.delete", vars)}
            </Button>
          </Popconfirm>
          {onSaveAs ? (
            <Button onClick={saveAs} disabled={busy}>
              {t("page.settings.saveAs", vars)}
            </Button>
          ) : null}
          <span className="ds-toolbar__spacer" />
          <Button onClick={onClose} disabled={busy}>
            {t("page.settings.cancel")}
          </Button>
          <Button type="primary" onClick={save} loading={busy}>
            {t("page.settings.save")}
          </Button>
        </div>
      }
    >
      <Form form={form} layout="vertical" style={{ marginTop: 12 }}>
        <Form.Item name="name" label={t("page.settings.name")} rules={[{ required: true, whitespace: true, message: t("page.settings.nameRequired") }]}>
          <Input maxLength={60} />
        </Form.Item>
        <Form.Item name="description" label={t("page.settings.description")}>
          <Input.TextArea rows={2} maxLength={200} />
        </Form.Item>
        <div className="muted">{t("page.settings.owner", { owner: wb.owner === "system" ? t("page.settings.system") : wb.owner || "—" })}</div>
      </Form>
    </Modal>
  );
}

// ------------------------------------------------------------------ page

type PendingUpdate = PendingMap | ((p: PendingMap) => PendingMap);

export default function WorkbookPage() {
  const { t } = useTranslation("workbooks");
  const { id = "" } = useParams();
  const [sp, setSp] = useSearchParams();
  const nav = useNavigate();
  const { message } = AntApp.useApp();
  const { sid, current, isBase, lockedBy, version, byId: scenarioById } = useScenario();
  const wbs = useWorkbooks();
  const tables = useTables(sid);
  const wb = wbs.byId(id);
  const canManage = useCanManage(wb?.owner);

  // Pending edits: state mirrors the module store slot for this workbook ×
  // scenario and writes through on every change. While the slot key is
  // changing (scenario switch) the store is read directly, so the grids never
  // see another scenario's edits even for a frame.
  const storeKey = pendingStoreKey(id, sid);
  const [slot, setSlot] = useState(() => ({ key: storeKey, map: readPending(id, sid) }));
  const pending = slot.key === storeKey ? slot.map : readPending(id, sid);
  useEffect(() => {
    setSlot((s) => (s.key === storeKey ? s : { key: storeKey, map: readPending(id, sid) }));
  }, [storeKey, id, sid]);
  const setPending = useCallback(
    (upd: PendingUpdate) => {
      setSlot((s) => {
        const cur = s.key === storeKey ? s.map : readPending(id, sid);
        const next = typeof upd === "function" ? upd(cur) : upd;
        writePending(id, sid, next);
        return { key: storeKey, map: next };
      });
    },
    [storeKey, id, sid],
  );

  const [editor, setEditor] = useState<{ open: boolean; ws: Worksheet | null }>({ open: false, ws: null });
  const [branchOpen, setBranchOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  // Whole-workbook fullscreen: the escape hatch for a network graph or a wide
  // table that needs more than the page gives it. Esc leaves it. (Declared
  // with the other hooks — the component returns early below when the
  // workbook is missing, and hooks must not come after that.)
  const [fullscreen, setFullscreen] = useState(false);
  // section 82: where each worksheet's data comes from (direct, or composed through layers)
  const [lineageOpen, setLineageOpen] = useState(false);
  const [lineage, setLineage] = useState<SheetLineageSummary["worksheets"]>({});
  useEffect(() => {
    if (!fullscreen) return;
    const h = (e: KeyboardEvent) => {
      if (e.key === "Escape") setFullscreen(false);
    };
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, [fullscreen]);
  const [copying, setCopying] = useState(false);

  const pendingCount = Object.keys(pending).length;

  // Switching scenarios shows that scenario's own pending edits; say where the
  // previous ones went only when the new scenario has none to show.
  const prevSid = useRef(sid);
  useEffect(() => {
    if (prevSid.current === sid) return;
    const prev = prevSid.current;
    prevSid.current = sid;
    const left = Object.keys(readPending(id, prev)).length;
    if (left && !Object.keys(readPending(id, sid)).length) {
      message.info(t("page.pendingKept", { scenario: scenarioLabel(scenarioById(prev), prev), count: left }));
    }
  }, [sid, id, message, scenarioById, t]);

  useEffect(() => {
    if (!pendingCount) return;
    const h = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", h);
    return () => window.removeEventListener("beforeunload", h);
  }, [pendingCount]);

  const onPending = useCallback(
    (key: string, change: PendingChange | null) => {
      setPending((p) => {
        if (!change) {
          if (!(key in p)) return p;
          const rest = { ...p };
          delete rest[key];
          return rest;
        }
        return { ...p, [key]: change };
      });
    },
    [setPending],
  );

  const onKeep = useCallback(
    (keys: Set<string>) => {
      setPending((p) => Object.fromEntries(Object.entries(p).filter(([k]) => keys.has(k))));
    },
    [setPending],
  );

  const sheets = useMemo(
    () => (wb?.sheets ?? []).map((wsId) => wbs.worksheetById(wsId)).filter((w): w is Worksheet => !!w),
    [wb, wbs.worksheetById],
  );
  const wanted = sp.get("sheet");
  const activeId = wanted && sheets.some((s) => s.id === wanted) ? wanted : sheets[0]?.id;
  const activeWs = sheets.find((s) => s.id === activeId) ?? null;
  const activeLin = activeId ? lineage[activeId] : undefined;
  const sheetSig = sheets.map((s) => `${s.id}:${s.updated_at ?? ""}`).join("|");
  useEffect(() => {
    if (!sheetSig) return;
    const ac = new AbortController();
    api
      .worksheetLineageSummary(ac.signal)
      .then((d) => setLineage(d.worksheets))
      .catch(() => undefined);
    return () => ac.abort();
  }, [sheetSig]);

  const setActive = useCallback(
    (k: string | null) => {
      const n = new URLSearchParams(sp);
      if (k) n.set("sheet", k);
      else n.delete("sheet");
      setSp(n, { replace: true });
    },
    [sp, setSp],
  );

  const pendingBySource = useMemo(() => {
    const m = new Map<string, number>();
    Object.values(pending).forEach((p) => m.set(p.table, (m.get(p.table) ?? 0) + 1));
    return m;
  }, [pending]);

  const metaOf = useCallback((name?: string) => tables?.tables.find((t2) => t2.name === name), [tables]);

  const onSheetSaved = async (saved: Worksheet, isNew: boolean) => {
    if (isNew && wb) await wbs.saveWorkbook({ ...wb, sheets: [...(wb.sheets ?? []), saved.id] });
    setActive(saved.id);
  };

  const onSheetDeleted = (wsId: string) => {
    if (activeId === wsId) setActive(null);
  };

  // "Save as": copies of the worksheets, then a workbook over the copies, so
  // the two workbooks never share (and never delete) each other's sheets
  const saveAs = async () => {
    if (!wb) return;
    const newSheets: string[] = [];
    for (const ws of sheets) newSheets.push((await wbs.saveWorksheet(worksheetCopy(ws))).id);
    const name = t("page.copyName", { name: wb.name });
    const nwb = await wbs.saveWorkbook({ kind: "workbook", name, description: wb.description ?? "", sheets: newSheets });
    message.success(t("page.savedAs", { name }));
    nav(`/workbooks/${nwb.id}`);
  };

  const saveAsMine = async () => {
    setCopying(true);
    try {
      await saveAs();
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setCopying(false);
    }
  };

  if (!wb) {
    if (wbs.loading || !wbs.data) {
      return (
        <div className="ds-page" style={{ textAlign: "center", paddingTop: 64 }}>
          <Spin />
        </div>
      );
    }
    return (
      <div className="ds-page">
        {wbs.error ? <Alert type="error" showIcon message={wbs.error} style={{ marginBottom: 12 }} /> : null}
        <Card>
          <EmptyState
            title={t("page.notFound.workbook.title")}
            text={t("page.notFound.workbook.text")}
            action={
              <Link to="/workbooks">
                <Button>{t("page.notFound.workbook.back")}</Button>
              </Link>
            }
          />
        </Card>
      </div>
    );
  }

  const openNewSheet = () => setEditor({ open: true, ws: null });

  return (
    <div className="ds-page ds-page--fluid ds-page--fill">
      <PageHeader
        kind="workbook"
        object={t("Nouns.workbook")}
        title={wb.name}
        meta={
          <>
            {t("page.scenario")}
            <b>{scenarioLabel(current, sid)}</b>
            {wb.description ? ` · ${wb.description}` : ""}
            {canManage ? null : <SharedNote owner={wb.owner} />}
          </>
        }
        actions={
          <>
            {canManage ? (
              <>
                <Button onClick={openNewSheet}>{t("page.newSheet")}</Button>
                <Button onClick={() => setSettingsOpen(true)}>{t("page.workbookSettings")}</Button>
              </>
            ) : (
              <Tooltip title={t("page.saveAsMineTip.workbook")}>
                <Button type="primary" onClick={saveAsMine} loading={copying}>
                  {t("page.saveAsMine")}
                </Button>
              </Tooltip>
            )}
            <SimulateBar
              sid={sid}
              isBase={isBase}
              lockedBy={lockedBy}
              pending={pending}
              onKeep={onKeep}
              onDiscard={() => setPending({})}
              onBranch={() => setBranchOpen(true)}
            />
          </>
        }
      />

      {sheets.length === 0 ? (
        <Card>
          <EmptyState
            title={t("page.emptyTitle")}
            text={canManage ? t("page.emptyTextOwner") : t("page.emptyTextShared")}
            action={
              canManage ? (
                <Button type="primary" onClick={openNewSheet}>
                  {t("page.newSheet")}
                </Button>
              ) : undefined
            }
          />
        </Card>
      ) : (
        <div className={fullscreen ? "ds-wb-fs" : undefined}>
          <Tabs
            className="ds-wb-tabs"
            activeKey={activeId}
            onChange={setActive}
            tabBarExtraContent={{
              right: (
                <span style={{ display: "inline-flex", gap: 6, alignItems: "center" }}>
                  {activeLin ? (
                    <Tag
                      color={activeLin.mode === "composed" ? "orange" : activeLin.mode === "direct" ? "green" : "purple"}
                      style={{ marginInlineEnd: 0, cursor: "pointer" }}
                      onClick={() => setLineageOpen(true)}
                    >
                      {activeLin.mode === "composed" ? t("lineage.tagComposed", { n: activeLin.depth }) : t(`lineage.mode.${activeLin.mode}`)}
                    </Tag>
                  ) : null}
                  <Tooltip title={t("lineage.buttonTip")}>
                    <Button size="small" icon={<NodeIndexOutlined />} onClick={() => setLineageOpen(true)} disabled={!activeWs}>
                      {t("lineage.button")}
                    </Button>
                  </Tooltip>
                  {canManage ? (
                    <Tooltip title={t("page.newSheet")}>
                      <Button size="small" icon={<PlusOutlined />} aria-label={t("page.newSheet")} onClick={openNewSheet} />
                    </Tooltip>
                  ) : null}
                  <Tooltip title={fullscreen ? t("page.fullscreenExit") : t("page.fullscreenEnter")}>
                    <Button
                      size="small"
                      icon={fullscreen ? <FullscreenExitOutlined /> : <FullscreenOutlined />}
                      aria-label={fullscreen ? t("page.fullscreenExitAria") : t("page.fullscreenAria")}
                      onClick={() => setFullscreen((f) => !f)}
                    />
                  </Tooltip>
                </span>
              ),
            }}
            items={sheets.map((ws) => {
              const n = ws.source ? pendingBySource.get(ws.source) ?? 0 : 0;
              return {
                key: ws.id,
                label: (
                  <span>
                    {ws.name}
                    {n ? <Badge className="ds-wb-tab__count" count={n} size="small" color="#DD7A01" title={t("page.pendingTab", { count: n })} /> : null}
                  </span>
                ),
                children: (
                  <Card fill flush>
                    {sheetKind(ws) === "pivot" ? (
                      <PivotSheet
                        ws={ws}
                        sid={sid}
                        isBase={isBase}
                        version={version}
                        onOpenSettings={canManage ? (cfg) => setEditor({ open: true, ws: { ...ws, pivot: cfg } }) : undefined}
                      />
                    ) : sheetKind(ws) === "crosstab" ? (
                      <CrosstabSheet
                        ws={ws}
                        sid={sid}
                        version={version}
                        onOpenSettings={canManage ? () => setEditor({ open: true, ws }) : undefined}
                      />
                    ) : sheetKind(ws) === "network" ? (
                      <NetworkSheet
                        ws={ws}
                        sid={sid}
                        version={version}
                        onOpenSettings={canManage ? (cfg) => setEditor({ open: true, ws: { ...ws, network: cfg } }) : undefined}
                      />
                    ) : sheetKind(ws) === "bom" ? (
                      <BomSheet
                        ws={ws}
                        sid={sid}
                        version={version}
                        onOpenSettings={canManage ? (cfg) => setEditor({ open: true, ws: { ...ws, bom: cfg } }) : undefined}
                      />
                    ) : sheetKind(ws) === "datagrid" ? (
                      <DataGridSheet ws={ws} onOpenSettings={canManage ? () => setEditor({ open: true, ws }) : undefined} />
                    ) : sheetKind(ws) === "sql" ? (
                      <SqlSheet ws={ws} version={version} onOpenSettings={canManage ? () => setEditor({ open: true, ws }) : undefined} />
                    ) : sheetKind(ws) === "balance" ? (
                      <BalanceSheet
                        ws={ws}
                        sid={sid}
                        version={version}
                        isBase={isBase}
                        lockedBy={lockedBy}
                        onBranch={() => setBranchOpen(true)}
                        onOpenSettings={canManage ? (cfg) => setEditor({ open: true, ws: { ...ws, balance: cfg } }) : undefined}
                      />
                    ) : (
                      <TableSheet
                        ws={ws}
                        sid={sid}
                        isBase={isBase}
                        lockedBy={lockedBy}
                        version={version}
                        meta={metaOf(ws.source)}
                        pending={pending}
                        onPending={onPending}
                        onOpenSettings={canManage ? () => setEditor({ open: true, ws }) : undefined}
                        onBranch={() => setBranchOpen(true)}
                      />
                    )}
                  </Card>
                ),
              };
            })}
          />
        </div>
      )}

      <SheetEditor
        open={editor.open}
        ws={editor.ws}
        tables={tables}
        onClose={() => setEditor((e) => ({ ...e, open: false }))}
        onSaved={onSheetSaved}
        onDeleted={onSheetDeleted}
      />
      <SheetLineage open={lineageOpen} ws={activeWs} onClose={() => setLineageOpen(false)} />
      <BranchModal open={branchOpen} parentSid={sid} onClose={() => setBranchOpen(false)} />
      <ContainerSettingsModal open={settingsOpen} wb={wb} kind="workbook" onClose={() => setSettingsOpen(false)} onSaveAs={saveAs} />
    </div>
  );
}
