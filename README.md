# Tela Studio

**本地 AI 影片生產工作台（Local AI Video Production Workbench）**：以 Windows 11 + NVIDIA RTX 6000D 本機運算為核心，把「劇本 → 分鏡 → 提示詞 → 首幀／影片生成 → 審核 → 剪輯 → 字幕 → 交付」整條流水線收進一個本地服務，並以 REST／MCP 對本地大模型與 agent（Agent A、agent-b、Agent C、Claude Code、Codex 等）開放控制介面。

所有程式、依賴、模型、快取、暫存、日誌與資料庫都放在本機工作磁碟 `<tela-root>`（不使用 `C:`），不依賴雲端服務；線上模型 API 為 opt-in，預設 `local_only`。

> **導覽**：設計規格見 [`docs/tela-h3-development-plan.md`](docs/tela-h3-development-plan.md)（v4.7）；**目前真正完成到哪裡、哪些仍是 mock／P1／待驗證**見 [`docs/IMPLEMENTATION_STATUS.md`](docs/IMPLEMENTATION_STATUS.md)；**Windows `<tela-root>` 運維與部署**見 [`docs/OPERATIONS-P-WORKBENCH.md`](docs/OPERATIONS-P-WORKBENCH.md)；API／MCP 見 [`docs/API_AND_MCP.md`](docs/API_AND_MCP.md)；開發流程見 [`docs/DEVELOPER_GUIDE.md`](docs/DEVELOPER_GUIDE.md)。

## 專案定位

- **一個本地服務**：FastAPI 後端（`backend/app`，前綴 `/api/v1`、OpenAPI 3.1、SSE）、React + Vite + TypeScript 前端工作台（`frontend`，15 頁）、MCP server（`tela-studio`，stdio + Streamable HTTP，90 個工具）。
- **一條完整流程**：系列／集數 → 劇本與分鏡（結構化生成＋規則校驗）→ 提示詞工單（lease／nonce／簽名）→ 首幀／影片生成（tela 0.5.20 adapter、mock 引擎、GPU lease、任務佇列）→ 審核中心（Q0–Q3＋Q1a，VLM 影子預審）→ 剪輯（cuts／tracks／assemble／subtitles／dialogue-check）→ 交付（deliverables、audit report、Resolve FCPXML／EDL 匯出）。
- **一個本地工作室**：部署主機為 `gpu-host`（`127.0.0.1`，Windows 11 Pro for Workstations，SSH 使用者 `gpu-host\user`），專案根目錄 `<tela-root>`，tela `0.5.20 (abi v5)`，Ollama 0.40.21（模型 `qwen3-vl:8b`、`qwen3.5:27b`、`qwen38-uncensored:27b`）。

## 核心原則

| 原則 | 實作方式 |
| --- | --- |
| **`<tela-root>` 零 `C:`** | `scripts/windows/env.ps1` 以行程內環境變數把 `TMP/TEMP`、各快取、`OLLAMA_MODELS`、`TELA_MODELS`、`TELA_CACHE`、`TELA_SPILL_DIR`、`TELA_OUTPUT_DIR` 全部重導 P:，`COMFYUI_MODELS=off`；後端 `Settings.data_root` 拒絕 `C:`；`core/guards.py` 啟動自檢；`zero-c-scan.ps1` 掃描 C: 新檔（OS 例外除外）。 |
| **人審關卡 Q0–Q3＋Q1a** | Q0 提示詞閘門（來源憑證、12.25s 時間軸結構、外部配音同意）擋渲染；Q1 影片技術檢查、Q1a 音訊技術檢查、Q2 內容人審、Q3 成片終審（擋交付）。自動化只會開 `pending` 人審，不會自動放行。 |
| **VLM 影子預審不自動放行** | `POST /renders/{id}/vlm-review` 一律 `shadow_only`，只寫影子建議，不改 Q2 佇列與判定；外部 VLM 供應商預設拒絕（需 `TELA_VLM_ALLOW_ONLINE=1`＋`TELA_VLM_ALLOWED_PROVIDERS`）。 |
| **`local_only` 與外送白名單** | `app.providers` 路由預設本地優先；外部 provider 需 per-series 白名單與資料類型白名單（預設拒絕）；呼叫前預扣預算、逐筆 ledger 記帳；禁止靜默換模型（降級發 `model.downgraded` 事件）。 |
| **聲音同意／授權 gate** | 聲音卡需 `consent_hash`＋`consent_scope`＋`expires_at` 才能配音／克隆；撤銷會級聯標記 `dubbing_jobs`／`audio_assets` 並阻擋交付；配樂／音效預設 `license_status=unverified`，未驗證不得進入交付；`GET /audio/delivery-gate` 與 `deliver` 的 `audio_license` gate 共同把關。 |
| **GPU lease** | 單卡單排程：`core/gpu_lease.py`（shared／exclusive、train 必須 exclusive、VRAM 上限與輕任務並行限制）；generation 佇列以 lease 准入並鏡射到 `gpu_lease` 表；佇列狀態可由 `GET /gpu/leases` 唯讀查詢。 |
| **審計／冪等／樂觀鎖** | 寫入型 REST 支援 `Idempotency-Key`（同 key 同內容重播、不同內容 409）；可變資源帶 `expected_version`（409 `stale_version`）；事件表有單調 cursor 與 SSE `/events`；`GET /audit/events`、單集 `audit-report` 與交付 `manifest`／`checksums` 可追溯。 |
| **權限與稽核** | API key 只存 SHA-256 hash；scope 分離 `read`/`produce`/`review`/`models`/`train`/`voice`/`admin`；可限系列；per-token rate limit 與每日寫入上限；`admin` token 僅允許本機 `127.0.0.1`／`::1`；高風險操作（訓練、聲音克隆等）走 approval 審批佇列。 |
| **密鑰不入 repo** | 真實 token／密鑰只存在 `<tela-root>\secrets`（ACL 已收緊）或環境變數；repo 只放 `.env.example` 與 placeholder。 |

## 目前完成範圍（摘要）

- **後端**：`/api/v1` REST 路由（系列／劇本／提示詞、生成／引擎／providers／路由／用量、審核 Q0–Q3＋Q1a／VLM 影子、後期剪輯／字幕／交付／Resolve 匯出、音樂音效／聲音卡／同意／配音／審批、訓練 Skill、Library、Admin、Production 一鍵流程、Operations 唯讀、SSE）。
- **前端**：15 頁工作台；`VITE_API_MODE=mock`（預設，不發網路請求）與 `live`（多數頁面已接真實 `/api/v1`，未接區塊明確標示「後端待接」）。
- **MCP**：`tela-studio` 90 工具（7 個 MVP 提示詞閉環工具＋83 個 REST 對應工具，含 `produce_episode`／`get_production`）。
- **Windows M0／部署**：`scripts/windows/**`（P: 目錄、env、工具／模型搬移、ACL 探測、C: 掃描、工具驗證、tela 0.5.20 能力探測、部署腳本、Ollama 切 P: 與舊排程停用），已在 `gpu-host` 實測；最新已記錄的部署驗證在 `main` @ `4d6fe84`（見 `scripts/windows/DEPLOY-VERIFY-FINAL.md`）。
- **仍是 mock／P1／待驗證**：真實 TTS／音樂／音效／clone adapters、真實 trainer/evaluator/baker、真實 provider 與 tela 真機 render 驗證、Resolve Bridge 腳本、lip sync、多語言配音、Whisper 預設未配置、`text_encoders` 模型待補、delivery 在無 libass 的 ffmpeg 不燒錄字幕、Windows 重開機驗證 `TelaOllama`、C: 桌面程式 allowlist 等。完整清單見 [`docs/IMPLEMENTATION_STATUS.md`](docs/IMPLEMENTATION_STATUS.md)。

## 快速上手

### 1. 後端（FastAPI + pytest）

需求：Python ≥ 3.12（CI 用 3.12；Windows 主機 `.venv` 為 3.14.7）。

```bash
cd backend
python3.12 -m venv .venv                 # venv 可放 repo 根或 backend（已 gitignore）
. .venv/bin/activate
python -m pip install -e ".[test,mcp]"   # test: pytest/pytest-asyncio/pytest-cov；mcp: mcp>=2,<3
python -m compileall -q app tests
python -m pytest -q
TELA_DATA_ROOT=/tmp/tela-data python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

- 後端 port 預設 **8000**（`TELA_PORT` 可覆寫；計劃書舊值 7860 未採用）。`Settings.data_root` 在 Windows 預設 `<tela-root>`，其他 OS 預設 `~/.tela`，`TELA_DATA_ROOT` 可覆寫，但 **`C:` 會被拒絕**。
- `GET /api/v1/health` 免認證（回 `{"status":"ok"}`）；其餘 `/api/v1` 端點需 `Authorization: Bearer <token>`（API key 由 admin 透過 `POST /api/v1/api-keys` 建立，或以 `app.core.auth.provision` 發放；明文只在建立回應出現一次）。FastAPI 預設另提供 `/docs` 與 `/openapi.json`。
- 測試全部以 mock／fake 執行，不需 GPU、tela、Ollama 或網路。

### 2. 前端（React + Vite + TypeScript）

需求：Node.js ≥ 20.19（CI 用 22；主機實測 v24.x）。

```bash
cd frontend
npm ci
npm run dev          # http://127.0.0.1:5173；/api 代理到後端（預設 127.0.0.1:8000）
npm run typecheck    # tsc --noEmit
npm run build        # tsc --noEmit + vite build → dist/
npm run smoke        # Vite SSR 冒煙（不發真 HTTP）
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

### 4. Windows `<tela-root>` 部署

部署腳本 `scripts/windows/deploy-app.ps1` 把 repo 封存檔安全部署到 `<tela-root>\app`（保留 `.venv`、不碰其他目錄、不寫 C:）。標準流程：`git archive` → `scp` 到 `<tela-root>\temp` → 遠端 `deploy-app.ps1 -Source ... -Branch ... -CommitSha ...` → 在 `env.ps1` 過濾的 PowerShell 內 `pip install -e ".[test,mcp]"`、`pytest`、uvicorn smoke、前端 `npm ci && npm run build`、`zero-c-scan.ps1`。完整步驟與實測紀錄見 [`scripts/windows/README-deploy.md`](scripts/windows/README-deploy.md) 與 [`scripts/windows/DEPLOY-VERIFY-FINAL.md`](scripts/windows/DEPLOY-VERIFY-FINAL.md)。

主機設定摘要：工作排程 `TelaOllama`（AtStartup／SYSTEM）以 `<tela-root>\tools\ollama\ollama.exe serve` 在 `127.0.0.1:11434` 提供 3 個模型；tela CLI 在 `<tela-root>\tools\tela\bin\tela.exe`（0.5.20），模型目錄 `<tela-root>\models\h3`（`TELA_MODELS`）；`tela doctor --json` 目前 `ok=true`、`abi_version=5`，但 `text_encoders` 仍缺，真正 render 前仍需補齊模型與 preset 對應。細節與回滾見 [`docs/OPERATIONS-P-WORKBENCH.md`](docs/OPERATIONS-P-WORKBENCH.md)。

### 5. 常用指令

| 用途 | 指令 |
| --- | --- |
| 後端測試（CI 等效） | `scripts/ci/run_backend_tests.sh`，或 `cd backend && python -m pip install -e ".[mcp,test]" && python -m compileall -q app tests && python -m pytest -q` |
| 前端建置（CI 等效） | `scripts/ci/run_frontend_build.sh`，或 `cd frontend && npm ci && npm run build` |
| YAML 語法檢查 | `.venv/bin/python scripts/ci/validate_yaml.py` |
| MCP 測試 | `cd backend && python -m pytest tests/test_mcp_*.py -q` |
| Windows：建立 P: 目錄 | `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\windows\setup-p-dirs.ps1` |
| Windows：套用 P: 環境變數 | `. '<tela-root>\scripts\windows\env.ps1'`（只影響目前 PowerShell 與子行程） |
| Windows：C: 零寫入掃描 | `.\scripts\windows\zero-c-scan.ps1 -Baseline`（首次）／`.\scripts\windows\zero-c-scan.ps1`（監控） |
| Windows：tela 能力探測 | `.\scripts\windows\probe-tela.ps1` |
| Windows：部署 app | `.\scripts\windows\deploy-app.ps1 -Source '<tela-root>\temp\<archive>' -Branch main -CommitSha <sha>` |

## 倉庫結構

```text
backend/
  app/
    main.py            # FastAPI create_app：lifespan、CORS、各 router 掛載順序
    api/               # core：/health、/system/host、/jobs、/events SSE、prompt-tasks
    core/              # 認證/scope、設定、SQLite、錯誤格式、事件、gpu_lease、guards
    engine/            # tela 0.5.20 HTTP/CLI adapter、mock 引擎
    jobs/              # 佇列／排程／SQLite store／Windows Job Object
    providers/         # Ollama／OpenAI-compatible／fake providers、路由、帳本、secrets
    pipeline/          # 系列、集數、劇本與分鏡、規則校驗、提示詞工單
    reviews/           # Q0/Q1/Q1a/Q2/Q3、VLM 影子 runner、審核自動化、audit report
    generation/        # 引擎管理、render/retake、jobs、providers/routes/usage、worker
    delivery/          # cuts/tracks、assemble、subtitles、dialogue-check、deliver、resolve export
    audio/ + audio_api/# 音樂/音效、聲音卡/同意、配音、審批佇列、audio delivery gate
    training/          # 訓練資料集/snapshot、訓練 job、評測、Skill（目前 fake adapters）
    library/           # 角色卡、場景卡、模型註冊、上傳/資產、license、Operations 唯讀
    admin_api/         # api-keys、agents/connections、assets、audit events、CORS allowlist
    production/        # 一鍵製作 orchestrator（validate→…→awaiting_human_review）
    mcp_server/        # tela-studio MCP server（stdio/HTTP、90 工具、README）
  tests/               # 83 個測試檔，pytest 全套（mock/fake，無網路）
  pyproject.toml
frontend/              # React 18 + Vite 7 + TS 工作台（15 頁，mock/live 模式）
scripts/
  ci/                  # CI 等效本機指令與 YAML 檢查
  windows/             # M0／部署／Ollama／tela probe PowerShell 腳本與報告
docs/                  # 開發計劃書 v4.7、拓撲圖、本專案運維/API/狀態/開發文件
.github/workflows/ci.yml
```

## 文件導覽

| 文件 | 說明 |
| --- | --- |
| [`docs/IMPLEMENTATION_STATUS.md`](docs/IMPLEMENTATION_STATUS.md) | **現行實作狀態**：P0/P1 功能矩陣、仍 mock／placeholder 清單、測試與 CI 狀態、下一步建議 |
| [`docs/OPERATIONS-P-WORKBENCH.md`](docs/OPERATIONS-P-WORKBENCH.md) | **Windows 11／RTX 6000D `<tela-root>` 運維手冊**：目錄、env 變數、M0 腳本、TelaOllama、tela 0.5.20、ACL、C: allowlist、備份、回滾、故障排查 |
| [`docs/API_AND_MCP.md`](docs/API_AND_MCP.md) | REST `/api/v1` 端點總表、scope、冪等／樂觀鎖／lease 慣例、錯誤格式、SSE、環境變數、MCP server、UI live 模式、安全注意事項 |
| [`docs/DEVELOPER_GUIDE.md`](docs/DEVELOPER_GUIDE.md) | 本地開發、測試、CI、分支／PR、worktree／worker 協作、Windows 部署、模組邊界、安全規則 |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | 貢獻規則摘要與 PR 檢查清單（完整流程連到 `docs/DEVELOPER_GUIDE.md`） |
| [`docs/tela-h3-development-plan.md`](docs/tela-h3-development-plan.md) | Tela H3 本地影片生產工作台 開發計劃書 **v4.7**（權威設計規格；規劃內容不等於已完成） |
| [`docs/tela-studio-topology-v47-18c5298a.html`](docs/tela-studio-topology-v47-18c5298a.html) | Tela Studio 系統拓撲圖 v47（以瀏覽器開啟） |
| [`scripts/windows/README.md`](scripts/windows/README.md) | M0 遷移腳本說明與執行步驟 |
| [`scripts/windows/README-deploy.md`](scripts/windows/README-deploy.md) | 部署腳本參數、流程與 W2/W3 實測紀錄 |
| [`scripts/windows/M0-DECISIONS-REPORT.md`](scripts/windows/M0-DECISIONS-REPORT.md) | Owner 決策 item 5：模型搬移、secrets ACL、Ollama 切 P:、舊排程停用報告 |
| [`scripts/windows/TELA-0.5.20-PROBE.md`](scripts/windows/TELA-0.5.20-PROBE.md) | tela 0.5.20 能力探測報告（CLI/doctor/serve HTTP） |
| [`scripts/windows/DEPLOY-VERIFY-FINAL.md`](scripts/windows/DEPLOY-VERIFY-FINAL.md) | `main` 重新部署與驗證紀錄（部署／pip／pytest／smoke／前端／C: 觀察） |
| [`frontend/README.md`](frontend/README.md) | 前端 15 頁、mock/live 切換、live 頁面與端點對照、仍 mock 清單 |
| [`backend/app/mcp_server/README.md`](backend/app/mcp_server/README.md) | MCP server 工具目錄（90）、設定範例、錯誤語意與限制 |
| [`backend/app/generation/README.md`](backend/app/generation/README.md) | generation 模組端點、wiring 與 worker 環境變數 |
| [`scripts/ci/README.md`](scripts/ci/README.md) | CI jobs 對照與本機重現方式 |

## 已知限制與後續路線（摘要）

- **模型／引擎**：`tela doctor` 回 `ok=true` 但 `missing_components=["text_encoders"]`，且 `tela serve` 預設 preset 期待的 checkpoint 檔名目前不在 `<tela-root>\models\h3`；真實 render 的請求／回應 schema（`/v1/videos` 成功格式、SSE 序列、取消）尚未在有模型的主機上驗證。
- **真實 adapters**：TTS／音樂／音效／聲音克隆與訓練 trainer／evaluator／baker 目前都是 deterministic fake；providers 預設只註冊 `FakeProvider`；UI 會以「fake adapter」徽章標示，不假裝真實生成。
- **交付**：`resolve_bridge.status=planned`（目前提供 FCPXML／EDL 匯出＋讀回驗證）；ffmpeg 無 libass 時不燒錄字幕，`full_subs` 退回字幕 sidecar＋複製影片並在回應標明 `subtitle_burn_in_unsupported`。
- **VLM／Whisper**：VLM 僅影子模式、預設未配置（503 `vlm_not_configured`）；Whisper 需 `TELA_WHISPER_CMD` 或注入 provider，未配置時字幕／台詞核對明確回報「無 transcript 來源」。
- **P1**：口型同步（`POST /audio/lipsync` 固定 501 `lipsync_planned`）、多語言翻譯配音、線上音樂／TTS 供應商、Webhook、MCP resources/prompts、多卡 GPU 等。
- **Windows 維運**：`TelaOllama` 的 AtStartup 觸發尚未經實機 reboot 驗證；`<tela-root>` 其餘目錄 ACL 仍繼承寬鬆權限（僅 `secrets` 已收緊）；`C:\Users\user` 桌面程式背景寫入未停用、未加 allowlist；每日備份到 `B:` 與還原驗證尚未實作（Operations API 目前唯讀）。
- **CI**：`backend`（Python 3.12：`ruff check .` gating lint＋compileall＋pytest）、`frontend`（Node 22：npm ci＋build）、`detect-windows-scripts`＋`windows-scripts`（PowerShell 語法＋YAML）；沒有 coverage 上傳、沒有 Windows backend/frontend 測試。

## 注意事項

- 本倉庫為 **private（私有）**，僅供授權人員存取；請勿將內容公開或轉為 public。
- **不得提交任何密鑰或敏感資料**：token、PAT、SSH key、deploy key、密碼、憑證、`.env` 或設定檔中的密文。
- **不得提交大型素材或模型**：AI 模型權重、影片素材、匯出成品、快取與資料庫檔案一律留在 `<tela-root>`。
- 開發與執行時所有路徑限制在 `<tela-root>`；請勿在系統磁碟 `C:` 建立專案檔案（`C:` 僅作為唯讀來源與 OS）。
- 聲音克隆／配音僅可使用已取得同意且有授權紀錄的聲音；交付前須通過 `audio_license` gate。
