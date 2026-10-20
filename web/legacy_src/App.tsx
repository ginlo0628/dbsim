/* Workspace shell: top bar (brand · scenario strip · dataset readout · theme),
 * the Prompts strip, the tabbed work area and the what-if drawer. All state
 * that more than one component needs lives here. */
import { useCallback, useEffect, useState } from "react";
import { App as AntApp, Button, Form, Input, Modal, Select, Tooltip } from "antd";
import { api, ApiError, type ChangeOut, type PivotRow, type StateOut } from "./api";
import type { Mode } from "./theme";
import { ScenarioBar } from "./components/ScenarioBar";
import { DEFAULT_PROMPTS, PromptsBar, type Prompts } from "./components/PromptsBar";
import { PlanningGrid } from "./components/PlanningGrid";
import { WhatIfPanel } from "./components/WhatIfPanel";
import { Workspace } from "./components/Tabs";

const nf = new Intl.NumberFormat("zh-TW");

function errText(e: unknown): string {
  if (e instanceof ApiError) return `${e.message}（HTTP ${e.status}）`;
  return e instanceof Error ? e.message : String(e);
}

interface BranchForm {
  name: string;
  owner: string;
}

export default function App({ mode, setMode }: { mode: Mode; setMode: (m: Mode) => void }) {
  const { message, modal } = AntApp.useApp();

  const [state, setState] = useState<StateOut | null>(null);
  const [stateErr, setStateErr] = useState<string | null>(null);
  const [sid, setSid] = useState("s0");
  const [compare, setCompare] = useState(false);
  const [prompts, setPrompts] = useState<Prompts>(DEFAULT_PROMPTS);
  const [sites, setSites] = useState<string[]>([]);
  const [selected, setSelected] = useState<PivotRow | null>(null);
  const [panelOpen, setPanelOpen] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);
  const [busy, setBusy] = useState(false);
  const [branchOpen, setBranchOpen] = useState(false);
  const [branchForm] = Form.useForm<BranchForm>();

  const refreshState = useCallback(async (): Promise<StateOut | null> => {
    try {
      const s = await api.state();
      setState(s);
      setStateErr(null);
      return s;
    } catch (e) {
      setStateErr(errText(e));
      return null;
    }
  }, []);

  useEffect(() => {
    void refreshState();
  }, [refreshState]);

  // Distinct sites for the Site prompt, from the Site master (§24).
  useEffect(() => {
    if (!state?.loaded) {
      setSites([]);
      return;
    }
    const ac = new AbortController();
    api
      .table("Site", { limit: 500 }, ac.signal)
      .then((t) => {
        const i = Math.max(0, t.columns.indexOf("Value"));
        setSites(Array.from(new Set(t.rows.map((r) => String(r[i])))).sort());
      })
      .catch(() => setSites([]));
    return () => ac.abort();
  }, [state?.loaded, state?.preset]);

  // The selected scenario was discarded (here or elsewhere): fall back to base.
  useEffect(() => {
    if (state?.loaded && !state.scenarios.some((s) => s.sid === sid)) {
      setSid("s0");
      setCompare(false);
    }
  }, [state, sid]);

  const bump = useCallback(() => setReloadKey((k) => k + 1), []);
  const onPrompts = useCallback((patch: Partial<Prompts>) => setPrompts((p) => ({ ...p, ...patch })), []);
  const onRowSelected = useCallback((row: PivotRow | null) => {
    setSelected(row);
    if (row) setPanelOpen(true);
  }, []);
  const onApplied = useCallback(
    (_r: ChangeOut) => {
      bump();
      void refreshState();
    },
    [bump, refreshState],
  );

  const current = state?.scenarios.find((s) => s.sid === sid);
  const base = state?.scenarios.find((s) => s.sid === "s0");
  const nodeCount = base?.last_recompute?.total_nodes ?? state?.counts?.Part ?? null;
  const last = current?.last_recompute;
  const lastMs = last && typeof last.ms === "number" ? last.ms : null;

  // ------------------------------------------------------------ actions

  const doBranch = async (v: BranchForm) => {
    setBusy(true);
    try {
      const sc = await api.newScenario(v.name.trim() || "新情境", sid, (v.owner ?? "").trim());
      message.success(`已開分支 ${sc.sid}「${sc.name}」，母情境 ${sid}`);
      setBranchOpen(false);
      branchForm.resetFields();
      await refreshState();
      setSid(sc.sid);
    } catch (e) {
      message.error(errText(e));
    } finally {
      setBusy(false);
    }
  };

  const doCommit = () => {
    modal.confirm({
      title: `提交 ${sid}「${current?.name ?? ""}」到母情境 ${current?.parent ?? "s0"}？`,
      content: `${nf.format(current?.delta_cells ?? 0)} 格改動會寫入母情境，並以 parent-wins 傳遞給母情境底下所有子孫情境重算。`,
      okText: "提交",
      cancelText: "取消",
      onOk: async () => {
        try {
          const r = await api.commit(sid);
          message.success(`已提交 ${nf.format(r.cells)} 格 · 傳遞 ${r.propagated?.length ?? 0} 個情境重算`);
          await refreshState();
          bump();
        } catch (e) {
          message.error(errText(e));
        }
      },
    });
  };

  const doDiscard = () => {
    modal.confirm({
      title: `丟棄 ${sid}「${current?.name ?? ""}」？`,
      content: "本情境與其所有子情境的改動都會消失，無法復原。",
      okText: "丟棄",
      okButtonProps: { danger: true },
      cancelText: "取消",
      onOk: async () => {
        try {
          await api.deleteScenario(sid);
          message.success(`已丟棄 ${sid}`);
          setSid("s0");
          setCompare(false);
          setPanelOpen(false);
          await refreshState();
          bump();
        } catch (e) {
          message.error(errText(e));
        }
      },
    });
  };

  const doLoad = async (preset: string) => {
    setBusy(true);
    try {
      const r = await api.load(preset);
      message.success(`已載入 ${preset}：${nf.format(r.nodes)} 節點 · 全量 ${r.full_ms.toFixed(0)} ms`);
      setSid("s0");
      setCompare(false);
      await refreshState();
      bump();
    } catch (e) {
      message.error(errText(e));
    } finally {
      setBusy(false);
    }
  };

  const loaded = !!state?.loaded;
  const compareOn = compare && sid !== "s0";

  // ------------------------------------------------------------- render

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="name">DeltaSim</span>
          <span className="sub">規劃工作區</span>
        </div>
        <span className="sep" />
        <ScenarioBar
          scenarios={state?.scenarios ?? []}
          sid={sid}
          onSelect={(s) => {
            setSid(s);
            setPanelOpen(false);
          }}
          compare={compareOn}
          onCompare={setCompare}
          onBranch={() => setBranchOpen(true)}
          onCommit={doCommit}
          onDiscard={doDiscard}
          busy={busy}
          disabled={!loaded}
        />
        <div className="readout">
          {stateErr ? (
            <span className="warnlbl">後端無回應：{stateErr}</span>
          ) : !state ? (
            <span>連線中…</span>
          ) : !state.loaded ? (
            <>
              <span className="warnlbl">尚未載入資料集</span>
              <Select
                size="small"
                placeholder="載入 preset"
                options={state.presets.map((p) => ({ value: p, label: p }))}
                onChange={(p) => void doLoad(p)}
                loading={busy}
                disabled={busy}
                style={{ width: 130 }}
              />
            </>
          ) : (
            <>
              <span>
                資料集 <b>{state.preset}</b>
              </span>
              <span>
                節點 <b>{nodeCount === null ? "—" : nf.format(nodeCount)}</b>
              </span>
              <span>
                上次重算 <b>{lastMs === null ? "—" : `${lastMs.toFixed(1)} ms`}</b>
                {last?.mode ? `（${last.mode}）` : ""}
              </span>
              <span>
                基底 <b>{state.base_mem_mb}</b> MB
              </span>
            </>
          )}
          <Tooltip title="重新讀取狀態與網格">
            <Button
              size="small"
              onClick={() => {
                void refreshState();
                bump();
              }}
            >
              重新整理
            </Button>
          </Tooltip>
          <Tooltip title={mode === "dark" ? "切換到亮色" : "切換到暗色"}>
            <Button
              size="small"
              aria-pressed={mode === "dark"}
              onClick={() => setMode(mode === "dark" ? "light" : "dark")}
            >
              {mode === "dark" ? "☾ 暗色" : "☀ 亮色"}
            </Button>
          </Tooltip>
          <a href="/" title="回 PoC 總覽頁">
            總覽
          </a>
        </div>
      </header>

      <PromptsBar value={prompts} onChange={onPrompts} sites={sites} disabled={!loaded} />

      <Workspace
        grid={
          <PlanningGrid
            sid={sid}
            scenarioName={current?.name ?? sid}
            compare={compareOn}
            prompts={prompts}
            reloadKey={reloadKey}
            loaded={loaded}
            onRowSelected={onRowSelected}
          />
        }
      />

      <WhatIfPanel
        open={panelOpen}
        onClose={() => setPanelOpen(false)}
        sid={sid}
        scenarioName={current?.name ?? sid}
        row={selected}
        onApplied={onApplied}
        onBranch={() => setBranchOpen(true)}
      />

      <Modal
        title="開分支"
        open={branchOpen}
        onCancel={() => setBranchOpen(false)}
        onOk={() => branchForm.submit()}
        okText="建立"
        cancelText="取消"
        confirmLoading={busy}
        destroyOnHidden
      >
        <Form form={branchForm} layout="vertical" onFinish={(v) => void doBranch(v)} initialValues={{ name: "", owner: "" }}>
          <Form.Item name="name" label="情境名稱" rules={[{ required: true, message: "請輸入情境名稱" }]}>
            <Input placeholder="例如：N3 良率下修 what-if" autoFocus />
          </Form.Item>
          <Form.Item name="owner" label="擁有者（選填）">
            <Input placeholder="規劃員名稱" />
          </Form.Item>
          <div style={{ color: "var(--muted)", fontSize: 12 }}>
            母情境：<b>{sid}</b>
            {current ? `「${current.name}」` : ""}。分支不複製資料，只記錄改動的格子（delta）。
          </div>
        </Form>
      </Modal>
    </div>
  );
}
