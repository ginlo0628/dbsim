/* CD to JD: the conversion itself and the state of every batch, computed in the
 * browser from the seven cdjd_* user tables (CONTRACTS.md §77 tables; no engine
 * tables are read or written).
 *
 *   1 receive CD   cdjd_cd lines of a batch
 *   2 mapping      CPN → JDP through cdjd_cpn_map; unmapped lines wait for Skip / Reject
 *   3 convert      die split to SNPs by Planning BOM ratio (largest remainder, the
 *                  total never changes); wafers = die / (GDPW × AS_Test × SortM), rounded up
 *   4 AM review    cdjd_edit rows change die or month from a JD version on
 *   5 submit       a version set to Submitted is copied into cdjd_jd and stays as it was
 *
 * Nothing here stores a stage: it is derived from cdjd_batch.UnmappedAction and
 * the cdjd_jd_version rows, so a workflow engine that later drives the process
 * only has to write those through the same user-table API.
 */
import { api, type UtOp, type UtRow } from "../../api";

export const TABLES = ["cdjd_batch", "cdjd_cd", "cdjd_cpn_map", "cdjd_pbom", "cdjd_tm6", "cdjd_edit", "cdjd_jd_version", "cdjd_jd"] as const;
export type TableName = (typeof TABLES)[number];
export type Raw = Record<TableName, UtRow[]>;

export type StageKey = "receive" | "mapping" | "review" | "revising" | "submitted" | "rejected";
export type VersionStatus = "Draft" | "Submitted" | "Rejected";

export interface CdLine {
  line: number;
  cpn: string;
  month: string;
  qty: number;
  jdp: string | null;
}

export interface AllocRow {
  id: string;
  line: number;
  cpn: string;
  jdp: string;
  snp: string;
  pct: number;
  tm6: string;
  gdpw: number;
  asTest: number;
  sortM: number;
  net: number;
  cdMonth: string;
  /** qty × ratio before rounding, its floor and the +1 of the largest remainder */
  raw: number;
  floor: number;
  bonus: number;
  die0: number;
  wafers0: number;
  /** after the AM edits that apply to this version */
  die: number;
  month: string;
  wafers: number;
  edited: boolean;
  /** the version the applied edit was entered in, and whether that is this version */
  editVer: number | null;
  ownEdit: boolean;
  note: string;
  /** what this version shows without its own edit row (the converted or inherited value) */
  baseDie: number;
  baseMonth: string;
}

export interface JdRow {
  line: number;
  cpn: string;
  jdp: string;
  snp: string;
  tm6: string;
  month: string;
  die: number;
  wafers: number;
  edited: boolean;
}

export interface Version {
  ver: number;
  status: VersionStatus;
  by: string;
  note: string;
  /** false for the draft v1 every batch has before a row is written */
  stored: boolean;
  frozen: boolean;
  frozenAt: string | null;
  alloc: AllocRow[];
  jd: JdRow[];
  die: number;
  wafers: number;
  editedRows: number;
  isCurrent: boolean;
}

export interface Batch {
  id: string;
  customer: string;
  cdVersion: string;
  unmappedAction: "Wait" | "Skip" | "Reject";
  note: string;
  lines: CdLine[];
  unmapped: CdLine[];
  cdDie: number;
  versions: Version[];
  latest: Version;
  current: Version | null;
  stage: StageKey;
  /** 0-based index on the five-step path */
  step: number;
  needsAction: boolean;
}

export interface Model {
  batches: Batch[];
  jdps: string[];
  cpnMap: Map<string, string>;
  canEdit: boolean;
  missing: string[];
}

export const STEPS = ["Receive CD", "CPN to product", "Planning BOM split + wafers", "AM review", "JD submitted"] as const;

export const STAGE_LABEL: Record<StageKey, string> = {
  receive: "Waiting for CD",
  mapping: "Mapping decision",
  review: "AM review",
  revising: "AM revising",
  submitted: "Submitted",
  rejected: "Rejected",
};

const num = (v: unknown): number => {
  const n = typeof v === "number" ? v : Number(v);
  return Number.isFinite(n) ? n : 0;
};
const str = (v: unknown): string => (v === null || v === undefined ? "" : String(v));
const isSet = (v: unknown): boolean => v !== null && v !== undefined && v !== "";

export const nfmt = (v: number | null | undefined, digits = 0): string =>
  v === null || v === undefined || !Number.isFinite(v) ? "–" : v.toLocaleString("en-US", { maximumFractionDigits: digits, minimumFractionDigits: digits });

export const signed = (v: number): string => (v === 0 ? "0" : `${v > 0 ? "+" : "−"}${nfmt(Math.abs(v))}`);

export function wafersOf(die: number, net: number): number {
  return die > 0 && net > 0 ? Math.ceil(die / net - 1e-9) : 0;
}

/** Largest remainder: integer shares that add up to `total`; ties go to the first SNP by name. */
export function splitQty(total: number, ratios: { snp: string; pct: number }[]): Map<string, { raw: number; floor: number; bonus: number }> {
  const rows = ratios.map((r) => {
    const raw = (total * r.pct) / 100;
    return { snp: r.snp, raw, floor: Math.floor(raw) };
  });
  let left = total - rows.reduce((s, r) => s + r.floor, 0);
  const order = [...rows].sort((a, b) => b.raw - b.floor - (a.raw - a.floor) || a.snp.localeCompare(b.snp));
  const out = new Map(rows.map((r) => [r.snp, { raw: r.raw, floor: r.floor, bonus: 0 }]));
  for (const r of order) {
    if (left <= 0) break;
    (out.get(r.snp) as { bonus: number }).bonus = 1;
    left -= 1;
  }
  return out;
}

export async function loadRaw(signal?: AbortSignal): Promise<{ raw: Raw; canEdit: boolean; missing: string[] }> {
  const raw = {} as Raw;
  const missing: string[] = [];
  let canEdit = true;
  await Promise.all(
    TABLES.map(async (t) => {
      try {
        const out = await api.utQuery(t, { limit: 50000 }, signal);
        raw[t] = out.rows;
        if (t !== "cdjd_cpn_map" && t !== "cdjd_pbom" && t !== "cdjd_tm6" && !out.can_edit) canEdit = false;
      } catch (e) {
        if ((e as { name?: string }).name === "AbortError") throw e;
        raw[t] = [];
        missing.push(t);
      }
    }),
  );
  return { raw, canEdit, missing };
}

export function buildModel(raw: Raw, canEdit: boolean, missing: string[]): Model {
  const cpnMap = new Map(raw.cdjd_cpn_map.map((r) => [str(r.CPN), str(r.JDP)]));
  const tm6 = new Map(raw.cdjd_tm6.map((r) => [str(r.TM6), { gdpw: num(r.GDPW), asTest: num(r.AS_Test), sortM: num(r.SortM) }]));
  const bom = new Map<string, { snp: string; pct: number; tm6: string }[]>();
  for (const r of raw.cdjd_pbom) {
    const k = str(r.JDP);
    if (!bom.has(k)) bom.set(k, []);
    (bom.get(k) as { snp: string; pct: number; tm6: string }[]).push({ snp: str(r.SNP), pct: num(r.Pct), tm6: str(r.TM6) });
  }
  for (const list of bom.values()) list.sort((a, b) => a.snp.localeCompare(b.snp));
  const group = <T>(rows: T[], key: (r: T) => string) => {
    const m = new Map<string, T[]>();
    for (const r of rows) {
      const k = key(r);
      if (!m.has(k)) m.set(k, []);
      (m.get(k) as T[]).push(r);
    }
    return m;
  };
  const cdBy = group(raw.cdjd_cd, (r) => str(r.Batch));
  const editBy = group(raw.cdjd_edit, (r) => str(r.Batch));
  const verBy = group(raw.cdjd_jd_version, (r) => str(r.Batch));
  const snapBy = group(raw.cdjd_jd, (r) => `${str(r.Batch)}|${num(r.JDVersion)}`);

  const batches: Batch[] = raw.cdjd_batch.map((b) => {
    const id = str(b.Batch);
    const lines: CdLine[] = (cdBy.get(id) ?? [])
      .map((r) => ({ line: num(r.Line), cpn: str(r.CPN), month: str(r.Month).slice(0, 7), qty: num(r.Qty), jdp: cpnMap.get(str(r.CPN)) ?? null }))
      .sort((a, c) => a.line - c.line);
    const unmapped = lines.filter((l) => !l.jdp);
    const edits = editBy.get(id) ?? [];

    const base: Omit<AllocRow, "die" | "month" | "wafers" | "edited" | "editVer" | "ownEdit" | "note" | "baseDie" | "baseMonth">[] = [];
    for (const l of lines) {
      if (!l.jdp) continue;
      const ratios = bom.get(l.jdp) ?? [];
      const parts = splitQty(l.qty, ratios);
      for (const r of ratios) {
        const t = tm6.get(r.tm6) ?? { gdpw: 0, asTest: 0, sortM: 0 };
        const net = t.gdpw * t.asTest * t.sortM;
        const p = parts.get(r.snp) as { raw: number; floor: number; bonus: number };
        const die0 = p.floor + p.bonus;
        base.push({
          id: `${l.line}|${r.snp}`, line: l.line, cpn: l.cpn, jdp: l.jdp, snp: r.snp, pct: r.pct, tm6: r.tm6,
          gdpw: t.gdpw, asTest: t.asTest, sortM: t.sortM, net, cdMonth: l.month,
          raw: p.raw, floor: p.floor, bonus: p.bonus, die0, wafers0: wafersOf(die0, net),
        });
      }
    }

    const stored = (verBy.get(id) ?? []).map((r) => ({ ver: num(r.JDVersion), status: (str(r.Status) || "Draft") as VersionStatus, by: str(r.SubmittedBy), note: str(r.Note), stored: true }));
    const vlist = stored.length ? stored.sort((a, c) => a.ver - c.ver) : [{ ver: 1, status: "Draft" as VersionStatus, by: "", note: "", stored: false }];
    const mappingOk = unmapped.length === 0 || str(b.UnmappedAction) === "Skip";
    const submitted = vlist.filter((v) => v.status === "Submitted").map((v) => v.ver);
    const curVer = mappingOk && submitted.length ? Math.max(...submitted) : null;

    const versions: Version[] = vlist.map((v) => {
      const pick = (line: number, snp: string, upTo: number) => {
        let best: UtRow | null = null;
        for (const e of edits) {
          if (num(e.Line) !== line || str(e.SNP) !== snp) continue;
          const ev = num(e.JDVersion) || 1;
          if (ev <= upTo && (!best || ev > (num(best.JDVersion) || 1))) best = e;
        }
        return best;
      };
      const alloc: AllocRow[] = base.map((a) => {
        const e = pick(a.line, a.snp, v.ver);
        const prev = pick(a.line, a.snp, v.ver - 1);
        const apply = (x: UtRow | null) => ({
          die: x && isSet(x.Die) ? Math.max(0, num(x.Die)) : a.die0,
          month: x && isSet(x.Month) ? str(x.Month).slice(0, 7) : a.cdMonth,
        });
        const now = apply(e);
        const before = apply(prev);
        const edited = !!e && (isSet(e.Die) || isSet(e.Month));
        const editVer = e ? num(e.JDVersion) || 1 : null;
        return {
          ...a, die: now.die, month: now.month, wafers: wafersOf(now.die, a.net), edited, editVer,
          ownEdit: editVer === v.ver, note: e ? str(e.Note) : "", baseDie: before.die, baseMonth: before.month,
        };
      });
      const snap = snapBy.get(`${id}|${v.ver}`) ?? [];
      const frozen = snap.length > 0;
      const jd: JdRow[] = frozen
        ? snap
            .map((r) => ({ line: num(r.Line), cpn: str(r.CPN), jdp: str(r.JDP), snp: str(r.SNP), tm6: str(r.TM6), month: str(r.Month).slice(0, 7), die: num(r.Die), wafers: num(r.Wafers), edited: !!num(r.Edited) || r.Edited === true }))
            .sort((x, y) => x.line - y.line || x.snp.localeCompare(y.snp))
        : alloc.filter((a) => a.die > 0).map((a) => ({ line: a.line, cpn: a.cpn, jdp: a.jdp, snp: a.snp, tm6: a.tm6, month: a.month, die: a.die, wafers: a.wafers, edited: a.edited }));
      return {
        ...v, frozen, frozenAt: frozen ? str(snap[0].FrozenAt) || null : null, alloc, jd,
        die: jd.reduce((s, r) => s + r.die, 0), wafers: jd.reduce((s, r) => s + r.wafers, 0),
        editedRows: jd.filter((r) => r.edited).length, isCurrent: v.ver === curVer,
      };
    });

    const latest = versions[versions.length - 1];
    const current = versions.find((v) => v.isCurrent) ?? null;
    const action = (str(b.UnmappedAction) || "Wait") as Batch["unmappedAction"];
    let stage: StageKey;
    if (!lines.length) stage = "receive";
    else if (unmapped.length && action === "Reject") stage = "rejected";
    else if (unmapped.length && action === "Wait") stage = "mapping";
    else if (latest.status === "Submitted") stage = "submitted";
    else if (latest.status === "Draft" && current) stage = "revising";
    else if (latest.status === "Rejected") stage = current ? "submitted" : "rejected";
    else stage = "review";
    const step = { receive: 0, mapping: 1, review: 3, revising: 3, submitted: 4, rejected: unmapped.length && action === "Reject" ? 1 : 3 }[stage];
    return {
      id, customer: str(b.Customer), cdVersion: str(b.Version), unmappedAction: action, note: str(b.Note), lines, unmapped,
      cdDie: lines.reduce((s, l) => s + l.qty, 0), versions, latest, current, stage, step,
      needsAction: stage === "receive" || stage === "mapping" || stage === "review" || stage === "revising",
    };
  });
  batches.sort((a, b) => a.id.localeCompare(b.id));
  return { batches, jdps: [...bom.keys()].sort(), cpnMap, canEdit, missing };
}

// ------------------------------------------------------------- writes

async function write(table: TableName, ops: UtOp[], note: string): Promise<void> {
  if (!ops.length) return;
  const out = await api.utBatch(table, ops, false, note);
  if (!out.ok) throw new Error(out.errors.map((e) => e.message).join("; ") || `Could not write ${table}`);
}

export interface EditDraft {
  die?: number | null;
  month?: string | null;
  note?: string;
}

/** Store the AM's changes of one draft version; a row back at its inherited value loses its edit row. */
export async function saveEdits(batch: Batch, v: Version, drafts: Record<string, EditDraft>): Promise<number> {
  const ops: UtOp[] = [];
  for (const a of v.alloc) {
    const d = drafts[a.id];
    if (!d) continue;
    const die = d.die === undefined || d.die === null ? a.die : Math.max(0, Math.round(d.die));
    const month = d.month === undefined || d.month === null || d.month === "" ? a.month : d.month;
    const note = d.note === undefined ? a.note : d.note;
    const key = { Batch: batch.id, JDVersion: v.ver, Line: a.line, SNP: a.snp };
    if (die === a.baseDie && month === a.baseMonth) {
      if (a.ownEdit) ops.push({ op: "delete", key });
      continue;
    }
    // an edit row replaces the inherited one whole, so it carries both values when either differs from the conversion
    ops.push({ op: "upsert", row: { ...key, Die: die === a.die0 ? null : die, Month: month === a.cdMonth ? null : month, Note: note || null } });
  }
  await write("cdjd_edit", ops, `AM edits ${batch.id} v${v.ver}`);
  return ops.length;
}

/** Submit: freeze the rows of the version into cdjd_jd, then mark it Submitted. */
export async function submitVersion(batch: Batch, v: Version, user: string, note: string): Promise<void> {
  const now = new Date();
  // local wall-clock time, as the datetime column shows it
  const stamp = new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 19).replace("T", " ");
  const rows = v.alloc.filter((a) => a.die > 0);
  const ops: UtOp[] = rows.map((a) => ({
    op: "upsert",
    row: { Batch: batch.id, JDVersion: v.ver, Line: a.line, SNP: a.snp, CPN: a.cpn, JDP: a.jdp, TM6: a.tm6, Month: a.month, Die: a.die, Wafers: a.wafers, Edited: a.edited, FrozenAt: stamp },
  }));
  await write("cdjd_jd", ops, `Freeze ${batch.id} v${v.ver}`);
  await write("cdjd_jd_version", [{ op: "upsert", row: { Batch: batch.id, JDVersion: v.ver, Status: "Submitted", SubmittedBy: user, Note: note || v.note || null } }], `Submit ${batch.id} v${v.ver}`);
}

export async function setVersionStatus(batch: Batch, v: Version, status: VersionStatus, user: string): Promise<void> {
  await write("cdjd_jd_version", [{ op: "upsert", row: { Batch: batch.id, JDVersion: v.ver, Status: status, SubmittedBy: status === "Draft" ? null : user } }], `${status} ${batch.id} v${v.ver}`);
}

export async function newVersion(batch: Batch): Promise<number> {
  const ops: UtOp[] = [];
  if (!batch.latest.stored) ops.push({ op: "upsert", row: { Batch: batch.id, JDVersion: 1, Status: batch.latest.status } });
  const ver = batch.latest.ver + 1;
  ops.push({ op: "insert", row: { Batch: batch.id, JDVersion: ver, Status: "Draft" } });
  await write("cdjd_jd_version", ops, `New version ${batch.id} v${ver}`);
  return ver;
}

export async function setUnmappedAction(batch: Batch, action: Batch["unmappedAction"]): Promise<void> {
  await write("cdjd_batch", [{ op: "update", key: { Batch: batch.id }, set: { UnmappedAction: action } }], `Unmapped lines: ${action} ${batch.id}`);
}

export async function addMapping(cpn: string, jdp: string): Promise<void> {
  await write("cdjd_cpn_map", [{ op: "upsert", row: { CPN: cpn, JDP: jdp } }], `Map ${cpn} to ${jdp}`);
}

export async function createBatch(b: { id: string; customer: string; cdVersion: string; note: string }, lines: { cpn: string; month: string; qty: number }[]): Promise<void> {
  await write("cdjd_batch", [{ op: "insert", row: { Batch: b.id, Customer: b.customer, Version: b.cdVersion, UnmappedAction: "Wait", Note: b.note || null } }], `New batch ${b.id}`);
  await write("cdjd_cd", lines.map((l, i) => ({ op: "insert" as const, row: { Batch: b.id, Line: i + 1, CPN: l.cpn, Month: l.month, Qty: l.qty } })), `CD lines ${b.id}`);
  await write("cdjd_jd_version", [{ op: "insert", row: { Batch: b.id, JDVersion: 1, Status: "Draft" } }], `New version ${b.id} v1`);
}

/** Pasted demand: CPN, month (YYYY-MM), die per line, separated by tabs, commas or spaces; a header line is skipped. */
export function parseLines(text: string): { rows: { cpn: string; month: string; qty: number }[]; errors: string[] } {
  const rows: { cpn: string; month: string; qty: number }[] = [];
  const errors: string[] = [];
  text.split(/\r?\n/).forEach((raw, i) => {
    const line = raw.trim();
    if (!line) return;
    const cells = line.split(/\t|,|;|\s{2,}|\s(?=\d{4}[-/]\d{1,2}\b)|(?<=\d{4}[-/]\d{1,2})\s/).map((c) => c.trim()).filter(Boolean);
    if (cells.length < 3) {
      errors.push(`Line ${i + 1}: expected CPN, month, die`);
      return;
    }
    const m = /^(\d{4})[-/](\d{1,2})/.exec(cells[1]);
    const qty = Number(cells[2].replace(/,/g, ""));
    if (!m || !Number.isFinite(qty)) {
      if (i === 0 && !rows.length) return; // header
      errors.push(`Line ${i + 1}: month must be YYYY-MM and die a number`);
      return;
    }
    rows.push({ cpn: cells[0], month: `${m[1]}-${m[2].padStart(2, "0")}`, qty: Math.round(qty) });
  });
  return { rows, errors };
}
