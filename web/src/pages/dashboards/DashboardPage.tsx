/* A dashboard: tiles on a 12-column grid, each showing one worksheet over
 * the current scenario (CONTRACTS.md §38, §40.1). "Edit layout" works on a
 * local copy of the tiles and "Done" saves it. Only the owner (or an admin)
 * can change the layout; everyone else gets "Save as my copy".
 */
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Alert, App as AntApp, Button, Spin, Tooltip } from "antd";
import { ReloadOutlined } from "@ant-design/icons";
import { errorText, type Tile, type Worksheet } from "../../api";
import { scenarioLabel, useScenario } from "../../app/scenario";
import { Card, EmptyState, PageHeader } from "../../components";
import BalanceSheet from "../workbooks/BalanceSheet";
import BomSheet from "../workbooks/BomSheet";
import CrosstabSheet from "../workbooks/CrosstabSheet";
import DataGridSheet from "../workbooks/DataGridSheet";
import NetworkSheet from "../workbooks/NetworkSheet";
import PivotSheet from "../workbooks/PivotSheet";
import SheetEditor from "../workbooks/SheetEditor";
import SqlSheet from "../workbooks/SqlSheet";
import { ContainerSettingsModal, SharedNote, useCanManage, worksheetCopy } from "../workbooks/WorkbookPage";
import { balanceLevelText, kindLabel, sheetKind, sheetSummary, tableLabel, useTables, useWorkbooks, vizLabel } from "../workbooks/useWorkbooks";
import { AddTileModal, TILE_H, TILE_W, TileToolbar } from "./DashboardEditor";
import ChartWidget from "./widgets/ChartWidget";
import KpiWidget from "./widgets/KpiWidget";
import TableWidget from "./widgets/TableWidget";
import "../workbooks/workbooks.css";

function clampTile(t: Tile): Tile {
  return {
    ...t,
    w: Math.max(TILE_W.min, Math.min(TILE_W.max, Math.round(t.w || TILE_W.def))),
    h: Math.max(TILE_H.min, Math.min(TILE_H.max, Math.round(t.h || TILE_H.def))),
  };
}

interface BodyProps {
  ws: Worksheet | undefined;
  sid: string;
  isBase: boolean;
  version: number;
  refreshKey: string;
}

function TileBody({ ws, sid, isBase, version, refreshKey }: BodyProps) {
  const { t } = useTranslation("workbooks");
  if (!ws) return <div className="ds-widget-msg">{t("dashboard.tileMissing")}</div>;
  switch (sheetKind(ws)) {
    case "pivot":
      return <PivotSheet ws={ws} sid={sid} isBase={isBase} version={version} refreshKey={refreshKey} compact />;
    case "crosstab":
      return <CrosstabSheet ws={ws} sid={sid} version={version} refreshKey={refreshKey} compact />;
    case "network":
      return <NetworkSheet ws={ws} sid={sid} version={version} refreshKey={refreshKey} compact />;
    case "bom":
      return <BomSheet ws={ws} sid={sid} version={version} refreshKey={refreshKey} compact />;
    case "balance":
      return <BalanceSheet ws={ws} sid={sid} version={version} refreshKey={refreshKey} isBase={isBase} compact />;
    // §77.6: a read-only compact grid; a SQL sheet draws its own layout (table / chart / KPI / pivot)
    case "datagrid":
      return <DataGridSheet ws={ws} refreshKey={refreshKey} compact />;
    case "sql":
      return <SqlSheet ws={ws} version={version} refreshKey={refreshKey} compact />;
    default:
      break;
  }
  // §68.3: kpi keeps its own tile, "table" (or no viz) is a grid, every chart viz goes to ChartWidget
  switch (ws.viz ?? "table") {
    case "kpi":
      return <KpiWidget ws={ws} sid={sid} refreshKey={refreshKey} />;
    case "table":
      return <TableWidget ws={ws} sid={sid} refreshKey={refreshKey} />;
    default:
      return <ChartWidget ws={ws} sid={sid} refreshKey={refreshKey} />;
  }
}

export default function DashboardPage() {
  const { t } = useTranslation("workbooks");
  const { id = "" } = useParams();
  const nav = useNavigate();
  const { message } = AntApp.useApp();
  const { sid, current, isBase, version } = useScenario();
  const wbs = useWorkbooks();
  const tables = useTables(sid);
  const wb = wbs.byId(id);
  const canManage = useCanManage(wb?.owner);

  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<Tile[]>([]);
  const [reload, setReload] = useState(0);
  const [busy, setBusy] = useState(false);
  const [copying, setCopying] = useState(false);
  const [addOpen, setAddOpen] = useState(false);
  const [editorOpen, setEditorOpen] = useState(false);
  const [editorWs, setEditorWs] = useState<Worksheet | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);

  const tiles: Tile[] = editing ? draft : wb?.tiles ?? [];
  const refreshKey = `${version}:${reload}`;

  const startEdit = () => {
    setDraft((wb?.tiles ?? []).map(clampTile));
    setEditing(true);
  };

  const finish = async () => {
    if (!wb) return;
    setBusy(true);
    try {
      await wbs.saveWorkbook({ ...wb, tiles: draft.map(clampTile) });
      setEditing(false);
      message.success(t("dashboard.layoutSaved"));
    } catch (e) {
      message.error(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  const addTile = async (tile0: Tile) => {
    const tile = clampTile(tile0);
    if (editing) {
      setDraft((d) => [...d, tile]);
      return;
    }
    if (!wb) return;
    try {
      await wbs.saveWorkbook({ ...wb, tiles: [...(wb.tiles ?? []), tile] });
      message.success(t("dashboard.tileAdded"));
    } catch (e) {
      message.error(errorText(e));
    }
  };

  const patchTile = (i: number, p: Partial<Tile>) => setDraft((d) => d.map((tile, j) => (j === i ? clampTile({ ...tile, ...p }) : tile)));
  const moveTile = (i: number, dir: -1 | 1) =>
    setDraft((d) => {
      const j = i + dir;
      if (j < 0 || j >= d.length) return d;
      const n = [...d];
      [n[i], n[j]] = [n[j], n[i]];
      return n;
    });
  const removeTile = (i: number) => setDraft((d) => d.filter((_, j) => j !== i));

  const openNewSheet = () => {
    setEditorWs(null);
    setEditorOpen(true);
  };

  // "Save as": copy every worksheet the tiles use (once each), then a dashboard
  // whose tiles point at the copies — nothing is shared with the original
  const saveAs = async () => {
    if (!wb) return;
    const copies = new Map<string, string>();
    const newTiles: Tile[] = [];
    for (const tile of wb.tiles ?? []) {
      const ws = wbs.worksheetById(tile.worksheet);
      if (!ws) continue;
      let nid = copies.get(ws.id);
      if (!nid) {
        nid = (await wbs.saveWorksheet(worksheetCopy(ws))).id;
        copies.set(ws.id, nid);
      }
      newTiles.push({ ...tile, worksheet: nid });
    }
    const name = t("page.copyName", { name: wb.name });
    const nwb = await wbs.saveWorkbook({ kind: "dashboard", name, description: wb.description ?? "", tiles: newTiles });
    message.success(t("page.savedAs", { name }));
    nav(`/dashboards/${nwb.id}`);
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

  /** tile subtitle: "Bar chart · Shortages" — the registry's label when we have it */
  const tileKind = (ws: Worksheet) => {
    const meta = tables?.tables.find((tb) => tb.name === ws.source);
    const src = meta ? tableLabel(meta) : ws.source;
    switch (sheetKind(ws)) {
      case "pivot":
        return kindLabel("pivot");
      case "network":
        return `${kindLabel("network")}${ws.network?.part ? ` · ${ws.network.part}` : ""}`;
      case "bom":
        return `${kindLabel("bom")}${ws.bom?.part ? ` · ${ws.bom.part}` : ""}`;
      case "balance":
        return `${kindLabel("balance")} · ${balanceLevelText(ws.balance?.level)}`;
      case "crosstab":
        return `${kindLabel("crosstab")}${src ? ` · ${src}` : ""}`;
      case "datagrid":
      case "sql":
        return sheetSummary(ws);
      default:
        return `${vizLabel(ws.viz)}${src ? ` · ${src}` : ""}`;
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
            title={t("page.notFound.dashboard.title")}
            text={t("page.notFound.dashboard.text")}
            action={
              <Link to="/dashboards">
                <Button>{t("page.notFound.dashboard.back")}</Button>
              </Link>
            }
          />
        </Card>
      </div>
    );
  }

  return (
    <div className="ds-page ds-page--fluid">
      <PageHeader
        kind="dashboard"
        object={t("Nouns.dashboard")}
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
            <Tooltip title={t("dashboard.refreshTip")}>
              <Button icon={<ReloadOutlined />} onClick={() => setReload((n) => n + 1)} aria-label={t("dashboard.refresh")}>
                {t("dashboard.refresh")}
              </Button>
            </Tooltip>
            {!canManage ? (
              <Tooltip title={t("page.saveAsMineTip.dashboard")}>
                <Button type="primary" onClick={saveAsMine} loading={copying}>
                  {t("dashboard.saveAsMine")}
                </Button>
              </Tooltip>
            ) : editing ? (
              <>
                <Button onClick={() => setAddOpen(true)}>{t("dashboard.addTile")}</Button>
                <Button onClick={() => setEditing(false)} disabled={busy}>
                  {t("dashboard.cancel")}
                </Button>
                <Button type="primary" onClick={finish} loading={busy}>
                  {t("dashboard.done")}
                </Button>
              </>
            ) : (
              <>
                <Button onClick={() => setAddOpen(true)}>{t("dashboard.addTile")}</Button>
                <Button onClick={() => setSettingsOpen(true)}>{t("dashboard.settings")}</Button>
                <Button onClick={startEdit}>{t("dashboard.editLayout")}</Button>
              </>
            )}
          </>
        }
      />

      {editing ? <Alert type="info" showIcon style={{ marginBottom: 12 }} message={t("dashboard.editBanner")} /> : null}

      {tiles.length === 0 ? (
        <Card>
          <EmptyState
            title={t("dashboard.emptyTitle")}
            text={canManage ? t("dashboard.emptyTextOwner") : t("dashboard.emptyTextShared")}
            action={
              canManage ? (
                <Button type="primary" onClick={() => setAddOpen(true)}>
                  {t("dashboard.addTile")}
                </Button>
              ) : undefined
            }
          />
        </Card>
      ) : (
        <div className="ds-dash">
          {tiles.map((tile, i) => {
            const ws = wbs.worksheetById(tile.worksheet);
            return (
              <Card
                key={`${tile.worksheet}-${i}`}
                className="ds-dash__tile"
                flush
                title={tile.title ?? ws?.name ?? t("dashboard.missingSheet")}
                extra={ws ? <span className="ds-tile-kind">{tileKind(ws)}</span> : null}
                style={{ gridColumn: `span ${tile.w}`, gridRow: `span ${tile.h}` }}
              >
                {editing ? (
                  <TileToolbar
                    tile={tile}
                    index={i}
                    count={tiles.length}
                    worksheets={wbs.worksheets}
                    onChange={(p) => patchTile(i, p)}
                    onMove={(dir) => moveTile(i, dir)}
                    onRemove={() => removeTile(i)}
                  />
                ) : null}
                <div className="ds-tile-body" data-ui="">
                  <TileBody ws={ws} sid={sid} isBase={isBase} version={version} refreshKey={refreshKey} />
                </div>
              </Card>
            );
          })}
        </div>
      )}

      <AddTileModal
        open={addOpen}
        worksheets={wbs.worksheets}
        onClose={() => setAddOpen(false)}
        onAdd={addTile}
        onCreateNew={openNewSheet}
      />
      <SheetEditor
        open={editorOpen}
        ws={editorWs}
        tables={tables}
        onClose={() => setEditorOpen(false)}
        onSaved={async (saved, isNew) => {
          if (isNew) await addTile({ worksheet: saved.id, w: TILE_W.def, h: TILE_H.def });
        }}
      />
      <ContainerSettingsModal open={settingsOpen} wb={wb} kind="dashboard" onClose={() => setSettingsOpen(false)} onSaveAs={saveAs} />
    </div>
  );
}
