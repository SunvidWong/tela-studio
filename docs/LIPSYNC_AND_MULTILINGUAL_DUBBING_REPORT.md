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

---

## 5. Follow-up（`tela-i18n-lipsync`）：術語表、字幕 retiming、回聽 QA 與 Wav2Lip 真接

- 分支：`SunvidWong/tela-i18n-lipsync`（rebase 到 `origin/main` @ `09bbccc`，已含 PR #92／#93／#94／#96）
- 執行日期：2026-12-22（主機本地 UTC+08:00）
- 約束遵守：未修改 `<tela-root>\app` 部署、未佔用 8765／17860／8188、未動 Ollama `127.0.0.1:11434`（真翻譯只讀 `/api/chat`）；真機驗證用分支程式複本在 `D:\tela-i18n-verify`＋隔離 data root（以 deploy `.venv` Python 3.14.7 的 FastAPI `TestClient` 跑真端點，未另起常駐服務）；Wav2Lip 模型裝在 `D:\AI-Models\lipsync\wav2lip`（未寫 C:）；驗證證據另存 `D:\AI-Models\lipsync\verify\`（`summary.json`、`followup.json`、2 支 lipsync 成片＋sidecar），`D:\tela-i18n-verify` 驗證完已清理。

### 5.0 摘要

| 項目 | 狀態 | 重點 |
| --- | --- | --- |
| 翻譯 glossary（術語表） | **已完成（單元／端點測試＋gpu-host 真 Ollama）** | 新增 `series_glossary` 表與 `GET/PUT/DELETE /series/{id}/glossary`、request `glossary` / `glossary_mode` / `backcheck`；`ProviderTranslator` prompt 注入、逐行驗證固定譯法、缺漏自動修復一次、可選回譯一致性；真跑 `en→zh`（`Ollie→奥利`、`Stella→斯特拉`）：`你好，奥利！`／`斯特拉和奥利来了。`／`看！一只小海星。`，`glossary.consistent=true`、4 term hits、0 violations、`repair_attempts=0`、回譯 mean 0.8413／retention 1.0（53.55s、2 次 LLM calls）。 |
| 字幕 retiming | **已完成（純運算／端點／dubbing 整合測試＋真 TTS 配音）** | 新增 `audio/subtitle_retime.py` 與 `POST /audio/subtitles:retime`；dubbing 自動依每句 TTS 實際時長重排 cue（保持原時間線總長 12.25s；超出按比例縮放；剩餘時間按原 gap 權重分配；可選 Whisper segments 對時），輸出 `subtitles` 文件＋SRT；真跑 3 句中文配音（0.856875／1.576875／2.456875s）→ 3 cues、`duration_source=tts`、`duration_scale=1.0`、`gap_total_sec=7.359375`、SRT 179 B。 |
| 回聽 QA | **已完成（fake 測試＋真 whisper medium 中文回聽）** | 新增 `audio_api/listen_qa.py`＋`POST /audio/listen-qa`：ASR 文本相似度／WER、逐行匹配、語速（英文 words/s、CJK chars/s）、靜音／clipping／true peak／響度、截斷偵測、0–100 分與 issues；`D:\T8\hf\hub` 已有 faster-whisper `medium` 多語模型（`small.en` 只能英文）。真跑 3 句 TTS 中文：line 0 被 Whisper 聽成「你好嘞」→ `text_mismatch` fail（similarity 0.571，score 80.7，僅此一項；其餘音訊檢查全 pass），line 1 pass（0.7692／89.6），line 2 pass（1.0／100）；音訊 LUFS −17.19／−20.74／−18.13、true peak −6.26／−5.05／−5.49、無 clipping／silence。 |
| lip-sync 後端 | **已安裝 Wav2Lip 並真跑（Ollie 12.25s 成片，2 個 `/audio/lipsync` job 全 pass）** | 模型放 `D:\AI-Models\lipsync\wav2lip`（`wav2lip_gan.pth` 435,801,865 B、`s3fd.pth` 89,843,225 B；授權為個人／研究／非商用，asset 記 `license_status=unverified` 走 delivery gate）；新增 `scripts/adapters/wav2lip_lipsync.py`＋command adapter；`POST /audio/lipsync` 預設仍 501，設 `TELA_LIPSYNC_ADAPTER_MODE=command` 後回 202＋async job／回執／`audio_asset(type=lipsync)`／結構化 QA；真跑原音軌與 TTS 音軌（0.857s→補靜音至 12.25s）均產出 294 幀／1376×768／12.25s mp4（7,812,297 B 與 7,665,028 B），QA 8 項全 pass、臉部 294/294、嘴部變動 294/294。**注意**：Ollie 是黃色卡通小雞，SFD／YuNet 人臉偵測在該片幾乎全失敗（285/294 未檢出），真跑用人工 `box [120,410,440,900]`；卡通臉自動偵測仍需另解。 |

### 5.1 翻譯 glossary（`backend/app/audio_api/glossary.py`）

- 資料模型／解析：`GlossaryEntry(source, target, aliases, case_sensitive, notes)`；接受 mapping（`{"Ollie":"奥利"}`）或 entry list（`[{source,target,aliases?,case_sensitive?,notes?}]`），最多 200 條、term ≤100 字、每條 ≤8 aliases；重複 source 以最後一筆覆蓋。拉丁詞用 word-boundary 比對（`Ollie` 不誤中 `collie`／`ollies`），CJK 用子字串；預設 case-sensitive，可設 `case_sensitive=false`。
- Series 持久化：`audio_api.migrations` 新增 `series_glossary(series_id PK, entries_json, version, updated_by, updated_at)`；`GET/PUT/DELETE /api/v1/series/{series_id}/glossary`（read／produce；`schema="tela.audio.glossary.v1"`；PUT 版本 +1；空表 GET 回 `count=0, version=0`；不存在系列 404、錯系列 token 403）。request `glossary` 與 series glossary 合併（**request 優先**），`/audio/translate`、`POST /dubbing/jobs`、`POST /episodes/{ep}/dub` 共用同一解析。
- Prompt 注入：只把該 batch 命中到的條目（source/alias 出現在輸入）放進 system prompt（`Ollie -> 奥利 (aliases: ...) [notes]`）與 JSON body `glossary`；`repair` 時另加 `glossary_repair[{line_index, source_term, required_target, message}]` 指示模型逐行修正。
- 一致性檢查：`validate_glossary_translation()` 逐行檢查「來源出現 glossary source/alias → 譯文必須包含固定 target」；`ProviderTranslator` 每批未命中先自動修復一次（`TELA_TRANSLATION_GLOSSARY_REPAIR_ATTEMPTS` 預設 1、0–3），仍缺：`glossary_mode=enforce`（預設，`TELA_TRANSLATION_GLOSSARY_MODE`）→ `AdapterBadOutput`（502 `adapter_invalid_output`）；`warn` → 只記 `glossary.violations`；`off` → 不驗證。`FakeTranslator` 用同一驗證函式（測試 mock 翻譯也受檢）。
- 回譯檢查：`backcheck: true`（或 `TELA_TRANSLATION_BACKCHECK=1`）會把譯文以反向 prompt 回譯（最多 40 行，支援 `source_language` 反推），計算 normalized SequenceMatcher `mean_similarity`／`min_similarity`、逐行相似度、glossary source 詞保留率與 `glossary_violations`；預設只回報，`TELA_TRANSLATION_BACKCHECK_ENFORCE=1` 才因此回 502；`TELA_TRANSLATION_BACKCHECK_MIN_SIMILARITY` 預設 0.45。
- 回應欄位：`/audio/translate` 與 dubbing `translation` 新增 `glossary{mode,term_count,entries,matched_lines,term_hits,violation_count,violations,consistent,repair_attempts}`、`backcheck{...}`；`content_hash` 納入 glossary／mode／backcheck，避免不同 glossary 命中同 cache；request／series glossary 也寫入 job sidecar／asset metadata。
- 測試：`backend/tests/test_audio_glossary.py`（6 tests）涵蓋解析／alias／word boundary／限制、prompt 注入＋repair、enforce／warn／off、回譯成功與失敗、series 端點權限與版本、series+request merge／override、dubbing translate glossary；真跑證據見 §5.0／`summary.json`。

### 5.2 字幕 retiming（`backend/app/audio/subtitle_retime.py`、`audio_api/routes_subtitles.py`）

- 純運算 API `retime_cues_to_durations(cues, durations, total_duration_sec=..., min_cue_sec=0.12, duration_padding_sec=0, segments=None, match_threshold=0.4)`：
  1. 每句取 TTS 實測時長（缺量測時 fallback 原 cue 長度；`duration_padding_sec` 可加 padding；低於 `min_cue_sec` 補齊）；
  2. 新語音總長 > 時間線總長時按比例縮放（`duration_scale`），確保總長不變且不重疊；
  3. 剩餘自由時間按原 cue 佈局的 lead-in／inter-cue／tail gap 權重分配（原 gap 全為 0 時平均分配到句間與 tail）；
  4. 可選 `segments`（Whisper 或 request transcript）以 normalized 文本相似度配對，命中時改用 ASR 起止（clamp 在 `total_duration_sec` 內、非重疊、不足最小長度時回退排程）；
  5. 回傳每 cue 的 `original_start_sec`／`original_end_sec`／`target_duration_sec`／`applied_duration_sec`／`aligned` 與整體 `speech_before_sec`／`speech_after_sec`／`gap_total_sec`。
- 端點 `POST /api/v1/audio/subtitles:retime`（produce，`schema=tela.audio.subtitles.retime.v1`）：`cues` 1..500、`durations` 可為數列／`{index|line_index,duration_sec?,audio_path?}` 陣列／mapping（`audio_path` 限 data_root 內，ffprobe 量長度）、`transcript` 或 `whisper:true`＋`audio_path`（注入 `app.state.transcriber`／`whisper` 或 `TELA_WHISPER_CMD`）、`language`、`match_threshold`；無 transcriber 且要求 whisper 回 422 `transcriber_unavailable`；回應含完整 `cues` 與 `whisper{used,segments,matched,source}`。
- Dubbing 自動整合：`POST /dubbing/jobs`／`/episodes/{ep}/dub` 新增 `retime_subtitles: bool=true` 與可選 `subtitle_segments`；結果每行多 `subtitle{start_sec,end_sec,text,aligned}`，job 頂層／sidecar 多 `subtitles`（schema `tela.audio.subtitles.retime.v1`、`cues`、`duration_source=tts`、`total_duration_sec`、`duration_scale`、`whisper_matched`、`srt_path`／`srt_sha256`／`srt_size_bytes`）與 `artifacts.subtitles`；另寫 `{job_id}.srt` 於 job `audio` 目錄；既有 `stems[]` 長度契約不變（3 句仍 3 line stems＋1 dialogue）；`dubbing.done` 加 `subtitles_retimed`／`subtitle_cue_count`。
- 真跑（§5.0 dubbing job）：原 lines 3 句時間窗 `[0–72]/[72–168]/[168–294]` frames，原時間線 12.25s；TTS 實際 0.856875／1.576875／2.456875s → retimed cues `0–0.856875`、`3.31–4.886875`、`7.34–9.796875`（tail 留 2.453125s），`total_duration_sec=12.25`、`speech_after_sec=4.890625`、`gap_total_sec=7.359375`、`duration_scale=1.0`、SRT 179 B；Whisper 對時以 fake transcriber／request transcript／dubbing `subtitle_segments` 測試（真跑未用 Whisper 重排，只做回聽 QA）。
- 測試：`backend/tests/test_audio_subtitles_retime.py`（6 tests）涵蓋正常縮放／保持總長／超長比例縮放／mapping 與 fallback／Whisper segments 覆寫／端點（含音檔量長度、transcript、注入 whisper、權限、錯誤）／dubbing 自動 retiming＋SRT＋`subtitle_segments`＋停用。

### 5.3 回聽 QA（`backend/app/audio_api/listen_qa.py`、`audio_api/routes_qa.py`）

- Whisper 模型盤點：`D:\T8\hf\hub` 已有 `models--Systran--faster-whisper-small.en`（英文專用，request 帶 `zh` 會 exit 2）與 **`models--Systran--faster-whisper-medium`（多語）**；因此中文回聽以 `TELA_WHISPER_CMD="<ComfyUI venv python>" "<whisper_faster.py>" --model medium --audio {audio}`，`language=zh` 由 provider 自動追加；本分支未下載新 Whisper 模型。
- 端點 `POST /api/v1/audio/listen-qa`（produce，`schema=tela.audio.listen_qa.v1`）：body `audio_path`（data_root 內）、`lines[{index?,text,duration_sec?,start_sec?,end_sec?}]`、`language?`、`transcript?`、`thresholds?`、`expected_total_duration_sec?`。ASR 來源：request `transcript` → `app.state.whisper`／`transcriber` → `TELA_WHISPER_CMD`；均無回 422 `transcriber_unavailable`；未偽造結果。
- 檢查與輸出：
  - `text`：normalized SequenceMatcher `similarity`、word/char `word_error_rate`、expected／recognized 文本與 unit；低於 `min_similarity`（預設 0.65）→ `text_mismatch` fail。
  - `lines[]`：逐行以相似度配對 ASR segments（`matched`、`similarity`、`recognized_text`、`asr_start_sec/end_sec`、`duration_used_sec`、`speech_rate`）；缺行 `line_missing` warn、最後一行缺 `truncation_suspected` fail、ASR 空 `no_speech_recognized` fail。
  - `speech_rate`：英文 `words_per_sec`（0.8–4.5）、CJK／zh/ja/ko `chars_per_sec`（1.2–8.5），逐行與 overall；過快／過慢記 `speech_rate_fast`／`speech_rate_slow` warn（thresholds 可覆寫）。
  - `audio`：`AudioMeasurements`（ffprobe／loudnorm／silencedetect／volumedetect，可注入 probe）：audio stream、duration、integrated LUFS（−26..−9）、true peak（≤0 dBTP）、silence（最大段 >2s 或比例 >0.5）、clipping_samples>0；任何探針失敗記 probe errors 而不是假 pass。
  - `truncation`：若總時長／逐句時長總和 > 音檔長度（>max(0.15s,3%)）→ `audio_truncated` fail；ASR 語音結尾距音檔尾過遠 → `trailing_silence` warn。
  - `score`：text 45%＋coverage 20%＋rate 15%＋audio 20%；`status=fail`（任何 fail 或 score<55）／`warn`（任何 warn 或 score<80）／`pass`；`passed`、`needs_human_review`、`checks{text,coverage,speech_rate,audio,truncation}`、`issues[]` 完整輸出。
- 真跑（whisper medium CPU，3 句 TTS 中文）：
  - line 0 `你好，奥利！`（0.856875s）：ASR `你好嘞`（0.76s）→ similarity 0.5714、WER 0.5、`issues=[text_mismatch fail]`、`status=fail`、score 80.7；audio checks 全 pass（LUFS −17.19、TP −6.26、0 silence／clipping）、rate 4.668 chars/s 正常。
  - line 1 `看！一只小海星。`（1.576875s）：ASR `看看,一隻小海星` → similarity 0.7692、score 89.6、`status=pass`、issues 空；rate 3.805 chars/s。
  - line 2 `斯特拉说：跟我念！海星！`（2.456875s）：ASR `斯特拉说 跟我念海星` → similarity 1.0、score 100、`status=pass`、rate 3.663 chars/s。
  - 結論：QA 真實抓出第 0 句可能咬字／短句 ASR 辨識問題（需人耳回聽或重配）；其餘兩句與所有音訊技術指標正常。
- 測試：`backend/tests/test_audio_listen_qa.py`（5 tests）：fake transcriber／probe 的 pass、mismatch＋截斷＋靜音／clipping／peak／響度、語速過快／過慢／CJK、門檻覆寫、錯誤與端點權限／路徑／transcript；全部 fake，不需 GPU／Ollama／外網。

### 5.4 Lip-sync 後端：調查、下載安裝與真跑

#### 5.4.1 安裝內容（gpu-host，2026-12-22）

- 調查結論與 PR #94 一致：`S:`／`P:` 沒有任何 Wav2Lip／LatentSync／MuseTalk／SyncNet 權重或 ComfyUI lip-sync 節點；`<comfyui-root>\ComfyUI-Installs\ComfyUI\ComfyUI\.venv` 只有 `insightface 2.1`／`mediapipe 1.0.1`／`cv2 5.0` 等，不含 lip-sync 模型。HF（huggingface.co）可連；選擇**小而成熟**的 Wav2Lip（`camenduru/Wav2Lip` HF mirror：上游 Rudrabha/Wav2Lip code＋官方 `wav2lip_gan.pth`／`s3fd.pth`），未下載 LatentSync／MuseTalk／InfiniteTalk。
- 安裝位置（全部在 P:，未放 C:）：`D:\AI-Models\lipsync\wav2lip\`：
  - `checkpoints/wav2lip_gan.pth` **435,801,865 B**，sha256 `ca9ab7b7b812c0e80a6e70a5977c545a1e8a365a6c49d5e533023c034d7ac3d8`
  - `face_detection/detection/sfd/s3fd.pth` **89,843,225 B**，sha256 `619a31681264d3f7f7fc7a16a42cbbe8b23f31a256f75a366e5a1bcd59b33543`
  - 上游 code（`models/`、`face_detection/`、`audio.py`、`hparams.py`、`inference.py`、README，共 22 檔 / ~1.1 MB）與 `checkpoints/README.md`。
  - 沒有對 ComfyUI `.venv` 執行 pip install／改動；`wav2lip_lipsync.py` 直接以現有 ComfyUI venv Python 3.13.12（torch 2.12.1+cu130、numpy 2.3.2、cv2 5.0.0、librosa 1.0.0、scipy 1.18.0）跑，臨時檔全在輸出目錄旁（data_root 內），跑完刪除。
- **授權（重要）**：上游 Wav2Lip README 明載「can only be used for personal/research/non-commercial purposes」，`wav2lip_gan.pth` 亦沿用該限制；本分支所有 lipsync `audio_asset` 一律 `license_status=unverified`（`delivery gate` 回 `deliverable=false`、`license_unverified`），sidecar 寫 `license_notes`。商用交付前必須取得授權（Sync Labs 商用版／LatentSync 等另行評估）或替換模型。
- 顯存：RTX 6000D 85.6 GiB（使用中 0 MiB）；真跑用 `cuda`，單支 12.25s 成片約 17.8–20.8s（含模型載入；另 header 外層 job 量測 24.3s／21.6s，含前後處理與 QA）；同時有 GTX 1660 Ti 但未使用。

#### 5.4.2 接法（`scripts/adapters/wav2lip_lipsync.py`＋`audio_api/lipsync_backends.py`）

- Script：argv 明確傳參（不 shell）、ffmpeg 抽 16k mono WAV→依影片時長補／切音訊並**回寫 padded wav**（TTS 音軌短於影片時保持完整 12.25s 時間線）→ librosa 1.0 相容 mel（與上游 hparams 相同公式）→ 逐幀臉部裁切（SFD／YuNet／人工 box）→ Wav2Lip batch 推論→OpenCV 寫無聲 mp4→ffmpeg libx264+AAC mux→寫 `<out_path>.json` sidecar（duration／frames／fps／detector／device／`face_detected_ratio`／`mouth_changed_frames`／`face_region_mean_abs_diff`／`mouth_region_mean_abs_diff`／`checkpoint_sha256`／license notes）。
- 臉部偵測限制：Ollie 是黃色卡通小雞（非真人臉），SFD 在 294 幀中 285 幀未檢出（auto fallback YuNet 也不足）；本次真跑以人工 `--box top bottom left right = 120 410 440 900`（由畫面顏色分析＋qwen3-vl:8b 描述輔助定出頭部範圍）。script 保留 `--detector auto|sfd|yunet|box` 與 `--yunet-model`（`<comfyui-root>\ComfyUI-Installs\ComfyUI\ComfyUI\custom_nodes\comfyui-vrgamedevgirl\assets\face_detection_yunet_2023mar.onnx`），真人臉短片可走 auto；卡通角色需 per-character box 或更好卡通偵測器。
- Command adapter：`TELA_LIPSYNC_ADAPTER_MODE=command`＋`TELA_LIPSYNC_CMD=<JSON argv>`（必含 `{out_path}`；支援 `{video_path}`／`{audio_path}`／`{out_dir}`／`{request_json}`／`{repo_dir}`／`{checkpoint}`／`{device}`／`{detector}`／`{box}`／`{pads}`／`{resize_factor}`／`{yunet_model}`）。**PR #98 復核後**：request `options` 只接受 `box`／`pads`／`detector`／`device`／`resize_factor`（未知或路徑類 key 回 422；`device`∈`auto|cuda|cpu`、`detector`∈`auto|sfd|yunet|box`、`resize_factor` 1–8、`box`/`pads` 為 4 個非負整數，拒絕 `-` 開頭 argparse 走私）；`repo_dir`／`checkpoint`／`yunet_model` **只能由 server env** `TELA_WAV2LIP_DIR`／`TELA_WAV2LIP_CHECKPOINT`／`TELA_YUNET_MODEL` 設定，不進 request；script 拒絕 UNC／選項式路徑、強制 checkpoint sha256 白名單（僅 `ca9ab7b7…`）且只以 `torch.load(weights_only=True)` 載入（無 `weights_only=False` 回退）。timeout `TELA_LIPSYNC_CMD_TIMEOUT=900`、max bytes、輸出需在 data_root 且為 video container（`ftyp`／webm／avi）；工作目錄 `temp/lipsync-adapters`（data_root 內）；sidecar／stdout／stderr log 保留在 run dir。
- 非同步 job／回執／AA：新增 `lipsync_job` 表；`POST /audio/lipsync` 以 idempotency＋`run_write` 建 queued job 回 **202**（response snapshot queued），FastAPI `BackgroundTasks` 在背景跑 `execute_lipsync_job`（DB 寫事務外執行推論，避免長鎖）→ 成功寫最終 mp4＋sidecar（`tela.audio.lipsync.v1`，含輸入／輸出 sha256）→ 建 `audio_asset(type=lipsync, license_status=unverified, metadata json)` → 更新 job `succeeded`／`needs_review`（QA fail）；失敗 `failed`＋`error`；`GET /audio/lipsync/jobs/{id}` 回 job＋asset＋QA；`GET /audio/lipsync/status` 回 adapter 狀態；事件 `lipsync.queued/started/done|failed`。**PR #98 復核後**：`lipsync_job` 增加孤兒回收——app 啟動 lifespan 把所有殘留 `queued`／`started` 標 `failed`（`error="orphaned: ..."`、`lipsync.failed` 事件 reason=`orphaned`）；`GET /audio/lipsync/jobs/{id}` 亦會把超過 `TELA_LIPSYNC_CMD_TIMEOUT + TELA_LIPSYNC_ORPHAN_GRACE_SEC`（預設 600+120s）的 job 回收；`license_status` 由 server 強制 `unverified`（忽略 adapter sidecar 自報，sidecar 只記 `reported_license_status` 供稽核）。仍非持久化佇列／無 cancel 端點（列為遺留）。
- QA（`lipsync_qa.py`）：`method="structural"`，檢查 output 可讀、source/output 時長（容差 max(0.15s,2%)）、解析度、幀數、音軌存在、音軌時長與影片一致、輸出音訊與輸入音訊（允許依影片長度 pad）、`lip_sync_structural`（需 `face_detected_ratio≥0.8` 且 `mouth_changed_frames>0`；數字來自 script 每幀比較 generated face 下半部與原圖的 pixel diff）；輸出 `status`／`passed`／`verified`／`checks[]`／`metrics`／`issues[]`／`syncnet{available:false, reason}`。**不是 SyncNet LSE-C/LSE-D 學習式分數**（無 SyncNet 權重），真人口型品質仍需人工 QC；placeholder fake 輸出記 `status=unknown, placeholder=true, simulated=true`。

#### 5.4.3 真跑證據（`POST /api/v1/audio/lipsync`，gpu-host 隔離 data root）

| 測試 | 影片／音訊 | 結果 |
| --- | --- | --- |
| 原音軌 | `renders/ollie_12.25s.mp4`（Ollie `r_23495959c506`，1376×768／24fps／294 幀／12.25s）＋同一影片音軌 | `POST` 202（`ls_5168a165b79f4cf7b824e3f6cf6c217c`），**最終 job `succeeded`、QA `pass`（8/8）**；輸出 12.25s／294 幀／1376×768／7,812,297 B，sha256 `4eefa6b2e3e1941a76f7bd52051116874df02d318585a9849e1a56b270a26151`；sidecar sha256 `08acaaff33afee853bb7f4e3f2db588ba539ceb36e8a31ffda1dd5dbacce45ba`；script 20.823s（外層 POST 量測 24.301s）；`face_detected_ratio=1.0`（294/294）、`mouth_changed_frames=294`、face diff 9.4348／mouth diff 14.78；asset `lipsync_d95951bf804042cc8fcaced116f72755`（license unverified、deliverable false） |
| TTS 音軌（修正後） | 同影片＋dubbing job line 0 `你好，奥利！` WAV（0.856875s、41,174 B、sha256 `cb81f500…`） | `POST` 202（`ls_1add927fc7bc4d0fa4b5344eb300cece`），**job `succeeded`、QA `pass`（8/8）**；script 將 0.857s 音訊補靜音至 12.25s 後輸出 12.25s／294 幀／1376×768／7,665,028 B，sha256 `81b208e6d8997113d25070c830f37fa3102a4863a0373f8d8a5d7e8ea1da4d03`；sidecar sha256 `61cc5c3252385b78965c68c157e731f292e5bfbddcc492d5d86110996fbb1252`；script 17.794s（POST 21.579s）；sidecar `audio_input_duration_sec=0.856875`、`audio_padded_trimmed_to_video_sec=12.25`；mouth_changed 294/294、mouth diff 15.0762；asset `lipsync_fb5885a1cd354de1a0584d091ad4dc9f`（license unverified、deliverable false） |
| 修正前 bug（QA 抓出） | 同 TTS 音軌（未回寫 padded wav，ffmpeg `-shortest` 按原 0.857s 截斷） | job `needs_review`、QA `fail`（`duration_matches_source` fail：0.857 vs 12.250；`frames_match_source` fail：20 vs 294），asset 仍寫但不可交付；QA 正確阻止錯誤成片通過 → 修正 script 回寫 padded wav 後重跑變 pass |

- 事件序列（真跑）：`voice.created → dubbing.queued → dubbing.started → dubbing.translated → voice.synthesized ×3 → dubbing.done → lipsync.queued → lipsync.started → lipsync.done → lipsync.queued → lipsync.started → lipsync.done`；`provider_call`：`dialogue.translate`×2（translate 端點含 backcheck 1 筆＋dubbing 1 筆）、`tts.synthesize`×3；`audio_asset`：dubbing×1（duration 4.890625s）＋lipsync×2（12.25s，license unverified）。
- 證據檔：`D:\AI-Models\lipsync\verify\{summary.json, followup.json, ollie_lipsync_original_audio.mp4/.json, ollie_lipsync_tts_audio.mp4/.json}`。

### 5.5 其他真跑摘要（Ollie 翻譯＋配音＋retiming）

- Series glossary 端點：PUT `s1` 2 條（Ollie→奥利 alias `Ollie!`、Stella→斯特拉）200、version 1；GET 200（0.029s）。
- `POST /audio/translate`（`qwen38-uncensored:27b`，`en→zh`，`backcheck=true`）：200、**53.551s**、usage calls 2（input 385／output 85）、3 句：`你好，奥利！`／`斯特拉和奥利来了。`／`看！一只小海星。`；`glossary.consistent=true`、`term_count=2`、`matched_lines=[0,1]`、`term_hits=4`、`violation_count=0`、`repair_attempts=0`；`backcheck.mean_similarity=0.8413`、`min=0.5238`、`glossary_retention=1.0`、`passed=true`。
- `POST /dubbing/jobs`（`translate=true`、3 句含 Ollie／Stella、series glossary、Qwen3-TTS command adapter、`TELA_QWEN_TTS_VOICE_MAP` ollie instruction+seed 12345）：201、**264.8s**、job `dub_8d1b2b5c542c4f64a47308f81298cc0b`、`status=succeeded`、`translated=true`、`translation.glossary.consistent=true`（term_hits 3、violations 0、repair 0）、3/3 ok；TTS 實際 0.856875／1.576875／2.456875s、WAV 41,174／75,734／117,974 B（sha256 `cb81f500…`／`b01627ed…`／`f16be30c…`）、每句 audio path 寫入 `results[].audio`；`subtitles` total_duration 12.25s、3 cues、SRT 179 B（sha256 `23c449d9…`）；`audio_asset` dubbing sha `…`、license unverified；`provider_call` 3 筆 tts ok。
- 回聽 QA 3 句結果見 §5.3（1 fail＋2 pass）；OpenAPI（gpu-host 分支複本 `create_app().openapi()`）：**176 paths／216 method-path pairs**，含新 paths `/api/v1/audio/lipsync`、`/audio/lipsync/jobs/{job_id}`、`/audio/lipsync/status`、`/audio/listen-qa`、`/audio/subtitles:retime`、`/audio/translate`、`/series/{series_id}/glossary`。

### 5.6 測試與 lint

- 本機：`ruff check . ../sdk ../scripts/adapters ../scripts/resolve` **0 issues**；`compileall`（含 scripts/adapters）OK；完整 `pytest -q` **1932 passed, 6 skipped in 201.14s**（新增 `test_audio_glossary.py` 6、`test_audio_subtitles_retime.py` 7、`test_audio_listen_qa.py` 6、`test_audio_lipsync_jobs.py` 12；6 skip 為既有平台／libass／opt-in 條件）。
- 真機（gpu-host）：Ollie 12.25s 成片＋真 Ollama 翻譯／glossary／backcheck、Qwen3-TTS 中文配音＋字幕 retiming＋SRT、Whisper medium 回聽、Wav2Lip 真 `POST /audio/lipsync` ×2（原音軌＋TTS 音軌）全跑；驗證用 deploy `.venv` Python 3.14.7，無啟動常駐服務、無動部署 app、無用 8765／17860／8188、Ollama 只讀。

### 5.7 遺留與限制

1. **Wav2Lip 授權**：非商用（research/personal/non-commercial），asset 一律由 **server 強制** `license_status=unverified`（PR #98 復核後不再信任 adapter sidecar 自報；sidecar 記 `reported_license_status`）、deliverable=false，episode-linked lipsync asset 會讓 auto／strict deliver 均回 409 `delivery_gate_failed`（已加端到端測試）；**lipsync mp4 不在 delivery gate 管線內（gate 只查 `audio_asset`），不得直接對外交付**。正式商用前需取得授權或改用有商用授權模型（LatentSync 等需另外審閱權重許可與下載量）。
2. **卡通臉偵測**：SFD／YuNet 對 Ollie 卡通小雞幾乎全失敗，真跑用人工 `box [120,410,440,900]`；其他鏡頭／角色需重新給 box，或接入卡通臉偵測／Auto box 追蹤（目前無）。真人臉 auto SFD／YuNet 路徑未用真人樣片真跑（腳本保留）。
3. **Lip-sync QA 非 SyncNet**：目前只有結構檢查＋face/mouth pixel-diff 啟發式；未安裝 SyncNet／LSE-C／LSE-D 權重，無法量化口型同步品質；真人口型仍需人工 QC；Wav2Lip 自身 96×96 生成解析度與原 1376×768 貼回，畫質有限。
4. **回聽 QA 第 0 句 fail**：Whisper medium 將 TTS「你好，奥利！」聽成「你好嘞」（similarity 0.571）— 可能 TTS 短句咬字或 ASR 誤聽，需人耳回聽／重配；QA 只如實標記，不自動改稿。中文 `chars_per_sec` 與英文 `words_per_sec` 門檻為通用預設，專案可調 thresholds；Whisper medium 在 CPU 每短句 ~15–17s，整集量產建議 GPU／批次或先合成完整 mix 再轉寫。
5. **dubbing 混音**：dubbing job 仍只產逐句 line WAV＋sidecar（無合併 dialogue mix）；`/audio/lipsync` 若只給 `dubbing_job_id` 且多句會回 422 `audio_path_required`，需明確傳 `audio_path`（單句或已混音音軌）。未來可在 dubbing 完自動產生 dialogue mix 再餵 lipsync。
6. **非同步 job 持久性**：in-process `BackgroundTasks`；重啟後 queued/started job 於啟動時回收為 `failed: orphaned`、GET 時亦回收逾時 job（PR #98 復核修正），但仍無 cancel API／不自動續跑；正式部署建議接持久化 job queue／worker。
7. **未做**：單句重跑、同意文件上傳內容、前端翻譯 glossary／retiming／listen QA／lipsync UI、LatentSync／MuseTalk／InfiniteTalk 安裝、SyncNet 評分、真人臉真跑、音訊混合（多聲軌）lipsync；`POST /audio/lipsync` 在沒有設定 `TELA_LIPSYNC_CMD` 的主機仍回結構化 501（不會假裝成功）。
8. **驗證環境**：`D:\tela-i18n-verify` 驗證複本／data root／暫存已清理；保留 `D:\AI-Models\lipsync\wav2lip`（模型）與 `D:\AI-Models\lipsync\verify`（證據）；未改部署 app／Ollama 模型／ComfyUI 服務。


### 5.8 PR #98 Opus 复核修正（P0／P1）

- 复核来源：`/home/user/.agent-a/bots/bot/evals/tela-pr98-review.md`（PR #98，1 P0＋3 P1；默认 `TELA_LIPSYNC_ADAPTER_MODE=unavailable` 的 501 安全行为不变）。
- **P0-1（RCE）已修**：
  - `lipsync_backends.py` 新增 `LIPSYNC_OPTION_KEYS={box,pads,detector,device,resize_factor}` 与 `validate_lipsync_options()`；request `options` 一律拒绝 `repo_dir`/`checkpoint`/`yunet_model` 及任何未知 key（API 回 422，adapter 直呼回 `AdapterBadOutput`）。这些路径只由 server env `TELA_WAV2LIP_DIR` / `TELA_WAV2LIP_CHECKPOINT` / `TELA_YUNET_MODEL` 决定（server 配置亦校验拒绝 UNC/`-` 开头）。
  - `device` 只允许 `auto|cuda|cpu`、`detector` 只允许 `auto|sfd|yunet|box`、`resize_factor` 只允许 1–8 整数；`box`/`pads` 只允许 4 个非负整数（`box` 还需 top<bottom、left<right），不再接受 `-` 开头值做 argparse 走私。
  - `scripts/adapters/wav2lip_lipsync.py`：`torch.load` 只保留 `weights_only=True`（删除 `weights_only=False` 回退）；加载前校验 checkpoint sha256 必须在 `ALLOWED_CHECKPOINT_SHA256={ca9ab7b7…}` 白名单（不符 exit 3）；拒绝 UNC（`\\`/`//`）与 `-` 开头路径（repo_dir/checkpoint/yunet_model 在进入 `sys.path` 前校验）；gpu-host 以新脚本重跑 Ollie 12.25s（`weights_only=True`＋SHA 白名单）成功：294 帧／12.25s／mouth_changed 294/294／18.148s。
  - 测试：API `options` 带路径字段/未知 key/非法枚举 → 422 且 fake 不执行；adapter 合法 options 仍按 server 配置替换 argv，非法 options 不到 runner；script `verify_checkpoint` 白名单与 UNC/option-like 路径拒绝、`_load_model` 无 `weights_only=False`。
- **P1-1（series 隔离）已修**：新增 `common.check_path_series_access(user, root, target)`；`POST /audio/lipsync` 的 `video_path`/`audio_path`（含 asset/job 解析出的路径与 sidecar）、`POST /audio/listen-qa` 的 `audio_path`、`POST /audio/subtitles:retime` 的 `durations[].audio_path` 与 top-level `audio_path` 都要求：有 `series_scope` 的 key 只能引用 `projects/<allowed series>/...`，否则 403 `forbidden`；无 series 限制的 key 仍可访问 data_root 内路径。测试覆盖三个端点：跨 series 路径与 `renders/` 共享路径对 s1-only key 均 403，自家 `projects/s1/...` 允许。
- **P1-2（license 不信任 sidecar＋strict gate 测试）已修**：`execute_lipsync_job` 一律写 `license_status="unverified"`，忽略 adapter metadata/sidecar 的 `license_status`（sidecar 保留 `reported_license_status` 仅供审计）；`audio_asset`/sidecar/result 全部 unverified。新增端到端测试：`POST /audio/lipsync` 产生 episode-linked lipsync asset（即使 fake adapter 自报 `verified`）→ `audio_asset.license_status=unverified` → 建 cut/approve/Q3 review 后 `POST /episodes/ep1/deliver`（`mode=strict` 与 auto）均 409 `delivery_gate_failed`，`audio_license` gate 列出 `license_unverified` 且 asset_id 命中。文档（README 顶部警告、API_AND_MCP、§5.7）写明非商用、asset 强制 unverified、lipsync mp4 不在 delivery gate 管线内不得直接交付。
- **P1-3（孤儿 job 回收）已修**：`recover_orphaned_lipsync_jobs()`（`routes_lipsync.py`）＋`main.py` lifespan：启动时强制把所有残留 `queued`/`started` 标 `failed`（`error="orphaned: ..."`、事件 `lipsync.failed` reason=`orphaned`）；`GET /audio/lipsync/jobs/{id}` 对超过 `TELA_LIPSYNC_CMD_TIMEOUT + TELA_LIPSYNC_ORPHAN_GRACE_SEC`（默认 600+120s）的 job 同样回收。测试：同一 data_root 重启 app 后 queued/started 两行均变 failed＋2 个 orphaned 事件＋GET 回 failed；GET 对 2020 年 started job 即时回收。
- **顺手 P2**：`_audio_from_asset` 读 sidecar 前先 resolve 到 data_root 内并做 series 校验（P2-4）；补 `timed_out=True` → `AdapterTimeout`、`cancelled=True` → `AdapterCancelled` 测试（P2-3）；`TELA_LIPSYNC_ORPHAN_GRACE_SEC` 加入 conftest 环境隔离。其余 P2（run_dir 清理、内存大视频、read scope 隐藏主机路径、listen-qa 同步 Whisper 超时文档）未改，保留为后续。
- 验证：本机 `ruff check` 0 issues、`compileall` OK、完整 `pytest -q` 结果见 §5.6（复跑后计数）；gpu-host 仅重跑 hardening 后脚本（未动部署 app／服务／端口／Ollama）；CI 仍受 GitHub billing 影响未运行（与代码无关）。
