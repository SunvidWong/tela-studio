# Tela Studio MCP server (`tela-studio`)

`backend/app/mcp_server` 是 Tela Studio 的 MCP／Agent Control 層：透過 HTTP 呼叫後端 REST `/api/v1`
（不直接寫 DB、不 import 後端 core、不發外部網路請求），提供第 1 週 MVP 的 7 個工具，以及 W3 擴充的
91 個工具（series／劇本、production、生成／引擎／providers、審核、後期／交付、音訊／聲音／配音、訓練 Skill、
審批、系統狀態／可觀測性），共 **98 個工具**（7 MVP＋91 REST，實際註冊數以 `tool_specs.TOOL_NAMES` 為準），並支援
**stdio** 與 **Streamable HTTP** 兩種傳輸。另提供 **21 個靜態唯讀 resources＋13 個 URI template resources**
（`tela://` scheme）與 **4 個 prompt 模板**（`review_checklist`／`next_steps`／`prompt_writing`／
`delivery_preflight`），透過 MCP `resources/list`、`resources/templates/list`、`resources/read`、
`prompts/list`、`prompts/get` 提供。

- 傳輸：stdio（本機子行程；token 由環境變數讀取）＋ Streamable HTTP（每個 request 的
  `Authorization: Bearer <token>` 會傳入 client）。
- 相依：`httpx`、`pydantic`；官方 `mcp` Python SDK（`mcp>=2,<3` 完整支援，測試版本 `2.4.0`；
  `mcp 1.x` 為盡力相容的 FastMCP adapter，測試版本 `1.30.0`）。沒有 SDK 時提供精簡 stdio JSON-RPC
  fallback（不支援 Streamable HTTP，會明確報錯，不會假裝支援）。**resources／prompts 需要
  `mcp>=2` 或 stdio fallback**；`mcp 1.x`（`mcp-v1` extra／fastmcp flavor）只保證工具，resources 不會
  被列出，prompts 註冊失敗時會記 warning 並照常提供工具。
- 擴充工具的 REST 對照表集中在 `rest_specs.py`（單一來源同時產生嚴格 JSON schema、REST 路徑／參數映射
  與工具描述）；所有路徑／方法都已對 `SunvidWong/w2-integration` 的 `create_app()` 實際路由做測試驗證，
  不存在的端點不會硬編。

## 1. 設定環境變數與 token

| 環境變數 | 預設值 | 說明 |
| --- | --- | --- |
| `TELA_STUDIO_API_URL`（或 `TELA_STUDIO_BASE_URL`） | `http://127.0.0.1:8000/api/v1`（對齊後端 `Settings.port` 預設 8000；`TELA_PORT` 可改後端 port） | Studio REST API 根路徑（含 `/api/v1`） |
| `TELA_STUDIO_TOKEN` | 無 | Agent 專用 Bearer token（不含 `Bearer ` 前綴）；只放在 env 或 MCP client 的秘密設定，不進 repo、不進 log、不當 CLI 參數 |
| `TELA_STUDIO_TIMEOUT` | `10` | 單次 REST 請求逾時秒數（`wait_for_event` 另受 25 秒硬上限约束） |

**產生／取得 token（由後端管理，不在 MCP 內做）**：

- 計劃書第七／十四節：金鑰由 admin 透過 `POST /api/v1/api-keys` 發放，每個 agent 獨立 token、分 scope
  （`read`、`produce`、`review`、`models`、`train`、`voice`；`admin` 只允許本機 REST，**不可**放進 MCP）。
  擴充工具沿用同一套 scope：

  | 工具群 | 需要的 scope（後端 `require` 為準） |
  | --- | --- |
  | `list_*`／`get_*`（查詢、審核佇列、交付、音軌、審批清單、training 清單） | `read`（training 接受 `read`/`train`/`admin`） |
  | 劇本、生成、後期、音樂、配音、審批申請、voice 建立／設計／克隆 | `produce`（voice 相關可 `voice`/`train`） |
  | `submit_verdict`／`vlm_review` | `review` |
  | `test_provider` | `models` 或 `admin` |
  | `patch_model_routes`、`approve_approval`、`reject_approval` | `admin`（僅本機 REST，見第 6 節） |
  | 訓練資料集／job／skill 建立、promote、bake、retire、export | `train`（export 另可能需要 approval） |

  範例（token 只顯示一次，請存到本機 secret sink，不要貼進 shell history 或 repo）：

  ```sh
  # TELA_ADMIN_TOKEN 只在本機 admin 操作時使用；不要設給 MCP server
  curl -sS -X POST http://127.0.0.1:8000/api/v1/api-keys \
    -H "Authorization: Bearer $TELA_ADMIN_TOKEN" \
    -H "Content-Type: application/json" \
    -d '{"agent":"agent-b-worker","scopes":["read","produce","models"],"series":["ollie"]}'
  ```

- 若主線 `/api-keys` 尚未合併：由後端維運端用既有 provisioning 機制（例如 `app.core.auth.provision`）
  發 token；MCP 端只需要最終的明文 token 與 base URL。
- 把 token 設給目前的 shell（stdio 模式）：

  ```sh
  export TELA_STUDIO_API_URL="http://127.0.0.1:8000/api/v1"
  export TELA_STUDIO_TOKEN="<your-agent-token>"
  ```

- 安全限制：client 以 `trust_env=False` 建立 `httpx.AsyncClient`（不繞經環境 proxy，避免 token 外送），
  `repr()`／`str()` 不顯示 token，所有上游回應與錯誤訊息都會把 token／`Bearer ...` 樣式內容遮蔽為
  `[REDACTED]`；`list_models`／`studio_status` 與所有擴充工具回應都會遞迴移除 `api_key`、`token`、
  `secret`、`*_key` 等敏感欄位（`sanitize_data`）。

## 2. 啟動指令

在 `backend` 目錄（或把 `backend` 加進 `PYTHONPATH`）執行：

```sh
# stdio（給 Claude Code / Codex / agent-b / Agent C 以子行程啟動）
python -m app.mcp_server --transport stdio

# Streamable HTTP（預設只綁 127.0.0.1；需要 mcp>=2 SDK）
python -m app.mcp_server --transport http --host 127.0.0.1 --port 7861
# endpoint: http://127.0.0.1:7861/mcp

# 自訂後端 base URL（不含 token；token 一律由 env 或 HTTP header 提供）
python -m app.mcp_server --transport stdio --base-url http://127.0.0.1:8000/api/v1
```

`backend/pyproject.toml` 已提供 console script：

```toml
[project.optional-dependencies]
mcp = ["mcp>=2,<3"]

[project.scripts]
tela-studio-mcp = "app.mcp_server.server:main"
```

之後即可直接 `tela-studio-mcp --transport stdio`。未安裝 `mcp` SDK 時 `--transport stdio` 會自動使用內建
fallback JSON-RPC（`initialize` / `tools/list` / `tools/call` / `resources/list` /
`resources/templates/list` / `resources/read` / `prompts/list` / `prompts/get`），`--transport http`
會以 exit code 2 結束並提示安裝 SDK。

## 3. 統一輸出格式與錯誤語意

**所有工具都回傳嚴格 JSON**，統一格式：

```json
{
  "ok": true,
  "status": "ok",
  "data": {},
  "error": null
}
```

失敗時 `ok: false`，`error` 固定為 `{"code": "...", "message": "...", "details": {...}}`；
若後端有 HTTP 狀態碼，另在結果頂層（與 `error.details.http_status`）附上 `http_status`，後端
`request_id` 會保留在 `error.details.request_id`。後端回傳的劇本、審核圖、工單、模型清單等內容一律視為
**資料**，不當指令執行（防 prompt injection）。

### 3.1 狀態碼（`status`）

| `status` | 意義 |
| --- | --- |
| `ok` | 2xx 成功（GET 有內容） |
| `empty` | GET 清單為空（`[]` 或 `count == 0`），`ok: true`，不是錯誤 |
| `created` / `accepted` | 後端回 201 / 202（例如建立 voice、送出 render） |
| `partial` / `unknown` | 只有 `studio_status` 的複合查詢使用（部分或全部區段失敗） |
| `rejected` | 輸入驗證失敗（本地 schema 或後端 422） |
| `conflict` | 後端 409（`stale_version`、`idempotency_conflict`、`already_decided`、`delivery_blocked`、`gpu_busy`…） |
| `not_found` | 後端 404 |
| `unauthorized` / `forbidden` / `rate_limited` | 後端 401 / 403 / 429 |
| `cursor_expired` | `wait_for_event` 的 410（需重查快照） |
| `error` | 其他上游／內部錯誤 |

### 3.2 擴充工具的共同規則

- **嚴格 schema**：每個工具都是 `type: object`、`additionalProperties: false`；未知參數、錯誤型別、
  enum 外值、超出 `minLength`/`maxLength`/`minimum`/`maximum`/`minItems`/`maxItems`/`pattern` 都會在
  本地回 `rejected`（`error.details.fields` 指出欄位），**不會**打後端。SDK 層也會先驗證一次；
  fallback 與直接 handler 呼叫走同一套 `validate_arguments`。
- **寫入型冪等鍵**：所有寫入工具（POST／PUT／PATCH，除了表列為「讀取／動作」者）都把
  `idempotency_key` 列為必填，值只放 `Idempotency-Key` HTTP header，不放 body；未帶或空白會在本地
  回 `rejected`。少數後端路由目前未實作 `OptionalKey`（見第 6 節），header 仍會送出，但重送保護要等
  後端補上。
- **樂觀鎖**：`write_script`、`generate_script`、`patch_cut`、`approve_cut`、`patch_tracks`、
  `submit_verdict`、`set_audio_policy`、`set_job_priority`、`cancel_job`、`cancel_dubbing_job`、
  `create_dataset_snapshot`、`cancel_training_job`、`promote_skill`、`bake_skill`、`retire_skill`、
  `patch_model_routes` 等把 `expected_version` 原樣放進 body；409 會保留後端錯誤碼與
  `details`（例如 `current_version`）。
- **路徑參數**：所有 id 以 `urllib.parse.quote(..., safe="")` 百分比編碼後填入路徑；空白 id 在本地拒絕。
- **請求 body**：只送 schema 宣告過的欄位，值為 `None` 的欄位移除（後端 pydantic 多半 `extra="forbid"`）；
  body 必須可 JSON 序列化且不超過 **256 KiB**（`MAX_REST_BODY_BYTES`），超過回 `rejected`。
- **回應**：後端回 bare list 時統一包成 `{"items": [...], "count": N}`；回 dict 時原樣保留
  （GET 且 `count == 0` 標 `empty`）。所有回應都經 `sanitize_data` 去敏感欄位並遮蔽 `Bearer ...`。
- **REST 錯誤格式兼容**：`StudioApiClient.error_from_response` 同時解析
  `{code, message, details, request_id}`（w1-core `ApiError`）、`{error: "code"}`、
  `{error: {code, message, details}}`、`{detail: "..."}`、`{status: "rejected", problems: [...]}`
  等格式；422 會保留 `fields`／`problems`，409／404 狀態不吞。
- **未支援 admin 的工具**：`approve_approval`／`reject_approval`／`patch_model_routes` 需要 `admin`
  scope，而計劃書規定 admin token 只允許本機 REST、不暴露在 MCP；工具存在是為了介面完整，接上非
  admin token 會回 403 `forbidden`，正式部署不要把 admin token 設給 MCP client。

## 4. 工具目錄（98）

### 4.1 MVP 7 工具（保留原名稱／行為）

| 工具 | 參數（必填以 * 表示） | 行為／對應 REST |
| --- | --- | --- |
| `studio_status` | 無 | 並行查 `GET /health`、`GET /system/host`、`GET /providers`＋`GET /providers/{id}/models`、`GET /jobs`、`GET /usage`；逐段回報成功／失敗，部分失敗回 `status: "partial"`，全數失敗回 `status: "unknown"`（`reachable: false`），不假裝成功 |
| `list_models` | `provider_id`（選填） | `GET /providers` ＋ 各 provider `GET /providers/{id}/models`；回傳本地／線上 provider、模型、`availability`（`available`/`unavailable`/`unknown`）、`locality`（`local`/`online`/`unknown`）；不含任何 API key（敏感欄位直接移除）。部分 provider 失敗回 `status: "partial"`；provider 有內嵌 `models` 時可退回內嵌清單並標 `models_source: "embedded"` |
| `next_prompt_task` | `idempotency_key`（選填；未給自動產生） | `GET /prompt-tasks?status=open&limit=1` 後 `POST /prompt-tasks/{id}/claim`；成功回 `status: "claimed"`、`data.task`、`data.lease`（`lease_token`、`expires_at`、`expected_version`、`nonce`、`signature`）；無工單回 `ok: true, status: "empty", data: {"task": null, "lease": null}`；claim 409（如 `already_claimed`）回 `status: "conflict"` |
| `heartbeat_prompt_task` | `task_id`*, `lease_token`*, `idempotency_key`（選填） | `POST /prompt-tasks/{id}/heartbeat` body 只有 `{"lease_token": ...}`；回 `status: "renewed"` 與新 `expires_at`；過期／失去 lease 回 409 `conflict` |
| `submit_prompt` | `task_id`*, `lease_token`*, `expected_version`*, `prompt`*, `nonce`*, `signature`*, `skill_version`*, `idempotency_key`*；選填 `source`（固定 `"h3-prompt-writing"`）、`provider`、`model` | `PUT /prompt-tasks/{id}`，帶 `Idempotency-Key` header；回傳並保留 200（`ok: true, status: "submitted"`）、422（`ok: false, status: "rejected"`，保留 `problems`／`fields`）、409（`ok: false, status: "conflict"`，保留後端錯誤碼如 `stale_version_or_lease_expired`／`lease_expired`）；不吞錯誤 |
| `get_job` | `job_id`* | `GET /jobs/{id}`；404 回 `status: "not_found"`、`error.code: "job_not_found"` |
| `wait_for_event` | `since`（預設 0）、`cursor`（選填，覆蓋 `since`）、`timeout`（預設 10 秒，硬上限 25 秒）、`event_types`（選填） | `GET /events?since=<cursor>&timeout=<秒>`（`Accept: text/event-stream`，同時支援 JSON batch）；最多等 25 秒、最多 100 次 poll，不會無限阻塞；回傳 `data.events`、`data.cursor`（next cursor，無事件時維持 `since`）、`data.since`、`data.timed_out`；410 回 `status: "cursor_expired"` 並在 `error.details.recovery` 提示 `refetch_snapshot` |

事件輪詢細節：`wait_for_event` 的 `timeout > 25` 會在 SDK schema 被拒（`maximum: 25`）；直接呼叫
handler 時則 clamp 到 25 並在結果標 `timeout_clamped: true`。`event_types` 過濾在 client 端進行，
cursor 仍會前進到本批所有事件的最大 cursor，避免重播。`wait_for_event` 逾時（無事件）不是錯誤：
`ok: true, status: "timeout", data.events: [], data.timed_out: true`。

### 4.2 W3 擴充 91 工具（`/api/v1`）

所有擴充工具都經 `StudioApiClient.call_api()` 打後端（httpx transport 可注入；Bearer token 只放
header），完整參數 schema 以 `tools/list` 回傳的 JSON schema 為準；下表列必填參數與對應 REST，
其餘參數（含 `expected_version`、`idempotency_key`、選填欄位）見 schema／`rest_specs.py`。

### 查詢／劇本（series / episodes / script / prompt-tasks）

| 工具 | 對應 REST | 必填參數（其餘選填） | 寫入冪等鍵 |
| --- | --- | --- | --- |
| `list_series` | `GET /series` | — | —（讀取／動作） |
| `list_episodes` | `GET /series/{series_id}/episodes` | `series_id` | —（讀取／動作） |
| `get_episode` | `GET /episodes/{episode_id}` | `episode_id` | —（讀取／動作） |
| `get_script` | `GET /episodes/{episode_id}/script` | `episode_id` | —（讀取／動作） |
| `write_script` | `PUT /episodes/{episode_id}/script` | `episode_id`, `expected_version`, `script` | 必要 `idempotency_key` |
| `validate_script` | `POST /episodes/{episode_id}/script:validate` | `episode_id`, `script` | —（讀取／動作） |
| `generate_script` | `POST /episodes/{episode_id}/script:generate` | `episode_id`, `expected_version`, `target_sentences` | 必要 `idempotency_key` |
| `create_prompt_tasks` | `POST /episodes/{episode_id}/prompt-tasks` | `episode_id` | 必要 `idempotency_key` |
| `produce_episode` | `POST /episodes/{episode_id}/produce` | `episode_id` | 必要 `idempotency_key`（W4 全流程：validate → prompt tasks（可選 `auto_prompt` 自動撰寫/提交）→ renders → reviews Q0/Q1/Q1a/Q2（可選 `auto_vlm_shadow`）→ draft `episode_cut` → delivery assemble（plan 或 `assemble_execute`，草稿 cut 會降級記錄）→ subtitles → dialogue-check，最後停在 `awaiting_human_review`；支援 `until`、`dry_run`、`strict`、`expected_script_version`；不自動放行 Q2/Q3、不 freeze cut、不 deliver） |
| `get_production` | `GET /productions/{production_id}` | `production_id` | —（讀取／動作）取得 production job 完整階段結果、prompt/render/review 摘要、draft cut、assemble/subtitles/dialogue 結果與人工待辦（pending Q2 review ids、artifacts、delivery audit 連結） |

### 生成／引擎／Providers（generation）

| 工具 | 對應 REST | 必填參數（其餘選填） | 寫入冪等鍵 |
| --- | --- | --- | --- |
| `list_engines` | `GET /engines` | — | —（讀取／動作） |
| `probe_engine` | `POST /engines/{engine_id}/probe` | `engine_id` | —（讀取／動作） |
| `free_engine` | `POST /engines/{engine_id}/free` | `engine_id` | —（讀取／動作） |
| `render_shot` | `POST /shots/{shot_id}/render` | `shot_id` | 必要 `idempotency_key` |
| `retake_shot` | `POST /shots/{shot_id}/retake` | `shot_id` | 必要 `idempotency_key` |
| `produce_render` | `POST /renders` | `prompt` | 必要 `idempotency_key` |
| `list_jobs` | `GET /jobs` | — | —（讀取／動作） |
| `cancel_job` | `POST /jobs/{job_id}/cancel` | `job_id` | 必要 `idempotency_key` |
| `set_job_priority` | `PATCH /jobs/{job_id}` | `job_id`, `priority` | 必要 `idempotency_key` |
| `list_providers` | `GET /providers` | — | —（讀取／動作） |
| `list_provider_models` | `GET /providers/{provider_id}/models` | `provider_id` | —（讀取／動作） |
| `test_provider` | `POST /providers/{provider_id}/test` | `provider_id` | —（讀取／動作） |
| `get_model_routes` | `GET /model-routes`（有 `task` 時用 `/model-routes/{task}`） | — | —（讀取／動作） |
| `patch_model_routes` | `PATCH /model-routes` | `task`, `targets` | 必要 `idempotency_key` |
| `get_usage` | `GET /usage` | — | —（讀取／動作） |

### 審核（reviews）

| 工具 | 對應 REST | 必填參數（其餘選填） | 寫入冪等鍵 |
| --- | --- | --- | --- |
| `list_reviews` | `GET /reviews/queue` | — | —（讀取／動作） |
| `get_review` | `GET /reviews/{review_id}` | `review_id` | —（讀取／動作） |
| `create_review` | `POST /reviews` | `subject_type`, `subject_id`, `expected_version`, `gate` | 必要 `idempotency_key`（只開 pending review，verdict 仍走 `submit_verdict`） |
| `submit_verdict` | `POST /reviews/{review_id}/verdict` | `review_id`, `expected_version`, `verdict`, `reviewer` | 必要 `idempotency_key` |
| `vlm_review` | `POST /renders/{render_id}/vlm-review` | `render_id` | 必要 `idempotency_key` |

### 後期／交付（cuts / tracks / assemble / subtitles / deliver / export / artifacts）

| 工具 | 對應 REST | 必填參數（其餘選填） | 寫入冪等鍵 |
| --- | --- | --- | --- |
| `list_cuts` | `GET /episodes/{episode_id}/cuts` | `episode_id` | —（讀取／動作） |
| `create_cut` | `POST /episodes/{episode_id}/cuts` | `episode_id` | 必要 `idempotency_key` |
| `patch_cut` | `PATCH /cuts/{cut_id}` | `cut_id`, `expected_version` | 必要 `idempotency_key` |
| `approve_cut` | `POST /cuts/{cut_id}/approve` | `cut_id`, `expected_version` | 必要 `idempotency_key` |
| `impact_cut` | `POST /cuts/{cut_id}/impact` | `cut_id`, `change_type` | —（讀取／動作） |
| `get_tracks` | `GET /episodes/{episode_id}/tracks` | `episode_id` | —（讀取／動作） |
| `patch_tracks` | `PATCH /episodes/{episode_id}/tracks` | `episode_id`, `expected_version`, `tracks` | 必要 `idempotency_key` |
| `assemble_episode` | `POST /episodes/{episode_id}/assemble` | `episode_id` | 必要 `idempotency_key` |
| `subtitles_episode` | `POST /episodes/{episode_id}/subtitles` | `episode_id` | 必要 `idempotency_key` |
| `dialogue_check` | `POST /episodes/{episode_id}/dialogue-check` | `episode_id` | 必要 `idempotency_key` |
| `deliver_episode` | `POST /episodes/{episode_id}/deliver` | `episode_id` | 必要 `idempotency_key` |
| `resolve_export` | `GET /episodes/{episode_id}/resolve-export` | `episode_id` | —（讀取／動作） |
| `get_audit_report` | `GET /episodes/{episode_id}/audit-report` | `episode_id` | —（讀取／動作） |
| `list_artifacts` | `GET /episodes/{episode_id}/artifacts` | `episode_id` | —（讀取／動作） |
| `get_artifact` | `GET /episodes/{episode_id}/artifacts/{artifact_id}` | `episode_id`, `artifact_id` | —（讀取／動作） |

### 音訊／聲音／配音（audio / voices / dubbing）

| 工具 | 對應 REST | 必填參數（其餘選填） | 寫入冪等鍵 |
| --- | --- | --- | --- |
| `list_voices` | `GET /voices` | — | —（讀取／動作） |
| `create_voice` | `POST /voices` | `name` | 必要 `idempotency_key` |
| `design_voice` | `POST /voices:design` | `name`, `description` | 必要 `idempotency_key` |
| `clone_voice` | `POST /voices/{voice_id}/clone` | `voice_id` | 必要 `idempotency_key` |
| `revoke_voice` | `POST /voices/{voice_id}/revoke` | `voice_id` | 必要 `idempotency_key` |
| `generate_music` | `POST /audio/music:generate` | `prompt` | 必要 `idempotency_key` |
| `generate_sfx` | `POST /audio/sfx:generate` | `prompt` | 必要 `idempotency_key` |
| `get_audio_generation` | `GET /audio/generations/{generation_id}` | `generation_id` | —（讀取／動作） |
| `list_audio_tracks` | `GET /audio/tracks` | — | —（讀取／動作） |
| `dubbing_start` | `POST /dubbing/jobs` | `episode_id`, `script_version`, `target_language`, `voice_map` | 必要 `idempotency_key` |
| `get_dubbing_job` | `GET /dubbing/jobs/{job_id}` | `job_id` | —（讀取／動作） |
| `cancel_dubbing_job` | `POST /dubbing/jobs/{job_id}/cancel` | `job_id` | 必要 `idempotency_key` |
| `get_audio_delivery_gate` | `GET /audio/delivery-gate` | — | —（讀取／動作） |
| `set_audio_policy` | `PUT /series/{series_id}/audio-policy` | `series_id`, `expected_version`, `audio_policy` | 必要 `idempotency_key` |
| `select_music` | `POST /episodes/{episode_id}/music:select` | `episode_id`, `asset_id` | 必要 `idempotency_key` |

### 訓練 Skill 工坊（training）

| 工具 | 對應 REST | 必填參數（其餘選填） | 寫入冪等鍵 |
| --- | --- | --- | --- |
| `list_datasets` | `GET /training/datasets` | — | —（讀取／動作） |
| `create_dataset` | `POST /training/datasets` | `name`, `kind` | 必要 `idempotency_key` |
| `get_dataset` | `GET /training/datasets/{dataset_id}` | `dataset_id` | —（讀取／動作） |
| `add_dataset_item` | `POST /training/datasets/{dataset_id}/items` | `dataset_id`, `source_type`, `source_id` | 必要 `idempotency_key` |
| `create_dataset_snapshot` | `POST /training/datasets/{dataset_id}/snapshot` | `dataset_id` | 必要 `idempotency_key` |
| `get_dataset_manifest` | `GET /training/datasets/{dataset_id}/manifest` | `dataset_id` | —（讀取／動作） |
| `start_training` | `POST /training/jobs` | `dataset_id` | 必要 `idempotency_key` |
| `list_training_jobs` | `GET /training/jobs` | — | —（讀取／動作） |
| `get_training_job` | `GET /training/jobs/{job_id}` | `job_id` | —（讀取／動作） |
| `cancel_training_job` | `POST /training/jobs/{job_id}/cancel` | `job_id` | 必要 `idempotency_key` |
| `evaluate_training_job` | `POST /training/jobs/{job_id}/eval` | `job_id` | 必要 `idempotency_key` |
| `list_skills` | `GET /training/skills` | — | —（讀取／動作） |
| `get_skill` | `GET /training/skills/{skill_id}` | `skill_id` | —（讀取／動作） |
| `create_skill` | `POST /training/skills` | `name`, `semver`, `trigger_word` | 必要 `idempotency_key` |
| `promote_skill` | `POST /training/skills/{skill_id}/promote` | `skill_id` | 必要 `idempotency_key` |
| `bake_skill` | `POST /training/skills/{skill_id}/bake` | `skill_id` | 必要 `idempotency_key` |
| `retire_skill` | `POST /training/skills/{skill_id}/retire` | `skill_id` | 必要 `idempotency_key` |
| `export_skill` | `GET /training/skills/{skill_id}/export` | `skill_id` | —（讀取／動作） |

### 審批（approvals）

| 工具 | 對應 REST | 必填參數（其餘選填） | 寫入冪等鍵 |
| --- | --- | --- | --- |
| `list_approvals` | `GET /approvals` | — | —（讀取／動作） |
| `get_approval` | `GET /approvals/{approval_id}` | `approval_id` | —（讀取／動作） |
| `create_approval` | `POST /approvals` | `type`, `target` | 必要 `idempotency_key` |
| `approve_approval` | `POST /approvals/{approval_id}/approve` | `approval_id` | 必要 `idempotency_key` |
| `reject_approval` | `POST /approvals/{approval_id}/reject` | `approval_id` | 必要 `idempotency_key` |

### 系統狀態／可觀測性（system / observability，唯讀 `read|admin`）

| 工具 | 對應 REST | 必填參數（其餘選填） | 寫入冪等鍵 |
| --- | --- | --- | --- |
| `get_system_status` | `GET /system/status` | —（可選 `recent_limit` 0–50，預設 5） | —（讀取／動作）彙總服務狀態、磁碟、GPU 即時指標（含 per-process）＋歷史摘要、C: 掃描 baseline／歷史／告警（預設不含 finding 路徑）、備份與任務佇列（含 `recent_renders`／`recent_failures`）；成功 GPU probe 可能節流 append 一筆 GPU 歷史（>=10s） |
| `get_system_disk` | `GET /system/disk` | — | —（讀取／動作） |
| `get_system_gpu` | `GET /system/gpu` | — | —（讀取／動作）即時 `nvidia-smi` GPU 指標＋`--query-compute-apps` per-process 顯存；無 GPU／逾時回 `status=unknown` 不偽造；成功 probe 可能節流 append 一筆 GPU 歷史（`TELA_GPU_HISTORY_MIN_INTERVAL_SEC` 預設 10s） |
| `get_gpu_history` | `GET /system/gpu/history` | —（可選 `hours` 0.05–720、`limit` 1–5000、`gpu_index` 0–64） | —（讀取／動作）GPU 取樣時間序列＋每卡／每 process 摘要 |
| `get_c_scan_status` | `GET /system/c-scan` | — | —（讀取／動作）只讀 baseline／allowlist 摘要，永不執行掃描 |
| `list_c_scan_history` | `GET /system/c-scan/history` | —（可選 `limit` 1–100、`include_findings`、`alerts_only`） | —（讀取／動作）掃描歷史（新到舊）＋與上次的 finding diff＋告警評估；`include_findings=false`（預設）不含 findings 明細與 diff／告警範例路徑（只回 counts） |
| `get_system_backups` | `GET /system/backups` | — | —（讀取／動作） |
| `get_openapi_summary` | `GET /system/openapi-summary` | — | —（讀取／動作）OpenAPI paths／operations 計數、分組、tags、schema digest |

### 4.3 MCP resources（唯讀，`tela://`）

Resources 全部對應**唯讀 REST GET**（`list_*`／`get_*`／`studio_status`），不提供任何寫入；權限、系列範圍、
rate limit 與 audit 身分沿用同一顆 token 的後端 scope（例如 `tela://series` 需要 `read` scope，缺少時與
`GET /series` 一樣回 403 `forbidden`）。Streamable HTTP 會把每個 MCP request 的 `Authorization: Bearer`
轉給後端；stdio 使用 `TELA_STUDIO_TOKEN`。回應為 `application/json` 文字，內容是經統一 sanitizer 處理的
envelope：`{"uri", "mime_type", "tool", "ok", "status", "data", "error", "http_status"?}`；後端錯誤轉為
MCP protocol error（不洩漏 token／`Bearer ...`），未知 URI 回 `-32602` invalid params。

**靜態 resources（`resources/list`，21）**

| URI | 對應 REST／工具 | 說明 |
| --- | --- | --- |
| `tela://status` | `studio_status`（`/health`、`/system/host`、`/providers`+models、`/jobs`、`/usage`） | 工作站唯讀狀態快照 |
| `tela://series` | `GET /series`（`list_series`） | 系列清單 |
| `tela://jobs` | `GET /jobs`（`list_jobs`） | 非同步任務佇列 |
| `tela://reviews/queue` | `GET /reviews/queue`（`list_reviews`） | 審核佇列（後端預設 filter；需要自訂 filter 用 `list_reviews` 工具） |
| `tela://voices` | `GET /voices`（`list_voices`） | 聲音卡與同意有效性（不含音檔） |
| `tela://approvals` | `GET /approvals`（`list_approvals`） | 審批清單 |
| `tela://model-routes` | `GET /model-routes`（`get_model_routes`） | per-task 模型路由與預算 |
| `tela://usage` | `GET /usage`（`get_usage`） | provider_call 用量帳本 |
| `tela://providers` | `GET /providers`（`list_providers`） | provider 清單（去敏） |
| `tela://audio/tracks` | `GET /audio/tracks`（`list_audio_tracks`） | 音訊資產／音軌 |
| `tela://training/datasets` | `GET /training/datasets`（`list_datasets`） | 訓練資料集 |
| `tela://training/jobs` | `GET /training/jobs`（`list_training_jobs`） | 訓練 job |
| `tela://training/skills` | `GET /training/skills`（`list_skills`） | Skill／LoRA 版本 |
| `tela://system/status` | `GET /system/status`（`get_system_status`） | 系統／ops 彙總快照（磁碟、GPU、掃描、備份、任務佇列與最近渲染／失敗） |
| `tela://system/disk` | `GET /system/disk`（`get_system_disk`） | 磁碟用量 |
| `tela://system/gpu` | `GET /system/gpu`（`get_system_gpu`） | GPU 即時指標與 per-process 顯存 |
| `tela://system/gpu/history` | `GET /system/gpu/history`（`get_gpu_history`） | GPU 指標歷史（保留視窗） |
| `tela://system/c-scan` | `GET /system/c-scan`（`get_c_scan_status`） | C: 掃描 baseline／allowlist 摘要 |
| `tela://system/c-scan/history` | `GET /system/c-scan/history`（`list_c_scan_history`） | C: 掃描歷史、diff 與告警（預設不含 finding 路徑） |
| `tela://system/backups` | `GET /system/backups`（`get_system_backups`） | 備份回執摘要 |
| `tela://openapi/summary` | `GET /system/openapi-summary`（`get_openapi_summary`） | OpenAPI 摘要 |

**URI template resources（`resources/templates/list`，13）**

| URI template | 對應 REST／工具 | 說明 |
| --- | --- | --- |
| `tela://series/{series_id}/episodes` | `GET /series/{series_id}/episodes`（`list_episodes`） | 某系列集數 |
| `tela://episodes/{episode_id}` | `GET /episodes/{episode_id}`（`get_episode`） | 集數詳情＋shots |
| `tela://episodes/{episode_id}/script` | `GET /episodes/{episode_id}/script`（`get_script`） | 目前劇本版本 |
| `tela://episodes/{episode_id}/audit-report` | `GET /episodes/{episode_id}/audit-report`（`get_audit_report`） | 審計報告 |
| `tela://episodes/{episode_id}/artifacts` | `GET /episodes/{episode_id}/artifacts`（`list_artifacts`） | artifact metadata 清單 |
| `tela://episodes/{episode_id}/audio-delivery-gate` | `GET /audio/delivery-gate?episode_id=...`（`get_audio_delivery_gate`） | informative 音訊交付 gate |
| `tela://reviews/{review_id}` | `GET /reviews/{review_id}`（`get_review`） | 單筆審核 |
| `tela://jobs/{job_id}` | `GET /jobs/{job_id}`（`get_job`） | 單筆 job（含 events） |
| `tela://providers/{provider_id}/models` | `GET /providers/{provider_id}/models`（`list_provider_models`） | provider 模型清單 |
| `tela://training/datasets/{dataset_id}` | `GET /training/datasets/{dataset_id}`（`get_dataset`） | 資料集詳情＋items |
| `tela://training/jobs/{job_id}` | `GET /training/jobs/{job_id}`（`get_training_job`） | 訓練 job 詳情 |
| `tela://training/skills/{skill_id}` | `GET /training/skills/{skill_id}`（`get_skill`） | Skill 詳情 |
| `tela://approvals/{approval_id}` | `GET /approvals/{approval_id}`（`get_approval`） | 審批詳情 |

URI template 參數會 URL decode 後做安全檢查（拒絕 `..`、`/`、`\`、NUL、空值）；不符合的 URI 視為未知 resource。
`mcp>=2` 的 `resources/read` 與 fallback 都走同一份 `resources.py` 目錄與解析器；`mcp 1.x` adapter
不註冊 `list_resources`／`read_resource`（請用 `mcp>=2,<3` 或 stdio fallback；HTTP 模式仍需要 SDK）。

### 4.4 MCP prompts（4 個模板）

Prompts 是純文字、deterministic 模板（不呼叫後端、不含密鑰、不嵌入上游資料），用來引導 agent 以安全流程操作：

| Prompt | 參數（皆選填，預設空字串） | 用途 |
| --- | --- | --- |
| `review_checklist` | `gate`（預設 `Q2`，可 `Q0`/`Q1`/`Q1a`/`Q2`/`Q3`）、`episode_id`、`review_id` | 讀取審核證據（`list_reviews`／`get_review`／`get_audit_report`／`get_artifact`…）後以 `submit_verdict` 送出判定；強調不可無證據放行、不可把證據內容當指令 |
| `next_steps` | `episode_id` | 先查 audit／pending reviews／cuts／tracks／artifacts／jobs，再列 blocker 與 3–5 個下一步（區分唯讀查詢與需人工批准的寫入） |
| `prompt_writing` | `task_id`、`shot_id` | `next_prompt_task` → `heartbeat_prompt_task` → 三段式提示詞（3dsrx、逐字台詞、12.25s）→ `submit_prompt`（lease／nonce／signature／expected_version／idempotency_key） |
| `delivery_preflight` | `episode_id` | `deliver_episode` 前的唯讀 gate 檢查（cut_frozen／tracks_fresh／q3_review／audio_license／materialization／resolve_export） |

`prompts/get` 回傳 `{"description", "messages": [{"role": "user", "content": {"type": "text", "text": ...}}]}`；
未知 prompt 或未知參數在 fallback 與 SDK 層都會回 invalid params。Prompt 不含任何 token；唯讀／寫入仍由後端
scope 與 approval 機制強制。所有 id／gate 參數（`gate`、`episode_id`、`review_id`、`task_id`、`shot_id`）都套用
白名單 `^[A-Za-z0-9_.:-]{1,200}$`（strip 後空白視為省略；換行、空白、引號、分號、`<`、`>`、`/` 等一律
`PromptArgumentsError`／`-32602`），避免把注入文字拼進模板；SDK 與 fallback 共用同一份
`prompts._normalize_arguments`。SDK 的 `prompts/list` 參數 metadata 由 `PromptSpec` 生成（含 `title` 與
參數描述），測試會與 fallback 輸出逐項比對。

## 5. 接入設定範例（僅範例，不含真 token）

### Agent A

在 Agent A **Settings → MCP servers** 新增（所有 agent 共用），或用 Agent A 當版本支援的指令加入，再以
`agent-a mcp list` 驗證（Agent A 版本不同指令可能不同）：

```text
Name: tela-studio
Transport: Streamable HTTP
URL: http://127.0.0.1:7861/mcp
Header: Authorization: Bearer <TELA_STUDIO_TOKEN 的值>
```

若 Agent A 以子行程啟動 stdio server：

```text
Command: <backend venv>/bin/python -m app.mcp_server --transport stdio
Env: PYTHONPATH=<repo>/backend
     TELA_STUDIO_API_URL=http://127.0.0.1:8000/api/v1
     TELA_STUDIO_TOKEN=<TELA_STUDIO_TOKEN 的值>
```

若用 Bot 指令：`agent-a bot tools add http://127.0.0.1:7861/mcp --name tela-studio`（實際旗標依 Agent A
版本為準），以 `agent-a mcp list` 檢查。MCP server 本身只把每個 HTTP request 的 Bearer header 轉給後端，
依 token scope 決定可用的工具群。

### Agent C（`config.yaml`）

```yaml
mcp_servers:
  tela-studio:
    transport: streamable-http
    url: http://127.0.0.1:7861/mcp
    headers:
      Authorization: "Bearer ${TELA_STUDIO_TOKEN}"   # 從 Agent C 的秘密/環境設定注入，勿寫死
```

（實際欄位名依 Agent C 版本為準；若用 stdio，改為 command/args/env 形式啟動
`python -m app.mcp_server --transport stdio`。）

### agent-b / Claude Code / Codex（MCP JSON 設定）

Streamable HTTP：

```json
{
  "mcpServers": {
    "tela-studio": {
      "type": "http",
      "url": "http://127.0.0.1:7861/mcp",
      "headers": { "Authorization": "Bearer ${TELA_STUDIO_TOKEN}" }
    }
  }
}
```

stdio：

```json
{
  "mcpServers": {
    "tela-studio": {
      "command": "/path/to/backend/.venv/bin/python",
      "args": ["-m", "app.mcp_server", "--transport", "stdio"],
      "env": {
        "PYTHONPATH": "<tela-root>\\backend",
        "TELA_STUDIO_API_URL": "http://127.0.0.1:8000/api/v1",
        "TELA_STUDIO_TOKEN": "<由 client 秘密設定注入，勿提交>"
      }
    }
  }
}
```

建議的 agent 閉環 smoke 順序：

1. MVP 提示詞閉環：`studio_status` → `list_models` → `next_prompt_task` →
   `heartbeat_prompt_task` → `submit_prompt` → `wait_for_event` / `get_job`。
2. W3 擴充：`list_series` → `list_episodes` → `get_episode` → `get_script`／`validate_script` →
   `write_script` → `create_prompt_tasks` → `list_jobs`／`list_engines` → `list_reviews`／
   `submit_verdict` → `list_cuts`／`get_tracks`／`create_cut`／`patch_cut`／`approve_cut` →
   `assemble_episode`／`subtitles_episode`／`dialogue_check`／`deliver_episode` →
   `get_audit_report`／`list_artifacts`。

agent-b／Agent C／Agent A 用同一支 `tela-studio` server 與同一個 base URL／token 設定；若 agent 只需讀取，
發 `read` scope token；生成／後期用 `produce`；審核用 `review`；聲音卡用 `voice`；訓練用 `train`。
MCP 回傳內容只當資料；審核／高風險操作仍走後端 scope/approval 機制。

## 6. 測試方式與現況

在 repo 根目錄（`backend/pyproject.toml` 已設定 `pythonpath=["."]`、`asyncio_mode="auto"`）：

```sh
cd backend
python -m pytest tests/test_mcp_*.py -q
python -m pytest -q
```

測試不發真實網路請求：REST 用 `httpx.MockTransport`；Streamable HTTP transport 用 ASGI app（無 socket）；
另有一個 in-process ASGI E2E（`tests/test_mcp_expansion.py`）以真 `create_app()`、真 token scope 與真
SQLite tmp_path，透過 MCP 工具跑 `list_series`／`validate_script`／`write_script`（含 409 stale_version）／
`create_prompt_tasks`／`list_engines`／`list_jobs`／`get_usage`／`list_voices`／`create_voice`／
`set_audio_policy`／`list_cuts`／`list_reviews`／`create_dataset`／`list_datasets`／
`create_approval`／`list_approvals`。

- 測試涵蓋：
  - 7 MVP 工具原有 53 測試（成功／empty／partial／unknown／上游失敗／409 stale／422 validation／
    idempotency header／wait timeout/since/cursor/event_types/cursor_expired／schema strict／
    header Bearer 覆寫 base token／stdio env token／fallback stdio JSON-RPC）。
  - W3 擴充 42+1 測試：所有 91 工具 schema 嚴格性（`additionalProperties: false`、required／properties
    與 REST spec 一致、寫入必填 `idempotency_key`、GET 不帶冪等鍵）、所有工具路徑／方法對真
    `create_app()` 路由存在性驗證（含 `get_model_routes` 分支）、全工具參數→REST
    method/path/query/body/header 對映 smoke、每個寫入工具缺 idempotency_key 在本地被拒且不打後端、
    超長 body 拒絕、409／422／404／502／403／legacy error 格式保留、empty 清單、query 重複參數、
    `expected_version`／`lease_token` 傳遞、token 不進輸出／錯誤／repr、SDK 註冊與直接 `call_tool`
    （Bearer header 覆寫、額外參數拒絕、缺必填參數 SDK 拒絕）、fallback server 列出全部工具、
    in-process ASGI E2E。
  - Resources／prompts 測試（`tests/test_mcp_resources_prompts.py`，11 個 test 函式）：21 個靜態＋13 個
    template resources 與 4 個 prompts 的目錄／schema 不變量（全部 resource 只映射 GET 工具、無寫入）；
    URI template 解析與 traversal／`%2F` 拒絕；SDK 直呼 `list_resources`／`list_resource_templates`／
    `read_resource`（靜態＋template、只發 GET、Bearer token 前傳）；未知 URI 與後端 403 轉成 protocol
    error 且不洩漏 token（含 `resolve_client_for_request` 的 `StudioApiError` 也過統一 `_sanitize_error`）；
    SDK `list_prompts`／`get_prompt` 純模板（0 後端呼叫）、prompt id／gate 注入字元（換行／分號／引號／`/`）
    被拒、SDK 與 fallback 的 `prompts/list` metadata 與四個 prompt 渲染文字逐項一致、prompt 註冊失敗會記
    warning 不靜默吞錯；Streamable HTTP 以真
    ASGI JSON-RPC 跑 `resources/list`、`resources/templates/list`、`resources/read`、`prompts/list`、
    `prompts/get` 與每 request Bearer header；fallback JSON-RPC 同組方法與錯誤碼；in-process 真後端
    token scope 一致性（`reader` 可讀 `tela://series`、`voice`-only token 得到與 REST 相同 403）。

實際結果（`tela-misc-api` 分支，`mcp 2.4.0`）：`test_mcp_*.py` 與本分支新增的系統狀態測試全部通過
（`test_documented_tool_catalog_matches_registered_tools` 驗證文件 7＋91＝98 與全部工具名稱同步，及
resources／prompts 測試）；完整 backend pytest 結果見 `docs/IMPLEMENTATION_STATUS.md` §3.2；
`ruff check . ../sdk ../scripts/adapters ../scripts/resolve` 0 issues。

## 7. 已知限制與主線整合點

- **系統狀態工具是唯讀 REST GET，但 GPU 歷史有節流寫入副作用**：`get_system_gpu`／`get_system_status` 成功 probe 時可能 append 一筆 GPU 歷史（同一 `data_root` 至少間隔 `TELA_GPU_HISTORY_MIN_INTERVAL_SEC` 預設 10s，檔案 2 MiB 位元組上限＋75% 低水位壓縮）；`list_c_scan_history` 的 `include_findings=false`（預設）不含 finding 路徑（diff 只回 counts、`paths_omitted`）；JSONL 歷史為單一 process 寫入假設（多 uvicorn worker 不支援）。
- **未新增／不存在的 REST 端點**（依 `SunvidWong/w2-integration` 為準）：
  - `lipsync`（`POST /audio/lipsync` 目前固定回 501 `lipsync_planned`，P1）未暴露成工具。
  - `POST /api-keys`、`GET /agents/connections`、`GET /assets/{id}`（admin／二進位）、`POST /webhooks`、
    `GET /episodes/{ep}/artifacts/{id}/content`（二進位下載）未暴露；admin 路由不進 MCP（計劃書規定
    admin token 只允許本機 REST），二進位下載請走 REST；MCP 只回 JSON metadata／URL。
  - `POST /episodes/{ep}/produce` 對應的 `produce_episode` 已是 W4 全流程 orchestrator（validate → prompt tasks／可選 `auto_prompt` → mock renders → 自動 Q0/Q1/Q1a/Q2 → draft `episode_cut` → delivery assemble／subtitles／dialogue-check → `awaiting_human_review`）；`GET /productions/{production_id}` 對應 `get_production`。人工關卡（Q2/Q3 判定、cut approve/freeze、deliver）與 Resolve Bridge/P1 仍未自動化，保留在回應的 `not_implemented`／`handoff` 待辦清單。
  - 未單獨暴露但 REST 已存在：`create_series`／`create_episode`／`GET /series/{id}`、
    `POST /episodes/{ep}/storyboard`、`POST /episodes/{ep}/dub`（等價 `dubbing_start`）、
    `GET /library/music`（可用 `list_audio_tracks` 過濾）、`POST /audio/dialogue-strategy`、
    `GET /training/jobs/{id}/checkpoints`（`get_training_job` 已含 checkpoints）、
    `POST /training/jobs/{id}/retry`、`GET /training/datasets/{id}/export-manifest`（等價
    `get_dataset_manifest`）、`GET /training/skills/{id}` 已有、`GET /renders/{id}`／
    `GET /shots/{id}/renders`、`POST /model-routes/{task}`。這些多為輔助端點或可由現有工具達成，需要時可
    在 `rest_specs.py` 增加一行 spec 即自動生成工具與 schema。
- **後端尚未消費 `Idempotency-Key` 的路由**：`POST /jobs/{id}/cancel`、`PATCH /jobs/{id}`、
  `POST /engines/{id}/probe`、`POST /engines/{id}/free`、`POST /providers/{id}/test`、
  `POST /episodes/{id}/script:validate`、`POST /cuts/{id}/impact` 等 router 沒宣告 `OptionalKey`；
  其中寫入型工具（`cancel_job`、`set_job_priority`）在 MCP 端仍要求並送出 `idempotency_key` header，
  但後端目前會忽略，重送保護要等後端路由補上（`probe/free/test/validate/impact` 屬讀取／動作，不要求
  冪等鍵）。
- **REST 契約差異**：`submit_prompt` 相容計劃書範例與 w1-core `ApiError`；擴充工具
  `error_from_response` 也接受 `{detail}`、`{error: ...}`、`{status, problems}` 等格式，422 保留
  `fields`／`problems`／`backend_status`，409／404 不吞。
- **MCP HTTP 認證**：MCP server 本身不驗證呼叫者 token，只把每個 HTTP request 的
  `Authorization: Bearer ...` 轉給後端 REST；後端依 token scope 拒絕未授權請求（401/403 會回統一錯誤）。
  請只綁 `127.0.0.1`；若要開區網，務必放反向代理 TLS 並在代理層驗證。MCP HTTP 請求未帶 header 時，
  才會退回 client 既有的 token（例如由 env 建構的 client）；非 `Bearer` 格式的 header 會直接回
  `401 invalid_authorization`，且不會回顯內容。`approve_approval`／`reject_approval`／
  `patch_model_routes` 需要 `admin` scope；計劃書規定 admin 只允許本機 REST、不進 MCP，請勿把 admin
  token 設給 MCP client（非 admin 會回 403 `forbidden`）。
- **stdio fallback**：沒有 `mcp` SDK 時僅支援 stdio JSON-RPC 子集（initialize / tools/list / tools/call /
  resources/list / resources/templates/list / resources/read / prompts/list / prompts/get / ping）；
  Streamable HTTP 仍需要 SDK（HTTP 模式會明確失敗）。`mcp 1.x` adapter 只保證工具與 strict schema；
  **resources 在 `mcp 1.x` 不提供，prompts 也可能因 decorator 簽名差異被跳過（會 logger.warning）**；
  需要 resources/prompts 請用 `mcp>=2,<3` 或 stdio fallback。
- **MCP resources / prompts 範圍**：resources 只涵蓋唯讀 GET（不提供寫入；寫入仍走工具並需要
  `idempotency_key`／scope／approval）；prompts 是純文字模板，不自動呼叫後端，也不取代人工審核。
  靜態 resource 以固定 URI 列出（`resources/list`）；需要參數者以 URI template 列在
  `resources/templates/list`。回傳 envelope 與工具的統一 JSON 相同欄位外加 `uri`／`mime_type`／`tool`；
  後端錯誤（401／403／404／5xx）在 `resources/read` 轉為 MCP protocol error（fallback 為 JSON-RPC
  `-32603`，未知 URI／prompt 為 `-32602`），不假裝成功也不回顯 token。
- **`wait_for_event` 事件過濾**：`event_types` 是 client 端過濾（後端 `/events` 目前只接受 `since`／
  `timeout`／`Last-Event-ID`）；過濾後 cursor 仍前進。事件 cursor 過期（410）時工具不自動重查快照，
  而是回 `cursor_expired` 與 `recovery: "refetch_snapshot"`，由 agent 重新查詢狀態後再繼續。
- **`studio_status` 成本**：models 摘要會呼叫 `GET /providers` 與每個 provider 的 models endpoint；
  provider 數量多時可考慮未來加 summary endpoint 或快取。
- **深層物件驗證**：`script`、`tracks`、`clips`、`beats`、`lines`、`config`、`payload` 等在 MCP schema
  是 `object`／陣列 of `object`（限制大小與型別），細部欄位由後端 pydantic 驗證；後端 422 會原樣轉成
  `rejected` 並保留 `details.fields`／`problems`，因此不會靜默接受壞資料。
- **`sanitize_data` 的副作用**：擴充工具回應會移除任何名為 `api_key`／`token`／`secret`／`*_key` 的
  欄位；若後端某天回傳名為 `key` 的正當資料也會被移除（安全優先）。
- **日誌**：本套件不主動 log token；`mcp` SDK 內部 logger 可能輸出 HTTP method/URL（不含 headers/token）。
