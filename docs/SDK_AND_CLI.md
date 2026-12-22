# Tela Studio Python SDK 與 CLI

本文件說明 `sdk/`（套件名 `tela-studio-sdk`，import 名稱 `tela_studio`）提供的 **Python SDK** 與 **`tela-studio` CLI**：涵蓋端點、錯誤／重試／逾時策略、分頁、安裝與用法、測試與本機冒煙紀錄，以及目前刻意不覆蓋的範圍。API 本身完整清單見 [`API_AND_MCP.md`](API_AND_MCP.md)；此處只包裝 `/api/v1` 182 paths 中常用的子集，**不是**完整 OpenAPI 生成客戶端。

## 1. 範圍與設計

- **純標準庫**：`sdk/tela_studio/` 只用 Python 標準庫（`urllib.request`、`json`、`argparse`…），不依賴 `requests`／`httpx`，不需要 backend 的虛擬環境；不 import backend 套件、不直接讀寫 SQLite。
- **認證與 backend 一致**：token 只放在 `Authorization: Bearer <token>` header，與 MCP client 相同；預設 base URL 為 `http://127.0.0.1:8000/api/v1`（`Settings.port` 預設 8000）。Bare origin（`http://127.0.0.1:8000`）會自動補上 `/api/v1`；明確路徑（`…/api/v1`）保留並去掉尾斜線。
- **不跟隨 redirect、不走環境 proxy**：內建 `UrllibTransport` 關閉 redirect 與 `HTTP(S)_PROXY`（`ProxyHandler({})`），避免 bearer token 被帶到其他 origin；`repr(client)`／錯誤訊息／錯誤 details 均會遮蔽 token（含 `Bearer …` 樣式）。
- **統一錯誤**：所有失敗都是 `TelaStudioError` 子類，帶 `code`、`message`、`details`、`status_code`、`request_id` 與 `method`／`path`；API 回應的 `code`／`details`／`request_id`（body 或 `X-Request-ID` header）會原樣保留。
- **安全重試**：只有 `GET`／`HEAD`，或帶 `Idempotency-Key` 的寫入會被重試；沒有 key 的 `POST`／`PUT` 不會被自動重送。重試狀態預設 `408`／`429`／`502`／`503`／`504` 與連線／逾時錯誤，指數退避（預設 0.5s 起、上限 8s），支援 `Retry-After`（秒數或 HTTP date，單次最多等 30s）。
- **可注入 transport／sleep／clock**：測試以 fake transport 覆蓋成功／錯誤／重試／逾時；integration 測試用 FastAPI `TestClient` 轉接器打真 app；CLI 另有以 uvicorn 隨機埠啟動真 app 的 HTTP 冒煙。

## 2. 安裝與設定

在 repo 根目錄：

```bash
python -m pip install -e sdk
tela-studio --version          # tela-studio 0.1.0
python -m tela_studio --help   # 不經 console script 也能執行
```

SDK 套件設定在 `sdk/pyproject.toml`（`requires-python >= 3.12`、零 runtime 依賴）；backend 的 `pyproject.toml` 也已把 `../sdk` 加進 pytest `pythonpath`，CI 會安裝 `-e ../sdk` 並把 `../sdk` 納入 ruff／compileall。

### 2.1 環境變數

| 變數 | 說明 |
| --- | --- |
| `TELA_STUDIO_URL` | API base URL（含 `/api/v1`；bare origin 會補 `/api/v1`）。優先於下兩者。 |
| `TELA_STUDIO_API_URL`／`TELA_STUDIO_BASE_URL` | 相容既有 MCP／文件命名的別名（`TELA_STUDIO_URL` 未設時使用）。 |
| `TELA_STUDIO_TOKEN` | API key（bearer token）。建議只放 env，不放指令列。 |
| `TELA_STUDIO_TIMEOUT` | 單次請求逾時秒數（預設 `10`；非數字或 ≤0 忽略）。 |
| `TELA_STUDIO_RETRIES` | 重試次數（預設 `2`；非整數或 <0 忽略）。 |

CLI 全域選項：`--base-url URL`、`--token TOKEN`、`--timeout SECONDS`、`--retries N`、`--json`；可放在子命令前或後。`--token` 僅為方便覆寫，正式使用建議 `TELA_STUDIO_TOKEN`。SDK 端對應 `Client.from_env(...)`，明確傳入的 keyword 會覆寫 env。

## 3. Python SDK

### 3.1 快速開始

```python
from tela_studio import ApiError, Client, TelaStudioError

client = Client("http://127.0.0.1:8000/api/v1", token="<api-key>", timeout=10, retries=2)
# 或：client = Client.from_env()

print(client.status())
series = client.create_series("My Series", id="s1", segment_count=2, idempotency_key="series-1")
episode = client.create_episode("s1", title="Ep 1", target_sentences=["Hello!"], idempotency_key="ep-1")

submitted = client.submit_render(
    "a happy dog running on the sunny beach",
    frames=24,
    fps=24,
    idempotency_key="render-1",
)
job = client.wait_for_job(submitted["job_id"], timeout=300, poll_interval=1.0)

try:
    delivered = client.deliver("EP01", cut_id="cut_1", mode="strict", idempotency_key="dlv-1")
except ApiError as exc:
    print(exc.code, exc.status_code, exc.details, exc.request_id)
```

### 3.2 覆蓋端點（44 個端點方法＋`iter_assets` 分頁迭代輔助）

| SDK 方法 | HTTP 端點 | 說明 |
| --- | --- | --- |
| `health()` | `GET /health` | 免認證健康檢查 |
| `status()` | `GET /health`＋`GET /system/host` | 回 `{"health": …, "host": …}` |
| `get_gpu()` | `GET /system/gpu` | 唯讀 GPU 即時指標（無 GPU／非 NV 回 `status=unknown`） |
| `list_gpu_leases(...)` | `GET /gpu/leases` | 可選 `state`／`job_type`／`active`／`limit` |
| `list_ops_runs(...)` | `GET /system/ops/runs` | 可選 `kind`（`c_scan`／`backup`）、`limit` |
| `get_ops_run(run_id)` | `GET /system/ops/runs/{run_id}` | 單筆 ops run 回執 |
| `list_series()` | `GET /series` | 系列清單 |
| `create_series(name, ...)` | `POST /series` | 其餘 keyword 欄位對應 `SeriesCreate`；支援 `idempotency_key` |
| `get_series(series_id)` | `GET /series/{series_id}` | 系列詳情 |
| `list_episodes(series_id)` | `GET /series/{series_id}/episodes` | 集數摘要清單 |
| `create_episode(series_id, ...)` | `POST /series/{series_id}/episodes` | 其餘 keyword 欄位對應 `EpisodeCreate`；支援 `idempotency_key` |
| `get_episode(episode_id)` | `GET /episodes/{episode_id}` | 集數詳情（含 shots） |
| `get_script(episode_id)` | `GET /episodes/{episode_id}/script` | 目前劇本／分鏡版本 |
| `put_script(episode_id, script, expected_version=...)` | `PUT /episodes/{episode_id}/script` | 樂觀鎖寫入；可帶 `source`／`idempotency_key` |
| `submit_render(prompt, ...)` | `POST /renders`（202） | 自由生成；`type`（`video`／`first_frame`）與 `frames`／`fps`／`engine`／`seed` 等欄位；支援 `idempotency_key` |
| `get_render(render_id)` | `GET /renders/{render_id}` | render 紀錄 |
| `get_job(job_id)` | `GET /jobs/{job_id}` | job＋render＋events |
| `cancel_job(job_id, expected_version=...)` | `POST /jobs/{job_id}/cancel` | 可選樂觀鎖版本 |
| `wait_for_job(job_id, timeout=300, poll_interval=1.0)` | 輪詢 `GET /jobs/{job_id}` | 終止／停止狀態 `succeeded`／`failed`／`cancelled`／`parked` 回傳最終 job；逾時丟 `WaitTimeoutError` |
| `review_queue(subject_type=, gate=, status=)` | `GET /reviews/queue` | 待審佇列（QA） |
| `get_audit_report(episode_id)` | `GET /episodes/{episode_id}/audit-report` | 單集審計／gate 報告（QA） |
| `deliver(episode_id, ...)` | `POST /episodes/{episode_id}/deliver` | `cut_id`／`mode`／`template`／`fps`／`fit`／`burn_in`／`include_stems`／`force_reassemble`／`note`；支援 `idempotency_key` |
| `resolve_export(episode_id, format="fcpxml", force=False, cut_id=None)` | `GET /episodes/{episode_id}/resolve-export` | 回傳含 `content`（FCPXML／EDL 文字）與 validation／relink／checksums |
| `list_webhook_outbox(status=, episode_id=, limit=)` | `GET /webhooks/outbox` | 失敗／blocked／sending 的交付 webhook outbox |
| `resend_webhook(outbox_id)` | `POST /webhooks/outbox/{outbox_id}/resend` | 重送 outbox webhook |
| `list_assets(limit=, offset=, ...)` | `GET /assets` | 可選 `kind`／`episode_id`／`license_status`／`status`／`source`（後端實際過濾）；回傳 `Page`（讀 `X-Total-Count`／`X-Limit`／`X-Offset`／`X-Next-Offset`） |
| `iter_assets(...)`（輔助） | 多頁 `GET /assets` | 依 `X-Next-Offset` 迭代全部資產（防止原地迴圈） |
| `get_system_status(recent_limit=)`（tela-ui3） | `GET /system/status` | 唯讀系統彙總（service／disk／gpu／gpu_history／c_scan／c_scan_history／backups／jobs；`recent_limit` 0–50） |
| `get_system_disk()` | `GET /system/disk` | 唯讀 data_root 磁碟用量 |
| `get_system_gpu()` | `GET /system/gpu` | `get_gpu()` 別名（唯讀即時 GPU 指標） |
| `get_gpu_history(hours=, limit=, gpu_index=)` | `GET /system/gpu/history` | GPU 歷史時間序列＋每卡／per-process 摘要（`hours` 0.05–720、`limit` 1–5000、`gpu_index` 0–64） |
| `get_c_scan_status()` | `GET /system/c-scan` | C: 掃描 baseline／allowlist 唯讀摘要（`scan_executed=false` 不偽造） |
| `get_c_scan_history(limit=, include_findings=, alerts_only=)` | `GET /system/c-scan/history` | 掃描歷史、diff 與告警（預設不含 finding 路徑） |
| `get_openapi_summary()` | `GET /system/openapi-summary` | OpenAPI path／operation 計數、分組、tags、schema digest |
| `list_system_backups()` | `GET /system/backups` | 備份回執摘要（無則 `status=none`） |
| `get_resolve_bridge_auto(episode_id, limit=)` | `GET /episodes/{episode_id}/resolve-bridge/auto` | deliver 自動觸發的 Resolve Bridge auto runs 清單 |
| `retry_resolve_bridge_auto(episode_id, run_id)` | `POST /episodes/{episode_id}/resolve-bridge/auto/{run_id}/retry` | 重試失敗的 auto run（202） |
| `create_blind_review(pairs, title=, job_id=, skill_id=, series_id=, idempotency_key=)` | `POST /training/blind-reviews`（201） | organizer 建立 A/B 盲審 session（pairs 1–64；server 產生隱藏 salt 不回傳） |
| `get_blind_review(session_id)` | `GET /training/blind-reviews/{session_id}` | organizer view（items 映射／votes／warning） |
| `next_blind_review_item(session_id)` | `POST /training/blind-reviews/{session_id}/next` | reviewer 取下一筆不透明 A/B item（review scope） |
| `get_blind_review_image(session_id, item_id, side)` | `GET /training/blind-reviews/{s}/items/{i}/image/{a\|b}` | 回傳去 metadata 圖片的 raw bytes（`bytes`；非 JSON） |
| `submit_blind_review_vote(session_id, item_id, vote, idempotency_key=)` | `POST /training/blind-reviews/{session_id}/votes` | 投票（a／b／tie／both_bad／skip） |
| `close_blind_review(session_id, idempotency_key=)` | `POST /training/blind-reviews/{session_id}/close` | 關閉 session（冪等） |
| `get_blind_review_aggregate(session_id, include_unblinded=)` | `GET /training/blind-reviews/{session_id}/aggregate` | 以 server mapping 匯總（預設排除 unblinded 票） |
| `character_similarity(character_id, candidate_ids=, threshold=, mode=, include_details=)` | `POST /library/characters/{character_id}/similarity` | 角色卡相似度（produce\|admin；可選 candidate_ids／threshold／mode／include_details） |

另有公開低階入口 `client.request(method, path, params=…, json_body=…, idempotency_key=…, timeout=…, expect_json=False) -> ApiResponse`（`status_code`／`headers`／`data`／`text`／`body` raw bytes，`content` 為 `body` 別名）供未包裝端點使用；預設 `expect_json=False` 不強制 JSON，適合 SVG 縮圖、檔案下載與 SSE，JSON 回應仍會在 `data` 提供解析結果；`expect_json=True` 才套用與包裝方法相同的嚴格 JSON 驗證。`ApiResponse.ok`／`header(name)` 可讀 header。`Client` 參數：`timeout`（預設 10s）、`retries`（預設 2）、`retry_backoff`（0.5s）、`retry_backoff_max`（8s）、`retry_statuses`（408/429/502/503/504）、`transport`、`sleep`、`clock`、`user_agent`。

```python
# Low-level raw access (non-JSON 2xx allowed by default):
thumb = client.request("GET", "/assets/r1/thumb")
assert thumb.body.startswith(b"<svg")          # raw bytes; .text is decoded text
events = client.request("GET", "/events", params={"since": 0})  # text/event-stream raw
strict = client.request("GET", "/health", expect_json=True)      # strict JSON
```

### 3.3 錯誤型別

```text
TelaStudioError(Exception)
├── ApiError             # 非 2xx HTTP 回應；status_code / code / details / request_id
├── TransportError       # 逾時或連線失敗（code=upstream_timeout / upstream_unreachable）
└── WaitTimeoutError     # wait_for_job 逾時（details.job_id / last_status / timeout_seconds）
```

- `ApiError`：`code` 取後端 `ApiError` body 的 `code`（如 `delivery_gate_failed`、`stale_version`、`idempotency_conflict`、`job_not_cancellable`、`forbidden`、`unauthorized`、`invalid_input`）；`details` 保留結構化內容（`gates`／`reasons`／`fields`／`current_version` 等）；`request_id` 取 body 或 `X-Request-ID`；非 JSON 的錯誤回應 fallback `code="http_<status>"`、message `Tela Studio API returned HTTP <status>`，若是 5xx 且 body 非 JSON，`details.body` 會附上 scrub 後的前 500 字元方便排障。`ApiError.retryable` 對 408／429／502／503／504 為 true，與預設 `retry_statuses` 一致（重試耗盡後仍會拋出最後一個錯誤）。
- **2xx 回應驗證**：包裝方法（`_json`）與 `request(..., expect_json=True)` 嚴格要求 JSON——2xx body 必須可解析 JSON；`Content-Type` 非 JSON（`application/json` 或 `*+json` 以外）或解析失敗會拋 `ApiError(code="invalid_response", status_code=<2xx>)`，不再靜默回傳 `{}`；`Content-Type` 缺失但 body 是合法 JSON 仍可接受（非 JSON 則 `invalid_response`）。空 body 只允許 `204`／`205`（及空 body `HEAD`）；`204` 經 `_json` 包裝的方法回 `{}`，其他空 body 2xx 會拋 `invalid_response`。JSON 解析失敗時 `details.body` 附 scrub 後的前 500 字元。低階 `request()` 預設 `expect_json=False` 不套用上述檢查，回傳 raw `body`／`text`／`headers`（JSON content-type 仍嘗試填 `data`），可用來打 `/assets/{id}/thumb`（SVG）、`/assets/{id}/content`／交付下載（`FileResponse`）與 `/events`（`text/event-stream`）。
- 客戶端本地驗證錯誤（空 id、非法 `Idempotency-Key`、非 `/` 開頭 path、非法 `timeout`／`poll_interval`）為 `TelaStudioError(code="invalid_input")`，不會送出請求。CLI 的本機設定錯誤（非法 `--base-url`／`--timeout`／`--retries` 或非法 env base URL）會包成同樣的 `invalid_input` 錯誤並輸出正常錯誤格式（即使 `--json` 也不會有 raw traceback）；`resolve-export --out` 寫檔失敗為 `TelaStudioError(code="io_error", details.path=…)`。
- `to_dict()` 產生穩定的 `{code, message, details, status_code?, request_id?, method?, path?}`，CLI 的 `--json` 錯誤即使用此形狀。

### 3.4 重試與逾時策略

| 項目 | 行為 |
| --- | --- |
| 預設逾時 | `Client(timeout=10.0)`；每次呼叫可用 `request(..., timeout=…)` 覆寫，`wait_for_job` 的 `timeout` 是總等待上限（`GET /jobs` 每次仍用 client timeout）。 |
| 可重試方法 | `GET`／`HEAD`，或任何帶 `Idempotency-Key` 的寫入（`POST /series`、`POST /renders`、`PUT /script`、`POST /deliver`…）。未帶 key 的 `POST`／`PUT` 不重試。 |
| 可重試狀態 | `408`、`429`、`502`、`503`、`504`（可透過 `retry_statuses` 覆寫）；`400`／`401`／`403`／`404`／`409`／`422` 不重試。 |
| 重試間隔 | `retry_backoff * 2**attempt`，上限 `retry_backoff_max`；有 `Retry-After` 時改用其秒數／HTTP date（上限 30s）。 |
| 傳輸錯誤 | 連線失敗與逾時視為可重試（同上方法限制），耗盡後 `TransportError`（`details.endpoint`、`details.attempts`）。 |
| `wait_for_job` | 先立即輪詢一次；非停止狀態依 `poll_interval` 等待至 `timeout`；到 deadline 仍非停止狀態丟 `WaitTimeoutError`。`succeeded`／`failed`／`cancelled`／`parked`（重試次數用盡、不會自動再跑，需人工重試）都會回傳 job 文件（不自動當例外），由呼叫端檢查 `status`／`last_error`；可用 `terminal_states=` 自訂。 |

### 3.5 分頁

`GET /assets` 等 Library 清單以 `limit`（1–500）／`offset` 分頁並回 `X-Total-Count`、`X-Limit`、`X-Offset`、`X-Next-Offset`。SDK：

```python
page = client.list_assets(limit=2, offset=0, kind="render")
page.items, page.total, page.limit, page.offset, page.next_offset, page.has_more

for asset in client.iter_assets(limit=100, kind="render"):
    ...
```

`GET /assets` 後端支援的過濾參數（SDK／CLI 同名轉送，過濾後再分頁，`X-Total-Count` 為過濾後總數）：
- `kind`：比對 view 的 `kind`／`type`／`artifact_kind`（如 `render`、`music`、`delivery_artifact`、`srt`）。
- `episode_id`：精確比對 `view.episode_id`；render 由 `shot_id → episode_id` 補齊並出現在 view 的 `episode_id`。
- `license_status`：只對有授權欄位的 `audio_asset` 生效（render／artifact／voice 不算 `unverified`，不會被此過濾選中）。
- `status`：比對各家族自己的 `status`（audio 的 `ready`、artifact 的 `ready`、render 的 `succeeded`／`rendered`、voice 的 `active` 等）。
- `source`：聚合來源家族標籤，值為 `audio_asset`／`delivery_artifact`／`render`／`voice_profile`（view 同步回傳 `source`）。
- 空字串、超過長度或含控制字元的過濾值回 422 `invalid_input`（`details.fields` 指欄位）。
- 命名注意：`/assets` 的 `source` 是**聚合記錄來源（record origin）**；`/library/assets` 的 `source` 是**素材出處（provenance）**（例如前端顯示的 `'ACE-Step 1.5（MIT）'`）。兩端點同名不同義，`list_assets(source=...)` 只作用於 `/assets`（record origin），不會過濾 `/library/assets` 的 provenance。

`list_assets` 若後端未給 `X-Next-Offset` 但 `X-Total-Count` > 目前已取數量，會自行推算下一頁 offset；`iter_assets` 遇空頁、無下一頁或 `next_offset <= offset` 即停。CLI `assets list` 同樣輸出 `items`／`total`／`limit`／`offset`／`next_offset`／`has_more`，加 `--all` 時走 `iter_assets` 取全部。

## 4. CLI（`tela-studio`）

```bash
export TELA_STUDIO_URL=http://127.0.0.1:8000/api/v1
export TELA_STUDIO_TOKEN=<api-key>

tela-studio status
tela-studio --json status
tela-studio episodes list s1
tela-studio render submit --prompt "a dog on the beach" --frames 24 --fps 24 --wait
tela-studio render wait <job_id> --wait-timeout 60 --poll-interval 0.5
tela-studio render cancel <job_id> --expected-version 2
tela-studio qa report e1
tela-studio deliver EP01 --cut-id cut_1 --mode strict --template 1080p
tela-studio resolve-export EP01 --format fcpxml --out EP01.fcpxml
tela-studio gpu
tela-studio system status --recent-limit 5
tela-studio system gpu-history --hours 24 --limit 100
tela-studio system c-scan-history --limit 10 --alerts-only
tela-studio system openapi-summary
tela-studio ops runs --kind backup --limit 10
tela-studio webhooks list --status failed
tela-studio assets list --limit 100 --kind render
```

### 4.1 子命令一覽

| 指令 | 對應 SDK／端點 | 常用選項 |
| --- | --- | --- |
| `status` | `GET /health`＋`/system/host` | `--json` |
| `series list`／`series show ID`／`series create NAME` | `/series` GET／POST | `--id`、`--width`、`--height`、`--aspect`、`--fps`、`--segment-count`、`--character`（可重複）、`--audio-policy`、`--idempotency-key` |
| `episodes list SERIES_ID`／`episodes show EPISODE_ID`／`episodes create SERIES_ID` | `/series/{id}/episodes`、`/episodes/{id}` | `--id`、`--number`、`--title`、`--target`（可重複）、`--segment-count`、`--priority`、`--idempotency-key` |
| `render submit [PROMPT]` | `POST /renders` | `--prompt`、`--type video\|first_frame`、`--engine`、`--frames`、`--fps`、`--seed`、`--checkpoint`、`--preset`、`--priority`、`--idempotency-key`、`--wait`、`--wait-timeout`、`--poll-interval` |
| `render wait JOB_ID` | 輪詢 `GET /jobs/{id}` | `--wait-timeout`（預設 300s）、`--poll-interval`（預設 1s） |
| `render cancel JOB_ID` | `POST /jobs/{id}/cancel` | `--expected-version` |
| `render show RENDER_ID` | `GET /renders/{id}` | `--json` |
| `qa report EPISODE_ID` | `GET /episodes/{id}/audit-report` | `--json` |
| `qa queue` | `GET /reviews/queue` | `--subject-type prompt\|render\|cut`、`--gate`、`--status` |
| `deliver EPISODE_ID` | `POST /episodes/{id}/deliver` | `--cut-id`、`--mode auto\|strict`、`--template`、`--fps`、`--fit auto\|pad\|crop\|stretch`、`--no-burn-in`、`--no-stems`、`--force-reassemble`、`--note`、`--idempotency-key` |
| `resolve-export EPISODE_ID` | `GET /episodes/{id}/resolve-export` | `--format fcpxml\|edl`、`--force`、`--cut-id`、`--out PATH`（未給 `--json`／`--out` 時把 FCPXML／EDL 內容印到 stdout） |
| `gpu`／`gpu-leases` | `GET /system/gpu`、`GET /gpu/leases` | `gpu-leases --state`、`--job-type`、`--active`、`--limit` |
| `ops runs`／`ops show RUN_ID` | `GET /system/ops/runs[/{run_id}]` | `--kind c_scan\|backup`、`--limit` |
| `webhooks list`／`webhooks resend OUTBOX_ID` | `GET /webhooks/outbox`、`POST …/resend` | `--status`、`--episode-id`、`--limit` |
| `assets list` | `GET /assets` | `--limit`、`--offset`、`--kind`、`--episode-id`、`--license-status`、`--status`、`--source`、`--all` |
| `system status` | `GET /system/status` | `--recent-limit` |
| `system disk`／`system c-scan`／`system c-scan-history`／`system gpu-history`／`system openapi-summary`／`system backups` | `GET /system/disk`、`/system/c-scan`、`/system/c-scan/history`、`/system/gpu/history`、`/system/openapi-summary`、`/system/backups` | `c-scan-history --limit`、`--include-findings`、`--alerts-only`；`gpu-history --hours`、`--limit`、`--gpu-index` |
| `resolve-bridge-auto list EPISODE_ID`／`retry EPISODE_ID RUN_ID` | `GET/POST /episodes/{ep}/resolve-bridge/auto*` | `list --limit` |
| `blind-reviews create`／`show`／`next`／`image`／`vote`／`close`／`aggregate` | `/training/blind-reviews*` | create `--title`、`--job-id`、`--skill-id`、`--series-id`、`--pair BASE\|CANDIDATE[\|PROMPT]`（可重複）、`--idempotency-key`；`next`；`image SESSION ITEM a\|b --out PATH`；`vote --item-id --vote`；`aggregate --include-unblinded` |
| `character-similarity CHARACTER_ID` | `POST /library/characters/{character_id}/similarity` | `--candidate-id`（可重複）、`--threshold`、`--mode auto\|hybrid\|text\|image`、`--no-details` |

全域選項 `--base-url`／`--token`／`--timeout`／`--retries`／`--json` 可放在子命令前或後；`render submit` 的 prompt 接受位置參數或 `--prompt`（兩者皆可）。`render wait` 的等待上限旗標為 `--wait-timeout`，避免與全域請求逾時 `--timeout` 衝突。

### 4.2 輸出與 exit code

- 預設輸出簡短人類可讀文字；加 `--json` 輸出 backend 回應的完整 JSON（pretty-print，保留原始欄位），`status` 為 `{"health":…, "host":…}`，`assets list` 為 `{"items":…, "total":…, "limit":…, "offset":…, "next_offset":…, "has_more":…}`（`--all` 為 `{"items":…, "count":…, "all": true}`）。
- 成功 exit `0`；API／傳輸／等待逾時／本機設定（非法 base URL／timeout／retries）／`--out` 寫檔等錯誤 exit `1`（錯誤寫到 stderr，`--json` 時 stderr 為 `{"error": {code, message, details, status_code, request_id, method, path}}`，stdout 保持乾淨，且不會有 Python traceback）；參數錯誤由 argparse 以 exit `2` 結束。
- token 不會出現在 stdout／stderr／錯誤 JSON／`repr(client)`；`status` 只印 base URL，不印 token。

## 5. 測試與本機冒煙

### 5.1 自動測試（`backend/tests/`）

| 測試檔 | 內容 |
| --- | --- |
| `test_sdk_client.py`（36 tests） | Fake transport 單元測試：base URL 正規化／env／`repr` 不洩漏 token、系列／集數／劇本讀寫、render 提交／查詢／取消、`wait_for_job`（成功／failed／cancelled／parked／逾時）、QA 佇列／audit report、deliver／resolve-export、webhooks、GPU／leases／ops runs、`Page` 與 `iter_assets` 分頁、API 錯誤 code／details／request_id（含 5xx 非 JSON `details.body` 與 scrub）、包裝方法 2xx 非 JSON／空 body 的 `invalid_response`（204／205／HEAD 例外、缺 content-type 的合法 JSON 可接受）、低階 `request()` raw SVG／SSE／空 body／`expect_json=True` 對照、`retry`（408／503／429＋Retry-After 上限）／不重試 4xx 與無 key POST、逾時／連線錯誤映射與重試上限、per-request timeout 覆寫；tela-ui3 新增系統狀態／磁碟／GPU 歷史／C: 掃描歷史／OpenAPI 摘要／備份、resolve-bridge auto、blind review（含 raw image bytes）與 character similarity 方法參數／query／body 斷言。 |
| `test_sdk_integration.py`（5 tests） | 以 `TestClient` 轉接器打真 `create_app()`（真 auth／scope、SQLite、mock 生成 worker、delivery pipeline、resolve-export、assets 分頁與過濾）：完整 series→episode→script→render→wait、idempotency replay／conflict、401／403／404／422、deliver gate 409 details、成功 deliver＋replay＋resolve-export FCPXML＋assets 分頁，以及 `episode_id`／`license_status`／`status`／`source` 過濾確實縮小結果（render 的 `episode_id` 由 shot 補齊）；tela-ui3 新增真 app 系統狀態／歷史／OpenAPI 摘要／resolve-bridge auto 列表／角色相似度與盲審 session 全流程（trainer 建 session、reviewer next／圖片 bytes／投票、aggregate、close 後 409 `blind_review_closed`）。 |
| `test_sdk_cli.py`（13 tests） | Stub client 驗 CLI 參數映射／人類與 JSON 輸出／錯誤格式與 exit code／help／env／timeout／本機設定錯誤（無 traceback、`--json` 結構化）／`--out` 寫檔失敗 `io_error`；另起 **uvicorn 隨機埠**（`127.0.0.1:0`，不用 8765／17860）跑真 app，以真 `urllib` transport 執行 `status`、`series create`、`episodes create/list/show`、`render submit → run_once → wait`、`render submit → cancel`（重複取消 409）、`qa report/queue`、`gpu`／`gpu-leases`、`ops runs`、`assets list`（含 `--all` 與 `--source`／`--episode-id` 過濾）、`webhooks list`、`deliver`／`resolve-export` 錯誤路徑，並以 `python -m tela_studio` 子行程驗 env 設定與 `--help`；tela-ui3 新增 system／resolve-bridge-auto／blind-reviews／character-similarity 子命令參數映射與輸出（含 --out 圖片寫檔）。 |

執行：

```bash
cd backend
python -m pytest tests/test_sdk_client.py tests/test_sdk_integration.py tests/test_sdk_cli.py -q
python -m ruff check . ../sdk ../scripts/adapters ../scripts/resolve
python -m compileall -q app tests ../sdk ../scripts/adapters ../scripts/resolve
```

### 5.2 本機手動冒煙紀錄（本分支）

以本機 uvicorn 隨機埠（實測 port `53534`；未佔用 8765／17860）啟動 `create_app()`，發放 admin token，使用安裝後的 console script 實跑：

```text
tela-studio status --json                                      -> 0  health ok / host Darwin arm64
tela-studio series create "Smoke Series" --id s1 ... --json    -> 0  id=s1
tela-studio episodes create s1 --id e1 ... --json              -> 0  id=e1, 2 shots
tela-studio episodes list s1 --json                            -> 0  [e1]
tela-studio render submit "a happy dog ..." --frames 24 ...    -> 0  job_c937a1946afa queued (run_once -> succeeded)
tela-studio render wait job_c937a1946afa --json                -> 0  status=succeeded
tela-studio qa report e1 --json                                -> 0  audit report v2
tela-studio gpu --json                                         -> 0  status=unknown (不偽造)
tela-studio ops runs --json                                    -> 0  runs=[]
tela-studio assets list --json                                 -> 0  items=[render r_…]
tela-studio deliver e1 --json                                  -> 1  delivery_gate_failed, gates=[cut_frozen]（真 API 錯誤）
```

PR #91 複核修正後另以 uvicorn 隨機埠（實測 port 55281）冒煙過濾與設定錯誤：`tela-studio assets list --source render --json` → 0、只回 `source=render` 的 render；`tela-studio assets list --episode-id missing --json` → 0、`items=[]`／`total=0`；`tela-studio --base-url notaurl status --json` → 1、JSON `invalid_input`（stdout 空、無 traceback）。

（自動測試 `test_cli_real_app_smoke_over_http` 亦在每次 pytest 重跑此流程，且包含 `python -m tela_studio` 子行程。）

本分支本機（macOS、Python 3.15.2）完整結果：`ruff check . ../sdk ../scripts/adapters ../scripts/resolve` 0 issues、`compileall` OK、完整 `pytest -q` **1801 passed, 6 skipped in 226.25s**（含本分支新增 47 SDK/CLI tests＝33＋3＋11，以及 `test_admin_api_assets.py` 新增 1 個 `/assets` 過濾測試）；同步記於 [`IMPLEMENTATION_STATUS.md`](IMPLEMENTATION_STATUS.md) §3.2。

## 6. 限制與未覆蓋

- 僅覆蓋上述 44 個常用端點方法（＋`iter_assets`）；**未覆蓋** SSE `/events` 串流、artifact／asset 內容下載串流、`/library/uploads`、模型註冊、audio／voices／dubbing、training 其餘端點、library 卡片 CRUD、admin `/api-keys`、engine serve 生命週期、`/episodes/{ep}/produce` 等（需要時可用 `client.request(...)` 自行呼叫）。後端沒有 `GET /training/blind-reviews` 列表端點，因此 SDK／CLI 只包裝 session create／get／next／image／vote／close／aggregate，沒有 `list_blind_reviews`。
- 同步 API only；沒有 async client／連線池；每次請求獨立建立 urllib 連線。大批量高頻呼叫請自行封裝或直接用 MCP。
- 重試策略保守：未帶 `Idempotency-Key` 的寫入不自動重試，避免重複建立資源；若要安全重試寫入請自行帶 key。
- 分頁只包 `/assets`（`Page`／`iter_assets`）；`/library/*` 與 `/audit/events` cursor 分頁未包裝。
- `resolve-export` 的 FCPXML／EDL 大字串一次載入記憶體，沒有 streaming；`--out` 只做 UTF-8 寫檔。
- CLI 是薄封裝：不自行執行 ffmpeg、不驗證 cut/gate、不輪詢 production 進度；`deliver`／`resolve-export` 仍受後端 gates（`cut_frozen`／`tracks_fresh`／`q3_review`／`audio_license`）與 admin 限本機規範約束。
- `POST /webhooks` 訂閱管理端點後端尚未實作，SDK／CLI 只提供既有 outbox 列表與 resend。
- 預設 transport 關閉環境 proxy，若部署環境必須經 proxy 才能連 Studio API，請自訂 transport 或直接使用其他 client。
