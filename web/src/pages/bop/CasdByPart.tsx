/* §84 Where each part keeps its CASD: one row per candidate root of the
 * Planning BOM Explorer (the end parts, or the SCM Planning BOM items) with
 * its planning group and the stages of its chain that carry CASD. A row is a
 * shortcut: clicking the part opens it in the tree and the flow above.
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, Button, Input, Segmented, Table, Tag } from "antd";
import type { ColumnsType } from "antd/es/table";
import { SearchOutlined } from "@ant-design/icons";
import { api, errorText, isAbort, type BopEndPart, type BopEndPartsOut, type BopRootKind } from "../../api";
import { fmt } from "../../components";

/** rows fetched per view; the counts above the table always cover every part that matches the search */
const LIMIT = 2000;
const DEBOUNCE_MS = 300;
type Filter = "all" | "with" | "without";

interface Props {
  sid: string;
  kind: BopRootKind;
  loaded: boolean;
  version: number;
  /** the root shown above, highlighted in the list */
  currentNode: string;
  onPick: (part: string, site: string) => void;
}

export default function CasdByPart({ sid, kind, loaded, version, currentNode, onPick }: Props) {
  const { t } = useTranslation("pages");
  const [q, setQ] = useState("");
  const [rows, setRows] = useState<BopEndPart[]>([]);
  const [total, setTotal] = useState(0);
  const [counts, setCounts] = useState<BopEndPartsOut["casd_counts"]>();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState<Filter>("all");
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    if (!loaded) return;
    if (timer.current) clearTimeout(timer.current);
    const ac = new AbortController();
    timer.current = setTimeout(() => {
      setLoading(true);
      api
        .bopEndParts(sid, q, LIMIT, kind, ac.signal, { stats: true, casd: filter === "all" ? undefined : filter })
        .then((o) => {
          setRows(o.endparts);
          setTotal(o.total);
          setCounts(o.casd_counts);
          setError(null);
        })
        .catch((e: unknown) => {
          if (!isAbort(e)) setError(errorText(e));
        })
        .finally(() => {
          if (!ac.signal.aborted) setLoading(false);
        });
    }, DEBOUNCE_MS);
    return () => {
      ac.abort();
      if (timer.current) clearTimeout(timer.current);
    };
  }, [sid, q, kind, filter, loaded, version]);

  const nWith = counts?.with ?? 0;
  const nWithout = counts?.without ?? 0;
  const combos = useMemo(() => counts?.combos ?? [], [counts]);

  const columns: ColumnsType<BopEndPart> = [
    {
      key: "part",
      title: t("bop.casd.cols.part"),
      render: (_v, r) => (
        <Button type="link" size="small" className="ds-bop-casd__part" onClick={() => onPick(r.part, r.site)}>
          {r.part}
        </Button>
      ),
    },
    // §85: a planning item is not read by site
    ...(kind === "pbom" ? [] : [{ key: "site", title: t("bop.casd.cols.site"), width: 130, render: (_v: unknown, r: BopEndPart) => r.site }]),
    { key: "group", title: t("bop.casd.cols.group"), width: 200, render: (_v, r) => r.pgroup || <span className="ds-bop-casd__none">{t("bop.casd.noGroup")}</span> },
    {
      key: "casd",
      title: t("bop.casd.cols.stages"),
      width: 320,
      render: (_v, r) =>
        r.casd?.length ? (
          r.casd.map((c) => (
            <Tag key={c} className="ds-bop-casd__stage">
              {c}
            </Tag>
          ))
        ) : (
          <span className="ds-bop-casd__none">{t("bop.casd.none")}</span>
        ),
    },
  ];

  return (
    <div className="ds-bop-casd">
      <div className="ds-bop-casd__tools">
        <Input
          size="small"
          allowClear
          prefix={<SearchOutlined style={{ color: "var(--ds-muted)" }} />}
          placeholder={t("bop.casd.search")}
          value={q}
          onChange={(e) => setQ(e.target.value)}
          style={{ width: 240 }}
        />
        <Segmented
          size="small"
          value={filter}
          onChange={(v) => setFilter(v as Filter)}
          options={[
            { value: "all", label: t("bop.casd.filter.all", { n: fmt(nWith + nWithout) }) },
            { value: "with", label: t("bop.casd.filter.with", { n: fmt(nWith) }) },
            { value: "without", label: t("bop.casd.filter.without", { n: fmt(nWithout) }) },
          ]}
        />
        <span className="ds-bop__meta">{total > rows.length ? t("bop.casd.capped", { shown: fmt(rows.length), total: fmt(total) }) : t("bop.casd.hint")}</span>
      </div>
      {combos.length ? (
        <div className="ds-bop-casd__combos">
          <span>{t("bop.casd.byStage")}</span>
          {combos.map((c) => (
            <span key={c.stages.join("+") || "-"} className={`ds-bop-casd__combo${c.stages.length ? "" : " ds-bop-casd__combo--none"}`}>
              <b>{c.stages.length ? c.stages.join(" + ") : t("bop.casd.none")}</b> {t("bop.casd.total", { n: fmt(c.parts) })}
            </span>
          ))}
        </div>
      ) : null}
      {error ? <Alert className="ds-bop__alert" type="error" showIcon message={error} /> : null}
      <Table<BopEndPart>
        size="small"
        rowKey="node"
        loading={loading}
        columns={columns}
        dataSource={rows}
        rowClassName={(r) => (r.node === currentNode ? "ds-bop-casd__row--current" : "")}
        pagination={{ pageSize: 12, showSizeChanger: false, size: "small", showTotal: (n) => t("bop.casd.total", { n: fmt(n) }) }}
      />
    </div>
  );
}
