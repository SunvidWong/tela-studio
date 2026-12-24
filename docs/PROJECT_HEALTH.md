# 專案體檢（Project Health）

`GET /api/v1/health/project` 把「這個專案現在能不能跑、卡在哪、下一步做什麼」整理成一個唯讀的結構化報告：`{ready:[], blocking:[], warnings:[], next_steps:[]}`，加上服務快照、上次失敗原因與既有 `config_diagnosis` 疑點。設計參考 AI-Short-Drama-Studio 的 `check_project` 工具（MIT，只借「卡住／待處理＋下一步」兩檔輸出思路，程式以 Python 按 Tela 架構重寫）。

- 後端：`backend/app/health/router.py`、`backend/app/health/service.py`
- 前端：總覽頁 compact 面板「項目體檢（GET /health/project）」（`frontend/src/pages/live/LiveOverviewPage.tsx`）
- 測試：`backend/tests/test_health_project.py`（7 tests，全 fake／stub，不佔 GPU、不發真網路）

## 1. 端點與 scope

```bash
curl -sS "http://127.0.0.1:8000/api/v1/health/project" \
  -H "Authorization: Bearer $TELA_TOKEN"
```

| 參數 | 說明 |
| --- | --- |
| `series_id` | 只看某一部系列（含其所有集數）；不存在回 404 `not_found`，token 無權限回 403 `forbidden` |
| `episode_id` | 只看某一集；與 `series_id` 同給但集數不屬於該系列回 422 `invalid_input` |
| `probe_services` | 預設 `true`：並行探測已註冊 provider 的模型列表（總預算 2s，逾時標 `probe_timeout`）與 ComfyUI `/system_stats`（2s timeout）；`false` 時跳過網路探測（provider 以註冊表資料標記為可用、ComfyUI 標 `skipped`，因此 `model_route_target_unavailable` 不會在 `probe_services=false` 模式下觸發） |

- scope 預設：token 無系列限制時涵蓋全部可見系列／集數／分鏡；受限 token 只涵蓋其 `series_scope`。
- scope 邊界：`last_failure` 與 jobs 只收該 scope 的系列（`series_id IS NULL` 的 free render job 屬全域，不在單一 series scope 內）；library 卡片收 `series_id IS NULL` 的全域卡＋scope 內卡片。
- 需要 `read` scope（admin-only token 沒有 `read` 會 403，與其他 `require("read")` 端點一致）。
- **嚴格唯讀**：health 端點不執行任何 migration／`Database.write()`／`runtime.init()`（不拿寫鎖、不需要寫入權限）；只檢查目前 schema，缺少的模組表／欄位列成 `schema_not_migrated` warning，並跳過對應檢查。`config_diagnosis` 只在 generation runtime 已由 `app` 啟動或其他模組端點初始化時才呼叫，避免 `job_diagnosis` 觸發 `_ready()`／`runtime.init()`。
- 服務快照（引擎／providers／tela serve／ComfyUI）與 `/engines`、`/providers` 對 `read` token 的可見範圍一致（全域、已去敏、不含 key）；受限系列 token 仍會看到這一段，與既有端點相同。

## 2. 回應結構

```json
{
  "schema": "tela.health.project/1",
  "checked_at": "2026-12-24T09:00:00+00:00",
  "status": "blocked | warning | ready",
  "ok": true,
  "ready": [{"code": "engine_available", "area": "service", "message": "可用生成引擎：mock", "details": {"engines": ["mock"]}}],
  "blocking": [{"code": "no_engine_available", "area": "service", "message": "...", "suggestion": "..."}],
  "warnings": [{"code": "character_missing_image", "area": "asset", "message": "...", "suggestion": "...", "details": {"characters": ["Ollie"], "count": 1}}],
  "next_steps": [{"code": "character_missing_image", "priority": "warning", "area": "asset", "message": "...", "reason": "..."}],
  "summary": "沒有卡住項，有 3 項待處理",
  "scope": {"series_id": null, "episode_id": null, "series": ["a"], "episodes": ["e"], "shot_count": 2},
  "counts": {
    "series": 1, "episodes": 1, "shots": 2, "characters": 1, "scenes": 1,
    "jobs": {"by_status": {"failed": 1}, "active": 0, "failed": 1},
    "prompt_tasks": {}, "renders": {"total": 1, "stale": 0, "failed": 1, "missing_first_frame": 2, "missing_video": 2},
    "reviews": {"pending": 1, "failed": 0, "total": 1}, "cuts": {"total": 1, "not_approved": 1}
  },
  "last_failure": {"kind": "job", "id": "job_...", "series_id": "a", "target": "s", "type": "render", "error": "render failed", "at": "..."},
  "config_diagnosis": [{"job_id": "job_...", "code": "audio_near_silent", "area": "audio", "severity": "error", "message": "...", "suggested_fix": "...", "next_step": "retry_once_then_diagnose"}],
  "services": {
    "engines": [{"id": "mock", "enabled": true, "health": {"ok": true}}],
    "tela_serve": {"state": "stopped", "ready": false, "base_url": null, "last_error": null},
    "providers": [{"id": "fake", "kind": "FakeProvider", "ok": true, "models": ["fake-chat", "fake-vl"]}],
    "registration": {"ran": false, "entries": []},
    "routes": [],
    "comfyui": {"status": "reachable | unreachable | skipped | error", "ok": true, "base_url": "...", "latency_ms": 3.2, "error": null}
  }
}
```

- `status`：有任何 `blocking` → `blocked`；否則有 `warnings` → `warning`；全空 → `ready`。`ok` 只代表沒有 blocking。
- item 固定有 `code`／`area`／`message`，可選 `suggestion`／`details`；`next_steps` 由 blocking 與 warnings 的 suggestion 去重產生（最多 24 條）。
- 敏感資料：provider／引擎錯誤經 `safe_text` 去敏，不輸出 API key、token 或完整環境變數值。

## 3. 檢查項

### 3.1 模型配置與服務（area `service`）

| code | 級別 | 意義 |
| --- | --- | --- |
| `no_engine_available` | blocking | 沒有 enabled 且 health.ok 的引擎（tela serve 未啟動或健康檢查失敗） |
| `engine_available` | ready | 列出可用引擎 ids |
| `mock_engine_only` | warning | 只有 mock 引擎（可本機測試但不會產生真影片） |
| `engine_unhealthy` | warning | enabled 引擎 health 失敗（帶去敏錯誤） |
| `tela_engine_disabled` | warning | tela 引擎停用（預設關閉） |
| `tela_serve_ready` | ready | tela serve 進程 ready |
| `tela_serve_transition` / `tela_serve_last_error` | warning | tela serve 切換中／上次錯誤 |
| `no_model_provider` | warning | 沒有可用的非 fake provider |
| `model_provider_available` | ready | 列出可用 provider ids |
| `provider_unhealthy` | warning | 註冊 provider 的 `ok=false` |
| `provider_probe_timeout` | warning | provider 模型列表探測超過 2s 總預算（狀態未知，不當成 blocking route outage；可用 `/providers/{id}/models` 單獨探測） |
| `provider_registration_failed` / `strata_unreachable` | warning | 啟動探測失敗（Ollama／Strata／online provider），`entries[].error` 去敏 |
| `strata_reachable` / `ollama_reachable` | ready | Strata／Ollama provider 已註冊且可用 |
| `no_model_routes` | warning | per-task 路由表為空 |
| `model_route_target_unavailable` | blocking | 某 route 所有 target provider 都不可用 |
| `model_route_fallback_target_unavailable` | warning | 主 target 可用但部分備援 target 不可用 |
| `comfyui_reachable` | ready | ComfyUI `/system_stats` 成功（bounded timeout 2s） |
| `comfyui_unreachable` | warning | ComfyUI 不可達（不影響 tela 影片生成） |

### 3.2 資產（area `asset`，library 模組）

| code | 級別 | 意義 |
| --- | --- | --- |
| `characters_have_images` / `scenes_have_images` | ready | 全部角色／場景卡都有參考圖 |
| `character_missing_image` / `scene_missing_image` | warning | 角色／場景卡 `reference_images` 為空（含缺 variant 參考圖；Tela 角色卡用 reference_images 表示各 variant） |
| `character_card_missing` | warning | 系列 `characters` 名單引用了但資產庫沒有同名角色卡 |
| `assets_license_unverified` | warning | 範圍內 library asset `license_status=unverified`（嚴格交付會擋） |

### 3.3 劇本／分鏡／產物（area `storyboard`）

| code | 級別 | 意義 |
| --- | --- | --- |
| `episodes_scripted` | ready | 全部集數都有劇本版本（`current_script_version>0` 或有 `script_version` 列） |
| `episode_script_missing` | warning | 集數還沒有劇本／分鏡版本 |
| `episode_without_shots` | warning | 集數有劇本但沒有 shot 列 |
| `shots_rendered` | ready | 全部 shot 的首幀與影片都有非 stale 的成功 render |
| `shots_missing_first_frame` | warning | 缺首幀的 shot 清單（最多列 12 個） |
| `shots_missing_video` | warning | 缺影片的 shot 清單 |
| `renders_stale` | warning | `stale=1` 的產物數量（上游首幀／素材已更新） |
| `render_failed` | warning | 某 shot／type 最新 render 失敗，帶 render_id／error；建議用 `/jobs/{id}/diagnosis` 查配置診斷 |

### 3.4 佇列／審核／驗收／診斷

| code | 級別 | 意義 |
| --- | --- | --- |
| `prompt_tasks_pending` | warning | `prompt_task` open＋claimed 未提交數量（按 shot 範圍） |
| `jobs_active` / `jobs_parked` | warning | 任務進行中／排隊中、parked 數量 |
| `job_failed` | warning | 範圍內失敗 job（最多列 12 筆），含去敏 `error` 與 target |
| `config_diagnosis_suspicion` | warning | 對最新最多 2 個失敗 job 呼叫既有 `GET /jobs/{id}/diagnosis` 邏輯（`repeat_threshold=2`），把 `config_suspicion` 每條 code/area/message/suggested_fix 轉成 warning；結果同步列在 `config_diagnosis[]` |
| `cuts_not_approved` | warning | `episode_cut` 未 frozen 或無 `approved_by` |
| `cuts_approved` | ready | 全部 cut 已凍結批准 |
| `episode_without_cut` | warning | 集數已有成功影片但還沒有 cut |
| `reviews_pending` | warning | `review` status=pending 且無 verdict（按 gate 統計） |
| `reviews_failed` | warning | verdict=fail 的審核數 |
| `reviews_clear` | ready | 沒有待審項目 |
| `schema_not_migrated` | warning | 部分模組 schema（pipeline／library／reviews／generation）尚未初始化；health 不會代為遷移 |
| `scope_truncated` | warning | 單次查詢超過上限（series 200／episodes 1000／shots 4000／library cards 5000）已截斷；用 `series_id`／`episode_id` 縮小 scope |
| `last_failure` | 欄位 | 最新 failed job（優先）或 failed render 的 `{kind,id,error,at,...}`；沒有則 `null` |

## 4. 效能與限制

- **唯讀／併發**：health 只用 `db.connect()` 讀取；不跑 migration、不寫 schema。測試 `test_project_health_never_writes_or_migrates_schema` 以 monkeypatch `Database.write` 驗證 0 次寫入且表集合不變；`test_project_health_does_not_block_on_concurrent_writer` 在另一個 SQLite 連線持有 `BEGIN IMMEDIATE` 寫鎖時直接呼叫 service，確認讀取在 2.5s 內完成不阻塞。
- **有界查詢（P2）**：不整表載入 `gen_render`／`review`／`job`：
  - scope 查詢有上限 `MAX_SERIES_ROWS=200`／`MAX_EPISODE_ROWS=1000`／`MAX_SHOT_ROWS=4000`／`MAX_LIBRARY_ROWS=5000`，超過時截斷並回 `scope_truncated` warning。
  - renders：SQL `COUNT/SUM` 統計 total／stale／failed；每個 shot 的成功首幀／影片用 `SELECT DISTINCT shot_id ... GROUP 查詢`（chunked）；失敗 render 用 `ROW_NUMBER() OVER (PARTITION BY shot_id, type ORDER BY version DESC, id DESC)` 取最新一筆（LIMIT 100）；stale ids 取樣 LIMIT 12。
  - reviews：SQL `GROUP BY status, verdict, gate` 計數（pending／by_gate／failed），failed ids 只取 LIMIT 12；scoped 查詢用 `series_id IN (...)` 或 `series_id IS NULL` 搭配 `subject_id IN (SELECT ... prompt_task/gen_render/episode_cut)` 子查詢，不再把整個 `review` 表載入 Python。
  - jobs：SQL `GROUP BY status` 計數，failed jobs 只取最近 LIMIT 100（最多列 12 條 warning）；prompt tasks 用 `GROUP BY status` 計數；cuts／script versions 只用 count／`DISTINCT episode_id`；library asset 未驗證授權只用 `COUNT(*)`＋LIMIT 12 sample ids。
- **服務探測**：`probe_services=true` 時 provider 用 `ProviderRuntime.describe_many(timeout=2.0, workers=4)` 並行探測、總預算 2s（逾時 provider 標 `ok=false`／`probe_timeout`／`probe_timed_out=true` 並回 `provider_probe_timeout` warning，不被視為 blocking route outage；底層執行緒會在自身 timeout 後結束）；ComfyUI 用 `system_stats(timeout=2.0)`；tela engine 用 `list_engines(refresh=False)`（快取或 enabled engine 首次 health）。`probe_services=false` 可完全跳過網路探測。
- 目前只看 `gen_render`（generation 提交的產物）；沒有 `gen_render` 表時 fallback 到核心 `render` 表。不會檢查產物檔案內容／可解碼性（那是 QA 的 L1 工作）。
- 角色 variant 沒有獨立資料表，以角色卡的 `reference_images` 代表；若要逐一 variant 缺圖提示，需另擴充 library schema。
- 沒有 GPU 佔用、不會自動生成／修復／寫入任何資料。

## 5. 測試

```bash
cd backend
python -m ruff check .
python -m pytest -q tests/test_health_project.py
```

`test_health_project.py`（7 tests）覆蓋：fresh app 形狀與靜態 fallback＋`schema_not_migrated`、`probe_services=false`、授權／scope（401／403／404／422）、服務與資產／分鏡／review／cut／job 警告、`config_diagnosis_suspicion`（透過既有 `job_diagnosis`）、blocking（route target 不可用、無引擎）、next_steps 與 last_failure、唯讀不遷移（0 次 write、表不變）、併發寫鎖下不阻塞、provider 探測總預算／逾時。
