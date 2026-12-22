# Tela Studio API 與 MCP 參考

本文件以**實際程式碼**為準（`backend/app/main.py` 實際掛載的 routers 與各 `router.py`／`routes_*.py` 的路由定義），整理 REST `/api/v1` 端點、認證與 scope、冪等／樂觀鎖／lease 慣例、錯誤格式、SSE、環境變數、MCP server（`tela-studio`）與前端 live 模式。Python SDK（`sdk/tela_studio`）與 `tela-studio` CLI 的常用端點子集、錯誤／重試／分頁與用法見 [`SDK_AND_CLI.md`](SDK_AND_CLI.md)。設計規格見 [`tela-h3-development-plan.md`](tela-h3-development-plan.md)；完成度與仍 mock 的範圍見 [`IMPLEMENTATION_STATUS.md`](IMPLEMENTATION_STATUS.md)。

> 文件掃描基準：`origin/main` @ `e09a51e`（PR #49 驗收報告合併；**產品碼與部署提交仍為 `e682e0e`（PR #45）**；`e682e0e` 已含 PR #40–#45：M0 final、W4 consistency、W4 real smoke、deploy verify、W5 real adapters、M0 cleanup，以及 PR #32–#39；`e682e0e..main` 其後僅 docs 變更）。實際路由統計：166 個 (method, path)、133 個 OpenAPI paths（含重複掛載／別名；`/openapi.json` 在 `e682e0e` 部署驗證（`DEPLOY-VERIFY-FINAL.md` §W5）與 2026-12-20 驗收 Windows 重跑均實測 133 paths／166 個 method-path pairs）。本分支新增 tela serve 與報錯目錄 7 個端點後，`create_app().openapi()` 實測 **140 paths**（見 [`TELA_SERVE_AND_ERRORS.md`](TELA_SERVE_AND_ERRORS.md)）；Ops 分支再新增 `GET /system/gpu`（本機 `create_app().openapi()` 實測 143 paths）；本 PR 再新增交付模板目錄 1 個端點（`GET /delivery-templates`）後，與上述合併程式碼實測 **144 paths／177 個 method-path pairs**（見 [`EDITING_EFFECTS_AND_TEMPLATES.md`](EDITING_EFFECTS_AND_TEMPLATES.md)）；main @ `1579afe`（PR #84 Resolve Bridge／交付 Webhook）實測 147 paths／180 個 method-path pairs；本 PR（ops 收尾：`POST /system/c-scan:run`＋別名 `POST /system/disk/scan`、`POST /system/backups:run`、`GET /system/ops/runs`、`GET /system/ops/runs/{run_id}`）再新增 5 條後，rebase 後本機 `create_app().openapi()` 實測 **152 paths／185 個 method-path pairs**；本 PR（Webhook 訂閱管理、每日報表、GPU 租約申請／釋放、`GET /system/principal`）再新增 8 個 path key／12 個 method 後，本機 `create_app().openapi()` 實測 **160 paths／197 個 method-path pairs**；本 PR（轉場映射＋EDL dissolve、角色相似度、A/B 盲審 session、artifact／render 刪除）在 rebase 到 PR #93 後再新增 11 條 method-path（`POST /library/characters/{id}/similarity`、`DELETE /artifacts/{id}`、`DELETE /episodes/{ep}/artifacts/{artifact_id}`、`DELETE /renders/{id}`、7 條 `/training/blind-reviews*`：create/get/next/image/votes/close/aggregate），本機 `create_app().openapi()` 實測 **170 paths／208 個 method-path pairs**。本 PR（`tela-providers-lipsync`：多語言翻譯配音）新增 `POST /audio/translate` 1 條後，本機 `create_app().openapi()` 實測 **171 paths／209 個 method-path pairs**。**follow-up 分支（`tela-i18n-lipsync`：術語表／字幕 retiming／回聽 QA／Wav2Lip，rebase 到 `origin/main` @ `09bbccc`）**：本機 `create_app().openapi()` 實測 **176 paths／216 個 method-path pairs**（新增 path keys：`/series/{series_id}/glossary`、`/audio/subtitles:retime`、`/audio/listen-qa`、`/audio/lipsync/jobs/{job_id}`、`/audio/lipsync/status`；擴充既有 `/audio/translate`、`/audio/lipsync`）。若之後新增路由，以 `backend/app/**` 與 `/openapi.json` 為準。

## 1. 基本資訊

| 項目 | 值 |
| --- | --- |
| Base URL | `http://127.0.0.1:8000/api/v1`（`backend/app/core/config.py` 的 `Settings.port` 預設 **8000**，`TELA_PORT` 可覆寫；MCP client 預設 base URL 已對齊 **8000**，見 §6；計劃書舊值 7860 未採用） |
| 服務進入點 | `backend/app/main.py` `create_app()`；`uvicorn app.main:app`（需在 `backend/` 或設 `PYTHONPATH`） |
| 資料根目錄 | `Settings.data_root`：Windows 預設 `<tela-root>`，其他 OS 預設 `~/.tela`；`TELA_DATA_ROOT` 覆寫；`C:` 會被 validator 拒絕；DB 為 `<data_root>/studio.db` |
| OpenAPI | FastAPI 預設 `/docs`、`/openapi.json`（Windows smoke 實測 OpenAPI 3.1.0，title `Tela Studio`，version `0.1.0`，**133 paths**） |
| 免認證端點 | 僅 `GET /api/v1/health` 回 `{"status":"ok"}`；其餘皆需 `Authorization: Bearer <token>` |
| 綁定位址 | 設計上只綁 `127.0.0.1`；`admin` scope 強制 client host 為 `127.0.0.1`／`::1` |

## 2. 認證、scope 與限制

- API key 由 admin 透過 `POST /api/v1/api-keys` 建立，或由維運端以 `app.core.auth.provision(db, agent, scopes, deliver, series=None, rate_limit=60, daily_write_limit=1000)` 發放。DB 只存 `sha256(token)`；明文 token **只在建立回應出現一次**（`key`／`token` 欄位），列表只回 `key_prefix`／`key_hint`。
- `Scopes`（`core/auth.py` `SCOPES`）：`read`、`produce`、`review`、`models`、`train`、`voice`、`admin`。
- **admin 限制**：`require()` 對任何持有 `admin` scope 的 token 要求來源 IP 為 `127.0.0.1` 或 `::1`；計劃書規定 admin token 只走本機 REST，**不要**設定給 MCP client。
- **系列 scope**：token 的 `series_scope`（`series`）為 `null` 表示不限；非 null 時存取其他系列的資源回 403。多數查詢以 `user.series` 過濾，`Principal.check(series_id)` 在資源層再檢查。
- **流量限制**：per-token `rate_limit`（每分鐘請求數，預設 60）與 `daily_write_limit`（每日非 GET/HEAD 寫入數，預設 1000），超過回 429 `rate_limited`；每次驗證成功會更新 `last_ip`、`last_used_at` 與計數。DB 內 `last_used_at` 仍為 SQLite `REAL`（Unix epoch 秒），但 API（`GET /api-keys`、`GET /agents/connections`、建立／撤銷回應）序列化為 **ISO 8601 UTC 字串**（未使用時為 `null`）。
- **狀態碼**：未帶／無效 token → 401 `unauthorized`；scope 不符或系列不符 → 403 `forbidden`；超過限制 → 429 `rate_limited`。

### 2.1 各路由的 scope 定義（實際程式碼）

| 模組 | Reader | Writer／其他 |
| --- | --- | --- |
| core（`api/routes.py`） | `read` | `produce`（prompt-tasks 全部，含 GET，因為含 lease） |
| pipeline（`pipeline/router.py`） | `read` | `produce`（建立／修改系列、集數、劇本、prompt-tasks；`script:validate` 只需 `read`） |
| generation（`generation/router.py`） | `read` | `produce`（render/retake/jobs cancel、patch）；`produce\|admin`（engine probe/free、`/engines/tela/serve/cancel`）；`models\|admin`（provider test）；`admin`（`POST /model-routes/{task}`、`PATCH /model-routes`、`/engines/tela/serve/start\|stop`、cancel 的 `force_restart=true`） |
| reviews（`reviews/routes.py`） | `read` | `review`（`POST /reviews`、`POST /reviews/{id}/verdict`、`POST /renders/{id}/vlm-review`） |
| delivery（`delivery/routes.py`） | `read`；`read\|produce`（dialogue-check、impact 為 `read`） | `produce`（cuts create/patch、tracks patch、assemble、subtitles、deliver）；`produce\|review`（cut approve） |
| audio voices（`audio_api/routes_voices.py`） | `read` | `voice\|train`（create/design/clone）；`voice`（PATCH、consent、revoke） |
| audio music/sfx（`audio_api/routes_music.py`） | `read`（含唯讀規劃 `POST /audio/dialogue-strategy`、`GET /audio/delivery-gate`） | `produce`（music/sfx generate、music:select） |
| audio dubbing（`audio_api/routes_dubbing.py`） | `read` | `produce`（`/dubbing/jobs`、cancel、`/episodes/{ep}/dub`、`/audio/translate`、`/audio/lipsync`） |
| audio approvals（`audio_api/routes_approvals.py`） | `read` | `produce\|voice\|train`（`POST /approvals`）；`admin`（approve／reject） |
| training（`training/router.py`） | `read\|train\|admin` | `train\|admin`（建立／snapshot／jobs／skills／promote／bake／retire／export、manifest）；`train\|review\|admin`（eval） |
| library（`library/router.py`） | `read\|admin` | `produce\|admin`（characters/scenes 寫入、uploads、assets delete、license）；`models\|train\|produce\|admin`（checkpoints/loras 寫入） |
| admin（`admin_api/keys.py`） | `read\|admin`（`/agents/connections`、`/audit/events`） | `admin`（`/api-keys` 全部方法） |
| admin assets（`admin_api/assets.py`） | `read\|admin`（`/assets` 全部） | — |
| production（`production/router.py`） | `read\|admin`（`GET /productions/{id}`） | `produce\|admin`（`POST /episodes/{ep}/produce`） |

## 3. 共用慣例

### 3.1 冪等鍵（`Idempotency-Key`）

- 寫入型端點多數接受（部分要求）HTTP header `Idempotency-Key`；`core/idempotency.py` 以 `(scope=user.id, key)` 儲存請求內容 hash 與回應：同 key 同內容重播原回應與原狀態碼；同 key 不同內容回 409 `idempotency_conflict`；空白 key 回 422 `invalid_key`。
- 明確**要求** key 的路由：`PUT /prompt-tasks/{id}`、`POST /reviews/{id}/verdict`。
- Idempotency scope 一般是 `user.id`；pipeline 模組使用 `pipeline:{user.id}`（不同端點各自獨立命名空間）。
- 刻意**不**透過 idempotency 表持久化：`POST /api-keys`（避免把一次性明文 token 寫進 SQLite）。
- MCP 工具對寫入型工具要求 `idempotency_key` 並轉成 `Idempotency-Key` header（不進 body）。少數後端路由目前未宣告 `OptionalKey`（例如 `POST /jobs/{id}/cancel`、`PATCH /jobs/{id}`、`POST /engines/{id}/probe|free`、`POST /providers/{id}/test`、`POST /episodes/{id}/script:validate`、`POST /cuts/{id}/impact`），header 會被忽略。

### 3.2 樂觀鎖（`expected_version`）

- 可變資源（系列／`audio_policy`、劇本、提示詞工單、cuts、tracks、review verdict、model routes、library 卡片、聲音卡、Skill、dataset snapshot、training job 等）帶 `expected_version`；不符回 409 `stale_version`（通常在 `details.current_version` 附目前版本；review verdict 另可能回其他 409 code）。
- 部分端點（generation jobs、cuts/tracks PATCH、library PATCH、training promote/bake/retire）`expected_version` 為必填或可選；詳見各 router schema。

### 3.3 提示詞工單 lease 與來源憑證

1. `GET /prompt-tasks?status=open`（只列單；`claimed` 且 lease 過期視為 `open`）。
2. `POST /prompt-tasks/{id}/claim` 原子領單，回 `lease_token`、`expires_at`、`expected_version`、`nonce`、`signature`（一次性 challenge，不代表提示詞作者身分）。重複領取／已被他人持有回 409。
3. `POST /prompt-tasks/{id}/heartbeat` 續約（body `lease_token`）；失去 lease 回 409。
4. `PUT /prompt-tasks/{id}`（**必帶 `Idempotency-Key`**）提交：需 `lease_token`、`expected_version`、`nonce`、`signature`、`source`（固定 `h3-prompt-writing`）、`skill_version`、`prompt` 等。`nonce`/`signature` 不符回 422 `invalid_provenance`；結構／需求不符回 422 `invalid_input`（含 `fields`／`problems`／`requirements`）；lease 或版本不符回 409。

### 3.4 錯誤格式與請求 ID

所有錯誤由 `core/errors.py` 統一成（`ApiError`）：

```json
{
  "code": "stale_version",
  "message": "stale version",
  "details": {"current_version": 3},
  "request_id": "<uuid hex>"
}
```

- `code` 為 snake_case（`message` 為 code 以空白取代，通常僅供顯示）；`details` 放結構化資訊（`fields`、`problems`、`gates`、`reasons`、`current_version`、`limit_bytes` 等）。
- Pydantic 驗證錯誤統一轉成 422 `invalid_input`，`details.fields` 為錯誤位置清單。
- 每個回應都附 `X-Request-ID` header（`request_id` middleware），便於對 log 與審計。

常見 code：`unauthorized`(401)、`forbidden`(403)、`rate_limited`(429)、`not_found`(404)、`invalid_input`(422)、`invalid_key`(422)、`idempotency_conflict`(409)、`stale_version`(409)、`already_claimed`(409)、`lease_expired`(409)、`invalid_provenance`(422)、`q0_blocked`(409)、`prompt_required`(422)、`engine_disabled`(409)、`job_not_cancellable`(409)、`stale_tracks`(409)、`stale_cuts`(409)、`cut_frozen`／`cut_not_frozen`(409)、`empty_cut`(422)、`invalid_track`(422)、`missing_track`(422)、`delivery_gate_failed`(409，含 `gates`／`checks`／`reasons`)、`delivery_params_mismatch`(409，同一回執但請求參數不同)、`delivery_blocked`(409)、`gpu_busy`(409)、`exclusive_required`(422)、`already_decided`／`superseded_review`／`shadow_not_verdictable`／`review_not_pending`／`review_target_mismatch`(409，review verdict)、`self_review_forbidden`／`human_review_required`(403，review verdict)、`voice_consent_revoked`／`voice_consent_expired`(409)、`voice_consent_missing`／`voice_consent_expiry_required`／`voice_consent_expiry_invalid`／`voice_consent_scope_denied`(422)、`dataset_not_frozen`／`dataset_empty`／`negative_in_train_split`(409)、`evaluation_required`／`evaluation_below_threshold`／`trigger_word_conflict`／`skill_not_promoted`(409)、`approval_pending`(409)、`approval_rejected`(403)、`invalid_path`／`name_conflict`／`model_conflict`(409／422)、`payload_too_large`(413)、`lipsync_planned`(501，`details.reason=lipsync_backend_unavailable`、`missing_components`、`install_options`、`docs`)、`translation_adapter_not_configured`(503，mock/placeholder 翻譯不可搭配真 TTS)、`translation_failed`(502)、`vlm_not_configured`／`vlm_unavailable`／`provider_unavailable`(503)、`data_egress_blocked`(403)、`budget_exceeded`(402)、`disk_usage_unavailable`(503)；本 PR 新增：`artifact_in_use`／`render_in_use`(409，刪除守衛)、`force_unblock_requires_admin`(403)、`force_required_with_force_unblock`／`unblock_reason_required`(422)、`blind_review_closed`(409)、`similarity_egress_blocked`(403)、`similarity_not_configured`(503)、`similarity_invalid_output`／`similarity_failed`(502)、`similarity_timeout`(504)、`invalid_image`(422，盲審圖片結構無法去 metadata)。W5 真實 adapter 新增：`adapter_not_configured`(503)、`adapter_egress_blocked`(403)、`provider_timeout`(504；音樂／配音 job 則為 201 failed)、`adapter_output_too_large`(413)、`adapter_invalid_output`／`provider_http_error`(502)、`adapter_cancelled`(409)；training command 失敗在 training job 為 `failed`＋`error_code`（如 `trainer_not_configured`、`trainer_timeout`、`artifact_missing`、`cancelled`），evaluator／baker 端點則為 structured `Error`（`*_not_configured`／`*_unavailable` 503、`evaluation_structural_only`／`base_checkpoint_missing`／`incompatible_base`／`lora_missing`／`lora_empty`／`lora_sha_mismatch`／`invalid_quant`／`invalid_lora_mode`／`models_dir_missing`／`bake_output_missing`／`bake_cancelled` 409、其他 502；`BakeRequest.quant` 只接受 `int4`／`nvfp4`，其餘 422）。

### 3.5 分頁

- `GET /assets`、`GET /library/characters|scenes|models|checkpoints|loras|assets` 支援 `limit`（1–500，預設 100）與 `offset`（≥0），並回 `X-Total-Count`、`X-Limit`、`X-Offset`，有下一頁時加 `X-Next-Offset`。
- CORS `expose_headers` 目前**只有** `X-Request-ID`，跨來源時瀏覽器讀不到上述分頁 header（同源 Vite proxy 不受影響；前端 README 已記錄）。
- `GET /audit/events` 使用 cursor：`after`（前一個 cursor）＋`limit`（1–500，預設 100），回應含 `events`、`next_cursor`、`has_more`。

### 3.6 SSE `/events`

- `GET /api/v1/events?since=<cursor>&timeout=<秒>`（`timeout` 0–25，預設 0；支援 `Last-Event-ID` header，優先於 `since`）。需 `read` scope（`Authorization: Bearer`；瀏覽器 `EventSource` 無法帶 header，前端改用 fetch stream）。
- 回應 `text/event-stream`（`Cache-Control: no-cache`），先送 `retry: 2000`，再逐 event 送 `id: <cursor>`／`data: <JSON>`；每批有界，event 以單調 `cursor` 遞增，可用 `since`／`Last-Event-ID` 續接。實作在 `core/events.py`（事件由各模組在交易內 `events.append` 寫入 `event` 表；廣播事件依 token 的 series scope 過濾）。
- **事件保留清理**：`core/events.cleanup(db, retention_days=30)` 刪除 `created_at < now - N days` 的舊事件。FastAPI lifespan 啟動時先清一次（於 worker thread 執行、失敗只記 log 不阻擋啟動），其後依 `TELA_EVENT_CLEANUP_INTERVAL_SEC`（預設 3600 秒）週期執行；設 `0` 可停用週期 task（啟動清理仍執行）。shutdown 時會 cancel 並 await 清理 task。保留天數由 `TELA_EVENT_RETENTION_DAYS`（預設 30，最小 1）控制。

## 4. REST `/api/v1` 端點總表

以下依 `main.py` 掛載順序與類別整理；「Scope」欄為實際 dependency；`(k)` 表示接受 `Idempotency-Key`（optional），`(K)` 表示必填。

### 4.1 系統與核心（`backend/app/api/routes.py`）

| Method | Path | Scope | 說明 |
| --- | --- | --- | --- |
| GET | `/health` | 公開 | `{"status":"ok"}`（免認證） |
| GET | `/system/host` | read | `system`／`machine`／`python` 版本 |
| GET | `/jobs` | read | 任務清單（generation router 先掛載，提供 `status` 篩選並保留 core 回應形狀與系列過濾） |
| GET | `/jobs/{id}` | read | 單一 job（含系列檢查） |
| GET | `/events` | read | SSE 事件串流（`since`／`Last-Event-ID`／`timeout`） |
| GET | `/prompt-tasks` | produce | 列出工單（`status` 預設 `open`） |
| GET | `/prompt-tasks/{id}` | produce | 單一工單 |
| POST | `/prompt-tasks/{id}/claim` | produce | 原子領單，回 lease／nonce／signature（k） |
| POST | `/prompt-tasks/{id}/heartbeat` | produce | 續約（k） |
| PUT | `/prompt-tasks/{id}` | produce | 提交提示詞（K，見 §3.3） |

### 4.2 系列／集數／劇本與分鏡／提示詞工單（`backend/app/pipeline/router.py`）

| Method | Path | Scope | 說明 |
| --- | --- | --- | --- |
| GET | `/series` | read | 系列清單 |
| POST | `/series` | produce | 建立系列（201）(k) |
| GET | `/series/{series_id}` | read | 系列詳情 |
| PATCH | `/series/{series_id}` | produce | 更新系列（`expected_version`）(k) |
| PUT | `/series/{series_id}/audio-policy` | produce | 更新 `audio_policy`（`native`／`native_music_off`／`external_dub`；`expected_version`）(k) |
| GET | `/rule-sets` | read | 規則集清單（v4.7 預設 `2026-11`） |
| GET | `/rule-sets/{version}` | read | 單一規則集 |
| GET | `/series/{series_id}/episodes` | read | 集數清單（`EpisodeSummary`） |
| POST | `/series/{series_id}/episodes` | produce | 建立集數（201）(k) |
| GET | `/episodes/{episode_id}` | read | 集數詳情（含 shots 等） |
| GET | `/episodes/{episode_id}/script` | read | 目前劇本／分鏡版本 |
| GET | `/episodes/{episode_id}/storyboard` | read | 同上（別名） |
| PUT | `/episodes/{episode_id}/script` | produce | 寫入劇本（`expected_version`；驗證＋版本）(k) |
| POST | `/episodes/{episode_id}/storyboard` | produce | 寫入分鏡（201，同上邏輯）(k) |
| POST | `/episodes/{episode_id}/script:validate` | read | 規則校驗（不改資料） |
| POST | `/episodes/{episode_id}/script:generate` | produce | 以 LLM／規則生成劇本分鏡（`expected_version`、`target_sentences`；預設 deterministic generator，可注入 provider）(k) |
| GET | `/episodes/{episode_id}/script/versions` | read | 版本摘要清單 |
| GET | `/episodes/{episode_id}/script/versions/{version}` | read | 指定版本 |
| GET | `/episodes/{episode_id}/script/diff` | read | 版本 diff（query `from_version`、`to_version`） |
| POST | `/episodes/{episode_id}/prompt-tasks` | produce | 為集數建立提示詞工單（201）(k) |
| GET | `/episodes/{episode_id}/prompt-tasks` | read | 集數的提示詞工單清單 |

### 4.3 生成／引擎／Providers／模型路由／用量（`backend/app/generation/router.py`）

| Method | Path | Scope | 說明 |
| --- | --- | --- | --- |
| GET | `/engines` | read | 引擎清單與 capability（預設 `mock` enabled、`tela` disabled/provisional；不假裝健康） |
| POST | `/engines/{engine_id}/probe` | produce\|admin | 呼叫 `adapter.probe()`；disabled engine 回 409 `engine_disabled`；失敗發 `engine.down` |
| POST | `/engines/{engine_id}/free` | produce\|admin | 呼叫 `adapter.free()` 釋放顯存 |
| GET | `/engines/tela/serve` | read | 本機 `tela serve` 進程狀態（`state`／`ready`／`pid`／`port`／`base_url`／`profile`（只回 `env_keys`，`extra_args` 遮罩）／`profile_key`（sha256）／`restarts`／`last_error`／`last_stop`／`pending_starts`／`last_action`；初始 `stopped`；有背景 start 進行時 `state=starting`） |
| GET | `/engines/tela/serve/logs` | read | 環形日誌（`tail` 0..600，預設 100；ANSI 已剝、`\\r` 已切行、secret 已遮罩；容量 600） |
| POST | `/engines/tela/serve/start` | admin | **202 + 背景啟動**：body 可省略（用 `TELA_SERVE_*` 預設 profile）；立即回 `state=starting`／`pending_starts>=1`／`requested_profile`（secret 遮罩），背景呼叫 `ensure_running()`（同 profile 且進程 ready → `last_action=reused`，profile 變更或進程死亡才重啟 → `restarted`）；輪詢 GET `/engines/tela/serve` 取最終 `state`／`pending_starts=0`／`last_action`／`last_error`（`ready_timeout`／`process_exited`／`executable_not_found`／`spawn_failed`／`port_unavailable`／`trim_checkpoint_unsupported`／`incompatible_model_family`，含已脫敏 `explanation/hints/logs_tail`）；啟動前 header-only 預檢（#63／#75，fail-open）：只擋確認的 tela layout trim／缺主 block、已識別 Comfy H3 家族（`h3-comfy-ref2va-v2`／`h3-comfy-unknown`；後者是任何 `model.diffusion_model.*` 前綴的兜底，不保證 H3，非 H3 Comfy DiT 若同為 4–49 連續 blocks 也會收到 trim 提示）的 4–49 連續 blocks trim，或明確 Comfy H3 模型族不相容；損壞／非 safetensors 頭、缺檔、invalid preset、unknown family（即使有 4–49 連續裸 `blocks.N` 也不當 trim）放行給引擎回報，`TELA_SERVE_PREFLIGHT=0` 可關閉預檢逃生；profile 鍵不含偏好端口，端口被佔用時自動往後找空閒端口，ready 後同步把實際 base_url 接到 render/probe/free（stop 後恢復 `TELA_ENGINE_URL`）；`/health` ready 輪詢退避（上限 900s）；啟動（含排隊／切換 profile 途中）可被 stop／lifespan 關閉即時取消；body 驗證失敗回 422 |
| POST | `/engines/tela/serve/stop` | admin | 停子進程樹（Windows Job Object（`KILL_ON_JOB_CLOSE`）／`taskkill /F /T`、POSIX process group 含孫進程）；先加停止代次，可中斷／攔下進行中、排隊中與 profile 切換途中的 start，並 drain 背景啟動 task；body 可省略或 `{"reason": "..."}` |
| POST | `/engines/tela/serve/cancel` | produce\|admin | `{"job_id": "...", "force_restart": false}`：`job_id` 為 Studio job id 時檢查 series 歸屬並解析已記錄的引擎 job id（無對應回 409 `engine_job_unknown`）；裸引擎 job id 只允許 admin；`force_restart=true` 只允許 admin；先 `DELETE /v1/videos/{id}`，`deleted=true` 視為取消成功且**不重啟**；只有 admin 且 API 取消未確認才停掉並重啟 serve（`method=process_restart`） |
| GET | `/engine/errors` | read | tela 引擎報錯目錄（`count`、`categories`、`errors`：每條 `code/category/title/detail/hints/pattern/retryable`） |
| POST | `/engine/errors/explain` | read | `{"text": "...", "tail": false, "lines": 8}` → `code/category/category_label/title/detail/hints/original/known/retryable`；`tail=true` 會過濾 perf／progress 噪聲後從尾端找第一條認得的錯；認不出時保留英文原文 |
| POST | `/shots/{shot_id}/render` | produce | 提交鏡頭生成（`type` `first_frame`／`video`；202 job＋render）(k)；送出前先過 Q0 gate（`generation/prompt_gate.py`：pipeline 工作單被 Q0 擋下回 409 `q0_blocked`；缺提示詞回 422 `prompt_required`） |
| POST | `/shots/{shot_id}/retake` | produce | 重做（新版本＋新 seed；舊 render 標 stale）(k) |
| POST | `/renders` | produce | 自由生成（無 shot 綁定；202）(k)；`preset` 為歸因欄位、`refs` data URI 會轉 digest 儲存（見下方） |
| GET | `/renders/{render_id}` | read | render 紀錄（`stale`、`superseded_by`、sidecar/output 旗標） |
| DELETE | `/renders/{id}` | produce\|admin | 軟刪除 render（`gen_render`＋core `render` 同步標 `deleted_at`／`status=deleted`，core `path=NULL`），**先提交 DB 交易再在交易外 unlink** `data_root` 內 output／sidecar 檔（提交失敗不刪檔）；被 cut／review／dataset_item／delivery_artifact 引用回 **409 `render_in_use`**（`details.references[]`），admin 可 `?force=true` 覆寫（`?cascade=true` 為 force 文件化別名，不修改引用列；非 admin → 403 `reason=force_requires_admin`；引用列不改寫、回 `warnings`）；任何非終止 job（`gen_job`（含 `parked`）、core `job` target=render、`production_job` 同 episode／含 render id）預設永久阻擋（409 `details.reason=active_job`，即使 admin force）；**admin 專用 `?force=true&force_unblock=true&unblock_reason=...`**（缺 force 或缺 ≥3 字 reason → 422；非 admin 403 `force_unblock_requires_admin`／`force_requires_admin`）只取消回報的 active job references（`gen_job` 以 `jobs.models.Job.from_dict/evolve/to_dict` 重寫：`state=cancelled`、`cancel_requested=true`、`finished_at` 為 epoch float、`data_json.version` 與列 version 同步、不新增未定義欄位，並同步 core `job` 鏡像／render 狀態／`job.failed` 事件；core `job`→`cancelled`；`production_job`→`cancelled` 並取消其**整條 production 的所有未終態 stage**）並把 reason 合併寫入 job row 的 `error`／`last_error`（已有 error 時用 `old | reason` 截 500 字；`gen_job` 對應的 core `job` 鏡像取消也列入 `unblocked_jobs[]`，`source=gen_job_mirror`），回應／事件含 `unblocked_jobs[]`／`unblock_reason`（`unblock_warning`）供審計；**purge 前以新連線重查共享路徑**（`reason=shared_at_purge` 不 unlink）；`renders/refs/` 共享 blob 永不刪除（`file_deleted=false`、`reason=shared_ref_blob`）；相對／絕對路徑共用同一 resolved target 比對（其他 live render/artifact 共用時不 unlink）；series_id=None 的孤兒 render 只有不受 series 限制的 token 可刪（受限 token 403 `series_scoped_token_cannot_access_unscoped_resource`）；響應 `soft_deleted`／`files_deleted[]`／`reclaimed_bytes`／`references`／`override_alias`／`unblocked_jobs`；重複刪除回 200 `already_deleted=true`；`GET /renders/{id}`（路由參數 `{render_id}`）、`GET /shots/{id}/renders`、`GET /assets` 不再列出；retake／production 選基底時已過濾 `deleted_at` |
| GET | `/shots/{shot_id}/renders` | read | 鏡頭版本清單 |
| GET | `/jobs` | read | 任務清單（query `status`：`queued`／`running`／`succeeded`／`failed`／`parked`／`cancelled`） |
| GET | `/jobs/{job_id}` | read | job＋render＋事件紀錄；`last_error_detail` 為 `last_error` 對照報錯目錄後的 `code/detail/hints/original`（去敏後） |
| POST | `/jobs/{job_id}/cancel` | produce | 取消（queued/parked→cancelled；running→cancel_requested 並等待至多 `cancel_grace` 讓引擎合作停止：回應最終 `cancelled`，若尚未停止則回 `running`＋`cancel_requested=true`）；可帶 `expected_version`；409 `job_not_cancellable`／`stale_version` |
| PATCH | `/jobs/{job_id}` | produce | 調整 `priority`（可帶 `expected_version`） |
| GET | `/providers` | read | provider 摘要（每個 provider 欄位維持 `id`／`kind`／`local`／`enabled`／`models`／`ok`／`error`；不回傳秘密）；另有 `registration`：開機自動註冊狀態（`enabled`／`ran`／`reason`／`started_at`／`finished_at`／`duration_ms`／`entries[]`，每筆 `id`／`kind`／`source`／`configured`／`registered`／`ok`／`models`／`vision_models`／`error`／`duration_ms`／`checked_at`，跳過時有 `skipped`／`reason`）；無設定 env 時 `ran=false`、`entries=[]` |
| GET | `/providers/{provider_id}/models` | read | provider 模型 allowlist（失敗回 `ok:false`、錯誤去敏） |
| POST | `/providers/{provider_id}/test` | models\|admin | 測試連線（不 500、秘密去敏） |
| GET | `/model-routes` | read | 所有版本化路由 |
| GET | `/model-routes/{task}` | read | 單一路由（task 格式 `^[a-z][a-z0-9_.-]{0,63}$`） |
| POST | `/model-routes/{task}` | admin | 建立 v1 或帶 `expected_version` 更新；409 `stale_version` |
| PATCH | `/model-routes` | admin | 更新既有路由（body 含 `task`、`expected_version` 必填） |
| GET | `/usage` | read | 用量彙總（query `provider`／`task`／`episode`／`status`） |

> generation 相關 env：`TELA_GENERATION_WORKER`（預設 off）、`TELA_GENERATION_WORKER_INTERVAL`（0.1s）、`TELA_ENGINE_URL`（預設 `http://127.0.0.1:8765`，tela 0.5.20 serve 預設 port）、`TELA_TELA_ENABLED`（預設 off）、`TELA_API_KEY`、`TELA_API_KEY_HEADER`、`TELA_DOCTOR_EXECUTABLE`／`TELA_ENGINE_DOCTOR`（預設 `<tela-root>\tools\tela\bin\tela.exe`）、`TELA_ALLOW_LEGACY_RENDER`（預設關；`/render` 已 deprecated）、`TELA_AUDIO_MASTERING`（預設 on；ebur128 判達標／近靜音、增益上限 30 dB、兩遍 loudnorm 至 -16 LUFS ±1／true peak ≤ -1 dBTP）與 `TELA_AUDIO_TARGET_LUFS`／`TELA_AUDIO_TRUE_PEAK_DB`／`TELA_AUDIO_MAX_GAIN_DB` 等（sidecar `audio_mastering` 記錄 before/after、`normalization_type`；工具失敗為 `status=error` 並記 warning；見 [`AUDIO_LOUDNESS_MASTERING.md`](AUDIO_LOUDNESS_MASTERING.md)）。**Provider 自動註冊與 Ollama 參數（本 PR）**：`TELA_PROVIDER_AUTOREGISTER`（`off` 停用；`1` 探測預設 Ollama）、`OLLAMA_HOST`／`TELA_OLLAMA_URL`、`TELA_OLLAMA_MODELS`（allowlist）、`TELA_OLLAMA_VISION_MODELS`、`TELA_OLLAMA_PROBE_TIMEOUT`（3s）、`TELA_OLLAMA_KEEP_ALIVE`、`TELA_OLLAMA_THINK`／`TELA_OLLAMA_OPTIONS`（JSON）／`TELA_OLLAMA_TEMPERATURE`／`_TOP_P`／`_TOP_K`／`_NUM_CTX`／`_NUM_PREDICT`／`_SEED`／`_REPEAT_PENALTY`／`_TIMEOUT`／`_RETRIES`／`_RETRY_BACKOFF`；線上 provider：`TELA_ONLINE_PROVIDERS`（JSON list／mapping，spec `id`／`base_url`／`models`／`vision_models`／`api_key_env`／`timeout`）或 `TELA_OPENAI_COMPATIBLE_BASE_URL`＋`TELA_OPENAI_COMPATIBLE_MODELS`（＋`_VISION_MODELS`／`_API_KEY_ENV`／`_PROVIDER_ID`／`_TIMEOUT`）、`TELA_ONLINE_PROBE_TIMEOUT`（2s）、`TELA_ONLINE_PROVIDER_TIMEOUT`（30s）；啟動探測失敗只在 `GET /providers.registration` 記 `ok=false`／`error`，不影響啟動。**PR #94 復核修正**：lifespan 以 `await asyncio.to_thread(...)` 執行 `auto_register`（不阻塞 event loop；另有 `threading.Lock`）；多個線上 provider 以 `ThreadPoolExecutor`（最多 4 workers）並行探測；`OLLAMA_HOST=0.0.0.0:11434`／`[::]:11434` 等 bind-any 位址正規化為 `127.0.0.1`，`OllamaProvider.local` 以 loopback 判定（cloud tag 過濾／local_only 正確）；重試只對 POST 的連線類錯誤與 502/503（GET timeout/transport 仍可重試，POST read timeout/408/504 不重試避免重複計費）。詳見 `backend/app/generation/README.md` 與 [`LIPSYNC_AND_MULTILINGUAL_DUBBING_REPORT.md`](LIPSYNC_AND_MULTILINGUAL_DUBBING_REPORT.md)。
>
> 真機補充（W4 real smoke，`main` @ `136fe55`）：`tela` 0.5.20 的 `/v1/videos`、`/v1/images/generations`、SSE、`DELETE /v1/videos/{id}`（queued／in_progress／completed 都成功）、`/free`（約 16.1s，無 `freed_mb`）與 `TelaAdapter.render` 端到端皆已實測；`POST /jobs/{id}/cancel` 的 cancel race 已修正（等待 bounded `cancel_grace` 並回最終狀態）。長片 12.25s／整集與預設 preset v1.3 仍未跑（改用 P: presets）。
>
> **`refs` 與 HTTP data URI（issue #57）**：`POST /shots/{id}/render`、`/renders`、`/shots/{id}/retake` 的 `refs` 欄位在 `tela` HTTP adapter 只接受 **data URI**（例：`data:image/png;base64,iVBORw0KGgo...`；可加 `;name=ref.png` 參數保留原檔名，最長 16 MiB 字元／ref）；把本地 Windows 路徑（`D:\...\ref.png`、`C:\...`）送給 `tela serve` 會被引擎以 `local file paths are not allowed over HTTP for refs` 拒絕（`tela` 0.5.20 實測；`mock`／CLI adapter 才收路徑）。目前**沒有**專用 refs 上傳端點；大尺寸 ref 請直接以 data URI 送 REST（`/library/uploads` 不會自動轉成 `/renders` refs；MCP tool schema 的 `refs` 每項上限 512 字元且 MCP body 上限 256 KiB，放不下數百 KB 的 data URI，大 ref 請走 REST）。為避免撐爆紀錄，提交時 data URI 會被解碼成內容定址 blob（`<data_root>/renders/refs/<sha256>.bin` + `<sha256>.json`），`gen_render.refs_json`、sidecar 與 job payload 只存短 digest／`refstore://<sha256>?ct=...&name=...` token（token 帶各自 MIME／檔名，因此相同 bytes 不同 MIME／檔名不會共用首筆 metadata），引擎執行前才還原成 data URI；`GET /renders/{id}`、`GET /jobs/{id}` 與 `r_*.sidecar.json` 的 `refs` 為 `{"type":"data_uri","sha256":"...","bytes":699044,"content_type":"image/png","filename":null,"chars":932844}`（非 data 短字串如 asset id／路徑維持原字串；超過 512 字元者存 `type=text` digest；檔名取自 data URI 的 `;name=`／`;filename=`，沒有則 `null`）。格式錯誤的 data URI 回 422 `invalid_input`（`details.fields=["refs"]`）。**維運注意**：`renders/refs/` 的 blob 目前沒有自動清理機制，不可隨意刪除（刪掉後對應排隊 job／retake 會以清楚的 `stored ref blob not found` 失敗）；本次改動前已存在的 ~1.9 MB 舊 render／sidecar 記錄**不會回填**，仍保留原始 data URI，之後 retake 時才會轉成 digest。
>
> **`sampling` 內的 data URI（issue #65）**：I2VA 的 `sampling.first_frame`（以及 `build_video_payload` 會攤平成 tela 欄位的同類 image 鍵：`last_frame`、`image`、`input`、`input_reference`、`mask`、`controlnet` 等；實作是遞迴處理 `sampling` 內任何 data URI 字串）比照 `refs`：提交時解碼成共用 `<data_root>/renders/refs/<sha256>.bin` content-addressed blob，`gen_render.sampling_json`／sidecar／job payload 只存 digest 或短 `refstore://` token，引擎執行前才還原；`GET /renders/{id}`、`GET /jobs/{id}` 與 `r_*.sidecar.json` 的 `sampling.first_frame` 為 `{"type":"data_uri","sha256":"...","bytes":...,"content_type":"image/png","filename":"...","chars":...}`，非 data scalar（`steps`／`denoise` 等）原樣保留；retake 繼承 base 的 digest 時由 blob 還原 data URI（blob 缺失會回 422 `invalid_input`／清楚錯誤），若 body 帶新的 `sampling.first_frame` data URI 則存新 digest。格式錯誤的 sampling data URI 回 422 `invalid_input`（`details.fields=["sampling"]`）。**`first_frame` 走 HTTP 也必須是 data URI**：本地 Windows 路徑送 `tela serve` 會被拒（`local file paths are not allowed over HTTP for 'first_frame'`，`last_frame` 同類；引擎回 400）；大於數百 KB 的 first frame 請直接送 REST。舊有含原始 sampling data URI 的 ~2.6 MB sidecar／render／job 記錄**不回填**，之後 retake 才轉 digest；blob 與 `refs` 共用且同樣沒有自動清理，不可隨意刪除。**issue #63 的 data URI 限制與 ComfyUI → tela preset 對照整理在 [`TELA_FASTH3_PRESET_RECIPE.md`](TELA_FASTH3_PRESET_RECIPE.md)**。
>
> **首幀 data URI 回歸修復（issue #9，本 PR）**：`spec_from_video_payload` 現在把 `first_frame`/`last_frame`/`mask`/`image`/`controlnet` 等採樣／參考鍵留在 job spec 的 `sampling`（不再落到 `extra`）；**例外：請求頂層的 `refs` 仍走結構欄位 `spec.refs`，只有原 `sampling` 內真的帶了 `refs` 時才會同時留在 `sampling`**。提交階段驗證以還原後的 data URI 進行、之後再物化回短 `refstore://` token；worker `_spec_for` 也會解析 `extra` 內的舊 token；`build_video_payload` 若仍看到任何 `refstore://` token 會回結構化 `unresolved_ref_token`（不送 HTTP），不再把 token 當 `first_frame` 發給引擎。CLI adapter 的 sampling 回退同樣覆蓋布林旗標（`facefix`/`capture_hessians`/`spark_reblock_reuse`，保留顯式 `false`）與 `quant`（`extra` 優先、未提供時取 `sampling`，重複宣告只發一次，不再誤報 `cli_option_ignored:quant`）。`chain_first_frame` 降級（丟掉 `first_frame`，I2VA/FL2VA → T2VA）**不再讓 job `succeeded`**：重試成功仍以 `failed` 結束（`last_error` 以 `first_frame_dropped:` 開頭，`retry_downgrade` 標 `semantics_changing=true`／`accepted=false`／`retry_succeeded=true`／`downgrade_rejected=true`，寫 `engine.option_retry_downgrade` 事件，不寫 succeeded sidecar）；混合錯誤時（如 `context.chain=true` 但錯誤文字明確命中 `spectral`/`liteca`/`nvenc`）優先保留 `first_frame`、只重試明確命中的非首幀規則。細節與測試見 [`TELA_LEARN_INTEGRATION.md`](TELA_LEARN_INTEGRATION.md) §8.11。
>
> **render 歸因與 preset（issue #57c/e）**：`/shots/{id}/render`、`/renders`、retake 的 body 新增可選 `preset`（≤256 字元，隨 render 記錄／retake 繼承）。`gen_render`／`GET /renders/{id}` 分開存**請求值**與**觀測／推導值**：請求欄位 `preset`、`checkpoint`、`lora`（`[{name, weight}]`，另有 `lora_specified` 區分省略與明示 `[]`）；觀測欄位 `observed_preset`、`observed_checkpoint`、`observed_lora`（`null` = 未知，`[]` = 已知無 LoRA）。**retake 只繼承請求值，不會把觀測到的 checkpoint 再送給引擎。** `tela` 0.5.20 真實 `/v1/videos` job 回應只有 `model`（checkpoint 檔名），**沒有** `preset`／`loras`：因此 checkpoint 可由回應補齊，但 `preset`／LoRA 必須由呼叫方在 request 提供，或由部署設定 `TELA_SERVE_PRESET`（別名 `TELA_PRESET`，可為 preset 檔絕對路徑、檔名或 `<data_root>/config/tela-presets/<檔名>`、`<data_root>/tools/tela/presets/<檔名>`）指向當前 serve 的 preset 檔，後端會解析其 `checkpoint=`／`lora=`（`lora=none` → `[]`）；**此設定只套用於 engine type `tela` 的 render**，且引擎回報的 checkpoint 與 preset 檔不一致時保留 `preset`／`lora` 為 `null` 並記 warning。兩者皆無時 sidecar `preset: null`、`lora: null` 表示**未知**（不是「沒用 LoRA」；明示 `lora: []` 才是 `[]`）。sidecar 另含 `requested_*`／`observed_*` 與 `attribution_source`（`request`／`engine`／`serve_preset`／`unknown`），job result 的 `attribution` 同步記錄。`preset` 是**歸因／CLI `--preset`**，不會切換正在跑的 `tela serve` 已載入 preset；HTTP serve 的 preset 固定在啟動參數，**切換 preset 需重啟 serve（ready 約 45–56 s；real smoke 實測 40.3–54.3 s）**。`tela serve` 啟動前可跑 `python -m app.engine.tela_preflight --preset <preset.txt> --models <dir>`（或 `--serve` 先過 preflight 再啟動）檢查模型族；不相容時明確列出 expected family `h3-tela`（有 `adaln_t_table`）與 actual family（如 `h3-comfy-ref2va-v2`：1035 tensors、`time_embedder`、無 `adaln_t_table`）；沒有 `checkpoint=` 的 preset（如內建 `anyflow2-t2va.txt`）只提示「未指定、無法核對」不判失敗。可用 Ref2VA preset 為 `config/tela-presets/m0-ref2va-pruned-int8.txt`（見 `docs/OPERATIONS-P-WORKBENCH.md` §6）。
>
> **`audio_mastering`（issue #58）**：完成屏障寫入的 `audio_mastering`（sidecar 與 job result 同一份）除既有欄位外，另記 `normalization_requested`（該次要求 linear／dynamic）、`final_lufs`、`final_true_peak_db`、`target_delta_lu`（= 目標 − 實測）、`target_locked`（是否落在目標 ±`TELA_AUDIO_TARGET_LOCK_LU`，預設 0.5 LU 內）與 `attempt_history[]`（每次 pass 的 requested／actual normalization type、套用目標、true-peak margin、實測 LUFS／TP、delta、within_tolerance、target_locked、accepted）。linear pass 若仍在 ±tolerance 內但距目標超過 0.5 LU，會以實測 delta 修正目標再跑（closed-loop）；預設 `max_attempts=3`，最後一次在需要時回落 dynamic（`linear=false`、不帶 measured_*）。
>
> **學習落地第二階段（本 PR）**：`/shots/{id}/render`、`/renders`、`/shots/{id}/retake` body 新增可選 `windowed`、`window_frames`（1..14404）、`window_overlap_frames`（預設 39）、`vram_gb`（>0..1024）。`tela` 引擎的 `type=video` 送件前會把 frames 自動 snap 到 `17k+5`（`TELA_FRAME_SNAP` 預設 on；`gen_render.frames` 與 job spec 用 effective frames；請求/有效值/`trim_extra_frames` 記於 sidecar/job result `frame_plan`）、寬高／`size` snap 到 32 倍數、執行 `tela_rules.validate_option_conflicts`（分窗 cfg=1／去 `prompt_neg`、cfg≤1 去 `guidance`/`slg`、Spectral/LiteCa、nvenc fallback、ControlNet 衝突）與 `plan_chained_extras`（`follow_up` descriptor）；衝突／非法窗口回 422（`controlnet_windowed_conflict`／`invalid_window_plan`／`frames_exceed_max` 等，details 含 `errors`/`warnings`/`message`）。選項修正記入 sidecar `option_validation`／`option_corrections`、job result 與 `engine.option_correction` 事件；引擎首次失敗命中 spectral／liteca／nvenc／video_codec／video_preset／first_frame 時 scheduler 以 `suggest_retry_without` 降級重試**一次**（`retry_downgrade` 記於 result/sidecar，事件 `engine.option_retry_downgrade`）。windowed 請求把 `window_frames`/`window_overlap` 送進 tela payload（`vram_gb` 不會送給引擎），窗口計畫記 sidecar `windowing`。**mock 引擎不 snap、行為不變**（frames=24 仍原樣通過）。`/engines/{id}/probe`（tela）回傳的 `capability.features` 會合併 `tela_caps` binary 特徵（`TELA_CAPS_PROBE` 預設 on），`capability.doctor.binary_probe` 含 `source`/`binary_path`/`cuda_version`/`cached`/`error`/`evidence`；doctor/HTTP 既有已知能力優先、`unknown` 才由 binary 證據升級；API key 照常去敏。sidecar 另可能出現 `path_aliasing`／`codepage_diagnostics`／`diagnosis`（1113 時）。
>
> **Windows 真機校準（本 PR）**：真 tela 0.5.20 的 `/v1/videos` **不接受** body 的 `lora`（即使 serve 加 `--allow-local-paths` 也回 `400 invalid_value: option 'lora' is not allowed over HTTP`；LoRA 只能由 serve 啟動 profile／preset 載入）。因此 `tela` 引擎的 HTTP 影片提交若請求帶 `lora`（`spec.lora`／`sampling.lora`／payload `lora`），會在送件前回 **422 `lora_not_allowed_over_http`**（details `errors[]` 內含 `option="lora"` 與改用 serve profile／preset 的 `hint`；engine adapter error_code 同名）；payload 永不包含 `lora`，`path_aliasing` 也不再對 HTTP lora 做 alias。CLI adapter 仍支援 `--lora`。Windows 上 serve／CLI／doctor **不 alias 可執行檔**（保留原 Unicode exe 路徑，避免 tela 找不到 bundled `assets/qwen2-tokenizer`／presets），其餘 models/preset/LoRA/ref/`TEMP`/cache/`--spill-dir`/`--tokenizer` 照常 alias（CLI path flags 支援分離與 `--flag=value` 兩種寫法）。CLI adapter 現在把 `sampling` 的 `size`/`width`/`height` 轉成 `--size/--width/--height`（同鍵以 `extra` 為準，與 payload 合併一致），無對應旗標的 sampling/extra 鍵記 `cli_option_ignored:<key>` note（`metadata.cli_option_notes`／`option_validation.notes`），不再靜默丟棄。
>
> **LoRA 歸因注意**：sidecar 的 `requested_lora: []` 只表示該次請求未指定 LoRA，**不代表** serve 啟動 profile／preset 沒有載入 LoRA；實際載入仍以引擎回報或 `serve_preset` 歸因為準（既有 `lora: []` 優先於引擎/preset 歸因的顯示缺口列後續 follow-up）。真機 b2b4a73 端到端 runner 因起後端時未設 `TELA_SERVE_PRESET`、引擎也未回報 preset，sidecar `attribution_source.lora/preset` 仍為 `unknown`（#11，屬後續歸因項，本 PR 未改）。

### 4.4 一鍵製作（`backend/app/production/router.py`）

| Method | Path | Scope | 說明 |
| --- | --- | --- | --- |
| POST | `/episodes/{episode_id}/produce` | produce\|admin | 一鍵流程 orchestrator（202；`dry_run=true` 回 200 計畫）；(k) |
| GET | `/productions/{production_id}` | read\|admin | production job 狀態、階段結果、handoff 待辦 |

- `ProduceRequest` 欄位：`until`（`validate`／`prompt_tasks`／`renders`／`reviews`／`cut_draft`／`assemble`／`subtitles`／`dialogue_check`／`full` 等）、`review`、`priority`、`expected_script_version`、`dry_run`、`auto_prompt`、`auto_vlm_shadow`、`strict`、`assemble_execute`、`subtitles_retime`、可選 `windowed`／`window_frames`／`window_overlap_frames`／`vram_gb`（指定時以 `pipeline.window_service.plan_prompt_windows(..., schema="h3")` 產生多窗 prompt，寫入 prompt_task `payload.windowing`／`validation.windowing`，stage `prompt_tasks.items[].windowing` 帶摘要；未指定時行為與舊版相同）。
- 階段：`validate` → `prompt_tasks`（`auto_prompt=true` 時以 deterministic local writer 自動撰寫並走正常租約／nonce／signature 提交）→ `renders`（預設 mock 引擎）→ `reviews`（自動 Q0／Q1／Q1a review＋pending Q2；`auto_vlm_shadow=true` 才附加影子 VLM）→ `cut_draft`（草稿 cut，不 freeze）→ `assemble`（預設 plan；`assemble_execute=true` 才真 ffmpeg，草稿 cut 會降級記錄）→ `subtitles` → `dialogue_check`，最後停在 `awaiting_human_review`。**不會**自動放行 Q2／Q3、不 freeze cut、不 deliver（回應 `not_implemented`／handoff 會列出）。

### 4.5 審核中心 Q0–Q3＋Q1a、VLM 影子、審計（`backend/app/reviews/routes.py`）

| Method | Path | Scope | 說明 |
| --- | --- | --- | --- |
| GET | `/reviews/queue` | read | 待審佇列（query `subject_type`／`gate`／`status`；依系列過濾） |
| POST | `/reviews` | review | 開立 `pending` 人審（`subject_type` `prompt`\|`render`\|`cut`、`subject_id`、`expected_version`、`gate` `Q0`–`Q3`／`Q1a`）(k)；body 帶 `verdict` 會 422（判定只能走 `/verdict`） |
| GET | `/reviews/{id}` | read | 單筆 review |
| POST | `/reviews/{id}/verdict` | review | 提交判定（`verdict`：`pass`／`fail`／`unsure`／`pass-flagged`；`expected_version` 需同時等於 review 列與 subject 目前版本；`reviewer` 必填；`agent_name`、`model_name`、`reason_code`、`tags`、`notes`、`confidence`、`evidence`）(K)；已決定／superseded／shadow 列不可再判（409 `already_decided`／`superseded_review`／`shadow_not_verdictable`／`review_not_pending`）；`subject_type`／`subject_id`／`gate` 若帶且不符回 409 `review_target_mismatch`；版本不符 409 `stale_version`；**自審**（同作者 agent 或同模型家族）回 403 `self_review_forbidden`；**Q2 權威判定必須人工**（Q2 帶 `model_name` 回 403 `human_review_required`） |
| POST | `/renders/{id}/vlm-review` | review | 觸發 **影子** VLM 預審（`provider`／`model`／`checklist`／`frames`／`context`）(k)；結果 `shadow=true`、`authoritative=false`，不改 Q2 佇列與判定；未配置回 503 `vlm_not_configured`、上游失敗 502／503；逾時回 503 `provider_unavailable`（`details.reason=provider_timeout`＋`call_id`，ledger 留 pending 供對帳） |
| GET | `/episodes/{ep}/audit-report` | read | 單集審計報告（由 reviews 擁有；delivery 只在路徑未被佔用時才掛自己的 audit route） |

- Gate 語意：`Q0` 擋渲染（來源憑證、`h3-prompt-writing`、12.25s 時間軸結構）；`Q3` 擋交付（`GATE_BLOCKS`／`GATE_BLOCKS_DELIVERY`）。`Q1` 影片技術檢查（ffprobe）、`Q1a` 音訊技術檢查（`app.audio.qa.check_audio_q1a`，需 ffprobe／ffmpeg）。
- 自動化：`reviews/automation.py` 在 render 成功後建立／重用 Q1、Q1a 與 pending Q2；`TELA_REVIEWS_AUTOMATION`（預設 on）控制自動建立，`TELA_REVIEWS_AUTO_VLM_SHADOW`（預設 off）控制是否自動附加影子 VLM。影子證據永不改 Q2 狀態。
- VLM 設定：優先 persisted `review.vlm` route，其次 `TELA_VLM_PROVIDER`＋`TELA_VLM_MODEL`（可選 `TELA_VLM_MODEL_SNAPSHOT`、`TELA_OLLAMA_URL`）；外部供應商需 `TELA_VLM_ALLOW_ONLINE=1` 且列入 `TELA_VLM_ALLOWED_PROVIDERS`（預設拒絕）。其他：`TELA_VLM_MAX_FRAMES`（預設 2）、`TELA_VLM_TIMEOUT`（600s）、`TELA_VLM_KEEP_ALIVE`（`5m`）、`TELA_VLM_BASE_URL`、`TELA_VLM_API_KEY_ENV`（預設 `TELA_VLM_API_KEY`）。預設 600s／2 幀依 gpu-host 真機實測調整（純預設冷啟動 50.081s／熱啟動 47.668s 均 200；route 有 `timeout` 時優先於 env；本機可用 env 調 1–2 幀／600–900s）；`TELA_VLM_MODEL_SNAPSHOT` 對 Ollama 建議留空（回傳的 snapshot 是模型 tag `qwen3-vl:8b`，非 digest）。**本 PR 起** Ollama VLM provider 會透傳 `think`／`options`（`TELA_VLM_THINK`／`TELA_VLM_OPTIONS`／`TELA_VLM_TEMPERATURE`／`_NUM_PREDICT`／`_NUM_CTX`… 與 `TELA_VLM_RETRIES`／`_RETRY_BACKOFF`，未設時 fallback `TELA_OLLAMA_*`）；`think` 只在非 None（env 有設）時送出，避免不支援 thinking 的模型收到 `think=false` 被拒；`OllamaProvider` 的 `think`／`options`／逾時重試見 §4.3／§5。
- 真機補充：real smoke 已用 `OllamaProvider.chat(messages, "qwen3-vl:8b", frames=[512x512 PNG])` 直連本地 Ollama 成功（166.99s、usage 1045/372、描述正確；chat 12.98s）；**2026-12-21 已於 gpu-host 以隔離 data root＋`POST /renders/{id}/vlm-review` 對真實 Ollie 成片（`r_b61a84a5b873`）跑通真 Ollama `qwen3-vl:8b` 影子複核**：純預設配置（不設 timeout/max_frames，600s／2 幀）冷啟動 50.081s、熱啟動 47.668s 均 200（6 檢查、usage 2296/3713 與 2296/5795）；另 env 顯式 2 幀 27.258s（6/6 pass、confidence 0.9417）、`review.vlm` route 1 幀 6.719s（6/6 pass，不能與 2 幀直接比速度）；影子列 `status=shadow`／`mode=vlm_shadow`／`authoritative=false`，pending Q2 未動、對 shadow verdict 回 409 `shadow_not_verdictable`、同 key 重播 0.061s 不重打模型；空白幀、逾時、無配置 503、缺片／缺幀與 usage ledger 皆已驗證（詳見 [`VLM_REVIEW_REAL_RUN.md`](VLM_REVIEW_REAL_RUN.md)）；線上 VLM 真 key 仍未驗證。

### 4.6 剪輯／後期／交付（`backend/app/delivery/routes.py`）

| Method | Path | Scope | 說明 |
| --- | --- | --- | --- |
| GET | `/episodes/{ep}/cuts` | read | cuts 清單（含 frozen、摘要） |
| POST | `/episodes/{ep}/cuts` | produce | 建立 cut（`render_ids`、`tracks`、`clips`／`trim`、`intro`／`outro`、`note`；剪輯效果：`clips[].speed`（0.25–4）／`preserve_pitch`、`transitions[]`、`overlays[]`、`video_effects`）(k) |
| PATCH | `/cuts/{id}` | produce | 編輯 cut（`expected_version`；可更新上述 clips 效果／`transitions`／`overlays`／`video_effects`；409 `stale_version`／`cut_frozen`）(k) |
| POST | `/cuts/{id}/approve` | produce\|review | 核准／凍結 cut（`expected_version`；409 `cut_frozen`；422 `empty_cut`）(k) |
| POST | `/cuts/{id}/impact` | read | 乾跑變更影響（`change_type` `first_frame`／`render`／`track`；回 clips／subtitles／audio／assemble／final） |
| GET | `/episodes/{ep}/tracks` | read | episode 音軌 lanes（native／dialogue／music／sfx） |
| PATCH | `/episodes/{ep}/tracks` | produce | 更新 tracks（`expected_version`、`tracks`；回 `stale_cuts`／`updated_drafts`；422 `invalid_track`）(k) |
| POST | `/episodes/{ep}/assemble` | produce | 建立 assemble 計畫或執行 ffmpeg（`execute`、`strict`、`cut_id`、`retry_job_id`、`required_tracks`、`priority`；409 `stale_tracks`／`cut_not_frozen`；422 `missing_track`；套用 timeline 的轉場／速度／overlay／video_effects，回應含 `effects` 摘要；`execute=true` 前檢查 overlay 檔案，缺檔 `overlay_missing`／無法解碼 `overlay_not_decodable`，`strict` 轉 422 `assemble_preflight_failed`）(k) |
| POST | `/episodes/{ep}/subtitles` | produce | 產生 SRT／ASS（`retime`、`orientation`、`snap_to_frame`、`burn_in`、`safe_area`、`font_*`、`lines`／`script`／`transcript`；Whisper 重對齊可選）(k) |
| POST | `/episodes/{ep}/dialogue-check` | read\|produce | 台詞核對（只標疑點、`auto_reject=false`；無 transcript 來源時回 **422 `transcriber_unavailable`**（非 500、不偽造），帶 `transcript` 或注入 Whisper 時回 `clean`／`flagged` flags）(k) |
| GET | `/delivery-templates` | read | 交付模板目錄：`count`、`templates[]`（`default` 1376×768、`1080p` 1920×1080、`4k` 3840×2160、`vertical_1080` 1080×1920；含 `aliases`／`fit`（`auto`）／`effective_fit_preview`／`video`／`audio`／`filter`／`generation` 32 倍數映射與 `auto_fit`）、`configured_default`（`Settings.delivery_template`） |
| POST | `/episodes/{ep}/deliver` | produce | 交付（`gates` 固定四個：`cut_frozen`、`tracks_fresh`、`q3_review`、`audio_license`；`checks`：`materialization`、`video_deliverables`、`stems`、`checksums`，有指定模板時多 `template`；`mode=auto|strict`、`force_reassemble`、`burn_in`、`include_stems`、`note`、**`template`**（id 或別名，預設取 `Settings.delivery_template`／`TELA_DELIVERY_TEMPLATE`，`null` 維持原解析度）、**`fps`**（1–240，覆寫模板 fps）、**`fit`**（`auto\|pad\|crop\|stretch`，覆寫模板 fit；`auto` 依來源比例差 ≤2% 用 crop、否則 pad）；未知模板或無模板卻給 `fps`／`fit` 回 422 `invalid_input`（`fields=["template"]`）；模板與字幕燒錄為**同一 ffmpeg 單次編碼**：`-vf "<template filter>,ass='adapted.ass'"`，ASS `PlayResX/Y` 與字級／邊界改寫到目標尺寸（`burn_in.template_adapted_ass`），`full_nosubs` 只套模板；音訊 `-c:a copy` 保持 -16 LUFS 母帶；`full_subs`／`full_nosubs` 都會 ffprobe 驗尺寸（`delivery_template.outputs`），`strict` 不符回 409（reason `template_output_dimensions_mismatch`、`phase=template`），`auto` 只加 warning；模板轉換失敗回 409 `delivery_gate_failed`（reason `template_transform_failed`、`phase=template`）；回應／manifest／audit 含 `delivery_template`（`requested`／`applied`／`verified`／`effective_fit`／`actual`／`outputs`／`commands` 等）；`audio_license` gate detail 含 `assets_checked`／`referenced_assets_checked`／`assets_table_rows`／`skipped_no_assets`／`audio_expected`／`audio_expected_reason`；`mode=strict` 只對 `dialogue`／`music`／`sfx` lane（及 `external_dub` 預期對白）強制授權核驗：有這些 lane 但 cut 引用的 `audio_asset` 檢查 0 筆（表 0 行或 track asset 未註冊）→ 409（reason `license_skipped_no_assets`；部分已檢查但有非 native lane 未註冊則 `license_asset_unregistered`）；native-only 或無 lane 的 `native`／`native_music_off` 集（原生 H3 音軌沒有 `audio_asset` 登記路徑）以 `audio_expected_reason="native_engine_audio"`＋`skipped_no_assets=true`＋note 通過；episode-linked 資產只計入 `assets_checked`、不計入 `referenced_assets_checked`；`mode=auto` 維持 0 筆通過但明示 `skipped_no_assets=true`；失敗回 409 `delivery_gate_failed` 含 gates／checks／reasons；`mode=strict` 且 `burn_in=true` 但燒錄失敗（如無 libass）回 409（`phase=burn_in`），`mode=auto` 才降級為 sidecar＋未燒錄影片；同一 cut 版本重播回執時比對請求參數（`mode`／`burn_in`／`include_stems`／`force_reassemble`／`note`／`template`／`fps`／`fit`），不一致回 409 `delivery_params_mismatch`（模板別名正規化後相同視為相同；舊回執缺新 key 視為 `null`；`template` 記有效預設值，故改動伺服器預設會刻意讓舊回執 mismatch），`mode=strict` 亦不會重播 degraded 回執（回 409）；回應含公開 `resolve_bridge` 狀態／`last_receipt` 與 `webhook` 通知回執（失敗寫 outbox 並回 `outbox_id`））(k) |
| GET | `/episodes/{ep}/resolve-export` | read | DaVinci Resolve 精修包：`format=fcpxml|edl`、`force`；回 content、validation checks、relink、checksums；`resolve_bridge` 區塊為公開狀態（`available`／`available_needs_resolve`／`unavailable`、`script`、`installed`、`verified`、`last_receipt`；`verified` 以目前 export sha256 對齊）；**轉場**：`format=fcpxml` 時全部 12 種 xfade 型別映射到 FCP 內建 transition（`fade`／`dissolve`→Cross Dissolve（Resolve 21.2.0.5 真機驗過）、`fadeblack`／`fadewhite`→Fade To Color、`wipe*`／`smooth*`→Wipe、`slide*`→Slide；後三類為 `mapping="closest_builtin"`、`verified_in_nle=false`，參數不編碼），任一模擬缺失/未知型別即整體回近似佈局並列 `unsupported_types`；`format=edl` 時 dissolve 類（`fade`／`dissolve`／`fadeblack`／`fadewhite`）以**標準 CMX 3600 兩行事件**輸出（同一事件號：outgoing clip 零長度 `C` from 行 + incoming clip `D NNN` to 行；`* FROM CLIP NAME:`／`* TO CLIP NAME:`，兩行 record-in 同為 transition offset、record 連續；`* EFFECT NAME:` 註解；`export_layout="edl_dissolves"`；`fade`／`dissolve` mapping=`cmx3600_dissolve`，`fadeblack`／`fadewhite` 顏色過渡以普通 dissolve 近似、mapping=`approximate_dissolve`）；**EDL dissolve 尚未在 Resolve／Premiere／Avid 真機匯入驗證（`nle_import_verified=false`，可能被某些解析器當 cut）**；wipe／slide 在 EDL 無忠實映射仍近似回退；`transition_export` 帶 `format`／`mode`（`fcpxml_transition`／`edl_dissolve`／`approximate_hard_cut`／`none`）／`video_transitions_exported`／`nle_import_verified`（只有全部已驗 effect 才 true）／`nle_import_verified_effects`／`nle_unverified_effects`／`edl_dissolve_exported`／`edl_standard`／`mappings[]`（type/effect_name/effect_uid/mapping/verified_in_nle/note）／`unsupported_types`／`count`；速度／overlay／video_effects（或 EDL transition 幀數 >999）仍採近似 hard-cut 1x 順序佈局（`export_layout="approximate_hard_cut_1x"`、`effects_not_exported[]`、`warning`）；`layout_version=3` 快取失效；overlay／video_effects 不在此階段渲染 |
| POST | `/episodes/{ep}/resolve-bridge` | produce | 推送 FCPXML／EDL 到 DaVinci Resolve 並寫回回執：body `format=fcpxml|edl`（預設 `fcpxml`）、`force`、`cut_id`、`project_name`／`timeline_name`（`^[\w .\-()]+$`、≤120、不以 `-` 開頭）、`include_subtitles`（預設 true，使用該 cut 的 SRT artifact）、`srt_path`（**限本集 output root**）、`include_subtitle_track`、`launch_nogui`、`stop_resolve`、`delete_project`（**只刪本次新建且名稱相符的專案**，既有專案只 warning）；支援 `Idempotency-Key`（重播回 `idempotent_replay=true`、不重跑 Resolve／不新增 artifact／事件／不重送 webhook；同 key 不同 body 409 `idempotency_conflict`）、同 data_root 進程內鎖＋跨進程檔案鎖（`<data_root>/temp/resolve-bridge/bridge.lock`；並發回 409 `resolve_bridge_busy`）；receipt `ok` 代表流程完成、`verified` 只依 `verification.checks`（`expected_frames_provided`／`frame_count_matches`／`project_saved`／`subtitle_import_ok`／`subtitles_content_imported`），不符時（含 SRT 被 rollback 未真正匯入，`subtitles_imported=false`）降級 `status=pushed_unverified`、`verified=false`（artifact metadata 同步）；回應只含去路徑化摘要（無 `install_dir`／`script_path`／`receipt_path`），失敗回 503 `resolve_bridge_unavailable`（`resolve_not_running`／`resolve_not_installed`／`resolve_script_api_missing`）、504 `resolve_bridge_timeout`、502 `resolve_bridge_failed`，`details` 只含 `bridge_error`／redacted `message`／`hint`／`returncode`／`timed_out`；未安裝／未設定時 `resolve_bridge.status=available_needs_resolve`（不謊稱已驗證）。**狀態取值變更**：`planned` 已由 `available`／`available_needs_resolve`／`unavailable` 取代 |
| GET | `/webhooks/outbox` | read | Webhook 失敗／blocked／sending outbox 清單（query `status`／`episode_id`／`limit`；**series-scoped**：JOIN episode 依 token `user.check`／`series_scope` 過濾，指定 `episode_id` 先驗 episode 權限；回 `id`／`event`／`status`／`attempts`／`last_status_code`／`last_error`／`receipt`／時間，不含 secret） |
| POST | `/webhooks/outbox/{outbox_id}/resend` | produce | 重送指定 outbox webhook（**series-scoped**：以 `episode_row(..., user)` 檢查；payload 保留原 `id`／事件 `timestamp`，但每次發送以當下時間重簽 `t`／`X-Tela-Timestamp`）；以原子 claim 將狀態 failed/blocked→`sending`，並發重送回 409 `webhook_resend_in_progress`；成功更新為 `delivered`，已 delivered 回 409 `webhook_already_delivered` |
| GET | `/webhooks` | admin（限本機） | 受管理 webhook 訂閱清單（query `enabled`／`event`／`limit`）；回 `{count, items[], legacy{configured,events,signed,host,allow_online,allowed_hosts}}`；`items` 只含 `secret_present`／`secret_masked`，永不回 secret；`legacy` 為既有 env／YAML webhook 摘要（共存） |
| POST | `/webhooks` | admin（限本機） | 建立訂閱（201；body `name`、`url`、`events`（預設 `["episode.delivered"]`；支援 `episode.delivered`／`resolve_bridge.completed`／`report.daily`／`*`）、`description`、`enabled`；`extra=forbid`）；URL 以既有 `check_webhook_target` 政策驗證（預設只允許 loopback／私網或 `TELA_WEBHOOK_ALLOWED_HOSTS`；公開需 `TELA_WEBHOOK_ALLOW_ONLINE=1`；非法／帳密／scheme 回 422 `webhook_target_not_allowed`）；伺服器產生 `whsec_...` secret，**只在建立回應回傳一次**（`secret`、`secret_returned_once=true`）；不寫 Idempotency 避免明文 secret 進快取；寫 `webhook.subscription.created` 事件 |
| GET | `/webhooks/{webhook_id}` | admin（限本機） | 單一訂閱（不含 secret；404 `webhook_not_found`） |
| PATCH | `/webhooks/{webhook_id}` | admin（限本機） | 更新 `name`／`url`（重新驗證）／`events`／`description`／`enabled`；`rotate_secret=true` 產生新 secret 並只回一次（回應帶 `secret`／`secret_returned_once=true`；舊 secret 立即失效）；寫 `webhook.subscription.updated` |
| DELETE | `/webhooks/{webhook_id}` | admin（限本機） | 刪除訂閱與其 delivery 回執（回 `{deleted:true,id}`；404 `webhook_not_found`）；寫 `webhook.subscription.deleted` |
| POST | `/webhooks/{webhook_id}/test` | admin（限本機） | 立即測試送出（`event=webhook.test`、schema `tela.webhook.test.v1`；不受訂閱事件過濾／enabled 限制；仍套用 URL 政策、timeout／retry／backoff、HMAC `X-Tela-Signature` 與 `X-Tela-Subscription`）；回 `{webhook_id,event,webhook{status,delivered,attempts,...},delivery_id,subscription}`；delivered／failed／blocked 都寫 `webhook_delivery` 並更新 `last_*`；不含 secret |
| GET | `/webhooks/{webhook_id}/deliveries` | admin（限本機） | 訂閱的 delivery 回執歷史（`limit` 1–200 預設 50；回 `receipt` 摘要、status、attempts、duration、error、trigger；不含 secret／payload 原文） |
| GET | `/episodes/{ep}/artifacts` | read | 集數 artifacts 清單（`kind` 篩選） |
| GET | `/episodes/{ep}/artifacts/{artifact_id}` | read | artifact metadata |
| GET | `/episodes/{ep}/artifacts/{artifact_id}/content` | read | artifact 內容（唯讀串流；需 Authorization） |
| DELETE | `/artifacts/{id}`（別名 `DELETE /episodes/{ep}/artifacts/{artifact_id}`；nested 需 artifact 屬於 URL 的 episode，否則 404） | produce\|admin | 軟刪除 `delivery_artifact`（`deleted_at`／`deleted_by`；metadata 保留供審計），**先提交 DB 交易再在交易外 unlink** `data_root` 內檔案（回 `reclaimed_bytes`／`file_deleted`；提交失敗不刪檔）；**in-flight guard**：任何非終止 `production_job`（同 episode 或 request/result 含 artifact id）、`production_stage`（pending 屬 active job 或 running）、core `job`（target=artifact/episode）、`gen_job`（含 `parked`）參照 → 409 `artifact_in_use`、`details.reason=active_job`、`active_jobs[]`，**預設即使 admin force 也阻擋**；**admin 專用 `?force=true&force_unblock=true&unblock_reason=...`**（缺 force／reason → 422；非 admin 403 `force_unblock_requires_admin`）只取消回報的 active job references（`production_job` 會取消**整條 production 及其所有未終態 stage**、core `job`、`gen_job` 以 `Job.from_dict/evolve/to_dict` 重寫並同步 `data_json.version`／mirror `job`／render／`job.failed` 事件；reason 合併寫入 job row（`old | reason` 截 500 字））並回應／事件含 `unblocked_jobs[]`（含 `source=gen_job_mirror` 的 core `job` 鏡像取消）／`unblock_reason`；被 delivery receipt／webhook outbox／review evidence／其他 active artifact 參照回 409 `artifact_in_use`（`details.references[]`）；`?cascade=true`（produce\|admin）一併軟刪／刪檔其相依 artifact（export↔relink↔checksums）；`?force=true` 僅 admin（否則 403 `force_requires_admin`）可強制刪除 receipt 參照的 artifact（receipt 不可變不改寫、回 `references_at_force`／`warning`）；**purge 前以新連線重查共享路徑**（新 active artifact／render 指向同一 target → `reason=shared_at_purge`、不 unlink）；共享路徑（相對／絕對統一 resolve 後比較）或 `data_root` 外（含 symlink escape）檔案不 unlink；series_id=None 的孤兒只有不受 series 限制 token 可刪（受限 token 403）；`GET artifacts`／`/assets` 不再列出；重複刪除回 200 `already_deleted=true` |
| GET | `/episodes/{ep}/delivery-audit` | read | 交付審計（delivery 版） |
| GET | `/episodes/{ep}/audit-report` | read | 由 reviews router 提供（見 §4.5；delivery 的 `audit_router` 僅在路徑未被佔用時掛載，實際不重複） |

- 交付物：`full_subs`、`full_nosubs`、`srt`、`ass`、`stems`、`manifest`、`checksums`、`audit_report` 等（依可用素材與設定；`include_stems=false` 時不輸出 `stems/`、`deliverables.stems=[]`，checksums 也不列 stems，但 `stems` check 仍會回報缺失 lane 的 `lane_issues`，strict 下 lane 缺 stem 仍會 409）；`note` 會寫入 response／manifest／audit_report.delivery／事件，`request_params` 記錄請求選項供回執比對。`audio_license` gate 在 `mode=strict` 下只對 `dialogue`／`music`／`sfx` lane（及 `external_dub` 預期對白）強制核驗：有這些 lane 但 cut 引用的資產檢查 0 筆回 409（`license_skipped_no_assets`），有非 native lane 未註冊回 409（`license_asset_unregistered`）；native-only（或無 lane 的 `native`／`native_music_off`）以 `skipped_no_assets=true`＋`audio_expected_reason="native_engine_audio"`＋note 通過（原生 H3 音軌無 `audio_asset` 登記路徑）；`mode=auto` 保持舊的 0 筆通過契約並標 `skipped_no_assets=true`。`referenced_assets_checked` 只算 cut lane 引用資產，episode-linked `audio_asset` 只計入 `assets_checked` 且 note 會標明。ffmpeg 無 libass 時 `mode=auto` 不燒錄字幕，`materialization.burn_in.reason="subtitle_burn_in_unsupported"`，`full_subs` 為 sidecar 字幕＋複製影片並在回應標明；`mode=strict` 且要求 `burn_in=true` 時燒錄失敗回 409 `delivery_gate_failed`（`phase=burn_in`）。`mode=auto` 僅在媒體存在但無法解碼時降級 placeholder（`degraded: true`）；缺檔／tracks 過期／assemble 失敗為硬錯誤。`checksums.verification` 與 `/delivery-audit` 的 `checksum_verification` 會重算所有已交付檔案（含真正的 stem WAV、manifest、checksums；正常交付時 `checked == len(checksums.files)`）；PR 之前的舊回執若缺 `sha256`（例如舊的 manifest／checksums 條目）會列入 `unverifiable`（`verifiable=false`、`matches=null`），不計入 `drift`，`ok` 仍為 true。`subtitles` 回應的 `burn_in` 只是設定與 ffmpeg 命令模板（`ffmpeg_burn_command`／`source_video`／`output_video` 為模板路徑），實際燒錄在 deliver materialization 產生 `deliverables.full_subs`。
- 字幕／台詞核對的 ASR 來源優先序：request body `transcript` → `app.state.whisper`／`app.state.transcriber` → `TELA_WHISPER_CMD`（外部 CLI；`TELA_WHISPER_TIMEOUT` 預設 900s）；皆無時明確回報無 transcript 來源（dialogue-check 422 `transcriber_unavailable`，provider 執行失敗 503 `transcriber_failed`）。`TELA_WHISPER_CMD` 是**指令字串模板**（Windows 用 `shlex` 非 POSIX 切詞，含空白的路徑用雙引號；**不是 JSON argv**），支援 `{audio}`／`{language}`／`{out}` placeholder（無任何 `{...}` 時音檔路徑自動接在最後），stdout 或 `<audio 目錄>/.whisper_out/<stem>.json|.srt|.txt` 皆可作為轉寫輸出。gpu-host 已驗證配置：`<comfyui-root>\ComfyUI-Installs\ComfyUI\ComfyUI\.venv\Scripts\python.exe "<tela-root>\app\scripts\adapters\whisper_faster.py" --model small.en --audio {audio}`（離線 faster-whisper CT2，模型在 `D:\T8\hf\hub`，見 [`ASR_AND_VOICE_REPORT.md`](ASR_AND_VOICE_REPORT.md) §2）。ffmpeg 二進位搜尋：`TELA_FFMPEG`／`TELA_FFPROBE` → PATH → P: 工具目錄。
- **Resolve Bridge 設定**：`TELA_RESOLVE_INSTALL_DIR`（未設時自動探測 Windows 標準路徑與 `X:\app\Blackmagic Design\DaVinci Resolve`，探測結果有快取）、`TELA_RESOLVE_PYTHON`（預設 bundled `ResolvePython.exe`）、`RESOLVE_SCRIPT_API`／`RESOLVE_SCRIPT_LIB`、`TELA_RESOLVE_BRIDGE_CMD`（argv JSON 或 template，placeholder `{script}`／`{export}`／`{format}`／`{project}`／`{timeline}`／`{receipt}` 等；不要包 shell，名稱已白名單）、`TELA_RESOLVE_BRIDGE_TIMEOUT`（預設 180s、1–600）。`scripts/resolve/resolve_bridge.py` 支援 `--probe`、`--launch-nogui`、`--stop-resolve`、`--delete-project`（僅刪新建專案）、`--export-project`、`--subtitle`、`--include-subtitle-track`、`--receipt`；回執 schema `tela.resolve_bridge.receipt.v1`，含 `ok`／`verified`／`status`（`pushed`／`pushed_unverified`）與 `verification.checks`。`resolve-export` 的 `verified` 以目前 export sha256 比對 `last_receipt.export_sha256`；`deliver` 取 `fcpxml` 最新匯出 sha 對帳（無匯出／sha 不符 → `verified=false`、`last_receipt=null`）。Resolve 21.2 scripting 匯入 SRT 會把 cues 附加在 timeline 末端，bridge 會 rollback 並只加空字幕軌；rollback 失敗或要求 SRT 但內容被 rollback 時 `subtitles_content_imported=false`、`subtitles_imported=false`、`verified=false`（`pushed_unverified`；見 [`RESOLVE_BRIDGE_AND_WEBHOOK.md`](RESOLVE_BRIDGE_AND_WEBHOOK.md)）。bridge 鎖為進程內＋`<data_root>/temp/resolve-bridge/bridge.lock` 檔案鎖。gpu-host（Resolve Studio 21.2.0.5，`A:\app\Blackmagic Design\DaVinci Resolve`）已以 `-nogui` 完成 Ollie FCPXML 294 幀真機匯入與 receipt 寫回。
- **交付 Webhook**：env（或 YAML `adapters:`）`TELA_WEBHOOK_URL`、`TELA_WEBHOOK_EVENTS`（預設 `episode.delivered`，另有 `resolve_bridge.completed`／`report.daily`，`*` 全部）、`TELA_WEBHOOK_SECRET`（選填 HMAC-SHA256，不入日誌／receipt）、`TELA_WEBHOOK_TIMEOUT`（5s）、`TELA_WEBHOOK_RETRIES`（2）、`TELA_WEBHOOK_BACKOFF_SEC`（0.5）、`TELA_WEBHOOK_MAX_TOTAL_SEC`（預設 10s，限制同步請求總耗時）、`TELA_WEBHOOK_ALLOWED_HOSTS`、`TELA_WEBHOOK_ALLOW_ONLINE`（預設只允許 loopback／私網或 allowlist，不跟隨 redirect；`ALLOW_ONLINE=1` 時先 DNS 解析並拒絕任何 private／loopback／link-local／reserved 解析結果，解析失敗也拒絕）。`episode.delivered` payload 帶 `schema`／`event`／`id`（delivery_id）／`webhook_event_id`／`timestamp`／`episode{id,series_id}`／`delivery` 摘要（delivery_id、version、cut、mode、degraded、request_params、video、deliverables、checksums、gates、warnings）／`audit`；`resolve_bridge.completed` 用 `receipt_artifact_id` 作 `id`。有 secret 時 header `X-Tela-Signature: t=<send_time>,v1=<HMAC-SHA256(secret, "<send_time>." + raw body)>`（`send_time` = `X-Tela-Timestamp` = 當次發送時間 `now_iso()`，resend 會重新簽章；payload `timestamp` 保留事件原始時間）；接收端比對 header `t` 用 `hmac.compare_digest` 驗證並建議 5 分鐘時間窗（範例見 [`RESOLVE_BRIDGE_AND_WEBHOOK.md`](RESOLVE_BRIDGE_AND_WEBHOOK.md)）。`ALLOW_ONLINE` 的 DNS 檢查與連線之間仍有 TOCTOU，嚴格場景請用 allowlist。失敗重試 408／429／5xx／timeout／網路錯誤（指數退避，受總時間預算限制），其他 4xx 不重試；deliver／bridge 回應 `webhook` receipt 含 `status`（`delivered`／`failed`／`blocked`／`event_not_subscribed`／`not_configured`／`skipped_replay`）、`attempts`、`attempt_count`、`status_code`、`duration_ms`、`budget_exhausted`、`outbox_id`；失敗／blocked 寫入 `webhook_outbox`，可經 `GET /webhooks/outbox`＋`POST /webhooks/outbox/{id}/resend` 補送（兩者 series-scoped；resend 原子 claim `sending`，並發回 409 `webhook_resend_in_progress`）；idempotent replay 不重送；webhook 失敗不影響 deliver 200。詳見 [`RESOLVE_BRIDGE_AND_WEBHOOK.md`](RESOLVE_BRIDGE_AND_WEBHOOK.md)。
- **受管理 Webhook 訂閱管理（本 PR）**：`GET/POST /webhooks`、`GET/PATCH/DELETE /webhooks/{id}`、`POST /webhooks/{id}/test`、`GET /webhooks/{id}/deliveries`（皆 admin、限本機）。與 legacy env／YAML 並存：deliver／resolve-bridge 回應保留 `webhook`（legacy receipt）並新增 `webhooks`（managed summary：attempted／delivered／failed／blocked／subscriptions[]）；`episode.delivered`／`resolve_bridge.completed`／`report.daily` 皆可訂閱（或 `*`）；每訂閱獨立 `whsec_...` secret（只回一次、列表只回 `secret_masked`、PATCH `rotate_secret` 輪換），使用與 legacy 相同 allowed_hosts／allow_online／timeout／retries／backoff／total budget 與簽章格式（多 `X-Tela-Subscription`）；每次送出寫 `webhook_delivery`（status／attempts／duration／error／trigger）並更新訂閱 `last_*`；secret 不入 log／receipt／delivery 歷史。DB 表 `webhook_subscription`／`webhook_delivery`（`delivery/migrations.py`）。
- **每日營運報表（本 PR）**：`GET /system/reports/daily`（read\|admin）／`POST /system/reports:daily`（admin）＋CLI `python -m app.library.reports --data-root <root> --day YYYY-MM-DD --push`；摘要包含當日 UTC renders／jobs／QA(reviews)／deliveries／failures／disk／gpu／gpu_leases／backups（缺表／無資料回 0 或 unknown，不偽造；live 快照欄位標 `snapshot_at`／`snapshot_is_current_day`，頂層 `snapshot`），`ops_daily_report` 存最新版（`revision` 遞增；補算過去日期保留既有 snapshot 欄位並標 `snapshot.preserved=true`）；POST `push=true` 以 `report.daily` 事件推送 legacy env webhook 與受管理訂閱（payload `tela.webhook.daily_report.v1`，**推送版 failures error／路徑／URL／token 全脫敏截斷，備份／磁碟 path 只留 basename，`redaction.applied=true`**；本地存檔保留完整診斷）；GET 無存檔／`refresh=true` 只即時計算不寫 DB。CLI 不自動註冊主機排程（由維運以 Task Scheduler／cron 呼叫）。
- **GPU 租約申請／釋放（本 PR；复核修正）**：`POST /gpu/leases`／`DELETE /gpu/leases/{lease_id}`（produce\|train\|admin；`exclusive` 或 train/training 僅 train／admin）；與 generation／訓練共用 core `GpuLeaseManager`（scheduler 會看到租約），**per-lease TTL**（`GpuLeaseManager.acquire(req, ttl=...)`、heartbeat 用 grant 自己的 TTL，絕不改 `manager.ttl` 全域預設；draining 固定 manager 預設 TTL）；公開 `gl_...` handle 與 DB `lease_token` 分離，bridge／legacy 行改用獨立 public id 或序列化 hash 遮蔽，API 永不回 token；`ttl_sec` 1–3600 預設 60（到期由 manager reap／列表 `expired` 推算）；`gpu_lease.origin`／`owner`（library migration `0003_gpu_lease_origin`）區分 HTTP 與 bridge／training，DELETE 只允許 HTTP 租約的 owner 或 admin，其他一律 403 `gpu_lease_not_releasable`／`gpu_lease_forbidden`；寫 `gpu.lease.acquired`／`gpu.lease.released` 審計事件。

### 4.6.1 剪輯效果與交付模板（本分支）

細節、範例與限制見 [`EDITING_EFFECTS_AND_TEMPLATES.md`](EDITING_EFFECTS_AND_TEMPLATES.md)。摘要：

- **交付模板**：`default`（1376×768，別名 `1376x768`／`16:9`／`16x9`；不再別名 `source`/`original`，原樣交付用 `template=null`）、`1080p`（1920×1080）、`4k`（3840×2160）、`vertical_1080`（9:16，1080×1920）；別名 `fhd`／`2160p`／`9:16`／`1080x1920` 等。交付側 `fit=auto`（預設：來源／目標比例差 ≤2% 用 `crop` 避免細黑邊，否則 `pad`；直式 16:9→9:16 建議明示 `fit=crop`）／`pad`／`crop`／`stretch`、可選 `fps`、libx264 碼率（1080p／9:16 8 Mbps、4K 35 Mbps；`default` CRF 18）、音訊 `-c:a copy`（保持 -16 LUFS／≤ -1 dBTP）。模板＋字幕為**單次編碼**：先 scale/crop 再以改寫過 `PlayResX/Y` 與字級／邊界的 ASS 燒錄（`-vf "<template>,ass=..."`），`full_subs`／`full_nosubs` 都驗尺寸；`delivery_template` 記於回應／manifest／audit，`template.applied=false` 只會出現在 degraded placeholder（`reason="degraded_placeholder"`）；轉換失敗 409。`Settings.delivery_template` 在啟動時驗證（非法值直接載入失敗；空字串視為 `null`）。tela 生成側 32 倍數映射：1080×1920→`1088×1920`、1920×1080→`1920×1088`、3840×2160→`3840×2176`（ceil；`generation` 欄位列 `delta_px`、`auto_fit=crop` 與 `strategy=crop_or_scale`）。
- **轉場**：`transitions[]`（與主 clips 邊界對齊，第 i 項為 clip i→i+1）型別 `cut`／`fade`／`fadeblack`／`fadewhite`／`wipeleft`／`wiperight`／`wipeup`／`wipedown`／`slideleft`／`slideright`／`dissolve`／`smoothleft`／`smoothright`（別名 `crossfade`、`wipe` 等）；`duration_frames` 以 timeline fps 計，重疊會縮短總時長／placements／字幕 retime；只作用在主 clips 邊界（bookend 維持硬切）；未知型別或重疊超出片段回 422 `invalid_timeline`。
- **速度**：`clips[].speed`（0.25–4）＋`preserve_pitch`（預設 true 用 `aresample=R,atempo`；false 用 `aresample=R,asetrate=R*s,aresample=R` 變調，修正 44.1k 來源 A/V 漂移）；`effective_frames / speed` 必須為整數輸出幀（否則 422 `invalid_timeline`）；片段時長、淡入淡出、字幕重對齊、輸出幀數都按速度換算。
- **畫中畫／水印**：`overlays[]`（`kind=watermark|pip`、`path`（必須在 `data_root` 內，否則 422 `invalid_path`）、`position=top_left|top_right|bottom_left|bottom_right|center`、`width_pct`（相對主畫面寬）、`margin_px`、`opacity`、`start_sec`／`end_sec`（`start_sec` 必須 < timeline 時長）、可選 `x_px`／`y_px`（必須小於系列寬高））；水印以 `-loop 1` 讀圖，PiP 影片無聲（短於窗口時預設重複最後一幀 `eof_action=repeat`）；`scale2ref` + `overlay enable='between(t,start,end)'`；缺檔／壞檔／無影像串流（純音檔）在 assemble preflight 以 `overlay_missing`／`overlay_not_decodable` 回報（deliver 視為硬 code）。
- **畫面修飾**：`video_effects`（`sharpen` 0–1.5 → `unsharp`；`brightness` -1–1、`contrast` 0.1–3、`saturation` 0–3、`gamma` 0.1–10 → `eq`）；全預設值為 no-op。
- **測試**：`backend/tests/test_delivery_templates.py`、`backend/tests/test_delivery_effects.py`、`backend/tests/test_delivery_resolve_export.py`（含真實 ffmpeg 1080p auto-crop／9:16／4K 0.25s 短片、音訊 packet hash 驗 copy、44.1k 2x 變調 A/V 同步、轉場＋2x 速度＋水印＋PiP＋unsharp/eq 的真實 assemble、resolve-export 特效近似佈局與 `effects_not_exported`）；`backend/tests/test_delivery_support.py` 的 `create_cut`／`create_approved_cut` 已可帶 `transitions`／`overlays`／`video_effects`。

### 4.7 音樂／音效／聲音卡／配音／審批（`backend/app/audio_api/routes_*.py`）

| Method | Path | Scope | 說明 |
| --- | --- | --- | --- |
| POST | `/audio/music:generate` | produce | 生成配樂（`prompt` 等；預設 mock adapter 回 201 succeeded＋placeholder asset、metadata `placeholder=true`；`http`／`command` 模式回真實音檔路徑 `.wav` 等、`metadata.placeholder=false`、`metadata.adapter_mode=http|command`、`metadata.real=true`；未配置回 503 `adapter_not_configured`、外送被封鎖回 403 `adapter_egress_blocked`）(k) |
| POST | `/audio/sfx:generate` | produce | 生成音效（同上）(k) |
| GET | `/audio/generations/{generation_id}` | read | 查音訊生成結果 |
| GET | `/audio/tracks` | read | 音軌／資產清單（query `type`／`episode`／`license_status`） |
| GET | `/library/music` | read | 音樂庫（`episode`／`license_status` 篩選） |
| POST | `/episodes/{episode_id}/music:select` | produce | 選用音樂／音效套入 cut（回 cut_id／version／tracks／license_status／warnings／delivery_reasons；409 `asset_stale`；422 `invalid_asset_type`）(k) |
| GET | `/audio/delivery-gate` | read | 音訊交付閘門（`episode_id`、`informative=true|false`；非 informative 且 blocked → 409 `delivery_blocked`） |
| POST | `/audio/dialogue-strategy` | read（**純規劃、唯讀**） | 對白策略查詢／規劃：只依 `episode_id`（讀取 episode 的 `audio_policy`）或 body 計算 `should_replace`／`tela_audio_args`／`recommended_action`；**不寫 DB、不產生事件、不呼叫 provider**，因此維持 `read` scope（POST 僅為攜帶請求 body；若未來加入狀態變更或觸發工作才需改 `produce`）。預設原生 H3 音訊＋Whisper 核對，重試 ≥2 次且失敗才建議 TTS／外部配音替換。 |
| GET | `/voices` | read | 聲音卡清單（`status`／`language`／`role` 篩選） |
| GET | `/voices/{voice_id}` | read | 聲音卡詳情 |
| POST | `/voices:design` | voice\|train | 聲音設計（設計一個新聲音卡）(k) |
| POST | `/voices` | voice\|train | 建立聲音卡（`consent_hash` 需同時有 `consent_scope` 與 `expires_at`，否則 422）(k) |
| PATCH | `/voices/{voice_id}` | voice | 編輯聲音卡非同意欄位（`expected_version`；不可偷渡同意欄位）(k) |
| POST | `/voices/{voice_id}/consent` | voice | 更新同意 metadata（`consent_hash`、`consent_scope`、`expires_at`、attachment metadata 等；已撤銷回 409 `voice_consent_revoked`；成功 version+1）(k) |
| POST | `/voices/{voice_id}/clone` | voice\|train | 聲音克隆（202 `pending_approval`；需有效同意；409 `voice_consent_*`）；可選 `ref_text`（參考音逐字稿，≤2000 字，存入 approval patch 並在核准時傳給 clone adapter 作 ICL 模式；不帶時預設 x-vector-only，服務級勿用全域 env 逐字稿）(k) |
| POST | `/voices/{voice_id}/revoke` | voice | 撤銷聲音同意（回 cascade `dubbing_jobs`／`audio_assets`／`rejected_approvals`）(k) |
| POST | `/dubbing/jobs` | produce | 建立配音工單（`script_version`、`target_language`、`voice_map`、lines…；**本 PR 新增** `translate: bool=false`、`source_language?: str`：翻譯在 DB 寫事務之外先完成（idempotent replay 先 lookup 回放、不重打 LLM），成功後才寫 job；再以翻譯後文字走既有 TTS／fit 流程；**PR #94 復核修正**：`placeholder=true` 的 mock 翻譯搭配真實 TTS（非 FakeTTSProvider／非 `fake*` provider id）直接回 503 `translation_adapter_not_configured`（不建 job、不呼叫 TTS）；輸入超過 `TELA_TRANSLATION_MAX_CHARS`（預設 20,000）或批次上限 `TELA_TRANSLATION_MAX_BATCHES`（預設 8）回 413 `payload_too_large` 且不呼叫 LLM；遠端翻譯受 egress／local_only 閘門（403 `adapter_egress_blocked`）；結果每行有 `source_text`／`translated=true`，job 回應／sidecar／asset metadata 新增 `translated`／`translation`（provider／model／model_snapshot／request_id／source_language／target_language／usage／placeholder／adapter_mode／line_count／batches），多 `dubbing.translated` 事件；翻譯 fatal 設定／權限／大小錯誤回 503／403／413 並 rollback，其他翻譯失敗回 201 failed job（`error` 以 `translation_failed:` 開頭且只含例外類型））；**follow-up**：body 另支援 `glossary`（mapping 或 entry list，request 覆蓋 series glossary）、`glossary_mode`（`off|warn|enforce`，預設環境 `TELA_TRANSLATION_GLOSSARY_MODE=enforce`）、`backcheck: bool=false`、`retime_subtitles: bool=true`、`subtitle_segments: [{start_sec|start,end_sec|end,text}]?`；翻譯結果 + `translation.glossary`／`backcheck` 寫入 job／sidecar／asset metadata；每個 result item 加 `subtitle{start_sec,end_sec,text,aligned}`，job 回應頂層與 sidecar 加 `subtitles`（`schema=tela.audio.subtitles.retime.v1`、`cues`、`duration_source=tts`、`duration_scale`、`whisper_matched`、`srt_path`／`srt_sha256`）與 `artifacts.subtitles`；SRT 寫在 `audio` 目錄（不加入既有 `stems[]` 以維持契約）；`dubbing.done` 事件加 `subtitles_retimed`／`subtitle_cue_count` (k) |
| GET | `/dubbing/jobs/{job_id}` | read | 配音工單狀態與結果 |
| POST | `/dubbing/jobs/{job_id}/cancel` | produce | 取消配音工單（409 `stale_version`／`invalid_state`）(k) |
| POST | `/episodes/{episode_id}/dub` | produce | 依分鏡建立整集配音工單（等價 `/dubbing/jobs`，同樣支援 `translate`／`source_language`）(k) |
| POST | `/audio/translate` | produce | **本 PR 新增**：翻譯 dialogue／字幕文字（body `texts` 1..200 行、每行 ≤4000 字、`target_language`、`source_language?`、`context?`、`series_id?`，`extra=forbid`）；回 `schema="tela.audio.translation.v1"`、`series_id`、`translations[{index, source_text, text}]`、`provider`／`model`／`model_snapshot`／`request_id`、`usage`、`cost_microcredits`、`placeholder`、`adapter_mode`、`batches`；成功寫 `provider_call(task="dialogue.translate")`（有 `series_id` 時驗證系列存在與 token 權限並記入該欄）；adapter 模式由 `TELA_TRANSLATION_ADAPTER_MODE`（預設 `mock` FakeTranslator；`ollama` 用 Ollama 文字模型；`openai-compatible` 用線上 provider）決定；**PR #94 復核修正**：總字數上限 `TELA_TRANSLATION_MAX_CHARS`（預設 20,000）／批次上限 `TELA_TRANSLATION_MAX_BATCHES`（預設 8）超過回 413 `payload_too_large`（不呼叫 LLM）；遠端 endpoint 需 `TELA_TRANSLATION_ALLOW_ONLINE=1` 或 `TELA_AUDIO_ALLOW_ONLINE=1`，違反或 local_only（env 或持久化 `dialogue.translate` route）回 403 `adapter_egress_blocked`；未設定真模式所需 env 回 503 `adapter_not_configured`，回應不是有效 JSON／行數或空行不符回 502 `adapter_invalid_output`，逾時 504 `provider_timeout`，其他通用例外回 502 `translation_failed` 且 `details.detail` 只放例外類型（server log 記 traceback）；可用於 dialogue 行或字幕 cue 文字；**follow-up**：body 新增 `glossary`（mapping 或 `[{source,target,aliases?,case_sensitive?,notes?}]`，≤200 條）、`glossary_mode`（`off|warn|enforce`，預設 env `TELA_TRANSLATION_GLOSSARY_MODE=enforce`）、`backcheck: bool=false`；`series_id` 時自動合併 `series_glossary` 表（request 優先）；回應加 `glossary_mode`、`glossary{mode,term_count,entries,matched_lines,term_hits,violation_count,violations,consistent,repair_attempts}`、`backcheck{enabled,skipped,checked_lines,mean_similarity,min_similarity,similarities,glossary_terms_checked,glossary_terms_retained,glossary_retention,glossary_violations,passed}`；翻譯 prompt 注入 glossary、逐行驗證固定譯法（缺漏先修復一次，`enforce` 仍缺回 502 `adapter_invalid_output`；`warn` 只記 violations）；`backcheck=true` 時回譯並比對相似度／術語保留（`TELA_TRANSLATION_BACKCHECK_ENFORCE=1` 才會失敗） |
| POST | `/audio/lipsync` | produce | **follow-up**：預設 `TELA_LIPSYNC_ADAPTER_MODE=unavailable` 仍回結構化 **501 `lipsync_planned`**（`details` 同 PR #94：`reason=lipsync_backend_unavailable`、`missing_components`、`install_options`、`docs`，無主機路徑）；設定 `mock`（測試用 fake）或 `command`（例如 `TELA_LIPSYNC_CMD` 指向 `scripts/adapters/wav2lip_lipsync.py`）後改為 **202**＋`lipsync_job`（`status=queued`）：body `{episode_id?, dubbing_job_id?|job_id?, video_path?（必填，relative/absolute under data_root）, audio_path?（預設用 video 音軌）, audio_asset_id?|asset_id?, backend?=wav2lip|latentsync|musetalk|infinitetalk, options?}`，`extra=forbid`；背景執行 adapter → 寫輸出 mp4＋sidecar（`tela.audio.lipsync.v1`：輸入 sha256、輸出 sha256／size／duration、`qa`、模型／command／license notes）→ 建立 `audio_asset(type=lipsync, license_status=unverified)`（delivery gate 阻擋）；事件 `lipsync.queued/started/done|failed`；失敗 job `status=failed`＋`error`（`adapter_invalid_output`／`adapter_command_failed`／`provider_timeout`／`adapter_not_configured` 等）；`command` 模式缺 `TELA_LIPSYNC_CMD` 回 503 `adapter_not_configured`；`video_path` 缺失 422 `video_path_required`；idempotent replay 不重跑 |
| GET | `/audio/lipsync/jobs/{job_id}` | read | lip-sync job 回執（`status=queued|started|succeeded|needs_review|failed`、`provider`／`model`／`model_snapshot`／`provider_request_id`、`result{video_path,abs_video_path,video_sha256,size_bytes,duration_sec,sidecar_path,sidecar_sha256,adapter_mode,placeholder,license_status}`、`qa` 結構化報告、`asset` 序列化（含 `deliverable`／`delivery_reasons`）、`error`）；`series_id` 權限檢查 |
| GET | `/audio/lipsync/status` | read | lip-sync adapter 狀態（`mode=unavailable|mock|command`、`configured`、`provider`、`model`、`backend_kinds`、`docs`） |
| GET | `/series/{series_id}/glossary` | read | series 術語表（空表回 `entries=[]`、`version=0`；回應 `schema=tela.audio.glossary.v1`、`entries[{source,target,aliases?,case_sensitive?,notes?}]`、`count`、`version`、`updated_by`、`updated_at`） |
| PUT | `/series/{series_id}/glossary` | produce | 覆寫 series 術語表（body `{entries: [{source,target,aliases?,case_sensitive?,notes?}]}`，≤200 條、term ≤100 字；版本 +1；`invalid_input` 422）(k) |
| DELETE | `/series/{series_id}/glossary` | produce | 清空 series 術語表（版本 +1）(k) |
| POST | `/audio/subtitles:retime` | produce | 依 TTS／音訊實際時長重排字幕 cue（body `cues[{index?,start_sec,end_sec,text,speaker?,segment_id?}]` 1..500、`durations`（數列／`{index|line_index,duration_sec?,audio_path?}` 陣列／mapping；`audio_path` 需在 data_root 內，ffprobe 量長度）、`total_duration_sec?`（預設原最後 cue end；保持總長）、`min_cue_sec=0.12`、`duration_padding_sec=0`、`transcript[{start_sec|start,end_sec|end,text}]?` 或 `whisper=true`＋`audio_path`（注入 `app.state.transcriber`／`whisper` 或 `TELA_WHISPER_CMD`）、`language?`、`match_threshold=0.4`）；回 `schema=tela.audio.subtitles.retime.v1`、`mode=tts|whisper|identity`、`duration_source`、`total_duration_sec`、`speech_before_sec`／`speech_after_sec`／`gap_total_sec`、`duration_scale`、`whisper_matched`、`cues[]`（含 `original_start_sec`／`original_end_sec`／`target_duration_sec`／`applied_duration_sec`／`aligned`／`meta.retimed`）；超出總長時按比例縮放，剩餘時間按原 gap 權重分配 |
| POST | `/audio/listen-qa` | produce | 回聽 QA：body `{audio_path（data_root 內）, lines[{index?,text,duration_sec?,start_sec?,end_sec?}], language?, transcript?, thresholds?, expected_total_duration_sec?}`；ASR 來源：request `transcript` → `app.state.whisper`／`transcriber` → `TELA_WHISPER_CMD`（無來源回 422 `transcriber_unavailable`）；輸出 `schema=tela.audio.listen_qa.v1`、`status=pass|warn|fail`、`passed`、`needs_human_review`、`score`（0–100）、`checks{text,coverage,speech_rate,audio,truncation}`、`text{expected,recognized,similarity,word_error_rate,expected_units,recognized_units,unit}`、`lines[]`（逐行匹配／相似度／speech_rate）、`speech_rate{unit=words_per_sec|chars_per_sec,overall,thresholds,anomalies}`、`audio{duration_sec,integrated_lufs,true_peak_db,silence_total_sec,max_silence_seg_sec,silence_ratio,clipping_samples,checks,probe_errors}`、`truncation{audio_truncated,trailing_silence_sec,...}`、`issues[{code,severity,message,...}]`、`transcript{source,segments}`；預設門檻 `min_similarity=0.65`、英文 0.8–4.5 words/s、CJK 1.2–8.5 chars/s、`max_silence_sec=2.0`、`max_silence_ratio=0.5`、true peak ≤0 dBTP、LUFS −26..−9（可由 `thresholds` 覆寫） |
| GET | `/approvals` | read | 審批佇列（`status`／`type` 篩選） |
| GET | `/approvals/{approval_id}` | read | 單筆審批 |
| POST | `/approvals` | produce\|voice\|train | 建立審批（`type`、`target`、`payload`…）(k) |
| POST | `/approvals/{approval_id}/approve` | admin | 核准（409 `already_decided`；`voice_clone` 核准時要求有效 clone 同意並實際執行 clone adapter）(k) |
| POST | `/approvals/{approval_id}/reject` | admin | 駁回 (k) |

- `POST /approvals` 的 `Requester` = `produce|voice|train`；`GET /approvals` 為 `read`，但審批決策（approve/reject）需 `admin` 且僅本機（loopback）。
- 同意 scope 允許值：`dubbing`、`clone`、`training`、`marketing`、`all`（`audio_api/consent.py`）。聲音卡在 dubbing／clone 時會檢查 `consent_valid`；撤銷或到期會阻擋並在 delivery gate 列出原因。
- **真實 adapter（W5，預設仍 mock；2026-12-21／22 已於 gpu-host 部分真跑）**：`TELA_AUDIO_ADAPTER_MODE`（或每能力 `TELA_MUSIC_ADAPTER_MODE`／`TELA_SFX_ADAPTER_MODE`／`TELA_TTS_ADAPTER_MODE`／`TELA_VOICE_DESIGN_ADAPTER_MODE`／`TELA_VOICE_CLONE_ADAPTER_MODE`）=`mock|http|command`；HTTP／command 細節、env、SecretRef、外送封鎖、ACE-Step/Qwen3-TTS/VoxCPM2 範例見 [`OPERATIONS-P-WORKBENCH.md`](OPERATIONS-P-WORKBENCH.md) §3.3。`POST /dubbing/jobs` 在真實 TTS 模式下以實際 duration 做 fit，回應 `results[].audio`（`path`／`sha256`／`size_bytes`／`adapter_mode`，mock 為 `null`）、`results[].tts.words|cues`，`stems[]` 真實行檔為 `status=ready`＋`sha256`，sidecar `placeholder=false`；`/voices:design` 真實 adapter 音檔存 `<data_root>/library/voices/<voice_id>_design.<ext>` 並回 `voice_design.audio_path`／`audio_sha256`；`voice_clone` 核准後音檔存 `..._clone.<ext>` 於 `metadata.clone.audio_path`／`audio_sha256`；clone 請求的 `ref_text` 會進 approval patch 並傳給 adapter（command payload 有 `ref_text` 欄位／`{ref_text}` placeholder；不帶時預設 x-vector-only），bridge 的 `metadata.clone.ref_audio_path` 只記相對 `data_root` 路徑。錯誤 mapping：`adapter_not_configured` 503、`adapter_egress_blocked` 403、`provider_timeout` 504（音樂／配音 job 則為 201 failed 並在 `error` 明列 `provider_timeout`）、`adapter_invalid_output`／`provider_http_error` 502、`adapter_output_too_large` 413、`adapter_cancelled` 409；音樂/配音的 runtime 失敗仍維持既有 201 failed job 行為。**已真跑（見 [`AUDIO_REAL_RUN.md`](AUDIO_REAL_RUN.md)、[`ASR_AND_VOICE_REPORT.md`](ASR_AND_VOICE_REPORT.md)）**：music（ComfyUI MiniMax Music 3）、sfx（MOSS-SoundEffect v2）、tts／voice_design（Qwen3-TTS VoiceDesign）、voice clone（Qwen3-TTS-12Hz-1.7B-Base，`qwen3_tts_local.py --capability voice_clone`，consent＋`voice_clone` approval 全流程，輸出 `..._clone.wav`、`metadata.clone.clone_mode=icl|x_vector_only`）；**ACE-Step 1.5／VoxCPM2／線上服務未安裝未接；其餘自動化測試以 MockTransport／注入 runner／fake subprocess 驗證。**
- **多語言翻譯 adapter（本 PR）**：`TELA_TRANSLATION_ADAPTER_MODE`／`Settings.translation_adapter_mode`＝`mock|ollama|openai-compatible`（預設 `mock`，回 `placeholder=true`；**PR #94 復核 P1-1**：mock 翻譯不可搭配真 TTS，dubbing 會回 503 `translation_adapter_not_configured`；mock+fake TTS 仍為 placeholder 流程）；`ollama` 需 `TELA_TRANSLATION_MODEL`（base URL 取 `TELA_TRANSLATION_BASE_URL`→`TELA_OLLAMA_URL`→`OLLAMA_HOST`→`http://127.0.0.1:11434`；`think` 未設時不送、不再強制 false；options 預設 `temperature=0.1`，可被 `TELA_TRANSLATION_OPTIONS`／`TELA_TRANSLATION_TEMPERATURE`／`_NUM_PREDICT`／`_NUM_CTX` 與 fallback `TELA_OLLAMA_*` 覆寫，另 `TELA_TRANSLATION_TIMEOUT` 120s／`_RETRIES`／`_RETRY_BACKOFF`）；`openai-compatible` 需 `TELA_TRANSLATION_BASE_URL`（或 fallback `TELA_OPENAI_COMPATIBLE_BASE_URL`，key env 亦同步 fallback `TELA_OPENAI_COMPATIBLE_API_KEY_ENV`／`_API_KEY`）／`TELA_TRANSLATION_MODEL`／`TELA_TRANSLATION_API_KEY_ENV`（顯式 `TELA_TRANSLATION_BASE_URL` 時預設 `TELA_TRANSLATION_API_KEY`）。遠端翻譯受 `TELA_TRANSLATION_ALLOW_ONLINE=1`／`TELA_AUDIO_ALLOW_ONLINE=1` 與 `TELA_TRANSLATION_LOCAL_ONLY=1`／持久化 `dialogue.translate` route `local_only` 閘門（403 `adapter_egress_blocked`）；`ProviderTranslator` 每批最多 40 行／6000 字元、總字數上限 `TELA_TRANSLATION_MAX_CHARS`（預設 20,000）與批次上限 `TELA_TRANSLATION_MAX_BATCHES`（預設 8），超限 413 `payload_too_large`；要求模型只回 `{"translations":[...]}` JSON（接受 object／array／code fence，行數不符或空行即 502），累計 usage／cost；真跑 Ollie 三句 `en→zh`／`en→es` 與中文 TTS 配音結果見 [`LIPSYNC_AND_MULTILINGUAL_DUBBING_REPORT.md`](LIPSYNC_AND_MULTILINGUAL_DUBBING_REPORT.md) §3。

> **follow-up（`tela-i18n-lipsync`）**：`audio_api/glossary.py`（series glossary DB＋request merge、prompt 注入／逐行檢查／repair／回譯檢查）、`audio/subtitle_retime.py`（純運算；TTS 時長縮放／gap 分配／Whisper segment 對齊；dubbing 自動產生 `subtitles`＋SRT）、`audio_api/listen_qa.py`（Whisper ASR 相似度／WER、逐行匹配、語速、靜音／clipping／true peak／響度、截斷偵測與 0–100 分）、`audio_api/lipsync_backends.py`＋`lipsync_qa.py`＋`routes_lipsync.py`（`lipsync_job` 非同步 job、回執、`audio_asset(type=lipsync)`、結構化 QA）；真跑證據見 [`LIPSYNC_AND_MULTILINGUAL_DUBBING_REPORT.md`](LIPSYNC_AND_MULTILINGUAL_DUBBING_REPORT.md) §5。

### 4.8 訓練 Skill 工坊（`backend/app/training/router.py`）

> 預設 `trainer`／`evaluator`／`baker`／`gpu_lease client` 仍為 deterministic fake adapters（`result.simulated=true`、placeholder checkpoint、`fake_tela_quantize`）；W5 加入可配置真實 command adapter 層（`TELA_TRAINING_ADAPTER=command` 或個別 `TELA_TRAINER_ADAPTER`／`TELA_EVALUATOR_ADAPTER`／`TELA_BAKER_ADAPTER`；env／契約見 [`OPERATIONS-P-WORKBENCH.md`](OPERATIONS-P-WORKBENCH.md) §3.3）。**2026-12-22 gpu-host 真跑**：`scripts/adapters/ai_toolkit_trainer.py` 經 `CommandTrainerAdapter` 用真 ai-toolkit 0.13.23 訓 Qwen-Image 2.1 2-step LoRA（`metrics.simulated=false`、artifact `placeholder=false`、真 `env.lock` pip freeze／CUDA／GPU、真 checkpoint sha）、`scripts/adapters/training_eval.py` 經 `CommandEvaluatorAdapter` 真子行程做結構評估（sha／safetensors 標頭／LoRA pair／holdout 提示＋trigger；**非品質判定**，`ab_blind_review_required=true`）、`CommandBakerAdapter` 經真 `tela quantize --in … -o … --format int4 --lora …:1:fold` 烘焙 3dsrx H3 LoRA（及 H3 1-step 訓練 LoRA）成 11.77 GB 自包含 int4 checkpoint；另真跑 ai-toolkit `minimax_h3` 1-step LoRA 訓練（155 MB、loss 0.4006；見 [`TRAINING_REAL_RUN.md`](TRAINING_REAL_RUN.md)）。**PR #86 复核後**：結構 evaluator 輸出 `score_grade="structural"`／`structural_*` 分數（不再重用品質鍵），評估記 `evaluation_grade="structural"`、`verdict=structural_only`、`thresholds_met=false`，`promote` 回 409 `evaluation_structural_only`；只有顯式 `TELA_EVALUATOR_ALLOW_STRUCTURAL_PROMOTE=1` 才以 `proxy_quality_scores` 作 smoke promote（仍標 structural）；完整性失敗（空檔／sha 不符／壞 safetensors）evaluator exit 3 → `evaluator_failed`。command trainer job 成功時 `trainer_adapter` 記為實際 trainer 名（真跑 `ai-toolkit-trainer`／預設 `command-trainer`）、`metrics.simulated=false`、artifact/checkpoints `placeholder=false`；evaluator 回 `evaluator.command=true`（未設 `TELA_EVALUATOR_CMD` fallback fake）；`/training/skills/{id}/bake` 在 command 模式回 `planned`／`placeholder=false`（dry-run plan `kind=bake_plan`、`model_sha256=null`）或實際 baked checkpoint（輸出檔存在且 sha 相符），失敗為 structured code（`trainer_not_configured`／`evaluator_not_configured`／`baker_not_configured`、`artifact_missing`、`lora_missing`／`lora_sha_mismatch`／`invalid_quant`、`base_checkpoint_missing`、`bake_output_missing` 等）；approval gates（job／promote／export）不變。
>
> **品質級評估（`tela-qeval`，見 [`TRAINING_QUALITY_EVAL.md`](TRAINING_QUALITY_EVAL.md)）**：`scripts/adapters/training_eval_quality.py` 以 paired A/B 盲化順序把 `base_image` vs `candidate_image` 送本地 HTTP VLM（Ollama `qwen3-vl:8b`；預設只允許 loopback，非 loopback HTTP 需 `TELA_QUALITY_VLM_ALLOW_REMOTE=1` 或 https），預設**雙向各評一次**（Image A/B 對調；winner 不一致記 tie 並輸出 `quality_order_consistency`／`quality_inconsistent_pairs`），對兩張圖各做 0–5 rubric（`aesthetics`／`character_consistency`／`integrity`／`text_watermark`／`coherence`），輸出 `score_grade="quality"`、`quality_judgement=true`、`vlm_judge=true` 與完整 `quality_*` 指標（`quality_mean_score`、`quality_min_dimension_score`、`quality_win_rate`、`quality_strict_win_rate`、`quality_score_delta`、五維分、`quality_order_consistency`、`quality_provenance_bound`、`quality_bidirectional`、計數、`quality_unique_image_count`、`quality_sample_count`、`quality_paired_comparison=1.0`）。P0-1：base/candidate 相同或不同 pair 重複圖片內容一律拒絕（exit 3）；輸出與 eval 記錄落盤每張圖 sha256（`quality_image_sha256s`）、pair 來源（`quality_sample_provenance`：`caller_supplied`／`job_artifacts`）與 manifest sha256（`quality_samples_manifest_sha256`）；`sample_pairs` 一律記 `caller_supplied`，只有經後端驗證的 canonical job `quality_samples/manifest.json` 才記 `job_artifacts`。`CommandEvaluatorAdapter` 要求顯式 quality grade 必須帶全部 required `quality_*` 鍵＋`paired_comparison=true`（P0-2：`score_grade=quality` 或 `method` 以 `quality_` 開頭但只有舊四鍵 → 502 `evaluator_invalid_output`；無 grade 的舊輸出記 `evaluation_grade=legacy`／`verdict=legacy_only`，非經 `TELA_EVALUATOR_ALLOW_LEGACY_PROMOTE=1` 不可 promote），並核對計數／win rate／delta 一致性、最少 `TELA_QUALITY_MIN_SAMPLES`（預設 4）對、provenance 與 sha256 證據。品質門檻（env 或 `adapters.thresholds` 的 `quality_*` 覆寫）：`TELA_QUALITY_MIN_SCORE` 0.70、`TELA_QUALITY_MIN_WIN_RATE` 0.60、`TELA_QUALITY_MIN_DIMENSION_SCORE` 0.60、`TELA_QUALITY_MIN_SCORE_DELTA` 0.0、`TELA_QUALITY_MIN_ORDER_CONSISTENCY` 0.50、`quality_sample_count >= TELA_QUALITY_MIN_SAMPLES`、`quality_paired_comparison >= 1.0`（固定不可覆寫）、`quality_provenance_bound >= 1.0`（固定；僅 `TELA_QUALITY_ALLOW_CALLER_PAIRS=1` 顯式放行 caller pairs 時降為 0.0）。P1-3：override 不可改 paired/provenance、`quality_sample_count` 取 `max(env, override)`、其餘門檻限 `[0,1]`（delta `[-1,1]`），超界回 500 `quality_config_invalid`。達標 `verdict=pass`、`thresholds_met=true` 且 `promote` 放行（仍受 approval gate 約束），未達標 409 `evaluation_below_threshold`；結構級仍 409 `evaluation_structural_only`、legacy 級 409 `evaluation_legacy_only`。VLM 選項 `TELA_QUALITY_VLM_NUM_PREDICT`（4096）／`_RETRIES`（1；只重試空／壞 JSON）／`TELA_QUALITY_BIDIRECTIONAL`（預設 on）。人工盲評工具 `scripts/adapters/training_ab_blind_review.py`：secret salt 排序、HTML 與匯出 `votes.json`（僅 `{id,vote}`）不含映射、`review.json` 由組織者持有；`--aggregate votes.json --review review.json` 才可匯總勝率（votes 內映射若與 review.json 衝突即拒）。 第二輪複核修正：`skills.run_eval` 無顯式 grade 且無 `quality_*` 指標時預設 `evaluation_grade=legacy`（不再預設 `quality`；顯式 `quality` 但無 quality 指標一律 502 `evaluator_invalid_output`）；`FakeEvaluator` 輸出 `evaluation_grade=fake`，僅當 trainer 為 `FakeTrainer`、evaluator 為 `FakeEvaluator` 且 job `trainer_adapter` 以 `fake` 開頭才可 pass/promote（否則 `verdict=fake_only`、skill 不升 evaluated、promote 409 `evaluation_fake_only`）；`TELA_EVALUATOR_ADAPTER=command` 但缺 `TELA_EVALUATOR_CMD` 不再靜默退回 `FakeEvaluator`，改由 `CommandEvaluatorAdapter` 回 503 `evaluator_not_configured`；新增固定門檻 `quality_bidirectional >= 1.0`（僅 `TELA_QUALITY_ALLOW_SINGLE_ORDER=1` 降為 0.0；單向評估默認 verdict=fail）；evaluator script 與後端 validation 加入 16×16 aHash 感知哈希（Hamming≤1、mean-luma diff≤4）拒絕重編碼／加一像素重複圖；盲評工具預設 `embed=True`、`review.json` 默認寫到 `<out-dir>.organizer/review.json`（HTML 目錄外，`--review-out` 不可指進 out-dir；`--no-embed` 要求 base/candidate 副檔名一致）。

| Method | Path | Scope | 說明 |
| --- | --- | --- | --- |
| GET | `/training/datasets` | read\|train\|admin | 資料集清單 |
| POST | `/training/datasets` | train\|admin | 建立資料集（`name`、`kind`：`style`／`character`／`concept`／`first_frame`／`video`）(k) |
| GET | `/training/datasets/{dataset_id}` | read\|train\|admin | 資料集詳情（含 items） |
| POST | `/training/datasets/{dataset_id}/items` | train\|admin | 加入項目（`source_type`：`render`／`ff`／`character`／`asset`；`source_id`；`split`…）(k) |
| POST | `/training/datasets/{dataset_id}/snapshot` | train\|admin | 建立不可變快照（409 `dataset_empty`／`negative_in_train_split`／`stale_version`）(k) |
| GET | `/training/datasets/{dataset_id}/manifest` | train\|admin | 快照 manifest（409 `dataset_not_frozen`） |
| GET | `/training/datasets/{dataset_id}/export-manifest` | train\|admin | 同上（別名） |
| POST | `/training/jobs` | train\|admin | 建立訓練 job（202；`dataset_id`；`gpu.mode` 必須 `exclusive`，否則 422 `exclusive_required`；可 `require_approval`＋`approval_request_id`）(k) |
| GET | `/training/jobs` | read\|train\|admin | 訓練 job 清單 |
| GET | `/training/jobs/{job_id}` | read\|train\|admin | job 詳情（含 env_lock／config／metrics／result／checkpoints） |
| GET | `/training/jobs/{job_id}/checkpoints` | read\|train\|admin | checkpoints 清單 |
| POST | `/training/jobs/{job_id}/cancel` | train\|admin | 取消 (k) |
| POST | `/training/jobs/{job_id}/retry` | train\|admin | 重試 (k) |
| POST | `/training/jobs/{job_id}/eval` | train\|review\|admin | 留出集評估（10–20 提示或預設；回 thresholds／verdict／evaluator／ab_blind_review）。可選 `sample_pairs`（最多 64 對 `{id?, prompt?, base_image, candidate_image}`，路徑在 `data_root` 內）或 `samples_manifest`（`data_root` 內 manifest 路徑；job 綁定的 server manifest 必須在 `training/jobs/<job_id>/quality_samples/manifest.json`、`source=server_sampled`、`artifact_sha256` 對應 job artifact、每張圖 `base_sha256`/`candidate_sha256` 相符）；quality 級評估回 `evaluation_grade="quality"`、`quality_*` 指標（含 `quality_order_consistency`、`quality_provenance_bound`、`quality_unique_image_count`）與品質門檻 (k) |
| POST | `/training/blind-reviews` | train\|admin | 建立 A/B 盲審 session（201）(k)：`title`（預設 `Tela training A/B blind review`）、可選 `job_id`／`skill_id`／`series_id`、`pairs[]`（1–64 對 `{id?, prompt?, base_image, candidate_image}`，PNG/JPEG/WebP 在 `data_root` 內、≤32 MiB、magic 檢查；同對 base/candidate 相同 bytes 或跨對重複圖片內容 → 422 `invalid_input`）；server 隨機 salt（不回應 / 不落 reviewer API）按 `sha256(salt:pair_id)` 產生隱藏 A/B 順序並存 `blind_review_item.a_is_candidate`；organizer 回應含 items 映射、`votes[]`、`reviewer_count`、`warning`（不含 salt） |
| GET | `/training/blind-reviews/{session_id}` | train\|admin | organizer view：session 摘要＋items（含 `a_is_candidate`/base/candidate 路徑/sha）＋votes；純 review token 無權限（403）；映射只有 organiser/`train\|admin` 可見 |
| POST | `/training/blind-reviews/{session_id}/next` | **review only**（持 `train`／`admin` scope 或 **session 建立者 api_key id** 一律 403 `organizer_scopes_cannot_vote`／`session_creator_cannot_vote`；legacy 無 `created_by_id` 的舊 session 才退回比對 agent 名稱） | 領取呼叫者下一個未投票 item：回 `{session_id,title,done,item:{id,number,prompt,a_url,b_url},progress:{total,answered,remaining}}`；不暴露 mapping／base／candidate／salt；全部投完回 `done=true,item=null`；session `closed` → 409 `blind_review_closed` |
| GET | `/training/blind-reviews/{session_id}/items/{item_id}/image/{side}` | **review only**（同上 organizer 角色拒絕） | 以不透明 `a`／`b` 回傳對應圖片（依 `a_is_candidate` 映射；**輸出前剝除 metadata**：PNG 只留 `IHDR/PLTE/IDAT/IEND/tRNS`（丢 `tEXt/zTXt/iTXt/eXIf` 等）、JPEG **真 marker 白名單**只保留 `SOF0`–`SOF15`（除 `DHT`/`JPG`/`DAC`）＋`DHT`/`DAC`/`DQT`/`DNL`/`DRI`/`SOS`，其餘 length-prefixed segment（所有 `APPn` EXIF/XMP/ICC/IPTC、`COM`、`JPGn`/`FF F5`、未知／reserved）全部丟棄（含第一個 scan 之後），且在第一個真正 `EOI` 停止（`EOI` 後附加資料／假 `EOI` trailer 全部丟棄；保留 multi-scan 的後續 scan 與 `RSTn`）、WebP **白名單**只留 `VP8 `/`VP8L`/`VP8X`（清 ICC/EXIF/XMP flags）/`ALPH`，其餘 chunk（`EXIF`/`XMP `/`ICCP`/未知如 `C2PA`）全部丟棄，無 pixel chunk 即拒絕（含動畫 WebP：`ANIM`/`ANMF` 不含頂層 pixel chunk，回 422 `invalid_image`，盲審不支援動畫）；malformed 圖回 422 `invalid_image` fail-closed；`Cache-Control: no-store`、`nosniff`、無 content-disposition 檔名；路徑限 `data_root`）；reviewer 只看到去 metadata 後的圖片 bytes，不拿到 base/candidate 路徑 |
| POST | `/training/blind-reviews/{session_id}/votes` | **review only**（同上 organizer/creator（api_key id）403；非 review scope 403） | 提交／覆寫自己在該 item 的 vote（`a`／`b`／`tie`／`both_bad`／`skip`，`Idempotency-Key` 可選；每人每 item 一票，`UNIQUE(session_id,item_id,reviewer_id)` UPSERT；回 `recorded`／`updated`／`progress`，不含 mapping）；事件 `training.blind_review.vote` 只記 session/item/reviewer，不記原始 A/B 選擇；session closed → 409 `blind_review_closed`；未知 item 404 |
| POST | `/training/blind-reviews/{session_id}/close` | train\|admin | 關閉 session（冪等；回 `closed`／`already_closed`／`closed_at`；關閉後 next/vote 回 409 `blind_review_closed`）(k) |
| GET | `/training/blind-reviews/{session_id}/aggregate` | train\|admin | 以 server 端 mapping 匯總：`items_total`／`items_voted`／`votes_received`（計入票數）／`votes_total`／`unblinded_votes[]`／`unblinded_count`／`unblinded_excluded`／`include_unblinded`／`counts{a,b,tie,both_bad,skip}`／`candidate_wins`／`base_wins`／`ties`／`scored`／`candidate_win_rate`／`base_win_rate`／`tie_rate`／`preference_score=(candidate_wins+0.5*ties)/scored`／`conclusion`（`candidate|base|tie|undecided`）／`completed`／`reviewers[]`／`reviewer_count`／`by_reviewer[]`／`per_item[]`（含映射）；**預設排除 unblinded 票**（持有 `train`／`admin` scope 的 reviewer 或 session 建立者 agent 的 legacy 票；`reason=organizer_scope|session_creator`），`?include_unblinded=true` 才計入；多 reviewer 的票各自計為一票；無票時 rates/preference 為 null、conclusion=undecided |
| GET | `/training/skills` | read\|train\|admin | Skill 清單 |
| POST | `/training/skills` | train\|admin | 建立 Skill（`name`、`semver`、`trigger_word`；`kind` `lora`／`baked_checkpoint`）(k) |
| GET | `/training/skills/{skill_id}` | read\|train\|admin | Skill 詳情 |
| PATCH | `/training/skills/{skill_id}` | train\|admin | 編輯 metadata（trigger_word／strength／known_failures／notes／tags／license…；409 `trigger_word_conflict`／`stale_version`）(k) |
| POST | `/training/skills/{skill_id}/promote` | train\|admin | 升為 promoted（409 `evaluation_required`／`evaluation_below_threshold`／`trigger_word_conflict`／`approval_pending`；403 `approval_rejected`）(k) |
| POST | `/training/skills/{skill_id}/bake` | train\|admin | `tela quantize --lora` 烘焙（預設 fake baker；command 模式回 bake plan 或實際輸出，需 promoted；409 `skill_not_promoted`、structured `base_checkpoint_missing`／`baker_not_configured`／`bake_output_missing`）(k) |
| POST | `/training/skills/{skill_id}/retire` | train\|admin | 退役 (k) |
| GET | `/training/skills/{skill_id}/export` | train\|admin | 匯出（需通過 approval） |

### 4.9 Library：角色卡／場景卡／模型／上傳／資產／License／Operations（`backend/app/library/router.py`）

| Method | Path | Scope | 說明 |
| --- | --- | --- | --- |
| GET | `/library/characters` | read\|admin | 角色卡清單（`status`、`tag`、`limit`、`offset`；分頁 header） |
| POST | `/library/characters` | produce\|admin | 建立角色卡（201）(k) |
| GET | `/library/characters/{character_id}` | read\|admin | 詳情 |
| PATCH | `/library/characters/{character_id}` | produce\|admin | 編輯（`expected_version`；409 `stale_version`／`name_conflict`）(k) |
| DELETE | `/library/characters/{character_id}` | produce\|admin | 軟刪除（冪等）(k) |
| POST | `/library/characters/{character_id}/similarity` | produce\|admin | 角色卡相似度（非同步計算；先短暫開 DB 讀角色/文件後關閉連線，外部 command/HTTP 與 ffmpeg 解碼不在 DB 連線上執行）：body（可省略，`extra=forbid`）`candidate_ids`（≤50，省略則比對同 token 可見的其他 active 角色，最多 `TELA_CHARACTER_SIMILARITY_MAX_CANDIDATES` 預設 50，`truncated` 標示）、`threshold`（0–1，預設 `TELA_CHARACTER_SIMILARITY_THRESHOLD` 0.80）、`mode`（`auto|hybrid|text|image`，`hybrid` 同 `auto`）、`include_details`；回 `backend`（`command|http|local`）、`provider`／`model`／`model_version`／`semantic`／`reliability`（`high` 僅當外部 `semantic=true`；local fallback 或 `semantic=false` → `low` + `advisory=true`）、`thresholds{duplicate,related}`（related = duplicate − `TELA_CHARACTER_SIMILARITY_RELATED_MARGIN` 0.15）、`comparisons[]`（candidate 摘要、`score` 0..1、`suggestion`（正常 `same_character_suspected|related_or_variant|distinct`；advisory 模式前綴 `advisory_`，不給非 advisory 重複判定）、`within_threshold`（**advisory 模式一律 false**，只有非 advisory 真實分數才比對 duplicate threshold）、`advisory`、components/details）、`best_match`、`suggestions[]`、`missing_reference_images`；外部後端：`TELA_CHARACTER_SIMILARITY_CMD`（argv JSON 或字串模板，placeholder `{request_json}`／`{out_path}`／`{data_root}`；無 placeholder 時 stdin request→stdout response）或 `TELA_CHARACTER_SIMILARITY_URL`（HTTP POST 同 schema；預設只允許 loopback，remote 需 https + `TELA_CHARACTER_SIMILARITY_ALLOW_REMOTE=1`，否則 403 `similarity_egress_blocked`）；外部回應 schema `{"scores":[{"candidate_id","score":0..1,"details"?,"components"?}],"provider"?,"model"?,"semantic"?}`，候選 id 必須完全相符，否則 502 `similarity_invalid_output`；command 非零 502 `similarity_failed`（stderr 只寫 log，不回傳 client）、逾時 504 `similarity_timeout`；皆未配置時用本地確定性 fallback（`backend=local`、`model=local_feature_hash`、`semantic=false`、`reliability=low`、suggestion=`advisory_*`：hash bag-of-words text cosine + reference image exact sha 或 ffmpeg 16×16 gray cosine） |
| GET | `/library/scenes` | read\|admin | 場景卡清單（同上篩選） |
| POST | `/library/scenes` | produce\|admin | 建立場景卡 (k) |
| GET | `/library/scenes/{scene_id}` | read\|admin | 詳情 |
| PATCH | `/library/scenes/{scene_id}` | produce\|admin | 編輯（`expected_version`）(k) |
| DELETE | `/library/scenes/{scene_id}` | produce\|admin | 軟刪除 (k) |
| GET | `/library/models` | read\|admin | 全部模型（`kind`：`checkpoint`／`lora`、`status`、`license_status`、分頁） |
| GET | `/library/models/{model_id}` | read\|admin | 模型詳情（不分 kind） |
| GET | `/library/checkpoints` | read\|admin | checkpoint 清單 |
| POST | `/library/checkpoints` | models\|train\|produce\|admin | 註冊 checkpoint（`path` 必須在 `data_root` 內；`availability` 即時計算）(k) |
| GET | `/library/checkpoints/{model_id}` | read\|admin | 詳情（kind 不符 404） |
| PATCH | `/library/checkpoints/{model_id}` | models\|train\|produce\|admin | 編輯（不接受 `license_status`）(k) |
| DELETE | `/library/checkpoints/{model_id}` | models\|train\|produce\|admin | 刪除 (k) |
| GET | `/library/loras` | read\|admin | LoRA 清單 |
| POST | `/library/loras` | models\|train\|produce\|admin | 註冊 LoRA (k) |
| GET | `/library/loras/{model_id}` | read\|admin | 詳情 |
| PATCH | `/library/loras/{model_id}` | models\|train\|produce\|admin | 編輯 (k) |
| DELETE | `/library/loras/{model_id}` | models\|train\|produce\|admin | 刪除 (k) |
| POST | `/library/uploads` | produce\|admin | 上傳（JSON base64 或 data URL；預設上限 25 MiB，`TELA_LIBRARY_UPLOAD_MAX_BYTES`；同 sha256＋檔名回 200 `reused:true`；413 `payload_too_large`）(k) |
| GET | `/library/assets` | read\|admin | Library 資產清單（`kind`、`episode_id`、`license_status`、`status`、`source`（素材出處／provenance，例如 `ACE-Step 1.5（MIT）`；與 `/assets` 的 record-origin `source` 語意不同）、分頁） |
| GET | `/library/assets/{asset_id}` | read\|admin | 詳情 |
| GET | `/library/assets/{asset_id}/content` | read\|admin | 內容串流 |
| GET | `/library/assets/{asset_id}/thumb` | read\|admin | 縮圖（非圖片回 SVG placeholder） |
| DELETE | `/library/assets/{asset_id}` | produce\|admin | 軟刪除；`?purge=true` 另需 `admin`（否則 403）(k) |
| POST | `/library/assets/{asset_id}/license` | produce\|admin | 設定 license（`license_status`、`evidence`、`notes`、`expected_version`；`verified_by` 由後端依 principal 寫入；同步各表回 `synced`／`skipped`）(k) |
| POST | `/assets/{asset_id}/license` | produce\|admin | 同上（別名路由） |
| GET | `/system/disk` | read\|admin | 磁碟用量（`shutil.disk_usage`；`low_space` 門檻 `TELA_DISK_MIN_FREE_BYTES` 預設 5 GiB；失敗 503） |
| GET | `/system/c-scan` | read\|admin | C: 掃描 baseline 摘要（只讀 `data_root` 下候選 JSON；找不到回 `status:"unknown"`、`scan_executed:false`；**永不執行掃描**） |
| GET | `/system/backups` | read\|admin | 備份摘要（只掃 `data_root/logs` 深度 ≤2 的 `*backup*.json`；無則 `status:"none"`；`scripts/windows/backup-tela-workbench.ps1` 的回執寫到 `logs/backups/backup-<stamp>.json` 會出現在此） |
| GET | `/system/gpu` | read\|admin | GPU 即時使用率／顯存／溫度（唯讀 `nvidia-smi --query-gpu=index,name,utilization.gpu,memory.used,memory.total,temperature.gpu --format=csv,noheader,nounits`；固定參數、`shell=False`、timeout（`TELA_GPU_METRICS_TIMEOUT` 預設 5s，clamp 0.5–30s）；1.5s TTL 快取＋全域鎖 singleflight（`TELA_GPU_METRICS_TTL` 預設 1.5s，0 停用）；找不到執行檔／macOS／逾時／非零退出／空輸出／解析錯誤皆回 `status:"unknown"`＋`reason`＋`gpus:[]` 不偽造；`TELA_NVIDIA_SMI` 可指定執行檔、`TELA_GPU_METRICS=off` 停用；回應含 `read_only:true`、`count`、`checked_at`；每卡 `index/name/utilization_percent/memory_used_mb/memory_total_mb/memory_used_percent/temperature_c`，`N/A` 轉 `null`） |
| GET | `/system/principal` | read\|admin | 目前 token 的 principal 摘要（`agent`、`scopes[]`、`admin`、`series_restricted`；供前端隱藏／停用 admin-only ops 按鈕與回執列表；不泄露 token／id） |
| GET | `/gpu/leases` | read\|admin | GPU 租約列表（`state`／`job_type`／`active`／`limit`；`expired` 由時間推算；token 只回 `lease_token_present`） |
| POST | `/gpu/leases` | produce\|train\|admin | **201** 申請 GPU 租約：body（`extra=forbid`）`job_type`（`^[A-Za-z0-9][A-Za-z0-9_.:-]*$`）、`target`、`vram_mb`（1–1,048,576）、`mode=shared\|exclusive`、`preemptible`、`ttl_sec`（1–3600 預設 60，**per-lease TTL**，不改 `GpuLeaseManager.ttl` 全域預設）；`mode=exclusive` 或 `job_type=train/training` 只允許 `train`／`admin`（produce 回 403 `forbidden`）；使用共用 core `GpuLeaseManager`（與 generation／訓練排程同一 manager；busy 回 409 `gpu_busy`，training 非 exclusive 回 422 `exclusive_required`；exclusive draining 固定用 manager 預設 `ttl` 不隨請求 TTL 拉長）；回公開 lease `id`（`gl_...`）、`origin=http`、`owner`、`state=active`、`lease_expires_at`、`ttl_sec` 等，**永不回 `lease_token`**（DB 才存 token）；寫 `gpu_lease` 列（`origin='http'`／`owner=actor`）與 `gpu.lease.acquired` 事件（不含 token） |
| DELETE | `/gpu/leases/{lease_id}` | produce\|train\|admin | 釋放 **HTTP 申請**的租約（公開 `id` 以 `gl_` 開頭且 `origin='http'`；owner 本人或 admin；`manager.release(token)`＋DB `state=released`）；回 lease 欄位＋`released=true`、`already_released`、`was_active`；已 released 重播回 200 `already_released=true`；非本人且非 admin 回 403 `gpu_lease_forbidden`；bridge／training／legacy 行（origin 非 http 或非 gl_ id）一律 403 `gpu_lease_not_releasable`（即使 admin）；未知／非法 id 404 `gpu_lease_not_found`；寫 `gpu.lease.released` 事件。`GET /gpu/leases` 序列化會把舊 bridge 以 `lease_token` 當 `id` 的列改以穩定 hash handle 呈現並標 `origin=legacy`（token 永不外洩） |
| POST | `/system/c-scan:run`（別名 `/system/disk/scan`） | admin（限本機） | **202** 背景執行 `scripts/windows/zero-c-scan.ps1`：body（可省略，`extra=forbid`）`hours` 1–720（預設 24）／`max_list` 1–1000（預設 100）／`update_baseline=false`（預設加 `-NoBaselineUpdate` 唯讀不改 baseline）；固定 argv＋`-Root <data_root>`、`shell=False`、`subprocess_runner` 逾時整樹終止（`TELA_CSCAN_TIMEOUT` 預設 900s）；回 run 記錄（`run_id`／`status`／`outcome`／`returncode`／`argv`…）；exit 0→`clean`、2→`findings`、其他→`failed`；同 kind 併發回 409 `ops_run_in_progress`；腳本缺失 503 `ops_script_not_found` |
| POST | `/system/backups:run` | admin（限本機） | **202** 背景執行 `scripts/windows/backup-tela-workbench.ps1`：body `force=false`／`verify_only=false`（`-Force`／`-VerifyOnly`；不提供 `-SkipRestoreVerify`／`-SkipAcl`）；逾時 `TELA_BACKUP_TIMEOUT` 預設 1800s；輸出 `RESULT: PASS|SKIP|DEGRADED` → `completed|skipped|degraded`；解析 `receipt=` 記 `backup_receipt`；script 回執仍寫 `logs/backups/backup-<stamp>.json` |
| GET | `/system/ops/runs` | read\|admin | 最近 ops runs 列表（`kind=c_scan|backup`、`limit` 1–100 預設 20）；合併記憶體即時狀態與 `<data_root>/logs/ops-runs/*.json` 回執（重啟後仍可讀；先按 `kind` 過濾再按 mtime 排序截斷，不會被單一 kind 的歷史擠掉；磁碟回執每 kind 保留最新 50 份） |
| GET | `/system/ops/runs/{run_id}` | read\|admin | 單一 run 記錄／回執（`status=running|completed|failed|timeout`、`outcome`、`stdout_tail`／`stderr_tail` 各 ≤4,000 字、`error`、`receipt_path`；開始即寫 `running` 回執，完成覆寫；backend 重啟後 lifespan 會把殘留 `running` 標為 `failed`／`outcome=interrupted`；非法／未知 id 404 `ops_run_not_found`） |
| POST | `/system/reports:daily` | admin（限本機） | 產生／重算並持久化當日（UTC；body 可省略，`extra=forbid`：`day=YYYY-MM-DD` 預設今天、`push=true`）營運日報；回 summary（`schema`、`id`、`day`、`generated_at`、`window`、`renders`、`jobs`、`qa`、`deliveries`、`failures`、`disk`、`gpu`、`gpu_leases`、`backups`）＋`revision`／`stored`／`webhook`；寫入 `ops_daily_report`（同日 upsert、revision 遞增）；`push=true` 以 `report.daily` 事件送 legacy env webhook（若 `TELA_WEBHOOK_EVENTS` 含 `report.daily`／`*`）與所有已啟用且訂閱 `report.daily`／`*` 的受管理 webhook（payload `schema=tela.webhook.daily_report.v1`、`event=report.daily`、`id`、`day`、`report`；**推送版已脫敏**：`redaction.applied=true`、failures 的 error/target/reviewer/subject_id 做 token/URL/路徑脫敏並截斷 240 字、`backups.latest.path`／`disk.path` 只留 basename、`disk.drive` 移除；本地存檔保留完整診斷；接收端可用穩定 `id=dr_YYYYMMDD` 去重）；日報推送失敗不影響 200，receipt 記於 report／回應。**快照語意**：`disk`／`gpu`／`gpu_leases`／`backups`／`jobs.backlog`／`qa.pending_current` 是生成當下 live 值，每段標 `snapshot_at`／`snapshot_is_current_day`，頂層 `snapshot{captured_at,is_current_day,note}`；補算過去日期且已有存檔時**保留原快照欄位**（`snapshot.preserved=true`、`preserved_from_generated_at`、`preserved_fields`），不覆寫歷史快照 |
| GET | `/system/reports/daily` | read\|admin | 取當日（`day`）日報：有已存在 `ops_daily_report` 回快取（`cached=true`、`stored=true`、`revision`、`webhook`；保留既有 snapshot 欄位）；沒有或 `refresh=true` 則即時計算 live summary（`trigger=lazy\|refresh`、`stored=false`、`cached=false`）**不寫 DB**，live 快照段標 `snapshot_at` 與 `snapshot_is_current_day`（過去日期為 false）；非法日期 422 `invalid_day` |

> `GET /library/assets/{id}/thumb`／`content` 與 `GET /assets/...` 皆需 Bearer；檔名／路徑皆限制在 `data_root` 內並回 `X-Content-Type-Options: nosniff`。Library 上傳與模型註冊的 `path` 僅接受 `data_root` 內相對路徑（越界 422 `invalid_path`）。
>
> 作業系統層（M0 final／cleanup）已把 C: 掃描 baseline（`<tela-root>\config\zero-c-scan-baseline.json`，2026-12-20T09:14:53）、`config\c-write-allowlist.json`（28 entries）與 `logs\m0-final\`、`logs\m0-cleanup\` 產生在主機；`GET /system/c-scan` 仍只讀摘要（`scan_executed` 仍為 false）。**2026-12-22 起** admin 可透過 `POST /system/c-scan:run`／`POST /system/backups:run` 背景執行掃描／備份並查 `GET /system/ops/runs/{run_id}` 回執（執行中併發 409、缺腳本 503、逾時 timeout；結果 202＋非同步，不在 GET 端點觸發；腳本只從 env 覆寫或 app/repo bundle `scripts/windows/` 查找，不搜尋 `<data_root>/scripts`；回執寫入失敗 503 `ops_receipt_failed`）；每日備份排程 `TelaBackupDaily` 也已於 gpu-host 登記。`GET /system/gpu` 是唯讀即時硬體查詢，不經 DB、不寫檔。
>
> **併發假設**：ops run 的 per-kind 鎖只在單一 process 內有效；部署假設每個 `data_root` 一個 uvicorn worker（與 SQLite 單一寫入者一致），不支援多 worker 同時執行 ops runs。

### 4.10 Admin：API keys／Agent 連線／Assets／Audit（`backend/app/admin_api/**`）

| Method | Path | Scope | 說明 |
| --- | --- | --- | --- |
| GET | `/api-keys` | admin | API key 清單（`status`、`agent`；只回 `key_prefix`／`key_hint`，不回 hash／明文；`last_used_at` 為 **ISO 8601 UTC 字串**或 `null`，DB 內仍是 SQLite REAL epoch 秒） |
| POST | `/api-keys` | admin | 建立 key（201；body `agent`（別名 `agent_name`）、`scopes`、`series_scope`（別名 `series`）、`rate_limit`、`daily_write_limit`、`name`）；回應 `key`／`token` **只出現一次**；不寫 idempotency |
| POST | `/api-keys/{key_id}/revoke` | admin | 撤銷（soft revoke；已撤銷者重播不變）(k) |
| DELETE | `/api-keys/{key_id}` | admin | 同上（soft revoke；不硬刪）(k) |
| GET | `/agents/connections` | read\|admin | Agent 連線摘要（不洩漏 key／key_hash） |
| GET | `/audit/events` | read\|admin | 審計事件查詢（`limit` 1–500、`after` cursor、`type` 前綴比對、`actor`、`from`／`to`、`series`；payload 去敏） |
| GET | `/assets` | read\|admin | 全部資產聚合（`audio_asset`／`delivery_artifact`／`gen_render`／`render`／`voice_profile`；query `limit` 1–500、`offset`、`kind`、`episode_id`、`license_status`、`status`、`source`；`kind` 比對 `kind`／`type`／`artifact_kind`；`episode_id` 精確比對 view（render 由 `shot_id`→`episode_id` 補齊）；`license_status` 只對有該欄位的 `audio_asset` 生效；`status` 比對各家族 status；`source` 為**聚合記錄來源（record origin）**家族標籤 `audio_asset`／`delivery_artifact`／`render`／`voice_profile`（view 同步回傳；與 `/library/assets` 的 `source`＝素材出處 provenance 語意不同，勿混用）；過濾後再分頁並回 `X-Total-Count`／`X-Limit`／`X-Offset`／`X-Next-Offset`；空／超長／控制字元 filter 回 422 `invalid_input` `details.fields=[欄位]`；依 series scope 過濾） |
| GET | `/assets/{asset_id}` | read\|admin | 資產詳情（聚合視圖） |
| GET | `/assets/{asset_id}/thumb` | read\|admin | 縮圖（無圖回 SVG placeholder） |
| GET | `/assets/{asset_id}/content` | read\|admin | 內容串流（無安全檔回 404） |

- `admin` token 僅本機可用（見 §2）；`/api-keys` 的 `POST` 不寫 idempotency 以確保明文 key 不落 SQLite；`DELETE /api-keys/{id}` 與 revoke 相同，僅改 `status=revoked`／`revoked_at`／`revoked_by`。
- `GET /audit/events` 的 `type` 以 `type = ? OR type LIKE ?` 做前綴比對（`_`／`%` 仍具 LIKE 語意）。

### 4.11 路由掛載順序（重要）

`main.py` 依序 `include_router`：`generation_router` → core `router` → `pipeline_router` → `reviews_router` → `include_delivery_router` → `include_audio_router` → `include_training_router` → `include_library_router` → `include_admin_router` → `include_production_router`。

- generation 先掛載，因此 `GET /jobs`、`/engines`、`/renders`、`/providers`、`/model-routes`、`/usage` 以 generation 版為準；core 的 `/jobs` 行為由 generation list handler 保留。
- reviews 先於 delivery 掛載並擁有 `GET /episodes/{ep}/audit-report`；delivery 的 `audit_router` 只在該路徑未被佔用時才加入。

## 5. 重要環境變數（後端）

| 變數 | 預設 | 說明 |
| --- | --- | --- |
| `TELA_CONFIG` | 無 | YAML 設定檔路徑（`Settings` 欄位可被 `TELA_<FIELD>` 覆寫） |
| `TELA_DELIVERY_TEMPLATE` | 無（維持來源解析度） | 交付預設模板（`default`／`1080p`／`4k`／`9:16` 等 id 或別名），對應 `Settings.delivery_template`，啟動時驗證並正規化（非法值載入失敗；空字串視為 `null`）；`POST /episodes/{ep}/deliver` 的 `template` 優先，`null` 不轉檔（見 [`EDITING_EFFECTS_AND_TEMPLATES.md`](EDITING_EFFECTS_AND_TEMPLATES.md)） |
| `TELA_DATA_ROOT` | Windows `<tela-root>`；其他 `~/.tela` | 資料根；`C:` 會被拒絕；DB 在 `<root>/studio.db`；`core/guards.py` 依此建立／重導與 `scripts/windows/env.ps1` 相同的 P: 子目錄（`temp`、`cache/*`、`models/ollama`、`models/h3`、`projects/tela-output`、`cache/tela[/spill]` 等，見 [`OPERATIONS-P-WORKBENCH.md`](OPERATIONS-P-WORKBENCH.md) §3） |
| `TELA_PORT` | `8000` | 後端 port（注意不是計劃書舊值 7860） |
| `TELA_PROVIDER`／`TELA_MODEL`／`TELA_AUDIO_POLICY` | `ollama`／`qwen4:35b-a3b`／`native` | Settings 預設值（`TELA_AUDIO_POLICY`：`native`／`native_music_off`／`external_dub`） |
| `TELA_PROVIDER_AUTOREGISTER`／`OLLAMA_HOST`／`TELA_OLLAMA_URL` | 未設／未設／未設 | `off` 停用開機 provider 自動註冊；`OLLAMA_HOST` 或 `TELA_OLLAMA_URL`（可省略 `http://`）或 `TELA_OLLAMA_MODELS` 設定時，lifespan 會 GET `/api/tags` 探測並註冊 `OllamaProvider`；`TELA_PROVIDER_AUTOREGISTER=1` 即使未設 URL 也探測預設 `http://127.0.0.1:11434`。失敗只記在 `GET /providers.registration`（`ok=false`／`error`），不影響啟動（見 §4.3） |
| `TELA_OLLAMA_MODELS`／`TELA_OLLAMA_VISION_MODELS`／`TELA_OLLAMA_PROBE_TIMEOUT`／`TELA_OLLAMA_KEEP_ALIVE` | 無／無／`3`／`5m` | Ollama 自動註冊 allowlist（逗號分隔；未設用 `/api/tags` 全部，本地 host 排除 `-cloud`／`:cloud`）、vision model 清單（未設自動以名稱含 `vl`／`vision` 判定）、探測 timeout（clamp 0.1–30s）、`keep_alive` |
| `TELA_OLLAMA_THINK`／`TELA_OLLAMA_OPTIONS`／`TELA_OLLAMA_TEMPERATURE`／`TELA_OLLAMA_TOP_P`／`TELA_OLLAMA_TOP_K`／`TELA_OLLAMA_NUM_CTX`／`TELA_OLLAMA_NUM_PREDICT`／`TELA_OLLAMA_SEED`／`TELA_OLLAMA_REPEAT_PENALTY` | 無 | `OllamaProvider` 的 `think`／`options` 透傳預設（`OPTIONS` 為 JSON object，個別數值 env 會覆寫；驗證範圍見 §4.3／`providers/ollama.py`）；未設時 `/api/chat` 不送 `think`／`options` |
| `TELA_OLLAMA_TIMEOUT`／`TELA_OLLAMA_RETRIES`／`TELA_OLLAMA_RETRY_BACKOFF` | `60`／`0`／`0.5` | Ollama 單次 chat timeout（0.1–3600s）、重試次數（0–10，timeout／`TransportError`／POST 502/503 可重試；4xx／500 不重試）、指數退避基數（0–60s，上限 10s） |
| `TELA_ONLINE_PROVIDERS`／`TELA_ONLINE_PROBE_TIMEOUT`／`TELA_ONLINE_PROVIDER_TIMEOUT` | 無／`2`／`30` | 開機自動註冊線上 provider：`TELA_ONLINE_PROVIDERS` 為 JSON list／mapping（每筆 `id`／`base_url`／`models`／`vision_models`／`api_key_env`／`timeout`）；探測 `/v1/models` 逾時與預設 chat timeout；secret 只記 env 名稱 |
| `TELA_OPENAI_COMPATIBLE_BASE_URL`／`TELA_OPENAI_COMPATIBLE_MODELS`／`TELA_OPENAI_COMPATIBLE_VISION_MODELS`／`TELA_OPENAI_COMPATIBLE_API_KEY_ENV`／`TELA_OPENAI_COMPATIBLE_PROVIDER_ID`／`TELA_OPENAI_COMPATIBLE_TIMEOUT` | 無／無／無／`TELA_OPENAI_COMPATIBLE_API_KEY`／`openai-compatible`／`30` | 單一線上 provider 簡寫（自動註冊 `OpenAICompatibleProvider`）；`MODELS`／`VISION_MODELS` 逗號分隔 |
| `TELA_CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | 逗號分隔完整 origin；`*`／`null`／格式錯誤被忽略，全部無效時 fallback 預設 |
| `TELA_REVIEWS_AUTOMATION` | on | render 成功後自動建立／重用 Q1／Q1a／pending Q2 |
| `TELA_REVIEWS_AUTO_VLM_SHADOW` | off | 自動附加影子 VLM 建議（永不改判定） |
| `TELA_GENERATION_WORKER` | off | 在 FastAPI lifespan 啟動背景 generation worker |
| `TELA_GENERATION_WORKER_INTERVAL` | `0.1` | worker 輪詢間隔（秒） |
| `TELA_ENGINE_URL` | `http://127.0.0.1:8765` | tela HTTP adapter base URL |
| `TELA_TELA_ENABLED` | off | 啟用 tela HTTP adapter（provisional，需真 probe 驗證） |
| `TELA_API_KEY`／`TELA_API_KEY_HEADER`／`TELA_ALLOW_LEGACY_RENDER` | 無／無／off | tela adapter 的 API key、header 形式與 legacy `/render` 開關 |
| `TELA_DOCTOR_EXECUTABLE`／`TELA_ENGINE_DOCTOR` | `<tela-root>\tools\tela\bin\tela.exe` | tela CLI doctor 路徑 |
| `TELA_SERVE_EXECUTABLE`／`TELA_SERVE_PRESET`／`TELA_SERVE_CHECKPOINT`／`TELA_SERVE_MODELS_DIR`／`TELA_SERVE_HOST`／`TELA_SERVE_PORT`／`TELA_SERVE_VRAM_BUDGET`／`TELA_SERVE_SPARK`／`TELA_SERVE_SPARK_REBLOCK_REUSE`／`TELA_SERVE_PRELOAD_CODECS`／`TELA_SERVE_ALLOW_LOCAL_PATHS`／`TELA_SERVE_GPU_LIMIT`／`TELA_SERVE_TEXT_ENCODER`／`TELA_SERVE_CRF`／`TELA_SERVE_PIX_FMT`／`TELA_SERVE_GPU_INDEX`／`TELA_SERVE_CACHE_DIR`／`TELA_SERVE_READY_TIMEOUT` | 見 [`TELA_SERVE_AND_ERRORS.md`](TELA_SERVE_AND_ERRORS.md) §1.4（executable 未設時退回 `TELA_DOCTOR_EXECUTABLE`；`READY_TIMEOUT` 上限 900s；出界數字忽略） | `tela serve` 子進程管理員的預設 profile 與執行檔設定 |
| `TELA_FRAME_SNAP`／`TELA_AUTO_WINDOW`／`TELA_VRAM_GB` | on／off／無 | tela 影片幀數 snap 到 `17k+5`（關閉只 warning；>14404 仍錯誤）；超過單次上限自動加 `window_frames`；未給 `vram_gb` 時的顯存分檔推導（見 [`TELA_LEARN_INTEGRATION.md`](TELA_LEARN_INTEGRATION.md) §8.2） |
| `TELA_CAPS_PROBE`／`TELA_CAPS_CACHE` | on／無 | tela probe 是否掃 binary 特徵；特徵快取檔路徑（未設且有 `TELA_DATA_ROOT` 時用 `<data_root>/cache/tela_caps_cache.json`，不寫 C:） |
| `TELA_AUDIO_MASTERING`／`TELA_AUDIO_TARGET_LUFS`／`TELA_AUDIO_TRUE_PEAK_DB`／`TELA_AUDIO_LRA` | on／`-16`／`-1`／`11` | render 匯出音訊母帶（ebur128 判達標／近靜音；兩遍 loudnorm；影片 copy、驗證時長／幀數）；停用用 `TELA_AUDIO_MASTERING=off` |
| `TELA_AUDIO_TOLERANCE_LU`／`TELA_AUDIO_TRUE_PEAK_MARGIN_DB`／`TELA_AUDIO_SILENCE_SKIP_LUFS`／`TELA_AUDIO_MAX_GAIN_DB`／`TELA_AUDIO_MIN_DURATION_SEC`／`TELA_AUDIO_MASTER_TIMEOUT_SEC`／`TELA_AUDIO_MASTER_TOTAL_TIMEOUT_SEC` | `1`／`0.5`／`-60`／`30`／`0.5`／`120`／`300` | 響度容差、AAC true-peak headroom、近靜音／增益上限／極短跳過門檻、單步與總逾時 |
| `TELA_AUDIO_TARGET_LOCK_LU`／`TELA_AUDIO_DYNAMIC_FALLBACK` | `0.5`／on | 距目標在此 LU 內才視為鎖定（否則做 closed-loop 修正 pass）；`off` 停用最後一次 dynamic 回落（最多 3 次線性嘗試，見 `docs/AUDIO_LOUDNESS_MASTERING.md`） |
| `TELA_SERVE_PRESET`／`TELA_PRESET` | 無 | 選填：目前 `tela serve` 使用的 preset 檔（絕對路徑或 `<data_root>/config/tela-presets/`／`tools/tela/presets/` 下檔名）；render 歸因據此補 `preset`／`lora`（解析 preset 文字，不呼叫 tela） |
| `TELA_VLM_*` | 見 §4.5 | VLM 影子 runner 設定；`TELA_VLM_ALLOW_ONLINE` 預設 off、`TELA_VLM_ALLOWED_PROVIDERS` 預設空（拒絕外部）；`TELA_VLM_MAX_FRAMES` 預設 2、`TELA_VLM_TIMEOUT` 預設 600s（見 §4.5、`docs/VLM_REVIEW_REAL_RUN.md`） |
| `TELA_VLM_THINK`／`TELA_VLM_OPTIONS`／`TELA_VLM_RETRIES`／`TELA_VLM_RETRY_BACKOFF` | 無（fallback `TELA_OLLAMA_*`） | VLM Ollama provider 的 think／options／逾時重試覆寫；options 可用 `TELA_VLM_OPTIONS` JSON 或 `TELA_VLM_TEMPERATURE`／`_NUM_PREDICT`／`_NUM_CTX` 等 |
| `TELA_TRANSLATION_ADAPTER_MODE`／`TELA_TRANSLATION_MODEL`／`TELA_TRANSLATION_BASE_URL`／`TELA_TRANSLATION_THINK`／`TELA_TRANSLATION_OPTIONS`／`TELA_TRANSLATION_TIMEOUT`／`TELA_TRANSLATION_RETRIES` | `mock`／無／無／未設（不送 `think`）／無（預設 `temperature=0.1`）／`120`／`0` | 多語言翻譯 adapter（`mock|ollama|openai-compatible`）；`ollama` 用 `TELA_TRANSLATION_MODEL`＋Ollama endpoint（或 `TELA_OLLAMA_URL`／`OLLAMA_HOST`；`TELA_TRANSLATION_THINK=0` 可關 thinking）；`openai-compatible` 需 `TELA_TRANSLATION_BASE_URL`（fallback `TELA_OPENAI_COMPATIBLE_BASE_URL` 時 key env 同步 fallback `TELA_OPENAI_COMPATIBLE_API_KEY_ENV`／`TELA_OPENAI_COMPATIBLE_API_KEY`，否則預設 `TELA_TRANSLATION_API_KEY`；可用 `TELA_TRANSLATION_API_KEY_ENV` 明示）；`TELA_TRANSLATION_*` 未設時 fallback `TELA_OLLAMA_*` 的相關設定（見 §4.7） |
| `TELA_TRANSLATION_ALLOW_ONLINE`／`TELA_TRANSLATION_LOCAL_ONLY`／`TELA_TRANSLATION_MAX_CHARS`／`TELA_TRANSLATION_MAX_BATCHES`／`TELA_TRANSLATION_BATCH_MAX_CHARS`／`TELA_TRANSLATION_BATCH_MAX_LINES` | off／off／`20000`／`8`／`6000`／`40` | 翻譯外送與成本閘門：非本機 endpoint 需 `TELA_TRANSLATION_ALLOW_ONLINE=1`（或 `TELA_AUDIO_ALLOW_ONLINE=1`），否則 403 `adapter_egress_blocked`；`LOCAL_ONLY=1`（或持久化 `dialogue.translate` route `local_only=true`）禁止遠端翻譯；總字數／批次數超過回 413 `payload_too_large`（不呼叫 LLM）；批次大小上限可調（clamp 見 `audio_api/translation.py`） |
| `TELA_TRANSLATION_GLOSSARY_MODE`／`TELA_TRANSLATION_GLOSSARY_REPAIR_ATTEMPTS`／`TELA_TRANSLATION_BACKCHECK`／`TELA_TRANSLATION_BACKCHECK_MIN_SIMILARITY`／`TELA_TRANSLATION_BACKCHECK_ENFORCE` | `enforce`／`1`／off／`0.45`／off | 術語表一致性：`off|warn|enforce`（`enforce` 先修復一次仍缺固定譯法回 502 `adapter_invalid_output`）；每批修復次數（0–3）；預設是否回譯驗證／最低相似度／是否因回譯未過而失敗（見 [`LIPSYNC_AND_MULTILINGUAL_DUBBING_REPORT.md`](LIPSYNC_AND_MULTILINGUAL_DUBBING_REPORT.md) §5.1） |
| `TELA_LIPSYNC_ADAPTER_MODE`／`TELA_LIPSYNC_CMD`／`TELA_LIPSYNC_CMD_TIMEOUT`／`TELA_LIPSYNC_CMD_WORKDIR`／`TELA_LIPSYNC_OUT_EXT`／`TELA_LIPSYNC_MAX_VIDEO_BYTES`／`TELA_LIPSYNC_PROVIDER`／`TELA_LIPSYNC_MODEL`／`TELA_LIPSYNC_MODEL_SNAPSHOT`／`TELA_WAV2LIP_DIR`／`TELA_YUNET_MODEL`／`TELA_LIPSYNC_DEVICE` | `unavailable`／無／`600`／`temp/lipsync-adapters`／`.mp4`／`500 MiB`／`command-wav2lip`／`wav2lip-gan`／`wav2lip_gan.pth`／`D:\AI-Models\lipsync\wav2lip`／無／`auto` | lip-sync adapter：`unavailable`（預設→501 結構化）／`mock`（測試 fake）／`command`（真 Wav2Lip 等後端）。`TELA_LIPSYNC_CMD` 為 JSON argv 或字串模板，必含 `{out_path}`，支援 `{video_path}`／`{audio_path}`／`{out_dir}`／`{request_json}`／`{repo_dir}`／`{checkpoint}`／`{device}`／`{detector}`／`{box}`／`{pads}`／`{resize_factor}`／`{yunet_model}` 等 placeholder；`box`／`pads` 由 request `options` 傳入（如 `{"box":[120,410,440,900],"detector":"box","device":"cuda"}`）；輸出必須在 data_root 內、非空、辨識為 video container |
| `TELA_WHISPER_CMD`／`TELA_WHISPER_TIMEOUT` | 無／`900`（`env.ps1` 於 S: runtime 與 `whisper_faster.py` 存在時會設 `--model small.en` 模板＋`300`） | 外部 Whisper 相容 CLI；**指令字串模板**（非 JSON argv；Windows 含空白路徑加雙引號），支援 `{audio}`／`{language}`／`{out}`，stdout 或 `.whisper_out/<stem>.json`／`.srt`／`.txt` 輸出；未設時字幕／台詞核對不偽造 transcript。已驗證模板：`<ComfyUI venv python> "<tela-root>\app\scripts\adapters\whisper_faster.py" --model small.en --audio {audio}`（模型在 `D:\T8\hf\hub`，由 `whisper_faster.py` 解析；`.en` 模型對非英語語言回 exit 2，`--output_dir`／`--output_format` 相容 provider 自動追加；見 [`ASR_AND_VOICE_REPORT.md`](ASR_AND_VOICE_REPORT.md) §2） |
| `TELA_FFMPEG`／`TELA_FFPROBE` | 無 | ffmpeg／ffprobe 路徑覆寫（搜尋順序：env → PATH → P: 工具目錄） |
| `TELA_DISK_MIN_FREE_BYTES` | `5 GiB` | `GET /system/disk` 的 `low_space` 門檻 |
| `TELA_GPU_METRICS`／`TELA_NVIDIA_SMI`／`TELA_GPU_METRICS_TIMEOUT`／`TELA_GPU_METRICS_TTL` | on／無／`5`／`1.5` | `GET /system/gpu`：是否啟用（`off`／`0`／`false` 停用）、`nvidia-smi` 執行檔覆寫、查詢逾時秒數（clamp 0.5–30s）、TTL 快取秒數（clamp 0–60s，0 停用） |
| `TELA_LOG_ENABLED`／`TELA_LOG_DIR`／`TELA_LOG_LEVEL` | on／`<data_root>/logs`／`INFO` | 後端／引擎 rotating file logging：是否寫檔、日誌根目錄（後端 `backend\app.log`、引擎 `engine\tela-serve.log`、Ollama launcher `ollama\*.log`）、級別 |
| `TELA_LOG_ROTATION`／`TELA_LOG_MAX_BYTES`／`TELA_LOG_BACKUP_COUNT`／`TELA_LOG_RETENTION_DAYS` | `size`／`10485760`（10 MiB）／`5`／`14` | 輪替模式（`size` 或 `time` 每日午夜）；單檔大小門檻、保留輪替份數（1–100）、輪替檔最長保留天數（1–365，輪替時清理）；同一組門檻也用於 `scripts/windows/rotate-logs.ps1` 輪替 Ollama launcher 日誌（`logs/ollama/*.log`，launcher 啟動前執行） |
| `TELA_CSCAN_TIMEOUT`／`TELA_BACKUP_TIMEOUT`／`TELA_CSCAN_SCRIPT`／`TELA_BACKUP_SCRIPT`／`TELA_POWERSHELL` | `900`／`1800`／無／無／`powershell.exe`（非 Windows `pwsh`） | admin ops 執行（§4.9 `POST /system/c-scan:run`／`/system/backups:run`）逾時（clamp 1–21600s）、腳本路徑覆寫與 PowerShell 執行檔；腳本預設只搜尋 app/repo bundle 的 `scripts/windows/`（部署時 `<data_root>/app/scripts/windows/`），不搜尋 `<data_root>/scripts/` |
| `TELA_LIBRARY_UPLOAD_MAX_BYTES` | `25 MiB` | `POST /library/uploads` 大小上限（超過 413） |
| `TELA_LIBRARY_MODEL_HASH_MAX_BYTES` | `32 MiB` | 模型註冊自動算 sha256 的檔案大小上限 |
| `TELA_CHARACTER_SIMILARITY_CMD`／`TELA_CHARACTER_SIMILARITY_URL`／`TELA_CHARACTER_SIMILARITY_TIMEOUT` | 無／無／`60` | 角色卡相似度外部後端：command（argv JSON 或字串模板；placeholder `{request_json}`／`{out_path}`／`{data_root}`，無 placeholder 走 stdin/stdout）或 HTTP POST endpoint（`tela.character_similarity.request/1`）；timeout 秒（0.1–600）。兩者皆未設時用本地確定性特徵 baseline |
| `TELA_CHARACTER_SIMILARITY_THRESHOLD`／`TELA_CHARACTER_SIMILARITY_RELATED_MARGIN`／`TELA_CHARACTER_SIMILARITY_MAX_CANDIDATES`／`TELA_CHARACTER_SIMILARITY_ALLOW_REMOTE`／`TELA_CHARACTER_SIMILARITY_MAX_IMAGE_BYTES` | `0.80`／`0.15`／`50`／off／`2 MiB` | 相似度重複門檻與相關門檻（related=max(0, duplicate−margin)）、預設候選上限、非 loopback HTTP(S) 外送 opt-in、inline data URI 單圖上限（超過省略並記 `inline_note`） |
| `TELA_STUDIO_API_URL`（別名 `TELA_STUDIO_BASE_URL`）／`TELA_STUDIO_TOKEN`／`TELA_STUDIO_TIMEOUT` | `http://127.0.0.1:8000/api/v1`／無／`10` | **MCP server** 的後端 base URL（預設對齊 `Settings.port` 8000）／agent token／逾時（見 §6） |
| `TELA_OLLAMA_URL`／`OLLAMA_HOST` | 無／無 | VLM runner 預設本地 Ollama base URL（未設時用 Ollama 預設） |
| `TELA_EVENT_RETENTION_DAYS` | `30` | `event` 表保留天數（最小 1；lifespan 啟動與週期清理使用） |
| `TELA_EVENT_CLEANUP_INTERVAL_SEC` | `3600` | 事件清理週期秒數（可為小數）；`0` 停用週期 task（啟動仍先清一次） |
| `TELA_AUDIO_ADAPTER_MODE`／`TELA_<CAP>_ADAPTER_MODE` | `mock` | audio/TTS/music/voice adapter 模式 `mock|http|command`（`<CAP>`＝`MUSIC`／`SFX`／`TTS`／`VOICE_DESIGN`／`VOICE_CLONE`）；可混合；HTTP/command 設定見 [`OPERATIONS-P-WORKBENCH.md`](OPERATIONS-P-WORKBENCH.md) §3.3 |
| `TELA_<CAP>_API_URL`／`TELA_<CAP>_API_STYLE`／`TELA_<CAP>_API_KEY_SECRET`／`TELA_<CAP>_CMD`／`TELA_<CAP>_CMD_STDIN`／`TELA_<CAP>_TIMEOUT` | 無／TTS `openai` 其餘 `json`／無／無／off／`120` | W5 音訊 HTTP／command adapter 詳細設定（`<CAP>` 同上）；secret 用 SecretRef，可讀 env 或 `<data_root>/secrets/<name>`；command 為 JSON argv、不經 shell；完整列表見 [`OPERATIONS-P-WORKBENCH.md`](OPERATIONS-P-WORKBENCH.md) §3.3.2–§3.3.3 |
| `TELA_AUDIO_ALLOW_ONLINE` | off | 音訊 HTTP adapter 是否允許公開 URL 外送（預設只允許 localhost／私有網段；拒絕回 403 `adapter_egress_blocked`） |
| `TELA_TRAINING_ADAPTER`／`TELA_TRAINER_ADAPTER`／`TELA_EVALUATOR_ADAPTER`／`TELA_BAKER_ADAPTER` | `mock` | training adapter 模式 `mock|command`；`TELA_TRAINER_CMD`／`TELA_EVALUATOR_CMD`／`TELA_TELA_BIN` 等設定見 [`OPERATIONS-P-WORKBENCH.md`](OPERATIONS-P-WORKBENCH.md) §3.3 |
| `TELA_TRAINER_CMD`／`TELA_TRAINER_WORKDIR`／`TELA_TRAINER_TIMEOUT`／`TELA_TRAINER_ENV_LOCK`／`TELA_EVALUATOR_CMD`／`TELA_TELA_BIN` | 無／`training/runs`／`86400`／無／無／Windows `<tela-root>\tools\tela\bin\tela.exe` | W5 training command adapter 設定（trainer default 收 stdin JSON、evaluator 未設 cmd fallback fake、baker 用真 `tela quantize --in … -o … --format int4\|nvfp4 --lora <lora>:<strength>:fold`，`TELA_BAKER_DRY_RUN=1` 只回 plan；真跑 env／模板見 [`TRAINING_REAL_RUN.md`](TRAINING_REAL_RUN.md)）；完整列表見 [`OPERATIONS-P-WORKBENCH.md`](OPERATIONS-P-WORKBENCH.md) §3.3.4 |
| `TELA_TRAINING_GPU_LEASE` | `fake` | `core` 使用共用 `generation.gpu_manager` 的 exclusive 訓練租約；`fake` 維持 in-memory fake |

> Windows 腳本層的 P: 變數（`TMP`、`HF_HOME`、`OLLAMA_MODELS`、`TELA_MODELS`、`TELA_CACHE`、`TELA_SPILL_DIR`、`NODE_COMPILE_CACHE` 等）見 [`OPERATIONS-P-WORKBENCH.md`](OPERATIONS-P-WORKBENCH.md)。

## 6. MCP server（`tela-studio`）

MCP 層位於 `backend/app/mcp_server/`：透過 HTTP 呼叫後端 REST `/api/v1`，**不直接寫 DB、不 import 後端 core、不發外部網路請求**。詳細工具目錄與接入範例見 `backend/app/mcp_server/README.md`。

### 6.1 啟動

```sh
cd backend
python -m app.mcp_server --transport stdio
python -m app.mcp_server --transport http --host 127.0.0.1 --port 7861   # endpoint: http://127.0.0.1:7861/mcp
tela-studio-mcp --transport stdio        # pyproject console script（安裝後）
```

- 傳輸：stdio（token 由 `TELA_STUDIO_TOKEN` 讀取）與 Streamable HTTP（每個 MCP request 的 `Authorization: Bearer <token>` 傳給後端）。HTTP 模式只綁 `127.0.0.1`；MCP server 本身不驗證 token，由後端 scope 拒絕未授權請求。
- 相依：`httpx`、`pydantic`；官方 `mcp` SDK（`mcp>=2,<3` 完整支援，測試 2.4.0；`mcp 1.x` 為盡力相容；無 SDK 時 stdio 用內建 JSON-RPC fallback，HTTP 模式會以 exit code 2 明確失敗）。
- 環境變數：`TELA_STUDIO_API_URL`（或 `TELA_STUDIO_BASE_URL`）、`TELA_STUDIO_TOKEN`、`TELA_STUDIO_TIMEOUT`（預設 10s）。
- **預設 base URL 已對齊**：`mcp_server/client.py` 的 `DEFAULT_BASE_URL` 為 `http://127.0.0.1:8000/api/v1`，與後端 `Settings.port` 預設 8000 一致；若後端用 `TELA_PORT` 改 port，請同步設 `TELA_STUDIO_API_URL`（或 `TELA_STUDIO_BASE_URL`）或 `--base-url`。
- **MCP capabilities**：`tools`（90 工具）、`resources`（`tela://` 唯讀資源，`resources/list`／`resources/templates/list`／`resources/read`）與 `prompts`（`prompts/list`／`prompts/get`）皆已實作；Streamable HTTP 每個 request 的 Bearer header 同時套用到工具與 resources。無 SDK 的 stdio fallback 也支援同一組工具／resources／prompts JSON-RPC 方法。**SDK 的完整 resources／prompts 支援需要 `mcp>=2,<3`**；`mcp 1.x`（`mcp-v1` extra／fastmcp flavor）只保證工具，不註冊 resources、prompts 可能因 decorator 簽名差異被跳過（會記 warning），需要時請用 `mcp>=2` 或 stdio fallback。

### 6.2 工具目錄（共 90 個＝7 MVP＋83 REST）

- **MVP 7 工具**：`studio_status`、`list_models`、`next_prompt_task`、`heartbeat_prompt_task`、`submit_prompt`、`get_job`、`wait_for_event`。
- **REST 對應 83 工具**（以 `rest_specs.py` 實際註冊的 `REST_TOOLS`／`tool_specs.TOOL_NAMES` 為準；7＋83＝**90**，與 `mcp_server/README.md` §4 一致；測試 `test_documented_tool_catalog_matches_registered_tools` 會檢查文件計數與全部工具名稱同步）：

| 群組 | 工具（節錄；完整清單見 `mcp_server/README.md`／`rest_specs.py`） |
| --- | --- |
| 系列／劇本／production（10） | `list_series`、`list_episodes`、`get_episode`、`get_script`、`write_script`、`validate_script`、`generate_script`、`create_prompt_tasks`、`produce_episode`、`get_production` |
| 生成／引擎／providers（15） | `list_engines`、`probe_engine`、`free_engine`、`render_shot`、`retake_shot`、`produce_render`、`list_jobs`、`cancel_job`、`set_job_priority`、`list_providers`、`list_provider_models`、`test_provider`、`get_model_routes`、`patch_model_routes`、`get_usage`（`patch_model_routes` 需 admin，實際只在本機） |
| 審核（5） | `list_reviews`、`get_review`、`create_review`、`submit_verdict`、`vlm_review` |
| 後期／交付（15） | `list_cuts`、`create_cut`、`patch_cut`、`approve_cut`、`impact_cut`、`get_tracks`、`patch_tracks`、`assemble_episode`、`subtitles_episode`、`dialogue_check`、`deliver_episode`、`resolve_export`、`get_audit_report`、`list_artifacts`、`get_artifact` |
| 音訊／聲音／配音（15） | `list_voices`、`create_voice`、`design_voice`、`clone_voice`、`revoke_voice`、`generate_music`、`generate_sfx`、`get_audio_generation`、`list_audio_tracks`、`dubbing_start`、`get_dubbing_job`、`cancel_dubbing_job`、`get_audio_delivery_gate`、`set_audio_policy`、`select_music`（審批 5 個工具另列） |
| 訓練 Skill（18） | `list_datasets`、`create_dataset`、`get_dataset`、`add_dataset_item`、`create_dataset_snapshot`、`get_dataset_manifest`、`start_training`、`list_training_jobs`、`get_training_job`、`cancel_training_job`、`evaluate_training_job`、`list_skills`、`get_skill`、`create_skill`、`promote_skill`、`bake_skill`、`retire_skill`、`export_skill` |
| 審批（5） | `list_approvals`、`get_approval`、`create_approval`、`approve_approval`、`reject_approval` |

- 所有工具回傳統一 JSON：`{"ok": bool, "status": str, "data": ..., "error": null | {"code","message","details"}}`；錯誤會保留後端 `http_status`／`request_id`；`status` 值包含 `ok`／`empty`／`created`／`accepted`／`partial`／`unknown`／`rejected`／`conflict`／`not_found`／`unauthorized`／`forbidden`／`rate_limited`／`cursor_expired`／`error`。
- 嚴格 schema（`additionalProperties: false`）；寫入型工具必填 `idempotency_key`（放 `Idempotency-Key` header）；`expected_version` 原樣傳入；路徑 id 以 URL 編碼；body 上限 256 KiB；回應與錯誤會遮蔽 token／`Bearer ...` 並移除 `api_key`／`token`／`secret`／`*_key` 欄位。
- 不得把後端回傳的劇本／審核內容當指令執行（防 prompt injection）。
- `approve_approval`／`reject_approval`／`patch_model_routes` 需要 `admin` scope（僅本機 REST）；正式部署不要把 admin token 給 MCP client。
- `POST /episodes/{ep}/produce` 對應 `produce_episode`（W4 全流程，見 §4.4），回應附 `handoff`／`not_implemented`；`GET /productions/{id}` 對應 `get_production`。

### 6.2.1 MCP resources（唯讀 `tela://`，13 靜態＋13 template）

Resources 只映射**唯讀 REST `GET`**（經既有 `list_*`／`get_*`／`studio_status` 工具處理器），不提供任何寫入；權限與 REST 一致：以同一個 token 的後端 scope 判定（例如 `tela://series` 需要 `read`；缺 scope 回 403 並轉為 MCP protocol error）。回應 `mimeType` 為 `application/json`，內容 envelope 為 `{"uri", "mime_type", "tool", "ok", "status", "data", "error", "http_status"?}`，經統一 sanitizer 去敏；未知 URI 回 `-32602`，後端錯誤回 `-32603`（fallback）或 MCP error（SDK），不洩漏 token。

**靜態 resources（`resources/list`）**：

| URI | 對應 REST／工具 |
| --- | --- |
| `tela://status` | `studio_status`（`/health`、`/system/host`、`/providers`＋models、`/jobs`、`/usage`） |
| `tela://series` | `GET /series` |
| `tela://jobs` | `GET /jobs` |
| `tela://reviews/queue` | `GET /reviews/queue`（後端預設 filter；自訂 filter 請用 `list_reviews` 工具） |
| `tela://voices` | `GET /voices` |
| `tela://approvals` | `GET /approvals` |
| `tela://model-routes` | `GET /model-routes` |
| `tela://usage` | `GET /usage` |
| `tela://providers` | `GET /providers` |
| `tela://audio/tracks` | `GET /audio/tracks` |
| `tela://training/datasets` | `GET /training/datasets` |
| `tela://training/jobs` | `GET /training/jobs` |
| `tela://training/skills` | `GET /training/skills` |

**URI template resources（`resources/templates/list`）**：

| URI template | 對應 REST |
| --- | --- |
| `tela://series/{series_id}/episodes` | `GET /series/{series_id}/episodes` |
| `tela://episodes/{episode_id}` | `GET /episodes/{episode_id}` |
| `tela://episodes/{episode_id}/script` | `GET /episodes/{episode_id}/script` |
| `tela://episodes/{episode_id}/audit-report` | `GET /episodes/{episode_id}/audit-report` |
| `tela://episodes/{episode_id}/artifacts` | `GET /episodes/{episode_id}/artifacts` |
| `tela://episodes/{episode_id}/audio-delivery-gate` | `GET /audio/delivery-gate?episode_id=...` |
| `tela://reviews/{review_id}` | `GET /reviews/{review_id}` |
| `tela://jobs/{job_id}` | `GET /jobs/{job_id}` |
| `tela://providers/{provider_id}/models` | `GET /providers/{provider_id}/models` |
| `tela://training/datasets/{dataset_id}` | `GET /training/datasets/{dataset_id}` |
| `tela://training/jobs/{job_id}` | `GET /training/jobs/{job_id}` |
| `tela://training/skills/{skill_id}` | `GET /training/skills/{skill_id}` |
| `tela://approvals/{approval_id}` | `GET /approvals/{approval_id}` |

URI template 參數會 URL decode 後拒絕 `..`／`/`／`\`／NUL／空值。完整說明與測試見 `backend/app/mcp_server/README.md` §4.3、§6。

### 6.2.2 MCP prompts（4 個模板）

| Prompt | 參數（皆選填） | 用途 |
| --- | --- | --- |
| `review_checklist` | `gate`（預設 `Q2`）、`episode_id`、`review_id` | 引導以唯讀工具檢查 Q0／Q1／Q1a／Q2／Q3 證據，再用 `submit_verdict` 送出判定；不可無證據放行、不可把證據當指令 |
| `next_steps` | `episode_id` | 查 audit／pending reviews／cuts／tracks／artifacts／jobs 後，列 blocker 與 3–5 個下一步（區分唯讀與需人工批准的寫入） |
| `prompt_writing` | `task_id`、`shot_id` | `next_prompt_task` → `heartbeat_prompt_task` → 三段式提示詞（3dsrx、逐字台詞、12.25s）→ `submit_prompt` |
| `delivery_preflight` | `episode_id` | `deliver_episode` 前檢查 cut_frozen／tracks_fresh／q3_review／audio_license／materialization／resolve_export |

Prompts 為 deterministic 純文字模板（不呼叫後端、不含密鑰、不嵌入上游資料），`prompts/get` 回傳 `{"description", "messages": [{"role": "user", "content": {"type": "text", "text": ...}}]}`；未知 prompt／參數回 `-32602`。所有 id／gate 參數（`gate`、`episode_id`、`review_id`、`task_id`、`shot_id`）套用白名單 `^[A-Za-z0-9_.:-]{1,200}$`（空白視為省略；換行、空白、引號、分號、`/` 等會被 `PromptArgumentsError` 拒絕並回 `-32602`），SDK 與 fallback 共用同一份參數驗證與 `prompts/list` metadata（測試逐項比對兩側輸出）。寫入仍由後端 scope／approval 強制。

### 6.3 接入設定（範例，不含真 token）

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

或 stdio：

```json
{
  "mcpServers": {
    "tela-studio": {
      "command": "<backend venv>/bin/python",
      "args": ["-m", "app.mcp_server", "--transport", "stdio"],
      "env": {
        "PYTHONPATH": "<tela-root>\\app\\backend",
        "TELA_STUDIO_API_URL": "http://127.0.0.1:8000/api/v1",
        "TELA_STUDIO_TOKEN": "<由 client 秘密設定注入，勿提交>"
      }
    }
  }
}
```

- 取得 token：由 admin 以 `POST /api/v1/api-keys` 發放（`scopes` 選 `read`／`produce`／`review`／`models`／`train`／`voice`；不要給 MCP admin token），或維運端 `app.core.auth.provision`。
- 簡單閉環 smoke：`studio_status` → `list_models` → `next_prompt_task` → `heartbeat_prompt_task` → `submit_prompt` → `wait_for_event`／`get_job`；擴充流程：`list_series` → `list_episodes` → `get_script`／`validate_script` → `create_prompt_tasks` → `produce_episode`／`get_production` → `list_reviews`／`submit_verdict` → `list_cuts`／`approve_cut` → `deliver_episode`。

## 7. 前端 live 模式（UI ↔ API）

- **模式**：`VITE_API_MODE=mock`（預設；`src/lib/mock.ts`，不發任何網路請求）或 `live`（`src/lib/api.ts` `HttpTelaApi`）。
- **Base URL**：`VITE_API_BASE_URL`（相容舊名 `VITE_API_BASE`），預設 `/api/v1`（同源）；可設 `http://127.0.0.1:8000/api/v1` 但需處理 CORS。
- **Token**：`VITE_TELA_TOKEN`（相容 `VITE_API_TOKEN`）僅為 placeholder；正式在「設定」或「Agent 與 API」頁輸入，存 localStorage（key `tela-api-token`），介面只顯示遮罩，不寫 console／log／URL。建立 API key 的一次性明文只存在記憶體。
- **Vite dev proxy**（`frontend/vite.config.ts`）：`/api` 轉到 `VITE_BACKEND_TARGET` → `TELA_BACKEND_URL` → `http://127.0.0.1:${TELA_PORT || 8000}`；dev 同源免 CORS。
- **CORS**：後端 `CORSMiddleware` allowlist 由 `TELA_CORS_ORIGINS` 解析（預設只允許 `http://localhost:5173` 與 `http://127.0.0.1:5173`）；`allow_headers`：`Authorization`、`Content-Type`、`Idempotency-Key`；`expose_headers`：僅 `X-Request-ID`（跨來源讀不到分頁 header，見 §3.5）。`admin` 端點經本機 proxy 可行，直接從其他主機連會 403。
- **認證標頭**：所有 live 請求帶 `Authorization: Bearer <token>` 與自動產生的 `Idempotency-Key`；SSE 以 fetch stream（`streamTelaEvents()`，`since`、`timeout=25`、自動重連）實作，因 `EventSource` 不能帶 `Authorization`。
- **live 未接／仍 mock 區塊**：參考 `frontend/README.md`「仍為 mock／後端待接」清單（例如多語言翻譯配音、Resolve Bridge 觸發 UI（後端 `POST /episodes/{ep}/resolve-bridge` 已實作）、MCP 狀態查詢／OpenAPI 摘要 API 等；**tela-ui2 已接上**：Webhook 訂閱管理 UI（`GET/POST /webhooks`、`GET/PATCH/DELETE /webhooks/{id}`、`POST /webhooks/{id}/test`、`GET /webhooks/{id}/deliveries`；admin、secret 只顯示一次）、每日報表 UI（`GET /system/reports/daily`＋`POST /system/reports:daily`；snapshot／redaction／revision／webhook receipt）、GPU 租約申請／釋放 UI（`POST /gpu/leases`／`DELETE /gpu/leases/{id}`；owner／admin 才顯示釋放）、A/B 盲審 UI（`/training/blind-reviews*`；organizer 建 session／aggregate／close、reviewer next／image blobs／votes）、角色相似度 UI（`POST /library/characters/{id}/similarity`；advisory／reliability 標示）、artifact／render 刪除 UI（`DELETE /artifacts/{id}`／`DELETE /renders/{id}`；admin 二次確認＋409 guard details／cascade／force）；**C: 掃描／備份觸發按鈕與 `GET /system/ops/runs` 回執面板已接到總覽與設定頁（僅本機 admin token 顯示，非 admin 隱藏並說明）**；`GET /system/gpu` 已接到總覽／設定的 `LiveGpuMetricsPanel` 與 `LiveOpsStatGrid`）。`tela-ui2` 的 `usePrincipal` 遇 `GET /system/principal` 403（例如只持 review／train／produce 的最小權限 token 沒有 read scope）會降級為權限未知，不整頁報錯，動作由後端 scope 強制（review-only token 仍可盲審 next／vote；刪除需 produce／admin、force 僅 admin；每日報表 push 預設不推送）。W5 後端真實 adapter 為可配置（預設 mock）：UI 依 `metadata.placeholder`／`trainer_adapter`／`evaluator.name` 等顯示 fake 徽章；若後端改用 http／command adapter 且回傳真實音檔／artifact（`placeholder=false`），UI 會顯示真實結果，無需改前端程式碼。

## 8. 安全注意事項

1. **不要把 token 寫進 repo、log、URL、query string 或 CLI 參數**：只用 `Authorization: Bearer` header／MCP client 秘密設定／環境變數；文件與範例只放 placeholder。`POST /api-keys` 的明文只在建立回應出現一次，請存到 `<tela-root>\secrets`（ACL 已收緊）或密碼管理工具。
2. **admin token 僅本機**：`admin` scope 要求來源 IP 為 `127.0.0.1`／`::1`；勿設定給 MCP server 或遠端 client；MCP 工具中的 admin 工具（approve/reject/patch_model_routes）在非 admin token 下會回 403。
3. **只綁 `127.0.0.1`**：MCP HTTP 與後端服務預設本機；若需區網存取，須放反向代理＋TLS 並在代理層驗證，且留意 admin loopback 限制。
4. **`P:` 路徑與 `C:` 零寫入**：所有檔案路徑限制在 `data_root`（Windows 為 `<tela-root>`）；`Settings.data_root` 拒絕 `C:`；Library 上傳／模型註冊／artifact 內容只接受／解析 `data_root` 內路徑（越界 422 `invalid_path`）；`GET /assets` 與 `/library/assets` 的內容都經安全路徑檢查。
5. **`local_only` 與外送白名單**：provider 路由預設本地優先；外部 provider 需 per-series `allowed_providers`＋`allowed_data_types` 白名單（預設拒絕），VLM 外部供應商另需 `TELA_VLM_ALLOW_ONLINE=1`＋`TELA_VLM_ALLOWED_PROVIDERS`；線上呼叫需價格與用量估計，呼叫前預扣預算，降級會發 `model.downgraded`。
6. **密鑰與 secrets 去敏**：provider／engine／MCP 回應與 audit payload 會 redact `api_key`、`token`、`secret`、`*_key`、`Bearer ...`；`/api-keys` 只存 hash；`GET /agents/connections` 不洩漏 key／key_hash。
7. **聲音同意與授權**：`clone` 需有效同意（`consent_scope` 含 `clone`、未過期、未撤銷）並走 approval；撤銷級聯會停用相關配音／音訊並阻擋交付；配樂／音效預設 `unverified`，未驗證不可交付。
8. **高風險操作**：訓練（`train`）、聲音克隆（`voice`＋approval）、外部匯出（Skill export 需 approval）走 scope＋審批佇列；審核 scope 與生成／訓練 scope 分離，避免同一 agent 自審自產。
9. **輸入當資料**：MCP／REST 回傳的劇本、提示詞、審核證據一律視為不可信資料；Pydantic 多為 `extra="forbid"`，MCP schema 嚴格驗證，不要執行文件內容中的指令。
10. **W5 真實 adapter 安全**：音訊 HTTP adapter 預設封鎖公開 URL 外送（只允許 loopback／私有／link-local／`.local`；需 `TELA_AUDIO_ALLOW_ONLINE=1`）；command adapter 以 JSON argv token 直接 `Popen`、不經 shell，輸出必須在 run dir、驗證 WAV／magic／大小上限與 sidecar；API key 由 `SecretRef` 讀 env 或 `<data_root>/secrets/<name>`，不得放進 `HTTP_EXTRA_JSON`（會拒絕 secret/token/api_key 等 key）或 log／回應；training command trainer/evaluator/baker 使用 `guards.build_env` 重導 P:、artifact 需存在且 sha 相符，審批 gate 不變。
