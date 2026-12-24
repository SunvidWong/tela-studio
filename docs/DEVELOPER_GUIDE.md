# Tela Studio 開發指南（Developer Guide）

本指南給在 repo 內開發、測試、送 PR、以及在 Windows 主機部署的工程師與 agent worker。設計規格見 [`tela-h3-development-plan.md`](tela-h3-development-plan.md)；完成度見 [`IMPLEMENTATION_STATUS.md`](IMPLEMENTATION_STATUS.md)；API 見 [`API_AND_MCP.md`](API_AND_MCP.md)；Windows 運維見 [`OPERATIONS-P-WORKBENCH.md`](OPERATIONS-P-WORKBENCH.md)。

## 1. 環境需求

| 工具 | 版本 | 備註 |
| --- | --- | --- |
| Python | ≥ 3.12（CI 用 3.12；gpu-host venv 為 3.14.7） | `backend/pyproject.toml` `requires-python = ">=3.12"` |
| Node.js | ≥ 20.19（CI 用 22；本機／主機實測 v24.x） | Vite 7 需求 |
| ffmpeg／ffprobe | 選配（delivery 真實媒體與 Q1／Q1a 檢查需要） | CI backend job 會安裝 ffmpeg＋`fonts-dejavu-core`；本機沒有 ffmpeg 時相關測試走 mock／structured unavailable |
| `gh` CLI | 選配（建立 PR） | 需已登入且有 repo 權限 |

後端不需要 GPU、tela、Ollama 或網路即可開發與跑測試（全部 mock／fake）。

## 2. 本地開發流程

### 2.1 後端（FastAPI + SQLite）

```bash
cd backend
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[test,mcp]"   # test: pytest/pytest-asyncio/pytest-cov；mcp: mcp>=2,<3（完整支援）
python -m compileall -q app tests
python -m pytest -q
```

- 單一測試檔／關鍵字：`python -m pytest tests/test_delivery_deliver.py -q`、`python -m pytest -k "mcp and tools" -q`。
- 測試設定在 `backend/pyproject.toml`：`pythonpath = ["."]`、`testpaths = ["tests"]`、`asyncio_mode = "auto"`、`asyncio_default_fixture_loop_scope = "function"`。
- 覆蓋率（可選、CI 目前不上傳）：`python -m pytest --cov=app --cov-report=term-missing`（`pytest-cov` 已列在 `test` extras）。
- 啟服務（本機）：

  ```bash
  TELA_DATA_ROOT=/tmp/tela-data python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
  ```

  - 預設 port **8000**（`TELA_PORT` 可改）；`TELA_DATA_ROOT` 在 Windows 預設 `<tela-root>`，其他 OS 預設 `~/.tela`；`C:` 會被 `Settings.data_root` validator 拒絕。
  - `/api/v1/health` 免認證；其他端點要 `Authorization: Bearer`。本機開發可先用 `app.core.auth.provision(db, agent, scopes, deliver, series=None)` 發一把 key，或帶 admin token 打 `POST /api/v1/api-keys`（admin 僅限 `127.0.0.1`／`::1`）。
  - FastAPI 預設 `/docs`、`/openapi.json` 可直接看路由。
  - 後端同源提供建置好的前端：`GET`/`HEAD` `/`、`/index.html`、`/assets/*`、`/icons/*`、`/sw.js`、`/manifest.webmanifest`（dist 預設找 `<data_root>/app/frontend/dist` 或 repo 根 `frontend/dist`，可用 `TELA_FRONTEND_DIST` 覆寫；固定 MIME 表避免 Windows 登錄檔把 `.js` 判成 `text/plain`；未建置時回 503 `frontend_not_built` 並附 `npm run build` hint（不含絕對路徑），`/api/*`／`/docs`／`/openapi.json` 不受影響）。

- MCP 相關測試：`python -m pytest tests/test_mcp_*.py -q`；MCP server 本機啟動見 `backend/app/mcp_server/README.md`（`TELA_STUDIO_API_URL` 預設已對齊後端 `Settings.port` 8000，可用 env 或 `--base-url` 覆寫）。
- 測試規模（`main` @ `e682e0e`）：`backend/tests` 86 個測試檔、741 個 `def test_` 函式；W5 adapter 本機（macOS Python 3.12 venv）紀錄 785 passed（驗收 2026-12-20 於 macOS Python 3.15.2 獨立實跑 785 passed in 96.01s），Windows 真機最新紀錄為 `main` @ `e682e0e` **783 passed, 2 skipped in 212.48s**（驗收獨立重跑 783 passed, 2 skipped in 214.54s；見 `scripts/windows/DEPLOY-VERIFY-FINAL.md` §W5）。W5 音訊／訓練真實 adapter 測試全部使用 `httpx.MockTransport`／注入 runner／假 subprocess，不發真網路、不佔 GPU、不需要模型。

### 2.2 前端（React + Vite + TypeScript）

```bash
cd frontend
npm ci
npm run dev          # http://127.0.0.1:5173；/api proxy → http://127.0.0.1:8000
npm run typecheck    # tsc --noEmit -p tsconfig.json
npm run build        # tsc --noEmit + vite build → dist/
npm run smoke        # node scripts/smoke-ssr.mjs：SSR 冒煙，不發真 HTTP
```

- `dist/` 由後端同源提供（`uvicorn app.main:app` 後 `GET`/`HEAD` `/` 即前端頁面）；部署時 `deploy-app.ps1 -BuildFrontend` 會在 staging 先建置成功才替換 `<tela-root>\app`（失敗不動 Target），或手動 `npm ci && npm run build`。hashed `/assets/*` 設 immutable、`index.html`／`sw.js` 設 no-cache；已知副檔名用固定 MIME 表。
- 環境變數（複製 `frontend/.env.example` 為 `.env.local`，不提交；`.gitignore` 只放行 `.env.example`）：`VITE_API_MODE=mock|live`、`VITE_API_BASE_URL=/api/v1`、`VITE_TELA_TOKEN`（placeholder）、選填 `VITE_BACKEND_TARGET`／`TELA_PORT` 調 proxy。
- npm 快取權限問題時：`NPM_CONFIG_CACHE=/tmp/tela-npm-cache npm ci`。
- 前端沒有 router／UI library／圖表 library；樣式沿用 `src/styles.css`；live 頁面在 `src/pages/live/*`、API client 在 `src/lib/api.ts`、型別在 `src/lib/backendTypes.ts`、mock 在 `src/lib/mock.ts`。
- 新增／修改 live 頁面時請同步：`backendTypes.ts` 型別、`api.ts`（`TelaApiClient`／`MockTelaApi`／`HttpTelaApi`）、`frontend/README.md` 的端點與仍 mock 清單、`smoke.tsx`／`smoke-ssr.mjs` 的形狀檢查。
- **測試現況**：前端目前只有 `npm run typecheck`（`tsc --noEmit`）、`npm run build`（tsc＋Vite）與 `npm run smoke`（Vite SSR＋mock 形狀＋fake fetch，0 次真 HTTP）；**尚無真實瀏覽器 E2E／Playwright（或 Cypress）測試**，也未在 CI 建 E2E job；live 與後端的整合僅由型別檢查、SSR 冒煙與後端 pytest 間接覆蓋。

### 2.3 lint／格式現況

- CI 已有 ruff gating lint job（PR #39）：`ruff==0.17.8` 列入 `backend/pyproject.toml` `test` extra，CI 與 `scripts/ci/run_backend_tests.sh` 執行 `cd backend && python -m ruff check .`，必須維持 0 issues（設定見 `pyproject.toml` `[tool.ruff]`／`[tool.ruff.lint]` 與 `scripts/ci/README.md`）。新增程式請維持既有風格（PEP 8、型別註記、模組 docstring、Pydantic `extra="forbid"`、明確錯誤碼）。
- 前端只有 `tsc --noEmit`（型別檢查）與 Vite build，沒有 ESLint／Prettier 設定。
- 憑據掃描：`python scripts/secret_scan.py --scope tracked --no-local-env`（CI `secret-scan` job；規則／白名單見 [`SECRET_SCAN.md`](SECRET_SCAN.md)）。新功能設計見 [`PROJECT_HEALTH.md`](PROJECT_HEALTH.md) 與 [`PROVIDER_SETUP_WIZARD.md`](PROVIDER_SETUP_WIZARD.md)。

### 2.4 文件與連結檢查

- 本專案文件（`README.md`、`docs/**`）修改後，請以簡單腳本檢查所有本地相對 markdown 連結是否存在，並確認文件中提到的端點／檔案／指令在 repo 真實存在（例如用 grep 對 `backend/app/**` 的 router 裝飾器與 `scripts/windows/*.ps1`）。範例（暫存，不提交）：

  ```python
  import pathlib, re
  root = pathlib.Path('.')
  missing = []
  for md in [root/'README.md', *sorted((root/'docs').glob('*.md'))]:
      for label, target in re.findall(r'\[([^\]]+)\]\(([^)#]+)(?:#[^)]*)?\)', md.read_text(encoding='utf8')):
          if target.startswith(('http://', 'https://', 'mailto:')):
              continue
          if not (md.parent / target).exists():
              missing.append((str(md), target))
  print('missing:', missing)
  ```

- 避免在文件中宣稱未實作的功能；仍 mock／P1／未驗證的項目要標明，並更新 [`IMPLEMENTATION_STATUS.md`](IMPLEMENTATION_STATUS.md)。

## 3. 分支、PR 與 CI

- **Base branch**：`main`。工作分支命名沿用 `SunvidWong/<worker>-<scope>`（例：`SunvidWong/w5-adapters`、`SunvidWong/w5-m0-cleanup`、`SunvidWong/w5-final-report`）。
- **同步**：開工前 `git fetch origin main`；以最新 `origin/main` 為基礎（目前基準 `e682e0e`，已含 PR #40–#45 與更早 PR #32–#39）。若在 worktree 工作，記得 worktree 共用同一個 `.git`，fetch 需要對 repo `.git` 目錄的寫入權限。
- **Commit**：只 commit 自己負責的檔案；禁止提交 secrets／`.env`／快取／`.venv`／`node_modules`／`dist`／DB／模型／大型媒體（`.gitignore` 已排除大部分）。commit message 用英文祈使句（例：`W4 Docs: README, operations handbook, API/MCP guide, implementation status & developer guide`）。若 git 因 email 被拒，設定 noreply email 後重試（不要改全域 git 設定，若需要可只在該 repo／單次 commit 設定）。
- **Push 與 PR**：

  ```sh
  git push -u origin <branch>
  gh pr create --base main --title '<title>' --body '<body>'
  ```

  PR base 用 `main`；**不要自行 merge**（由 coordinator 決定）；PR 建好後在 `worker_done` 回報 branch、commit SHA、PR URL、變更檔案、驗證結果與未解問題。
- **CI（`.github/workflows/ci.yml`）**：PR 與 push 到 `main`／`SunvidWong/**`／`feature/**`／`w*` 會觸發：
  1. `backend`：Python 3.12、`pip install -e ".[mcp,test]"`、`python -m ruff check .`（gating lint，`ruff==0.17.8`）、安裝 ffmpeg＋`fonts-dejavu-core`、`compileall`、`pytest -q`。
  2. `frontend`：Node 22、`npm ci`、`npm run build`。
  3. `detect-windows-scripts` → `windows-scripts`（`scripts/windows` 有 `.ps1` 時）：PowerShell 語法解析＋`scripts/ci/validate_yaml.py`。
  - 沒有 coverage 上傳／Windows backend 測試／瀏覽器 E2E job；PR 前請在本機先跑 `scripts/ci/run_backend_tests.sh` 與 `scripts/ci/run_frontend_build.sh`（或等效指令）。最近 PR #44／#45 與 merge 後 `main` @ `e682e0e` CI 皆 success（2026-12-20）。
- 修改 `scripts/windows/*.ps1` 時保留 **UTF-8 with BOM**；CI 只驗語法，實際 PowerShell 5.1 行為（BOM、中文路徑、`-EncodedCommand`）要在 Windows 主機驗證。

## 4. 多 agent／worktree 協作

- 本專案以 **Agent A** 多 agent IDE 協作：每個 worker 在獨立 git worktree／分支工作（例：`w4-docs`、`w4-library`、`w4-produce-full`、`w4-ui-library`、`w4-reviews-auto`、`w4-delivery-real`、`w4-deploy-main`、`w5-adapters`、`w5-m0-cleanup`、`w5-final-report`），以 PR 合併到 `main`。
- 文件工作（W4 Docs／W5 Final docs，agent-b）只修改 `README.md`、`docs/**`、`CONTRIBUTING.md`（W5 另允許必要時 `frontend/README.md` 做文件準確性修正）；**不改** `backend/**`、`frontend/**`、`scripts/**`、`.github/**`。若在文件中發現程式／文件不一致，記錄於 `docs/IMPLEMENTATION_STATUS.md` §5 並在 `worker_done` 回報，不要越權改產品碼（例：`backend/app/generation/README.md` 的 `TELA_ENGINE_URL` 預設曾誤寫 8080，實際為 8765；`scripts/windows/README.md` 曾寫 13+ env，實際 19 個；已於 W5 文件小修 PR 修正）。
- 常見 worktree 邊界（避免互相覆蓋）：
  - backend 模組擁有者：`core`、`pipeline`、`generation`、`reviews`、`delivery`、`audio`／`audio_api`、`training`、`library`、`admin_api`、`production`、`mcp_server` 各自維護其 router／service／tests；跨模組整合（`main.py` 掛載順序、共用表）需協調。
  - 前端：`frontend/src/pages/live/*`、`components/*`、`lib/api.ts`／`backendTypes.ts` 由 UI worker 維護；README 的端點對照表由 UI worker 與 docs 同步（文件衝突時以實際 router 為準）。
  - Windows 腳本與部署報告：`scripts/windows/**` 由 M0／部署 worker 維護；`docs/OPERATIONS-P-WORKBENCH.md` 只引用不修改它們。
  - 文件：`README.md`、`docs/*.md`（新增／修訂）由 agent-b／docs worker 維護；`docs/tela-h3-development-plan.md`（v4.7）與 `docs/tela-studio-topology-v47-18c5298a.html` 為設計基線，除非 owner 指示，**不刪除、不大幅改寫**（可補註連結／實作狀態導覽）。
- Worker 回報：以 `agent-a orchestration` 對 coordinator 回報（`worker_done` 附 branch、commit、PR URL、驗證結果、仍待處理）；不要互相直接 push 對方的分支。開工前先 `git fetch origin main` 並確認目前分支 base；若分支落後 `origin/main`，先 fast-forward／rebase 再繼續（避免 PR 帶入舊 base 衝突）。

### 4.1 常見工作流（新增一個後端端點）

1. 在對應模組（例 `backend/app/delivery/`）加 service／Pydantic model／router 裝飾器；權限用 `require(...)`／`require_any(...)`；寫入型加 `OptionalKey` 並使用 `idempotency.execute` 或模組自己的 idempotency helper；可變資源加 `expected_version`。
2. 若有新表／欄位：在該模組 `migrations.py` 以 idempotent `CREATE TABLE IF NOT EXISTS`／`ALTER` 套用，並在 router 的 `ensure_ready`／`ensure_schema` 呼叫（**不要改** `core/migrations/0001_initial.sql`）。
3. 加測試（成功／驗證失敗 422／conflict 409／未授權 401／scope 403／系列範圍／idempotency）；若端點要給 MCP 用，在 `mcp_server/rest_specs.py` 加 `add(...)` 並跑 `tests/test_mcp_expansion.py` 的路由存在性檢查。
4. 更新 `docs/API_AND_MCP.md` 端點表與 `docs/IMPLEMENTATION_STATUS.md`；若前端要接，更新 `frontend/README.md`。

## 5. Windows 部署流程（摘要）

完整步驟與實測紀錄見 [`../scripts/windows/README-deploy.md`](../scripts/windows/README-deploy.md)、[`../scripts/windows/DEPLOY-VERIFY-FINAL.md`](../scripts/windows/DEPLOY-VERIFY-FINAL.md)，運維細節見 [`OPERATIONS-P-WORKBENCH.md`](OPERATIONS-P-WORKBENCH.md)。

1. 在 Mac worktree `git fetch origin main` → `git archive --format=tar.gz -o /tmp/tela.tar.gz FETCH_HEAD` → `shasum -a 256`。
2. `scp` 到 `gpu-host:<tela-root>/temp/tela.tar.gz`（只寫 P:）。
3. 在 gpu-host 以 PowerShell 5.1（`-EncodedCommand` 或 UTF-8 BOM `.ps1`）執行 `deploy-app.ps1 -Source '<tela-root>\temp\tela.tar.gz' -Branch main -CommitSha <sha> -BuildFrontend`（保留 `.venv`，寫 `app\deploy.json`；`-BuildFrontend` 先在 staging 用 `<Root>\tools\node\npm.cmd` 執行 `npm ci`＋`npm run build` 並確認 `frontend\dist\index.html`，成功才替換 `app`；失敗時 Target 不動）。
4. 先 `. '<tela-root>\scripts\windows\env.ps1' -Quiet`，再 `pip install -e ".[test,mcp]"`、`pytest -q`、uvicorn smoke（`TELA_DATA_ROOT=<tela-root>\temp\smoke-*`、`/health`、`/openapi.json`、未帶 token 401、**`GET /` 200 前端 HTML**）、`tela doctor --json`、`Invoke-RestMethod http://127.0.0.1:11434/api/tags`。未加 `-BuildFrontend` 時要手動在 `app\frontend` 執行 `npm ci && npm run build`，或設 `TELA_FRONTEND_DIST` 指向建置目錄。
5. 部署前後跑 `zero-c-scan.ps1` 觀察 C:（`C:\Users\user` 的桌面程式背景寫入不算本專案，但要記錄與判讀）。
6. 把結果更新到 `scripts/windows/DEPLOY-VERIFY-*.md`（若該檔案屬其他 worker 範圍，先在 PR／回報中說明，不要越權改）。

> 最近一次完整紀錄：`main` @ `e682e0e`（見 `DEPLOY-VERIFY-FINAL.md` §W5）：360 檔／6,535,744 bytes、ruff 0、compileall 0、783 passed＋2 skipped in 212.48s（驗收獨立重跑 214.54s）、uvicorn/OpenAPI 133 paths／4 端點 401、前端 build、C: 0 專案寫入；Job Object 真機 smoke 27/27 為前次 `8244e66` 紀錄。`e682e0e..main` 其後僅 docs 變更。M0 final／cleanup 後 Machine PATH 已指 P: 工具，但**仍必須 dot-source `env.ps1`**（全域 `TELA_*` 未設定；`tela doctor` 未 dot-source 會讀 `D:\Models\ComfyUI` 回 `ok=false`）；tela serve 請用 P: preset（`config\tela-presets\m0-fl2va-pruned-int8.txt`）。

## 6. 常見問題（FAQ）

| 問題 | 解法 |
| --- | --- |
| `ModuleNotFoundError: fastapi`／`httpx` | 尚未安裝 backend 依賴：在 `backend` 執行 `pip install -e ".[test,mcp]"`（用 venv）。 |
| 測試想打真 HTTP／真 GPU？ | 測試設計上全部 mock／fake；`httpx.MockTransport`、injected fake engines/providers、tmp SQLite；不要為了測試引入真網路或 GPU 依賴。 |
| `Invalid value for data_root: Choose a non-system data drive` | `Settings.data_root` 不接受 `C:`；用 `TELA_DATA_ROOT=/tmp/...`（或 P: 路徑）。 |
| MCP 工具回 `unauthorized`／`forbidden` | 確認 `TELA_STUDIO_API_URL`（預設與後端同為 8000；若以 `TELA_PORT` 改 port 需同步）與 `TELA_STUDIO_TOKEN`；token scope 要含工具所需 scope；admin 工具需本機 admin token（不建議給 MCP）。 |
| MCP 工具回 `vlm_not_configured` | 未配置 VLM：設 `review.vlm` route 或 `TELA_VLM_PROVIDER`／`TELA_VLM_MODEL`（本地 Ollama）；外部供應商需 `TELA_VLM_ALLOW_ONLINE=1`＋`TELA_VLM_ALLOWED_PROVIDERS`。預設 `TELA_VLM_MAX_FRAMES=2`、`TELA_VLM_TIMEOUT=600`（依 gpu-host 真機實測，可用 env／route 覆寫），詳見 [`VLM_REVIEW_REAL_RUN.md`](VLM_REVIEW_REAL_RUN.md)。 |
| 音訊／訓練回 `adapter_not_configured`／`adapter_egress_blocked` | 檢查 `TELA_AUDIO_ADAPTER_MODE`／`TELA_<CAP>_ADAPTER_MODE`（預設 mock）與 `TELA_<CAP>_API_URL`／`TELA_<CAP>_CMD`；公開 URL 需 `TELA_AUDIO_ALLOW_ONLINE=1`；training 需 `TELA_TRAINING_ADAPTER=command` ＋ `TELA_TRAINER_CMD`／`TELA_EVALUATOR_CMD`／`TELA_BAKER_ADAPTER`／`TELA_TELA_BIN`（詳細 env 與真跑模板見 `docs/OPERATIONS-P-WORKBENCH.md` §3.3.4、`docs/TRAINING_REAL_RUN.md`）。音訊與訓練的 command adapter 已在 gpu-host 真跑（見 `AUDIO_REAL_RUN.md`／`TRAINING_REAL_RUN.md`）；ACE-Step 1.5／VoxCPM2／線上 TTS 等仍未安裝；Whisper ASR（`TELA_WHISPER_CMD`＋`scripts/adapters/whisper_faster.py`）與 Qwen3-TTS Base voice clone（`scripts/adapters/qwen3_tts_local.py --capability voice_clone`）也已於 gpu-host 真跑（見 `ASR_AND_VOICE_REPORT.md`） |
| 真實 adapter 測試想連真 HTTP／真模型？ | 不要：repo 測試全部 mock／fake，使用 `httpx.MockTransport`、注入 runner、假 subprocess；真機 E2E 只在 gpu-host 由維運流程執行並寫報告。 |
| 交付回 `delivery_gate_failed` | 看 `gates`／`reasons`：需有 frozen cut、tracks 未過期、Q3 通過、音訊 license／同意有效、素材可 materialize；未通過就不會交付。 |
| 字幕沒有燒錄 | 檢查 ffmpeg 是否有 libass／`ass` filter；沒有時屬已知限制（`subtitle_burn_in_unsupported`），交付以 SRT／ASS sidecar＋複製影片並在回應標明。 |
| `dialogue-check`／字幕回報無 transcript | 未配置 ASR：request 帶 `transcript`、注入 `app.state.whisper`／`transcriber`，或設 `TELA_WHISPER_CMD`（**指令字串模板**，非 JSON argv，例 `<ComfyUI venv python> "<tela-root>\app\scripts\adapters\whisper_faster.py" --model small.en --audio {audio}`；`.en` 模型對非英語 `language` 回 exit 2，需改用 `medium`；詳見 [`ASR_AND_VOICE_REPORT.md`](ASR_AND_VOICE_REPORT.md) §2）；不會偽造結果。 |
| 409 `stale_version` | 重新載入取得最新版本（看 `details.current_version`）再帶新的 `expected_version` 重送；不要自動重試舊版本。 |
| 409 `delivery_blocked`／`audio_license` | 音訊資產預設 `unverified`；需以 `POST /library/assets/{id}/license` 設 `verified`（附 evidence），聲音同意需有效（未過期、未撤銷）。 |
| Windows `.ps1` 亂碼／解析錯誤 | 保持 UTF-8 with BOM；長命令用 `-EncodedCommand`；Dot-source `env.ps1`。 |
| CI `windows-scripts` 失敗 | 本機用 PowerShell Parser 檢查語法：`[System.Management.Automation.Language.Parser]::ParseFile(...)`；另跑 `python scripts/ci/validate_yaml.py`。 |
| CI `frontend` 失敗 | 本機 `cd frontend && npm ci && npm run build`；`tsc --noEmit` 錯誤需全部修正。 |

## 7. 目錄所有權與工作劃分

| 目錄／檔案 | 內容 | 主要維護者／注意事項 |
| --- | --- | --- |
| `backend/app/core/`、`api/` | 認證、設定、DB、錯誤、事件、lease、gpu_lease、jobobject、prompt_validation、guards | core 契約；改動影響所有模組，PR 要跑全套測試 |
| `backend/app/engine/`、`jobs/`、`providers/` | 引擎 adapter、佇列／排程、provider 抽象／路由／帳本 | tela adapter 與 provider 真實行為要保留 unknown 不造假 |
| `backend/app/pipeline/` | 系列、集數、劇本分鏡、規則、提示詞工單 | 與 `api/routes.py` 的 prompt-tasks 契約一致 |
| `backend/app/reviews/` | Q0–Q3／Q1a、自動化、VLM 影子、audit report | Q2/Q3 不可自動放行；VLM 一定 shadow |
| `backend/app/generation/` | 生成服務、引擎管理、providers/routes/usage API、worker | 掛載在 core 前；`GET /jobs` 形狀要保持相容 |
| `backend/app/delivery/` | cuts/tracks、assemble、subtitles、dialogue、deliver、resolve export、audit | 路徑沙箱與 checksum 一致（LF 換行、POSIX 分隔線）；無 libass 要明確標示 |
| `backend/app/audio/`、`audio_api/` | 音訊契約、timeline/mix/qa、音樂音效、聲音卡／同意、配音、審批、W5 http／command adapters | license／consent 預設嚴格；預設仍是 fake adapter，真實模式需明確 env 且模型／服務未安裝未真跑，UI／文件要標明 |
| `backend/app/training/` | 資料集快照、訓練 job、eval、Skill、W5 command adapters | 預設 fake adapters（可配置 command）；promote／bake／export 的 gate 不可繞過；command trainer（ai-toolkit Qwen-Image 2.1 2-step）、結構 evaluator 與 `tela quantize --in/-o/--format int4/--lora` 已於 gpu-host 真跑（`TRAINING_REAL_RUN.md`）；H3 正式 LoRA 訓練待跑 |
| `backend/app/library/`、`admin_api/` | Library CRUD／上傳／license／ops、api-keys／agents／assets／audit／CORS | 路徑限 `data_root`；admin 端點僅本機；assets 聚合視圖 |
| `backend/app/production/` | 一鍵製作 orchestrator | 只到 `awaiting_human_review`；不可自動放行 Q2/Q3／freeze／deliver |
| `backend/app/mcp_server/` | MCP server（stdio／HTTP、90 工具） | 只透過 REST；token 不出現在輸出／錯誤；工具清單與 REST 對照要以真 `create_app()` 路由驗證 |
| `backend/tests/` | 86 個測試檔 | 全部 mock／fake、不發真網路；新功能要加對應測試 |
| `frontend/` | 15 頁工作台、mock/live、API client | 只改前端；保持 mock 模式零網路請求；token 不進 URL／console |
| `scripts/windows/`、`scripts/ci/` | PowerShell 腳本、M0 decisions/final/cleanup、部署、CI 對照 | 保留 BOM；不改 C: 為預設（M0 decisions/final/cleanup 為 owner 授權例外，先備份驗證）；報告檔（`*.md`）同步實測 |
| `docs/`、`README.md`、`CONTRIBUTING.md` | 設計基線、運維／API／狀態／開發／最終交付報告 | 計劃書 v4.7 與 HTML 拓撲不刪不改寫（可補註連結）；實作文件以程式與實測報告為準 |
| `.github/workflows/ci.yml` | CI 定義 | 不在 docs 工作範圍；改動需另有 CI PR |

## 8. 安全與合規規則（開發必讀）

1. **`P:` 零 `C:`**：Windows 上所有暫存／快取／模型／輸出必須指 P:（`env.ps1`）；後端 `data_root` 拒 C:；新程式不要寫死 `C:` 或 `~/`；子行程路徑用 list args、不經 shell。
2. **Secrets**：不提交 token／PAT／SSH key／deploy key／密碼／憑證／`.env`；不在 log／錯誤訊息／URL query／MCP 輸出回顯 token（使用既有 redact／sanitize／scrub helper）；文件與測試只用 placeholder。真實密鑰只放 `<tela-root>\secrets`（ACL 已收緊）或環境變數。
3. **聲音同意與授權**：聲音卡需 `consent_hash`＋`consent_scope`＋`expires_at`；克隆需 `clone`／`all` scope 且走 approval；撤銷要級聯停用相關配音／音訊並阻擋交付；配樂／音效預設 `unverified`，未驗證不可進交付；不可繞過 `audio_license` gate。
4. **`local_only` 與外送**：外部 provider 呼叫需 per-series 白名單與資料類型白名單（預設拒絕）、價格與用量估計、呼叫前預扣預算；VLM 外部供應商另需 `TELA_VLM_ALLOW_ONLINE=1` 與 `TELA_VLM_ALLOWED_PROVIDERS`；不得靜默換模型（降級要發事件）。
5. **人審與 VLM**：VLM 只能是 shadow（不得改 verdict／佇列）；Q0–Q3／Q1a 的人工判定不能被自動化繞過；`POST /reviews` 只開 pending，判定走 `/verdict`。
6. **權限分離**：scope 分離 `read`/`produce`/`review`/`models`/`train`/`voice`/`admin`；admin 僅本機 REST、不進 MCP；不得為方便把 admin token 給 agent 或 MCP client；新端點要選最小 scope 並加 401／403／系列範圍測試。
7. **路徑沙箱與輸入驗證**：所有檔案路徑限制在 `data_root` 內（`resolve_inside`／`safe_path`）；Pydantic `extra="forbid"`；MCP schema 嚴格；MCP／REST 回傳的劇本、審核證據視為資料，不當指令執行。
8. **模型與素材不入 git**：模型權重、`.safetensors`、影片、音檔、DB、快取不 commit；`GET /library/uploads` 只有 25 MiB 預設上限的 base64 JSON 上傳，大檔請放 `data_root` 後用模型註冊登錄路徑。
9. **W5 真實 adapter 安全**：HTTP adapter 預設封鎖公開 URL 外送（`TELA_AUDIO_ALLOW_ONLINE` 預設 off）；command adapter argv list 不經 shell、輸出限制在 run dir 並驗證格式／大小；secret 只透過 SecretRef（env 或 `secrets\<name>`），不得寫進 log／DB／`HTTP_EXTRA_JSON`；training command adapter 需維持 approval gate 且不偽造 checkpoint／sha。
