# Tela Studio 前端工作台（W4：Library／Assets／Voices／Skills／Operations live wiring；tela-ui2：Webhook／每日報表／GPU 租約／A/B 盲審／角色相似度／artifact・render 刪除）

Tela Studio 本地影片生產工作台的 React + Vite + TypeScript 前端，對齊 `docs/tela-h3-development-plan.md` v4.7（第七、九、十一、二十二節）與 integration branch `SunvidWong/w2-integration` 實際 `/api/v1` 後端路由。

- **15 頁導航完整保留**（總覽、系列、劇本與分鏡、集數詳情、提示詞工坊、生成任務、審核中心、剪輯時間線、音樂與音效、配音與聲音、資產庫、模型與路由、Agent 與 API、訓練 Skill 工坊、設定），深淺主題與 responsive 樣式沿用原有 CSS 設計系統。
- **預設 mock 模式**：`VITE_API_MODE=mock`（預設）時所有頁面仍用 `src/lib/mock.ts`，**不發任何網路請求**。
- **live 模式**：`VITE_API_MODE=live` 時全部 15 頁都有 live 分支（W2：總覽／系列／劇本／集數詳情／提示詞工坊／生成任務／審核中心／模型與路由；W3：剪輯時間線、音樂與音效、配音與聲音、訓練 Skill 工坊、資產庫、Agent 與 API、admin 摘要；W4：資產庫角色卡／場景卡 CRUD、模型註冊（checkpoint／LoRA）、Library 上傳與資產庫（base64 上傳、blob 預覽、license 驗證、軟刪除／admin purge）、聲音卡 PATCH／同意 metadata 更新、Skill metadata PATCH、Operations 唯讀（磁碟／C: 掃描 baseline／備份／GPU 租約）；**tela-ui2 本次新增：設定頁 Webhook 訂閱管理與每日報表分頁、GPU 租約申請／釋放（owner／admin 才能釋放）、訓練頁 A/B 盲審（organizer 建 session／看映射／aggregate／close；reviewer 以僅 review scope 取圖投票）、角色卡「找相似」（advisory／reliability 標示）、artifact／render 刪除（produce／admin 二次確認＋409 guard details；force 僅 admin）**）。沒有後端端點的區塊維持 mock 或明確標示「後端待接／unknown／尚未執行」。
- **相依極簡**：只有 `react`、`react-dom`、`vite`、`@vitejs/plugin-react`、`typescript` 與 React 型別；沒有 UI／router／圖表 library，無外部字型或 CDN。`@playwright/test` 僅為 devDependency，用於真實瀏覽器 E2E。
- 介面文字全為繁體中文。

## 環境需求與指令

- Node.js ≥ 20.19（Vite 7 需求）；W4 UI worktree 本機實測 **Node v24.10.0 / npm 11.6.0**；Windows 主機（W4 deploy verify）為 **Node v24.19.0 / npm 11.17.0**，build 成功。
- 不需要後端即可開發／展示（mock 模式）。

```bash
cd frontend
npm ci                               # 依 package-lock 安裝（可用 NPM_CONFIG_CACHE=/tmp/tela-npm-cache）
npm run dev                          # Vite dev server：http://127.0.0.1:5173（/api proxy → 127.0.0.1:8000；可用 env 覆寫）
npm run build                        # tsc --noEmit + vite production build → dist/
npm run typecheck                    # 只跑 tsc --noEmit（0 錯誤）
npm run smoke                        # Vite SSR 冒煙：15 頁 mock + Shell + ApiConnectionPanel + 14 頁 live（loading）＋ W4 library/voice/skill/ops/blob URL/client 檢查，不發真 HTTP
npx playwright install chromium      # 首次跑 E2E 前安裝 Chromium（下載到使用者快取，不進 repo；CI 亦走這步）
npm run test:e2e                     # Playwright 真實瀏覽器 E2E（Chromium headless；Vite dev + /api/v1 route fixtures，不需要後端）
npm run preview                      # 預覽 dist/
```

> 若安裝時 npm 快取目錄權限有問題：`NPM_CONFIG_CACHE=/tmp/tela-npm-cache npm ci`。

## 真實瀏覽器 E2E（Playwright）

`npm run test:e2e` 會用 `playwright.config.ts` 的 `webServer` 以 `VITE_API_MODE=live` 啟動 Vite dev server（`http://127.0.0.1:4319`，避開 `vite preview` 預設的 4173；本機也不重用既有 server），再用 Chromium headless 開真實頁面；所有 `/api/v1/**` 請求由 `e2e/mock-api.ts` 的 `page.route` fixtures 直接回應（含可變狀態的寫入端點、一次性／持續錯誤注入），**不啟動後端、不發真 HTTP**。`e2e/test.ts` 的共用 fixture 會在載入前寫入 `localStorage` 的 token 與目前系列／集數（`ollie`／`EP07`），並在測試結束時斷言沒有未 fixture 的 `/api/v1` 請求、且所有實際送出的請求都在 `e2e/fixture-routes.json` 路由清單內。

契約冒煙：`e2e/fixture-routes.json` 是 fixtures 的 method／path 清單（**181 條**，使用 backend OpenAPI 的 path 參數名；tela-ui2 加 `/webhooks*`、`/system/reports/daily`、`/system/reports:daily`、`POST/DELETE /gpu/leases*`、`/training/blind-reviews*` 7 條、`POST /library/characters/{character_id}/similarity`、`DELETE /artifacts/{id}`、`DELETE /renders/{id}`）；`backend/tests/test_frontend_e2e_fixture_contract.py` 在 backend pytest 中呼叫 `app.openapi()`，檢查清單內每個 method/path 都真實存在，並檢查 15 個 live 頁都有 spec 以 `gotoRoute` 覆蓋，以及 tela-ui2 新端點都列入 `required_families`，避免 fixture 與 backend 路由漂移。關鍵 GET 的初始 fixture 資料（voices／audio tracks／delivery gate／training datasets|jobs|skills／library characters|scenes|models|assets）抽到 `e2e/fixture-samples.json`，由 `e2e/mock-api.ts` 直接 import；backend contract test 以各模組的 response serializer（`serialize_voice`／`serialize_asset`／`serialize_dataset`／`serialize_job`／`serialize_skill`／`serialize_character`／`serialize_scene`／`serialize_model`／`serialize_library_asset`）驗證每筆 fixture 的頂層欄位集合與巢狀關鍵欄位形狀（例如 delivery gate 的 `{ok, episode_id, checked, allowed, blocked[]}`、voice consent／consent_valid、job gpu、skill model_card／last_eval、license），避免前端 mock 與真實 API 漂移而 E2E 仍綠。

### 覆蓋頁面（15 個 live 頁，90 tests／17 個 spec）

| 頁面 | 測試檔 | 覆蓋重點 |
| --- | --- | --- |
| 總覽 `overview` | `e2e/overview.spec.ts` | /health、/system/host、/engines、/jobs、/reviews/queue、/approvals、/model-routes、/usage、/api-keys、/agents/connections、/audit/events、/assets 與 Operations 資料載入；引擎能力探測 POST；頁內導航到生成任務；500 錯誤態＋重試恢復 |
| 系列 `series` | `e2e/series.spec.ts` | 系列清單／分頁切換、集數清單、`PUT /series/{id}/audio-policy`（expected_version、Idempotency-Key、狀態更新）、409 `stale_version` 錯誤態、表單新增集數 POST |
| 劇本與分鏡 `script` | `e2e/script.spec.ts` | 分鏡表（段 × 拍、角色、英文台詞、繁中釋義）、`script:validate` 問題列表、JSON 編輯器 PUT 儲存（expected_version、新版本 v5）、版本列表與 `script/diff` 查詢 |
| 生成任務 `jobs` | `e2e/jobs.spec.ts` | 任務列表與狀態統計、分頁篩選、任務詳情與事件、PATCH 優先級、POST cancel、自由生成表單驗證與 202 提交 |
| 審核中心 `review` | `e2e/review.spec.ts` | 待審佇列／明細、gate 篩選、VLM 影子預審、送出判定（body／expected_version／Idempotency-Key）、409 衝突錯誤態、集數審計報告 |
| 剪輯時間線 `timeline` | `e2e/timeline.spec.ts` | cuts／tracks／artifacts／audit-report 載入、artifact 文字內容預覽、新增 cut、clip trim PATCH、approve 凍結→assemble 狀態切換、tracks PATCH、`delivery_gate_failed` 409 錯誤態（backend 真實 `{gate, code, message}` reasons 物件形狀）；tela-ui2：artifact 刪除（produce／admin 二次確認、cascade／force 權限；read-only 隱藏） |
| 集數詳情 `episode` | `e2e/episode.spec.ts` | episodes／shots／renders／prompt-tasks／audit-report 載入；切換 shot 與空 shots 集數；render 詳情與 VLM 影子預審；POST render／retake 202（payload、gpu、base_render_id、Idempotency-Key）；404／500 錯誤態＋重試；tela-ui2：render 刪除（produce／admin 二次確認；force 僅 admin）、409 `render_in_use` guard details、read-only 隱藏 |
| 提示詞工坊 `prompts` | `e2e/prompts.spec.ts` | open 工單與三段式模板、local checks；claim／heartbeat／PUT 提交（lease_token／nonce／signature／expected_version／Idempotency-Key／provider/model）；本地 422 阻擋與 409 conflict；status chip 查詢；派發工單 POST 與 409 `script_missing` |
| 音樂與音效 `music` | `e2e/music.spec.ts` | 音樂庫／音軌／delivery gate 統計與篩選；`music:select` 選用；music／sfx 生成 201（fake adapter 徽章、placeholder metadata）；generation 查詢；非 informative 409 `delivery_blocked`；列表錯誤態與重試 |
| 配音與聲音 `voice` | `e2e/voice.spec.ts` | 聲音卡、同意狀態／badge 與篩選、GET 詳情；新增聲音卡、PATCH 聲音卡、POST consent metadata、聲音設計；clone→approval、approve／reject 409、POST approvals；撤銷同意級聯；dubbing jobs／episodes dub／查詢取消／dialogue-strategy／lipsync 501；錯誤態＋重試 |
| 資產庫 `assets` | `e2e/assets.spec.ts` | GET /assets 列表／kind 篩選／AssetPreview blob 與文字內容；artifacts 內容／metadata；music／skills／voices 分頁與導航；角色卡 CRUD＋409 `name_conflict`；場景卡建立／篩選／刪除；模型註冊／`availability=false`／422 `invalid_path`；Library 上傳／blob 預覽／license／軟刪除／admin purge；錯誤態＋重試；tela-ui2：角色「找相似」advisory／reliability＋mode body、非 producer 隱藏、artifacts 409 `artifact_in_use` guard 與 admin force 刪除 |
| 模型與路由 `models` | `e2e/models.spec.ts` | routes／providers／usage 統計；`local_only` toggle PATCH；路由 JSON 編輯器 PATCH／JSON 解析錯誤／POST 覆寫；providers 取得模型＋測試連線；usage 篩選查詢＋清除；500 錯誤態與 409 `stale_version` |
| 訓練 Skill 工坊 `training` | `e2e/training.spec.ts`、`e2e/blind-review.spec.ts` | 資料集 list／items／snapshot／manifest／create（空資料集 409 `dataset_empty`）；job 詳情／checkpoints／eval／建立 job／failed job retry；Skill metadata PATCH／promote／bake／export／retire；建立 Skill＋409 `trigger_word_conflict`；錯誤態＋重試；tela-ui2：A/B 盲審 organizer（建立／映射／votes／aggregate＋include_unblinded／close）與 reviewer（next／opaque A/B 圖 blob＋Authorization／votes／done／409 `blind_review_closed`）；review-only token 遇 `/system/principal` 403 降級 unknown 權限仍可投票 |
| Agent 與 API `agent-api` | `e2e/agent-api.spec.ts` | API keys／connections／audit／approvals 統計、建立 API key 一次性明文（不進 localStorage、關閉後消失）、二次確認撤銷、audit type 前綴查詢與 payload、批准審批 |
| 設定 `settings` | `e2e/settings.spec.ts`、`e2e/governance.spec.ts` | API 連線面板、token 遮罩／儲存／清除（localStorage）、健康檢查與連線測試、Operations 磁碟／C: 掃描 unknown／備份 none／GPU 租約、admin 觸發 C: 掃描／備份／還原驗證與 ops 回執列表（POST body＋202 顯示）、非 admin 隱藏按鈕／回執且 0 次 admin 呼叫、音訊政策切換與授權分頁；tela-ui2：Webhook 訂閱 CRUD／secret 只顯示一次／test／deliveries／rotate、每日報表 snapshot／redaction／day／refresh／admin generate（push 預設 false、可勾選 push=true）／422、GPU 租約申請＋owner／admin 釋放與非 owner 隱藏、非 admin 隱藏且不呼叫 admin 端點 |

### 尚未覆蓋

- mock 模式頁面的視覺與互動、SSE 串流（`GET /events`）、真實後端網路整合（CORS／真 token scope／真裝置渲染）、視覺回歸截圖、mobile／responsive、Chromium 以外的瀏覽器。
- 目前只跑 Chromium headless；fixtures 的資料形狀以 `src/lib/backendTypes.ts` 為準，若後端 schema 變更需同步更新 `e2e/mock-api.ts`。

### CI 執行方式

GitHub Actions `frontend` job（Node 22，job 名稱維持不變以避免 required check 改名）依序執行：`npm ci` → `npm run build`（typecheck + Vite build）→ `npx playwright install --with-deps chromium` → `npm run test:e2e`，失敗時以 `actions/upload-artifact@v4` 上傳 `frontend/playwright-report` 與 `frontend/test-results`（含 trace／截圖）。測試為 headless、`playwright.config.ts` 在 CI 設 `retries: 1`、`workers: 2`，`playwright-report/` 與 `test-results/` 已列入 `.gitignore`。本機可選 `npm run test:e2e:ui` 開 Playwright UI。

## Mock / Live 模式切換與環境變數

複製 `.env.example` 為 `.env.local`（不提交；`.gitignore` 已排除 `.env.*`，只保留 `.env.example`）：

```env
VITE_API_MODE=mock              # mock（預設）或 live
VITE_API_BASE_URL=/api/v1       # 預設 /api/v1；可覆寫為 http://127.0.0.1:8000/api/v1
VITE_TELA_TOKEN=replace-...     # 佔位 placeholder；正式請由設定頁／Agent 與 API 頁輸入
# VITE_BACKEND_TARGET=http://127.0.0.1:8000  # 選填：Vite dev proxy target（優先於 TELA_PORT）
```

- `VITE_API_BASE_URL` 優先；相容舊名 `VITE_API_BASE`。未設定時用 `/api/v1`（同源；建議走 Vite dev proxy 或由後端提供 dist）。
- `VITE_TELA_TOKEN` 相容舊名 `VITE_API_TOKEN`。**不要在 repo 填入真實 token**；頁面顯示 token 時只顯示遮罩。
- **後端 port**：`backend/app/core/config.py` 的 `Settings.port` 預設是 **8000**（可用 `TELA_PORT` 覆寫；計劃書舊值 7860 與實際 config 不同）。`vite.config.ts` 以 `loadEnv` 讀 env，proxy target 優先序：`VITE_BACKEND_TARGET`（完整 URL）→ `TELA_BACKEND_URL` → `TELA_PORT`（port）→ `http://127.0.0.1:8000`。vite dev server 把 `/api` proxy 到該 target（`changeOrigin: true`），dev 同源不需要 CORS。
- **CORS 提示**：後端 `main.py` 已載入 `CORSMiddleware`，allowlist 由 `TELA_CORS_ORIGINS` 解析（逗號分隔完整 origin；未設定時預設 `http://localhost:5173` 與 `http://127.0.0.1:5173`；`*`／`null`／格式錯誤會被拒絕並 fallback 預設）。`allow_headers` 只有 `Authorization`、`Content-Type`、`Idempotency-Key`，`expose_headers` 只有 `X-Request-ID`。
  - 若把 `VITE_API_BASE_URL` 設成跨來源（例如前端 5173 直接打 `http://127.0.0.1:8000/api/v1`），請把前端 origin 加進 `TELA_CORS_ORIGINS`（例如區網 IP 的 `http://127.0.0.1:5173`），否則瀏覽器會封鎖請求與 SSE（含 `text/event-stream`）。**建議走同源 Vite proxy `/api/v1`**，dev 完全免 CORS。
  - 跨來源時 **`X-Total-Count`／`X-Limit`／`X-Offset`／`X-Next-Offset` 不在 expose_headers**，`GET /assets` 的分頁 header 在瀏覽器跨來源讀不到（同源 proxy 不受影響）；UI 會顯示「總數未知／headers 未 expose」並以頁面筆數推算下一頁。此為後端限制，已記錄在回報（未改 backend）。
  - **admin token 只允許本機**：core auth 檢查 `request.client.host` 必須是 `127.0.0.1` 或 `::1`；經 Vite proxy（本機）時後端看到 `127.0.0.1`，直接從其他主機連後端會 403。

### Token 管理（只存 localStorage）

- 在**設定**頁（所有分頁上方）或**Agent 與 API（live）→ API 與 SSE** 分頁的「API 連線與認證」面板輸入 token；只存瀏覽器 `localStorage`（key：`tela-api-token`），可清除。
- 介面只顯示遮罩（`tela••••••••abcd`）；**token 不寫 console／log、不進 repo、不會出現在 DOM 文字**（內容 URL 只顯示路徑，下載時需自行帶 `Authorization: Bearer`）。
- **建立 API key 的一次性明文**只存在 `LiveAgentApiPage` 記憶體（不寫 localStorage／console／log／URL），關閉後消失；列表只回 `key_prefix`／`key_hint`（例如 `tela_moc…`）。
- 請求自動帶 `Authorization: Bearer <token>`；`Idempotency-Key` 由 client 自動產生（或由呼叫端傳入）。
- token source 優先序：localStorage → `VITE_TELA_TOKEN`／`VITE_API_TOKEN` → 無。
- **live 新頁面需要的 scope**：`read`（全部 GET、`/agents/connections`、`/audit/events`、`/assets`、`/assets/{id}`、thumb／content；W4：`/library/characters|scenes|models|assets` 列表與詳情、`/library/assets/{id}/thumb|content`、`/system/disk`、`/system/c-scan`、`/system/backups`、`/gpu/leases`）、`produce`（cuts／tracks／assemble／subtitles／dialogue-check／deliver／resolve-export、`music:select`、`dubbing/jobs`、`episodes/{ep}/dub`；W4：`POST/PATCH/DELETE /library/characters|scenes`、`POST /library/uploads`、`DELETE /library/assets/{id}`、`POST /library/assets/{id}/license`）、`models`（W4：`POST/PATCH/DELETE /library/checkpoints|loras`；後端 `ModelWriter` 也接受 `train`／`produce`／`admin`）、`voice`（`POST /voices`、`/voices:design`、`/voices/{id}/clone`、`/voices/{id}/revoke`；W4：`PATCH /voices/{id}`、`POST /voices/{id}/consent`）、`train`（training datasets／items／snapshot／jobs／eval／skills／promote／bake／retire／export；W4：`PATCH /training/skills/{id}`）、`admin`（`GET／POST／revoke／DELETE /api-keys`、`POST /approvals/{id}/approve|reject`、W4：`DELETE /library/assets/{id}?purge=true`；admin token 僅允許 127.0.0.1／::1 REST）。沒有對應 scope 時後端回 **403**，UI 會顯示 scope／系列限制提示（例如 `/api-keys` 403 會提示需要本機 admin token）。

## Live 模式頁面與已接上的後端端點（對照實際 FastAPI 路由）

以下端點皆對照 `backend/app/main.py` 實際載入的 routers（core auth/prompt-tasks、pipeline、reviews、generation、delivery、audio_api、training、**admin_api**）；`reviews` 擁有 `GET /episodes/{ep}/audit-report`，`delivery` 只在該路徑未被佔用時才掛 audit route（實際由 reviews 提供；交付版 audit 由 `POST /deliver` 回傳並存成 `audit_report` artifact）。

### W2 已接（本案沿用）

| 頁面（live 分支） | 端點／流程 |
| --- | --- |
| 總覽 `LiveOverviewPage` | `GET /health`、`GET /system/host`、`GET /engines`、`POST /engines/{id}/probe`、`POST /engines/{id}/free`、`GET /jobs`、`GET /reviews/queue?status=pending`、`GET /approvals?status=pending`、`GET /model-routes`、`GET /usage`；**本次新增：`GET /api-keys`（admin，失敗不影響總覽）、`GET /agents/connections`、`GET /audit/events?limit=5`、`GET /assets?limit=1` 的 tile 與最近 audit 事件面板**；GPU lease／C: 掃描／磁碟用量保留 mock 並標示「模擬／待接」 |
| 系列 `LiveSeriesPage` | `GET /series`、`POST /series`、`GET /series/{id}/episodes`、`POST /series/{id}/episodes`、`PUT /series/{id}/audio-policy`（帶 `expected_version`，409 stale） |
| 劇本與分鏡 `LiveScriptStoryboardPage` | `GET /episodes/{ep}`、`GET/PUT /episodes/{ep}/script`、`POST /episodes/{ep}/script:validate`、`POST /episodes/{ep}/script:generate`、`GET /episodes/{ep}/script/versions`、`GET /script/versions/{v}`、`GET /script/diff` |
| 集數詳情 `LiveEpisodeDetailPage` | `GET /episodes/{ep}`、`GET /episodes/{ep}/prompt-tasks`、`GET /episodes/{ep}/audit-report`、`GET /shots/{id}/renders`、`GET /renders/{id}`、`POST /shots/{id}/render`、`POST /shots/{id}/retake`、`POST /renders/{id}/vlm-review`、`GET /engines`；剪輯／後期面板改為指向「剪輯時間線（Live）」 |
| 提示詞工坊 `LivePromptWorkshopPage` | `GET /prompt-tasks`、`GET /prompt-tasks/{id}`、`POST /prompt-tasks/{id}/claim`、`POST /prompt-tasks/{id}/heartbeat`、`PUT /prompt-tasks/{id}`（必帶 `Idempotency-Key`）、`POST /episodes/{ep}/prompt-tasks` |
| 生成任務 `LiveJobsPage` | `GET /jobs`、`GET /jobs/{id}`、`POST /jobs/{id}/cancel`、`PATCH /jobs/{id}`、`POST /renders`、`GET /engines` |
| 審核中心 `LiveReviewCenterPage` | `GET /reviews/queue`、`GET /reviews/{id}`、`POST /reviews/{id}/verdict`、`POST /renders/{id}/vlm-review`、`GET /episodes/{ep}/audit-report` |
| 模型與路由 `LiveModelsRoutesPage` | `GET /providers`、`GET /providers/{id}/models`、`POST /providers/{id}/test`、`GET /model-routes`、`GET /model-routes/{task}`、`PATCH /model-routes`、`POST /model-routes/{task}`、`GET /usage` |
| Agent 與 API `AgentApiPage` | mock 模式保留原本 mock 頁；live 模式由 `LiveAgentApiPage` 接手（見下節） |
| 設定 `SettingsPage` | API 連線與 token 面板；live 健康檢查 `GET /health`、`GET /system/host`；路徑／備份／C: 守衛屬靜態規劃 |

### W3 Phase 2 新增 live 頁面

| 頁面（live 分支） | 端點／流程 |
| --- | --- |
| 剪輯時間線 `LiveTimelinePage` | `GET /episodes/{ep}/cuts`、`POST /episodes/{ep}/cuts`、`PATCH /cuts/{id}`（`expected_version`；409 `stale_version`／`cut_frozen`）、`POST /cuts/{id}/approve`（409 `cut_frozen`；422 `empty_cut`）、`POST /cuts/{id}/impact`（乾跑：clips／subtitles／audio／assemble／final）、`GET/PATCH /episodes/{ep}/tracks`（回 `stale_cuts`／`updated_drafts`；422 `invalid_track`）、`POST /episodes/{ep}/assemble`（`execute` 選項；409 `stale_tracks`／`cut_not_frozen`；422 `missing_track`）、`POST /episodes/{ep}/subtitles`（retime、orientation、snap；回 cues／SRT／ASS artifacts）、`POST /episodes/{ep}/dialogue-check`（只標疑點、`auto_reject=false`）、`POST /episodes/{ep}/deliver`（200 回 manifest／audit／checksums／deliverables／events；409 `delivery_gate_failed` 顯示 gates＋reasons）、`GET /episodes/{ep}/resolve-export?format=fcpxml|edl&force=`（回 content／validation checks／relink media／checksum manifest；`resolve_bridge` 真實狀態／`last_receipt`）、`POST /episodes/{ep}/resolve-bridge`（後端已提供，UI 尚未接按鈕）、`GET /episodes/{ep}/artifacts?kind=`、`GET /episodes/{ep}/artifacts/{id}`、`GET /episodes/{ep}/artifacts/{id}/content`（僅文字預覽）、`GET /episodes/{ep}/audit-report`（reviews 聚合：q3、cuts、待審） |
| 音樂與音效 `LiveMusicSfxPage` | `POST /audio/music:generate`、`POST /audio/sfx:generate`（`Idempotency-Key`；fake adapter 直接回 201 succeeded＋placeholder asset）、`GET /audio/generations/{id}`、`GET /audio/tracks?type=&episode=&license_status=`、`GET /library/music?episode=&license_status=`、`POST /episodes/{ep}/music:select`（回 cut_id／cut_version／tracks／license_status／deliverable／warnings／delivery_reasons；409 `asset_stale`；422 `invalid_asset_type`）、`GET /audio/delivery-gate?episode_id=&informative=true|false`（非 informative 且 blocked → 409 `delivery_blocked`） |
| 配音與聲音 `LiveVoicePage` | `GET /voices?status=&language=&role=`、`GET /voices/{id}`、`POST /voices`（`voice`/`train` scope；`consent_hash` 需 `consent_scope`＋`expires_at`，否則 422）、`POST /voices:design`、`POST /voices/{id}/clone`（202 `pending_approval`；409 `voice_consent_*`）、`POST /voices/{id}/revoke`（voice scope；回 cascade `dubbing_jobs`／`audio_assets`／`rejected_approvals`）、`GET/POST /approvals`、`GET /approvals/{id}`、`POST /approvals/{id}/approve|reject`（admin scope；409 `already_decided`）、`POST /audio/dialogue-strategy`（`read` scope、唯讀規劃，不寫 DB）、`POST /dubbing/jobs`、`POST /episodes/{ep}/dub`、`GET /dubbing/jobs/{id}`、`POST /dubbing/jobs/{id}/cancel`（409 `stale_version`／`invalid_state`）、`GET /audio/delivery-gate`、`POST /audio/lipsync`（預期 **501 `lipsync_planned`** 明確顯示 P1 規劃中） |
| 訓練 Skill 工坊 `LiveTrainingSkillPage` | `GET/POST /training/datasets`、`GET /training/datasets/{id}`（含 items）、`POST /training/datasets/{id}/items`、`POST /training/datasets/{id}/snapshot`（409 `dataset_empty`／`negative_in_train_split`／`stale_version`）、`GET /training/datasets/{id}/manifest`（409 `dataset_not_frozen`）、`GET/POST /training/jobs`（202；409 `dataset_not_frozen`；422 `exclusive_required`）、`GET /training/jobs/{id}`（含 env_lock／config／metrics／result／checkpoints）、`POST /training/jobs/{id}/cancel`、`POST /training/jobs/{id}/retry`、`POST /training/jobs/{id}/eval`（10–20 提示或預設；回 thresholds／verdict／evaluator／ab_blind_review）、`GET /training/jobs/{id}/checkpoints`、`GET/POST /training/skills`、`GET /training/skills/{id}`、`POST /training/skills/{id}/promote`（409 `evaluation_required`／`evaluation_below_threshold`／`trigger_word_conflict`／`approval_pending`；403 `approval_rejected`）、`POST /training/skills/{id}/bake`（409 `skill_not_promoted`）、`POST /training/skills/{id}/retire`、`GET /training/skills/{id}/export?approval_request_id=`（需 train scope＋已通過 approval） |
| 資產庫 `LiveAssetsPage` | **本次新增主分頁**：`GET /assets?limit=&offset=&kind=`（列表／kind 篩選／分頁，顯示 kind／type／來源／metadata／created_at）、`GET /assets/{id}`（詳情）、`GET /assets/{id}/thumb`、`GET /assets/{id}/content`（fetch + Authorization 取 Blob → object URL 預覽，失敗 fallback SVG）；並保留 `GET /episodes/{ep}/artifacts?kind=`、`GET /library/music`、`GET /training/skills`、`GET /voices`；角色卡／場景卡／檢查點沒有端點 → 保留 mock.ts 展示並標示「後端待接」 |
| 總覽 `LiveOverviewPage`（更新） | 新增 `GET /approvals?status=pending`、`GET /api-keys`、`GET /agents/connections`、`GET /audit/events`、`GET /assets` 摘要；gpu_lease／C: 掃描／磁碟用量維持「模擬／待接」 |

### 本次 W3 Admin／Assets／Audit live wiring（admin_api）

| 頁面（live 分支） | 端點／流程 |
| --- | --- |
| Agent 與 API `LiveAgentApiPage`（新） | **API keys**：`GET /api-keys?status=&agent=`（admin；列表只顯示 key_prefix／key_hint）、`POST /api-keys`（admin；建立表單：name／agent／scopes／series_scope／rate_limit／daily_write_limit；**明文 key 只在建立回應顯示一次**，copy-to-clipboard，關閉後不再顯示）、`POST /api-keys/{id}/revoke`、`DELETE /api-keys/{id}`（皆 soft revoke，需二次確認；401／403／409／422 顯示錯誤）；**Agent 連線**：`GET /agents/connections`（read／admin；不洩漏 key／key_hash）；**Audit**：`GET /audit/events?limit=&after=&type=&actor=&from=&to=&series=`（read／admin；limit 1–500、after cursor 分頁、type 前綴、from／to 日期或 ISO、payload 去敏）；**審批**：`GET /approvals`、`POST /approvals/{id}/approve|reject`（admin）；**API 與 SSE**：既有 `ApiConnectionPanel`（token localStorage／遮罩／CORS 提示）＋ `GET /events?since=&timeout=25` fetch stream；MCP 工具與設定片段維持靜態說明 |
| 資產庫 `LiveAssetsPage`（更新） | 見上；`AssetPreview` 以 `BlobUrlRegistry` 管理縮圖與內容的 `blob:` URL（切換／關閉／unmount 時 `revokeObjectURL`）；圖片用 `<img>`、影片用 `<video controls>`、音訊用 `<audio controls>`、文字用 blob text 預覽、其他提供 blob URL 下載；無 content_url 或失敗時顯示明確空狀態／SVG placeholder |
| 總覽 `LiveOverviewPage`（更新） | 見上；四個 admin／read 資源分開載入（`useLiveResource`），403／401 只顯示警示不影響核心總覽 |

### 端點對照表（W3 新增，依分類）

| 分類 | 已接端點 | 對應頁面 |
| --- | --- | --- |
| cuts／tracks | `GET/POST /episodes/{ep}/cuts`、`PATCH /cuts/{id}`、`POST /cuts/{id}/approve`、`POST /cuts/{id}/impact`、`GET/PATCH /episodes/{ep}/tracks` | 剪輯時間線 |
| 後期／交付 | `POST /episodes/{ep}/assemble`、`POST /episodes/{ep}/subtitles`、`POST /episodes/{ep}/dialogue-check`、`POST /episodes/{ep}/deliver`、`GET /episodes/{ep}/resolve-export` | 剪輯時間線 |
| artifacts／audit | `GET /episodes/{ep}/artifacts`、`…/artifacts/{id}`、`…/artifacts/{id}/content`、`GET /episodes/{ep}/audit-report` | 剪輯時間線、資產庫 |
| 音樂／音效 | `POST /audio/music:generate`、`POST /audio/sfx:generate`、`GET /audio/generations/{id}`、`GET /audio/tracks`、`GET /library/music`、`POST /episodes/{ep}/music:select`、`GET /audio/delivery-gate`、`POST /audio/dialogue-strategy` | 音樂與音效、配音與聲音 |
| 聲音／配音／審批 | `GET/POST /voices`、`GET /voices/{id}`、`POST /voices:design`、`POST /voices/{id}/clone`、`POST /voices/{id}/revoke`、`GET/POST /approvals`、`GET /approvals/{id}`、`POST /approvals/{id}/approve|reject`、`POST /dubbing/jobs`、`GET /dubbing/jobs/{id}`、`POST /dubbing/jobs/{id}/cancel`、`POST /episodes/{ep}/dub`、`POST /audio/lipsync`（501） | 配音與聲音、總覽（pending approvals） |
| 訓練 Skill | `/training/datasets`（list/create/get/items/snapshot/manifest）、`/training/jobs`（list/create/get/cancel/retry/eval/checkpoints）、`/training/skills`（list/create/get/promote/bake/retire/export） | 訓練 Skill 工坊、資產庫 |
| Admin／Assets／Audit（本次） | `GET/POST /api-keys`、`POST /api-keys/{id}/revoke`、`DELETE /api-keys/{id}`（admin）、`GET /agents/connections`（read／admin）、`GET /audit/events`（read／admin）、`GET /assets`、`GET /assets/{id}`、`GET /assets/{id}/thumb`、`GET /assets/{id}/content`（read／admin） | Agent 與 API、資產庫、總覽 |

> 注意：本 integration branch 的 `PUT /prompt-tasks/{id}` 僅核驗 lease／版本／來源憑證，不驗提示詞內容；前端 `validatePromptText` 為送出前同步校驗（client 防護）。

### W4 Library／Assets／Voices／Skills／Operations live wiring（本次）

對照 `backend/app/library/router.py`、`backend/app/audio_api/routes_voices.py`、`backend/app/training/router.py`（PR #35 已合併的 library 端點；未改 backend）：

| 頁面（live 分支） | 端點／流程 |
| --- | --- |
| 資產庫 `LiveAssetsPage` → **角色卡**分頁 | `GET /library/characters?status=&tag=&limit=&offset=`、`POST /library/characters`、`GET/PATCH/DELETE /library/characters/{id}`；表單（name／role／description／appearance／prompt_tokens／reference_images（每行 `path | caption`）／voice_id／tags／notes／status）、列表（status／tag 篩選）、詳情、編輯（帶 `expected_version`）、封存（PATCH status）與二次確認刪除；409 `stale_version`／`name_conflict`、422 驗證、401／403 由 `ErrorBlock` 顯示；`reference_images` 只顯示 metadata／data_root 相對路徑（不讀外部檔；目前無參考圖內容端點） |
| 資產庫 `LiveAssetsPage` → **場景卡**分頁 | `GET /library/scenes?status=&tag=&limit=&offset=`、`POST /library/scenes`、`GET/PATCH/DELETE /library/scenes/{id}`；表單（name／location／time_of_day／lighting／description／prompt_tokens／reference_images／tags／notes／status）、列表／詳情／編輯（`expected_version`）／二次確認刪除 |
| 資產庫 `LiveAssetsPage` → **模型註冊**分頁 | `GET /library/models?kind=&status=&license_status=&limit=&offset=`、`GET /library/models/{id}`；`GET/POST /library/checkpoints`、`GET/PATCH/DELETE /library/checkpoints/{id}`；`GET/POST /library/loras`、`GET/PATCH/DELETE /library/loras/{id}`；建立表單（kind／name／path／base_model／trigger_word／recommended_strength／license_status／notes／tags）、列表篩選（kind／status／license_status）、詳情、PATCH 編輯、刪除；`availability=false` 以 danger badge／warning 明確標示「檔案不存在」；`path` 必須是 `data_root` 內相對路徑（422 `invalid_path`／`invalid_input`）；同名或同路徑 409 `model_conflict`；license 變更走 `/library/assets/{id}/license`（PATCH schema 不接受 `license_status`） |
| 資產庫 `LiveAssetsPage` → **Library 上傳與資產庫**分頁 | `POST /library/uploads`（JSON base64；可選檔案以 `FileReader` 讀成 data URL，前端先檢查 25 MiB 與檔案類型提示；顯示上傳結果 asset id／kind／sha256／size／content_type／reused）；`GET /library/assets?kind=&license_status=&status=&episode_id=&source=&limit=&offset=`（分頁讀 `X-Total-Count` 等 header）、`GET /library/assets/{id}`、`GET /library/assets/{id}/thumb`／`content`（**fetch + Authorization → Blob → blob: URL**，沿用 `BlobUrlRegistry`，切換／關閉／unmount 自動 `revokeObjectURL`，token 不在 URL）、`DELETE /library/assets/{id}`（軟刪除）與 `?purge=true`（僅 admin；獨立二次確認與警語，403／409／413 錯誤顯示）；**license 表單**：`POST /library/assets/{id}/license`（設定 verified／restricted／rejected／unverified＋evidence／notes；`verified_by`／`verified_at` 由後端依 principal 寫入；顯示 `synced`／`skipped` 與 license badge） |
| 配音與聲音 `LiveVoicePage` | 既有 `/voices`／`:design`／`clone`／`revoke`／approvals／dubbing 等不變；**新增聲音卡編輯表單** `PATCH /voices/{id}`（name／role／language／description／style／tags；帶 `expected_version`；敏感同意欄位不可偷渡）與**同意 metadata 表單** `POST /voices/{id}/consent`（consent_hash／consent_scope／purpose／expires_at／consent_signed_at／attachment metadata：filename／path／sha256／content_type／signed_by／notes；不送也不記錄文件內容或密鑰）；卡片顯示 `revoked`／`expired`／`stale` badge、同意狀態與 approval 狀態（由 `GET /approvals` 比對 target）；409 `voice_consent_revoked`／`stale_version`、422 驗證顯示 |
| 訓練 Skill 工坊 `LiveTrainingSkillPage` | 既有 datasets／jobs／eval／skills／promote／bake／retire／export 不變；**Skill 詳情新增 metadata PATCH 表單** `PATCH /training/skills/{id}`（trigger_word／recommended_strength／compatible_engine_versions／known_failures／prohibited_uses／notes／tags／license；帶 `expected_version`）；不改 status／kind／base_model，不繞過 promote／retire；409 `trigger_word_conflict`（顯示衝突對象）、409 `stale_version`、422 顯示 |
| 總覽 `LiveOverviewPage`／設定 `SettingsPage` | 新增 `src/components/LiveOperations.tsx`（`useLiveOperations()`、`LiveOpsStatGrid`、`LiveDiskPanel`、`LiveCScanPanel`、`LiveBackupsPanel`、`LiveGpuLeasesPanel`、`LiveGpuMetricsPanel`）：`GET /system/disk`（data_root／drive／total／used／free／percent_used／low_space／min_free_bytes）、`GET /system/c-scan`（baseline／allowlist 摘要、`scan_executed=false`、`status=unknown` 明確顯示「尚無 baseline／尚未執行」，不顯示假的 0 新檔）、`GET /system/backups`（摘要或 `none` 空狀態）、`GET /gpu/leases?state=&job_type=&active=&limit=`（leases 列表／counts／active_count；`lease_token_present` 只回 presence，無 token）、**`GET /system/gpu`（即時 GPU 指標：`LiveOpsStatGrid` 首卡 tile「GPU 即時指標（GET /system/gpu）」顯示 util／VRAM used/total MB／溫度／卡數；`LiveGpuMetricsPanel` 逐卡表格顯示利用率、顯存 used/total＋百分比 `Progress`、溫度；`status=unknown` 顯示 `reason`／`detail` 與「這不是 0%」警告，不偽造讀數；總覽 `LiveOperationsPanel` 與設定頁「路徑與磁碟」tab 都有）**。**本 PR 新增 admin-only ops 控制**：`useLiveOperations` 以 `GET /system/principal` 取目前 token scope（`admin`），`LiveCScanPanel` 加「執行 C: 掃描」（`POST /system/c-scan:run`）、`LiveBackupsPanel` 加「執行備份」「執行還原驗證」（`POST /system/backups:run`，body `force`／`verify_only`）、新增 `LiveOpsRunsPanel` 顯示 `GET /system/ops/runs?limit=20` 回執（run_id／kind／action／status／outcome／rc／duration／error／receipt）；非 admin 隱藏按鈕與回執列表並顯示說明，且不呼叫 admin 端點；總覽與設定頁的 mock 磁碟／C: 掃描／GPU 區塊在 live 模式已由這些區塊取代 |

**W4 端點對照（依分類）**

| 分類 | 已接端點 | 對應頁面 |
| --- | --- | --- |
| 角色卡／場景卡 | `GET/POST /library/characters`、`GET/PATCH/DELETE /library/characters/{id}`、`GET/POST /library/scenes`、`GET/PATCH/DELETE /library/scenes/{id}` | 資產庫（角色卡／場景卡分頁） |
| 模型註冊 | `GET /library/models`、`GET /library/models/{id}`、`GET/POST /library/checkpoints`、`GET/PATCH/DELETE /library/checkpoints/{id}`、`GET/POST /library/loras`、`GET/PATCH/DELETE /library/loras/{id}` | 資產庫（模型註冊分頁） |
| 上傳／Library 資產 | `POST /library/uploads`、`GET /library/assets`、`GET /library/assets/{id}`、`GET /library/assets/{id}/thumb|content`、`DELETE /library/assets/{id}`（`?purge=true` admin）、`POST /library/assets/{id}/license`（亦相容 `POST /assets/{id}/license`） | 資產庫（Library 上傳與資產庫分頁） |
| 聲音卡／同意 | `PATCH /voices/{id}`、`POST /voices/{id}/consent` | 配音與聲音 |
| Skill | `PATCH /training/skills/{id}` | 訓練 Skill 工坊（Skill 詳情） |
| Operations（唯讀＋admin 觸發） | `GET /system/disk`、`GET /system/c-scan`、`GET /system/backups`、`GET /gpu/leases`、`GET /system/gpu`、`GET /system/principal`；admin：`POST /system/c-scan:run`、`POST /system/backups:run`、`GET /system/ops/runs` | 總覽、設定 |

**tela-ui2 端點對照（本次補齊）**

| 分類 | 已接端點 | 對應頁面／行為 |
| --- | --- | --- |
| Webhook 訂閱管理 | `GET/POST /webhooks`、`GET/PATCH/DELETE /webhooks/{id}`、`POST /webhooks/{id}/test`、`GET /webhooks/{id}/deliveries`（皆 admin） | 設定 →「Webhooks 訂閱」分頁：列表（secret 只顯示掩碼／legacy 摘要）、建立／編輯（events 多選、enabled、rotate_secret）、secret 只在建立／輪換回應顯示一次（存記憶體、關閉即消失、不寫 localStorage）、測試送出（status／receipt）、delivery 回執歷史、二次確認刪除；非 admin 隱藏且不呼叫端點 |
| 每日報表 | `GET /system/reports/daily?day=&refresh=`（read／admin）、`POST /system/reports:daily`（admin；body `day`／`push`） | 設定 →「每日報表」分頁：day 查詢／refresh、stored／cached／revision／window、snapshot（captured_at／is_current_day／preserved／preserved_fields）、redaction 政策與 details_redacted（推送版 `failure_errors=redacted_and_truncated`、`paths=basename_or_removed`）、renders／jobs／qa／deliveries／failures／disk／gpu／gpu_leases／backups 摘要與完整 JSON；admin 可產生（push 勾選預設 **false**，勾選才推送）並顯示 webhook receipt；非 admin 隱藏 POST |
| GPU 租約管理 | `GET/POST /gpu/leases`、`DELETE /gpu/leases/{lease_id}` | `LiveGpuLeasesPanel`（總覽＋設定路徑與磁碟分頁）：列表顯示 vram／mode／origin／owner；申請表單（job_type／target／vram_mb／mode／preemptible／ttl_sec；exclusive／training 選項需 train／admin）；釋放僅顯示於 HTTP 建立（`gl_...`）且為 owner 或 admin 的租約，二次確認；非 produce／train／admin 隱藏申請 |
| A/B 盲審 | `POST /training/blind-reviews`、`GET /training/blind-reviews/{id}`、`POST .../next`、`GET .../items/{item_id}/image/{side}`、`POST .../votes`、`POST .../close`、`GET .../aggregate?include_unblinded=` | 訓練 Skill 工坊 →「A/B 盲審」分頁（`BlindReviewPanel`）：organizer（train／admin）建立 session（每行 `base | candidate | prompt`）、載入 organizer view（items 映射／votes／warning）、aggregate（含 include_unblinded 切換）與 close；reviewer（僅 review scope，且非建立者）next 取不透明 A／B 圖（fetch + Authorization → blob URL，token 不進 URL）、投票（a／b／tie／both_bad／skip）與 done；organizer／建立者 token 不顯示投票介面（後端 403 兜底）；`GET /system/principal` 回 403（例如只持 review／train／produce 的最小權限 token）時降級為權限未知，同時顯示 organizer／reviewer 介面並由後端 scope 強制（E2E 覆蓋 review-only token 仍可 next／vote）；A/B 圖片只接受相對 `/api/v1/training/blind-reviews/.../image/a|b` 路徑（Http client 拒絕絕對 URL／其他路徑） |
| 角色相似度 | `POST /library/characters/{character_id}/similarity`（produce／admin） | 資產庫 → 角色卡分頁每列「找相似」（mode auto／text／image）：顯示 backend／provider／model／semantic、reliability（low／high）、advisory、thresholds、compared_count、best_match／suggestions／comparisons（含 components／details）、missing_reference_images；advisory／reliability=low 以警示標示；無 produce scope 隱藏按鈕 |
| artifact／render 刪除 | `DELETE /artifacts/{id}`（`cascade`／`force`）、`DELETE /renders/{id}`（`cascade`／`force`） | 剪輯時間線／資產庫 artifacts 列表與集數詳情 renders 列表／詳情：`produce` 或 `admin` 顯示「刪除」並需二次確認（artifact 可選 cascade；render 無 force；`force` 按鈕僅 admin；render 的 force／cascade 與 artifact force 皆需 admin）；409 `artifact_in_use`／`render_in_use` 以 ErrorBlock 顯示 references／active_jobs／hint；成功顯示 reclaimed_bytes／file_deleted／cascaded／forced 並重新載入；read-only 隱藏並顯示 scope／guard 說明 |

錯誤顯示：`describeApiError()` 新增 413 `payload_too_large`（列出 limit_bytes）、409 `name_conflict`／`model_conflict`／`voice_consent_revoked`／`voice_consent_expired`／`invalid_path` 提示，並在 `problems` 顯示 `current_version`／`field`／`reason`／`limit_bytes`；tela-ui2 再新增 `artifact_in_use`／`render_in_use`／`blind_review_closed`／`webhook_not_found` 的 `CONFLICT_HINTS`，並在 problems 展開 `details.references[]`（type／id／kind／episode／gate／status）、`active_jobs[]`、`cascade_targets[]`、`warnings[]` 與 `hint`；401／403／422／409 皆沿用 `ErrorBlock` 顯示 HTTP status、code、問題清單、X-Request-ID 與中文提示。

## API client 設計

- `src/lib/backendTypes.ts`：對齊後端 Pydantic schema 的 snake_case domain types。W3 新增：`CutOut`／`CutListOut`／`CutCreateBody`／`CutPatchBody`／`CutApproveBody`／`ImpactOut`、`EpisodeTracksOut`／`TracksPatchBody`、`AssembleOut`、`SubtitlesOut`／`SubtitleCueOut`、`DialogueCheckOut`／`DialogueFlagOut`、`DeliverOut`／`DeliverableFileOut`、`ResolveExportOut`、`ArtifactOut`／`ArtifactListOut`、`AudioAssetOut`／`AudioGenerationOut`／`MusicSelectOut`／`AudioDeliveryGateOut`／`DialogueStrategyOut`、`VoiceOut`／`VoiceCreateBody`／`VoiceDesignOut`／`VoiceCloneOut`／`VoiceRevokeOut`／`ApprovalOut`／`ApprovalDecisionOut`／`DubbingJobOut`、`TrainingDatasetOut`／`TrainingDatasetItemOut`／`TrainingJobOut`／`TrainingCheckpointOut`／`TrainingEvalOut`／`TrainingSkillOut`／`TrainingBakeOut`／`TrainingExportOut`；W3 尾新增：`ApiKeyOut`／`ApiKeyCreateBody`／`ApiKeyCreateResult`（`key`／`token` 只在建立回應）、`AgentConnectionOut`、`AuditEventOut`／`AuditEventsResponse`／`AuditEventFilters`、`AssetOut`／`AssetListPage`／`AssetListFilters`／`AssetBlobResult`；**本次 W4 新增**：`LibraryCharacterOut`／`LibraryCharacterCreateBody`／`LibraryCharacterUpdateBody`／`LibrarySceneOut`／`LibrarySceneCreateBody`／`LibrarySceneUpdateBody`／`LibraryReferenceImage`、`LibraryModelOut`／`LibraryModelCreateBody`／`LibraryModelUpdateBody`／`LibraryModelFilters`、`LibraryAssetOut`／`LibraryAssetFilters`／`LibraryAssetListPage`／`LibraryAssetDeleteResult`／`LibraryCardDeleteResult`／`LibraryUploadBody`／`LibraryLicenseUpdateBody`／`LibraryLicenseUpdateResult`／`LibraryLicenseInfo`／`LibraryCardFilters`、`VoicePatchBody`／`VoiceConsentUpdateBody`／`VoiceConsentRecordOut`／`VoiceConsentUpdateOut`、`TrainingSkillPatchBody`（`VoiceOut` 補 `tags`／`version`；`TrainingSkillOut` 補 `tags`）、`SystemDiskOut`／`CScanStatusOut`／`CScanM0Final`／`BackupsStatusOut`／`BackupEntryOut`／`GpuLeasesResponse`／`GpuLeaseOut`／`GpuLeaseFilters`。
- `src/lib/api.ts`：
  - `TelaApiClient` 介面 + `MockTelaApi`（預設；模擬後端形狀、不發 HTTP）＋`HttpTelaApi`（live）。
  - `HttpTelaApi.request()`：`AbortController`＋timeout（預設 15s）、JSON 解析、`Authorization: Bearer`、`Idempotency-Key`；非 2xx 解析後端 `{code,message,details,request_id}` 轉 `ApiError`；網路錯誤／timeout 轉結構化 `ApiError(kind)`。`getArtifactContent()` 以 raw fetch 取文字內容（同樣帶 token／timeout／錯誤解析）。
  - W3 client 方法：`listApiKeys`／`createApiKey`／`revokeApiKey`／`deleteApiKey`／`listAgentConnections`／`listAuditEvents`／`listAssets`／`getAsset`／`fetchAssetBlob(assetId, 'thumb'|'content')`；`requestWithHeaders()` 保留 response headers（讀 `X-Total-Count`／`X-Limit`／`X-Offset`／`X-Next-Offset`；跨來源未 expose 時回 `total: null`、`headersAvailable: false` 並以頁面筆數推 `nextOffset`）。`fetchAssetBlob` 直接 fetch + `Authorization` 取 Blob（不把 token 放 URL；錯誤同樣解析 JSON error）。`assetBlobPath()` 只產生不含 token 的端點路徑，供顯示／測試。
  - **本次 W4 新增 client 方法**：`listLibraryCharacters`／`createLibraryCharacter`／`getLibraryCharacter`／`patchLibraryCharacter`／`deleteLibraryCharacter`、`listLibraryScenes`／`createLibraryScene`／`getLibraryScene`／`patchLibraryScene`／`deleteLibraryScene`、`listLibraryModels`／`getLibraryModel`、`listLibraryCheckpoints`／`createLibraryCheckpoint`／`getLibraryCheckpoint`／`patchLibraryCheckpoint`／`deleteLibraryCheckpoint`、`listLibraryLoras`／`createLibraryLora`／`getLibraryLora`／`patchLibraryLora`／`deleteLibraryLora`、`uploadLibraryAsset`（timeout ≥ 60s）、`listLibraryAssets`（分頁 header）、`getLibraryAsset`、`fetchLibraryAssetBlob`（fetch + Authorization → Blob；路徑 `/library/assets/{id}/thumb|content`）、`deleteLibraryAsset(assetId, { purge })`（`?purge=true`）、`setLibraryAssetLicense`、`patchVoice`、`updateVoiceConsent`、`patchTrainingSkill`、`systemDisk`、`systemCScan`、`systemBackups`、`listGpuLeases`；`libraryAssetBlobPath()` 只產生不含 token 的路徑，供顯示／測試。`MockTelaApi` 同步提供所有 W4 端點的 mock 形狀（versions／409 stale、name／model conflict、invalid_path、413、upload reused、license synced、voice consent／skill trigger conflict、operations unknown／none／leases；不發 HTTP）。
  - `src/lib/blobUrl.ts`：`BlobUrlRegistry`（同一 key 覆寫／`release`／`releaseAll` 時必定 `revokeObjectURL`；環境不支援 `URL.createObjectURL` 時回 null 讓 UI fallback placeholder；env 可注入供 smoke 測試建立／釋放次數）。
  - `src/lib/assetMedia.ts`：`assetMediaKind()`（依 kind／type／artifact_kind／render_type 與副檔名推測 image／video／audio／text／binary）、`assetTypeLabel()`、`assetDisplayName()`。
  - `src/components/AssetPreview.tsx`：資產詳情＋縮圖／內容預覽；縮圖與內容皆由 `api.fetchAssetBlob()` 取得，透過 `BlobUrlRegistry` 建立與釋放 object URL；無 `content_url`／錯誤／未載入時顯示明確空狀態或 SVG placeholder；token 不出現在任何 src／URL。
  - `describeApiError()`：401（未認證／token 提示）、403（scope／系列限制／admin 本機限制，提示 voice／train／admin scope）、409（`CONFLICT_HINTS`：`cut_frozen`／`cut_not_frozen`／`stale_tracks`／`empty_cut`／`delivery_gate_failed`／`delivery_blocked`／`approval_required`／`approval_pending`／`evaluation_required`／`evaluation_below_threshold`／`trigger_word_conflict`／`skill_not_promoted`／`dataset_not_frozen`／`already_decided` 等）、422（problems／fields／missing／detail 列表）、404、410（SSE cursor_expired）、429（rate limit）、501（`lipsync_planned` → P1 規劃中）、502（上游 adapter 失敗）、503（服務不可用／`vlm_unavailable`）、network/timeout（含 CORS 提示）。
  - `artifactContentUrl(episodeId, artifactId)`：回傳 `/api/v1/episodes/{ep}/artifacts/{id}/content` 路徑（下載需自行帶 token／走同源 proxy）。
  - `streamTelaEvents()`：fetch stream SSE helper（帶 `since`、`AbortSignal`、`onOpen/onEvent/onError/onCursor`、自動重連、`timeout=25` 長輪詢）；同時提供 `eventsUrl()` 供同源／proxy 情境參考。
  - Token / selection / `useLiveResource` / `useAction` / `useApiTokenSummary` / `useAutoRefresh` 等 hooks；`src/lib/useEpisodes.ts` 提供 live 頁面共用的集數選單（`GET /series` → 逐一 `GET /series/{id}/episodes`，不假設有全域 `/episodes` 清單）。
  - `src/lib/selection.ts`：live 頁面之間共用目前選取的系列／集數（localStorage）。
  - `src/components/LiveHelpers.tsx`：`EpisodeSelect`、`JsonBlock`、`FakeAdapterBadge`、`Kv`、`Details` 等 live 共用小元件。
  - `src/components/ApiConnectionPanel.tsx`、`LiveStates.tsx`（Loading／Error／「後端待接」標示）、`src/pages/live/*`：live 分支頁面；原有 mock 頁面原封不動保留，最外層依 `api.mode` 切換（`TimelinePage`／`MusicSfxPage`／`VoicePage`／`TrainingSkillPage`／`AssetsPage` 已加 wrapper）。
  - 本次 `AgentApiPage.tsx` 也改為 wrapper（`api.mode === 'live'` → `LiveAgentApiPage`；mock → 原 `MockAgentApiPage`，行為不變）；`src/lib/agentSnippets.ts` 抽出共用 MCP 設定片段（port 對齊預設 8000）。

## UI 行為（live 模式）

- **權限探索降級**：`usePrincipal()` 呼叫 `GET /system/principal`（後端需 `read|admin`）；若回 403（例如最小權限的 review／train／produce token 沒有 read scope），不整頁報錯，而是降級為「權限未知」：盲審頁同時顯示 organizer 與 reviewer 介面、刪除／相似度等按鈕以可操作狀態顯示，所有動作由後端 scope 強制（無權限仍回 403）；E2E 覆蓋 `/system/principal` 403 時 review-only token 仍可 next／vote。
- 每個 live 頁面都有 **loading／empty／error（含 retry／重新整理）** 狀態；從後端載入失敗會顯示錯誤碼、HTTP status、`X-Request-ID`（若有）、problems 清單（例如交付 gate 的 gates／reasons、audio blocked reasons、422 fields）與中文提示。
- 表單提交呼叫對應 API，成功顯示 200／201／202 結果摘要；錯誤依 409（stale／已判定／已領單／`delivery_gate_failed`）、422（校驗問題列表）、403（scope／自審／admin 限制）、429、501、502、503 等分別以 `ErrorBlock`／`InfoNote` 呈現。
- 所有寫入型請求帶 `Idempotency-Key`（client 自動產生）與 `expected_version`（由目前載入資料帶入）；版本衝突回 409 時提示重新整理取得最新版本。每個頁面使用單一 `useAction` 的 `pending` 狀態，**loading 時停用送出按鈕**避免重複送出。
- **fake adapter／trainer 標示**：音樂／音效／聲音／配音與訓練頁依後端回傳的 `provider`／`model`／`metadata.placeholder`／`trainer_adapter`／`evaluator.name`／`placeholder` 顯示「fake adapter」徽章，明確區分 deterministic fake 與真實引擎；不假裝已跑真實生成／訓練。
- 剪輯時間線：cuts 列表／選取、新建 cut、片段 trim／fade／volume／排序 PATCH、approve 凍結、變更影響預覽（乾跑）、episode tracks 新增／移除（顯示 `stale_cuts`／`updated_drafts`）、assemble（plan vs execute）、字幕（orientation／snap_to_frame）、台詞核對（flags 表格、不自動判退）、deliver（gates 徽章、deliverables 表格、manifest／audit JSON）、resolve-export（validation checks、readback 內容、relink／checksums）、artifacts 列表＋文字內容預覽＋metadata、audit-report 摘要。
- 音樂與音效：music／sfx 生成表單、generation 查詢與完整結果（asset metadata／license／deliverable／delivery_reasons）、音樂庫與音軌篩選、選用（顯示 cut 版本與 warnings）、delivery gate（informative 檢視與非 informative 409 驗證）。
- 配音與聲音：聲音卡同意 hash／scope／到期／撤銷／`consent_valid`（dubbing／clone）、建立聲音卡、聲音設計、克隆（202 待審批）、撤銷級聯結果、聲音卡詳細、配音工單建立（voice_map 列＋`start|end|speaker|text` 行）與查詢／取消、對白策略（retries＋Whisper 失敗 → replace）、audio delivery gate、審批佇列（approve／reject、原因、已決定再決定 409）、建立審批、lipsync 501 明確顯示。**W4 新增**：聲音卡 `revoked`／`expired`／`stale` badge、同意狀態與 approval 狀態 badge；「編輯聲音卡」PATCH 表單（非同意欄位＋expected_version）與「更新同意」consent metadata 表單（hash／scope／purpose／expires_at／signed_at／attachment metadata；不送文件內容、不寫 log）；409 `voice_consent_revoked`／`stale_version`、422 顯示。
- 訓練 Skill 工坊：資料集建立／items 加入／snapshot／manifest、job 建立（config JSON、gpu exclusive/shared、require_approval、approval_request_id）、job 詳情（env_lock／config／metrics／result／checkpoints）、cancel／retry、留出集評估（eval_set 10–20 或預設、seed、baseline_metrics）、Skill 建立／promote／bake／retire／export、待審批 id 複製。**W4 新增**：Skill 詳情「編輯 metadata」PATCH 表單（trigger_word／recommended_strength／compatible_engine_versions／known_failures／prohibited_uses／notes／tags／license＋expected_version），不繞過 promote／retire，409 `trigger_word_conflict`／`stale_version` 與 422 顯示。**tela-ui2 新增**：A/B 盲審分頁（organizer／reviewer 角色分離，圖片 blob 以 fetch + Authorization 載入，secret mapping 只留後端）。
- 資產庫：**全部資產（GET /assets）** 列表／kind 篩選／limit＋offset 分頁／總數與下一頁；點列載入 `GET /assets/{id}` 詳情；`AssetPreview` 自動取 thumb blob、按鈕取 content blob，圖片／影片／音訊／文字／二進位各自預覽或下載；blob URL 切換／關閉／unmount/釋放按鈕都會 `revokeObjectURL`；失敗或無 `content_url` 顯示 SVG placeholder／明確空狀態；另保留 episode artifacts（kind 篩選、內容預覽、metadata、URL）、音樂庫、訓練 Skill、聲音卡。**W4 新增 4 個 live 分頁**（`src/pages/live/LibraryPanels.tsx`）：角色卡、場景卡、模型註冊、Library 上傳與資產庫；表單／列表／詳情／編輯／封存刪除、`expected_version` 409、422 驗證錯誤、availability=false 明確標示、reference_images metadata／路徑顯示（不直讀外部路徑）、base64 上傳結果（id／sha256／size／kind／reused）、`LibraryAssetPreview`（沿用 `BlobUrlRegistry` 的 thumb／content blob 生命週期、token 不在 URL）、license 驗證表單與結果（synced／skipped）、軟刪除與 admin purge 二次確認；原 mock 角色卡／場景卡／檢查點區塊已移除。**tela-ui2 新增**：角色卡「找相似」（mode、advisory／reliability 標示與 components 明細）、artifacts 分頁刪除（produce／admin 二次確認、409 guard；artifact cascade 同為 produce／admin、force 僅 admin）。
- Agent 與 API（live）：API keys 列表（status／agent 篩選）、建立表單（agent 必填、scopes 多選、series_scope 逗號分隔、rate_limit／daily_write_limit）、**建立成功的一次性明文 key 面板（只顯示一次；複製按鈕；關閉後不再顯示；列表只顯示 key_hint/prefix）**、撤銷／刪除二次確認（成功後重新載入 keys／connections／audit）；Agents 與 MCP 分頁顯示 `GET /agents/connections` 與設定片段（可測試 `/health`＋`/system/host`＋connections）；Audit 分頁（type／actor／from／to／series／limit 表單、after cursor 下一頁／回第一頁、payload 展開、顯示 cursor/next_cursor/has_more）；審批分頁（approve／reject 與原因輸入）；API 與 SSE 分頁保留既有 token 面板與 live SSE（fetch stream 帶 Bearer）＋CORS/proxy 設定提示。
- 總覽：新增 API keys／Agent 連線／全部資產／最近 Audit tile；最近 audit 事件表；admin／read 資源失敗只顯示警示，不影響核心總覽。**W4**：原 GPU（模擬）／gpu_lease（模擬）／C: 掃描（模擬）／磁碟用量（模擬）區塊已由 `LiveOperationsPanel` 取代：`GET /system/disk`、`GET /system/c-scan`（status=unknown 時明確顯示「尚無 baseline／尚未執行」，`scan_executed=false`）、`GET /system/backups`（none 空狀態）、`GET /gpu/leases`（空列表空狀態、lease_token 只回 presence）、**`GET /system/gpu`（`LiveGpuMetricsPanel`＋stat tile；逐卡利用率／顯存／溫度；unknown 顯示 reason 不偽造）**；C: 掃描／備份觸發按鈕與 ops 回執面板（本 PR）僅對本機 admin token 顯示（非 admin 隱藏並說明，不呼叫 admin 端點）；一般檢視不觸發寫入。設定頁 live 模式同樣以 `LiveOpsStatGrid`／`LiveGpuMetricsPanel`／`LiveDiskPanel`／`LiveCScanPanel`／`LiveBackupsPanel` 取代原 mock 掃描與磁碟數字，路徑規劃表與守衛開關保留為靜態規劃並註明。**tela-ui2 新增**：`LiveGpuLeasesPanel` 可申請／釋放（owner／admin 才顯示釋放）；設定頁新增「Webhooks 訂閱」與「每日報表」分頁；總覽與設定頁不顯示 mock 假資料。
- 提示詞工坊／審核中心／生成任務等 W2 行為不變（claim 後 lease_token／nonce／signature 只存記憶體；審核 verdict 帶 Idempotency-Key／expected_version）。

## 仍為 mock／後端待接的頁面與端點

以下頁面或區塊在 live 模式仍使用 mock／靜態資料，頁面上有明確「後端待接」標示（沒有偽造後端資料）：

| 頁面／區塊 | 後端缺少的端點（目前 integration branch） |
| --- | --- |
| 資產庫 `LiveAssetsPage`（W4 後仍待接） | 角色卡／場景卡 CRUD、模型註冊（checkpoint／LoRA）、Library 上傳／列表／詳情／blob 預覽／license 驗證／軟刪除與 purge、角色相似度 UI（`找相似`：`POST /library/characters/{id}/similarity`，含 advisory／reliability）已 live；仍缺：參考圖內容端點（目前只顯示 metadata／路徑）、tela `quantize --lora` 烘焙端點（僅 training fake baker）、模型「設為預設」欄位／端點、章節／分類等擴充欄位 |
| 剪輯時間線部分區塊 | `license_status` 確認已可用 `POST /library/assets/{id}/license`（在資產庫操作；時間線頁尚未整合快捷動作）、artifact 刪除（`DELETE /artifacts/{id}`，produce／admin 二次確認＋guard／cascade；force 僅 admin）已 live、cut 片段縮圖／影片播放器（cut 只帶 `render_id`，要播放請到集數詳情查 render）、Resolve Bridge 觸發按鈕／回執檢視 UI（後端 `POST /episodes/{ep}/resolve-bridge` 已實作，見 `docs/RESOLVE_BRIDGE_AND_WEBHOOK.md`） |
| 音樂與音效部分區塊 | 真實 ACE-Step 1.5／線上供應商 adapter（**預設** fake-ace-step／fake-sfx-step＋placeholder JSON；W5 後端可配置 `http`／`command` adapter，但實際模型／服務未安裝未真跑）、音檔上傳、音樂庫標籤編輯、`license_status` 確認、loop／fade 與多候選（一次生成 2–4 首）、音訊試聽串流 |
| 配音與聲音部分區塊 | 真實 Qwen3-TTS／VoxCPM2／線上 TTS／Dubbing provider（**預設** fake adapters；W5 可配置 `http`／`command`，實際模型未安裝未真跑）、聲音卡 PATCH／同意 metadata 更新已 live；仍缺：同意文件上傳與 hash 自動計算、撤回單一同意紀錄、多語言翻譯配音、單句重跑、回聽 QA、`POST /audio/lipsync`（P1，501 planned） |
| 訓練 Skill 工坊部分區塊 | 真實 trainer（miles-diffusion／ai-toolkit／musubi／Unsloth）與 GPU 配置、caption 編輯／item 編輯刪除、tela 升版回歸標記；A/B 盲審 UI（organizer／reviewer＋aggregate／close／圖片 blob）已 live；Skill metadata PATCH 已 live；trainer／evaluator／baker **預設** fake adapters（`result.simulated=true`、placeholder checkpoint、`fake_tela_quantize`）；W5 可配置 `TELA_TRAINING_ADAPTER=command`，但未安裝模型／未真跑 |
| 總覽／設定部分區塊 | 磁碟用量、C: 掃描 baseline 摘要（status=unknown 不偽造）、備份摘要（none）、gpu_lease 列表與申請／釋放（owner／admin）、**GPU 即時指標（GET /system/gpu）**、`GET /system/principal`、admin-only C: 掃描／備份／還原驗證觸發按鈕（`POST /system/c-scan:run`／`POST /system/backups:run`）與 `GET /system/ops/runs` 回執面板、Webhook 訂閱管理（admin）與每日報表（GET／POST；POST admin）已 live（非 admin 隱藏並說明）；仍缺：路徑 ACL 探測、審核規則模板、C: 守衛開關寫入端點；`GET /approvals`、`GET /api-keys`、`GET /agents/connections`、`GET /audit/events`、`GET /assets` 已接 |
| 系列部分區塊 | 集數 10 階段逐階段狀態（`EpisodeSummary` 只回 `status`／`current_script_version`）、磁碟用量、批次排產 |
| 集數詳情部分區塊 | 首幀圖片上傳／換首幀、asset 縮圖、播放器串流；render 刪除（`DELETE /renders/{id}`，produce／admin 二次確認＋guard；force 僅 admin）已 live；cut／tracks 操作已移到剪輯時間線頁 |
| 審核中心部分區塊 | contact sheet 圖片檔（只顯示 `contact_sheet_url` 文字連結）、Q0／Q1／Q1a／Q2 checklist 模板無後端欄位（顯示 evidence 與 VLM checks）、無鍵盤快捷鍵（mock 頁保留） |
| 提示詞工坊部分區塊 | 手動 release lease 端點、prompt.rewrite 自動改寫、prompt_task 版本歷程（後端僅保留目前列與 request_id），lease 依 expires_at 自動釋放 |
| 生成任務部分區塊 | 任務 retry／parked 解除／孤兒檔對帳／排程暫停恢復端點（目前只支援 cancel 與 priority PATCH；失敗或 cancelled 可重新提交 render／retake） |
| Agent 與 API 部分區塊 | MCP 系統狀態查詢工具與 OpenAPI 摘要 API 已由後端 `tela-misc-api` 提供（MCP：`get_system_status` 等 8 個唯讀工具＋`tela://system/*` resources；REST：`GET /system/status`、`GET /system/openapi-summary`、`GET /system/gpu/history`、`GET /system/c-scan/history`；MCP 仍以獨立程序啟動，非 FastAPI 路由）；本頁 MCP 工具清單與設定片段仍為靜態說明、未加新端點面板；`GET/POST/revoke/DELETE /api-keys`、`GET /agents/connections`、`GET /audit/events`、`GET /approvals`＋approve／reject、SSE、API token 面板已 live |
| 模型與路由部分區塊 | `POST /providers` 新增供應商、金鑰遮罩管理、外送白名單矩陣、預算上限調整／預扣對帳端點（live 只讀 `GET /usage` 與路由 PATCH／POST） |

### W4 仍為 mock／缺後端清單（live 模式明確標示，不偽造）

- **仍 mock／缺後端（前端）**：MCP server 狀態查詢／OpenAPI 摘要／GPU 歷史／C: 掃描告警歷史的**前端面板**（後端已於 `tela-misc-api` 提供 `GET /system/status`、`GET /system/openapi-summary`、`GET /system/gpu/history`、`GET /system/c-scan/history`、MCP 8 個系統狀態工具與 8 個 `tela://system/*` resources；MCP 為獨立程序，非 FastAPI 路由）、多語言翻譯配音與時間重排、Resolve Bridge UI（後端 `POST /episodes/{ep}/resolve-bridge` 已實作）、真實 trainer／evaluator／baker 與真實 TTS／音樂 adapters（**預設 fake；W5 可配置 http／command 但模型未安裝未真跑**）、線上音樂／TTS 供應商、同意文件上傳與內容端點（僅 metadata）、參考圖內容端點、`POST /providers`／金鑰管理／預算調整、多卡 GPU 等。**tela-ui2 已補上**：Webhook 訂閱管理、每日報表、GPU 租約申請／釋放、A/B 盲審（organizer／reviewer／aggregate）、角色相似度（advisory／reliability）、artifact／render 刪除（produce／admin 二次確認＋guard；force 僅 admin）；`GET /system/gpu`、C: 掃描／備份觸發按鈕與 ops 回執面板亦已 live（admin-only 顯示）。
- **已移除的 mock**：總覽與設定頁的假磁碟數字、假 C: 掃描結果、假 GPU 使用率／租約、假備份狀態；資產庫的 mock 角色卡／場景卡／檢查點展示（live 模式改由 `/library/*` 真實端點載入，無資料即空狀態）；`Still mock` 區塊只剩純規劃文字（路徑規劃表、C: 守衛開關、音訊政策、審核規則、授權資訊）。

## 後端 admin_api 對照與限制（原 W4 UI 記錄；一致性項目已於後端 W4 Consistency 修正）

- **預設 port 與計劃書不同**：`backend/app/core/config.py` 的 `Settings.port` 預設 **8000**（`TELA_PORT` 可覆寫），計劃書寫 7860；`vite.config.ts` 預設 proxy 與 MCP client 預設 base URL 皆已對齊 **8000**，可用 `VITE_BACKEND_TARGET`／`TELA_BACKEND_URL`／`TELA_PORT` 覆寫。
- **`last_used_at` 型別（W4 已修正 API 序列化）**：DB `api_key.last_used_at` 仍是 SQLite `REAL`（Unix epoch 秒，core auth 寫入 `time.time()`），但 `GET /api-keys`／`GET /agents/connections`／建立與撤銷回應已統一序列化為 **ISO 8601 UTC 字串**（未使用時 `null`）。UI `formatTimestamp()` 仍同時容錯 ISO 字串與數字 epoch（mock 資料／舊資料可讀），因此這次不需改 frontend 程式碼；`backendTypes.ts` 的 `number | string | null` 可在下次前端整理時收斂為 `string | null`。
- **CORS expose_headers 只含 `X-Request-ID`**：跨來源時瀏覽器讀不到 `GET /assets` 的 `X-Total-Count`／`X-Limit`／`X-Offset`／`X-Next-Offset`；同源 Vite proxy 不受影響。UI 在讀不到時顯示「總數未知」並以當頁筆數推下一頁；若要跨來源完整分頁，後端需把這些 header 加入 `expose_headers`。
- **admin token 只允許本機**：`/api-keys` 全部方法與 `/approvals/{id}/approve|reject` 需要 `admin` scope，且 core auth 要求 client host 為 `127.0.0.1`／`::1`；經本機 Vite proxy 可行，直接由其他主機連後端會 403。UI 403 會提示此限制。
- **`POST /api-keys` 不寫 idempotency**：後端刻意不持久化建立結果（避免把明文 key 存進 SQLite）；`key` 與 `token` 只出現在 201 回應一次，列表只有 `key_prefix`／`key_hint`（prefix 為 token 前 8 碼）。UI 明文只存記憶體、可複製、關閉即消失。
- **`DELETE /api-keys/{id}` 是 soft revoke**：與 `POST /api-keys/{id}/revoke` 一樣只改 `status=revoked`／`revoked_at`／`revoked_by`，列與 audit 紀錄保留；UI 以「刪除（soft revoke）」標示並要求二次確認。
- **Audit 查詢限制**：`GET /audit/events` 只有 `after` 往前游標（無 before），`type` 以 `type = ? OR type LIKE ?` 前綴比對（`_`／`%` 仍具 LIKE 語意），`actor` 由 payload 多個鍵推導；`payload` 已由後端 scrub（secret-looking key、`Bearer ...`、`tela_...` 等 redacted）。
- **`GET /assets` 範圍與安全**：只聚合 `audio_asset`／`delivery_artifact`／`gen_render`／`render`／`voice_profile`，不含角色卡／場景卡／檢查點／training skill；`kind` 篩選是對 `kind`／`type`／`artifact_kind` 做 lower-case 精確比對；`thumb` 對非圖片資產回 200 SVG placeholder；`content` 無安全檔時回 404；metadata 去敏且路徑限制在 `data_root`；沒有上傳／刪除端點。
- **MCP server**：`backend/app/mcp_server/` 是獨立程序（stdio／Streamable HTTP），FastAPI `main.py` 未掛 `/mcp` 狀態路由；本頁 MCP 工具清單與設定片段為靜態說明（後端 `tela-misc-api` 已加 98 個工具，含 8 個系統狀態／可觀測性唯讀工具；前端未另加面板）。
- **仍未接的端點（tela-ui2 更新）**：MCP 狀態、C: 掃描告警歷史等；Webhook 訂閱管理（`/webhooks*`）、每日報表（`/system/reports/daily*`）、GPU 租約申請／釋放（`POST/DELETE /gpu/leases*`）、A/B 盲審（`/training/blind-reviews*`）、角色相似度（`POST /library/characters/{id}/similarity`）、artifact／render 刪除（`DELETE /artifacts/{id}`／`DELETE /renders/{id}`）**均已接上 UI 並有 E2E**；已接上的 Skill PATCH、聲音卡 PATCH／consent、license 驗證、角色／場景卡 CRUD、模型註冊、Library 上傳與資產、磁碟／C: 掃描 baseline／備份／gpu_lease／GPU 即時指標（`GET /system/gpu`）／`GET /system/principal`／admin C: 掃描與備份觸發按鈕／ops 回執面板見上節。

## W4 後端 library／voice／skill／ops 對照與發現的限制（未改 backend）

- **Scope 規則（依實際 router）**：`library` 路由的 Reader＝`read|admin`、Producer＝`produce|admin`、ModelWriter＝`models|train|produce|admin`、OpsReader＝`read|admin`；`PATCH /voices/{id}` 與 `POST /voices/{id}/consent` 使用 `require("voice")`（**不含 train**；`POST /voices` 與 clone 才是 `voice|train`）；`PATCH /training/skills/{id}` 使用 `train|admin`。UI 403 提示已對齊。
- **角色卡／場景卡**：`extra="forbid"`；PATCH 的 `name`／`status`／`prompt_tokens`／`reference_images`／`tags` 不可送 null（422），`role`／`description`／`appearance`／`voice_id`／`notes` 可 null；`expected_version` 與目前版本不符回 409 `stale_version`（details `current_version`），同名回 409 `name_conflict`；DELETE 為軟刪除且冪等（重複刪回 `already_deleted: true`）。`reference_images` 只接受物件 key `{path, caption, kind, label, notes, source}` 或字串，`path` 必須是 `data_root` 內相對路徑（越界回 422 `invalid_path`），最多 50 張。後端沒有參考圖內容 URL，因此 UI 只顯示 metadata。
- **模型註冊**：`path` 必須在 `data_root` 內（越界／非法＝422 `invalid_path`，目錄＝422 `invalid_path` reason `not_a_file`）；`availability` 由後端檢查檔案存在與否即時計算（不會因 DB 舊值假裝可用）；`sha256`／`size_bytes` 未提供時，若檔案存在且 ≤ `TELA_LIBRARY_MODEL_HASH_MAX_BYTES`（預設 32 MiB）會自動計算；同名或同路徑（同 kind）回 409 `model_conflict`（details `field`／`existing_id`）。**`ModelUpdate` 不接受 `license_status`**（extra forbid → 422），license 只能透過 `POST /library/assets/{id}/license` 變更；GET kind 專屬端點遇到 kind 不符回 404，`GET /library/models/{id}` 則不分 kind。
- **上傳／Library 資產**：`POST /library/uploads` 接受 raw base64 或 `data:<mime>;base64,...`（若 data URL 少了 `;base64` 回 422 `invalid_base64`）；預設上限 25 MiB（`app.state.library_upload_max_bytes` 或 `TELA_LIBRARY_UPLOAD_MAX_BYTES` 覆寫），超過回 413 `payload_too_large`（details `limit_bytes`／`size_bytes`）；同 sha256＋檔名已存在回 HTTP 200 且 `reused: true`（UI 以徽章區分）；`kind` 由 content_type／副檔名推導（image／audio／video／text／other）；`filename` 經 sanitize（非法回 422 `invalid_filename`）；`DELETE /library/assets/{id}` 為軟刪除（status=deleted），`?purge=true` 需 `admin` scope（否則是 403），只有檔案在 `library/uploads` 且未被其他 asset 引用才會真的刪檔（回 `purged`）。
- **License 驗證**：`LicenseUpdate` 欄位只有 `license_status`／`evidence`／`notes`／`expected_version`（**沒有 `verified_by`**；後端一律以 token principal（`user.agent`）寫入 `verified_by`／`verified_at`）；`evidence` 可為字串（≤8000 字元）或 JSON 物件／陣列（≤16384 bytes）並經 scrub；同 id 會同步更新 `library_asset`、`library_model`、`audio_asset`、`delivery_artifact`（回傳 `synced`／`skipped`）；路由同時註冊 `POST /library/assets/{id}/license` 與別名 `POST /assets/{id}/license`，UI 使用前者；404 找不到任何對應表資料。
- **聲音卡 PATCH／同意**：`VoicePatch` 禁止額外欄位（consent_hash／consent_scope／expires_at／revoked_at 一律 422）；`name`／`language`／`tags` 不可 null，`role`／`description`／`style` 可 null；`expected_version` 不符回 409 `stale_version`。`VoiceConsentUpdate` 需 `consent_hash`（8–256、`[A-Za-z0-9+/=_-]`）、`consent_scope` 非空（限 dubbing／clone／training／marketing／all）、`expires_at`（ISO 日期或 datetime）；`attachment` 只接受 metadata（filename／path／sha256（64 hex）／content_type／size_bytes／signed_by／notes），`path` 限制在 `data_root`；已撤銷（`revoked_at` 或 status=revoked）回 409 `voice_consent_revoked`；成功時 voice version +1、若原 status 是 draft／designed 會轉 active 並寫 `voice.consent_updated` event。序列化 `VoiceOut` 實際含 `tags` 與 `version`（原 W3 型別漏了，這次補上）。
- **Skill PATCH**：`SkillPatch` 只允許 trigger_word／recommended_strength／compatible_engine_versions／known_failures／prohibited_uses／notes／tags／license／expected_version（**不可改 kind／base_model／status／eval 狀態**，extra forbid → 422）；`trigger_word` 與其他非 retired skill 或系列 `style_lora` 衝突回 409 `trigger_word_conflict`（details 含 `skill_id`／`trigger_word`／`conflict` 物件）；`tags` 最多 30 個、每個 ≤60 字元；成功 version +1 並寫 `skill.updated` event（updated_by＝user.agent）。
- **Operations 唯讀限制**：`GET /system/disk` 以 `shutil.disk_usage`（data_root 不存在時往父層找）計算 free/total/used/percent_used，`low_space = free < min_free_bytes`（`TELA_DISK_MIN_FREE_BYTES` 預設 5 GiB），失敗回 503 `disk_usage_unavailable`；`GET /system/c-scan` 只讀 `data_root` 下 `config/zero-c-scan-baseline.json`、`logs/zero-c-scan-baseline.json`、`logs/m0-final/zero-c-scan-baseline.json`、`logs/zero-c-scan.json`（>512 KB 回 status=invalid／error=baseline_too_large；>16 KB inline 改 summary_only），找不到時 `status: "unknown"`、`scan_executed: false`（**永不執行掃描**），allowlist 取 `allowlist`／`allowed_paths`／`allowed`／`allow`／`excluded_paths`／`exclusions` key，`m0_final` 列出 `logs/m0-final` 檔案（最多 50）；`GET /system/backups` 只掃 `data_root/logs` 深度 ≤2 的 `*backup*.json`（manifest >8 KB 改 summary_only），沒有時 `status: "none"`／空陣列；`GET /gpu/leases` 在 `gpu_lease` 表不存在時回空列表，`expired` 由 lease_expires_at 與目前時間推算，token 只以 `lease_token_present` 表示。
- **後端小問題／限制（UI 已處理）**：`X-Total-Count` 等分頁 header 仍不在 CORS `expose_headers`（跨來源 `/library/assets`、`/library/characters` 等總數讀不到，UI 顯示未知）；`LicenseUpdate` 沒有可指定 `verified_by` 的欄位（如需外部驗證者只能靠 token principal）；`logout`／同意檔案內容無上傳端點，只能送 attachment metadata；`VoiceOut` 之前缺 version/tags 型別已補；模型 PATCH 不能更新 license；Library 上傳以 base64 JSON 會放大 ~33%，大型權重檔仍應直接放 data_root 後用模型註冊登錄路徑；`/library/uploads` 資料庫獨特鍵為 sha256＋filename，同內容不同檔名會各存一份。

## 驗證紀錄（Node v24.10.0 / npm 11.6.0）

| 指令 | 結果 |
| --- | --- |
| `npm_config_cache=/tmp/tela-npm-cache npm --prefix frontend ci` | 成功（added 121 packages，found 0 vulnerabilities） |
| `npm --prefix frontend run typecheck`（`tsc --noEmit`） | 成功，**0 錯誤** |
| `npm --prefix frontend run build` | 成功（`tsc --noEmit` **0 錯誤**）：`dist/index.html` 0.59 kB、CSS 47.77 kB、JS 1,008.54 kB（gzip 270.90 kB）；Vite 提示 JS chunk > 500 kB 非錯誤 |
| `npm --prefix frontend run smoke`（Vite SSR renderToString，不發 HTTP） | 成功：15 頁 mock + Shell + ApiConnectionPanel（共 17）、**14 頁 live**（loading 狀態）、`MockTelaApi` 全部新舊端點形狀（W4 新增：角色卡／場景卡 CRUD 與 409 stale／name_conflict、模型註冊 kind 篩選／availability=false／invalid_path 422／model_conflict 409、uploads 413/reused、library assets 分頁／kind 篩選／thumb+content blob、license verified 同步與 stale 409、voice PATCH／consent metadata（含 revoked 409／validation 422／無文件內容外洩）、skill PATCH／trigger_word_conflict、system disk／c-scan unknown／backups none／gpu leases 篩選）、角色卡／場景卡／模型／uploads／license／voice PATCH／consent／skill PATCH／ops 的 `HttpTelaApi` fake fetch（URL／method／Idempotency-Key／query／base64 body／Authorization header 無 token in URL）、`LibraryAssetPreview` 與 `LiveOperationsPanel` SSR、`BlobUrlRegistry` 生命週期、`AssetPreview` SSR、既有 api-keys／agents／audit／assets 檢查、`describeApiError`（含 413／name_conflict／model_conflict／voice_consent_revoked／invalid_path）全部通過；mock 與 fake fetch 呼叫皆確認 **0 次真 HTTP** |
| `npm --prefix frontend run test:e2e`（Playwright 1.61.1、Chromium headless 1228、route fixtures） | 成功：**68 passed (27.8s)**（15 個 live 頁：總覽／系列／劇本與分鏡／集數詳情／提示詞工坊／生成任務／審核中心／剪輯時間線／音樂與音效／配音與聲音／資產庫／模型與路由／Agent 與 API／訓練 Skill 工坊／設定；0 次真 HTTP，無未 fixture 的 `/api/v1` 請求，所有請求符合 `fixture-routes.json`）；flake check `CI=1 --repeat-each=3 --retries=0 --workers=2` **204 passed (1.2m)** |
| `backend` pytest `tests/test_frontend_e2e_fixture_contract.py`（`app.openapi()` 對 `frontend/e2e/fixture-routes.json`＋15 頁 spec 覆蓋＋`fixture-samples.json` 響應形狀） | 成功：**3 passed**（160 條 fixture method/path 全部存在於 backend OpenAPI；15 個 live 頁皆有 spec 以 `gotoRoute` 拜訪；10 組關鍵 fixture 響應與 backend serializer 欄位形狀一致） |
| `tela-ui2`：`npm run typecheck`／`npm run build`／`npm run smoke` | 成功：typecheck **0 錯誤**；build 79 modules（CSS 47.77 kB、JS 1,099.43 kB）；SSR smoke 15 頁 mock＋14 頁 live loading＋fake fetch 全通過（0 次真 HTTP） |
| `tela-ui2`：`npm run test:e2e` | 成功：**90 passed**（**17 spec／15 live 頁**；新增 `governance.spec.ts` 5 tests、`blind-review.spec.ts` 4 tests，資產庫＋3（相似度×2＋artifact 刪除）、時間線＋3（含 produce 刪除）、集數詳情＋3（含 produce 刪除）；0 次真 HTTP，無未 fixture 的 `/api/v1` 請求，所有請求符合 181 條 `fixture-routes.json`） |
| `tela-ui2`：backend `tests/test_frontend_e2e_fixture_contract.py` | 成功：**3 passed**（181 條 fixture method/path 全部存在於 backend OpenAPI，含 21 條新端點 required families；15 頁 spec 覆蓋；fixture samples 形狀不變） |

另以 `loadConfigFromFile` 驗證 Vite proxy target：預設 `http://127.0.0.1:8000`、`VITE_BACKEND_TARGET` 覆寫為 7860、`TELA_PORT=8123` 覆寫為 `http://127.0.0.1:8123`。本次驗證沒有啟動後端、沒有發送任何真實 HTTP 請求；live API 行為以 integration branch 的實際 router schema／tests 對照與 TypeScript 型別檢查驗證。

## 已知限制

- 沒有真實後端整合測試（依指示不發真 HTTP）：`npm run smoke` 只驗 SSR／import／mock 形狀、fake fetch 的 Http client 路徑／header／body 與純函式；`npm run test:e2e` 用 Playwright route fixtures 跑真實瀏覽器與 live wiring，但同樣不啟動後端、不驗證真實後端回應。
- **瀏覽器 E2E 覆蓋範圍**：已覆蓋全部 15 個 live 頁（90 tests／17 spec，Chromium headless；tela-ui2 加 Webhook／日報／GPU 租約／盲審／相似度／artifact・render 刪除與非 admin 隱藏）；mock 模式 UI、SSE、真實後端整合、視覺回歸與跨瀏覽器尚未覆蓋（詳見上節「真實瀏覽器 E2E」）。
- 瀏覽器跨來源打後端需後端 CORS 允許（`TELA_CORS_ORIGINS`，預設只允許 localhost:5173／127.0.0.1:5173）；建議使用同源 `/api/v1`（Vite dev proxy 或後端直接提供 dist）。跨來源時 `GET /assets` 的分頁 headers 未 expose（見上節）。
- `EventSource` 不能帶 `Authorization` header，因此 live SSE 以 fetch stream 實作；若後端需要在反向代理層終止 SSE，請確認 proxy 不緩衝 `text/event-stream`。
- artifact 內容下載需要 `Authorization`；`<a href>` 直連不會帶 token，剪輯 artifacts 只提供路徑提示與 fetch 文字預覽；`/assets` 與 W4 `/library/assets` 的縮圖／內容皆為 fetch + Authorization → blob URL 預覽（含影片／音檔／圖片／文字／二進位下載），blob URL 生命週期由 `BlobUrlRegistry` 管理；token 永不放 URL。
- 角色卡／場景卡參考圖只有 metadata 路徑（無內容端點）；Library 上傳以 base64 JSON 送出（25 MiB 預設上限、無 multipart 串流與進度條）；`?purge=true` 只允許 admin token（本機 REST），非 admin 會 403；模型註冊只讀 data_root 檔案 metadata，不搬移權重。
- Operations：唯讀摘要（磁碟／C: 掃描 baseline／備份／gpu_lease／GPU 即時指標）＋admin-only 觸發（`POST /system/c-scan:run`／`POST /system/backups:run`）與 `GET /system/ops/runs` 回執面板（非 admin 隱藏；`GET /system/principal` 判別）；GPU 租約申請／釋放（`POST/DELETE /gpu/leases*`；釋放限 owner／admin）、Webhook 訂閱管理（`/webhooks*`；admin、secret 只回一次）與每日報表（`GET/POST /system/reports/daily*`；POST admin）已於 tela-ui2 接上 UI；總覽與設定頁不顯示 mock 假資料。
- 音訊／訓練相關的 adapter **預設**仍為 deterministic fakes；W5 後端提供可配置的 `http`／`command` adapter，若後端啟用且回傳 `metadata.placeholder=false`／`metrics.simulated=false`，UI 會依 metadata 顯示真實結果或 fake 徽章；實際模型／訓練品質未在主機驗證。
- live 審核中心沒有 mock 頁的鍵盤快捷鍵與模擬播放器；contact sheet 只顯示 URL。
- 深淺主題／responsive 沿用原 CSS（`color-mix()` 需較新瀏覽器）。
- 本工作（tela-ui2）修改 `frontend/**`、`docs/IMPLEMENTATION_STATUS.md`、`docs/API_AND_MCP.md` 與 `backend/tests/test_frontend_e2e_fixture_contract.py`（僅契約測試）；未改 backend 產品碼、未 merge 任何 branch。
