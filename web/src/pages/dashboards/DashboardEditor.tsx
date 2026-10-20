/* Dashboard layout editing: the "Add tile" modal and the per-tile toolbar
 * shown in edit-layout mode (width, height, worksheet binding, order, remove). */
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Divider, Input, InputNumber, Modal, Select, Tooltip } from "antd";
import { ArrowDownOutlined, ArrowUpOutlined, DeleteOutlined } from "@ant-design/icons";
import type { Tile, Worksheet } from "../../api";
import { compareNames, sheetSummary } from "../workbooks/useWorkbooks";
import "../workbooks/workbooks.css";

export const TILE_W = { min: 1, max: 12, def: 4 };
export const TILE_H = { min: 1, max: 6, def: 2 };

export function worksheetOptions(worksheets: Worksheet[]) {
  return [...worksheets]
    .sort((a, b) => compareNames(a.name, b.name))
    .map((w) => ({
      value: w.id,
      label: (
        <span>
          {w.name} <span className="muted">· {sheetSummary(w)}</span>
        </span>
      ),
      search: `${w.name} ${sheetSummary(w)}`.toLowerCase(),
    }));
}

// ------------------------------------------------------------- add tile

interface AddProps {
  open: boolean;
  worksheets: Worksheet[];
  onClose: () => void;
  onAdd: (tile: Tile) => void | Promise<void>;
  /** opens the sheet editor; the new worksheet becomes a tile when saved */
  onCreateNew: () => void;
}

export function AddTileModal({ open, worksheets, onClose, onAdd, onCreateNew }: AddProps) {
  const { t } = useTranslation("workbooks");
  const [wsId, setWsId] = useState<string | undefined>(undefined);
  const [w, setW] = useState(TILE_W.def);
  const [h, setH] = useState(TILE_H.def);
  const [title, setTitle] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (open) {
      setWsId(undefined);
      setW(TILE_W.def);
      setH(TILE_H.def);
      setTitle("");
    }
  }, [open]);

  const ok = async () => {
    if (!wsId) return;
    setBusy(true);
    try {
      const tile: Tile = { worksheet: wsId, w, h };
      if (title.trim()) tile.title = title.trim();
      await onAdd(tile);
      onClose();
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      title={t("dashboard.addModal.title")}
      open={open}
      onOk={ok}
      onCancel={onClose}
      okText={t("dashboard.addModal.add")}
      cancelText={t("dashboard.addModal.cancel")}
      okButtonProps={{ disabled: !wsId }}
      confirmLoading={busy}
      destroyOnClose
    >
      <div className="ds-form-hint" style={{ marginTop: 8 }}>
        {t("dashboard.addModal.hint")}
      </div>
      <div style={{ display: "grid", gap: 12 }}>
        <label>
          <div className="muted" style={{ marginBottom: 4 }}>
            {t("dashboard.addModal.worksheet")}
          </div>
          <Select
            showSearch
            optionFilterProp="search"
            placeholder={t("dashboard.addModal.pick")}
            value={wsId}
            options={worksheetOptions(worksheets)}
            onChange={setWsId}
            style={{ width: "100%" }}
          />
        </label>
        <div style={{ display: "flex", gap: 12 }}>
          <label>
            <div className="muted" style={{ marginBottom: 4 }}>
              {t("dashboard.addModal.w")}
            </div>
            <InputNumber min={TILE_W.min} max={TILE_W.max} value={w} onChange={(v) => setW(v ?? TILE_W.def)} style={{ width: 110 }} />
          </label>
          <label>
            <div className="muted" style={{ marginBottom: 4 }}>
              {t("dashboard.addModal.h")}
            </div>
            <InputNumber min={TILE_H.min} max={TILE_H.max} value={h} onChange={(v) => setH(v ?? TILE_H.def)} style={{ width: 110 }} />
          </label>
          <label style={{ flex: 1 }}>
            <div className="muted" style={{ marginBottom: 4 }}>
              {t("dashboard.addModal.titleOpt")}
            </div>
            <Input value={title} onChange={(e) => setTitle(e.target.value)} placeholder={t("dashboard.addModal.titlePlaceholder")} maxLength={60} />
          </label>
        </div>
      </div>
      <Divider plain style={{ margin: "16px 0 8px" }}>
        {t("dashboard.addModal.or")}
      </Divider>
      <Button
        block
        onClick={() => {
          onClose();
          onCreateNew();
        }}
      >
        {t("dashboard.addModal.createNew")}
      </Button>
    </Modal>
  );
}

// --------------------------------------------------------- tile toolbar

interface ToolbarProps {
  tile: Tile;
  index: number;
  count: number;
  worksheets: Worksheet[];
  onChange: (patch: Partial<Tile>) => void;
  onMove: (dir: -1 | 1) => void;
  onRemove: () => void;
}

export function TileToolbar({ tile, index, count, worksheets, onChange, onMove, onRemove }: ToolbarProps) {
  const { t } = useTranslation("workbooks");
  return (
    <div className="ds-tile-tools">
      <span>{t("dashboard.tools.w")}</span>
      <InputNumber size="small" min={TILE_W.min} max={TILE_W.max} value={tile.w} onChange={(v) => onChange({ w: v ?? tile.w })} style={{ width: 60 }} />
      <span>{t("dashboard.tools.h")}</span>
      <InputNumber size="small" min={TILE_H.min} max={TILE_H.max} value={tile.h} onChange={(v) => onChange({ h: v ?? tile.h })} style={{ width: 60 }} />
      <Select
        size="small"
        showSearch
        optionFilterProp="search"
        value={tile.worksheet}
        options={worksheetOptions(worksheets)}
        onChange={(v) => onChange({ worksheet: v })}
        style={{ minWidth: 160, flex: 1 }}
        popupMatchSelectWidth={false}
        title={t("dashboard.tools.swap")}
      />
      <Tooltip title={t("dashboard.tools.up")}>
        <Button size="small" icon={<ArrowUpOutlined />} disabled={index === 0} onClick={() => onMove(-1)} aria-label={t("dashboard.tools.up")} />
      </Tooltip>
      <Tooltip title={t("dashboard.tools.down")}>
        <Button size="small" icon={<ArrowDownOutlined />} disabled={index >= count - 1} onClick={() => onMove(1)} aria-label={t("dashboard.tools.down")} />
      </Tooltip>
      <Tooltip title={t("dashboard.tools.remove")}>
        <Button size="small" danger icon={<DeleteOutlined />} onClick={onRemove} aria-label={t("dashboard.tools.removeAria")} />
      </Tooltip>
    </div>
  );
}
