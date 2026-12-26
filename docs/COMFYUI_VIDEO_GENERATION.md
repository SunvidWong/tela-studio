# 本地 ComfyUI 視頻生成（SingularityV3 / MiniMax H3 TimelineDirector）

Tela Studio 的「ComfyUI 視頻」頁把本地 ComfyUI 的 SingularityV3 9 節點視頻工作流接進來：
後端以 ComfyUI HTTP API 提交 **SingularityV3（MiniMaxH3TimelinePlanner + MiniMaxH3FiniteSegmentVideoSampler + SelfLift）**
模板工作流，前端提供送出、進度（`/history`＋`/progress`＋`/queue`）、取消（`/interrupt`）、結果與歷史；
完成的 mp4 與縮圖落成 Tela `library_asset`（video `source=comfyui_video`；縮圖 image `source=comfyui_video_thumb`）。

- 後端模組：`backend/app/comfyui_video/`（`template.py`、`comfyui.py`、`schemas.py`、`service.py`、`media.py`、`router.py`、`migrations.py`）
- 工作流模板：`config/video-workflows/singularityv3.json`（說明見 [`config/video-workflows/README.md`](../config/video-workflows/README.md)）
- 前端頁面：`frontend/src/pages/ComfyVideoPage.tsx`、`frontend/src/pages/live/LiveComfyVideoPage.tsx`（導覽「生成與審核」→「ComfyUI 視頻」，`#/comfyui-video`，第 18 頁）
- 測試：`backend/tests/test_comfyui_video_api.py`（mock ComfyUI HTTP／fake media，不佔 GPU）、`frontend/e2e/comfyui-video.spec.ts`

## 1. 工作流模板（9 節點）

模板檔：`config/video-workflows/singularityv3.json`（覆寫優先序：repo → `<data_root>/config/video-workflows/` → `TELA_VIDEO_WORKFLOW_DIR`，即 env 最高優先；`list_templates` 與 `load_template` 使用同一個後目錄覆寫前目錄順序）。`template.py` 以模板的 `workflow` 為骨架，將請求參數寫入 9 個節點：

| 節點 | class_type | 參數（預設） |
| --- | --- | --- |
| 1 | `UNETLoader` | `unet_name` 預設 `Sulphur3_10ErosMax_SingularityV2_TriPRISM_TurboFusion_realism_int8_convrot.safetensors`（亦可選 `Minimax-h3_Singularity_ref2va_v3_pruned_int8.safetensors` 或 `Minimax-h3_SingularityV3_x_10ErosMaxRaw_ref2va_TurboFusion8s_pruned_int8_convrot.safetensors`），`weight_dtype=default` |
| 2 | `CLIPLoader` | `clip_name` 預設 `qwen3vl_32b_minimax_h3_int8_convrot.safetensors`，`type=minimax`，`device=default` |
| 3 | `VAELoader` | `vae_name` 預設 `minimax_h3_video_vae_fp16.safetensors` |
| 8 | `VAELoader` | `vae_name` 預設 `minimax_h3_audio_vae_fp32.safetensors` |
| 9 | `BasicScheduler` | `scheduler=simple`、`steps=8`、`denoise=1.0`、`model=["1",0]` |
| 11 | `MiniMaxH3TimelinePlanner` | `width=1920`、`height=1088`、`generation_seconds`（最後一段时长）、`timeline_data` JSON 字串：`version=10`、`fps=24`、`secondPass=true`、`secondPassModel=minimax_h3_latent_upscaler_3d_bf16.safetensors`、`secondPassHighSteps=2`、`videoAudioEnabled=true`、`selection={start,duration}`、`images[1]`（參考圖）、`segmentConfig`（timeline 模式） |
| 13 | `KSamplerSelect` | `sampler_name=euler` |
| 29 | `SaveVideo` | `filename_prefix`（預設 `video/SingularityV3`，禁 `..`／反斜線）、`format=mp4`、`format.codec=h264` |
| 30 | `MiniMaxH3FiniteSegmentVideoSampler` | `seed`（0..2^32-1；省略＝後端隨機）、`continue_audio_latent=true`、`ref_image_size=match`、`finite_plan=["11",2]` |

- **TimelinePlanner 2 段（預設）**：`segmentConfig.count=2`、`segments=[{startFrame:0,endFrame:192},{startFrame:187,endFrame:396}]`（重疊 5 幀；`endFrame=396`、24fps → 16.5s；預設 `generation_seconds=(396-187)/24=8.708333…`、`selection.start=187/24`）。
- **SelfLift**：`secondPass=true`（高解析度第二段，`minimax_h3_latent_upscaler_3d_bf16.safetensors`、`secondPassHighSteps=2`）；`second_pass=false` 可關。
- **參數化**：`prompt`（同一提示詞套所有段）或 `segment_prompts[]`（每段一個，長度必須等於段數）、`global_prompt`、`seed`、`input_image`（library_asset id）或 `input_image_name`（ComfyUI input 相對路徑）、`resolution`／`width`+`height`、`segment_count`（1..8；2 段維持模板預設 `[0–192]/[187–396]`，其他段數按總幀數平均切分＋`overlap_frames` 重疊；顯式覆寫 `overlap_frames`（如 `0`／`30`）時，即使 2 段亦重算實際段邊界並套用到 workflow）、模型名、`steps`／`denoise`／`sampler`／`scheduler`、`filename_prefix`。

## 2. 環境變數

| 變數 | 預設 | 說明 |
| --- | --- | --- |
| `TELA_COMFYUI_BASE_URL`（別名 `TELA_COMFYUI_URL`） | `http://127.0.0.1:8188` | ComfyUI base URL；預設只允許 loopback，非 loopback 需 `TELA_COMFYUI_ALLOW_REMOTE=1` |
| `TELA_COMFYUI_TIMEOUT`／`TELA_COMFYUI_STATUS_TIMEOUT`／`TELA_COMFYUI_DOWNLOAD_TIMEOUT` | 20／30／120s | 單次請求／`/system_stats`＋`/object_info`／上傳與下載逾時 |
| `TELA_COMFYUI_VIDEO_POLL_TIMEOUT`（fallback `TELA_COMFYUI_POLL_TIMEOUT`） | `7200` | job 最長等待秒數（示例實跑約 20 分鐘）；逾時標 `failed` `comfyui_timeout` 並盡力取消自己的 prompt |
| `TELA_COMFYUI_VIDEO_VRAM_MB` | `66092` | 提交時申請的 GPU lease 顯存（MiB，示例峰值約 66 GB） |
| `TELA_COMFYUI_VIDEO_MIN_FREE_VRAM_MB` | `66092` | 提交前以 `/system_stats` 檢查可用顯存門檻（`0` 關閉；伺服器未回報時不阻擋）；不足回 `409 gpu_busy`（`reason=insufficient_free_vram`） |
| `TELA_COMFYUI_VIDEO_LEASE_TTL_SEC` | `3600` | GPU lease TTL（秒；每次進度輪詢 heartbeat 續約） |
| `TELA_COMFYUI_VIDEO_KEEPER_INTERVAL_SEC` | `30` | 背景 lease keeper 掃描間隔（秒，最小 1）：無需前端輪詢都會 heartbeat／重新申請 active lease，ComfyUI `/history` 確認完成／失敗即釋放 GPU reservation |
| `TELA_COMFYUI_VIDEO_LOST_GRACE_SEC` | `10` | 由 job 提交時間（`submitted_at`）起計；嚴格 `/queue` 成功、prompt 不在 queue 且 `/history/{id}` 亦空白而 elapsed ≥ 此秒數 → 判定 `comfyui_prompt_lost`（ComfyUI 重啟／crash／清 history），terminalize 並釋放 lease |
| `TELA_COMFYUI_VIDEO_UNREACHABLE_GRACE_SEC` | `300` | ComfyUI 完全不可達超過 `poll_timeout + grace`（history/queue probe 一直失敗）→ 標 `failed: comfyui_unreachable`（`reason=..._unreachable_past_grace`）或已請求取消標 `cancelled`，並釋放 lease，避免 lease 永久佔用 |
| `TELA_COMFYUI_VIDEO_FREE_ON_RELEASE` | `1`（開） | 完成／失敗／取消確認後、釋放 lease 前呼叫 ComfyUI `POST /free {"unload_models":true,"free_memory":true}`；提交前顯存不足亦會先 `/free` 再量一次。設 `0` 關閉（ComfyUI 會保留已載入模型顯存） |
| `TELA_COMFYUI_VIDEO_GPU_INDEX` | 未設（GPU 0） | 申請 lease 的 GPU index（須在 `TELA_GPU_INDICES`／允許清單內） |
| `TELA_VIDEO_WORKFLOW_DIR` | `config/video-workflows` | 最高優先的視頻工作流模板覆寫目錄（repo → `<data_root>/config/video-workflows/` → env，後者覆寫前者） |

## 3. GPU lease 與 ComfyUI 起停策略（只在提交時用 GPU）

1. **ComfyUI 由外部管理**：Tela **不自動起停** ComfyUI 進程；請在主機以 `main.py --listen 127.0.0.1 --port 8188` 啟動。剛起、未跑過 job 的 idle 顯存約 0.5 GB；跑完 job 後 ComfyUI 會保留已載入模型（數十 GB），所以本模組在完成／失敗／取消確認後預設先 `POST /free {"unload_models":true,"free_memory":true}` 再釋放 lease（`TELA_COMFYUI_VIDEO_FREE_ON_RELEASE=0` 可關）。Tela 的 `GET /status` 只讀 `/system_stats` 與 `/object_info`，**不佔 GPU、不提交 prompt**。
2. **只在提交時申請 lease**：`POST /comfyui-video/jobs` 先做參數/輸入圖驗證（上傳參考圖到 ComfyUI `input/minimax_h3_timeline_director/` 不用 GPU），然後依序：
   - 以 `job_type=comfyui_video`、`vram_mb=66092`（可調）、`mode=shared` 向核心 `GpuLeaseManager` 申請 GPU lease；若 Tela 引擎 render／訓練／其他視頻 job 已持有 lease，直接回 `409 gpu_busy`，**不阻塞 Tela 引擎**；
   - 以 `/system_stats`（按 `TELA_COMFYUI_VIDEO_GPU_INDEX` 揀 device）檢查可用顯存 ≥ 門檻（避免與其他外部 GPU 任務重疊）；不足會先 `POST /free` 再量一次，仍不足回 `409 gpu_busy`；
   - 檢查 ComfyUI `/queue` 必須為空（`comfyui_busy`），避免與外部 prompt 交錯；
   - `POST /prompt` 提交；失敗即釋放 lease 並刪除冪等鍵（可用同 key 重試）。
   - 送 `POST /prompt` **之前**先持久化 `result.submit_pending=true`＋`submit_client_id=tela-video-<job_id>`（`progress.stage=submitting`），所以即使 Tela 在 ComfyUI 接受後、回應處理前任一瞬間崩潰，重啟 recovery 仍可核對。
   - 若 `POST /prompt` 屬**不確定結果**（逾時、連線中斷、無效／缺 `prompt_id` 回應，ComfyUI 可能已接受），job 保持非終態（`progress.stage=submit_unknown`）並保留 lease，**不**刪冪等鍵；每次 `GET /jobs/{id}` 以每 job 唯一 `client_id`（`tela-video-<job_id>`）核對 `/queue`＋`/history`（`/queue` 用嚴格探測，非 200／無效 JSON 即當查詢失敗，唔會誤判不存在）：找到 → 持久化 `comfy_prompt_id` 回到 `submitted` 並繼續；兩個探測都成功但找不到 → 若屬已確定失敗（有例外）或已過提交寬限期（`max(30s, request_timeout*2)`）→ `failed: comfyui_submit_unknown`（或已請求取消則 `cancelled`）＋釋放 lease＋清冪等鍵以便重試；仍在提交寬限期內或任何探測失敗 → 保持待核對＋heartbeat 保留 lease。
   - 若提交在途期間收到取消（`cancel_requested=1`，job 尚未有 prompt id），job 保持 `queued` 並保留 lease；`POST /prompt` 返回後先持久化 `comfy_prompt_id`，再嘗試取消：ComfyUI 確認才 `cancelled`＋釋放 lease，未確認則保持 `submitted`/`cancel_requested=1` 待下次輪詢重試。若取消在提交前已到達（尚未 `POST /prompt`），直接 `cancelled`（`details.method=before_submit`）並釋放 lease。
3. **進度／釋放**：每次 `GET /comfyui-video/jobs/{job_id}` 以嚴格 `/queue` probe（先）＋`/history`（後）檢查；若已有完成結果會先下載落庫（即使 lease TTL 在沒人輪詢期間過期，也不會誤判 `gpu_lease_lost`），尚未完成才 heartbeat lease；完成、失敗、上游確認取消、`prompt_lost`、不可達／取消未確認超過硬上限 `timeout+grace`、逾時或 `gpu_lease_lost` 時釋放 lease（`gpu_lease` 表記 `released` 並寫 audit event）。`/interrupt` 係異步：2xx 後仍要確認 prompt 已離開 `queue_running` 才當確認終止，未確認時 job 保持非終態並保留 lease；但為免 lease 永久佔用，逾時後再過 `UNREACHABLE_GRACE` 仍未能確認會強制 terminalize（queue 可達但 cancel 未確認 → `comfyui_timeout` reason `timeout_cancel_unconfirmed_past_grace`；probe 失敗 → `comfyui_unreachable`）並釋放 lease（取捨：極端情況下 prompt 可能仍在跑，admin 可再 force cancel／清理 ComfyUI）。`/queue` 成功而同 `/history` 都空白且 elapsed 超過 `LOST_GRACE` 即判 `prompt_lost` 並釋放 lease。lease token 不會出現在任何 API 回應或日誌。
   - **背景續約**：app lifespan 啟動 `ComfyVideoLeaseKeeper` daemon thread（每 `TELA_COMFYUI_VIDEO_KEEPER_INTERVAL_SEC` 秒，預設 30s）掃描非終態 video job 並 heartbeat／必要時重新申請 lease，即使使用者關閉前端頁面，ComfyUI 仍在生成期間 GPU reservation 都唔會過期被引擎 render／訓練搶走；一確認 `/history` 有結果（完成或失敗）即釋放 lease，等下次 GET 下載落庫；若 queue/history 都空白且過 lost grace 會標 `prompt_lost` 釋放 lease，ComfyUI 不可達過 `timeout+grace` 亦會 fail/cancel 釋放 lease。
4. **重啟回收**：ComfyUI 獨立於 Tela 運行，所以 Tela 啟動時 `recover_interrupted_jobs(db, state=app.state)` 會保留有上游追蹤（有 `comfy_prompt_id` 或 `submit_pending`）的非終態 job（`progress.stage=recovering`），並**即時在新 in-memory `GpuLeaseManager` 重新申請 lease**（`vram_mb=66092`，舊 lease 行標 released；若 GPU 已被其他恢復 job 佔用則記 warning），令任何 poll 之前 Tela 引擎 render／訓練都唔可以搶 GPU；等下次 `GET /jobs/{id}` 先查 `/history`：已完成即下載落庫；仍在跑（或 lease 再失效）而 GPU 空閒會自動重新申請 lease 繼續（否則 `gpu_lease_lost`）。只有從未提交到上游（無 prompt id／非 `submit_pending`）的殘留 job 才標 `failed: interrupted_by_restart` 並釋放 lease 行。
5. **不干擾主機**：本模組不啟動／停止 ComfyUI、Tela 引擎或其他本機服務；重活請安排在既有重活窗或配合主機既有 GPU 租約流程，並以 `TELA_COMFYUI_VIDEO_MIN_FREE_VRAM_MB` 作第二道顯存閘。

## 4. API 端點（`/api/v1`）

| Method | Path | Scope | 說明 |
| --- | --- | --- | --- |
| GET | `/comfyui-video/status` | read\|admin | ComfyUI 可用性、`/system_stats`（版本／GPU 顯存，bytes 會換算 MiB）、`/object_info`（8 類必要節點／9 節點、unets/clips/vaes/upscalers、預設模型檢查、缺失清單）、`lease_policy`、`resolutions`／`defaults`、`prerequisites`（ffmpeg/ffprobe）、`templates`；不可達仍回 200 `available=false`＋結構化 `error` |
| GET | `/comfyui-video/templates` | read\|admin | 視頻工作流模板清單（id／name／defaults／resolutions／nodes 說明／node_count；`models` 為選填候選清單，預設空） |
| POST | `/comfyui-video/jobs` | produce\|admin（`Idempotency-Key` 可帶） | 參數驗證（`extra=forbid`）→ 上傳參考圖 → 建 9 節點 workflow → 申請 GPU lease → 顯存／queue 檢查 → `POST /prompt`；**202** 回 job（`id`／`comfy_prompt_id`／params／`workflow_api`／`gpu_lease_id`）；重複 key 同內容重播同 job，不同內容 409 `idempotency_conflict` |
| GET | `/comfyui-video/jobs/{job_id}` | read\|admin | 進度：先查 `/history/{prompt_id}`（已完成即下載落庫，即使 lease TTL 過期也不誤判），未完成才 heartbeat GPU lease＋best-effort `GET /progress?prompt_id=…`＋`GET /queue`；完成時下載 mp4 到 `<data_root>/library/videos/comfyui_video/`、ffprobe、ffmpeg 抽縮圖到 `<data_root>/library/images/comfyui_video/`，寫入 `library_asset` 並回 `output`（`asset_id`／`path`／`mp4_path`／`content_url`／`thumbnail_url`／`thumbnail_path`／寬高／fps／幀數／時長／音軌）；status `queued`\|`submitted`\|`running`\|`completed`\|`failed`\|`cancelled`；逾時後若上游未確認終止，保持非終態（`progress.stage=timeout_pending_cancel`）並保留 lease，下次輪詢重試取消，確認後才 failed＋釋放 lease |
| GET | `/comfyui-video/jobs/{job_id}/progress` | read\|admin | 與 `GET /jobs/{job_id}` 相同（顯式進度輪詢別名） |
| POST | `/comfyui-video/jobs/{job_id}/cancel` | produce\|admin（`force=true` 需 admin） | 只取消自己的 ComfyUI prompt：pending → `POST /queue {"delete":[prompt_id]}`；只在 `queue_running[0]` 是自己時 `POST /interrupt`（**異步確認**：2xx 後再查嚴格 `/queue`，prompt 仍 running/pending 就保持 pending、lease 保留；離開 queue 或 `/history` finished 才確認終止；`not_found` 且 queue 空白＋history 空白視為 `prompt_lost` 並確認終止）→ 標 `cancelled` 並釋放 lease；若 ComfyUI 暫時不可達／`/interrupt` 被拒／别的 prompt 正在跑／提交仍在途（`method=awaiting_submit`）→ **不**標終態、**保留 GPU lease**，記 `cancel_requested=1`、`progress.stage=cancelling`，提交返回時持久化 `comfy_prompt_id` 並嘗試取消，下次輪詢重試取消（確認後才 `cancelled`＋釋放 lease）；`force=true`（admin scope）唔等上游確認，直接標 `cancelled`（details.method=`admin_force`）並釋放 lease（再 best-effort `/free`）；已終態回 409 `job_not_cancellable`；重複取消回 200 |
| GET | `/comfyui-video/history?limit=20&status=` | read\|admin | 最近 job（新到舊；limit 1–100；status 需在狀態清單內）；每筆含 `output`（mp4 相對路徑／縮圖 URL）、`params`（模型／seed／提示詞／段範圍／SelfLift 等）與 `progress`；不含 `workflow_api` |

### 4.1 `POST /comfyui-video/jobs` 欄位

| 欄位 | 型別 | 說明 |
| --- | --- | --- |
| `template` | string | 預設 `singularityv3`；未知回 404 `template_not_found` |
| `prompt` | string | 同一提示詞套用所有段（與 `segment_prompts` 二選一） |
| `segment_prompts[]` | string[] | 每段一個提示詞；長度須等於段數，否則 422（`reason=segment_prompt_count_mismatch`） |
| `global_prompt` | string | `timeline_data.globalPrompt`（預設空） |
| `input_image` | string | 參考圖 library_asset id（kind=image；上傳到 ComfyUI input 子目錄）；與 `input_image_name` 二選一 |
| `input_image_name`／`input_image_width`／`input_image_height` | string／int | 已存在於 ComfyUI input 的相對路徑（寬高可選） |
| `resolution` | string | 模板 resolutions（`landscape_16_9` 1920×1088、`portrait_9_16`、`square_1_1`、`landscape_16_9_720`）或 `WxH` |
| `width`／`height` | int | 自訂寬高（64..4096，成對；對齊 16 倍數） |
| `segment_count` | int | 段數 1..8（預設 2 → 模板 `[0–192]/[187–396]`）；`overlap_frames` 預設 5；顯式覆寫 `overlap_frames`（如 `0`／`30`）時，即使 2 段亦按總幀數重算實際段邊界並套用到 workflow |
| `fps` | int | 預設 24（1..60） |
| `seed` | int | 0..2^32-1；省略＝隨機 |
| `unet_name`／`clip_name`／`video_vae`／`audio_vae` | string | 覆寫預設模型 |
| `steps`／`denoise`／`scheduler`／`sampler` | int/float/string | 預設 8／1.0／`simple`／`euler` |
| `second_pass`／`second_pass_model`／`second_pass_high_steps` | bool/string/int | SelfLift；預設 true／`minimax_h3_latent_upscaler_3d_bf16.safetensors`／2 |
| `video_audio_enabled`／`continue_audio_latent`／`ref_image_size` | bool/string | 預設 true／true／`match` |
| `filename_prefix` | string | SaveVideo 前綴（預設 `video/SingularityV3`；禁 `..`／反斜線） |

### 4.2 錯誤碼

| HTTP | code | 情境 |
| --- | --- | --- |
| 401／403 | `unauthorized`／`forbidden` | 缺 token／scope 不足（read vs produce） |
| 404 | `not_found`／`template_not_found`／`input_image_not_found` | job／模板／參考圖不存在 |
| 409 | `gpu_busy` | GPU lease 被 Tela 引擎／訓練／其他視頻 job 佔用，或可用顯存低於門檻（`reason=insufficient_free_vram`） |
| 409 | `comfyui_busy` | ComfyUI `/queue` 非空（`reason=comfyui_queue_not_empty`） |
| 422 | `invalid_input` | schema 驗證／段提示詞數不符／缺參考圖／非法前綴等 |
| 503 | `comfyui_unavailable`／`comfyui_egress_blocked`／`comfyui_invalid_url` | ComfyUI 連不上／非 loopback URL 未開放 |
| 502／504 | `comfyui_workflow_error`／`comfyui_upstream_error`／`comfyui_timeout` | `/prompt` 被拒／ComfyUI 非 200／單次 HTTP 逾時 |
| 200 job `failed` | `comfyui_workflow_error`／`comfyui_out_of_memory`／`comfyui_no_output`／`comfyui_timeout`／`comfyui_unreachable`／`comfyui_prompt_lost`／`comfyui_submit_unknown`／`gpu_lease_lost`／`interrupted_by_restart` | 執行期失敗（job 狀態與 `error`） |
| 200 job `cancelled` | `cancelled` | 使用者取消（`error.details.method`＝`queue_delete`／`interrupt`／`running_not_current`） |

## 5. 前端（`#/comfyui-video`）

- 「生成與審核」→「ComfyUI 視頻」：顯示 ComfyUI 狀態、9 節點/模型檢查、GPU 顯存與 lease 策略（僅提交時用 GPU）。
- 表單：參考圖（下拉 library_asset 或上傳 ≤25 MB）、提示詞（同一提示詞／各段獨立 textarea）、段數、解析度或自訂寬高、UNET 模型、seed、steps、SelfLift 開關與第 2 步數、`filename_prefix`。
- 送出後每 1.5 秒輪詢 `GET /comfyui-video/jobs/{id}`，顯示 stage／百分比／queue／`value/max`／node；進行中可「取消生成（/interrupt）」（`POST /cancel`）。
- 完成顯示 `<video>`（Authorization fetch → blob URL，token 不進 URL）、下載 mp4、縮圖、mp4/縮圖相對路徑、參數 JSON；歷史表列出時間／狀態／模型／seed／段數／mp4 路徑／縮圖並可載入結果。
- `VITE_API_MODE=mock`（預設）走 `MockTelaApi`（不發請求）；`live` 走 `/comfyui-video/*` 與既有 `/library/*`。E2E 見 `frontend/e2e/comfyui-video.spec.ts`。

## 6. 驗證與限制

- 後端測試：`backend/tests/test_comfyui_video_api.py`（mock `httpx.MockTransport`＋fake media；涵蓋 status、模板 builder 9 節點/2 段/SelfLift/selection、submit→progress→complete→library asset＋縮圖→history、取消（queue delete/interrupt）、auth/idempotency/validation、GPU lease 互斥與顯存門檻、submit 失敗與 OOM、逾時、重啟回收、模板無內部路徑）。不需 GPU、不需真 ComfyUI、不需 ffmpeg。
- 模型權重不隨 repo 發布；需自行把 3 個 SingularityV3 safetensors、Qwen3-VL、video/audio VAE、SelfLift latent upscaler 放到 ComfyUI 的模型路徑（可用 `extra_model_paths.yaml` 的 `singularity_v3` 節指向私有目錄）並安裝 `Songssx/ComfyUI-MiniMaxH3-TimelineDirector` custom node。
- 示例真機實跑：1920×1088、396 幀、24fps、16.5s、h264+aac；約 19 分 50 秒、峰值顯存約 66 GB（無 Tela runtime DLL、走原生 ComfyUI 採樣）。
- `/progress` 端點非所有 ComfyUI 版本都有：沒有時退回 `/queue`＋`/history`（`progress.percent` 可為 `null`）。
- 本版不管理 ComfyUI 進程生命週期；不自動重試 `POST /prompt`（失敗回 409/502/503/504，可用同一 `Idempotency-Key` 重試）；不做逐段拼接/剪輯（由 `SaveVideo` 輸出單一 mp4）。
- Lease 鎖與 `GpuLeaseManager` 皆為進程內狀態，建議以單 worker uvicorn 運行 Tela；admin 可用 `POST /comfyui-video/jobs/{id}/cancel?force=true`（需 admin scope）強制標 cancelled 並釋放 lease，唔使等上游確認。
