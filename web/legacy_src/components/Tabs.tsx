/* Multi-tab workspace. The planning grid is the one tab that cannot be
 * closed; the PoC pages ride along as same-origin iframes so the data
 * browser, workbook and architecture page keep working unchanged. */
import { useState, type ReactNode } from "react";
import { Button, Dropdown, Tabs as AntTabs, Tooltip } from "antd";

interface TabSpec {
  key: string;
  label: string;
  closable: boolean;
  src?: string;
}

const SPECS: TabSpec[] = [
  { key: "grid", label: "規劃表", closable: false },
  { key: "workbook", label: "工作簿", closable: true, src: "/workbook" },
  { key: "data", label: "資料瀏覽", closable: true, src: "/data" },
  { key: "arch", label: "技術架構", closable: true, src: "/arch" },
];

export function Workspace({ grid }: { grid: ReactNode }) {
  const [open, setOpen] = useState<string[]>(SPECS.map((s) => s.key));
  const [active, setActive] = useState("grid");

  const items = open.map((k) => {
    const s = SPECS.find((x) => x.key === k)!;
    return {
      key: s.key,
      label: s.label,
      closable: s.closable,
      children: s.src ? <iframe className="pane-iframe" src={s.src} title={s.label} /> : grid,
    };
  });
  const closed = SPECS.filter((s) => !open.includes(s.key));

  const onEdit = (target: React.MouseEvent | React.KeyboardEvent | string, action: "add" | "remove") => {
    if (action !== "remove" || typeof target !== "string") return;
    setOpen((o) => o.filter((k) => k !== target));
    if (active === target) setActive("grid");
  };

  const reopen = (key: string) => {
    setOpen((o) => (o.includes(key) ? o : [...o, key]));
    setActive(key);
  };

  return (
    <div className="workspace">
      <AntTabs
        type="editable-card"
        hideAdd
        size="small"
        items={items}
        activeKey={active}
        onChange={setActive}
        onEdit={onEdit}
        tabBarExtraContent={{
          right: (
            <Dropdown
              disabled={closed.length === 0}
              trigger={["click"]}
              menu={{
                items: closed.map((s) => ({ key: s.key, label: s.label })),
                onClick: ({ key }) => reopen(key),
              }}
            >
              <Tooltip title={closed.length ? "開啟已關閉的頁籤" : "所有頁籤都已開啟"}>
                <Button size="small" type="text" aria-label="開啟頁籤" style={{ fontWeight: 700, marginRight: 4 }}>
                  ＋
                </Button>
              </Tooltip>
            </Dropdown>
          ),
        }}
      />
    </div>
  );
}
