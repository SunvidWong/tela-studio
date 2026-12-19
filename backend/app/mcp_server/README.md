# Tela Studio MCP server (`tela-studio`)

`backend/app/mcp_server` 是 Tela Studio MVP 的 MCP／Agent Control 層：透過 HTTP 呼叫後端 REST `/api/v1`
（不直接寫 DB、不 import 後端 core、不發外部網路請求），提供第 1 週 MVP 的 7 個工具，並支援
**stdio** 與 **Streamable HTTP** 兩種傳輸。

- 傳輸：stdio（本機子行程；token 由環境變數讀取）＋ Streamable HTTP（每個 request 的
  `Authorization: Bearer <token>` 會傳入 client）。
- 相依：`httpx`、`pydantic`；官方 `mcp` Python SDK（`mcp>=2,<3` 完整支援，測試版本 `2.4.0`；
  `mcp 1.x` 為盡力相容的 FastMCP adapter，測試版本 `1.30.0`）。沒有 SDK 時提供精簡 stdio JSON-RPC
  fallback（不支援 Streamable HTTP，會明確報錯，不會假裝支援）。

## 1. 設定環境變數與 token

| 環境變數 | 預設值 | 說明 |
| --- | --- | --- |
| `TELA_STUDIO_API_URL`（或 `TELA_STUDIO_BASE_URL`） | `http://127.0.0.1:7860/api/v1` | Studio REST API 根路徑（含 `/api/v1`） |
| `TELA_STUDIO_TOKEN` | 無 | Agent 專用 Bearer token（不含 `Bearer ` 前綴）；只放在 env 或 MCP client 的秘密設定，不進 repo、不進 log、不當 CLI 參數 |
| `TELA_STUDIO_TIMEOUT` | `10` | 單次 REST 請求逾時秒數（`wait_for_event` 另受 25 秒硬上限约束） |

**產生／取得 token（由後端管理，不在 MCP 內做）**：

- 計劃書第七／十四節：金鑰由 admin 透過 `POST /api/v1/api-keys` 發放，每個 agent 獨立 token、分 scope
  （MVP 至少 `read`、`produce`、`models`；審核用 `review`；`admin` 只允許本機 REST，**不可**放進 MCP）。
  範例（token 只顯示一次，請存到本機 secret sink，不要貼進 shell history 或 repo）：

  ```sh
  # TELA_ADMIN_TOKEN 只在本機 admin 操作時使用；不要設給 MCP server
  curl -sS -X POST http://127.0.0.1:7860/api/v1/api-keys \
    -H "Authorization: Bearer $TELA_ADMIN_TOKEN" \
    -H "Content-Type: application/json" \
    -d '{"agent":"agent-b-worker","scopes":["read","produce","models"],"series":["ollie"]}'
  ```

- 若主線 `/api-keys` 尚未合併：由後端維運端用既有 provisioning 機制（例如 `app.core.auth.provision`）
  發 token；MCP 端只需要最終的明文 token 與 base URL。
- 把 token 設給目前的 shell（stdio 模式）：

  ```sh
  export TELA_STUDIO_API_URL="http://127.0.0.1:7860/api/v1"
  export TELA_STUDIO_TOKEN="<your-agent-token>"
  ```

- 安全限制：client 以 `trust_env=False` 建立 `httpx.AsyncClient`（不繞經環境 proxy，避免 token 外送），
  `repr()` 不顯示 token，所有上游回應與錯誤訊息都會把 token／`Bearer ...` 樣式內容遮蔽為
  `[REDACTED]`；`list_models`／`studio_status` 會遞迴移除 `api_key`、`token`、`secret`、`*_key` 等欄位。

## 2. 啟動指令

在 `backend` 目錄（或把 `backend` 加進 `PYTHONPATH`）執行：

```sh
# stdio（給 Claude Code / Codex / agent-b / Agent C 以子行程啟動）
python -m app.mcp_server --transport stdio

# Streamable HTTP（預設只綁 127.0.0.1；需要 mcp>=2 SDK）
python -m app.mcp_server --transport http --host 127.0.0.1 --port 7861
# endpoint: http://127.0.0.1:7861/mcp

# 自訂後端 base URL（不含 token；token 一律由 env 或 HTTP header 提供）
python -m app.mcp_server --transport stdio --base-url http://127.0.0.1:7860/api/v1
```

主線合併後可在 `backend/pyproject.toml` 加 console script（本 worktree 不改 pyproject）：

```toml
[project.optional-dependencies]
mcp = ["mcp>=2,<3"]

[project.scripts]
tela-studio-mcp = "app.mcp_server.server:main"
```

之後即可直接 `tela-studio-mcp --transport stdio`。未安裝 `mcp` SDK 時 `--transport stdio` 會自動使用內建
fallback JSON-RPC（`initialize` / `tools/list` / `tools/call`），`--transport http` 會以 exit code 2
結束並提示安裝 SDK。

## 3. 七個 MVP 工具

工具名稱與計劃書第七／十一／十四節一致；**所有工具都回傳嚴格 JSON**，統一格式：

```json
{
  "ok": true,
  "status": "ok",
  "data": {},
  "error": null
}
```

失敗時 `ok: false`，`error` 固定為 `{"code": "...", "message": "...", "details": {...}}`；
若後端有 HTTP 狀態碼，另在結果頂層（與 `error.details`）附上 `http_status`。
後端回傳的劇本、審核圖、工單、模型清單等內容一律視為**資料**，不當指令執行（防 prompt injection）。
所有輸入遵守 `additionalProperties: false`，未知參數會被拒絕；`idempotency_key` 一律放
`Idempotency-Key` HTTP header，不放 request body。

| 工具 | 參數（必填以 * 表示） | 行為／對應 REST |
| --- | --- | --- |
| `studio_status` | 無 | 並行查 `GET /health`、`GET /system/host`、`GET /providers`＋`GET /providers/{id}/models`、`GET /jobs`、`GET /usage`；逐段回報成功／失敗，部分失敗回 `status: "partial"`，全數失敗回 `status: "unknown"`（`reachable: false`），不假裝成功 |
| `list_models` | `provider_id`（選填） | `GET /providers` ＋ 各 provider `GET /providers/{id}/models`；回傳本地／線上 provider、模型、`availability`（`available`/`unavailable`/`unknown`）、`locality`（`local`/`online`/`unknown`）；不含任何 API key（敏感欄位直接移除）。部分 provider 失敗回 `status: "partial"`；provider 有內嵌 `models` 時可退回內嵌清單並標 `models_source: "embedded"` |
| `next_prompt_task` | `idempotency_key`（選填；未給自動產生） | `GET /prompt-tasks?status=open&limit=1` 後 `POST /prompt-tasks/{id}/claim`；成功回 `status: "claimed"`、`data.task`、`data.lease`（`lease_token`、`expires_at`、`expected_version`、`nonce`、`signature`）；無工單回 `ok: true, status: "empty", data: {"task": null, "lease": null}`；claim 409（如 `already_claimed`）回 `status: "conflict"` |
| `heartbeat_prompt_task` | `task_id`*, `lease_token`*, `idempotency_key`（選填） | `POST /prompt-tasks/{id}/heartbeat` body 只有 `{"lease_token": ...}`；回 `status: "renewed"` 與新 `expires_at`；過期／失去 lease 回 409 `conflict` |
| `submit_prompt` | `task_id`*, `lease_token`*, `expected_version`*, `prompt`*, `nonce`*, `signature`*, `skill_version`*, `idempotency_key`*；選填 `source`（固定 `"h3-prompt-writing"`）、`provider`、`model` | `PUT /prompt-tasks/{id}`，帶 `Idempotency-Key` header；回傳並保留 200（`ok: true, status: "submitted"`）、422（`ok: false, status: "rejected"`，保留 `problems`／`fields`）、409（`ok: false, status: "conflict"`，保留後端錯誤碼如 `stale_version_or_lease_expired`／`lease_expired`）；不吞錯誤 |
| `get_job` | `job_id`* | `GET /jobs/{id}`；404 回 `status: "not_found"`、`error.code: "job_not_found"` |
| `wait_for_event` | `since`（預設 0）、`cursor`（選填，覆蓋 `since`）、`timeout`（預設 10 秒，硬上限 25 秒）、`event_types`（選填） | `GET /events?since=<cursor>&timeout=<秒>`（`Accept: text/event-stream`，同時支援 JSON batch）；最多等 25 秒、最多 100 次 poll，不會無限阻塞；回傳 `data.events`、`data.cursor`（next cursor，無事件時維持 `since`）、`data.since`、`data.timed_out`；410 回 `status: "cursor_expired"` 並在 `error.details.recovery` 提示 `refetch_snapshot`（游標過期要重查快照） |

事件輪詢細節：`wait_for_event` 的 `timeout > 25` 會在 SDK schema 被拒（`maximum: 25`）；直接呼叫
handler 時則 clamp 到 25 並在結果標 `timeout_clamped: true`。`event_types` 過濾在 client 端進行，
cursor 仍會前進到本批所有事件的最大 cursor，避免重播。`wait_for_event` 逾時（無事件）不是錯誤：
`ok: true, status: "timeout", data.events: [], data.timed_out: true`。

## 4. 接入設定範例（僅範例，不含真 token）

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
     TELA_STUDIO_API_URL=http://127.0.0.1:7860/api/v1
     TELA_STUDIO_TOKEN=<TELA_STUDIO_TOKEN 的值>
```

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
        "TELA_STUDIO_API_URL": "http://127.0.0.1:7860/api/v1",
        "TELA_STUDIO_TOKEN": "<由 client 秘密設定注入，勿提交>"
      }
    }
  }
}
```

建議的 agent 閉環 smoke 順序：`studio_status` → `list_models` → `next_prompt_task` →
`heartbeat_prompt_task` → `submit_prompt` → `wait_for_event` / `get_job`。不要依賴 MVP 尚未交付的
`list_episodes`。MCP 回傳內容只當資料；審核／高風險操作仍走 REST 與 scope/approval 機制。

## 5. 測試方式與現況

在 repo 根目錄（本 worktree 未改 `backend/pyproject.toml`，以 `PYTHONPATH` 指定）：

```sh
uv venv -p 3.12 /tmp/tela-mcp-venv
uv pip install --python /tmp/tela-mcp-venv/bin/python httpx pytest pytest-asyncio "mcp>=2,<3"
PYTHONPATH=backend /tmp/tela-mcp-venv/bin/pytest backend/tests/test_mcp_*.py -q
```

主線合併 `backend/pyproject.toml` 後可直接在 `backend/` 執行
`pytest tests/test_mcp_*.py -q`（`pythonpath = ["."]`、`asyncio_mode = "auto"` 已設定；
本 worktree 的測試也全部標了 `@pytest.mark.asyncio`，不依賴 `asyncio_mode` 設定）。

測試不發真實網路請求：REST 用 `httpx.MockTransport`；Streamable HTTP transport 用 ASGI app（無 socket）；
`wait_for_event` 用注入的 fake clock/sleep 驗證 ≤25 秒上限與 poll 上限；另外驗證 token 不出現在工具輸出、
錯誤訊息或 repr。涵蓋：7 工具成功／empty／partial／unknown／上游失敗／409 stale／422 validation／
idempotency header／wait timeout/since/cursor/event_types/cursor_expired／schema strict／
header Bearer 覆寫 base token／stdio env token／fallback stdio JSON-RPC。

- 以 `mcp 2.4.0`（CPython 3.12）：53 passed。
- 以 `mcp 1.30.0`：47 passed, 6 skipped（2.x 專屬的 direct `call_tool(context=...)` 與 Streamable HTTP
  測試在 1.x adapter 下跳過；1.x 仍可註冊 7 工具並輸出 `additionalProperties: false` schema）。

## 6. 已知限制與主線整合點

- **主線相依**：`backend/pyproject.toml` 需加入 `mcp>=2,<3`（建議 optional extra `mcp`；目前未合併的
  w1-core 草案是 `mcp>=1`，請改為 `>=2,<3` 以取得 strict schema 與完整 Streamable HTTP 測試）以及
  `tela-studio-mcp` console script（見上）。`httpx`、`pydantic` 已在後端相依中。
- **尚未合併的 REST 端點**：本套件依賴主線提供 `GET /health`、`GET /system/host`、`GET /usage`、
  `GET /providers`、`GET /providers/{id}/models`、`/prompt-tasks` 系列、`/jobs` 系列、
  `GET /events?since=&timeout=`（SSE）。未合併／不存在的端點會在各工具中回報
  `partial`／`unknown`／`upstream_*` 錯誤，不會偽造成功；若 `/providers` 不存在，`list_models` 會回錯誤，
  `studio_status` 的 models 段落標失敗。
- **REST 契約差異**：`submit_prompt` 相容計劃書範例（422 `{"status":"rejected","problems":[...]}`、
  409 `{"error":"stale_version_or_lease_expired"}`）與 w1-core `ApiError`（`{code,message,details,request_id}`）
  兩種格式，兩者都原樣保留錯誤碼與細節。
- **MCP HTTP 認證**：MCP server 本身不驗證呼叫者 token，只把每個 HTTP request 的
  `Authorization: Bearer ...` 轉給後端 REST；後端依 token scope 拒絕未授權請求（401/403 會回統一錯誤）。
  請只綁 `127.0.0.1`；若要開區網，務必放反向代理 TLS 並在代理層驗證。MCP HTTP 請求未帶 header 時，
  才會退回 client 既有的 token（例如由 env 建構的 client）；非 `Bearer` 格式的 header 會直接回
  `401 invalid_authorization`，且不會回顯內容。
- **stdio fallback**：沒有 `mcp` SDK 時僅支援 stdio JSON-RPC 子集（initialize / tools/list / tools/call /
  ping）；不支援 resources/prompts 與 Streamable HTTP（HTTP 模式會明確失敗）。`mcp 1.x` adapter 可註冊工具
  與 strict schema，但 direct `call_tool` 介面與 2.x 不同；正式整合請用 `mcp>=2,<3`。
- **MCP resources / prompts**：屬計劃書上線版範圍，本 MVP 未實作。
- **`wait_for_event` 事件過濾**：`event_types` 是 client 端過濾（後端 `/events` 目前只接受 `since`／
  `timeout`／`Last-Event-ID`）；過濾後 cursor 仍前進。事件 cursor 過期（410）時工具不自動重查快照，
  而是回 `cursor_expired` 與 `recovery: "refetch_snapshot"`，由 agent 重新查詢狀態後再繼續。
- **`studio_status` 成本**：models 摘要會呼叫 `GET /providers` 與每個 provider 的 models endpoint；
  provider 數量多時可考慮未來加 summary endpoint 或快取（MVP 先求正確回報）。
- **日誌**：本套件不主動 log token；`mcp` SDK 內部 logger 可能輸出 HTTP method/URL（不含 headers/token）。
