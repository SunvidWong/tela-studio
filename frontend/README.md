# Tela Studio 前端工作台（W2：Live API wiring）

Tela Studio 本地影片生產工作台的 React + Vite + TypeScript 前端，對齊 `docs/tela-h3-development-plan.md` v4.7（第七、九、十一、二十二節）與 integration branch 實際 `/api/v1` 後端路由。

- **15 頁導航完整保留**（總覽、系列、劇本與分鏡、集數詳情、提示詞工坊、生成任務、審核中心、剪輯時間線、音樂與音效、配音與聲音、資產庫、模型與路由、Agent 與 API、訓練 Skill 工坊、設定），深淺主題與 responsive 樣式沿用原有 CSS 設計系統。
- **預設 mock 模式**：`VITE_API_MODE=mock`（預設）時所有資料仍來自 `src/lib/mock.ts`，**不發任何網路請求**，畫面與 W1 骨架一致。
- **live 模式**：`VITE_API_MODE=live` 時，已接上後端 routes 的頁面走 `HttpTelaApi`（fetch + AbortController／timeout + Bearer token + 統一錯誤解析）；無後端端點的頁面保留 mock 並明確標示「後端待接」。
- **相依極簡**：只有 `react`、`react-dom`、`vite`、`@vitejs/plugin-react`、`typescript` 與 React 型別；沒有 UI／router／圖表 library，無外部字型或 CDN。
- 介面文字全為繁體中文。

## 環境需求與指令

- Node.js ≥ 20.19（Vite 7 需求）；本次實測：**Node v24.10.0 / npm 11.6.0**。
- 不需要後端即可開發／展示（mock 模式）。

```bash
cd frontend
npm ci                               # 依 package-lock 安裝（可用 NPM_CONFIG_CACHE=/tmp/tela-npm-cache）
npm run dev                          # Vite dev server：http://127.0.0.1:5173（/api proxy → 127.0.0.1:7860）
npm run build                        # tsc --noEmit + vite production build → dist/
npm run typecheck                    # 只跑 tsc --noEmit（0 錯誤）
npm run smoke                        # Vite SSR 冒煙：15 頁 mock + 8 頁 live（loading）＋ client/helper 檢查，不發真 HTTP
npm run preview                      # 預覽 dist/
```

> 若安裝時 npm 快取目錄權限有問題：`NPM_CONFIG_CACHE=/tmp/tela-npm-cache npm ci`。

## Mock / Live 模式切換與環境變數

複製 `.env.example` 為 `.env.local`（不提交；`.gitignore` 已排除 `.env.*`，只保留 `.env.example`）：

```env
VITE_API_MODE=mock              # mock（預設）或 live
VITE_API_BASE_URL=/api/v1       # 預設 /api/v1；可覆寫為 http://127.0.0.1:7860/api/v1
VITE_TELA_TOKEN=replace-...     # 開發用 placeholder；正式請由設定頁／Agent 與 API 頁輸入
```

- `VITE_API_BASE_URL` 優先；相容舊名 `VITE_API_BASE`。未設定時用 `/api/v1`（同源；建議走 Vite dev proxy 或由後端提供 dist）。
- `VITE_TELA_TOKEN` 相容舊名 `VITE_API_TOKEN`。**不要在 repo 填入真實 token**；頁面顯示 token 時只顯示遮罩。
- **CORS 提示**：若把 base URL 設成跨來源（例如前端 5173 直接打 `http://127.0.0.1:7860/api/v1`），後端目前未載入 CORSMiddleware，瀏覽器會封鎖請求和 SSE。請改用 Vite dev proxy 的 `/api/v1`（`vite.config.ts` 已 proxy `/api` → `127.0.0.1:7860`，可依實際後端 port 調整），或請後端允許 CORS（含 `Authorization`、`Idempotency-Key` 與 `text/event-stream`）。錯誤提示會明確指出可能是網路或 CORS。
- 後端實際 port 取決於啟動設定（`TELA_PORT`）；預設 proxy target 為 plan 的 `7860`。

### Token 管理（只存 localStorage）

- 在**設定**頁（所有分頁上方）或**Agent 與 API → OpenAPI 與 SSE** 分頁的「API 連線與認證」面板輸入 token；只存瀏覽器 `localStorage`（key：`tela-api-token`），可清除。
- 介面只顯示遮罩（`tela••••••••abcd`）；**token 不寫 console／log、不進 repo、不會出現在 DOM 文字**。
- 請求自動帶 `Authorization: Bearer <token>`；`Idempotency-Key` 由 client 自動產生（或由呼叫端傳入）。
- token source 優先序：localStorage → `VITE_TELA_TOKEN`／`VITE_API_TOKEN` → 無。

## Live 模式已接上的後端端點與頁面

以下端點皆對照 integration branch 目前 `backend/app/main.py` 實際載入的 routers（core auth/prompt-tasks、pipeline、reviews、generation），前端沒有假設不存在的路由。

| 頁面（live 分支） | 端點／流程 |
| --- | --- |
| 總覽 `OverviewPage` → `LiveOverviewPage` | `GET /health`、`GET /system/host`、`GET /engines`、`POST /engines/{id}/probe`、`POST /engines/{id}/free`、`GET /jobs`、`GET /reviews/queue?status=pending`、`GET /model-routes`、`GET /usage`；loading／error／重新整理；無 token 顯示提示 |
| 系列 `SeriesPage` → `LiveSeriesPage` | `GET /series`、`POST /series`（新建表單、201/409/422/403 錯誤）、`GET /series/{id}/episodes`、`POST /series/{id}/episodes`、`PUT /series/{id}/audio-policy`（帶 `expected_version`，409 stale 提示）；系列切換、集數選擇寫入 localStorage 供其他頁使用 |
| 劇本與分鏡 `ScriptStoryboardPage` → `LiveScriptStoryboardPage` | `GET /episodes/{ep}`、`GET /episodes/{ep}/script`、`PUT /episodes/{ep}/script`（JSON 編輯器＋expected_version）、`POST /episodes/{ep}/script:validate`（problems 表格）、`POST /episodes/{ep}/script:generate`（outline／target_sentences／characters／scenes，attempts 與 422 問題）、`GET /episodes/{ep}/script/versions`、`GET /script/versions/{v}`（client 具備）、`GET /script/diff`（最近兩版比較） |
| 集數詳情 `EpisodeDetailPage` → `LiveEpisodeDetailPage` | `GET /episodes/{ep}`（shots／storyboard）、`GET /episodes/{ep}/prompt-tasks`、`GET /episodes/{ep}/audit-report`、`GET /shots/{id}/renders`、`GET /renders/{id}`、`POST /shots/{id}/render`（202／422 prompt_required／409 engine_disabled／gpu_busy）、`POST /shots/{id}/retake`（帶 base_render_id）、`POST /renders/{id}/vlm-review`（503 vlm_unavailable 明確顯示）、`GET /engines`（engine 選單） |
| 提示詞工坊 `PromptWorkshopPage` → `LivePromptWorkshopPage` | `GET /prompt-tasks?status=open|claimed|submitted`、`GET /prompt-tasks/{id}`、`POST /prompt-tasks/{id}/claim`（回 lease_token／expected_version／nonce／signature）、`POST /prompt-tasks/{id}/heartbeat`、`PUT /prompt-tasks/{id}`（必帶 `Idempotency-Key`；200 ready／422 rejected／409 conflict 分開呈現）、`POST /episodes/{ep}/prompt-tasks`（派發工單表單，409 script_missing／task_exists 等） |
| 生成任務 `JobsPage` → `LiveJobsPage` | `GET /jobs`、`GET /jobs/{id}`（含事件列表、render 摘要）、`POST /jobs/{id}/cancel`（帶 expected_version，409 stale／job_not_cancellable）、`PATCH /jobs/{id}`（priority，409）、`POST /renders`（自由生成表單，202/422/409）、`GET /engines`（engine 選單）；5 秒自動更新可切換；篩選含 succeeded→done 映射 |
| 審核中心 `ReviewCenterPage` → `LiveReviewCenterPage` | `GET /reviews/queue`（status／gate／subject_type 篩選）、`GET /reviews/{id}`、`POST /reviews/{id}/verdict`（必帶 Idempotency-Key、expected_version、subject_type/id、gate；409 stale／already_decided、403 自審／scope）、`POST /renders/{id}/vlm-review`（只支援 render；503 vlm_unavailable 顯示）、`GET /episodes/{ep}/audit-report`（gate 統計、pending ids、q3 delivery_blocked、reviews 列表）；evidence JSON 與 VLM shadow checks 呈現 |
| 模型與路由 `ModelsRoutesPage` → `LiveModelsRoutesPage` | `GET /providers`、`GET /providers/{id}/models`、`POST /providers/{id}/test`（403 scope 提示）、`GET /model-routes`、`GET /model-routes/{task}`、`PATCH /model-routes`（local_only toggle 與 JSON 編輯器，需 admin scope）、`POST /model-routes/{task}`、`GET /usage`（provider／task／episode／status 篩選、totals 與 items） |
| Agent 與 API `AgentApiPage` | API 連線與 token 面板；live 模式的 SSE 訂閱（`GET /api/v1/events?since=&timeout=25`，fetch stream 帶 Bearer，可停止／重設游標、顯示事件與 cursor）；MCP 工具清單、agent connections／tokens／approvals 無 REST 端點，維持 mock／說明 |
| 設定 `SettingsPage` | API 連線與 token 面板（輸入／清除／遮罩／`/health` + `/system/host` 測試）；健康檢查按鈕 live 時實際呼叫 `GET /health` 與 `GET /system/host`；其餘路徑／備份／C: 守衛屬靜態規劃資訊 |

### API client 設計

- `src/lib/backendTypes.ts`：對齊後端 Pydantic schema 的 snake_case domain types（`SeriesOut`、`EpisodeOut`、`ScriptVersionOut`、`ValidationResultOut`、`PromptTaskOut`、`ClaimResponse`、`ReviewRecordOut`、`VerdictBody`、`VlmReviewResultOut`、`AuditReportOut`、`EngineInfo`、`RenderResponse`、`RenderOut`、`JobRecord`、`ProviderInfo`、`RouteOut`、`UsageResponse`、`EventItemOut` 等）。
- `src/lib/api.ts`：
  - `TelaApiClient` 介面 + `MockTelaApi`（預設；模擬後端形狀、不發 HTTP）＋`HttpTelaApi`（live）。
  - `HttpTelaApi.request()`：`AbortController`＋timeout（預設 15s）、JSON 解析、`Authorization: Bearer`、`Idempotency-Key`；非 2xx 解析後端 `{code,message,details,request_id}` 轉 `ApiError`；網路錯誤／timeout 轉結構化 `ApiError(kind)`。
  - `describeApiError()`：401（未認證／token 提示）、403（scope／系列限制／admin 本機限制）、409（stale／lease／idempotency／already_decided 等提示重新整理）、422（problems／fields 列表）、404、410（SSE cursor_expired）、429（rate limit）、503 vlm_unavailable（提示後端需注入 vlm_runner）、network/timeout（含 CORS 設定提示）。
  - `streamTelaEvents()`：fetch stream SSE helper（可帶 `since`、`AbortSignal`、`onOpen/onEvent/onError/onCursor`、自動重連、`timeout=25` 長輪詢）。瀏覽器 `EventSource` 不能自訂 `Authorization` header，因此以 fetch stream 取代；同時提供 `eventsUrl()` 供同源／proxy 情境參考。
  - Token / selection / `useLiveResource` / `useAction` / `useApiTokenSummary` / `useAutoRefresh` 等 hooks。
- `src/lib/selection.ts`：live 頁面之間共用目前選取的系列／集數（localStorage；mock 模式不依賴）。
- `src/components/ApiConnectionPanel.tsx`、`LiveStates.tsx`（Loading／Error／「後端待接」標示）、`src/pages/live/*`：live 分支頁面；原有 mock 頁面原封不動保留，最外層依 `api.mode` 切換。

## UI 行為（live 模式）

- 每個 live 頁面都有 **loading／empty／error（含 retry／重新整理）** 狀態；從後端載入失敗會顯示錯誤碼、HTTP status、`X-Request-ID`（若有）與中文提示。
- 表單提交呼叫對應 API，成功顯示 201／202／200 等結果摘要；錯誤依 409（stale／已判定／已領單）、422（校驗問題列表）、403（scope／自審）、429、503 等分別以 `ErrorBlock`／`InfoNote` 呈現。
- 所有寫入型請求帶 `Idempotency-Key`（client 自動產生）與 `expected_version`（由目前載入資料帶入）；版本衝突回 409 時提示重新整理取得最新版本，不沿用舊簽核。
- 提示詞工坊：claim 後在記憶體保存 lease_token／nonce／signature（不落地），提交前做三段式／觸發詞／12.25 秒／音樂指令／台詞引用檢查（`native_music_off` 允許 `no music`），提交後顯示 200 ready／422 rejected／409 conflict；lease 到期時間以倒數顯示。
- 深淺主題、15 頁導航、responsive 版型沿用原有樣式；`Shell` 在 live 模式顯示目前選取系列／集數、API base、token 遮罩與「後端待接」的 GPU／C: 狀態。

## 仍為 mock／後端待接的頁面與端點

以下頁面或區塊目前在 live 模式仍使用 mock／靜態資料，頁面上有明確「後端待接」標示（沒有偽造後端資料）：

| 頁面／區塊 | 後端缺少的端點（目前 integration branch） |
| --- | --- |
| 資產庫 `AssetsPage` | `GET /assets`、`GET /assets/{id}/thumb`、角色／場景卡、LoRA、檢查點上傳與烘焙端點 |
| 剪輯時間線 `TimelinePage` | `GET/POST /episodes/{ep}/cuts`、`POST /cuts/{id}/approve|impact`、`PATCH /cuts/{id}`、`GET/PATCH /episodes/{ep}/tracks` |
| 音樂與音效 `MusicSfxPage` | `POST /audio/music:generate`、`POST /audio/sfx:generate`、`GET /audio/generations/{id}`、`GET /audio/tracks`、`POST /episodes/{ep}/music:select`、`GET /library/music` |
| 配音與聲音 `VoicePage` | `GET/POST /voices`、`POST /voices:design`、`POST /voices/{id}/clone`、`POST /dubbing/jobs`、`GET /dubbing/jobs/{id}`、`POST /episodes/{ep}/dub`、`POST /audio/lipsync`、`POST /voices/{id}/revoke` |
| 訓練 Skill 工坊 `TrainingSkillPage`（P1） | `/training/datasets`、`/training/datasets/{id}/items|snapshot`、`/training/jobs`、`/training/skills`、promote／bake／export 等全部 `/training/*` |
| 總覽／設定部分區塊 | GPU 使用率／顯存與 gpu_lease 租約表（`GET /system/host` 目前只回 system／machine／python）、`GET /approvals`、C: 零寫入掃描結果、路徑／磁碟用量、備份狀態與還原驗證 |
| 集數詳情部分區塊 | 選片集 tracks[]／變更影響預覽／assemble／subtitles／dialogue-check／deliver、首幀圖片上傳與 asset 縮圖、播放器串流 |
| 審核中心部分區塊 | contact sheet 圖片檔（只顯示 `contact_sheet_url` 文字連結，不載入外部圖）；Q0/Q1/Q1a/Q2 checklist 模板無後端欄位（顯示 evidence 與 VLM checks）；無鍵盤快捷鍵（mock 頁保留） |
| 提示詞工坊部分區塊 | 手動 release lease 端點、prompt.rewrite 自動改寫、prompt_task 版本歷程（後端僅保留目前列與 request_id），lease 會依 expires_at 自動釋放 |
| 生成任務部分區塊 | 任務 retry／parked 解除／孤兒檔對帳／排程暫停恢復端點（目前只支援 cancel 與 priority PATCH；失敗或 cancelled 可重新提交 render／retake） |
| Agent 與 API 部分區塊 | `GET /agents/connections`、`GET/POST/revoke /api-keys`、`GET/POST /approvals`；MCP server 狀態與 7 工具為說明；OpenAPI 連結為文字說明（不發真實請求） |
| 模型與路由部分區塊 | `POST /providers` 新增供應商、金鑰遮罩管理、外送白名單矩陣、預算上限調整／預扣對帳端點（live 只讀 `GET /usage` 與路由 PATCH／POST） |

> 注意：本 integration branch 的 `POST /prompt-tasks/{id}` PUT 僅核驗 lease／版本／來源憑證，不驗提示詞內容；前端的 `validatePromptText` 為送出前的同步校驗（與計劃書三段式規則一致，屬 client 防護），後端仍以 lease／nonce／signature／expected_version 為準。

## 驗證紀錄（2026-12-19，Node v24.10.0 / npm 11.6.0）

| 指令 | 結果 |
| --- | --- |
| `npm_config_cache=/tmp/tela-npm-cache npm --prefix frontend ci` | 成功（added 121 packages，0 vulnerabilities） |
| `npm --prefix frontend run typecheck`（`tsc --noEmit`） | 成功，**0 錯誤** |
| `npm --prefix frontend run build` | 成功：`dist/index.html` 0.59 kB、CSS 47.77 kB、JS 599.84 kB（gzip 172.78 kB）；Vite 提示 JS chunk > 500 kB 非錯誤 |
| `npm --prefix frontend run smoke`（Vite SSR renderToString，不發 HTTP） | 成功：15 頁 mock + Shell + ApiConnectionPanel、8 頁 live（loading 狀態）、`MockTelaApi` 端點形狀、`HttpTelaApi` 建構、`validatePromptText`／`maskToken`／`describeApiError`／`parseSseText` 全部通過；mock 呼叫以 fetch guard 確認 0 次 HTTP |

本次驗證沒有啟動後端、沒有發送任何真實 HTTP 請求；live API 行為以 integration branch 的 router schema 對照與 TypeScript 型別檢查驗證。

## 已知限制

- 沒有真實後端整合測試（依指示不發真 HTTP、不引入重測試框架）；`npm run smoke` 只驗 SSR／import／mock 形狀與純函式。
- 瀏覽器跨來源打後端需後端 CORS（目前後端未載入 CORS middleware）；建議使用同源 `/api/v1`（dev proxy 或後端直接提供 dist）。
- `EventSource` 不能帶 `Authorization` header，因此 live SSE 以 fetch stream 實作；若後端需要在反向代理層終止 SSE，請確認 proxy 不緩衝 `text/event-stream`。
- live 審核中心沒有 mock 頁的鍵盤快捷鍵與模擬播放器（等待 assets／播放器端點）；contact sheet 只顯示 URL。
- 深淺主題／responsive 沿用原 CSS（`color-mix()` 需較新瀏覽器）。
- 本工作只修改 `frontend/**`；未改 `backend/**`、`docs/**`、`README.md`、`scripts/**`，未 merge 任何 branch。
