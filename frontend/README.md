# Tela Studio 前端工作台（W1 UI 骨架）

Tela Studio 本地影片生產工作台的 React + Vite + TypeScript 前端骨架，對齊 `docs/tela-h3-development-plan.md` v4.7（第六、七、九、十、十一、二十二節）與功能拓撲圖 v4.7。

- **15 個頁面**：總覽、系列、劇本與分鏡、集數詳情、提示詞工坊、生成任務、審核中心、剪輯時間線、音樂與音效、配音與聲音、資產庫、模型與路由、Agent 與 API、訓練 Skill 工坊、設定。
- **目前為 mock 模式**：所有資料來自 `src/lib/mock.ts`，**不發任何外部網路請求**（無 CDN、無外部字型，使用系統字體）；影片／圖片以 CSS 漸層縮圖示意，播放器與時間線為模擬互動。
- **相依極簡**：只安裝 `react`、`react-dom`、`vite`、`@vitejs/plugin-react`、`typescript` 與 React 型別；無 UI library、無 router library、無圖表 library。
- **介面文字全為繁體中文**（與計劃書一致）。

## 環境需求

- Node.js ≥ 20.19（Vite 7 需求）；本次實測環境：**Node v24.10.0 / npm 11.6.0**。
- 不需要後端即可啟動（mock 模式）。

## 啟動與建置

```bash
cd frontend
npm install          # 安裝相依（約 120 個套件）
npm run dev          # 開發伺服器：http://127.0.0.1:5173
npm run build        # TypeScript 檢查（tsc --noEmit）＋ Vite production build → dist/
npm run preview      # 預覽 dist/
npm run typecheck    # 只跑 TypeScript 檢查
```

> 若安裝時 npm 快取目錄權限有問題，可指定可寫入的快取：`NPM_CONFIG_CACHE=/tmp/tela-npm-cache npm install`。

本次驗證結果（2026-12-19，Node v24.10.0 / npm 11.6.0）：

| 指令 | 結果 |
| --- | --- |
| `npm install` | 成功（added 121 packages，約 23 秒） |
| `npm run build` | 成功：`tsc --noEmit` 0 錯誤；`dist/index.html` 0.59 kB、CSS 45.73 kB、JS 419.81 kB（gzip 127.12 kB） |
| 15 頁＋Shell SSR 冒煙（`react-dom/server` renderToString） | 全部 OK，無 render-time 例外 |

`node_modules/`、`dist/`、`.vite/`、`.env*`、`.DS_Store` 等已列入 `frontend/.gitignore`，**不會提交執行產物**。

## 目錄結構

```
frontend/
├─ index.html
├─ package.json / package-lock.json
├─ tsconfig.json / vite.config.ts
├─ .gitignore
└─ src/
   ├─ main.tsx                 # 掛載點
   ├─ App.tsx                  # hash 路由（#/overview … #/settings）、主題狀態
   ├─ styles.css               # 純 CSS 設計系統（深色／淺色、RWD、系統字體）
   ├─ components/
   │  ├─ Shell.tsx             # 左側 sidebar（可折疊／手機 off-canvas）＋頂部列
   │  └─ ui.tsx                # Badge／PriorityBadge／StateBadge／Panel／Card／Table／
   │                           # Tabs／EmptyState／Progress／StageBar／KeyCap／StatTile／
   │                           # Thumb／Waveform／InfoNote／PageHeader／ActionRow
   ├─ lib/
   │  ├─ types.ts              # 對齊計劃書資料契約的 TypeScript 型別
   │  ├─ mock.ts               # 全部 mock 資料（系列、EP07 分鏡、工單、審核、tracks、音樂、聲音…）
   │  ├─ api.ts                # typed API client（MockTelaApi／HttpTelaApi）＋ validatePromptText
   │  ├─ nav.ts                # 15 頁導覽定義與 PageProps
   │  └─ useNotice.tsx         # mock 操作回饋（NoticeBar）
   └─ pages/                   # 15 個頁面元件（見下方清單）
```

## 頁面清單（15 頁，與計劃書第九節對應）

| # | 頁面 | 路由 | 優先級 | 內容與互動重點 |
| --- | --- | --- | --- | --- |
| 1 | 總覽 | `#/overview` | P0-MVP | GPU 使用率／顯存（RTX 6000D 83.6 GiB＋GTX 1660 Ti）、**gpu_lease 租約表**（vram_mb／mode／preemptible／heartbeat）、佇列、引擎健康（doctor／capability probe）、待審佇列、**待審批事項**（可 mock 批准／拒絕）、C: 零寫入守衛；暫停／恢復排程、釋放顯存 |
| 2 | 系列 | `#/series` | P0-MVP | 兩個系列（Ollie 兒童英語系列、房東姐姐有點怪）、畫幅／解析度／294 幀 @24fps、集數清單與 **10 階段進度條**、**audio_policy 三選一**（native／native_music_off／external_dub，含未儲存提示與儲存 mock）、匯入 Ollie 包／rea-video 結果 |
| 3 | 劇本與分鏡 | `#/script` | P0-MVP | 分鏡表（9 段 × 2–3 拍：起訖幀、角色、繁中動作／鏡位、英文台詞原文＋說話者、繁中釋義、目標句）、劇本編輯器、**規則校驗**（5 通過／1 錯誤：段 6 禁用詞「鏡子」）、版本與 diff、目標句不重複與每句 ≥2 次 |
| 4 | 集數詳情 | `#/episode` | P0-MVP | EP07 九段卡片（首幀／影片／提示詞版本／審核狀態並排、seed／render 版本）、**tracks[]（native／dialogue／music／sfx＋asset_id／version）**、ducking／mute／換音軌、**變更影響預覽**、拼接／交付（阻擋原因）、選片集條 |
| 5 | 提示詞工坊 | `#/prompts` | P0-MVP | 工單清單與 **lease／heartbeat／atomic claim**、三段式編輯器（integrated_multimodal_description／overall_soundscape／non_diegetic_music）、結構校驗（3dsrx 觸發詞、時間軸 0–12.25 秒、low volume under the dialogue）、**source nonce 簽名**、提交 200／422／409 模擬、版本歷程 |
| 6 | 生成任務 | `#/jobs` | P0-MVP | 任務列表（首幀／影片／重做／VLM 預審／音樂／TTS／訓練）、progress／ETA／elapsed／priority／seed／sidecar／idempotency key、取消（Job Object 終止子行程樹）、插隊、重試、**parked 待裁決**（不做自動放行）、排程器規則摘要 |
| 7 | 審核中心 | `#/review` | P0-MVP | 左佇列／中播放器與聯絡表／右審核清單＋VLM 建議；**鍵盤快捷鍵 J/K/P/F/U、1–9 原因標籤、Space 播放、S 慢放 0.5x**（可實際操作）、審核清單循環狀態、**Q1a 音訊技術檢查**（LUFS／true peak／靜音段／爆音／時長）、**Q2 音訊項**、**VLM 影子預審證據**（provider／model／request_id／信心／時間碼）、stale／409 提示 |
| 8 | 剪輯時間線 | `#/timeline` | P0-MVP | 9 段片段列＋片頭尾模板、逐幀 trim、硬切／短淡化、排序、**接點試播（末 2s＋首 2s）**、4 條 tracks lanes（native／dialogue／music／sfx）＋**ducking 側鏈**、字幕即時預覽（目標句黃色高亮）、台詞核對、匯出成片／匯出 Resolve 精修包（FCPXML／EDL） |
| 9 | 音樂與音效 | `#/music` | P0-上線 | 生成表單（類型／風格／歌詞／BPM／時長／instrumental／模型）、ACE-Step 1.5 本地優先（線上 Suno／ElevenLabs／Lyria 列 P1，切換時提示）、候選試聽卡片（waveform）＋選用／loop／丟棄、**音樂庫 license_status**（local_mit／verified／unverified 阻擋交付）、-16 LUFS 提醒 |
| 10 | 配音與聲音 | `#/voice` | P0-上線 | **角色聲音卡**（參考音檔、同意簽署 hash、用途、到期日、狀態 active／expiring／missing／revoked）、**撤銷同意級聯**（相關 dub 標 stale）、對白策略（H3 原生音訊＋Whisper 核對優先 → TTS／external_dub）、**逐句時間窗／±8% time-stretch／LLM 縮句／人工**、混音 stems 與回聽 QA |
| 11 | 資產庫 | `#/assets` | P0-MVP | 角色卡（Ollie／Pinch／Stella 外觀描述）、場景卡、LoRA（3dsrx、skill-ollie-style 候選）、檢查點（h3-int4-fast8、baked-v2 烘焙中、qwen-image-2.1-int4）、配樂；**tela quantize --lora 烘焙**、設為預設、磁碟 D:/D:/B: 空間守衛（不使用 C:） |
| 12 | 模型與路由 | `#/models` | P0-MVP | 本地 Ollama（qwen4:35b-a3b、qwen3.8:27b、qwen3.5:27b、qwen3-vl:8b、uncensored fallback；預載／卸載／量測）、線上 provider（OpenAI-compatible＋DashScope Qwen3.8-Omni-Flash；Gemini／Anthropic 列 P1）、**per-task route 表**、**local_only 開關（優先於任何備援）**、成本上限與預扣、**外送白名單矩陣**、provider_call 用量帳本 |
| 13 | Agent 與 API | `#/agent-api` | P0-MVP | **MCP 7 工具**（studio_status、list_models、next_prompt_task、heartbeat_prompt_task、submit_prompt、get_job、wait_for_event）＋P1 工具、Agent A／agent-b／Agent C／Claude Code 連線與可複製設定片段、**token／scopes**（read／produce／review／models／train／voice／admin、每日寫入上限、撤銷）、**approval 審批佇列**、OpenAPI 3.1 與 SSE 事件（cursor／Last-Event-ID／wait_for_event ≤25s）、錯誤碼 409／422 |
| 14 | 訓練 Skill 工坊 | `#/training` | P1 | P1 標示＋MVP 只做資料集快照／匯出 hook；資料集（只含核准素材、source_review_id、負樣本、manifest hash、split）、trainer adapter（ai-toolkit 1.3.0、miles-diffusion、musubi、Unsloth；env.lock／checksum）、訓練 job（exclusive gpu_lease、checkpoint／resume、loss）、**留出集評估＋A/B 盲審**（20/20 才可 promote）、Skill semver／trigger_word 衝突／recommended_strength／known_failures／promote／bake／retire |
| 15 | 設定 | `#/settings` | P0-MVP | 路徑規劃（**<tela-root>** 根目錄、R: 歸檔、B: 備份、C: 禁止寫入）、**env 注入清單（12 項）＋C: 零寫入守衛＋Job Object**、音訊政策預設、審核規則、備份與還原驗證、授權資訊（MiniMax H3 Community License、tela Apache 2.0、Qwen3-TTS／VoxCPM2 Apache 2.0、ACE-Step MIT）、安全設定（僅綁 127.0.0.1、admin 僅 REST／本機、金鑰遮罩） |

### App Shell

- 左側 sidebar：5 個分組、15 個導覽項目、可折疊（桌面）／off-canvas＋backdrop（手機 ≤960px）、Escape 關閉。
- 頂部列：目前系列／集數（Ollie 兒童英語系列 · EP07 Colors All Around · 294 幀 @ 24fps）、引擎狀態（tela 0.5.20 abi v5）、GPU 使用率與顯存、**C: 零寫入守衛狀態**、API 模式（Mock／Live）、mock 使用者與角色（`user · admin`，非真實登入）、深色／淺色主題切換（存 localStorage）。
- 路由：hash 路由（`#/overview`、`#/series` …），無額外 router 相依；未指定時導向總覽。

## Mock 資料與切換真 API `/api/v1`

### 目前做法

- `src/lib/mock.ts`：所有頁面同步讀取的 mock 資料（與計劃書契約一致，如 `audio_policy`、`tracks[]`、`gpu_lease`、`episode_cut`、`voice_profile`、`provider_call`、`approval_request`、`source nonce／簽名` 等）。
- `src/lib/api.ts`：**typed API client**，定義 `TelaApiClient` 介面與兩個實作：
  - `MockTelaApi`（預設）：回傳 mock 資料並模擬 409／422、claim、heartbeat、審批等行為，**不發網路請求**。
  - `HttpTelaApi`：以 `fetch` 打 `${baseUrl}${path}`（預設 `/api/v1`），自動帶 `Authorization: Bearer <token>` 與 `Idempotency-Key`；409／422 轉為結構化結果。
- 選用方式：`src/lib/api.ts` 的 `createApiClient()` 讀取 `import.meta.env.VITE_API_MODE`（`mock` 或 `live`）、`VITE_API_BASE`、`VITE_API_TOKEN`。頂部列的「API」狀態 pill 會顯示目前模式。

### 切成真後端（後端合併後）

1. 後端提供 `/api/v1`（預設 `http://127.0.0.1:7860`）。開發時 `vite.config.ts` 已把 `/api` proxy 到 `http://127.0.0.1:7860`。
2. 在 `frontend/.env.local`（不提交）設定：

   ```env
   VITE_API_MODE=live
   VITE_API_BASE=/api/v1
   VITE_API_TOKEN=<你的 admin 或 agent token>   # 僅開發用；正式請由後端 session／本機 token 處理
   ```

3. 將頁面的資料來源由 `mock.ts` 改為 `api.*`（Promise）；`api.ts` 已提供對應方法：

   | `TelaApiClient` 方法 | REST 端點（草案，依後端 OpenAPI 為準） |
   | --- | --- |
   | `getOverview()` | `GET /system/host`、`GET /jobs?status=active`、`GET /reviews/queue`、`GET /approvals?status=pending`、`GET /model-routes` |
   | `listSeries()` | `GET /series` |
   | `listPromptTasks()` | `GET /prompt-tasks?status=open` |
   | `claimPromptTask(id)` | `POST /prompt-tasks/{id}/claim`（回 `lease_token`、`expires_at`、`expected_version`） |
   | `submitPrompt(id, payload)` | `PUT /prompt-tasks/{id}`（帶 `Idempotency-Key`；200 ready／422 rejected／409 conflict） |
   | `listJobs()`／`cancelJob(id)` | `GET /jobs`、`POST /jobs/{id}/cancel` |
   | `getReviewQueue()` | `GET /reviews/queue`（判定：`POST /reviews/{id}/verdict`） |
   | `listApprovals()`／`decideApproval(id, decision)` | `GET /approvals`、`POST /approvals/{id}/approve|reject` |
   | `listModelRoutes()` | `GET /model-routes` |

4. 其他尚未包進 client 的端點（`/series/{id}/audio-policy`、`/episodes/{ep}/script:validate`、`/cuts/{id}/impact`、`/episodes/{ep}/tracks`、`/audio/music:generate`、`/voices`、`/dubbing/jobs`、`/training/*`、`/events` SSE 等）請沿 `TelaApiClient` 樣式擴充；SSE 可用 `EventSource` 或 `fetch` stream 接 `/api/v1/events?since=<cursor>`，`Last-Event-ID` 續接。
5. 目前所有按鈕的 mock 回饋都標示「mock 操作，不會送到後端」；接真 API 時把 `useNotice` 的呼叫換成 `api.*` 的 Promise 結果即可。

> 注意：`HttpTelaApi` 在 live 模式下才會被使用；mock 模式完全離線，不發真實外部請求。`src/lib/api.ts` 的 `validatePromptText()` 同步校驗邏輯與提示詞工坊共用（三段式欄位、`3dsrx`、12.25 秒時間軸、`low volume under the dialogue`）。

## 已知未完成／限制（W1 骨架）

- **尚未接真後端**：所有頁面資料為 mock；`HttpTelaApi` 為骨架，未經後端實測。無真實登入／session；僅顯示 mock 使用者與角色。
- **媒體播放器**：審核中心播放器與時間線接點試播為模擬播放頭（無真實影片／音檔解碼）；縮圖、聯絡表以 CSS 漸層示意。實際接入時需 `/assets/{id}` 與 `/assets/{id}/thumb`。
- **時間線**：trim 以 ±1 幀按鈕操作（未做拖曳手柄）；轉場僅硬切／短淡化；進階剪輯、9:16 安全區設定、1080p/4K 輸出列後續。
- **鍵盤快捷鍵**：J/K/P/F/U／1–9／Space／S 已可示範；僅在焦點不在輸入框時生效；手機精簡審核（PWA）列 P1，行動版僅一般 RWD。
- **音樂／配音**：生成為 mock 流程（無真實 ACE-Step／Qwen3-TTS 呼叫）；候選 waveform 為模擬；上傳音檔、實際試聽、口型同步（TBDub，P1）未做。
- **訓練 Skill 工坊**：P1 模組，頁面為完整骨架與 mock 資料集／job／eval／skill 狀態；MVP 只做資料集快照／匯出 hook，無真實訓練與 checkpoint 檔。
- **Agent 與 API**：MCP／OpenAPI／SSE 為說明與 mock 測試；未真實連線；複製設定片段使用 `navigator.clipboard`（需要 localhost 或 HTTPS，失敗時有提示）。
- **成本圖表、Webhook、多語言配音、PWA、Resolve Bridge**：依計劃書列 P1／上線版，本骨架未實作（僅在對應頁標示）。
- **測試**：未加入 vitest（本階段以 `tsc --noEmit`＋`vite build`＋SSR 冒煙檢查驗證）；建議 W2 補上元件與鍵盤互動測試。
- **樣式**：採 CSS 變數＋`color-mix()`（需 Chromium／Safari／Firefox 較新版本）；深／淺色主題以 `data-theme` 切換，深色為預設。

## 與計劃書的對應提醒

- 本工作只修改 `frontend/**`；未改 `backend/**`、`docs/**`、`README.md`、`scripts/**`。
- 頁面中的優先級 badge（P0-MVP／P0-上線／P1／影子／線上）與計劃書第六、九節一致；`local_only` 優先於任何備援、VLM 僅影子模式不自動放行、Q1a 不擋渲染、Q3 只擋交付、不做「耗盡重做次數自動放行」、C: 零寫入守衛、admin 僅 REST／本機等關鍵規則均在介面中明示。
- 尚未合併後端 API；待後端 `/api/v1` 就緒後，依上表把 mock 切為 live 並補齊其餘端點。
