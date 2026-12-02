# Copilot / 其他 AI 助理

先讀 `docs/AI_CONTEXT.md`（專案全貌與歷史緣由：哪些名字和文件是舊的、哪些寫法是刻意的），再讀 repo 根目錄的 `AGENTS.md`：專案說明、四條硬規則、檔案地圖、常見任務做法、讀取順序。規格以 `CONTRACTS.md` 為準。

重點：
- 預設行為不可變（黃金摘要 `tests/golden/`）；增量重算必須等於冷啟動；全域 pass 只寫決策表；開關一律走 `engine/policy.py:resolve()`。
- 測試跑在 `dbsim_test`（`tests/conftest.py` 自動切換）；不要碰正式 `dbsim`、不要寫 `data/*.db`、不要 commit `.env` 或真實料號。
- 改 API 回傳要同步 `CONTRACTS.md`、`web/src/api/types.ts`、測試；前端字串 zh／en 兩份 key 一致。
