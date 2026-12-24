# Tela Studio 實作狀態（Implementation Status）

本文件誠實記錄目前 repo 的實作範圍：哪些是可用功能、哪些只有骨架、哪些仍是 deterministic fake／placeholder、哪些需要本機安裝模型或服務後才能真跑。端點細節見 [`API_AND_MCP.md`](API_AND_MCP.md)；開發流程見 [`DEVELOPER_GUIDE.md`](DEVELOPER_GUIDE.md)。

> 所有驗證以 repo 內測試（mock／fake）與 CI 為準；repo 不包含模型權重、金鑰或真實主機資料。

## 1. 功能矩陣

| 模組 | 狀態 | 內容 |
| --- | --- | --- |
| 核心 API／認證 | 可用 | FastAPI `create_app`、`/api/v1/health`、scope（`read`/`produce`/`review`/`models`/`train`/`voice`/`admin`）、API key hash、rate limit、每日寫入上限、統一錯誤（`code`/`details`/`request_id`）、`Idempotency-Key`、`expected_version`、SSE `/events`、audit events。 |
| 系列／劇本／提示詞 | 可用 | 系列與集數、劇本與分鏡（結構化生成＋規則校驗）、提示詞工單（lease／nonce／signature）、H3 prompt compile／validate／coach、逐鏡 QA 模板。 |
| 生成與引擎 | 可用（真實引擎需自行安裝） | `tela` HTTP／CLI adapter、mock 引擎、引擎能力探測、GPU lease、render／retake、任務佇列、provider 路由／用量帳本；`tela serve` 進程管理與錯誤目錄。真實模型與權重不隨 repo 提供。 |
| 審核中心 | 可用 | Q0／Q1／Q1a／Q2／Q3 gates、自動建立 pending 人審、VLM 影子預審（`shadow_only`，不自動放行）、audit report、審核自動化。 |
| 後期剪輯與交付 | 可用（含真實 ffmpeg） | cuts／tracks、assemble（argv list、sandbox）、subtitles（SRT／ASS／retime／burn-in）、dialogue-check、轉場／速度／畫中畫／水印／sharpen／vidstab／LUT、交付模板（1080p／4K／9:16）、deliverables／manifest／checksum、Resolve FCPXML／EDL 匯出。 |
| 音訊／配音 | 可用（預設 mock／fake） | 音樂／音效／TTS／voice design／voice clone adapter 契約與可配置 `http`／`command` adapter；聲音卡、同意／撤銷級聯、配音工作、審批佇列、audio delivery gate。實際模型需自行安裝。 |
| 訓練 Skill | 可用（預設 mock／fake） | 資料集／snapshot、訓練 job、checkpoint 狀態、品質評估（paired A/B VLM）、A/B 盲評、Skill metadata／promote／bake／export／retire；trainer／evaluator／baker 可配置為 `command`。 |
| Library | 可用 | 角色卡、場景卡、模型註冊（checkpoint／LoRA）、上傳與資產、license、相似度（advisory）。 |
| Providers | 可用 | Ollama、OpenAI-compatible、本地 Strata-compatible provider、FakeProvider；`local_only`、per-series／data-type 白名單、預算預扣與 ledger、模型發現與自動註冊、模型接入助手（`/providers/setup*`）。 |
| MCP server | 可用 | stdio＋Streamable HTTP；90 工具（7 MVP＋83 REST）、唯讀 `tela://` resources、prompt 模板、token 由 env 或 header 提供、敏感欄位清理。 |
| Python SDK／CLI | 可用 | `sdk/tela_studio`（純標準庫）、`tela-studio` CLI、統一錯誤、重試／逾時、分頁迭代、`--json`。 |
| Operations／可觀測性 | 部分（依主機環境） | `GET /system/host`、`/system/disk`、`/system/gpu`（可選 nvidia-smi）、GPU 歷史、C: 掃描摘要／歷史、備份狀態與執行端點、每日報表、Webhook 訂閱管理、專案體檢 `/health/project`、log rotation。 |
| 前端 | 可用 | React + Vite + TS，15 頁工作台；`mock`／`live` 模式；PWA 離線審核；Playwright E2E（route fixtures，不需後端）。 |
| Windows 腳本 | 工具（依主機環境） | 目錄、env、ACL 探測、工具驗證、部署、備份＋還原驗證、日誌輪替、C: 寫入監控、env 稽核。 |

## 2. 仍 mock／placeholder／未內建

- **模型權重**：tela checkpoint／VAE／text encoder／LoRA、Ollama 模型、ComfyUI 工作流模型、Qwen3-TTS／faster-whisper／Wav2Lip 等權重不隨 repo 提供；需依各文件與 env 自行安裝。
- **真實 adapters**：未設定 `TELA_AUDIO_ADAPTER_MODE`／`TELA_*_ADAPTER_MODE`／`TELA_TRAINING_ADAPTER` 等時為 deterministic fake；測試以 `httpx.MockTransport`／注入 runner／假 subprocess 執行，不連真網路或 GPU。
- **ProviderRuntime 預設**：只註冊 `FakeProvider`；Ollama／線上／Strata-compatible provider 由 env 啟用自動註冊；線上供應商需自行提供 key。
- **VLM**：僅影子模式；手動影子路由需配置 provider／route，未配置時回 503 `vlm_not_configured`；外部 VLM 需白名單與 `TELA_VLM_ALLOW_ONLINE=1`。
- **Whisper ASR**：需設定 `TELA_WHISPER_CMD` 或注入 provider，預設未配置；字幕／台詞核對會回報無 transcript 來源。
- **口型同步**：預設 `unavailable`，`POST /audio/lipsync` 回結構化 501 `lipsync_planned`，直到設定 `TELA_LIPSYNC_ADAPTER_MODE=command` 與模型。
- **Resolve Bridge**：FCPXML／EDL 匯入、回執與 Webhook 已實作；需要本機安裝 DaVinci Resolve 與設定 `TELA_RESOLVE_*`；Resolve 內渲染、GUI 設定與部分 SRT 置入限制見 [`RESOLVE_BRIDGE_AND_WEBHOOK.md`](RESOLVE_BRIDGE_AND_WEBHOOK.md) 與 [`NLE_IMPORT_VERIFICATION.md`](NLE_IMPORT_VERIFICATION.md)。
- **GPU／多卡**：GPU lease 為單卡單排程；真正多卡並行尚未實作，見 [`MULTI_GPU_RESEARCH.md`](MULTI_GPU_RESEARCH.md)。
- **Operations**：C: 掃描、備份、排程與 GPU 指標依賴本機 Windows 腳本與工具；沒有排程／工具時回明確 `unknown`／空狀態，不偽造。
- **開發／部署流程**：repo 不含內部主機、部署紀錄或私人路徑；請以 `TELA_WORKBENCH_ROOT`／`-Root` 設定自己的環境。

## 3. 測試與 CI

- 後端：`cd backend && python -m ruff check . && python -m compileall -q app tests && python -m pytest -q`；測試全部 mock／fake，不需 GPU、tela、Ollama 或網路（部分媒體測試使用 ffmpeg）。
- 前端：`cd frontend && npm ci && npm run build && npm run test:e2e`；E2E 以 route fixtures 模擬 `/api/v1`，不啟動後端。
- 憑據掃描：`python scripts/secret_scan.py --scope tracked --no-local-env --root .`。
- Windows：`scripts/windows/tests/rotate-logs.smoke.ps1` 由 CI 執行；其餘 PowerShell 檔檢查語法。
- CI jobs：`backend`、`secret-scan`、`frontend`、`detect-windows-scripts`＋`windows-scripts`。

## 4. 下一步建議

1. 補齊想真跑的音訊／訓練／VLM／Whisper 模型與 adapter env（依各文件）。
2. 在實際主機驗證 Resolve Bridge、排程備份與日誌輪替。
3. 擴充多卡排程、角色 embedding 與更多線上供應商 adapter（需白名單與預算控制）。
4. 持續同步 API／MCP／SDK 與前端型別（`rest_specs.py`、`backendTypes.ts`、`fixture-routes.json`）。
