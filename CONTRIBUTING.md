# 貢獻指南（Contributing to Tela Studio）

完整開發流程、環境需求、測試指令、CI、worktree 協作與安全規則見 [`docs/DEVELOPER_GUIDE.md`](docs/DEVELOPER_GUIDE.md)。本檔只列最重要的規則。

## 基本規則

1. **Base branch 是 `main`**：開分支前先 `git fetch origin main`；以最新 `origin/main` 為基礎；PR 用 `--base main`，不要自行 merge（由 coordinator／owner 決定）。
2. **先讀文件**：設計基線 [`docs/tela-h3-development-plan.md`](docs/tela-h3-development-plan.md)（v4.7）、實作現況 [`docs/IMPLEMENTATION_STATUS.md`](docs/IMPLEMENTATION_STATUS.md)、API／MCP [`docs/API_AND_MCP.md`](docs/API_AND_MCP.md)、Windows 運維 [`docs/OPERATIONS-P-WORKBENCH.md`](docs/OPERATIONS-P-WORKBENCH.md)。功能狀態以實際程式為準，不誇大、不宣稱未實作的功能。
3. **只改自己負責的範圍**：不同 worker 在各自 worktree／分支工作；只 commit 自己負責的檔案，避免覆蓋其他 worker 的變更。文件工作（agent-b）只改 `README.md`、`docs/**`、`CONTRIBUTING.md`（必要時 `frontend/README.md` 做文件準確性修正）；`docs/tela-h3-development-plan.md` 與拓撲 HTML 不刪、不大幅改寫（可補連結／狀態導註）。
4. **本機驗證後再送 PR**：
   - 後端：`cd backend && python -m pip install -e ".[test,mcp]" && python -m ruff check . && python -m compileall -q app tests && python -m pytest -q`（或 `scripts/ci/run_backend_tests.sh`）。
   - 前端：`cd frontend && npm ci && npm run typecheck && npm run build && npm run smoke`（或 `scripts/ci/run_frontend_build.sh`）。
   - Windows 腳本：保留 UTF-8 with BOM；本機可用 PowerShell Parser 檢查語法，CI `windows-scripts` job 也會檢查。
   - 文件：檢查本地相對連結存在、文件中的端點／檔案／指令在 repo 真實存在。
5. **CI**（`.github/workflows/ci.yml`）：`backend`（Python 3.12：`ruff check .` gating lint＋ffmpeg＋compileall＋pytest）、`frontend`（Node 22：npm ci＋build）、`detect-windows-scripts`＋`windows-scripts`（PowerShell 語法＋YAML）。沒有 coverage 上傳／Windows backend 測試；仍請維持既有風格（PEP 8、型別註記、Pydantic `extra="forbid"`）。
6. **絕對禁止提交**：密鑰（token、PAT、SSH key、密碼、憑證）、`.env`、`.venv`、`node_modules`、`dist`、DB、模型權重、大型素材、快取。只放 placeholder 與 `.env.example`。
7. **`P:` 零 `C:`（Windows）**：所有暫存、快取、模型、輸出、log、DB 都在 `<tela-root>`；`C:` 只當唯讀來源／OS。任何 Windows 指令先 `. '<tela-root>\scripts\windows\env.ps1'`；不得改系統環境變數／登錄檔／ACL／排程，除非任務明確授權。
8. **人審與合規**：Q0–Q3／Q1a 的人工關卡不可繞過；VLM 只能是 shadow；聲音克隆／配音需有效同意（`consent_hash`＋`consent_scope`＋`expires_at`）並走 approval；外部 provider／VLM 外送需白名單與預算（預設 `local_only`）；配樂／音效預設 `unverified`，未驗證不可交付。
9. **不確定就誠實標示**：真實 adapter／tela render／Windows 行為尚未驗證時，保留 `unknown`／fake 標示與測試，不要假裝成功；把新發現的程式／文件不一致記錄在 PR 與 `docs/IMPLEMENTATION_STATUS.md`。
10. **真實 adapter 預設仍 mock**：音訊／TTS／music／voice／training 的 `http`／`command` adapter 只在明確 env 啟用；測試不得連真網路／GPU／模型；新增 adapter 要保留結構化錯誤、外送封鎖、secret 去敏與 approval／consent gate（見 `docs/OPERATIONS-P-WORKBENCH.md` §3.3、`docs/DEVELOPER_GUIDE.md` §8）。

## 本機克隆的定位（Mac 等非生產主機）

Production 主機是 Windows `gpu-host`（`<tela-root>`）。Mac 等其他主機上的克隆（如 `/home/user/Desktop/AGENT_A/tela-studio`）只作**審核、文件與協作**用途：

- 審核與判斷一律以 `origin/main` 為基線；開工先 `git fetch origin` 確認不落後（本地 `main` 落後時 `git merge --ff-only origin/main` 同步）。
- 不得在克隆中積累密鑰、模型權重、大型素材或 DB；不在克隆上跑 production 服務。
- 克隆內可能有 linked worktree（`p13-crosscheck/`、`p13-remediation/`、`tela-deploy-recon/`、`tela-gui-resolve/` 之類目錄）：目錄名**未必**等於分支名（例如 `p13-remediation/` 檢出的是 `SunvidWong/acceptance-p1-3`），對位前先用 `git worktree list` 確認；這些目錄屬本地排版，應加入 `.git/info/exclude`（或等效方式）避免 `git add -A` 誤提交。

## PR 檢查清單

- [ ] 分支 base 是 `main`，沒有帶入無關檔案或 secrets／大檔
- [ ] 後端／前端／文件相關測試或檢查已在本機跑過（列出結果）
- [ ] 新端點有 scope、冪等／樂觀鎖慣例、錯誤碼與測試；有 MCP 對應時已同步 `rest_specs.py`
- [ ] 文件已更新：`docs/API_AND_MCP.md`、`docs/IMPLEMENTATION_STATUS.md`、相關 README（視變更範圍）
- [ ] Windows 腳本為 UTF-8 with BOM，未新增寫 `C:` 行為
- [ ] PR 標題與描述清楚列出變更、驗證結果與仍待處理項目

## 回報格式（worker／PR）

- Branch、commit SHA、PR URL
- 新增／修改檔案清單
- 驗證結果（指令、測試數、連結／路由檢查）
- 仍 mock／限制／待Owner決策清單
- 發現但未改的程式／文件不一致
