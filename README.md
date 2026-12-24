# Tela Studio

**本地 AI 影片生產工作台（Local AI Video Production Workbench）**：以 Windows 11 + NVIDIA RTX 6000D 本機運算為核心，把「劇本 → 分鏡 → 提示詞 → 首幀／影片生成 → 審核 → 剪輯 → 字幕／配音 → 交付」整條流水線收進一個本地服務，並以 REST／MCP 對本地大模型與 agent（Agent A、agent-b、Agent C、Claude Code、Codex 等）開放控制介面。

所有程式、依賴、模型、快取、暫存、日誌與資料庫都放在本機工作磁碟 `<tela-root>`（不使用 `C:`），不依賴雲端服務；線上模型 API 為 opt-in，預設 `local_only`。

> **導覽**：設計規格見 [`docs/tela-h3-development-plan.md`](docs/tela-h3-development-plan.md)（v4.7）；**目前真正完成到哪裡、哪些仍是 mock／P1／待驗證**見 [`docs/IMPLEMENTATION_STATUS.md`](docs/IMPLEMENTATION_STATUS.md)；**給 owner 的最終交付摘要**見 [`docs/FINAL_DELIVERY_REPORT.md`](docs/FINAL_DELIVERY_REPORT.md)；**Windows `<tela-root>` 運維與部署**見 [`docs/OPERATIONS-P-WORKBENCH.md`](docs/OPERATIONS-P-WORKBENCH.md)；API／MCP 見 [`docs/API_AND_MCP.md`](docs/API_AND_MCP.md)；**Python SDK 與 CLI** 見 [`docs/SDK_AND_CLI.md`](docs/SDK_AND_CLI.md)；開發流程見 [`docs/DEVELOPER_GUIDE.md`](docs/DEVELOPER_GUIDE.md)。

## 專案定位

- **一個本地服務**：FastAPI 後端（`backend/app`，前綴 `/api/v1`、OpenAPI 3.1 共 133 paths、SSE）、React + Vite + TypeScript 前端工作台（`frontend`，15 頁）、MCP server（`tela-studio`，stdio + Streamable HTTP，90 個工具＝7 MVP＋83 REST，另加 13 靜態＋13 URI template 唯讀 `tela://` resources 與 4 個 prompt 模板）。
- **一條完整流程**：系列／集數 → 劇本與分鏡（結構化生成＋規則校驗）→ 提示詞工單（lease／nonce／簽名）→ 首幀／影片生成（tela 0.5.20 adapter、mock 引擎、GPU lease、任務佇列）→ 審核中心（Q0–Q3＋Q1a，自動建立 Q1／Q1a／pending Q2，VLM 影子預審）→ 剪輯（cuts／tracks／assemble／subtitles／dialogue-check）→ 音訊／配音（音樂音效、聲音卡／同意、配音、審批）→ 交付（deliverables、audit report、Resolve FCPXML／EDL 匯出）→ 訓練 Skill → 一鍵製作 `produce`。
- **一個本地工作室**：部署主機為 `gpu-host`（`127.0.0.1`，Windows 11 Pro for Workstations，SSH 使用者 `gpu-host\user`），專案根目錄 `<tela-root>`，tela `0.5.20 (abi v5)`，Ollama 0.40.21（模型 `qwen3-vl:8b`、`qwen3.5:27b`、`qwen38-uncensored:27b`）。M0 final 已補齊 H3 text encoder 與 checkpoint／LoRA（P: 自包含、無 symlink），`tela doctor --json` 回 `ok=true`、`missing_components=[]`。

## 核心原則

| 原則 | 實作方式 |
| --- | --- |
| **`<tela-root>` 零 `C:`** | `scripts/windows/env.ps1` 以行程內環境變數把 `TMP/TEMP`、各快取、`OLLAMA_MODELS`、`TELA_MODELS`、`TELA_CACHE`、`TELA_SPILL_DIR`、`TELA_OUTPUT_DIR` 全部重導 P:，`COMFYUI_MODELS=off`；後端 `Settings.data_root` 拒絕 `C:`；`core/guards.py` 啟動自檢；M0 cleanup 後 Machine PATH 的專案工具已改指 `<tela-root>\tools\...`；`zero-c-scan.ps1` 掃描 C: 新檔（OS 例外除外）；`c-write-allowlist.json` 記錄 28 個仍會寫 C: 的桌面程式／OS 例外。 |
| **人審關卡 Q0–Q3＋Q1a** | Q0 提示詞閘門（來源憑證、12.25s 時間軸結構、外部配音同意）擋渲染；Q1 影片技術檢查、Q1a 音訊技術檢查、Q2 內容人審、Q3 成片終審（擋交付）。自動化只會開 `pending` 人審，不會自動放行。 |
| **VLM 影子預審不自動放行** | `POST /renders/{id}/vlm-review` 一律 `shadow_only`，只寫影子建議，不改 Q2 佇列與判定；外部 VLM 供應商預設拒絕（需 `TELA_VLM_ALLOW_ONLINE=1`＋`TELA_VLM_ALLOWED_PROVIDERS`）。 |
| **`local_only` 與外送白名單** | `app.providers` 路由預設本地優先；外部 provider 需 per-series 白名單與資料類型白名單（預設拒絕）；呼叫前預扣預算、逐筆 ledger 記帳；禁止靜默換模型（降級發 `model.downgraded` 事件）。W5 音訊 HTTP adapter 另有外送封鎖（預設只允許 loopback／私有網段，公開 URL 需 `TELA_AUDIO_ALLOW_ONLINE=1`）。 |
| **聲音同意／授權 gate** | 聲音卡需 `consent_hash`＋`consent_scope`＋`expires_at` 才能配音／克隆；撤銷會級聯標記 `dubbing_jobs`／`audio_assets` 並阻擋交付；配樂／音效預設 `license_status=unverified`，未驗證不得進入交付；`GET /audio/delivery-gate` 與 `deliver` 的 `audio_license` gate 共同把關。 |
| **GPU lease** | 單卡單排程：`core/gpu_lease.py`（shared／exclusive、train 必須 exclusive、VRAM 上限與輕任務並行限制）；generation 佇列以 lease 准入並鏡射到 `gpu_lease` 表；佇列狀態可由 `GET /gpu/leases` 唯讀查詢。 |
| **審計／冪等／樂觀鎖** | 寫入型 REST 支援 `Idempotency-Key`（同 key 同內容重播、不同內容 409）；可變資源帶 `expected_version`（409 `stale_version`）；事件表有單調 cursor 與 SSE `/events`；`GET /audit/events`、單集 `audit-report` 與交付 `manifest`／`checksums` 可追溯。 |
| **權限與稽核** | API key 只存 SHA-256 hash；scope 分離 `read`/`produce`/`review`/`models`/`train`/`voice`/`admin`；可限系列；per-token rate limit 與每日寫入上限；`admin` token 僅允許本機 `127.0.0.1`／`::1`；高風險操作（訓練、聲音克隆等）走 approval 審批佇列。 |
| **密鑰不入 repo** | 真實 token／密鑰只存在 `<tela-root>\secrets`（M0 final 已將整個 `<tela-root>` ACL 收緊為 user／SYSTEM／Administrators）或環境變數；repo 只放 `.env.example` 與 placeholder。 |

## 目前完成範圍（摘要）

- **後端**：`/api/v1` 179 個 (method, path) 路由（146 個 OpenAPI paths，含重複掛載／別名）：系列／劇本／提示詞、生成／引擎／providers／路由／用量、審核 Q0–Q3＋Q1a／自動化／VLM 影子、後期剪輯／字幕／交付（真實 ffmpeg assemble）／Resolve 匯出、音樂音效／聲音卡／同意／配音／審批、訓練 Skill、Library（角色卡／場景卡／模型／上傳／資產／license）、Admin、Production 一鍵流程（produce full）、Operations 唯讀、SSE。W5 新增音訊／TTS／music／voice／training 的 **可配置真實 HTTP／command adapter 層**（預設仍 mock）。- **前端**：15 頁工作台；`VITE_API_MODE=mock`（預設，不發網路請求）與 `live`（15 頁皆有 live 分支或明確 mock 標示；W4 已接 Library 角色卡／場景卡／模型註冊／上傳與資產／license／聲音卡 PATCH／同意 metadata／Skill PATCH／Operations 唯讀；未接區塊標示「後端待接」）。
- **MCP**：`tela-studio` 90 工具（7 個 MVP 提示詞閉環工具＋83 個 REST 對應工具，含 `produce_episode`／`get_production`）；預設 base URL 對齊後端 8000。
- **Python SDK + CLI（`sdk/`）**：`tela-studio-sdk`（import `tela_studio`，純標準庫、零 runtime 依賴）＋ `tela-studio`／`python -m tela_studio` CLI；覆蓋 26 個常用 `/api/v1` 端點方法（health/status、series/episodes 讀寫、script 讀寫、render 提交／輪詢／取消、QA review queue／audit report、deliver、resolve-export、webhooks outbox、gpu/leases、ops runs、assets 分頁與後端過濾）＋ `iter_assets` 分頁迭代輔助；統一 `TelaStudioError`（`code`／`details`／`request_id`）、安全重試／逾時策略、`--json` 輸出；詳見 [`docs/SDK_AND_CLI.md`](docs/SDK_AND_CLI.md)。
- **音訊／訓練真實 adapter（W5）**：`TELA_AUDIO_ADAPTER_MODE`／`TELA_<CAP>_ADAPTER_MODE`＝`mock|http|command`（music／sfx／tts／voice design／clone）、`TELA_TRAINING_ADAPTER`／`TELA_TRAINER_ADAPTER`／`TELA_EVALUATOR_ADAPTER`／`TELA_BAKER_ADAPTER`＝`mock|command`；未設定時仍為 deterministic fake。實際模型（ACE-Step 1.5、Qwen3-TTS、VoxCPM2、外部 trainer／`tela quantize --lora`）**尚未安裝／未真跑**，目前僅以 MockTransport／注入 runner 測試。
- **Windows M0／部署**：`scripts/windows/**`（P: 目錄、env、工具／模型搬移、ACL 探測、C: 掃描、工具驗證、tela 探測、部署腳本、Ollama 切 P:、M0 decisions／final／cleanup），已在 `gpu-host` 實測。M0 final：H3 模型補齊（10 個模型／權重檔＋3 個 manifest JSON，共 13 檔／125,762,930,583 bytes／無 symlink）、舊 C: 資料備份到 `<archive-root>` 後清理、整個 `<tela-root>` ACL 收緊、停用 17 個非必要背景排程。M0 cleanup：再備份清理 51 項殘留（468,989 檔／53,385,884,451 bytes／回收約 40.68 GB，C: free 261.53 GB）、Machine/User PATH 指向 P: 工具、allowlist 28 entries。**最新完整部署驗證紀錄**：`main` @ `e682e0e`（`360 檔／6,535,744 bytes`、Windows `783 passed, 2 skipped in 212.48s`；見 [`scripts/windows/DEPLOY-VERIFY-FINAL.md`](scripts/windows/DEPLOY-VERIFY-FINAL.md) §W5；`e682e0e..main` 其後僅 docs 變更（PR #46–#49），部署 commit 仍 `e682e0e`）。
- **真機驗證（W4 real smoke，2026-12-20）**：`tela doctor` `ok=true`、`missing_components=[]`；`tela serve`（P: preset `m0-fl2va-pruned-int8.txt`）ready 40.3–54.3s；真實首幀 512x512 PNG 4.47s；真實短影片 39 frames／1.625s／512x512 h264（SSE 69 events）；`DELETE /v1/videos/{id}` 對 queued／in_progress／completed 皆成功；`/free` 約 16.1s；Ollama `qwen3-vl:8b` chat（12.98s）與 vision（166.99s）經 `OllamaProvider`／`ProviderRouter` 成功。詳見 [`scripts/windows/REAL-SMOKE-REPORT.md`](scripts/windows/REAL-SMOKE-REPORT.md)。
- **仍是 mock／P1／待驗證**：音訊／訓練真實模型與線上服務未安裝未真跑、`ProviderRuntime` 開機仍只註冊 `FakeProvider`（`OllamaProvider` 已真機直連驗證但未做開機自動註冊）、Resolve Bridge 已落地並於 gpu-host 真機 headless 匯入 Ollie FCPXML（GUI/渲染/EDL/SRT 置入仍有部分限制，見 [`docs/RESOLVE_BRIDGE_AND_WEBHOOK.md`](docs/RESOLVE_BRIDGE_AND_WEBHOOK.md)）、lip sync（501）、多語言翻譯配音、Whisper 預設未配置、本地 VLM 影子路由已於主機真跑（真 `qwen3-vl:8b`，見 [`docs/VLM_REVIEW_REAL_RUN.md`](docs/VLM_REVIEW_REAL_RUN.md)）、線上 VLM provider 未用真 key、`tela` 預設 preset 期待的 v1.3 checkpoint 與 2D Image VAE 仍缺（目前用 P: presets）、長片 12.25s／整集 render 尚未在主機跑、TelaOllama 未實機 reboot 驗證、無每日自動備份、部分 C: 資料保留（.agent-b／Agent A Agent C runtime／桌面程式等）、全局 `TELA_*` env 未設定（指令須 dot-source `env.ps1`）。完整清單見 [`docs/IMPLEMENTATION_STATUS.md`](docs/IMPLEMENTATION_STATUS.md)。

## 快速上手

### 1. 後端（FastAPI + pytest）

需求：Python ≥ 3.12（CI 用 3.12；Windows 主機 `.venv` 為 3.14.7）。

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

- 後端 port 預設 **8000**（`TELA_PORT` 可覆寫；計劃書舊值 7860 未採用）。`Settings.data_root` 在 Windows 預設 `<tela-root>`，其他 OS 預設 `~/.tela`，`TELA_DATA_ROOT` 可覆寫，但 **`C:` 會被拒絕**。
- `GET /api/v1/health` 免認證（回 `{"status":"ok"}`）；其餘 `/api/v1` 端點需 `Authorization: Bearer <token>`（API key 由 admin 透過 `POST /api/v1/api-keys` 建立，或以 `app.core.auth.provision` 發放；明文只在建立回應出現一次）。FastAPI 預設另提供 `/docs` 與 `/openapi.json`。
- 測試全部以 mock／fake 執行，不需 GPU、tela、Ollama 或網路（音訊／訓練真實 adapter 測試用 `httpx.MockTransport`／注入 runner／假 subprocess）。目前 `backend/tests` 共 86 個測試檔；W5 adapter 本機（macOS Python 3.12 venv）紀錄 **785 passed**（驗收 2026-12-20 獨立實跑 785 passed in 96.01s）；Windows 真機最新紀錄為 `main` @ `e682e0e` **783 passed, 2 skipped in 212.48s**（驗收獨立重跑 783 passed, 2 skipped in 214.54s；見 `DEPLOY-VERIFY-FINAL.md` §W5）。

### 2. 前端（React + Vite + TypeScript）

需求：Node.js ≥ 20.19（CI 用 22；主機實測 v24.19.0／npm 11.17.0）。

```bash
cd frontend
npm ci
npm run dev          # http://127.0.0.1:5173；/api 代理到後端（預設 127.0.0.1:8000）
npm run typecheck    # tsc --noEmit
npm run build        # tsc --noEmit + vite build → dist/
npm run smoke        # Vite SSR 冒煙（不發真 HTTP）
npx playwright install chromium
npm run test:e2e     # Playwright 真實瀏覽器 E2E（15 個 live 頁／68 tests；route fixtures，不需後端）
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
ℹ️ MCP client 的預設 base URL 已對齊後端 `Settings.port`：`http://127.0.0.1:8000/api/v1`（計劃書舊值 7860 未採用）；若後端以 `TELA_PORT` 改 port，請同步設 `TELA_STUDIO_API_URL`（或 `TELA_STUDIO_BASE_URL`／`--base-url`）。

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
- SDK／CLI 覆蓋清單、錯誤／重試／逾時與分頁策略、測試與本機 uvicorn 冒煙紀錄、限制見 [`docs/SDK_AND_CLI.md`](docs/SDK_AND_CLI.md)。

### 5. Windows `<tela-root>` 部署與運維

部署腳本 `scripts/windows/deploy-app.ps1` 把 repo 封存檔安全部署到 `<tela-root>\app`（保留 `.venv`、不碰其他目錄、不寫 C:）。標準流程：`git archive` → `scp` 到 `<tela-root>\temp` → 遠端 `deploy-app.ps1 -Source ... -Branch ... -CommitSha ... -BuildFrontend`（先在 staging 建置 `frontend\dist` 成功才替換 `app`，失敗不動 Target；後端同源提供 `GET`/`HEAD` `/`、`/assets/*`、`/sw.js`、`/manifest.webmanifest`，未建置時回 503 `frontend_not_built`）→ 在 dot-source 過 `env.ps1` 的 PowerShell 內 `pip install -e ".[test,mcp]"`、`ruff check .`、`pytest`、uvicorn smoke（含 `GET /` 前端冒煙）、`zero-c-scan.ps1`。完整步驟與實測紀錄見 [`scripts/windows/README-deploy.md`](scripts/windows/README-deploy.md)、[`scripts/windows/DEPLOY-VERIFY-FINAL.md`](scripts/windows/DEPLOY-VERIFY-FINAL.md) 與 [`scripts/windows/REAL-SMOKE-REPORT.md`](scripts/windows/REAL-SMOKE-REPORT.md)。

主機設定摘要：
- 工作排程 `TelaOllama`（AtStartup／SYSTEM）以 `<tela-root>\tools\ollama\ollama.exe serve` 在 `127.0.0.1:11434` 提供 3 個模型；stop→start 循環已驗證，**AtStartup 實機 reboot 尚未驗證**。
- tela CLI 在 `<tela-root>\tools\tela\bin\tela.exe`（0.5.20）；Machine PATH 已含 `<tela-root>\tools\{python,python\Scripts,node,git\cmd,ffmpeg\bin,tela\bin,ollama}`，新 session 的 `tela`／`ffmpeg`／`git`／`python`／`node`／`npm`／`ollama` 都解析到 P:。但**全域 `TELA_*` 變數未設定**，專案指令仍須先 `. '<tela-root>\scripts\windows\env.ps1' -Quiet`（否則 `tela doctor` 會讀預設 `D:\Models\ComfyUI` 並回 `ok=false`）。
- 模型目錄 `<tela-root>\models\h3`（`TELA_MODELS`）：3 checkpoints、1 text encoder、2 VAEs、2 LoRAs（10 個模型／權重檔＋3 個 manifest JSON，共 13 檔／125,762,930,583 bytes、無 symlink、`self_contained=true`）；`tela doctor --json` `ok=true`、`abi_version=5`、`missing_components=[]`。內建 default preset 指定的 `Minimax-h3_Singularity_ref2va_Pruned_v1.3_int8.safetensors` 全機找不到（未假造），請用 P: preset（`<tela-root>\config\tela-presets\m0-fl2va-pruned-int8.txt` 或 Ref2VA 的 `m0-ref2va-pruned-int8.txt`，repo 鏡像 `config/tela-presets/`）；`m0-singularity-ref2va-v2.txt` 的 v2 checkpoint（1035 tensors、`time_embedder`）與 tela 0.5.20 不相容（serve 前先跑 `python -m app.engine.tela_preflight --preset ...`）；2D Image VAE `minimax_h3_image_vae_fp16.safetensors` 仍缺（image 模式 fallback 3D video VAE）。
- `<tela-root>` ACL 已收緊（Protected=True；只留 `gpu-host\user`、`SYSTEM`、`Administrators` FullControl），`secrets` 維持收緊未放大；C: 舊資料備份在 `<archive-root>\`（`c-drive-cleanup-20261220-0545`、`c-drive-cleanup-final-20261220-080510`），**尚未有每日自動備份**。
- 細節、回滾與故障排查見 [`docs/OPERATIONS-P-WORKBENCH.md`](docs/OPERATIONS-P-WORKBENCH.md)。

### 6. 常用指令

| 用途 | 指令 |
| --- | --- |
| 後端測試（CI 等效） | `scripts/ci/run_backend_tests.sh`，或 `cd backend && python -m pip install -e ".[mcp,test]" && python -m pip install -e ../sdk && python -m ruff check . ../sdk && python -m compileall -q app tests ../sdk && python -m pytest -q` |
| SDK／CLI 測試 | `cd backend && python -m pytest tests/test_sdk_client.py tests/test_sdk_integration.py tests/test_sdk_cli.py -q` |
| 前端建置（CI 等效） | `scripts/ci/run_frontend_build.sh`，或 `cd frontend && npm ci && npm run build` |
| YAML 語法檢查 | `.venv/bin/python scripts/ci/validate_yaml.py` |
| MCP 測試 | `cd backend && python -m pytest tests/test_mcp_*.py -q` |
| Windows：套用 P: 環境變數（**所有專案指令前必做**） | `. '<tela-root>\scripts\windows\env.ps1' -Quiet`（只影響目前 PowerShell 與子行程） |
| Windows：建立 P: 目錄 | `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\windows\setup-p-dirs.ps1` |
| Windows：C: 零寫入掃描 | `.\scripts\windows\zero-c-scan.ps1 -Baseline`（首次）／`.\scripts\windows\zero-c-scan.ps1`（監控；先 dot-source `env.ps1`） |
| Windows：tela 能力探測／doctor | `.\scripts\windows\probe-tela.ps1`；`& '<tela-root>\tools\tela\bin\tela.exe' doctor --json` |
| Windows：tela 臨時 serve（真機） | 先 preflight：`python -m app.engine.tela_preflight --preset '<tela-root>\config\tela-presets\m0-fl2va-pruned-int8.txt' --models '<tela-root>\models\h3'`；再 `& '<tela-root>\tools\tela\bin\tela.exe' serve --preset '<tela-root>\config\tela-presets\m0-fl2va-pruned-int8.txt' --listen 127.0.0.1:18767`（Ref2VA 換 `m0-ref2va-pruned-int8.txt`；測完停止，勿佔 8765／8000／11434） |
| Windows：部署 app | `.\scripts\windows\deploy-app.ps1 -Source '<tela-root>\temp\<archive>' -Branch main -CommitSha <sha>` |
| Windows：M0 final／cleanup（owner 授權；先備份） | `.\scripts\windows\apply-owner-m0-final.ps1`／`.\scripts\windows\apply-owner-m0-cleanup.ps1`（詳見 `docs/OPERATIONS-P-WORKBENCH.md` §4） |

## 倉庫結構

```text
backend/
  app/
    main.py            # FastAPI create_app：lifespan、CORS、各 router 掛載順序
    api/               # core：/health、/system/host、/jobs、/events SSE、prompt-tasks
    core/              # 認證/scope、設定、SQLite、錯誤格式、事件、gpu_lease、guards、jobobject
    engine/            # tela 0.5.20 HTTP/CLI adapter、mock 引擎
    jobs/              # 佇列／排程／SQLite store／Windows Job Object subprocess runner
    providers/         # Ollama／OpenAI-compatible／fake providers、路由、帳本、secrets
    pipeline/          # 系列、集數、劇本與分鏡、規則校驗、提示詞工單
    reviews/           # Q0/Q1/Q1a/Q2/Q3、VLM 影子 runner、審核自動化、audit report
    generation/        # 引擎管理、render/retake、jobs、providers/routes/usage、worker
    delivery/          # cuts/tracks、assemble（真 ffmpeg）、subtitles、dialogue-check、deliver、resolve export
    audio/ + audio_api/# 音樂/音效、聲音卡/同意、配音、審批佇列、audio delivery gate、W5 http/command adapters
    training/          # 訓練資料集/snapshot、訓練 job、評測、Skill（預設 fake；W5 command adapters）
    library/           # 角色卡、場景卡、模型註冊、上傳/資產、license、Operations 唯讀
    admin_api/         # api-keys、agents/connections、assets、audit events、CORS allowlist
    production/        # 一鍵製作 orchestrator（validate→…→awaiting_human_review）
    mcp_server/        # tela-studio MCP server（stdio/HTTP、90 工具、README）
  tests/               # 133 個測試檔（含 SDK/CLI 3 檔），pytest 全套（mock/fake，無網路）
  pyproject.toml
frontend/              # React 18 + Vite 7 + TS 工作台（15 頁，mock/live 模式）
sdk/                   # tela-studio-sdk（tela_studio Python SDK＋tela-studio CLI，純標準庫）
scripts/
  ci/                  # CI 等效本機指令與 YAML 檢查
  windows/             # M0（decisions/final/cleanup）／部署／Ollama／tela probe PowerShell 腳本與報告
docs/                  # 開發計劃書 v4.7、拓撲圖、運維／API／狀態／開發／最終交付報告
.github/workflows/ci.yml
```

## 文件導覽

| 文件 | 說明 |
| --- | --- |
| [`docs/FINAL_DELIVERY_REPORT.md`](docs/FINAL_DELIVERY_REPORT.md) | **最終交付摘要（owner 版）**：整體完成度、架構、功能清單、真機驗證證據、安全政策、已知限制、運維指令與後續優先級 |
| [`docs/IMPLEMENTATION_STATUS.md`](docs/IMPLEMENTATION_STATUS.md) | **現行實作狀態**：P0/P1 功能矩陣、仍 mock／placeholder 清單、W4/W5 變更、測試與 CI 狀態、下一步建議 |
| [`docs/OPERATIONS-P-WORKBENCH.md`](docs/OPERATIONS-P-WORKBENCH.md) | **Windows 11／RTX 6000D `<tela-root>` 運維手冊**：目錄、env 變數、M0 decisions/final/cleanup、TelaOllama、tela 0.5.20、真實 adapter 設定、ACL、allowlist、備份、回滾、故障排查 |
| [`docs/API_AND_MCP.md`](docs/API_AND_MCP.md) | REST `/api/v1` 端點總表（本分支 `tela-health-wizard` 實測 245 method-path pairs／205 paths）、scope、冪等／樂觀鎖／lease 慣例、錯誤格式、SSE、環境變數、MCP server（98 工具＝7 MVP＋91 REST、21 靜態＋13 template resources）、UI live 模式、安全注意事項 |
| [`docs/PROJECT_HEALTH.md`](docs/PROJECT_HEALTH.md) | **專案體檢**：`GET /api/v1/health/project`（ready／blocking／warnings／next_steps＋services／last_failure／config_diagnosis）、檢查項、scope、總覽面板、測試與限制 |
| [`docs/PROVIDER_SETUP_WIZARD.md`](docs/PROVIDER_SETUP_WIZARD.md) | **模型接入助手**：API 文件 → provider/adapter 草稿（LLM 或靜態模板）→ 一次性 key 連通測試 → 保存非機密配置；`/providers/setup*` 端點、表結構、前端分頁、測試與限制 |
| [`docs/SECRET_SCAN.md`](docs/SECRET_SCAN.md) | **憑據掃描**：`scripts/secret_scan.py` 規則、白名單、行內忽略、CI `secret-scan` job、測試與限制 |
| [`docs/COMFYUI_IMAGE_GENERATION.md`](docs/COMFYUI_IMAGE_GENERATION.md) | **本地 ComfyUI 生圖（Krea2 白玉 AIO 文生圖）**：ComfyUI 啟動／模型路徑、`/api/v1/images/*` 端點與全部微調參數、`config/image-presets`、前端「生圖」頁（狀態／表單／輪詢／畫廊／Lightbox／歷史）、artifact metadata、測試與 gpu-host 真機結果、故障排查 |
| [`docs/VIDEO_FACE_SWAP.md`](docs/VIDEO_FACE_SWAP.md) | **影片換臉 / 換人（本地 ComfyUI H3 FaceRefine）**：功能與流水線、`/api/v1/face-swap/*` 端點與參數、ComfyUI 節點／模型路徑與啟動、GPU 串行＋取消、前端「影片換臉 / 換人」頁、QA、限制與許可、故障排查、測試與真機狀態 |
| [`docs/HOST_ENV_REDIRECT.md`](docs/HOST_ENV_REDIRECT.md) | **Windows 主機環境變數重導／稽核**：`env.ps1` 與 Machine/User 差異、`scripts/windows/sync-host-env.ps1`（Verify 只讀／Apply／Restore）、gpu-host 只讀核查結果（`drift 6`／`missing 13`，未改主機）與 Owner 決策建議 |
| [`docs/SDK_AND_CLI.md`](docs/SDK_AND_CLI.md) | **Python SDK + CLI**：`tela_studio.Client` 方法／端點對照、統一錯誤、重試／逾時、分頁、`tela-studio` 子命令與 `--json` 輸出、測試與本機冒煙、限制 |
| [`docs/EDITING_EFFECTS_AND_TEMPLATES.md`](docs/EDITING_EFFECTS_AND_TEMPLATES.md) | **剪輯效果與交付模板**：1080p／4K／9:16 模板（`fit=auto` 近比例自動 crop／pad letterbox、fps／碼率、音訊 copy 保持 -16 LUFS、單次模板＋字幕燒錄）、tela 32 倍數生成映射、轉場／速度（不變調／變調）／畫中畫／水印／sharpen＋eq 的 API 與 ffmpeg 對照、resolve-export 特效近似策略、範例與限制 |
| [`docs/DEVELOPER_GUIDE.md`](docs/DEVELOPER_GUIDE.md) | 本地開發、測試、CI、分支／PR、worktree／worker 協作、Windows 部署、模組邊界、安全規則 |
| [`docs/VIDEO_QA_PIPELINE.md`](docs/VIDEO_QA_PIPELINE.md) | **成片影片驗收流水線**：`python -m app.qa` / `tela-video-qa`（L1 技術、L2 剪輯結構對帳、L3 自包含 HTML 審片報告＋可選 VLM 影子複核、L4 回歸基線）、expected spec schema／Tela manifest adapter、閾值與 rubric、CI 接入、已知限制 |
| [`docs/VLM_REVIEW_REAL_RUN.md`](docs/VLM_REVIEW_REAL_RUN.md) | **VLM 影子複核主機實跑報告**：gpu-host 真 Ollama `qwen3-vl:8b` 跑通 `POST /renders/{id}/vlm-review`、環境變數與 `review.vlm` route 配法、耗時／usage／shadow/gate 行為、邊界（空白幀／逾時／503）與修正 |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | 貢獻規則摘要與 PR 檢查清單（完整流程連到 `docs/DEVELOPER_GUIDE.md`） |
| [`docs/tela-h3-development-plan.md`](docs/tela-h3-development-plan.md) | Tela H3 本地影片生產工作台 開發計劃書 **v4.7**（權威設計規格；規劃內容不等於已完成） |
| [`docs/tela-studio-topology-v47-18c5298a.html`](docs/tela-studio-topology-v47-18c5298a.html) | Tela Studio 系統拓撲圖 v47（以瀏覽器開啟） |
| [`scripts/windows/README.md`](scripts/windows/README.md) | M0 遷移／final／cleanup 腳本說明與執行步驟 |
| [`scripts/windows/README-deploy.md`](scripts/windows/README-deploy.md) | 部署腳本參數、流程與 W2/W3 實測紀錄 |
| [`scripts/windows/M0-DECISIONS-REPORT.md`](scripts/windows/M0-DECISIONS-REPORT.md) | Owner 決策 item 5：模型搬移、secrets ACL、Ollama 切 P:、舊排程停用報告 |
| [`scripts/windows/M0-FINAL-REPORT.md`](scripts/windows/M0-FINAL-REPORT.md) | Owner 決策 item 6：H3 模型補齊／P: 自包含、C: 備份清理、全 P: ACL 收緊、背景服務停用、allowlist 報告 |
| [`scripts/windows/M0-CLEANUP-REPORT.md`](scripts/windows/M0-CLEANUP-REPORT.md) | Item 17 最終收尾：剩餘 C: 備份清理、PATH 指向 P: 工具、allowlist 28 entries、背景服務確認報告 |
| [`scripts/windows/TELA-0.5.20-PROBE.md`](scripts/windows/TELA-0.5.20-PROBE.md) | tela 0.5.20 能力探測報告（CLI/doctor/serve HTTP） |
| [`scripts/windows/REAL-SMOKE-REPORT.md`](scripts/windows/REAL-SMOKE-REPORT.md) | W4 真機 smoke：最新 main 部署、真實 tela 首幀／短影片／SSE／cancel／free、Ollama chat/vision 驗證 |
| [`scripts/windows/DEPLOY-VERIFY-FINAL.md`](scripts/windows/DEPLOY-VERIFY-FINAL.md) | `main` 重新部署與驗證紀錄（部署／pip／ruff／pytest／Job Object 真機 smoke／uvicorn／前端／C: 觀察；以最新節為準） |
| [`frontend/README.md`](frontend/README.md) | 前端 15 頁、mock/live 切換、live 頁面與端點對照、仍 mock 清單 |
| [`backend/app/mcp_server/README.md`](backend/app/mcp_server/README.md) | MCP server 工具目錄（90）、設定範例、錯誤語意與限制 |
| [`backend/app/generation/README.md`](backend/app/generation/README.md) | generation 模組端點、wiring 與 worker 環境變數 |
| [`docs/RESOLVE_BRIDGE_AND_WEBHOOK.md`](docs/RESOLVE_BRIDGE_AND_WEBHOOK.md) | Resolve Bridge 落地（環境調查、真機 headless 演練、回執）與交付 Webhook（payload／HMAC／重試） |
| [`scripts/resolve/README.md`](scripts/resolve/README.md) | Resolve Bridge CLI 使用方式與限制 |
| [`scripts/ci/README.md`](scripts/ci/README.md) | CI jobs 對照與本機重現方式 |

## 已知限制與後續路線（摘要）

- **模型／引擎**：M0 final 已補齊 text encoder 與 3 checkpoints／2 VAEs／2 LoRAs，`tela doctor` 回 `ok=true`、`missing_components=[]`；W4 real smoke 已真機驗證 512x512 首幀（4.47s）與 512x512 短影片（39 frames／1.625s、h264、SSE 69 events）。仍缺：內建 default preset 指定的 `Minimax-h3_Singularity_ref2va_Pruned_v1.3_int8.safetensors`（改用 P: presets）與 2D Image VAE `minimax_h3_image_vae_fp16.safetensors`；12.25s／整集長片真實 render、`--audio`／`--lora`／`--vram-budget` 真機流程尚未跑。
- **真實 adapters**：TTS／音樂／音效／聲音克隆與訓練 trainer／evaluator／baker 預設仍是 deterministic fake；W5 已提供可配置 `http`／`command` adapter 層（env 與契約見 `docs/OPERATIONS-P-WORKBENCH.md` §3.3），但 **ACE-Step 1.5、Qwen3-TTS、VoxCPM2、外部 trainer（miles-diffusion／ai-toolkit／musubi／Unsloth）、`tela quantize --lora` 尚未安裝／未真跑**；`ProviderRuntime` 預設只註冊 `FakeProvider`，本地 Ollama 真機 chat/vision 已以 `OllamaProvider` 直連驗證但尚未做開機自動註冊；`OllamaProvider` 尚無 `think`／`options`（`qwen3.5:27b` thinking 會 timeout）。
- **交付**：`resolve_bridge` 真實狀態（`available`／`available_needs_resolve`）；`POST /episodes/{ep}/resolve-bridge` 可推送 FCPXML／EDL 至 DaVinci Resolve 並寫回 `resolve_bridge_receipt` artifact（gpu-host Resolve Studio 21.2.0.5 `-nogui` 真機匯入 Ollie 294 幀成功；SRT scripting 限制與未在 Resolve 渲染等見 [`docs/RESOLVE_BRIDGE_AND_WEBHOOK.md`](docs/RESOLVE_BRIDGE_AND_WEBHOOK.md)）；交付 Webhook（`TELA_WEBHOOK_URL`，JSON POST＋可選 HMAC-SHA256（覆蓋 timestamp）、重試／timeout／總時間預算／host allowlist 與 ALLOW_ONLINE DNS 檢查，`episode.delivered`／`resolve_bridge.completed`，失敗寫 `webhook_outbox`＋resend 端點）已實作，`POST /webhooks` 訂閱管理端點仍未做；ffmpeg 無 libass 時不燒錄字幕，`full_subs` 退回字幕 sidecar＋複製影片並在回應標明 `subtitle_burn_in_unsupported`。
- **VLM／Whisper**：VLM 僅影子模式；本地 Ollama `qwen3-vl:8b` vision 已在 real smoke 直連驗證（166.99s），但 `/renders/{id}/vlm-review` 預設未配置 route／env 時仍回 503 `vlm_not_configured`；線上 VLM 未用真 key（需白名單）。Whisper 需 `TELA_WHISPER_CMD` 或注入 provider，預設未配置，字幕／台詞核對會明確回報「無 transcript 來源」。
- **P1**：口型同步（`POST /audio/lipsync` 固定 501 `lipsync_planned`）、多語言翻譯配音與時間重排、線上音樂／TTS／Dubbing 供應商實際 key 接入、`POST /webhooks` 訂閱管理端點（出站交付 Webhook 已實作）、多卡 GPU、角色 embedding、A/B 盲審提交端點、artifact／render 刪除等。（MCP resources/prompts 已補：唯讀 `tela://` resources 13＋13 與 4 個 prompt 模板，見 `docs/API_AND_MCP.md` §6.2.1／§6.2.2。）
- **Windows 維運**：`TelaOllama` 的 AtStartup 尚未經實機 reboot 驗證；無每日自動備份／還原驗證（Operations API 唯讀）；C: 仍保留桌面 App 與 Agent A Agent C runtime（`C:\Users\user\AppData\Local\agent-c` 10.67 GB）、`.agent-b`、Agent B、C:\Python314 等（allowlist 28 entries 記錄，未停用）；全域 `TELA_*`／`TMP` 等未重導（專案指令須 dot-source `env.ps1`）。
- **CI**：`backend`（Python 3.12：`ruff check .` gating lint＋安裝 ffmpeg＋compileall＋pytest）、`frontend`（Node 22：npm ci＋build＋`npx playwright install --with-deps chromium`＋`npm run test:e2e`，Chromium headless／route fixtures，15 頁／68 tests）、`detect-windows-scripts`＋`windows-scripts`（PowerShell 語法＋YAML）；沒有 coverage 上傳、沒有 Windows backend/frontend 測試。PR #44／#45 與 merge 後 `main` @ `e682e0e` 的 CI run 皆成功（`gh run list`，2026-12-20）。

## 注意事項

- 本倉庫為 **private（私有）**，僅供授權人員存取；請勿將內容公開或轉為 public。
- **不得提交任何密鑰或敏感資料**：token、PAT、SSH key、deploy key、密碼、憑證、`.env` 或設定檔中的密文。
- **不得提交大型素材或模型**：AI 模型權重、影片素材、匯出成品、快取與資料庫檔案一律留在 `<tela-root>`。
- 開發與執行時所有路徑限制在 `<tela-root>`；請勿在系統磁碟 `C:` 建立專案檔案（`C:` 僅作為唯讀來源與 OS）。
- 聲音克隆／配音僅可使用已取得同意且有授權紀錄的聲音；交付前須通過 `audio_license` gate。
