/* The RapidResponse-style "Prompts" strip: every control here is a query
 * parameter of the pivot endpoint (§31), nothing is filtered client-side. */
import { useEffect, useState } from "react";
import { Input, Segmented, Select, Switch } from "antd";
import type { Bucket, Measure } from "../api";

export interface Prompts {
  q: string;
  site: string;
  type: string;
  onlyLate: boolean;
  bucket: Bucket;
  measure: Measure;
}

export const DEFAULT_PROMPTS: Prompts = {
  q: "",
  site: "",
  type: "",
  onlyLate: false,
  bucket: "week",
  measure: "projected",
};

export const MEASURE_LABEL: Record<Measure, string> = {
  projected: "期末結存",
  demand: "需求",
  sched_receipt: "已排收料",
  planned_receipt: "計畫收料",
};

export const BUCKET_LABEL: Record<Bucket, string> = { week: "週", month: "月" };

const TYPES = ["Make", "Buy", "Transfer", "Config"];
const DEBOUNCE_MS = 300;

interface Props {
  value: Prompts;
  onChange: (patch: Partial<Prompts>) => void;
  sites: string[];
  disabled?: boolean;
}

export function PromptsBar({ value, onChange, sites, disabled }: Props) {
  // Local echo of the search box so typing stays fluid; the pivot refetches
  // after a short pause (or immediately on Enter).
  const [q, setQ] = useState(value.q);
  useEffect(() => setQ(value.q), [value.q]);
  useEffect(() => {
    if (q === value.q) return;
    const t = setTimeout(() => onChange({ q }), DEBOUNCE_MS);
    return () => clearTimeout(t);
  }, [q, value.q, onChange]);

  return (
    <div className="prompts">
      <span className="title">Prompts</span>

      <span className="prompt">
        <label>Part 搜尋</label>
        <Input
          size="small"
          allowClear
          placeholder="node / part / site / type / family 子字串"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          onPressEnter={() => onChange({ q })}
          style={{ width: 250 }}
          disabled={disabled}
        />
      </span>

      <span className="prompt">
        <label>Site</label>
        <Select
          size="small"
          allowClear
          showSearch
          placeholder="全部"
          value={value.site || undefined}
          onChange={(v) => onChange({ site: v ?? "" })}
          options={sites.map((s) => ({ value: s, label: s }))}
          style={{ width: 120 }}
          disabled={disabled}
          popupMatchSelectWidth={false}
        />
      </span>

      <span className="prompt">
        <label>Type</label>
        <Select
          size="small"
          allowClear
          placeholder="全部"
          value={value.type || undefined}
          onChange={(v) => onChange({ type: v ?? "" })}
          options={TYPES.map((t) => ({ value: t, label: t }))}
          style={{ width: 110 }}
          disabled={disabled}
        />
      </span>

      <span className="prompt">
        <label>只看遲交</label>
        <Switch
          size="small"
          checked={value.onlyLate}
          onChange={(v) => onChange({ onlyLate: v })}
          disabled={disabled}
        />
      </span>

      <span className="prompt">
        <label>時間桶</label>
        <Segmented
          size="small"
          value={value.bucket}
          onChange={(v) => onChange({ bucket: v as Bucket })}
          options={[
            { value: "week", label: BUCKET_LABEL.week },
            { value: "month", label: BUCKET_LABEL.month },
          ]}
          disabled={disabled}
        />
      </span>

      <span className="prompt">
        <label>量值</label>
        <Select
          size="small"
          value={value.measure}
          onChange={(v) => onChange({ measure: v })}
          options={(Object.keys(MEASURE_LABEL) as Measure[]).map((m) => ({
            value: m,
            label: MEASURE_LABEL[m],
          }))}
          style={{ width: 120 }}
          disabled={disabled}
        />
      </span>
    </div>
  );
}
