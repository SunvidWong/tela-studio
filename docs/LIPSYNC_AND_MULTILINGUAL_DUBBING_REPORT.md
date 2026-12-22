# Tela Studio — Provider 自動註冊、Ollama think/options、口型同步盤點與多語言翻譯配音報告

- 執行日期：2026-12-22（主機本地時間 UTC+08:00）
- 分支：`SunvidWong/tela-providers-lipsync`（base `main` @ `f86b10f`，含 PR #89／#90）
- 主機：`gpu-host`（`127.0.0.1`，RTX 6000D 25.6 GiB 使用中／85.6 GiB、GTX 1660 Ti）
- 相關文件：[`IMPLEMENTATION_STATUS.md`](IMPLEMENTATION_STATUS.md)、[`API_AND_MCP.md`](API_AND_MCP.md)、[`ASR_AND_VOICE_REPORT.md`](ASR_AND_VOICE_REPORT.md)、[`AUDIO_REAL_RUN.md`](AUDIO_REAL_RUN.md)
- 約束遵守：**未修改 `<tela-root>\app` 部署**；未佔用 8765／17860／8188；Ollama `127.0.0.1:11434` 僅唯讀呼叫（`/api/tags`、`/api/chat`，未 pull／刪除／重啟模型）；驗證用分支程式複本在 `<tela-root>\temp\providers-lipsync`（`tela.zip` 解壓複本＋隔離 data root），跑完已整棵刪除；所有會寫快取的指令先 dot-source `env.ps1` 並把 `TMP/TEMP`／`TORCHINDUCTOR_CACHE_DIR` 指到 `P:`。

## 0. 摘要

| 項目 | 狀態 | 重點 |
| --- | --- | --- |
| ProviderRuntime 開機自動註冊 | **已完成（本機 fake HTTP 測試＋gpu-host 真 Ollama 讀取）** | 啟動時依 `OLLAMA_HOST`／`TELA_OLLAMA_URL`／`TELA_OLLAMA_MODELS`（或 `TELA_PROVIDER_AUTOREGISTER=1`）探測 `/api/tags` 並註冊 `OllamaProvider`；依 `TELA_ONLINE_PROVIDERS` JSON 或 `TELA_OPENAI_COMPATIBLE_*` 探測 `/v1/models` 並註冊 `OpenAICompatibleProvider`；任何失敗只記錄在 `GET /providers` 的 `registration`，不影響啟動。gpu-host 真跑：`ollama` 自動註冊 3 個模型（`qwen3-vl:8b`、`qwen3.5:27b`、`qwen38-uncensored:27b`，vision 自動辨識 `qwen3-vl:8b`），探測 147 ms。線上 provider 無真 key，僅 MockTransport 測試。 |
| OllamaProvider `think`／`options`／逾時重試 | **已完成（fake transport 測試＋真模型翻譯呼叫）** | `OllamaProvider(think=..., options=..., timeout=..., retries=..., retry_backoff=...)` 與 per-call `chat(..., think=..., options=...)` 透傳到 Ollama `/api/chat`；`TELA_OLLAMA_*`／`TELA_VLM_*`／`TELA_TRANSLATION_*` env 共用解析；`read_ollama_env` 接上 VLM runner、自動註冊與翻譯 adapter。 |
| 口型同步（lipsync） | **盤點完成：gpu-host 無任何可跑模型／節點；維持結構化 501，錯誤訊息與文件已補清楚** | 掃描 `<comfyui-root>\ComfyUI-Shared\models`、`D:\Models`、`<comfyui-root>\ComfyUI-Installs\ComfyUI\ComfyUI\custom_nodes`、`D:\T8`、`D:\AI-Models`、`A:\models` 及 ComfyUI `.venv` pip list：沒有 Wav2Lip／LatentSync／MuseTalk／SyncNet／InfiniteTalk 權重或 lip-sync 自訂節點；只有舊輸出影片與 bundled 模板 `video_wan2_1_infinitetalk.json`（無權重）。`POST /api/v1/audio/lipsync` 仍回 501 `lipsync_planned`，但 `details` 現在列 `reason=lipsync_backend_unavailable`、`missing_components`、`install_options`（含 VRAM／授權／安裝步驟）與文件路徑。 |
| 多語言翻譯配音 | **已完成（adapter／端點／測試＋gpu-host 真 Ollama 翻譯＋Qwen3-TTS 中文配音）** | 新增 `TELA_TRANSLATION_ADAPTER_MODE=mock|ollama|openai-compatible`、`POST /api/v1/audio/translate`、`POST /dubbing/jobs`／`POST /episodes/{ep}/dub` 新增 `translate`／`source_language`；Ollie 三句英文真翻中文／西班牙文成功，中文版以既有 Qwen3-TTS command adapter 真配音成 3 段 WAV（`status=succeeded`）。 |

## 1. 口型同步（lipsync）能力盤點

### 1.1 掃描範圍與結果（2026-12-22，gpu-host 唯讀）

| 位置／方式 | 結果 |
| --- | --- |
| `<comfyui-root>\ComfyUI-Shared\models`（全深度檔名比對 `wav2lip|latentsync|musetalk|syncnet|lipsync|talking|hallo|sadtalker|video.?retalk|viseme|echomimic|liveportrait|ultralight|infinitetalk`） | **0 命中**（models 目錄只有 checkpoints／diffusion_models／text_encoders／vae／TTS／asr／LLM／… 等，未見任何 lip-sync 權重或 SyncNet／face detector） |
| `D:\Models`／`D:\ComfyUI`／`A:\models`／`D:\AI-Models`／`D:\model`／`D:\LocModel`／`<comfyui-root>`（深度 4 同關鍵字） | 只在 `<comfyui-root>\ComfyUI-Shared\output\chuan_yue\v3test\` 命中 6 個 2026-10-19 的舊輸出：`oldman_lipsync2_00001*.{mp4,png}`、`shenmeng_lipsync_00001*.{mp4,png}`（無 workflow JSON、無模型、無對應節點） |
| `<comfyui-root>\ComfyUI-Installs\ComfyUI\ComfyUI\custom_nodes`（110+ 個節點全列表） | **沒有任何 lip-sync／talking-head／wav2lip／latentsync／musetalk 節點**；`tts_audio_suite` 只有 TTS／ASR downloader，`ComfyUI_ProPainter_Nodes`／`ComfyUI-VideoHelperSuite` 等為剪輯／補幀／工具類 |
| `comfyui_workflow_templates_json\templates` | 有 `video_wan2_1_infinitetalk.json` 模板，但 `diffusion_models`／`text_encoders`／`clip_vision`／`vae` 下沒有 Wan2.1／InfiniteTalk 權重，無法執行 |
| ComfyUI `.venv` `pip list`（比對 `wav2lip|latentsync|musetalk|lip|sync|mediapipe|insightface`） | 只有 `mediapipe 1.0.1`、`insightface 2.1`（人臉偵測／分析基礎，不是 lip-sync 模型）；無任何 lip-sync 套件 |
| `D:\T8\hf\hub` | 只有 Whisper、Qwen3-TTS Base／VoiceDesign、Qwen3-VL 4B、MOSS-SoundEffect／Audio-Tokenizer／VoiceGenerator refs，無 lip-sync 模型 |
| `D:\Models`、`D:\ComfyUI`、`D:\Comfy Desktop` | 無可用 lip-sync 模型或獨立 ComfyUI 安裝 |

**結論**：gpu-host 目前**沒有任何可執行的 lip-sync 後端**（沒有模型權重、沒有 ComfyUI 節點、沒有可接的 CLI／HTTP 服務），因此本分支不接假的 adapter、不把 501 假裝成 200；`POST /api/v1/audio/lipsync` 仍是明確的 501，但回應已改成可操作的結構化錯誤（見 §1.2），並在 §1.3 列清缺什麼與怎麼裝。

### 1.2 端點改進（`backend/app/audio_api/lipsync.py`＋`routes_dubbing.py`）

`POST /api/v1/audio/lipsync`（`produce` scope）維持 HTTP **501**、`code=lipsync_planned`，`details` 新增：

- `reason="lipsync_backend_unavailable"`、`availability="unavailable"`、`planned=true`、`milestone="P1"`、`route`、`backend_configured=false`；
- `detail`：明講目前沒有 Wav2Lip／LatentSync／MuseTalk／InfiniteTalk 模型或 ComfyUI 節點、也沒有 Tela lip-sync adapter，無法對 video+audio 做推論，並指向本報告；
- `missing_components[]`：`model_weights`、`comfyui_custom_node`、`tela_adapter` 三項，只給通用類別說明（**PR #94 復核 P2 修正**：API 不再回傳主機盤符／目錄／「gpu-host」等掃描細節，主機證據只保留在本報告 §1.1）；
- `install_options[]`：`wav2lip`、`latentsync`、`musetalk`、`infinitetalk` 四種後端的摘要、預估 VRAM、授權提醒與安裝步驟；
- `supported_backend_kinds`、`docs="docs/LIPSYNC_AND_MULTILINGUAL_DUBBING_REPORT.md"`。

既有契約不變：`planned`／`milestone="P1"` 仍在；`read` scope 回 403、未帶 token 回 401（`test_audio_api_dubbing.py` 與新測試覆蓋）。

### 1.3 還缺什麼、要怎麼裝、接成真端點的工作

要讓 `POST /audio/lipsync` 從 501 變成真實作，至少需要：

1. **安裝一個 lip-sync 模型後端**（四選一，建議先 Wav2Lip 做 smoke，或 LatentSync 求畫質）：
   - **Wav2Lip**：`wav2lip_gan.pth`（~436 MB）＋ s3fd 人臉偵測（~86 MB），放 `<comfyui-root>\ComfyUI-Shared\models\lipsync\wav2lip\`；VRAM ~2 GB；授權為研究／非商用，正式使用前需確認。對 2D 角色／短鏡頭最快。
   - **LatentSync**：`latentsync_unet.pt`＋`stable_syncnet.pt`（約 5 GB），放 `...\models\lipsync\latentsync\`；VRAM ~8 GB；需 diffusion + whisper audio encoder；品質較好但慢。
   - **MuseTalk**：VAE／UNet＋dwpose／face-parse／whisper（約 4–6 GB），VRAM ~8 GB；可即時或近即時。
   - **InfiniteTalk（Wan2.1）**：已有 ComfyUI workflow 模板 `video_wan2_1_infinitetalk.json`，只需補 Wan2.1-I2V-14B＋InfiniteTalk 權重到 `diffusion_models`／`text_encoders`／`clip_vision`／`vae`；VRAM ~16 GB；生成式 talking video，較適合 12.25s 短片但不是即時。
2. **接 Tela adapter**：新增 `lipsync` command 或 http adapter（video+audio → 對口型 mp4），沿用 W5 command adapter 契約（JSON argv、不 shell、timeout／cancel、輸出在 `data_root`、sidecar 記模型／耗時／輸入 sha）；輸出短片需 ffprobe 驗證解析度／幀數／音軌。
3. **非同步 job 與回執**：`POST /audio/lipsync` 回 202＋job id，背景跑；事件 `lipsync.done`／`lipsync.failed`；寫 `audio_asset(type=lipsync)` 與 sidecar（來源 `dubbing_job_id`／`render_id`、`license_status=unverified` 走既有 delivery gate）；QA 需做唇形同步檢查（現有 `app.qa` 的「配音粗同步」不是 lip-sync analyser，需另補 SyncNet LSE-C／LSE-D 或人工 QC）。
4. **本次已預備**：`docs`／501 結構化錯誤／`lipsync.done` 規劃字串與 `audio_asset.type=lipsync` 既有的同意級聯與 delivery gate 都會沿用；測試 `test_lipsync_stub_reports_missing_backends_and_install_options` 鎖定上述欄位與文件存在。

## 2. ProviderRuntime 開機自動註冊＋OllamaProvider think/options

### 2.1 Provider 自動註冊（`backend/app/providers/autoregister.py`、`generation/provider_runtime.py`、`main.py`）

- `main.py` lifespan 在 `generation.init()` 後以 `await asyncio.to_thread(generation.providers.auto_register)` 執行（包在 try/except，任何例外只記 log，不影響啟動）——**PR #94 復核 P1-4 修正**：阻塞 HTTP 探測不再跑在 event loop 上（`auto_register` 另有 `threading.Lock` 防重入／`force` 重探競態）。
- **Ollama**（有任一 env 才啟用，無設定時是 no-op）：`OLLAMA_HOST`／`TELA_OLLAMA_URL`（可省略 `http://`）或 `TELA_OLLAMA_MODELS`，或 `TELA_PROVIDER_AUTOREGISTER=1` 强制探測預設 `http://127.0.0.1:11434`；`TELA_PROVIDER_AUTOREGISTER=off` 可完全停用。先 GET `/api/tags`（timeout `TELA_OLLAMA_PROBE_TIMEOUT`，預設 3s、clamp 0.1–30s）確認可達；`TELA_OLLAMA_MODELS` 可作 allowlist（未設用全部探索到的模型）；本地 host 自動排除 `-cloud`／`:cloud` 標籤；`TELA_OLLAMA_VISION_MODELS` 未設時以名稱包含 `vl`／`vision` 自動標為 vision（可覆寫）。註冊後沿用 `TELA_OLLAMA_THINK`／`OPTIONS`／`NUM_PREDICT`／`NUM_CTX`／`TEMPERATURE`／`TIMEOUT`／`RETRIES`／`RETRY_BACKOFF` 客戶端設定。**PR #94 復核 P1-4 修正**：`OLLAMA_HOST=0.0.0.0:11434`／`[::]:11434` 等 bind-any 位址會正規化為 `127.0.0.1`，`OllamaProvider.local` 改用 loopback 判定（`is_loopback_host`），cloud tag 過濾與 local_only 判定不再誤判；`OllamaProvider` 建構子同樣正規化。
- **線上 provider**：`TELA_ONLINE_PROVIDERS`（JSON list 或 mapping；每筆 `id`／`base_url`（或 `url`）／`models`（必填）／`vision_models`／`api_key_env`（預設 `TELA_<ID>_API_KEY`）／`timeout`）或單一 provider 簡寫 `TELA_OPENAI_COMPATIBLE_BASE_URL`＋`TELA_OPENAI_COMPATIBLE_MODELS`（＋`_PROVIDER_ID`／`_VISION_MODELS`／`_API_KEY_ENV`／`_TIMEOUT`）。建構 `OpenAICompatibleProvider` 後先以短 timeout（`TELA_ONLINE_PROBE_TIMEOUT`，預設 2s）呼叫 `/v1/models` 探測；成功才註冊，缺 key／HTTP 失敗只記狀態。API key 僅以 `SecretRef` 名稱記錄，`GET /providers` 與錯誤皆不含 secret；保留 id `fake` 不可被覆蓋，重複 id 會記 `skipped`／`already_registered`。**PR #94 復核 P1-4 修正**：多個線上 provider 以 `ThreadPoolExecutor` 並行探測（最多 4 個 worker，保持輸入順序；即使單一 provider 卡住也不線性累加）。
- **可見性**：`GET /api/v1/providers` 現在回 `{"providers": [...], "registration": {...}}`；`registration` 有 `enabled`／`ran`／`reason`／`started_at`／`finished_at`／`duration_ms` 與 `entries[]`（每筆 `id`／`kind`／`source`／`configured`／`registered`／`ok`／`models`／`vision_models`／`error`／`duration_ms`／`checked_at`，失敗例 `ok=false`＋`error`，跳過例 `skipped=true`＋`reason`）。每個 provider 的描述欄位維持原有 7 鍵不變。
- `ProviderRuntime.auto_register(transport=..., force=False)` 可注入 transport（測試）且重跑為 no-op（除非 `force=True`）；`registration_status()` 回傳副本。

### 2.2 OllamaProvider think/options/逾時重試（`backend/app/providers/ollama.py`、`_http.py`）

- `OllamaProvider.__init__` 新增 `think: bool | None`、`options: dict | None`、`vision_models`、`timeout`、`retries`（0–10）、`retry_backoff`、`transport`；`chat(messages, model, response_format=None, timeout=None, frames=(), think=..., options=...)` 可逐次覆寫，options 會與 provider 預設合併（不mutate預設），未設定時完全不送 `think`／`options` 欄位。
- `think` 以 `normalize_ollama_think` 驗證 bool／`1|0|true|false|on|off`；`options` 驗證（`temperature` 0–2、`top_p` 0–1、`top_k`／`num_ctx` ≥0、`num_predict` ≥-1、`seed` 整數、`repeat_penalty` >0、penalties -2–2、`stop` 字串或字串陣列；未知 scalar／字串陣列 key 透傳，未知 chat extra key 拒絕），錯誤訊息不含 secret。
- 回應有 `message.thinking` 時 metadata 記 `thinking_present`／`thinking_chars`（不把整段 thinking 塞進 ledger）。
- 重試：`HttpProvider.request` 支援 `retries`／`retry_backoff`（指數退避上限 10s）。**PR #94 復核 P2 修正（避免重複計費）**：POST 只在連線類錯誤（`httpx.ConnectError`／`ConnectTimeout`，請求尚未送出）與 502/503 重試；408/504、read/write timeout、其他 `TransportError` 對 POST 一律不重試（直接拋 `ProviderTimeout`／`ProviderError` 供 ledger 對帳）；冪等 GET（如 `/api/tags`、`/v1/models`）仍可重試 timeout／transport 錯誤；4xx／500 不重試。
- 共用 env 解析 `read_ollama_env(prefix, fallback_prefix=...)`：`<PREFIX>_THINK`／`_OPTIONS`（JSON）／`_TEMPERATURE`／`_TOP_P`／`_TOP_K`／`_NUM_CTX`／`_NUM_PREDICT`／`_SEED`／`_REPEAT_PENALTY`／`_TIMEOUT`／`_RETRIES`／`_RETRY_BACKOFF`；`TELA_VLM_*` 先讀 `TELA_OLLAMA_*` 再覆寫。`LazyVlmRunner._construct_provider("ollama", ...)` 已接上（`TELA_VLM_THINK`／`OPTIONS`／`RETRIES`）；自動註冊與翻譯 adapter 同用此 helper。**PR #94 復核 P2 修正**：翻譯 adapter 不再強制 `think=false`（未設 env 時 `think=None`、payload 不送 `think`，避免不支援 thinking 的模型被拒；thinking 模型請顯式設 `TELA_TRANSLATION_THINK=0`）；翻譯 options 仍預設 `temperature=0.1`。

### 2.3 gpu-host 真實驗證（Provider 自動註冊）

在隔離 data root＋分支後端複本、設 `OLLAMA_HOST=127.0.0.1:11434`（唯讀 `/api/tags`）啟動 `TestClient`：`GET /api/v1/providers` 回 HTTP 200、`providers=[fake, ollama]`，`ollama` 為 `OllamaProvider`、`local=true`、`models=["qwen3-vl:8b","qwen3.5:27b","qwen38-uncensored:27b"]`、`ok=true`；`registration.enabled=true`、`ran=true`、`entries[0]`：`source="env:OLLAMA_HOST"`、`registered=true`、`ok=true`、`vision_models=["qwen3-vl:8b"]`、`duration_ms=147.252`（總 147.414 ms）。完整 JSON 見驗證產物 `providers.json`（未入 repo；摘要見 §4）。

## 3. 多語言翻譯配音

### 3.1 實作

- 新模組 `backend/app/audio_api/translation.py`：
  - `FakeTranslator`（mock 模式／測試，輸出 `[{target_language}] {text}` 或自訂映射，`metadata.placeholder=true`）；
  - `ProviderTranslator`：包裝任何 `ModelProvider`（Ollama 或 OpenAI-compatible），一次批次最多 40 行／6000 字元（可用 `TELA_TRANSLATION_BATCH_MAX_LINES`／`_BATCH_MAX_CHARS` 調），system prompt 要求專業配音翻譯保留語氣／角色／長度並**只**回 `{"translations": [...]}`，`format=json`；解析器接受 JSON object（`translations`／`lines`／`results`／`items`／`text`）、bare list、markdown code fence、前後綴文字中的 JSON；逐行非空、數量必須與輸入完全相同，否則 `AdapterBadOutput`（502 `adapter_invalid_output`）；累計 usage／cost，`ProviderTimeout` → `AdapterTimeout`（504 `provider_timeout`），其他 provider 錯誤 → `AdapterError("translation_failed", 502)`；對 Ollama 只在 `think`／`options` 非 None 時傳。**PR #94 復核修正**：非本機 endpoint 受 `TELA_TRANSLATION_ALLOW_ONLINE=1`（或 `TELA_AUDIO_ALLOW_ONLINE=1`）閘門限制，違反回 403 `adapter_egress_blocked`；`local_only`（env `TELA_TRANSLATION_LOCAL_ONLY=1` 或持久化 `dialogue.translate` model route 的 `local_only=true`）拒絕遠端翻譯；輸入總字數上限 `TELA_TRANSLATION_MAX_CHARS`（預設 20,000）與批次數上限 `TELA_TRANSLATION_MAX_BATCHES`（預設 8），超過回 413 `payload_too_large`。
  - `UnconfiguredTranslator`：選了真模式但缺 `TELA_TRANSLATION_MODEL`／base URL 等，呼叫時丟 `AdapterNotConfigured`（503 `adapter_not_configured`），不假裝成功。
  - `build_translation_adapter(settings, transport=None)`：`TELA_TRANSLATION_ADAPTER_MODE`（或 `Settings.translation_adapter_mode`，預設 `mock`）＝`mock|ollama|openai-compatible`；`ollama` 用 `TELA_TRANSLATION_MODEL`／`TELA_TRANSLATION_BASE_URL`（fallback `TELA_OLLAMA_URL`／`OLLAMA_HOST`／`http://127.0.0.1:11434`）＋ `TELA_TRANSLATION_*`／fallback `TELA_OLLAMA_*` 的 think/options/timeout/retries；`openai-compatible` 用 `TELA_TRANSLATION_BASE_URL`（fallback `TELA_OPENAI_COMPATIBLE_BASE_URL`）＋`TELA_TRANSLATION_MODEL`；**key 回退與 base URL 一致（PR #94 復核 P1-2）**：顯式 `TELA_TRANSLATION_API_KEY_ENV` 優先；若用顯式 `TELA_TRANSLATION_BASE_URL` 則預設 key env `TELA_TRANSLATION_API_KEY`；若 base URL 來自 fallback `TELA_OPENAI_COMPATIBLE_BASE_URL` 則預設 key env `TELA_OPENAI_COMPATIBLE_API_KEY_ENV`／`TELA_OPENAI_COMPATIBLE_API_KEY`。
- `AudioAdapters` 新增 `translator` 欄位，`factory.build_audio_adapters` 預設建 `FakeTranslator`（與其他 mock adapter 一致）；`app.audio_api` 匯出 translator 類別。
- **新端點 `POST /api/v1/audio/translate`**（`produce` scope，`extra=forbid`）：body `{texts: 1..200 行（每行 1..4000 字）, target_language, source_language?, context?, series_id?}`；回 `schema="tela.audio.translation.v1"`、`series_id`、`translations[{index, source_text, text}]`、`provider`／`model`／`model_snapshot`／`request_id`、`usage`、`placeholder`、`adapter_mode`、`batches`；成功後寫一筆 `provider_call(task="dialogue.translate")`（`series_id` 有值時寫入該欄位並驗證系列存在與 token 系列權限；`run_provider_call` 走 adapter ledger／budget）；錯誤映射 `adapter_not_configured`(503)／`adapter_egress_blocked`(403)／`payload_too_large`(413，總字數或批次上限)／`adapter_invalid_output`(502)／`provider_timeout`(504)／`translation_failed`(502，**只回例外類型不拼 `str(exc)`**，完整 traceback 只寫 server log）。可用於 dialogue 行或字幕 cue 文字（輸入任意文字陣列）。
- **配音工單翻譯**：`POST /dubbing/jobs`、`POST /episodes/{ep}/dub` 的 body 新增 `translate: bool=false`、`source_language?: str`。**PR #94 復核 P1-1／P1-3 修正**：翻譯在 `run_write` 的 DB 寫事務**之外**先完成（讀連線解析 lines／voice／consent 後呼叫翻譯，idempotent replay 先以 `idempotency.lookup` 回放、不重打 LLM），再把已翻譯結果寫入 job；`translate=true` 且使用 `placeholder=true` 的 mock translator 而 TTS 是真實 adapter（非 `FakeTTSProvider`／非 `fake*` provider id）時直接回 **503 `translation_adapter_not_configured`**，不建立 job、不呼叫 TTS；總字數／批次上限超過回 **413 `payload_too_large`** 且不呼叫翻譯。成功後逐句以翻譯後文字呼叫現有 TTS adapter（`TTSRequest.text=translated`、`language=target_language`）與 `fit_dubbing_line`；結果每行多 `source_text`／`translated=true`，`final_text` 為翻譯＋裁切後文字；`translation` 區塊（provider／model／model_snapshot／request_id／source_language／target_language／usage／placeholder／adapter_mode／line_count／batches）寫入 job `metrics`、`translation` 頂層欄位、sidecar、asset metadata；事件多 `dubbing.translated`（`line_count`／provider／model／placeholder），`dubbing.done` 與 `voice.synthesized` 標 `translated`。翻譯 fatal 設定／權限／大小錯誤（translator 為 None、`AdapterNotConfigured`、`AdapterEgressBlocked`、`AdapterInputTooLarge`）回 503／403／413 並 rollback job；其他翻譯失敗回 201 failed job（`error` 以 `translation_failed:` 開頭，只含例外類型）且不呼叫 TTS。

### 3.2 gpu-host 真實驗證（Ollama 真翻譯＋Qwen3-TTS 真配音）

隔離設定（詳見 run.ps1／run_e2e.py，已刪）：`TELA_TRANSLATION_ADAPTER_MODE=ollama`、`TELA_TRANSLATION_MODEL=qwen38-uncensored:27b`、`TELA_TRANSLATION_THINK=0`、`TELA_TRANSLATION_NUM_PREDICT=256`、`TELA_TRANSLATION_TIMEOUT=300`、`TELA_TRANSLATION_RETRIES=1`；`TELA_TTS_ADAPTER_MODE=command`、`TELA_TTS_CMD=[<tts_audio_suite shared_legacy_t4 python>, <branch qwen3_tts_local.py>, --out-path {out_path}, --capability tts]`、`TELA_QWEN_TTS_VOICE_MAP={"ollie": {instruction: "A bright, clear young boy's voice, about eight years old, friendly and playful, close and front-centered to the microphone, natural cheerful pace.", seed: 12345}}`；`OLLAMA_HOST=127.0.0.1:11434`；真實 Ollama 只讀 `/api/chat`。

| 測試 | 結果 |
| --- | --- |
| `POST /api/v1/audio/translate`（`en → zh`，Ollie 三句） | HTTP 200、**18.323s**、`provider=ollama-translate`、`model=qwen38-uncensored:27b`、`placeholder=false`、`adapter_mode=ollama`、usage 158/39；翻譯：`Hello!`→`你好！`、`Look! A little starfish.`→`看！一只小海星。`、`Say it with me! Starfish!`→`跟我念！海星！` |
| `POST /api/v1/audio/translate`（`en → es`，同三句，熱模型） | HTTP 200、**1.208s**、usage 158/44；翻譯：`¡Hola!`、`Mira, una pequeña estrella de mar.`、`Dilo conmigo: ¡Estrella de mar!` |
| `POST /api/v1/dubbing/jobs`（`target_language=zh`、`source_language=en`、`translate=true`、3 句 `[0–72]／[72–168]／[168–294]` frames、voice `ollie`） | HTTP **201**、**155.378s**（含每句重新載入 Qwen3-TTS VoiceDesign 模型）、job `dub_b012f06e034646289b5c5dbb77ceb2ba`、`status=succeeded`、`translated=true`、`translation.provider=ollama-translate`、`placeholder=false`、`adapter_mode=ollama`；三句 `status=ok`、`text` 為 `你好！`／`看！一只小海星。`、`跟我一起说！海星！`，`source_text` 保留原文；每句翻譯後即時 TTS：時長 0.616875s／1.496875s／1.736875s、WAV 29,654／71,894／83,414 bytes（`adapter_mode=command`、`model_snapshot=Qwen3-TTS-12Hz-1.7B-VoiceDesign@local`）、三條 line stem `status=ready`；sidecar `translated=true`、含 `translation` 與 `lines[].source_text`；`provider_call` 6 筆（`dialogue.translate`×3＋`tts.synthesize`×3，全 `ok`）；事件序列 `voice.created → dubbing.queued → dubbing.started → dubbing.translated → voice.synthesized ×3 → dubbing.done`。 |
| `POST /api/v1/audio/lipsync` | HTTP **501**、`code=lipsync_planned`、`reason=lipsync_backend_unavailable`、`missing_components=[model_weights, comfyui_custom_node, tela_adapter]`、`install_options` 4 種後端。 |

- 翻譯模型非決定性：同一句在 `/audio/translate`（`跟我念！海星！`）與 `/dubbing/jobs`（`跟我一起说！海星！`）得到不同但語意一致的譯法（temperature 0.1）；人工篩選／術語表是後續項。
- 音檔為 24 kHz 單聲道 WAV（由 Qwen3-TTS bridge 輸出），本次以 bridge 實測時長與檔案大小驗證存在，未另做 Whisper 回聽（`small.en` 為英文專用模型，會拒絕中文語言碼；`medium` 可多語言但較慢）。
- 驗證產物（`providers.json`／`translate.json`／`dubbing_zh.json`／`lipsync.json`／`provider_calls.json`／`events.json`／`summary.json`）存於 gpu-host `<tela-root>\temp\providers-lipsync`，複製摘要後已整棵刪除；遠端 `/providers` 顯示 `fake`＋`ollama`，自動註冊的 `qwen3-vl:8b` 標為 vision。
- **PR #94 復核修正後真機重跑（2026-12-22，同一隔離 temp／已刪、部署未動、Ollama 只讀）**：`GET /providers` 自動註冊 `ollama` 3 模型（探測 **129.5ms**）；`POST /audio/translate` zh **20.904s**（`你好！`／`看！一只小海星。`／`跟我一起说！海星！`，usage 158/40）、es **1.266s**（`¡Hola!`／`¡Mira! Una pequeña estrella de mar.`／`Dilo conmigo: ¡Estrella de mar!`，usage 158/45）；`POST /dubbing/jobs translate=true`（zh，Qwen3-TTS command adapter，翻譯已移出寫事務）HTTP 201、job `dub_1213bbaba12d41edad079feb3c284ac9`、`status=succeeded`、**145.793s**、3/3 ok、0.617／1.497／1.257s、29,654／71,894／60,374 B、`placeholder=false`、`translation.placeholder=false`、sidecar `translated=true`、`provider_call` 6 筆（`dialogue.translate`×3＋`tts.synthesize`×3）、事件同樣含 `dubbing.translated`；`POST /audio/lipsync` 501 結構化（回應無主機路徑）。

## 4. 測試與限制

- 本機驗證（PR #94 復核修正後，rebase 到 `origin/main` @ `8288dcc`（含 PR #91 SDK/CLI、PR #92 editorials、PR #93 webhooks/ops））：`ruff check . ../sdk ../scripts/adapters ../scripts/resolve` 0 issues、`compileall` OK、完整 `pytest -q` **1899 passed, 6 skipped in 255.33s**（新增 `test_providers_autoregister.py` 11、`test_providers_ollama_options.py` 23、`test_audio_translation.py` 23 collected）。
- 新增測試：`backend/tests/test_providers_autoregister.py`（Ollama 探索／allowlist／vision／環境設定、不可達／壞列表 graceful、`OLLAMA_HOST=0.0.0.0` 正規化與本地判定、線上 provider 缺 key→成功、簡寫 env、並行探測 barrier 測試、停用／idempotent、lifespan 呼叫與 event loop 不被阻塞測試）、`test_providers_ollama_options.py`（think／options 預設與 per-call、thinking metadata、非法參數、connect 重試／POST read timeout 不重試／GET timeout 重試、0.0.0.0 local、env 解析、VLM runner 接線）、`test_audio_translation.py`（`/audio/translate` fake／錯誤映射／驗證／總字數與批次上限 413／`series_id`／local_only／egress 403／generic error 不外洩、JSON 解析變體、批次與 usage、Ollama think/options 與預設不送 think、adapter mode 建構與 key 回退、dubbing `translate=true` 端到端（mock 與真 ProviderTranslator+真 TTS）、mock 翻譯+真 TTS 拒絕、翻譯在寫事務外與 idempotent replay、`/episodes/{ep}/dub` 翻譯、lipsync 501 結構且無主機路徑）。
- 全部新舊測試以 fake transport／注入 runner／測試用 fake TTS，不依賴真 Ollama／GPU／外網（`test_providers_*` 以 `httpx.MockTransport`；翻譯直接測 `FakeTranslator`／stub provider／Ollama MockTransport）。
- 限制：線上 provider 自動註冊只用 MockTransport 驗證（無真 key）；Ollama auto-register 只探測 `/api/tags`（不自動 pull 模型）；`OllamaProvider` 的 `think` 只影響 Ollama `/api/chat`（其他 provider 仍由各自的 `response_format`／HTTP 設定）；`/audio/translate` 與 dubbing 翻譯仍為同步請求，現以 20,000 字／8 批次上限（約 4 批 6,000 字）bound 住最壞耗時，尚未改為非同步 job；repo 沒有持久化的 per-series `local_only` 欄位，dubbing 的 local_only 以持久化 `dialogue.translate` model route `local_only` 或 `TELA_TRANSLATION_LOCAL_ONLY` 執行（並仍檢查 series 歸屬）；翻譯器以整批 JSON 回應，長對話需注意模型輸出 token 上限（`TELA_TRANSLATION_NUM_PREDICT` 可調）；翻譯後 TTS 時長仍以既有 `fit_dubbing_line` ±8% 伸縮／LLM 縮短／needs_human 流程處理（目前 repo 只有 deterministic `FakeLLMShortener`，無真 LLM shortener prompt，未做多語 shortener 驗證）、未做自動字幕重排與回聽 QA；`POST /audio/lipsync` 尚未真做（見 §1）。

## 5. PR #94 複核修正（2026-12-22）

| 複核項 | 修正 |
| --- | --- |
| P1-1 mock 翻譯餵真 TTS | `_ensure_translation_matches_tts`：`translation_doc.placeholder=true` 且 TTS 非 `FakeTTSProvider`／非 `fake*`／`mock*` provider id → 503 `translation_adapter_not_configured`，在翻譯後、寫入 job 前（且於 job action 再檢查）；mock 翻譯＋fake TTS 仍可跑 placeholder 流程。測試 `test_dubbing_mock_translation_with_real_tts_rejected`。 |
| P1-2 線上翻譯繞過外送閘門 | `ProviderTranslator` 非本機 endpoint 需 `TELA_TRANSLATION_ALLOW_ONLINE=1` 或 `TELA_AUDIO_ALLOW_ONLINE=1`，否則 403 `adapter_egress_blocked`；`TELA_TRANSLATION_LOCAL_ONLY=1` 或持久化 `dialogue.translate` route `local_only=true` 拒絕遠端翻譯（`_translation_requires_local`＋`translator_is_local`）；`/audio/translate` 可帶 `series_id` 做系列權限／歸屬與 ledger 標記；openai-compatible key 回退與 base URL 一致（fallback base → fallback `TELA_OPENAI_COMPATIBLE_API_KEY_ENV`／`_API_KEY`）。測試 `test_translate_endpoint_egress_and_local_only_policy`、`test_online_translation_key_fallback_matches_base_url`。 |
| P1-3 無總量上限／寫事務內翻譯 | 新增 `translation_limits`：`TELA_TRANSLATION_MAX_CHARS`（預設 20,000）、`TELA_TRANSLATION_MAX_BATCHES`（預設 8）、`_BATCH_MAX_CHARS`（6000）、`_BATCH_MAX_LINES`（40）；`/audio/translate` 與 dubbing translate 超過回 413 `payload_too_large` 且不呼叫 LLM；dubbing 翻譯移到 `run_write` 之外先做（idempotent replay 先 lookup 回放），DB 寫事務只持久化結果；測試含 SQLite `BEGIN IMMEDIATE` 鎖檢查與 replay 不重打。 |
| P1-4 啟動阻塞／`0.0.0.0` | `main.py` 以 `await asyncio.to_thread(...)` 執行 `auto_register`（+ lock）；線上 provider 以 `ThreadPoolExecutor` 並行探測；`OLLAMA_HOST=0.0.0.0`／`[::]` 正規化為 `127.0.0.1`，`OllamaProvider.local` 用 `is_loopback_host`（cloud tag 過濾與 local_only 正確）；`OllamaProvider` 建構子同樣正規化。測試 `test_lifespan_auto_register_does_not_block_event_loop`、`test_auto_register_ollama_unspecified_host_maps_to_loopback_and_local`、`test_online_provider_probes_run_concurrently`。 |
| P2 重試重複計費 | `HttpProvider.request`：POST 只重試 `ConnectError`／`ConnectTimeout` 與 502/503；408/504、read timeout、其他 `TransportError` 不重試；GET 保持 timeout/transport 重試；測試 `test_post_read_timeout_is_not_retried_to_avoid_duplicate_billing`、`test_get_read_timeout_is_retried`。 |
| P2 think=false 兼容 | 翻譯 adapter 未設 `TELA_TRANSLATION_THINK` 時 `think=None` 且 payload 不送 `think`（不再強制 false）；需關 thinking 的模型請設 `0`。測試 `test_dubbing_real_provider_translator_with_real_tts_and_default_think_omitted`。 |
| P2 lipsync 硬編碼主機路徑 | `lipsync.py` 的 `missing_components`／`install_options`／`detail` 改為通用文字（無 `D:\`／`D:\`／`gpu-host`）；主機掃描證據只保留本報告 §1.1；測試斷言回應不含主機路徑。 |
| P2 `str(exc)` 外洩 | `/audio/translate` 通用例外只回 `type(exc).__name__` 並 `logger.exception`；dubbing 翻譯失敗也只記類型（`AdapterError` 用既有結構化 `code`／固定 `detail`）。測試 `test_translate_endpoint_generic_error_detail_is_sanitized`。 |
| P2 其他 | `auto_register` 加 `threading.Lock`；`llm_shorten` 目前 repo 只有 deterministic `FakeLLMShortener`（無真 LLM prompt）列為限制；測試缺口（mock 翻譯+真 TTS、線上+local_only、413、`0.0.0.0`、啟動不阻塞、重試、think 兼容、series_id）已補。 |
