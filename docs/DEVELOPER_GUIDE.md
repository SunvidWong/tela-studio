# Tela Studio 開發指南（Developer Guide）

本指南給在 repo 內開發、測試、送 PR、以及在本機／Windows 主機部署的貢獻者。完成度見 [`IMPLEMENTATION_STATUS.md`](IMPLEMENTATION_STATUS.md)；API 見 [`API_AND_MCP.md`](API_AND_MCP.md)；Windows 腳本見 [`../scripts/windows/README.md`](../scripts/windows/README.md)。

## 1. 環境需求

| 工具 | 版本 | 備註 |
| --- | --- | --- |
| Python | ≥ 3.12（CI 用 3.12） | `backend/pyproject.toml` `requires-python = ">=3.12"` |
| Node.js | ≥ 20.19（CI 用 22） | Vite 7 需求 |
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
python -m pip install -e ".[test,mcp]"   # test: pytest/pytest-asyncio/pytest-cov/ruff；mcp: mcp>=2,<3
python -m ruff check .
python -m compileall -q app tests
python -m pytest -q
```

- 單一測試檔／關鍵字：`python -m pytest tests/test_delivery_deliver.py -q`、`python -m pytest -k "mcp and tools" -q`。
- 測試設定在 `backend/pyproject.toml`：`pythonpath = ["."]`、`testpaths = ["tests"]`、`asyncio_mode = "auto"`、`asyncio_default_fixture_loop_scope = "function"`。
- 覆蓋率（可選、CI 目前不上傳）：`python -m pytest --cov=app --cov-report=term-missing`。
- 啟服務（本機）：

  ```bash
  TELA_DATA_ROOT=/tmp/tela-data python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
  ```

  - 預設 port **8000**（`TELA_PORT` 可改）；`TELA_DATA_ROOT` 在 Windows 預設 `D:\TelaStudio`，其他 OS 預設 `~/.tela`；`C:` 會被 `Settings.data_root` validator 拒絕。可用 `TELA_WORKBENCH_ROOT` 覆寫 Windows 預設根目錄。
  - `/api/v1/health` 免認證；其他端點要 `Authorization: Bearer`。本機開發可先用 `app.core.auth.provision(db, agent, scopes, deliver, series=None)` 發一把 key，或帶 admin token 打 `POST /api/v1/api-keys`（admin 僅限 `127.0.0.1`／`::1`）。
  - FastAPI 預設 `/docs`、`/openapi.json` 可直接看路由。
  - 後端同源提供建置好的前端：`GET`/`HEAD` `/`、`/index.html`、`/assets/*`、`/icons/*`、`/sw.js`、`/manifest.webmanifest`（dist 預設找 `<data_root>/app/frontend/dist` 或 repo 根 `frontend/dist`，可用 `TELA_FRONTEND_DIST` 覆寫；未建置時回 503 `frontend_not_built` 並附 `npm run build` hint，`/api/*`／`/docs`／`/openapi.json` 不受影響）。

- MCP 相關測試：`python -m pytest tests/test_mcp_*.py -q`；MCP server 本機啟動見 [`../backend/app/mcp_server/README.md`](../backend/app/mcp_server/README.md)（`TELA_STUDIO_API_URL` 預設已對齊後端 `Settings.port` 8000，可用 env 或 `--base-url` 覆寫）。
- 測試全部使用 `httpx.MockTransport`／注入 runner／假 subprocess，不發真網路、不佔 GPU、不需要模型。

### 2.2 前端（React + Vite + TypeScript）

```bash
cd frontend
npm ci
npm run dev          # http://127.0.0.1:5173；/api proxy → http://127.0.0.1:8000
npm run typecheck    # tsc --noEmit
npm run build        # tsc --noEmit + vite build → dist/
npm run smoke        # Vite SSR 冒煙，不發真 HTTP
npx playwright install chromium
npm run test:e2e     # Playwright 真實瀏覽器 E2E（route fixtures，不需後端）
```

- `dist/` 由後端同源提供；部署時 `deploy-app.ps1 -BuildFrontend` 會在 staging 先建置成功才替換 `<tela-root>\app`（失敗不動 Target），或手動 `npm ci && npm run build`。
- 環境變數（複製 `frontend/.env.example` 為 `.env.local`，不提交）：`VITE_API_MODE=mock|live`、`VITE_API_BASE_URL=/api/v1`、`VITE_TELA_TOKEN`（placeholder）、選填 `VITE_BACKEND_TARGET`／`TELA_PORT` 調 proxy。
- npm 快取權限問題時：`NPM_CONFIG_CACHE=/tmp/tela-npm-cache npm ci`。
- 前端沒有 router／UI library／圖表 library；live 頁面在 `src/pages/live/*`、API client 在 `src/lib/api.ts`、型別在 `src/lib/backendTypes.ts`、mock 在 `src/lib/mock.ts`。
- 新增／修改 live 頁面時請同步：`backendTypes.ts` 型別、`api.ts`（`TelaApiClient`／`MockTelaApi`／`HttpTelaApi`）、`frontend/README.md` 的端點與仍 mock 清單、`smoke.tsx`／`smoke-ssr.mjs` 的形狀檢查、`e2e/fixture-routes.json` 與對應 spec。

### 2.3 lint／格式與憑據掃描

- CI 有 ruff gating lint：`cd backend && python -m ruff check . ../sdk ../scripts/adapters ../scripts/resolve ../scripts/secret_scan.py`，必須維持 0 issues。
- 前端只有 `tsc --noEmit`（型別檢查）與 Vite build，沒有 ESLint／Prettier 設定。
- 憑據掃描：`python scripts/secret_scan.py --scope tracked --no-local-env`（見 [`SECRET_SCAN.md`](SECRET_SCAN.md)）。

### 2.4 文件與連結檢查

- 修改 `README.md`、`docs/**` 後，請檢查所有本地相對 markdown 連結是否存在，並確認文件中提到的端點／檔案／指令在 repo 真實存在。
- 避免宣稱未實作的功能；仍 mock／P1／未驗證的項目要標明，並更新 [`IMPLEMENTATION_STATUS.md`](IMPLEMENTATION_STATUS.md)。

## 3. 分支、PR 與 CI

- **Base branch**：`main`。工作分支可用 `feature/<scope>`、`fix/<scope>` 等命名。
- **同步**：開工前 `git fetch origin main`；以最新 `origin/main` 為基礎。
- **Commit**：只 commit 自己負責的檔案；禁止提交 secrets／`.env`／快取／`.venv`／`node_modules`／`dist`／DB／模型／大型媒體（`.gitignore` 已排除大部分）。commit message 用英文祈使句。
- **Push 與 PR**：

  ```sh
  git push -u origin <branch>
  gh pr create --base main --title '<title>' --body '<body>'
  ```

- **CI（`.github/workflows/ci.yml`）**：PR 與 push 到 `main`／`feature/**`／`w*` 會觸發：
  1. `backend`：Python 3.12、`pip install -e ".[mcp,test]"`、`ruff check`、安裝 ffmpeg＋`fonts-dejavu-core`、`compileall`、`pytest -q`。
  2. `secret-scan`：`python scripts/secret_scan.py --scope tracked --no-local-env --root .`。
  3. `frontend`：Node 22、`npm ci`、`npm run build`、Playwright E2E。
  4. `detect-windows-scripts` → `windows-scripts`（`scripts/windows` 有 `.ps1` 時）：PowerShell 語法解析、`rotate-logs.smoke.ps1`、`scripts/ci/validate_yaml.py`。
- 修改 `scripts/windows/*.ps1` 時保留 **UTF-8 with BOM**；CI 只驗語法，實際 PowerShell 5.1 行為（BOM、中文路徑、`-EncodedCommand`）要在 Windows 主機驗證。

## 4. 模組邊界與常見工作流

- 後端模組：`core`、`pipeline`、`generation`、`reviews`、`delivery`、`audio`／`audio_api`、`training`、`library`、`admin_api`、`production`、`mcp_server` 各自維護其 router／service／tests；跨模組整合（`main.py` 掛載順序、共用表）需協調。
- 前端：`frontend/src/pages/live/*`、`components/*`、`lib/api.ts`／`backendTypes.ts`；README 的端點對照表與實際 router 同步。
- Windows 腳本：`scripts/windows/**`；`scripts/windows/README.md` 說明用途。文件：`README.md`、`docs/*.md`。
- 新增後端端點：
  1. 在對應模組加 service／Pydantic model／router 裝飾器；權限用 `require(...)`／`require_any(...)`；寫入型加 `OptionalKey` 並使用 `idempotency.execute` 或模組自己的 idempotency helper；可變資源加 `expected_version`。
  2. 若有新表／欄位：在該模組 `migrations.py` 以 idempotent `CREATE TABLE IF NOT EXISTS`／`ALTER` 套用，並在 router 的 `ensure_ready`／`ensure_schema` 呼叫（不要改 `core/migrations/0001_initial.sql`）。
  3. 加測試（成功／驗證失敗 422／conflict 409／未授權 401／scope 403／系列範圍／idempotency）；若端點要給 MCP 用，在 `mcp_server/rest_specs.py` 加 `add(...)` 並跑 `tests/test_mcp_expansion.py` 的路由存在性檢查。
  4. 更新 `docs/API_AND_MCP.md` 端點表與 `docs/IMPLEMENTATION_STATUS.md`；若前端要接，更新 `frontend/README.md`。

## 5. Windows 部署摘要

步驟見 [`../scripts/windows/README.md`](../scripts/windows/README.md)；腳本本身即為權威來源。

1. `git archive --format=tar.gz -o /tmp/tela.tar.gz <ref>` → `shasum -a 256`。
2. 複製到目標機器的 `<tela-root>\temp\tela.tar.gz`。
3. 以 PowerShell 5.1 執行 `deploy-app.ps1 -Source '<tela-root>\temp\tela.tar.gz' -Branch main -CommitSha <sha> -BuildFrontend`（保留 `.venv`，寫 `app\deploy.json`）。
4. 先 `. '<tela-root>\scripts\windows\env.ps1' -Quiet`，再 `pip install -e ".[test,mcp]"`、`pytest -q`、uvicorn smoke（`/health`、`/openapi.json`、`GET /`）、`tela doctor --json`。
5. 部署前後跑 `zero-c-scan.ps1` 觀察 C: 寫入。

## 6. 常見問題（FAQ）

| 問題 | 解法 |
| --- | --- |
| `ModuleNotFoundError: fastapi`／`httpx` | 尚未安裝 backend 依賴：在 `backend` 執行 `pip install -e ".[test,mcp]"`（用 venv）。 |
| 測試想打真 HTTP／真 GPU？ | 測試設計上全部 mock／fake；`httpx.MockTransport`、injected fake engines/providers、tmp SQLite；不要為了測試引入真網路或 GPU 依賴。 |
| `Invalid value for data_root: Choose a non-system data drive` | `Settings.data_root` 不接受 `C:`；用 `TELA_DATA_ROOT=/tmp/...`（或自訂非 C: 路徑）。 |
| MCP 工具回 `unauthorized`／`forbidden` | 確認 `TELA_STUDIO_API_URL`（預設與後端同為 8000；若以 `TELA_PORT` 改 port 需同步）與 `TELA_STUDIO_TOKEN`；token scope 要含工具所需 scope；admin 工具需本機 admin token（不建議給 MCP）。 |
| MCP 工具回 `vlm_not_configured` | 未配置 VLM：設 `review.vlm` route 或 `TELA_VLM_PROVIDER`／`TELA_VLM_MODEL`（本地 Ollama）；外部供應商需 `TELA_VLM_ALLOW_ONLINE=1`＋`TELA_VLM_ALLOWED_PROVIDERS`。預設 `TELA_VLM_MAX_FRAMES=2`、`TELA_VLM_TIMEOUT=600`（可用 env／route 覆寫）。 |
| 音訊／訓練回 `adapter_not_configured`／`adapter_egress_blocked` | 檢查 `TELA_AUDIO_ADAPTER_MODE`／`TELA_<CAP>_ADAPTER_MODE`（預設 mock）與 `TELA_<CAP>_API_URL`／`TELA_<CAP>_CMD`；公開 URL 需 `TELA_AUDIO_ALLOW_ONLINE=1`；training 需 `TELA_TRAINING_ADAPTER=command` ＋ `TELA_TRAINER_CMD`／`TELA_EVALUATOR_CMD`／`TELA_BAKER_ADAPTER`／`TELA_TELA_BIN`。 |
| 交付回 `delivery_gate_failed` | 看 `gates`／`reasons`：需有 frozen cut、tracks 未過期、Q3 通過、音訊 license／同意有效、素材可 materialize；未通過就不會交付。 |
| 字幕沒有燒錄 | 檢查 ffmpeg 是否有 libass／`ass` filter；沒有時屬已知限制（`subtitle_burn_in_unsupported`），交付以 SRT／ASS sidecar＋複製影片並在回應標明。 |
| `dialogue-check`／字幕回報無 transcript | 未配置 ASR：request 帶 `transcript`、注入 `app.state.whisper`／`transcriber`，或設 `TELA_WHISPER_CMD`（**指令字串模板**，非 JSON argv；`.en` 模型對非英語 `language` 回 exit 2，需改用 `medium`）；不會偽造結果。 |
| 409 `stale_version` | 重新載入取得最新版本（看 `details.current_version`）再帶新的 `expected_version` 重送；不要自動重試舊版本。 |
| 409 `delivery_blocked`／`audio_license` | 音訊資產預設 `unverified`；需以 `POST /library/assets/{id}/license` 設 `verified`（附 evidence），聲音同意需有效（未過期、未撤銷）。 |
| Windows `.ps1` 亂碼／解析錯誤 | 保持 UTF-8 with BOM；長命令用 `-EncodedCommand`；Dot-source `env.ps1`。 |
| CI `windows-scripts` 失敗 | 本機用 PowerShell Parser 檢查語法：`[System.Management.Automation.Language.Parser]::ParseFile(...)`；另跑 `python scripts/ci/validate_yaml.py`。 |
| CI `frontend` 失敗 | 本機 `cd frontend && npm ci && npm run build`；`tsc --noEmit` 錯誤需全部修正。 |

## 7. 目錄所有權與注意事項

| 目錄／檔案 | 內容 | 注意事項 |
| --- | --- | --- |
| `backend/app/core/`、`api/` | 認證、設定、DB、錯誤、事件、lease、gpu_lease、jobobject、prompt_validation、guards | core 契約；改動影響所有模組，PR 要跑全套測試 |
| `backend/app/engine/`、`jobs/`、`providers/` | 引擎 adapter、佇列／排程、provider 抽象／路由／帳本 | tela adapter 與 provider 真實行為要保留 unknown 不造假 |
| `backend/app/pipeline/` | 系列、集數、劇本分鏡、規則、提示詞工單 | 與 `api/routes.py` 的 prompt-tasks 契約一致 |
| `backend/app/reviews/` | Q0–Q3／Q1a、自動化、VLM 影子、audit report | Q2/Q3 不可自動放行；VLM 一定 shadow |
| `backend/app/generation/` | 生成服務、引擎管理、providers/routes/usage API、worker | 掛載在 core 前；`GET /jobs` 形狀要保持相容 |
| `backend/app/delivery/` | cuts/tracks、assemble、subtitles、dialogue、deliver、resolve export、audit | 路徑沙箱與 checksum 一致（LF 換行、POSIX 分隔線）；無 libass 要明確標示 |
| `backend/app/audio/`、`audio_api/` | 音訊契約、timeline/mix/qa、音樂音效、聲音卡／同意、配音、審批、http／command adapters | license／consent 預設嚴格；預設仍是 fake adapter，真實模式需明確 env 且模型需自行安裝 |
| `backend/app/training/` | 資料集快照、訓練 job、eval、Skill、command adapters | 預設 fake adapters（可配置 command）；promote／bake／export 的 gate 不可繞過 |
| `backend/app/library/`、`admin_api/` | Library CRUD／上傳／license／ops、api-keys／agents／assets／audit／CORS | 路徑限 `data_root`；admin 端點僅本機；assets 聚合視圖 |
| `backend/app/production/` | 一鍵製作 orchestrator | 只到 `awaiting_human_review`；不可自動放行 Q2/Q3／freeze／deliver |
| `backend/app/mcp_server/` | MCP server（stdio／HTTP、90 工具） | 只透過 REST；token 不出現在輸出／錯誤；工具清單與 REST 對照要以真 `create_app()` 路由驗證 |
| `backend/tests/` | 測試檔 | 全部 mock／fake、不發真網路；新功能要加對應測試 |
| `frontend/` | 15 頁工作台、mock/live、API client | 保持 mock 模式零網路請求；token 不進 URL／console |
| `scripts/windows/`、`scripts/ci/` | PowerShell 腳本、部署、CI 對照 | 保留 BOM；不改 C: 為預設；腳本不含主機／帳號資訊 |
| `docs/`、`README.md`、`CONTRIBUTING.md` | 產品／API／狀態／開發文件 | 文件中的端點／檔案／指令需與 repo 一致 |

## 8. 安全與合規規則（開發必讀）

1. **`TELA_WORKBENCH_ROOT` 集中資料、不寫系統磁碟**：Windows 上所有暫存／快取／模型／輸出必須指向資料根目錄（`env.ps1`）；後端 `data_root` 拒 C:；新程式不要寫死 `C:` 或 `~/`；子行程路徑用 list args、不經 shell。
2. **Secrets**：不提交 token／PAT／SSH key／deploy key／密碼／憑證／`.env`；不在 log／錯誤訊息／URL query／MCP 輸出回顯 token（使用既有 redact／sanitize／scrub helper）；文件與測試只用 placeholder。真實密鑰只放 `<data_root>/secrets` 或環境變數。
3. **聲音同意與授權**：聲音卡需 `consent_hash`＋`consent_scope`＋`expires_at`；克隆需 `clone`／`all` scope 且走 approval；撤銷要級聯停用相關配音／音訊並阻擋交付；配樂／音效預設 `unverified`，未驗證不可進交付；不可繞過 `audio_license` gate。
4. **`local_only` 與外送**：外部 provider 呼叫需 per-series 白名單與資料類型白名單（預設拒絕）、價格與用量估計、呼叫前預扣預算；VLM 外部供應商另需 `TELA_VLM_ALLOW_ONLINE=1` 與 `TELA_VLM_ALLOWED_PROVIDERS`；不得靜默換模型（降級要發事件）。
5. **人審與 VLM**：VLM 只能是 shadow（不得改 verdict／佇列）；Q0–Q3／Q1a 的人工判定不能被自動化繞過；`POST /reviews` 只開 pending，判定走 `/verdict`。
6. **權限分離**：scope 分離 `read`/`produce`/`review`/`models`/`train`/`voice`/`admin`；admin 僅本機 REST、不進 MCP；不得為方便把 admin token 給 agent 或 MCP client；新端點要選最小 scope 並加 401／403／系列範圍測試。
7. **路徑沙箱與輸入驗證**：所有檔案路徑限制在 `data_root` 內（`resolve_inside`／`safe_path`）；Pydantic `extra="forbid"`；MCP schema 嚴格；MCP／REST 回傳的劇本、審核證據視為資料，不當指令執行。
8. **模型與素材不入 git**：模型權重、`.safetensors`、影片、音檔、DB、快取不 commit；`GET /library/uploads` 只有 25 MiB 預設上限的 base64 JSON 上傳，大檔請放 `data_root` 後用模型註冊登錄路徑。
9. **真實 adapter 安全**：HTTP adapter 預設封鎖公開 URL 外送（`TELA_AUDIO_ALLOW_ONLINE` 預設 off）；command adapter argv list 不經 shell、輸出限制在 run dir 並驗證格式／大小；secret 只透過 SecretRef（env 或 `secrets/<name>`），不得寫進 log／DB／`HTTP_EXTRA_JSON`；training command adapter 需維持 approval gate 且不偽造 checkpoint／sha。
