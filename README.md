# Tela Studio

**本地 AI 影片生產工作台（Local AI Video Production Workbench）**：把「劇本 → 分鏡 → 提示詞 → 首幀／影片生成 → 審核 → 剪輯 → 字幕／配音 → 交付」整條流水線收進一個本地服務，並以 REST／MCP 對本地大模型與 agent 開放控制介面。

所有程式、依賴、模型、快取、暫存、日誌與資料庫都放在可設定的本機工作根目錄（預設非系統磁碟，例如 `D:\TelaStudio`；可用 `TELA_WORKBENCH_ROOT` 覆寫），不依賴雲端服務；線上模型 API 為 opt-in，預設 `local_only`。

> **導覽**：功能完成度與仍 mock／待驗證範圍見 [`docs/IMPLEMENTATION_STATUS.md`](docs/IMPLEMENTATION_STATUS.md)；API／MCP 見 [`docs/API_AND_MCP.md`](docs/API_AND_MCP.md)；Python SDK 與 CLI 見 [`docs/SDK_AND_CLI.md`](docs/SDK_AND_CLI.md)；開發流程見 [`docs/DEVELOPER_GUIDE.md`](docs/DEVELOPER_GUIDE.md)。

## 專案定位

- **一個本地服務**：FastAPI 後端（`backend/app`，前綴 `/api/v1`、OpenAPI 3.1、SSE）、React + Vite + TypeScript 前端工作台（`frontend`，15 頁）、MCP server（`tela-studio`，stdio + Streamable HTTP，90 個工具＝7 MVP＋83 REST，另加唯讀 `tela://` resources 與 prompt 模板）。
- **一條完整流程**：系列／集數 → 劇本與分鏡（結構化生成＋規則校驗）→ 提示詞工單（lease／nonce／簽名）→ 首幀／影片生成（tela adapter、mock 引擎、GPU lease、任務佇列）→ 審核中心（Q0–Q3＋Q1a，自動建立 Q1／Q1a／pending Q2，VLM 影子預審）→ 剪輯（cuts／tracks／assemble／subtitles／dialogue-check）→ 音訊／配音（音樂音效、聲音卡／同意、配音、審批）→ 交付（deliverables、audit report、Resolve FCPXML／EDL 匯出）→ 訓練 Skill → 一鍵製作 `produce`。
- **一個本地工作室**：支援本地 tela 引擎與 Ollama／OpenAI-compatible／本地 Strata-compatible provider；實際模型與權重不隨 repo 發布，需依 [`docs/TELA_SERVE_AND_ERRORS.md`](docs/TELA_SERVE_AND_ERRORS.md) 與各 adapter 文件自行安裝。

## 核心原則

| 原則 | 實作方式 |
| --- | --- |
| **資料集中、可設定根目錄** | `scripts/windows/env.ps1` 以行程內環境變數把 `TMP/TEMP`、各快取、`OLLAMA_MODELS`、`TELA_MODELS`、`TELA_CACHE`、`TELA_SPILL_DIR`、`TELA_OUTPUT_DIR` 全部導向 `TELA_WORKBENCH_ROOT`（預設 `%LOCALAPPDATA%\TelaStudio`）；後端 `Settings.data_root` 拒絕 `C:`；`core/guards.py` 啟動自檢；`zero-c-scan.ps1` 監控 C: 新檔（OS 例外除外）。 |
| **人審關卡 Q0–Q3＋Q1a** | Q0 提示詞閘門（來源憑證、12.25s 時間軸結構、外部配音同意）擋渲染；Q1 影片技術檢查、Q1a 音訊技術檢查、Q2 內容人審、Q3 成片終審（擋交付）。自動化只會開 `pending` 人審，不會自動放行。 |
| **VLM 影子預審不自動放行** | `POST /renders/{id}/vlm-review` 一律 `shadow_only`，只寫影子建議，不改 Q2 佇列與判定；外部 VLM 供應商預設拒絕（需 `TELA_VLM_ALLOW_ONLINE=1`＋`TELA_VLM_ALLOWED_PROVIDERS`）。 |
| **`local_only` 與外送白名單** | `app.providers` 路由預設本地優先；外部 provider 需 per-series 白名單與資料類型白名單（預設拒絕）；呼叫前預扣預算、逐筆 ledger 記帳；禁止靜默換模型（降級發 `model.downgraded` 事件）。音訊 HTTP adapter 另有外送封鎖（預設只允許 loopback／私有網段，公開 URL 需 `TELA_AUDIO_ALLOW_ONLINE=1`）。 |
| **聲音同意／授權 gate** | 聲音卡需 `consent_hash`＋`consent_scope`＋`expires_at` 才能配音／克隆；撤銷會級聯標記 `dubbing_jobs`／`audio_assets` 並阻擋交付；配樂／音效預設 `license_status=unverified`，未驗證不得進入交付；`GET /audio/delivery-gate` 與 `deliver` 的 `audio_license` gate 共同把關。 |
| **GPU lease** | 單卡單排程：`core/gpu_lease.py`（shared／exclusive、train 必須 exclusive、VRAM 上限與輕任務並行限制）；generation 佇列以 lease 准入並鏡射到 `gpu_lease` 表；佇列狀態可由 `GET /gpu/leases` 唯讀查詢。 |
| **審計／冪等／樂觀鎖** | 寫入型 REST 支援 `Idempotency-Key`（同 key 同內容重播、不同內容 409）；可變資源帶 `expected_version`（409 `stale_version`）；事件表有單調 cursor 與 SSE `/events`；`GET /audit/events`、單集 `audit-report` 與交付 `manifest`／`checksums` 可追溯。 |
| **權限與稽核** | API key 只存 SHA-256 hash；scope 分離 `read`/`produce`/`review`/`models`/`train`/`voice`/`admin`；可限系列；per-token rate limit 與每日寫入上限；`admin` token 僅允許本機 `127.0.0.1`／`::1`；高風險操作（訓練、聲音克隆等）走 approval 審批佇列。 |
| **密鑰不入 repo** | 真實 token／密鑰只存在 repo 外的 `secrets` 目錄（`<data_root>/secrets`）或環境變數；repo 只放 `.env.example` 與 placeholder。`scripts/secret_scan.py` 在提交前與 CI 掃描。 |

## 目前完成範圍（摘要）

- **後端**：`/api/v1` 路由覆蓋系列／劇本／提示詞、生成／引擎／providers／路由／用量、審核 Q0–Q3＋Q1a／自動化／VLM 影子、後期剪輯／字幕／交付（真實 ffmpeg assemble）／Resolve 匯出、音樂音效／聲音卡／同意／配音／審批、訓練 Skill、Library（角色卡／場景卡／模型／上傳／資產／license）、Admin、Production 一鍵流程、Operations 唯讀、SSE。音訊／TTS／music／voice／training 具可配置的 HTTP／command adapter 層（預設仍 mock）。
- **前端**：15 頁工作台；`VITE_API_MODE=mock`（預設，不發網路請求）與 `live`（15 頁皆有 live 分支或明確 mock 標示）。
- **MCP**：`tela-studio` 90 工具（7 個 MVP 提示詞閉環工具＋83 個 REST 對應工具）；預設 base URL 對齊後端 8000。
- **Python SDK + CLI（`sdk/`）**：`tela-studio-sdk`（import `tela_studio`，純標準庫、零 runtime 依賴）＋ `tela-studio`／`python -m tela_studio` CLI；統一 `TelaStudioError`、安全重試／逾時策略、`--json` 輸出；詳見 [`docs/SDK_AND_CLI.md`](docs/SDK_AND_CLI.md)。
- **音訊／訓練 adapter**：`TELA_AUDIO_ADAPTER_MODE`／`TELA_<CAP>_ADAPTER_MODE`＝`mock|http|command`（music／sfx／tts／voice design／clone）、`TELA_TRAINING_ADAPTER`／`TELA_TRAINER_ADAPTER`／`TELA_EVALUATOR_ADAPTER`／`TELA_BAKER_ADAPTER`＝`mock|command`；未設定時仍為 deterministic fake。實際模型權重不隨 repo 提供，需自行安裝。
- **本地模型與引擎**：tela 引擎／Ollama／Strata-compatible provider 皆可透過環境變數設定；細節見 [`docs/LOCAL_LLM_STRATA.md`](docs/LOCAL_LLM_STRATA.md)、[`docs/TELA_RULES_CAPS_PARAMS.md`](docs/TELA_RULES_CAPS_PARAMS.md)、[`docs/TELA_SERVE_AND_ERRORS.md`](docs/TELA_SERVE_AND_ERRORS.md)。

## 快速上手

### 1. 後端（FastAPI + pytest）

需求：Python ≥ 3.12（CI 用 3.12）。

```bash
cd backend
python3.12 -m venv .venv                 # venv 可放 repo 根或 backend（已 gitignore）
. .venv/bin/activate
python -m pip install -e ".[test,mcp]"   # test: pytest/pytest-asyncio/pytest-cov/ruff；mcp: mcp>=2,<3
python -m ruff check .                   # CI gating lint（0 issues）
python -m compileall -q app tests
python -m pytest -q
TELA_DATA_ROOT=/tmp/tela-data python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

- 後端 port 預設 **8000**（`TELA_PORT` 可覆寫）。`Settings.data_root` 在 Windows 預設 `D:\TelaStudio`，其他 OS 預設 `~/.tela`，可用 `TELA_WORKBENCH_ROOT`／`TELA_DATA_ROOT` 覆寫；`C:` 會被拒絕。
- `GET /api/v1/health` 免認證（回 `{"status":"ok"}`）；其餘 `/api/v1` 端點需 `Authorization: Bearer <token>`（API key 由 admin 透過 `POST /api/v1/api-keys` 建立）。FastAPI 預設另提供 `/docs` 與 `/openapi.json`。
- 測試全部以 mock／fake 執行，不需 GPU、tela、Ollama 或網路（音訊／訓練真實 adapter 測試用 `httpx.MockTransport`／注入 runner／假 subprocess）。

### 2. 前端（React + Vite + TypeScript）

需求：Node.js ≥ 20.19（CI 用 22）。

```bash
cd frontend
npm ci
npm run dev          # http://127.0.0.1:5173；/api 代理到後端（預設 127.0.0.1:8000）
npm run typecheck    # tsc --noEmit
npm run build        # tsc --noEmit + vite build → dist/
npm run smoke        # Vite SSR 冒煙（不發真 HTTP）
npx playwright install chromium
npm run test:e2e     # Playwright 真實瀏覽器 E2E（route fixtures，不需後端）
```

- 預設 `VITE_API_MODE=mock`（不發任何網路請求）。要連後端時在 `frontend/.env.local` 設 `VITE_API_MODE=live`、`VITE_API_BASE_URL=/api/v1`，token 於「設定」或「Agent 與 API」頁輸入（只存 localStorage，顯示遮罩）。詳見 [`frontend/README.md`](frontend/README.md)。

### 3. MCP server（`tela-studio`）

```bash
cd backend
. .venv/bin/activate
python -m app.mcp_server --transport stdio                    # 給 agent 以子行程啟動（token 由 env 讀取）
python -m app.mcp_server --transport http --host 127.0.0.1 --port 7861   # endpoint: http://127.0.0.1:7861/mcp
tela-studio-mcp --transport stdio                             # 安裝後可用的 console script
```

環境變數：`TELA_STUDIO_API_URL`、`TELA_STUDIO_TOKEN`（只放 env／MCP client 秘密設定，不進 repo／log／CLI 參數）、`TELA_STUDIO_TIMEOUT`（預設 10s）。
MCP client 的預設 base URL 對齊後端 `Settings.port`：`http://127.0.0.1:8000/api/v1`；若後端以 `TELA_PORT` 改 port，請同步設 `TELA_STUDIO_API_URL`。

### 4. Python SDK 與 CLI（`tela-studio`）

```bash
cd <repo>
python -m pip install -e sdk                 # 安裝 tela-studio-sdk（零 runtime 依賴）
export TELA_STUDIO_URL=http://127.0.0.1:8000/api/v1
export TELA_STUDIO_TOKEN=<api-key>
tela-studio status --json
python -m tela_studio --help                  # 也可不靠 console script
```

```python
from tela_studio import Client

client = Client.from_env()                    # 或 Client(base_url, token)
print(client.status())
job = client.submit_render("a happy dog running on the beach", frames=24, idempotency_key="r-1")
final = client.wait_for_job(job["job_id"], timeout=300)
```

- 常用 CLI：`status`、`series list/show/create`、`episodes list/show/create`、`render submit/wait/cancel/show`、`qa report/queue`、`deliver`、`resolve-export`、`gpu`／`gpu-leases`、`ops runs/show`、`webhooks list/resend`、`assets list`；全域 `--base-url`／`--token`／`--timeout`／`--retries`／`--json` 可放子命令前後。
- 環境變數：`TELA_STUDIO_URL`（或 `TELA_STUDIO_API_URL`／`TELA_STUDIO_BASE_URL`）、`TELA_STUDIO_TOKEN`、`TELA_STUDIO_TIMEOUT`、`TELA_STUDIO_RETRIES`。token 只放 `Authorization: Bearer` header，不進 URL／log／錯誤輸出。

### 5. 部署（本機／Windows）

- **一般（Linux／macOS）**：以 systemd／shell 啟動 uvicorn，資料根目錄用 `TELA_DATA_ROOT` 指定，前端可 `npm run build` 後由後端同源提供或自行以靜態伺服器提供。
- **Windows**：`scripts/windows/README.md` 提供可重複執行的 PowerShell 腳本：建立目錄（`setup-p-dirs.ps1`）、集中環境變數（`env.ps1`）、權限探測（`acl-probe.ps1`）、工具驗證（`verify-tools.ps1`）、C: 寫入監控（`zero-c-scan.ps1`）、部署封存檔（`deploy-app.ps1`）、備份（`backup-tela-workbench.ps1`）、日誌輪替（`rotate-logs.ps1`）。所有路徑以 `-Root` 或 `TELA_WORKBENCH_ROOT` 指定，預設 `%LOCALAPPDATA%\TelaStudio`；腳本不含任何主機名稱、帳號或密鑰。
- 主機 env 摘要：`TELA_WORKBENCH_ROOT`、`TMP`/`TEMP`、`HF_HOME`、`TORCH_HOME`、`CUDA_CACHE_PATH`、`TRITON_CACHE_DIR`、`PYTHONPYCACHEPREFIX`、`PIP_CACHE_DIR`、`npm_config_cache`、`OLLAMA_MODELS`、`H3_MODELS`、`H3_CACHE`、`TELA_OUTPUT_DIR`、`TELA_MODELS`、`TELA_CACHE`、`TELA_SPILL_DIR`、`COMFYUI_MODELS=off`。

### 6. 常用指令

| 用途 | 指令 |
| --- | --- |
| 後端測試（CI 等效） | `scripts/ci/run_backend_tests.sh`，或 `cd backend && python -m pip install -e ".[mcp,test]" && python -m pip install -e ../sdk && python -m ruff check . ../sdk && python -m compileall -q app tests ../sdk && python -m pytest -q` |
| SDK／CLI 測試 | `cd backend && python -m pytest tests/test_sdk_client.py tests/test_sdk_integration.py tests/test_sdk_cli.py -q` |
| 前端建置（CI 等效） | `scripts/ci/run_frontend_build.sh`，或 `cd frontend && npm ci && npm run build` |
| YAML 語法檢查 | `.venv/bin/python scripts/ci/validate_yaml.py` |
| MCP 測試 | `cd backend && python -m pytest tests/test_mcp_*.py -q` |
| 憑據掃描 | `python scripts/secret_scan.py --scope tracked --no-local-env --root .` |
| Windows：套用環境變數 | `. .\scripts\windows\env.ps1 -Quiet`（可用 `-Root <path>`） |
| Windows：建立目錄 | `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\windows\setup-p-dirs.ps1` |
| Windows：C: 寫入掃描 | `.\scripts\windows\zero-c-scan.ps1 -Baseline`（首次）／`.\scripts\windows\zero-c-scan.ps1` |
| Windows：工具驗證 | `.\scripts\windows\verify-tools.ps1` |
| Windows：部署 app | `.\scripts\windows\deploy-app.ps1 -Source <archive> -Branch main -CommitSha <sha>` |

## 倉庫結構

```text
backend/
  app/
    main.py            # FastAPI create_app：lifespan、CORS、各 router 掛載順序
    api/               # core：/health、/system/host、/jobs、/events SSE、prompt-tasks
    core/              # 認證/scope、設定、SQLite、錯誤格式、事件、gpu_lease、guards、jobobject
    engine/            # tela HTTP/CLI adapter、mock 引擎
    jobs/              # 佇列／排程／SQLite store／Windows Job Object subprocess runner
    providers/         # Ollama／OpenAI-compatible／Strata-compatible／fake providers、路由、帳本、secrets
    pipeline/          # 系列、集數、劇本與分鏡、規則校驗、提示詞工單
    reviews/           # Q0/Q1/Q1a/Q2/Q3、VLM 影子 runner、審核自動化、audit report
    generation/        # 引擎管理、render/retake、jobs、providers/routes/usage、worker
    delivery/          # cuts/tracks、assemble（真 ffmpeg）、subtitles、dialogue-check、deliver、resolve export
    audio/ + audio_api/# 音樂/音效、聲音卡/同意、配音、審批佇列、audio delivery gate、http/command adapters
    training/          # 訓練資料集/snapshot、訓練 job、評測、Skill（預設 fake；command adapters）
    library/           # 角色卡、場景卡、模型註冊、上傳/資產、license、Operations 唯讀
    admin_api/         # api-keys、agents/connections、assets、audit events、CORS allowlist
    production/        # 一鍵製作 orchestrator（validate→…→awaiting_human_review）
    mcp_server/        # tela-studio MCP server（stdio/HTTP、90 工具、README）
  tests/               # 測試檔（mock/fake，無網路）
  pyproject.toml
frontend/              # React 18 + Vite 7 + TS 工作台（15 頁，mock/live 模式）
sdk/                   # tela-studio-sdk（tela_studio Python SDK＋tela-studio CLI，純標準庫）
scripts/
  ci/                  # CI 等效本機指令與 YAML 檢查
  windows/             # Windows 目錄／env／部署／備份／日誌輪替／C: 監控 PowerShell 腳本
docs/                  # API、功能、SDK、部署與限制文件
.github/workflows/ci.yml
```

## 文件導覽

| 文件 | 說明 |
| --- | --- |
| [`docs/IMPLEMENTATION_STATUS.md`](docs/IMPLEMENTATION_STATUS.md) | **現行實作狀態**：功能矩陣、仍 mock／placeholder 清單、已知限制 |
| [`docs/API_AND_MCP.md`](docs/API_AND_MCP.md) | REST `/api/v1` 端點總表、scope、冪等／樂觀鎖／lease 慣例、錯誤格式、SSE、環境變數、MCP server、UI live 模式 |
| [`docs/DEVELOPER_GUIDE.md`](docs/DEVELOPER_GUIDE.md) | 本地開發、測試、CI、分支／PR、模組邊界、安全規則 |
| [`docs/PROJECT_HEALTH.md`](docs/PROJECT_HEALTH.md) | **專案體檢**：`GET /api/v1/health/project`（ready／blocking／warnings／next_steps） |
| [`docs/PROVIDER_SETUP_WIZARD.md`](docs/PROVIDER_SETUP_WIZARD.md) | **模型接入助手**：API 文件 → provider/adapter 草稿 → 一次性 key 連通測試 → 保存非機密配置 |
| [`docs/SECRET_SCAN.md`](docs/SECRET_SCAN.md) | **憑據掃描**：`scripts/secret_scan.py` 規則、白名單、行內忽略、CI job |
| [`docs/COMFYUI_IMAGE_GENERATION.md`](docs/COMFYUI_IMAGE_GENERATION.md) | **本地 ComfyUI 生圖（Krea2 白玉 AIO 文生圖）**：端點、參數、config 與限制 |
| [`docs/VIDEO_FACE_SWAP.md`](docs/VIDEO_FACE_SWAP.md) | **影片換臉 / 換人（本地 ComfyUI H3 FaceRefine＋官方 character-swap v1.1 guide-latent）**：功能、端點、參數、QA 身份門禁與限制 |
| [`docs/COMFYUI_VIDEO_GENERATION.md`](docs/COMFYUI_VIDEO_GENERATION.md) | **本地 ComfyUI 視頻生成（SingularityV3 / MiniMax H3 TimelineDirector）**：9 節點模板、TimelinePlanner 2 段＋SelfLift、GPU lease、提交時用 GPU、`#/comfyui-video` 前端與端點 |
| [`docs/SDK_AND_CLI.md`](docs/SDK_AND_CLI.md) | **Python SDK + CLI**：`tela_studio.Client` 方法／端點對照、錯誤、重試／逾時、分頁、CLI 子命令 |
| [`docs/EDITING_EFFECTS_AND_TEMPLATES.md`](docs/EDITING_EFFECTS_AND_TEMPLATES.md) | **剪輯效果與交付模板**：1080p／4K／9:16 模板、轉場／速度／畫中畫／水印、resolve-export 策略 |
| [`docs/AUDIO_LOUDNESS_MASTERING.md`](docs/AUDIO_LOUDNESS_MASTERING.md) | **成片音訊響度**：根因、修復與驗證（-16 LUFS／true peak） |
| [`docs/LIPSYNC_AND_MULTILINGUAL_DUBBING_REPORT.md`](docs/LIPSYNC_AND_MULTILINGUAL_DUBBING_REPORT.md) | **口型同步與多語言翻譯配音**：provider 自動註冊、Ollama options、支援與限制 |
| [`docs/LOCAL_LLM_STRATA.md`](docs/LOCAL_LLM_STRATA.md) | **本地 LLM Strata-compatible provider**：端點、金鑰來源、模型發現與安全設定 |
| [`docs/TELA_LEARN_INTEGRATION.md`](docs/TELA_LEARN_INTEGRATION.md) | **Tela 學習落地整合**：端點、設定、資料流與待接清單 |
| [`docs/TELA_PATHS_AND_FRAMES.md`](docs/TELA_PATHS_AND_FRAMES.md) | **路徑別名與幀數／尺寸／分窗數學** |
| [`docs/TELA_RULES_CAPS_PARAMS.md`](docs/TELA_RULES_CAPS_PARAMS.md) | **引擎參數規則、二進位能力探測與參數參考** |
| [`docs/TELA_SERVE_AND_ERRORS.md`](docs/TELA_SERVE_AND_ERRORS.md) | **tela serve 進程管理與引擎報錯目錄** |
| [`docs/TELA_WINDOWING_AND_METADATA.md`](docs/TELA_WINDOWING_AND_METADATA.md) | **長視頻分窗提示詞與成片內嵌元數據** |
| [`docs/TELA_FASTH3_PRESET_RECIPE.md`](docs/TELA_FASTH3_PRESET_RECIPE.md) | **FastH3 preset 欄位與 ComfyUI 參數對照** |
| [`docs/TRAINING_QUALITY_EVAL.md`](docs/TRAINING_QUALITY_EVAL.md) | **訓練品質級評估器（paired A/B VLM）與 A/B 盲評工具** |
| [`docs/CONFIG_DIAGNOSIS.md`](docs/CONFIG_DIAGNOSIS.md) | **配置级診斷**：連續失敗時指向 LoRA／加速／解析度等配置疑點 |
| [`docs/H3_PROMPT_COMPILE.md`](docs/H3_PROMPT_COMPILE.md) | **H3 提示詞編譯層**：確定性編譯／修補／校驗 |
| [`docs/PROMPT_COACH.md`](docs/PROMPT_COACH.md) | **promptCoach**：提示詞擴寫的格式錨點保護 |
| [`docs/SHOT_QA_REVIEWER_TEMPLATE.md`](docs/SHOT_QA_REVIEWER_TEMPLATE.md) | **逐鏡 QA 6 項模板**（VLM／Review reviewer） |
| [`docs/VIDEO_QA_PIPELINE.md`](docs/VIDEO_QA_PIPELINE.md) | **成片影片驗收流水線**：`python -m app.qa`／`tela-video-qa` |
| [`docs/RESOLVE_BRIDGE_AND_WEBHOOK.md`](docs/RESOLVE_BRIDGE_AND_WEBHOOK.md) | **Resolve Bridge 與交付 Webhook**：FCPXML／EDL 匯入、payload／HMAC／重試 |
| [`docs/NLE_IMPORT_VERIFICATION.md`](docs/NLE_IMPORT_VERIFICATION.md) | **FCPXML／EDL 轉場匯入驗證**（DaVinci Resolve） |
| [`docs/MULTI_GPU_RESEARCH.md`](docs/MULTI_GPU_RESEARCH.md) | **多卡 GPU 調研與裝置選擇** |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | 貢獻規則摘要與 PR 檢查清單 |
| [`frontend/README.md`](frontend/README.md) | 前端 15 頁、mock/live 切換、live 頁面與端點對照 |
| [`backend/app/mcp_server/README.md`](backend/app/mcp_server/README.md) | MCP server 工具目錄、設定範例、錯誤語意與限制 |
| [`backend/app/generation/README.md`](backend/app/generation/README.md) | generation 模組端點、wiring 與 worker 環境變數 |
| [`scripts/windows/README.md`](scripts/windows/README.md) | Windows 目錄／env／部署／備份／監控腳本使用說明 |
| [`scripts/adapters/README.md`](scripts/adapters/README.md) | 音訊／ASR／lipsync command adapter 契約與環境變數 |
| [`scripts/resolve/README.md`](scripts/resolve/README.md) | Resolve Bridge CLI 使用方式與限制 |
| [`scripts/ci/README.md`](scripts/ci/README.md) | CI jobs 對照與本機重現方式 |

## 已知限制與後續路線（摘要）

- **模型／引擎**：實際 checkpoint、VAE、text encoder、LoRA 權重不隨 repo 發布；`tela doctor` 需要本機安裝與模型後才會回 `ok=true`。真實 render 流程需依 [`docs/TELA_SERVE_AND_ERRORS.md`](docs/TELA_SERVE_AND_ERRORS.md) 設定。
- **真實 adapters**：TTS／音樂／音效／聲音克隆與訓練 trainer／evaluator／baker 預設仍是 deterministic fake；repo 提供可配置 `http`／`command` adapter 層，實際模型需自行安裝與設定環境變數。
- **交付**：`resolve_bridge` 為可選功能（`available`／`available_needs_resolve`）；會推送 FCPXML／EDL 至 DaVinci Resolve 並寫回 receipt artifact；ffmpeg 無 libass 時不燒錄字幕，`full_subs` 退回字幕 sidecar＋複製影片並在回應標明 `subtitle_burn_in_unsupported`。
- **VLM／Whisper**：VLM 僅影子模式；`/renders/{id}/vlm-review` 未配置 route／env 時回 503 `vlm_not_configured`；線上 VLM 需白名單。Whisper 需 `TELA_WHISPER_CMD` 或注入 provider，預設未配置，字幕／台詞核對會明確回報「無 transcript 來源」。
- **P1**：口型同步預設未配置（`POST /audio/lipsync` 回結構化 501 `lipsync_planned` 直到設定 adapter）、多語言翻譯配音、線上音樂／TTS／Dubbing 供應商 key 接入、多卡 GPU 真正並行、角色 embedding 等。
- **Windows 維運**：排程與環境變數需依實際主機設定；腳本不含主機／帳號資訊，請以 `-Root`／`TELA_WORKBENCH_ROOT` 設定自己的路徑。

## 安全與注意事項

- **不得提交任何密鑰或敏感資料**：token、PAT、SSH key、密碼、憑證、`.env` 或設定檔中的密文；提交前可跑 `python scripts/secret_scan.py`。
- **不得提交大型素材或模型**：AI 模型權重、影片素材、匯出成品、快取與資料庫檔案一律留在本機資料根目錄。
- 聲音克隆／配音僅可使用已取得同意且有授權紀錄的聲音；交付前須通過 `audio_license` gate。
- 本專案採用寬鬆的開源相容授權（各模組與第三方參考的 MIT／授權說明保留於對應文件與檔頭）；引用第三方模型或工具時請遵守其各自授權條款。
