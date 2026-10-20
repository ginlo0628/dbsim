/* Scenario strip: pick the scenario the grid reads, branch / commit / discard
 * it, and flip the grid into compare-against-base mode (§32). */
import { Button, Select, Switch, Tooltip } from "antd";
import type { Scen } from "../api";

const nf = new Intl.NumberFormat("zh-TW");

export interface ScenarioBarProps {
  scenarios: Scen[];
  sid: string;
  onSelect: (sid: string) => void;
  compare: boolean;
  onCompare: (on: boolean) => void;
  onBranch: () => void;
  onCommit: () => void;
  onDiscard: () => void;
  busy?: boolean;
  disabled?: boolean;
}

export function ScenarioBar(p: ScenarioBarProps) {
  const isBase = p.sid === "s0";
  const options = p.scenarios.map((s) => ({
    value: s.sid,
    search: `${s.sid} ${s.name} ${s.owner}`,
    label: (
      <span className="scen-opt">
        <span className="sid">{s.sid}</span>
        <span>{s.name}</span>
        {s.owner ? <span className="owner">· {s.owner}</span> : null}
        <span className="cells">· {nf.format(s.delta_cells)} 格</span>
      </span>
    ),
  }));

  return (
    <div className="scenbar">
      <span className="lbl">情境</span>
      <Select
        size="small"
        style={{ minWidth: 280 }}
        value={p.scenarios.some((s) => s.sid === p.sid) ? p.sid : undefined}
        options={options}
        onChange={p.onSelect}
        showSearch
        optionFilterProp="search"
        placeholder={p.disabled ? "尚未載入" : "選擇情境"}
        disabled={p.disabled}
        popupMatchSelectWidth={false}
      />
      <Tooltip title="以目前情境為母情境開一個新分支（不複製資料，只記錄改動的格子）">
        <Button size="small" onClick={p.onBranch} disabled={p.disabled || p.busy}>
          開分支
        </Button>
      </Tooltip>
      <Tooltip
        title={
          isBase
            ? "基準情境（s0）沒有母情境可提交"
            : "把本情境的改動併回母情境，並以 parent-wins 傳遞給所有子孫情境"
        }
      >
        <Button size="small" onClick={p.onCommit} disabled={p.disabled || isBase || p.busy}>
          提交
        </Button>
      </Tooltip>
      <Tooltip title={isBase ? "基準情境不可丟棄" : "丟棄本情境與其所有子情境"}>
        <Button size="small" danger onClick={p.onDiscard} disabled={p.disabled || isBase || p.busy}>
          丟棄
        </Button>
      </Tooltip>
      <span className="sep" />
      <Tooltip
        title={
          isBase
            ? "基準情境無法與自己比對；請先切到一個分支"
            : "每個時間桶顯示「本情境 · 基準 s0」與差異 d（負紅／正綠）"
        }
      >
        <span className="prompt">
          <label>比對基準</label>
          <Switch
            size="small"
            checked={p.compare && !isBase}
            onChange={p.onCompare}
            disabled={p.disabled || isBase}
          />
        </span>
      </Tooltip>
    </div>
  );
}
