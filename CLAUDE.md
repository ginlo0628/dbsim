# CLAUDE.md

先讀 `docs/AI_CONTEXT.md`（專案全貌與歷史緣由），再讀 `AGENTS.md`（專案說明、硬規則、檔案地圖、常見任務做法、讀取順序）。本檔只放 Claude Code 特定事項。

- 規格以 `CONTRACTS.md` 為準；改行為先改規格與測試，再改 code。
- 測試用 repo 內 `.venv\Scripts\python -m pytest`；整套在 16 GB 機器要分批（AGENTS.md §8）。
- 不要寫 `data/*.db`、不要 commit `.env`、不要把真實料號或客戶單號放進任何會進 git 的檔案。
- 改引擎後必跑：`pytest tests/test_pipeline_golden.py tests/test_incremental.py -q`。
- 改前端後必跑：`cd web && npx tsc --noEmit && npx vite build`。
- commit 訊息用繁體中文、一行摘要＋條列變更，版本號照 `docs/CHANGELOG.md` 的慣例（vNN / vNN.M）。
