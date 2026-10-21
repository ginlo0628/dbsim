# UI 風格指南（v20-db.5，2026-10-21）

前端（`web/`）在 2026-10-21 用 [taste-skill](https://github.com/Leonxlnx/taste-skill) 的 app-screen 規則改版。
這份文件記錄「為什麼長這樣」，讓之後改 UI 的人（或 AI）不要把它改回範本長相。契約摘要在 `CONTRACTS.md` §40.2。

## 1. 選的風格與理由

- 風格：**Achromatic ledger**（taste-skill `draw.mjs --app --kind analytics --style achromatic-ledger`，seed 1044422891；sheet 存在 `.taste-skill/direction.json`，不進 git）。
- 理由：規劃人員一整天都在看數字格。介面本身不該搶顏色，顏色要留給資料（缺料紅、遲交燈、圖表主序列）。
- 保留原品牌：`--keep palette,type`。品牌藍 `#0176D3` 退到「資料色」的角色（圖表、網路根節點、join 欄），不再塗在按鈕與導覽上；字型維持系統字（公司內網不能連 Google Fonts）。
- 畫面的「臉」：帳本式藍灰地面 `#F2F4F7`＋線條 Δ 標誌（`BrandMark`，DeltaSim 的 delta），不是彩色方塊裡一個字母。

## 2. 規則（改 UI 前先讀）

| 項目 | 規則 |
|---|---|
| 顏色 | 介面無色；主要按鈕近黑 `#1D1F20`；一個資料色 `#0176D3`；狀態用「淡底＋同色深字」（`--ds-success-soft`／`--ds-success-ink` 等） |
| 表面 | 白卡、1px 邊框、圓角 8；**靜止不帶陰影**（只有 dropdown／popover／modal 浮起） |
| KPI | 一個容器用 1px 直線分格（`.ds-kpis`、`.ds-stats`），數值 26px／400，不是獨立卡片、沒有圖示 |
| 頁首 | 放在地面上：灰字物件名 / 24px h1 / 一句 meta；沒有卡片、沒有圖示方塊 |
| 導覽 | 啟用項目黑字＋2px 黑底線；手機版換行 |
| 表格 | 表頭無底色、灰字 13px/500；數字靠右、tabular-nums；列線 `#F0F1F3` |
| 文字 | 內文 14px/20px；三層灰都 ≥ 4.5:1；AG-Grid 13px（密度是規劃格的需求） |
| 不要 | 漸層、彩色圖示方塊、emoji 當 UI、陰影卡片、藍色主要按鈕、全大寫小標 |

Token 都在 `web/src/styles/slds.css`（`--ds-*`）與 `web/src/app/theme.ts`（AntD／AG-Grid）；改色票只動這兩個檔。

## 3. 怎麼檢查

```powershell
# 1. 裝 skill（一次）：複製 repo 的 skills/taste-skill 到 ~/.claude/skills/design-taste-frontend
# 2. 伺服器在 8030、.env 有 admin 密碼
cd C:\Users\ginlo\dbsim
.\.venv\Scripts\python.exe tools\ui_inspect.py                # 預設 9 個畫面，1440 與 390
.\.venv\Scripts\python.exe tools\ui_inspect.py /app/balance   # 指定畫面
node $HOME\.claude\skills\design-taste-frontend\scripts\lint.mjs --app web\src
```

- 用 PowerShell 跑；Git Bash 會把 `/app/...` 改寫成 Windows 路徑。
- 截圖與 `report.json` 在 `.taste-skill/<out>/<screen>/`（git-ignored）。
- skill 的 `inspect.mjs` 不會登入；`tools/ui_inspect.py` 把 scripts 複製到暫存夾、加一個 `--cookie` 參數後執行，skill 本身不改。

## 4. 已知且刻意保留的 WARN／allow

| 檢查 | 畫面 | 說明 |
|---|---|---|
| `gradient`（allow） | 工作簿、Balance | AG-Grid 釘選欄用「白到白」漸層當不透明層，肉眼是平的；wrapper 預設 `--allow gradient` |
| `numeric-align` | 工作簿 | AG-Grid 內的數字欄已用 `ds-cell-num` 靠右；grid 已標 `data-ui`，檢查器不該再算，剩的是文字欄被誤判 |
| `ragged-row` | 首頁、管理後台 | 兩欄各自依內容長短結束（情境數、工作簿數），不拉高卡片去補白 |
| `below-fold` | 管理後台 Engine | 是給管理員的報表頁，表格本來就長 |
| `hero-void` | 情境清單、儀表板清單 | 清單只有幾列；空白是內容少，不是版面問題 |
| `tiny-text` | BOM × BOP | 流程圖方塊內 10.5–12px 是圖的一部分（`data-ui`） |
| `mono`（lint） | BOM × BOP、管理後台 | 料號／ID 用等寬字是規劃領域慣例，app-screen 規則允許 ID 用 mono |
| `edge-text`（390px，FAIL） | Balance、BOM × BOP | 手機寬度下分段控制與結構樹在卡片內橫向捲動，邊緣仍貼到 6–9px；這兩頁是桌面工具，手機版尚未另排（待辦） |

## 5. 改版前後（2026-10-21，1440px）

| 檢查結果 | 改版前 | 改版後 |
|---|---|---|
| 首頁 | 1 FAIL（按鈕陰影）、2 WARN | 0 FAIL、1 WARN |
| 工作簿清單 | 1 FAIL、1 WARN | 0 FAIL、0 WARN |
| 情境清單 | 1 FAIL、2 WARN | 0 FAIL、1 WARN |
| 管理後台 | 2 FAIL（emoji、text-shadow）、4 WARN | 0 FAIL、3 WARN |
| 登入 | （未量）| 0 FAIL、1 WARN |
| lint（web/src） | 9 FAIL、23 WARN | 0 FAIL、24 WARN |

改版前截圖在 `.taste-skill/before/`、改版後在 `.taste-skill/after/`（本機，不進 git）。

## 6. 圖表（v20-db.6，2026-10-22）

儀表板的 recharts 圖（`web/src/pages/dashboards/widgets/ChartWidget.tsx`）與 KPI 磚照 taste-skill app-screens §6 改：

| 項目 | 規則 |
|---|---|
| 序列色 | `CATEGORICAL`＝資料藍 `#0176D3`、墨 `#1D1F20`、灰 `#8A8F98`、淡藍、深灰、淡灰…；狀態色（綠／橙／紅）不進序列，只給瀑布圖方向與達標率 |
| 格線 | 只有水平（橫條圖只有垂直）、`--ds-line`；沒有 y 軸線，x 軸基線 `--ds-line-strong` 是唯一較重的線 |
| 線 | 2px 直線（`type="linear"`）、沒有點；面積填色 10% |
| 長條 | 方角（`radius={0}`）、最寬 40px |
| 文字 | 刻度 11px 灰；tooltip 白底 1px 邊、無陰影 |
| KPI | 數值 26px／400、標籤 13px `--ds-text2`；儀表（gauge）同 |
| 圖例 | 一個序列不顯示 |
| Treemap | 淡色格子用墨字、深色格子用白字（`inkOn`） |

衍生表追溯圖（`DerivedLineage.tsx`）也是同一套：節點白卡 1px 線、結果表 2px 墨框、連線灰、選中整條鏈變墨色，其餘淡化。
