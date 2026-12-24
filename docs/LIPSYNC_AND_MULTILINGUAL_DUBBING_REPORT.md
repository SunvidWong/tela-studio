# Provider 自動註冊、Ollama options、口型同步與多語言翻譯配音

本文件整理 Tela Studio 的 provider 自動註冊、Ollama `think`／`options`、口型同步（lipsync）與多語言翻譯配音功能與限制。相關 API 見 [`API_AND_MCP.md`](API_AND_MCP.md)；實作狀態見 [`IMPLEMENTATION_STATUS.md`](IMPLEMENTATION_STATUS.md)。

## 1. Provider 自動註冊

- `ProviderRuntime.auto_register()` 於 lifespan 依環境變數自動探測並註冊 provider：
  - **Ollama**：`OLLAMA_HOST`／`TELA_OLLAMA_URL`／`TELA_OLLAMA_MODELS`（預設 `http://127.0.0.1:11434`），排除 cloud tags。
  - **線上 OpenAI-compatible**：`TELA_ONLINE_PROVIDERS` JSON 或 `TELA_OPENAI_COMPATIBLE_*`；金鑰由 env／SecretRef 提供，不寫入日誌或回應。
  - **本地 Strata-compatible**：見 [`LOCAL_LLM_STRATA.md`](LOCAL_LLM_STRATA.md)。
- 探測失敗為 graceful：`GET /providers` 回傳 `registration.entries[]`（`ok`／`error`／`models`／`registered`／`source`），不因單一 provider 失敗而阻止啟動。
- 非 loopback 的明文 HTTP 端點會標記警告；`local_only`、per-series／資料類型白名單、預算與 ledger 規則不變。

## 2. Ollama `think`／`options`

- `OllamaProvider` 支援 `think`、`options`（temperature／num_ctx／num_predict／stop…）、timeout／retries／backoff 與 per-call override。
- 相關 env：`TELA_OLLAMA_THINK`、`TELA_OLLAMA_OPTIONS`、`TELA_OLLAMA_TIMEOUT`、`TELA_OLLAMA_RETRIES`。
- 監測：`POST /providers/{id}/test`、`GET /providers/{id}/models`；自動註冊只探測 `/api/tags`，不會自動 pull 模型。

## 3. 口型同步（lipsync）

- 預設模式 `unavailable`：`POST /api/v1/audio/lipsync` 回結構化 501 `lipsync_planned`，`details` 含 `reason=lipsync_backend_unavailable`、`missing_components`、`install_options` 與文件路徑；不偽造結果。
- 啟用方式：設定 `TELA_LIPSYNC_ADAPTER_MODE=command`（或測試注入 fake adapter），並配置 `TELA_LIPSYNC_CMD`（argv list，不經 shell）、`TELA_WAV2LIP_DIR`、`TELA_WAV2LIP_CHECKPOINT`、`TELA_YUNET_MODEL`、`TELA_LIPSYNC_DEVICE` 等。
- 支援 backend 欄位：`wav2lip`、`latentsync`、`musetalk`、`infinitetalk`（實際可用性依本機安裝的模型／runtime 而定；未安裝時回結構化錯誤）。
- 輸出仍受 `data_root` sandbox、大小上限、格式驗證與 timeout／取消控制；模型權重與 ComfyUI 自訂節點不隨 repo 提供。

## 4. 多語言翻譯與配音

- `POST /api/v1/audio/translate`：`TELA_TRANSLATION_ADAPTER_MODE=mock|ollama|openai-compatible|strata`；模型取 `TELA_TRANSLATION_MODEL` → provider 預設 → `/v1/models` 探測結果；外部 provider 受 `local_only`／外送白名單與預算控制。
- 配音工作流程：`POST /dubbing/jobs`、`POST /episodes/{ep}/dub`、`GET /dubbing/jobs/{id}`、`POST /dubbing/jobs/{id}/cancel`，以及逐句重跑 `POST /dubbing/jobs/{job_id}/lines/{line_index}/rerun`；字幕可用 `POST /audio/subtitles:retime` 重排，品質檢查可用 `POST /audio/listen-qa`。
- 聲音同意／授權：聲音卡需有效 `consent_hash`＋`consent_scope`＋`expires_at`；撤銷會級聯標記相關 `dubbing_jobs`／`audio_assets` 並阻擋交付；配樂／音效預設 `license_status=unverified`。
- 限制：預設 adapter 為 mock；真實 TTS／翻譯需設定對應 env 與安裝模型；字數／時長適配與說話人分離能力依 provider 而定。
