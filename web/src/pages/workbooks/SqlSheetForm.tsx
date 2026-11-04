/* Authoring blocks of the worksheet editor for §77 sheets: the SQL box with
 * its test run (/api/sql/run: columns, first rows, the backend's error) and
 * the click-to-insert list of ref_ tables (/api/sql/refs) and user tables;
 * and the write-back target of one pivot value (user table, column, which key
 * column each dimension maps to). The main authoring path is Claude through
 * the MCP; these keep every field it can set visible and editable here.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Input, Select, Spin, Table, Tooltip } from "antd";
import type { TextAreaRef } from "antd/es/input/TextArea";
import type { ColumnsType } from "antd/es/table";
import { CaretRightOutlined } from "@ant-design/icons";
import { api, errorText, isAbort, type CrosstabEdit, type SqlRefsOut, type SqlRunOut, type UtTable } from "../../api";
import { pickLabel } from "../../i18n";
import { fmt, fmtNum } from "../../components";
import { fmtTs, utColLabel, utTableLabel } from "./userTables";
import "./workbooks.css";

// ------------------------------------------------------------ SQL box

interface SqlProps {
  sql: string;
  onChange: (sql: string) => void;
  /** the result columns of the last successful test run (the editor's column pickers use them) */
  onColumns: (cols: string[]) => void;
  /** admin / planner may test-run (the backend answers 403 otherwise) */
  canRun: boolean;
  /** run once when opened with a statement (to fill the column pickers) */
  autoRun?: boolean;
  userTables: UtTable[];
  error?: string;
}

export function SqlAuthoring({ sql, onChange, onColumns, canRun, autoRun = false, userTables, error }: SqlProps) {
  const { t } = useTranslation("workbooks");
  const [res, setRes] = useState<SqlRunOut | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const [refs, setRefs] = useState<SqlRefsOut | null>(null);
  // the insert picker is uncontrolled and remounted after each pick, so it always shows its placeholder
  const [pickKey, setPickKey] = useState(0);
  const boxRef = useRef<TextAreaRef>(null);
  const acRef = useRef<AbortController | null>(null);
  const sqlRef = useRef(sql);
  sqlRef.current = sql;

  useEffect(() => {
    const ac = new AbortController();
    api
      .sqlRefs(ac.signal)
      .then(setRefs)
      .catch(() => {
        /* the insert list stays empty; typing ref_<Table> still works */
      });
    return () => ac.abort();
  }, []);

  const run = useCallback(async () => {
    const text = sqlRef.current.trim();
    if (!text) return;
    acRef.current?.abort();
    const ac = new AbortController();
    acRef.current = ac;
    setRunning(true);
    try {
      const o = await api.sqlRun(text, 20, ac.signal);
      setRes(o);
      setErr(null);
      onColumns(o.columns);
    } catch (e) {
      if (isAbort(e)) return;
      setRes(null);
      setErr(errorText(e));
    } finally {
      if (!ac.signal.aborted) setRunning(false);
    }
  }, [onColumns]);

  // once per mount (the editor remounts this box after resetting its draft); a short delay so a
  // box mounted with the previous draft for one render is gone before anything runs
  useEffect(() => {
    const tm = autoRun && canRun ? window.setTimeout(() => sqlRef.current.trim() && void run(), 150) : undefined;
    return () => {
      window.clearTimeout(tm);
      acRef.current?.abort();
    };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps -- once per mount

  /** put a table name where the caret is (or over the selection) */
  const insert = (name: string) => {
    const el = boxRef.current?.resizableTextArea?.textArea;
    const cur = sqlRef.current;
    const a = el ? el.selectionStart : cur.length;
    const b = el ? el.selectionEnd : cur.length;
    const next = cur.slice(0, a) + name + cur.slice(b);
    onChange(next);
    window.setTimeout(() => {
      if (!el) return;
      el.focus();
      el.setSelectionRange(a + name.length, a + name.length);
    }, 0);
  };

  const insertOptions = useMemo(() => {
    const groups: { label: string; options: { value: string; label: string }[] }[] = [];
    if (userTables.length) {
      groups.push({ label: t("editor.sql.userTables"), options: userTables.map((tb) => ({ value: tb.name, label: tb.label && tb.label !== tb.name ? `${tb.name} · ${tb.label}` : tb.name })) });
    }
    const byLayer = new Map<string, { value: string; label: string }[]>();
    (refs?.available ?? []).forEach((a) => {
      const l = byLayer.get(a.layer) ?? [];
      const lab = pickLabel(a.label);
      l.push({ value: a.ref, label: lab && lab !== a.name ? `${a.ref} · ${lab}` : a.ref });
      byLayer.set(a.layer, l);
    });
    byLayer.forEach((options, layer) => groups.push({ label: t("editor.sql.refLayer", { layer: t(`editor.sql.layers.${layer}`, { defaultValue: layer }) }), options }));
    return groups;
  }, [refs, userTables, t]);

  const columns: ColumnsType<Record<string, unknown>> =
    res?.columns.map((c, i) => ({
      title: c,
      dataIndex: String(i),
      key: `${c}-${i}`,
      ellipsis: true,
      render: (v: unknown) => (v === null || v === undefined ? "" : typeof v === "number" ? fmtNum(v) : String(v)),
    })) ?? [];
  const rows = res?.rows.map((r, i) => ({ key: i, ...Object.fromEntries(r.map((v, j) => [String(j), v])) })) ?? [];

  return (
    <>
      <div className="ds-where-row">
        <Select
          key={pickKey}
          showSearch
          placeholder={t("editor.sql.insertPlaceholder")}
          options={insertOptions}
          onChange={(v: string) => {
            if (v) insert(v);
            setPickKey((k) => k + 1);
          }}
          style={{ flex: 1 }}
          popupMatchSelectWidth={false}
          optionFilterProp="label"
          notFoundContent={refs ? undefined : <Spin size="small" />}
        />
        <Tooltip title={canRun ? t("editor.sql.testRunTip") : t("editor.sql.testRunNoRole")}>
          <Button icon={<CaretRightOutlined />} onClick={run} loading={running} disabled={!canRun || !sql.trim()}>
            {t("editor.sql.testRun")}
          </Button>
        </Tooltip>
      </div>
      <Input.TextArea
        ref={boxRef}
        className="ds-sql-box"
        value={sql}
        onChange={(e) => onChange(e.target.value)}
        placeholder={t("editor.sql.placeholder")}
        autoSize={{ minRows: 8, maxRows: 22 }}
        spellCheck={false}
        status={error ? "error" : undefined}
        onKeyDown={(e) => {
          // Ctrl / Cmd + Enter = test run, as in most SQL tools
          if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
            e.preventDefault();
            if (canRun) void run();
          }
        }}
      />
      {error ? <div className="ds-preview__err" style={{ padding: "4px 0 0" }}>{error}</div> : null}
      <div className="ds-form-hint" style={{ margin: "4px 0 12px" }}>
        {t("editor.sql.extra")}
      </div>
      {res || err || running ? (
        <div className="ds-preview">
          <div className="ds-preview__head">
            {t("editor.sql.resultTitle")}
            {running ? <Spin size="small" /> : null}
            <span className="ds-toolbar__spacer" />
            {res && !err ? (
              <span className="muted">
                {t("editor.sql.resultMeta", { total: fmt(res.total), cols: fmt(res.columns.length), ms: fmt(res.ms) })}
                {res.truncated ? ` · ${t("editor.sql.resultTruncated")}` : ""}
              </span>
            ) : null}
          </div>
          {err ? <div className="ds-preview__err">{err}</div> : null}
          {res && !err ? (
            <>
              {res.refs.length ? (
                <div className="ds-preview__stats">
                  {res.refs.map((r) => (
                    <span key={r.name}>
                      {t("editor.sql.refUsed", { name: r.name, rows: fmt(r.rows), time: fmtTs(r.refreshed_at) })}
                      {r.copied ? ` · ${t("editor.sql.refCopied")}` : ""}
                    </span>
                  ))}
                </div>
              ) : null}
              <Table size="small" columns={columns} dataSource={rows} pagination={false} scroll={{ x: "max-content" }} locale={{ emptyText: t("editor.preview.empty") }} />
            </>
          ) : null}
        </div>
      ) : null}
    </>
  );
}

// ------------------------------------------------- pivot write-back target

interface EditProps {
  value: CrosstabEdit | undefined;
  /** the row dimensions + the column dimension (bucket suffix removed) */
  dims: string[];
  tables: UtTable[];
  onChange: (e: CrosstabEdit | undefined) => void;
}

/**
 * Where one pivot value writes back (§77.4 `edit`): a user table, one of its
 * non-key columns, and for each dimension the key column it fills (left empty
 * = the column of the same name). The backend decides at run time whether it
 * is actually writable (dimensions = the key, no date bucket, one row per
 * cell, the user's role) and says why not in the sheet's header tooltip.
 */
export function ValueEditTarget({ value, dims, tables, onChange }: EditProps) {
  const { t } = useTranslation("workbooks");
  const tb = tables.find((x) => x.name === value?.table);
  const keySet = new Set(tb?.key ?? []);
  const colOptions = (tb?.columns ?? []).filter((c) => !keySet.has(c.name)).map((c) => ({ value: c.name, label: utColLabel(c) }));
  const keyOptions = (tb?.columns ?? []).map((c) => ({ value: c.name, label: `${utColLabel(c)}${keySet.has(c.name) ? ` · ${t("editor.sql.edit.isKey")}` : ""}` }));
  const keys = value?.keys ?? {};
  const setKey = (dim: string, col: string | undefined) => {
    if (!value) return;
    const next = { ...keys };
    if (col && col !== dim) next[dim] = col;
    else delete next[dim];
    onChange({ ...value, keys: next });
  };
  const sameName = (dim: string) => tb?.columns.find((c) => c.name.toLowerCase() === dim.toLowerCase())?.name;

  return (
    <div className="ds-sql-edit">
      <div className="ds-where-row">
        <span className="ds-join__label" style={{ margin: 0, minWidth: 64 }}>
          {t("editor.sql.edit.label")}
        </span>
        <Select
          allowClear
          showSearch
          optionFilterProp="label"
          size="small"
          placeholder={t("editor.sql.edit.none")}
          value={value?.table || undefined}
          options={tables.map((x) => ({ value: x.name, label: utTableLabel(x) }))}
          onChange={(v: string | undefined) => onChange(v ? { table: v, column: "", keys: {} } : undefined)}
          style={{ flex: 1 }}
          popupMatchSelectWidth={false}
        />
        <Select
          showSearch
          optionFilterProp="label"
          size="small"
          placeholder={t("editor.sql.edit.column")}
          value={value?.column || undefined}
          options={colOptions}
          onChange={(v: string) => value && onChange({ ...value, column: v })}
          disabled={!tb}
          style={{ flex: 1 }}
          popupMatchSelectWidth={false}
        />
      </div>
      {tb && dims.length ? (
        <div className="ds-sql-edit__keys">
          <span className="muted">{t("editor.sql.edit.keys", { key: tb.key.join(" + ") || "–" })}</span>
          {dims.map((dim) => (
            <div className="ds-where-row" key={dim}>
              <span className="ds-sql-edit__dim">{dim}</span>
              <span className="muted">→</span>
              <Select
                allowClear
                showSearch
                size="small"
                placeholder={sameName(dim) ? t("editor.sql.edit.sameName", { col: sameName(dim) }) : t("editor.sql.edit.pickKey")}
                value={keys[dim] || undefined}
                options={keyOptions}
                onChange={(v: string | undefined) => setKey(dim, v)}
                style={{ flex: 1 }}
                popupMatchSelectWidth={false}
              />
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}
