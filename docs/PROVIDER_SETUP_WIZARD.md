# 模型接入助手（API 文件 → 供應商／adapter 草稿 → 測試 → 保存）

把一段新的模型 API 文件貼進「模型與路由 → 接入助手」，由已註冊的 LLM（Strata／Ollama／OpenAI-compatible）解析成 provider/adapter 草稿；沒有可用 LLM 時回傳**可解析的靜態模板**與明確原因。草稿可檢查、填一次性的 API key 做連通測試、保存非機密設定；**API key 永不保存、不寫 log、不出現在回應**。

設計參考 AI-Short-Drama-Studio 的 `setupAgent`（MIT，只借「文件 → endpoint/adapter 草稿、金鑰由使用者自己填」的流程），以 Tela 現有 `ProviderRuntime`、model-routes、React live 頁面結構重寫。

- 後端：`backend/app/providers/setup.py`、`backend/app/providers/setup_schemas.py`、端點在 `backend/app/generation/router.py`
- 前端：`frontend/src/pages/live/LiveModelsRoutesPage.tsx` 新增「接入助手」分頁；型別在 `frontend/src/lib/backendTypes.ts`、client 在 `frontend/src/lib/api.ts`
- 測試：`backend/tests/test_provider_setup.py`（7 tests）、`frontend/e2e/models.spec.ts` 新 tests、`frontend/src/smoke.tsx` MockTelaApi 檢查

## 1. 端點

| Method | Path | Scope | 說明 |
| --- | --- | --- | --- |
| POST | `/api/v1/providers/setup:draft` | models\|admin | 文件 → 草稿 JSON（不落 DB、不呼叫任何生成 API；可能呼叫已註冊 LLM 做抽取） |
| POST | `/api/v1/providers/setup:test` | models\|admin | 用草稿的 `base_url`／`models_path`／auth 欄位做一次 GET；可帶一次性 `api_key`（只在記憶體，不保存、不 echo）；**SSRF 防護**：預設封鎖 loopback／私有網段／link-local／cloud metadata，admin 可明確帶 `allow_private=true` 才允許本機／內網 |
| POST | `/api/v1/providers/setup:save` | models\|admin | 保存非機密 provider 設定到 `provider_setup` 表（optimistic lock `expected_version`）；不接受 `api_key`（`extra=forbid` 回 422） |
| GET | `/api/v1/providers/setup` | read | 列出已保存的接入配置（不含任何 key） |

### 1.1 `POST /providers/setup:draft`

Request（`extra=forbid`）：

```json
{
  "docs": "Base URL: https://api.deepseek.com/v1/chat/completions\nModels: deepseek-chat, deepseek-reasoner\nPOST /chat/completions",
  "kind": "llm",
  "task": "script.generate",
  "provider_id": null,
  "name": null,
  "prefer_llm": true,
  "provider": "strata",
  "model": "qwen3.5:27b"
}
```

- `docs`：1..20000 字；空白回 422。
- `kind`：`llm|vision|image|video|tts|audio|comfyui|custom`；留空由文件內容／模型名自動判斷。
- `provider`／`model`：可指定用哪個已註冊 provider（例如 `"fake"` 只在明確指定時才使用）；省略時自動選（`provider.setup`／`setup.draft` route → `strata` → `ollama` → `openai-compatible` → 其他非 fake provider）。
- 回應（`schema: tela.providers.setup/1`）重點欄位：

```json
{
  "schema": "tela.providers.setup/1",
  "source": "llm | template",
  "kind": "llm",
  "provider_id": "deepseek",
  "name": "api.deepseek.com",
  "base_url": "https://api.deepseek.com/v1",
  "models": ["deepseek-chat", "deepseek-reasoner"],
  "default_model": "deepseek-chat",
  "local": false,
  "adapter": {
    "type": "openai-compatible",
    "path": "/chat/completions",
    "poll_url": null,
    "result_json_path": "choices.0.message.content",
    "models_path": "/models",
    "auth_header": "Authorization",
    "auth_prefix": "Bearer",
    "field_placeholders": {"messages": "messages", "model": "model"},
    "models_fetch": {"method": "GET", "path": "/models", "json_path": "data.0.id"}
  },
  "env": {
    "api_key_env": "TELA_DEEPSEEK_API_KEY",
    "secret_ref": "TELA_DEEPSEEK_API_KEY",
    "env_vars": {"TELA_DEEPSEEK_API_KEY": "<YOUR_API_KEY>", "TELA_ONLINE_PROVIDERS": "[...]"},
    "export_lines": ["export TELA_DEEPSEEK_API_KEY='<YOUR_API_KEY>'", "..."],
    "provider_entry": {"id": "deepseek", "base_url": "...", "models": ["..."], "api_key_env": "TELA_DEEPSEEK_API_KEY"}
  },
  "route": {"task": "script.generate", "target": {"provider": "deepseek", "model": "deepseek-chat"}, "local_only": false},
  "warnings": [],
  "missing": [],
  "user_actions": ["fill_api_key", "test_connection", "save_setup"],
  "llm": {"used": false, "reason": "no_llm_provider", "provider": null, "model": null, "error": null}
}
```

**LLM 路徑**：用既有 `ModelProvider.chat()` 呼叫（`timeout=60s`，system prompt 要求只回 JSON；文件截斷 14000 字）。解析失敗或沒有 provider 時回傳 template，並在 `llm` 與 `warnings` 明確標示原因：

| `llm.reason` | 意義 |
| --- | --- |
| `no_llm_provider` | 沒有已註冊的非 fake provider |
| `prefer_llm_disabled` | 請求 `prefer_llm=false` |
| `requested_provider_not_registered` / `requested_model_not_allowed` | 指定的 provider／model 不存在或不在 allowlist |
| `llm_provider_has_no_models` | provider 沒有模型 |
| `llm_invalid_json` | LLM 回應不是可解析 JSON |
| `llm_call_failed` | provider 呼叫例外（`error` 去敏） |

**靜態模板抽取**：提取 URL（過濾 `example.com` 與佔位主機，偏好 `/v1`）、模型名（`model`/`models`/`模型` 欄位、陣列、行內逗號清單、常見模型名 backtick）、能力類型（chat/images/video/audio/comfyui）、`path`/`poll_url`/`result_json_path`/`models_path`/`auth_header`/`auth_prefix`/`field_placeholders`。幾個預設：

- `llm`/`vision`：`openai-compatible`、`/chat/completions`、`result_json_path=choices.0.message.content`、`models_path=/models`。
- `image`：`openai-images`、`/images/generations`、`result_json_path=data.0.url`（文件有 `data[0].url` 等會正規化成點路徑）。
- `video`：`async-poll`（或 `http-custom`）、`poll_url=/videos/{id}` 或文件中的 `{id}` 路徑、`result_json_path=data.0.url`。
- `tts`：`http-custom`、`/audio/speech`、`field_placeholders={text:input,prompt:input,model:model,voice:voice}`。
- `comfyui`：`comfyui-prompt`、預設 `http://127.0.0.1:8188`、`path=/prompt`、`poll_url=/history/{id}`、`models_path=/object_info`、`field_placeholders={prompt:{{prompt}},image:{{image}},negative:{{negative}}}`、provider_id 預設 `comfyui-local`。
- `X-API-Key`／`api-key` 文件無 `Authorization` 時用 `auth_header=X-API-Key`、`auth_prefix=""`。
- 文件若出現疑似真實 key（`sk-...`、JWT、`Bearer ...`、private key 等），只加 warning「文件內含疑似 API key/token，已忽略」，**不會**把值放進草稿。
- `base_url` 會清掉尾端 `/chat/completions`、`/images/generations`、`/models` 等端點層；不合法 URL 回 `null` 並列在 `missing`。

### 1.2 `POST /providers/setup:test`

```json
{
  "base_url": "https://api.example.com/v1",
  "models_path": "/models",
  "auth_header": "Authorization",
  "auth_prefix": "Bearer",
  "api_key": "sk-one-shot-only",
  "timeout": 10.0,
  "allow_private": false
}
```

回應（`schema: tela.providers.setup.test/1`）：`ok`、`status_code`、`latency_ms`、`url`、`models[]`、`model_count`、`warning`、`error`（`{code,message}`，401/403 → `auth_failed`、逾時 `timeout`、連線失敗 `unreachable`、DNS 失敗 `dns_resolution_failed`、3xx `redirect_blocked`）、`key_persisted: false`、`tested_at`。

- **SSRF 防護（P1-1）**：
  - 只允許 `http`/`https`，`_safe_url` 已拒絕 userinfo／query／fragment；
  - 解析 hostname 取得**所有** IP（`socket.getaddrinfo`；測試可注入 `app.state.provider_setup_resolver`），**逐一**以 `ipaddress` 分類：link-local（`169.254.0.0/16`、`fe80::/10`）、已知 cloud metadata（`169.254.169.254`、`fd00:ec2::254`、`100.100.100.200`）**永遠封鎖**（`ssrf_blocked` 422，details 含 `host/address/reason`）；multicast／unspecified 封鎖；loopback／private／非 global 位址預設封鎖（`loopback_blocked`／`private_network_blocked`／`non_public_address_blocked`），只有帶 `allow_private=true` **且 token 具 admin scope**（否則 403 `forbidden`／`reason=allow_private_requires_admin`）才允許 loopback/private；混合 DNS 記錄（例如一個 public + 一個 private/metadata）整批拒絕（DNS rebinding 防護）。
  - 連線 URL 會**釘選到已驗證的 IP**（`http://<validated-ip>:port/path`），同時保留原 `Host` header 並透過 `extensions={"sni_hostname": host}` 保留 TLS SNI；不跟隨重定向（`follow_redirects=False`，3xx 回 `redirect_blocked`）。
  - 提醒：admin `allow_private=true` 允許內網目標（供 Ollama／ComfyUI 測試），使用時 response `warning` 會標示；metadata/link-local 即使 admin 也拒絕。
- 用 `httpx.Client` 一次 GET（不重試、不 follow redirect、`trust_env=False`）；`base_url` 非 http(s) 或 `models_path` 非相對路徑回 422；不合法 header／prefix／key 有換行回 422。
- 模型列表抽取：`data[].id`、`models[].name`、`list[str]` 等常見形狀，最多 100 個。
- `api_key` 只存在本次請求的 local header；不寫 DB、不寫 log、不出現在 response／error；`app.state.provider_setup_transport` 可注入 `httpx.MockTransport` 供測試（零網路）。
- 明文 HTTP 到非本機位址會在 `warning` 提醒；測試本身是 models/admin scope 的明確操作。

### 1.3 `POST /providers/setup:save`

Request（`extra=forbid`，所以頂層帶 `api_key` 直接 422）：`provider_id`、`name`、`kind`、`base_url`、`models[]`、`default_model`、`adapter{}`、`env{}`、`route{}`、`notes`、`source`、`expected_version`。

- 表 `provider_setup`（由 `ensure_schema()` idempotent 建立）：`id`（provider_id PK）、`name`、`kind`、`base_url`、`models_json`、`default_model`、`adapter_json`、`env_json`、`route_json`、`notes`、`source`、`created_by`、`created_at`、`updated_at`、`version`。
- 新建：`expected_version` 必須是 `None` 或 `0`（否則 409 `stale_version` `current_version=0`），版本 1；更新：必須帶目前 `expected_version`，否則 409 `stale_version` `current_version`，成功版本 +1。
- 保存前遞迴去敏：`api_key`／`token`／`secret`／`password`／`authorization` 等鍵值改成 `[REDACTED]`，字面像 key 的字串也改 `[REDACTED]`（保留 `api_key_env`／`secret_ref`／`auth_header` 這類非秘密欄位）。
- 回應：`{saved:true, setup:{...}, persisted_key:false, env_snippet:{api_key_env, export_lines, env_vars, note}, next_steps:[...]}`。
- 寫入範圍僅草稿設定表；**不會**自動修改 `.env`、不會寫 secrets 目錄、不會在 runtime 註冊 provider。主機設定好 `TELA_<ID>_API_KEY`／`TELA_ONLINE_PROVIDERS` 並重啟後端後，`ProviderRuntime.auto_register` 才會註冊；要 per-task 路由時用既有 `POST /model-routes/{task}`（admin）。

## 2. 前端使用（模型與路由 → 接入助手）

1. 貼上 API 文件文字（不要貼真實 key）→ 選能力類型／task（可留空自動判斷）→「產生草稿」。
2. 檢查草稿面板：`provider_id`／`name`／`base_url`／`models`／`default_model`／`adapter.type`／`path`／`poll_url`／`result_json_path`／`models_path`／`auth_header`／`auth_prefix` 都可編輯；下方可展開唯讀草稿 JSON 看 `warnings`／`llm.reason`。
3. 在 password 欄位填 API key（只存在瀏覽器記憶體與本次請求，重新整理即消失）→「測試連線」；成功可把回傳模型帶入 `models`。
4. 「保存接入配置（不含 key）」→ 顯示版本與 `export_lines`（`<YOUR_API_KEY>` 佔位）與主機下一步；下方列表顯示已保存配置（GET `/providers/setup`）。

e2e：`frontend/e2e/models.spec.ts` 覆蓋此流程並斷言 save request 沒有 `api_key`、頁面不出現一次性 key；另有 SSRF 測試覆蓋 metadata／loopback 被拒與 admin 勾選「允許本機／內網位址」後 loopback 可測。`backend/tests/test_provider_setup.py` 7 tests（含 SSRF 各類位址、混合 DNS、redirect、admin opt-in、DNS 失敗）。

## 3. 限制與後續

- 草稿的 `image`／`video`／`tts` adapter 欄位目前是文件與配置草稿；Tela 真正出圖仍走 `image_api`（ComfyUI）與 generation 引擎，尚未把通用 HTTP adapter 接進生圖／影片 worker。`llm`/`vision` 可直接對應既有 `TELA_ONLINE_PROVIDERS`（OpenAI-compatible）設定。
- 保存的 `provider_setup` 表只用於檢視／版本管理與產生 env 片段；未自動載入 `ProviderRuntime`（需環境變數＋重啟，與既有 provider 部署方式一致）。
- LLM 解析品質取決於所用 provider；沒有 provider 時 fallback 是規則式抽取（不呼叫網路），不保證涵蓋所有文件格式；`missing`／`warnings` 會標出缺口。
- 文件中的 `workflow_template`（ComfyUI API JSON）目前只預留 `adapter.workflow_template` 欄位，未自動分析節點輸入映射（Tela 生圖 preset 仍由 `config/image-presets` 管理）。
