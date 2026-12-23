# 本地 ComfyUI 生圖（Krea2 白玉 AIO 文生圖）

Tela Studio 的「生圖」頁把本地 ComfyUI 接進來：後端以 ComfyUI HTTP API 提交
**Krea2 白玉 AIO 文生圖**工作流，前端提供工作流所有微調參數、輪詢狀態、結果畫廊
（放大／下載／參數／seed）與歷史列表，生成圖片落成 Tela `library_asset`
（kind=`image`，source=`comfyui`），可在資產庫與既有 artifact 流程沿用。

- 後端模組：`backend/app/image_api/`（`comfyui.py`、`presets.py`、`schemas.py`、`service.py`、`router.py`、`migrations.py`）
- 工作流預設：`config/image-presets/krea2-white-marble-t2i.json`（說明見 [`config/image-presets/README.md`](../config/image-presets/README.md)）
- 前端頁面：`frontend/src/pages/ImagePage.tsx`、`frontend/src/pages/live/LiveImagePage.tsx`（導覽「生圖」，`#/image`）
- 測試：`backend/tests/test_image_api_comfyui.py`、`frontend/e2e/image.spec.ts`

## 1. 工作流與節點

原始 UI 工作流（`krea2🌸白玉AIO🌸文生圖.json`）轉成 ComfyUI `/prompt` 的 API 格式（nodes dict），節點順序：

```
CheckpointLoaderSimple（Krea2 FP8）
  → [LoraLoaderModelOnly（LoRA 名 + 權重）]
  → [PathchSageAttentionKJ（可關）]
  → CLIPTextEncode 正向 / CLIPTextEncode 負向（空負向 = ConditioningZeroOut）
  → EmptyLatentImage（寬 × 高 × batch）
  → KSampler（seed / steps / cfg / sampler / scheduler / denoise）
  → VAEDecode
  → [ImageScaleToTotalPixels → SeedVR2LoadDiTModel + SeedVR2LoadVAEModel → SeedVR2VideoUpscaler]
  → [LayerColor: Brightness & Contrast → LayerFilter: AddGrain]
  → SaveImage
```

- UI 工作流裡的 `TTResolutionSelector`、`Seed (rgthree)` 在 API 工作流直接展開成
  `EmptyLatentImage` 寬高與 `KSampler.seed`，少兩個自訂節點依賴。
- 負向提示詞空白時沿用原工作流的 `ConditioningZeroOut`；填了負向提示詞則改成真正的
  負向 `CLIPTextEncode`。
- 預設值來自 `config/image-presets/krea2-white-marble-t2i.json`：
  checkpoint `Krea2-turbo-White_Marble-AIO_V1_FP8.safetensors`（原 UI 節點是 BF16，主機實際是 FP8）、
  LoRA 預設 `krea2\breast_size_v2_krea2_loraholic.safetensors`（gpu-host 已安裝，Windows 分隔符；weight 1.0，可選／可關；
  原工作流的 `KREA2-胸部滑块.safetensors` 主機未安裝，若補上可改選）、1088×1920、steps 8、
  cfg 1.0、sampler `euler`、scheduler `simple`、SeedVR2 關（目標 2160）、後期關。
  seed 統一範圍 **0..2^32-1**（SeedVR2VideoUpscaler 的 seed 輸入上限；`build_workflow` 另有防禦性 fold `seed % 2**32`）。
- 後期處理順序：`VAEDecode →（SeedVR2 放大）→ LayerColor → LayerFilter → SaveImage`。
- `filename_prefix` 預設 `Tela/krea2-white-marble`（禁 `..`／反斜線／控制字元）。

## 2. 環境變數

| 變數 | 預設 | 說明 |
| --- | --- | --- |
| `TELA_COMFYUI_BASE_URL`（別名 `TELA_COMFYUI_URL`） | `http://127.0.0.1:8188` | ComfyUI base URL；預設只允許 loopback |
| `TELA_COMFYUI_ALLOW_REMOTE` | 未設 | 設 `1` 才允許非 loopback 的 ComfyUI URL（外送白名單） |
| `TELA_COMFYUI_TIMEOUT` | `20` | 單次 HTTP 請求逾時（`/prompt`、`/history` 等）秒數 |
| `TELA_COMFYUI_STATUS_TIMEOUT` | `30` | `/system_stats` + `/object_info` 探索逾時（大量 custom nodes 的 `/object_info` 可達 ~10 MB、數秒） |
| `TELA_COMFYUI_DOWNLOAD_TIMEOUT` | `120` | `/view` 下載圖片逾時秒數 |
| `TELA_COMFYUI_POLL_TIMEOUT`（別名 `TELA_COMFYUI_JOB_TIMEOUT`） | `1800` | 本地 job 最長等待時間；逾時 job 變 `failed`（`comfyui_timeout`）並盡力取消 ComfyUI prompt |
| `TELA_COMFYUI_CLIENT_ID` | `tela-studio` | `/prompt` 的 `client_id` |
| `TELA_COMFYUI_MAX_IMAGES` | `8` | 單一 job 最多下載幾張輸出圖 |
| `TELA_IMAGE_PRESETS_DIR` | — | 額外／覆寫的 image preset 目錄（見 presets 搜尋順序） |
| `TELA_IMAGE_HISTORY_RECONCILE_LIMIT` | `3` | `GET /images/history` 順帶推進未終態 job 的數量上限（0 關閉；最多 20） |

> 遠端 URL 未開 `TELA_COMFYUI_ALLOW_REMOTE=1` 會回 503（`comfyui_egress_blocked`，details 標明 host）。

## 3. 啟動 ComfyUI（gpu-host）

主機安裝在 `<comfyui-root>\ComfyUI-Installs\ComfyUI\ComfyUI\`，Python 是
`<comfyui-root>\ComfyUI-Installs\ComfyUI\ComfyUI\.venv\Scripts\python.exe`（Python 3.13）。
它的 `extra_model_paths.yaml` 指向 `<comfyui-root>\ComfyUI-Shared\`：

- checkpoints：`<comfyui-root>\ComfyUI-Shared\models\checkpoints\`（已有 `Krea2-turbo-White_Marble-AIO_V1_FP8.safetensors`）
- loras：`<comfyui-root>\ComfyUI-Shared\models\loras\`（含 `krea2/...` 子目錄）
- SeedVR2 模型：`<comfyui-root>\ComfyUI-Installs\ComfyUI\ComfyUI\models\SEEDVR2\`（`seedvr2_ema_3b_fp8_e4m3fn.safetensors`、`ema_vae_fp16.safetensors`）

啟動前先確認 8188 沒有別的進程（另一個 worker 可能已起好，**不要起第二個實例**）：

```powershell
Get-NetTCPConnection -LocalPort 8188 -ErrorAction SilentlyContinue
```

在 gpu-host 上（先 dot-source `env.ps1`，令快取寫到 P:）：

```powershell
. '<tela-root>\scripts\windows\env.ps1' -Quiet
Set-Location '<comfyui-root>\ComfyUI-Installs\ComfyUI\ComfyUI'
& '.\.venv\Scripts\python.exe' main.py --listen 127.0.0.1 --port 8188
```

- 首次啟動（110+ custom nodes、載入所有節點定義）在這台主機需要 **約 3–4 分鐘**；
  `GET http://127.0.0.1:8188/system_stats` 有回應才算 ready。之後 `/object_info` 第一次可能 8–10 秒。
- **不要用 `Start-Process ... -RedirectStandardOutput` 啟動**：這版 ComfyUI 的
  `app/logger.py` `LogInterceptor` 會重新包裝 `sys.stdout`，stdout 被重定向到檔案時，
  `tqdm` 進度條 flush 會拋 `[Errno 22] Invalid argument`（KSampler 執行時失敗）。
  要嘛用可互動 console 前景跑，要嘛在背景 SSH session 前景跑（stdout 是 pipe 時正常）。
- 不要佔用 8000（svchost）、Ollama 11434、Strata 8081–8082。GPU 同一時間只跑一個重任務；
  Krea2 FP8 + SeedVR2 需要約 24 GB 以上 VRAM，若 GPU 被另一個 worker 佔用（例如 `tela.exe`）先等它結束。
- 停止：在跑 ComfyUI 的 console 按 Ctrl+C / 關閉 SSH session，或只殺自己的 `main.py` 進程樹
  （不要殺別人的 `tela.exe`／Strata）。

## 4. API 端點（`/api/v1`）

| Method | Path | Scope | 說明 |
| --- | --- | --- | --- |
| GET | `/images/comfyui/status` | read\|admin | ComfyUI 可用性（`GET /system_stats`）+ 資源清單（`GET /object_info`：checkpoints／loras／samplers／schedulers／upscale／seedvr2 models／節點可用性）；ComfyUI 不可達時仍回 200，`available=false`、`error` 為結構化錯誤 |
| GET | `/images/presets` | read\|admin | 列出 preset（id／name／description／defaults／resolutions／upscale_resolutions／notes） |
| POST | `/images/generate` | produce\|admin（可帶 `Idempotency-Key`） | 驗證參數 → 轉 API workflow；**短事務**寫入 `image_job(status=queued)` 並佔用冪等鍵 → **事務外**呼叫 ComfyUI `POST /prompt`（不持 SQLite 寫鎖跨網路）→ 第二個短事務回寫 `submitted`＋`comfy_prompt_id`，回 **202** job（含 `id`、`comfy_prompt_id`、effective `seed`／params／`workflow_api`）；提交失敗把 job 標 `failed` 並釋放冪等鍵（同 key 可重試），回 502/503/504 |
| GET | `/images/jobs/{job_id}` | read\|admin | 輪詢 `GET /history/{prompt_id}`；完成時下載 `/view` 圖片、存成 `library_asset`（kind=`image`）、回 job（`status`／`images`／`duration_ms`／`seed`／`error`）；逾時上限依 `TELA_COMFYUI_POLL_TIMEOUT`（盡力安全取消自己的 prompt） |
| POST | `/images/jobs/{job_id}/cancel` | produce\|admin（可帶 `Idempotency-Key`） | 取消未終態 job：查 `/queue`；自己的 prompt 在 `queue_pending` → `POST /queue {"delete":[prompt_id]}`；只有自己的 prompt 是 `queue_running[0]` 才 `POST /interrupt`（絕不無條件 interrupt 别人的 prompt）；status 記 `cancelled`、`error.code=cancelled`、details method/prompt_id/cancelled_by；已 `completed`/`failed` 回 409 `job_not_cancellable`；重複取消回 200 cancelled |
| GET | `/images/history?limit=20&status=` | read\|admin | 最近生圖 job（新到舊，limit 1–100，status `queued`／`submitted`／`running`／`completed`／`failed`／`cancelled`）；**查詢時順帶推進最多 `TELA_IMAGE_HISTORY_RECONCILE_LIMIT`（預設 3）個未終態 job**（拉 history／下載落庫／逾時判定），所以沒人輪詢 GET job 時 history 也不會卡在 running；history item 省略 `workflow_api`（只在 job 詳情回傳） |

### 4.1 `POST /images/generate` 參數

所有欄位皆可省略（preset 預設補值），`prompt` 必填（也可用 `positive_prompt`）：

| 欄位 | 型別 | 說明 |
| --- | --- | --- |
| `preset` | string | 預設 `krea2-white-marble-t2i`；未知回 404 `preset_not_found` |
| `checkpoint` | string | CheckpointLoaderSimple 的 `ckpt_name` |
| `lora_name` / `lora_weight` | string / float | `LoraLoaderModelOnly`；`lora_name: ""`／`null`（或 `none`）停用；權重 -10..10 |
| `prompt`（alias `positive_prompt`） | string | 正向提示詞（1..8000） |
| `negative_prompt`（alias `negative`） | string | 負向提示詞（≤4000）；空白走 ConditioningZeroOut |
| `resolution` | string | preset 的 `resolutions[].id`（如 `portrait_9_16`／`landscape_16_9`／`square_1_1`），或 `WxH`／`1080x1920` |
| `width` / `height` | int | 自訂寬高（64..4096，必須成對）；給了就優先於 `resolution`（回 `resolution: custom`）；會取整到最近 16 的倍數，原值記在 `params.requested_width/height` |
| `steps` | int | 1..100 |
| `cfg` | float | 0..30 |
| `sampler` / `scheduler` | string | KSampler 的 `sampler_name`／`scheduler`（預設 `euler`／`simple`） |
| `seed` | int | **0..2^32-1**（統一上限＝SeedVR2VideoUpscaler seed 上限）；省略 = 後端隨機（同範圍）並在 job 回應實際 seed；超過回 422（不再讓 ComfyUI 502） |
| `batch_size` | int | 1..8 |
| `denoise` | float | 0..1（預設 1.0） |
| `upscale` | object | `enabled`、`resolution`（目標 2160 等）、`scale`（倍率 >1，**有值時覆蓋 resolution**：`round(max(w,h)*scale)`）、`max_resolution`、`dit_model`、`vae_model`、`device`、`blocks_to_swap`、`swap_io_components`、`offload_device`、`attention_mode`、`color_correction`、`pre_scale_megapixels`、`pre_scale_method` |
| `postprocess` | object | `enabled`、`brightness`、`contrast`、`saturation`、`grain_power`、`grain_scale`、`grain_sat` |
| `sage_attention` | string | `auto` 或 `off`（省略／off 時不建 PathchSageAttentionKJ 節點） |
| `filename_prefix` | string | SaveImage 的 `filename_prefix`（≤120，禁 `..`／反斜線） |

錯誤回應（FastAPI 統一 `ApiError` 格式 `{code,message,details,request_id}`）：

| HTTP | code | 情境 |
| --- | --- | --- |
| 401／403 | `unauthorized`／`forbidden` | 缺 token／scope 不足 |
| 404 | `preset_not_found`／`not_found` | 未知 preset／job |
| 409 | `job_not_cancellable` | 取消已完成／已失敗的 job（details `job_status`） |
| 422 | `invalid_input` | Pydantic 驗證失敗或服務層參數檢查（如 resolution 不存在、寬高不成對、seed 超 2^32-1） |
| 503 | `comfyui_unavailable` | ComfyUI 連不上／拒絕連線（`details.upstream_message`、`base_url`） |
| 503（或 403） | `comfyui_not_configured`／`comfyui_invalid_url`／`comfyui_egress_blocked` | URL 設定錯誤或非 loopback 且未開 allow remote |
| 504 | `comfyui_timeout` | 單次 HTTP 請求逾時（`TELA_COMFYUI_TIMEOUT`）；job 輪詢過久則 job 變 `failed` + `comfyui_timeout`（HTTP 200 job） |
| 502 | `comfyui_workflow_error` | `/prompt` 回 node_errors／驗證失敗（details 含 `node_errors`）、ComfyUI 執行報錯（job `error.code=comfyui_workflow_error`，details 只有精簡 `errors[]`：node_id／node_type／exception_type／message／traceback_tail，不存 tensor dump） |
| 502 | `comfyui_upstream_error` | ComfyUI 回非 200 或 `/view` 下載失敗 |
| 200 job `failed` | `comfyui_no_output` | prompt 完成但 outputs 沒有圖片 |
| 200 job `cancelled` | `cancelled` | `POST /images/jobs/{id}/cancel` 成功（`error.code=cancelled`，details 含 `method`／`prompt_id`／`cancelled_by`） |

### 4.1.1 狀態機、鎖與推進

- job status：`queued`（短事務佔位、等 `POST /prompt`）→ `submitted`（已拿到 `comfy_prompt_id`）→ `running`（首次 poll 或 history 推進時尚無 history entry）→ `completed`／`failed`／`cancelled`（終態）。
- `POST /images/generate` 不會跨網路呼叫持有 SQLite 寫鎖：冪等檢查＋`queued` 占位＋冪等鍵預留是一個短 `BEGIN IMMEDIATE` 事務；ComfyUI `POST /prompt` 在事務外執行；成功／失敗再用第二個短事務回寫。並發重複請求（同 `Idempotency-Key`）在提交期間會拿到同一個 `queued` job id；提交失敗會把占位 job 標 `failed` 並刪除冪等鍵，允許同 key 重試。
- `GET /images/jobs/{id}` 與 `GET /images/history` 都會推進 job。history 每次最多推進 `TELA_IMAGE_HISTORY_RECONCILE_LIMIT`（預設 3）個未終態 job，遇到 ComfyUI 不可達／逾時即停止本次推進，不讓 history 卡住；未推進的 job 保持原狀態，下次查詢再試。超過 `TELA_COMFYUI_POLL_TIMEOUT` 的 job 會被標 `failed`＋`comfyui_timeout`。
- 取消只操作自己的 prompt：`POST /queue {"delete":[...]}` 針對 prompt_id；`POST /interrupt` 只在 `GET /queue` 確認 `queue_running[0] == prompt_id` 時送出（若别的 prompt 在跑，回 `method=running_not_current` 且不 interrupt）。
- 失敗回滾：下載圖片先寫 `<data_root>/library/images/comfyui/`，若寫 DB/更新 job 失敗會刪除本次新寫的檔案（避免孤兒檔）。
- 前端 `/object_info` 節點可用性：`sage_attention=false` 自動設 off；`layer_color`/`layer_filter=false` 自動關後期；SeedVR2 任一節點 false 自動關放大；LoRA 不在 loras 清單自動改為「不使用 LoRA」並提示。

### 4.2 Job 回應形狀（節錄）

```json
{
  "id": "imggen_…",
  "kind": "image",
  "status": "completed",
  "preset": "krea2-white-marble-t2i",
  "workflow": "krea2-white-marble-t2i",
  "comfy_prompt_id": "…",
  "model": "Krea2-turbo-White_Marble-AIO_V1_FP8.safetensors",
  "lora": {"name": "krea2/…safetensors", "weight": 0.8},
  "prompt": "一位亚洲女性，雨夜修表铺门口…",
  "negative_prompt": "low quality, blurry, watermark",
  "width": 1088,
  "height": 1920,
  "steps": 8,
  "cfg": 1.0,
  "sampler": "euler",
  "scheduler": "simple",
  "seed": 424242,
  "batch_size": 1,
  "upscale": {"enabled": false},
  "postprocess": {"enabled": false},
  "images": [
    {
      "index": 0,
      "filename": "krea2-white-marble_00001_.png",
      "asset_id": "img_…",
      "artifact_id": "img_…",
      "content_url": "/api/v1/library/assets/img_…/content",
      "thumb_url": "/api/v1/library/assets/img_…/thumb",
      "content_type": "image/png",
      "size_bytes": 1234567,
      "sha256": "…",
      "width": 1088,
      "height": 1920
    }
  ],
  "image_urls": ["/api/v1/library/assets/img_…/content"],
  "duration_ms": 12345.6,
  "error": null
}
```

### 4.3 Artifact／媒體庫

- 圖片檔案寫到 `<data_root>/library/images/comfyui/<asset_id><ext>`，並插入
  `library_asset` 一列（`kind=image`、`source=comfyui`、`license_status=unverified`、`version=1`）。
- 因此 `GET /api/v1/library/assets?source=comfyui`、`GET /library/assets/{id}`、
  `GET /library/assets/{asset_id}/content` 都直接可用；前端用
  `fetchLibraryAssetBlob(asset_id, 'content')`（fetch + Bearer token → blob: URL，token 不進 URL）。
- `metadata` 記錄：`source=comfyui`、`workflow`、`preset`、`job_id`、`comfy_prompt_id`、
  `comfy_output{filename,subfolder,type,node_id}`、`model`／`checkpoint`、`lora_name`／`lora_weight`、
  `prompt`、`negative_prompt`、`width`／`height`、`steps`、`cfg`、`sampler`、`scheduler`、`seed`、
  `batch_size`、`upscale`、`postprocess`、`duration_ms`、`index`。

## 5. 前端「生圖」頁

- 導覽列「生成與審核」→「生圖」（`#/image`，第 16 頁；`PageHeader index=16`）。標題 live 模式為「生圖（Live）」。
- 狀態面板：ComfyUI 可用性、base URL、版本、延遲、裝置、錯誤／warning、資源數量
  （Checkpoint／LoRA／Sampler／Scheduler／SeedVR2 與後期節點有無）。
- 工作流微調表單：
  - 工作流預設 select、模型 Checkpoint select（資源清單 + preset hints）
  - LoRA select（「不使用 LoRA」+ `/object_info` 清單；預設值不在清單時顯示警告）、LoRA 權重滑桿 + 數字
  - 正向／負向提示詞 textarea
  - 尺寸／解析度檔 select（各豎屏／橫屏／方形檔 + 自訂寬高）；自訂時顯示寬高輸入與有效尺寸
  - Seed 模式（隨機 checkbox + 固定 seed 數字；隨機時送 `seed=null`，完成後顯示實際 seed）
  - Steps／CFG／Batch；Sampler／Scheduler select
  - SeedVR2 放大 checkbox + 目標解析度 select + 倍率輸入 + DiT／VAE 模型 select；進階 `device`／`blocks_to_swap`／`attention_mode`／`color_correction`／`pre_scale_megapixels`
  - 後期處理 checkbox + brightness／contrast／saturation／grain_power／grain_scale／grain_sat
  - 進階：SageAttention（auto／off）、filename_prefix
- 生成：按「生成圖片」→ `POST /images/generate`（自動 `Idempotency-Key`）→ 每 0.9 秒輪詢
  `GET /images/jobs/{id}`（最多 `MAX_POLLS=1200`，錯誤時顯示 ErrorBlock 與「重新輪詢」）。
  完成後結果面板顯示狀態／job id／ComfyUI prompt id／seed／尺寸／模型／SeedVR2／後期，
  進行中可按「取消生成」（`POST /images/jobs/{id}/cancel`）；結果圖 grid 每張可「放大／參數」
  （Lightbox：大圖、下載 PNG、seed／尺寸／steps／cfg／sampler／模型／LoRA／SeedVR2／耗時／prompt、
  完整參數 JSON）與「下載」。Seed 輸入上限 4294967295（2^32−1）；LoRA 不在 ComfyUI 清單時自動停用；
  節點缺失（SageAttention／SeedVR2／LayerColor/AddGrain）時自動關閉並停用對應控制。
- 歷史面板：`GET /images/history` 表格（時間／狀態／提示詞／seed／尺寸／模型／LoRA／放大／張數／耗時），
  「載入結果」可重新顯示該次結果。
- mock 模式（`VITE_API_MODE=mock`）由 `MockTelaApi` 提供同樣的 status／presets／generate／job／history
  與 SVG 佔位預覽，不發 HTTP。

## 6. 測試與驗證

### 6.1 自動化測試（本機，無真 ComfyUI／GPU）

```sh
cd backend
.venv/bin/python -m ruff check .
.venv/bin/python -m pytest -q tests/test_image_api_comfyui.py
cd ../frontend
npm run typecheck && npm run build && npm run smoke
npx playwright test e2e/image.spec.ts
```

- 後端 `test_image_api_comfyui.py`（10 測試）用 `httpx.MockTransport` 假 ComfyUI：
  status／object_info 資源解析（含新式 COMBO、`system.os`）、unreachable 狀態、presets／workflow builder
  （正負提示詞、LoRA 開關、SageAttention、SeedVR2、後期鏈）、generate→poll→下載→library_asset 驗證
  （bytes／sha256／PNG 尺寸／metadata）、history 篩選與 history 順帶推進 pending job（且 history item 省略
  `workflow_api`）、冪等鍵／scope／422 驗證（含寬高取整 16、seed 上限 2^32−1）、
  502 node_errors／503 unreachable／504 timeout／history 執行錯誤／輪詢逾時／無輸出／`/view` 失敗、
  URL loopback／remote 策略；**PR #114 复核新增**：`test_seed_cap_and_upscale_seed`（隨機 seed＋SeedVR2
  與防禦性 fold）、`test_generate_submit_runs_outside_db_write_lock`（在 mock `/prompt` submit 期間由另一個
  連線成功寫 DB，證明未持 `BEGIN IMMEDIATE`）、`test_history_reconciles_pending_jobs`、
  `test_cancel_job_and_safe_interrupt`（pending→queue delete、别人 running 不 interrupt、自家 running 才
  interrupt、已完成 409、reader 403）。
- 前端 Playwright `e2e/image.spec.ts`（5 tests）用 `e2e/mock-api.ts` fixtures：頁面載入與
  表單預設（含新預設 LoRA）、完整生成流程（LoRA 權重／seed／放大／後期／輪詢／Lightbox／歷史）、
  自訂寬高 + 放大倍率、503 錯誤顯示、預設 LoRA 不在 `/object_info` 自動停用、`POST /images/jobs/{id}/cancel`
  取消進行中 job；`fixture-routes.json` 新增 6 條 `/images/*` route 並納入
  `test_frontend_e2e_fixture_contract.py` required families。

### 6.2 gpu-host 真機驗證（2026-12-23）

環境：gpu-host（127.0.0.1），ComfyUI 0.48.0（`<comfyui-root>\ComfyUI-Installs\ComfyUI\ComfyUI\`，
Python 3.13.12、`.venv`），`127.0.0.1:8188`；Tela 後端以隔離埠 `18591`＋暫存 data root
`<tela-root>\temp\comfyui-image\real-data` 啟動（未改部署 `<tela-root>\app`、未佔用 8000／11476／8081-8082）。
ComfyUI 由背景 SSH session 前景啟動（首次啟動約 4 分鐘；`/object_info` 約 10.08 MB、8–10 秒）。
另發現並修正兩個真機問題：`/object_info` 的 SeedVR2 模型清單是 ComfyUI 新式 `["COMBO", {"options": [...]}]`
格式（parser 已支援）；`Start-Process -RedirectStandardOutput` 啟動 ComfyUI 會因 `app/logger.py`
`LogInterceptor` flush 報 `[Errno 22] Invalid argument`（改背景 SSH 前景啟動）。

`GET /api/v1/images/comfyui/status`（真 HTTP，Bearer read+produce token）：
`available=true`、`ok=true`、`latency_ms≈8.6–10.4s`；
resources：checkpoints 3 個（含 `Krea2-turbo-White_Marble-AIO_V1_FP8.safetensors`）、
loras 100+（Krea2 子目錄，Windows 分隔符如 `krea2\breast_size_v2_krea2_loraholic.safetensors`；
**預設 preset 的 `KREA2-胸部滑块.safetensors` 不在主機 loras 目錄**）、
samplers 66、schedulers 11、seedvr2_dit_models 10（含 `seedvr2_ema_3b_fp8_e4m3fn.safetensors`）、
seedvr2_vae_models 1（`ema_vae_fp16.safetensors`）、nodes 全部 true
（LayerColor／LayerFilter／SeedVR2×3／PathchSageAttentionKJ／TTResolutionSelector／rgthree Seed）。

**真機生成 1（基本 Krea2 文生圖，1088×1920）**

- 呼叫：`POST /api/v1/images/generate`（202，prompt「一位亚洲女性，雨夜修表铺门口，暖黄灯光，电影感人像，高清细节，浅景深」；
  negative「low quality, blurry, watermark」；checkpoint Krea2 FP8；LoRA `krea2\breast_size_v2_krea2_loraholic.safetensors` weight 0.8；
  resolution `portrait_9_16`；steps 8、cfg 1.0、euler、simple、seed 424242、batch 1；upscale/postprocess off）
- job：`imggen_2871c18ecd3c4d339c516aeba76bca15`、ComfyUI prompt `3b8df72b-cac4-4153-b4b7-94f373e81c45`；
  輪詢（5s 間隔）→ `completed`，`duration_ms=35883.2`（約 35.9s）。
- artifact：`img_156d10503269434684de9337a233cf98`，PNG **1088×1920、2,924,744 bytes**、
  sha256 `83ae9429…61e4d8`；`GET /api/v1/library/assets/{id}/content` 200；已下載到
  `/home/user/.agent-a/bots/bot/evals/tela-comfyui-image-smoke-1088x1920.png`（job JSON
  `tela-comfyui-image-smoke-job.json`）。
- 技術檢查：PNG 可正常解碼（ffprobe rgb24），非空白（signalstats YAVG 76.24／YMIN 13／YMAX 234／SATAVG 14.80）。

**真機生成 2（換 seed + LoRA 權重 + 換解析度 + SeedVR2 放大 + 後期）**

- 呼叫：`seed=777777`、LoRA weight 0.6、`resolution=landscape_16_9`（1376×768）、
  `upscale.enabled=true`、`resolution=2160`（SeedVR2LoadDiTModel `seedvr2_ema_3b_fp8_e4m3fn.safetensors`＋
  SeedVR2LoadVAEModel `ema_vae_fp16.safetensors`，ImageScaleToTotalPixels 1 MP → SeedVR2VideoUpscaler resolution 2160）、
  `postprocess.enabled=true`（brightness 1.05、contrast 0.97、grain_power 0.1、grain_scale 0.2）。
- job：`imggen_a81e8d1a04df441792ef84355c58111d`、ComfyUI prompt `d43318f0-45c0-487d-88b4-6dbedcd60d2c`；
  `completed`，`duration_ms=86235.4`（約 86.2s，含 SeedVR2 3B 放大＋LayerColor/LayerFilter 後期）。
- artifact：`img_8ce252d02e304e369a76886710b1b7b9`，PNG **3870×2160、12,601,045 bytes**、
  sha256 `5c1ec9b6…f2c4ff7`（`upscale.effective_scale=1.57`；與生成 1 的 sha 不同，seed/尺寸/LoRA 權重皆生效）；
  已下載到 `/home/user/.agent-a/bots/bot/evals/tela-comfyui-image-upscale-3870x2160.png`（job JSON
  `tela-comfyui-image-upscale-job.json`）。技術檢查：PNG 可解碼，非空白（YAVG 62.02／YMIN 17／YMAX 233／SATAVG 16.01）。
- `GET /api/v1/images/history?limit=5` 回 3 筆（1 筆 early failed＋上述 2 筆 completed；job 帶
  `seed`、`images[].asset_id`、`duration_ms`、`upscale.effective_scale`、`postprocess.enabled`）。
- 顯存／GPU：生成後 `nvidia-smi` GPU0（RTX 6000D）**73,635 / 85,651 MiB used**（同時包含常駐 Strata ~38 GB、
  另一 worker 的 `tela.exe serve` 與 ComfyUI 已載入的 Krea2 FP8 22.27 GB＋SeedVR2 3B fp8 3.39 GB＋VAE 0.50 GB；
  起 ComfyUI 前 GPU0 38,023 MiB、有 tela.exe 時 58,450 MiB），未 OOM；生成期間 GPU0 利用率曾見 100%。
- 清理：驗證後已停止本次啟動的 ComfyUI 與隔離後端（8188／18591 無 listener），刪除
  `<tela-root>\temp\comfyui-image\`（含 token／暫存 data root／上傳包）；未停其他 worker 的 `tela.exe`／Strata。

### 6.3 PR #114 复核修复后真机重跑（2026-12-23）

针对 Opus 复核的 P0（随机 seed + SeedVR2）与 P1（默认 LoRA、跨网络持锁、history 卡住、取消）修复后，
在同机同 ComfyUI 0.48.0 重新起服务（背景 SSH 前景、`127.0.0.1:8188`；隔离后端 18591＋新 temp data root），
用更新后的预设/代码重跑两张，验证完再次停止 ComfyUI／隔离后端并删除 temp（含 token／data root／上传包）：

**重跑 1（随机 seed + SeedVR2 放大；P0-1 路径）**
- 请求：`POST /api/v1/images/generate` 只给 `prompt`（preset 默认提示词）＋`upscale: {enabled: true, resolution: 2160}`；
  **不传 seed**（随机）、不传 LoRA/checkpoint/resolution（走 preset 默认）。响应 202，`seed=2899058955`（≤ 2^32−1）、
  `lora=krea2\breast_size_v2_krea2_loraholic.safetensors @1.0`、1088×1920、upscale resolution 2160。
- job：`imggen_267dee3d2f074d4e9816f469cb424ac8`、ComfyUI prompt `fd659c6d-6c51-4412-8e00-a47579416347`；
  `completed`，`duration_ms=67412.6`（约 67.4s）；`upscale.effective_scale=1.125`。
- artifact：`img_cf0f3d0fce1341fb884c1cce3a33faec`，PNG **2160×3810、10,652,057 bytes**，
  sha256 `1acea5b3e9933d139e00ea07eec98859f7c549b10fddcf3fc34b50414e6d3a00`；
  本地副本 `/home/user/.agent-a/bots/bot/evals/tela-comfyui-image-fix-randomseed-upscale-2160x3810.png`
  （job JSON 同目录 `tela-comfyui-image-fix-randomseed-upscale-job.json`）。
- 技术检查：PNG 可解码（sips/ffprobe），非空白（YAVG 67.55／YMIN 13／YMAX 237／SATAVG 13.93）；
  轮询期间 GPU0 峰值 `83,781 / 85,651 MiB`（包含 Strata／其他 worker tela serve／Krea2+SeedVR2）。

**重跑 2（全默认参数）**
- 请求：`POST /api/v1/images/generate` 只给必填 `prompt`（preset 默认提示词）；不传任何其他字段。
  响应 202：`seed=2153506823`（随机，≤ 2^32−1）、`lora=krea2\breast_size_v2_krea2_loraholic.safetensors @1.0`、
  1088×1920、steps 8、cfg 1.0、euler/simple、batch 1、`upscale.enabled=false`、`postprocess.enabled=false`。
- job：`imggen_7c559d472442468da7121c0542cca7ef`、ComfyUI prompt `5df17124-8b13-45f5-a7aa-203032d75fe4`；
  `completed`，`duration_ms=15660.3`（约 15.7s）。
- artifact：`img_0bb3325e0b2d436eaac9dd152fafeb55`，PNG **1088×1920、2,906,100 bytes**，
  sha256 `eef95d3483c034d85c0a9cd150147aa6ea6a3f9d960e2a3e0f99b9eb09076e20`；
  本地副本 `/home/user/.agent-a/bots/bot/evals/tela-comfyui-image-fix-defaults-1088x1920.png`
  （job JSON `tela-comfyui-image-fix-defaults-job.json`）。
- 技术检查：PNG 可解码，非空白（YAVG 66.58／YMIN 15／YMAX 239／SATAVG 14.44）；
  轮询期间 GPU0 峰值 `78,135 / 85,651 MiB`。
- `GET /images/history?limit=10`：2 笔 completed，history item 不含 `workflow_api`（`False`），
  seed/尺寸/状态正确；两次生成后停 ComfyUI（8188 listener 无）、停隔离后端（18591 无）、temp 删除。

## 7. 故障排查

| 症狀 | 原因／處理 |
| --- | --- |
| `GET /images/comfyui/status` 回 `available=false`／`comfyui_unavailable` | ComfyUI 未起或不在 8188；先 `Get-NetTCPConnection -LocalPort 8188`，確認只起一個實例並等 `/system_stats` 有回應（首次啟動 3–4 分鐘） |
| status 可用但 resources 全是空、warnings 有 `object_info failed` | `/object_info` 在大量 custom nodes 下很大（~10 MB、可能 >8s）；調高 `TELA_COMFYUI_STATUS_TIMEOUT`（預設 30s）並確認 ComfyUI 已完成啟動 |
| `POST /images/generate` 回 502 `comfyui_workflow_error` 且 `node_errors` 指到 LoraLoaderModelOnly | LoRA 檔名不在 ComfyUI loras 目錄（預設已改為主機已裝的 `krea2\breast_size_v2_krea2_loraholic.safetensors`；若手動選到不存在的 LoRA，前端 `/object_info` 會自動改成不使用 LoRA；仍可用 status 清單改選，或把 LoRA 放到 `<comfyui-root>\ComfyUI-Shared\models\loras\` 後重啟 ComfyUI） |
| KSampler 在 gpu-host 失敗 `[Errno 22] Invalid argument`（tqdm flush / `app/logger.py`） | ComfyUI 用 `Start-Process -RedirectStandardOutput` 把 stdout 重定向到檔案導致 `LogInterceptor` flush 失敗；改用 console／背景 SSH session 前景啟動（見 §3） |
| job 一直 `running`，最後 `failed` `comfyui_timeout` | 生成超過 `TELA_COMFYUI_POLL_TIMEOUT`（預設 1800s）或 ComfyUI 卡住；看 ComfyUI console／`GET /queue`，必要時調整逾時；Tela 會安全取消自己的 prompt（pending queue delete；只有自家 prompt 是 running[0] 才 interrupt）。若只是沒人輪詢，`GET /images/history` 會順帶推進最多 `TELA_IMAGE_HISTORY_RECONCILE_LIMIT`（預設 3）個未終態 job；也可呼叫 `POST /images/jobs/{id}/cancel` |
| 504 `comfyui_timeout`（送出時） | `/prompt` 單次請求超過 `TELA_COMFYUI_TIMEOUT`（預設 20s）；ComfyUI 忙於載入模型時可調高 |
| 503 `comfyui_egress_blocked` | `TELA_COMFYUI_BASE_URL` 非 loopback；本機請用 `http://127.0.0.1:8188`，或明確設 `TELA_COMFYUI_ALLOW_REMOTE=1` |
| 前端沒有圖片 | 確認 `GET /images/jobs/{id}` 的 `images[].asset_id` 與 `/library/assets/{id}/content` 可讀（Bearer token 需 read scope）；`images: []` 檢查 job `error` |
| 預設 preset 找不到 | `GET /images/presets` 看 id；自訂 preset 放 `TELA_IMAGE_PRESETS_DIR` 或 `<data_root>/config/image-presets`（repo 內建回退） |
| GPU OOM | Krea2 FP8 + SeedVR2 需 ~24 GB+ VRAM；gpu-host GPU0 常駐 Strata（~38 GB）＋其他 worker `tela.exe`，先等重任務結束；SeedVR2 可調低 `upscale.resolution` 或關閉放大 |

## 8. 限制與未做

- 真機頁面未部署到 `<tela-root>\app`（本次只驗後端 API + 真 ComfyUI，前端以本機 build／smoke／Playwright E2E 驗證）。
- 原工作流 LoRA `KREA2-胸部滑块.safetensors` 在 gpu-host 的 loras 目錄不存在；PR #114 复核後預設 preset LoRA
  已改為主機已有的 `krea2\breast_size_v2_krea2_loraholic.safetensors`（前端在清單不含所選 LoRA 時自動改為不使用
  LoRA）；若日後把原 LoRA 放到 shared loras，可改選原名或改 preset `defaults.lora_name`。
- UI 工作流的 `Note` 節點（提示詞說明）未帶入 API workflow（僅作說明）；`Image Comparer (rgthree)`、
  `Fast Groups Bypasser (rgthree)`、`PreviewImage` 是 UI 輔助節點，不在 API workflow。
- 目前一次只提交單一 workflow；SeedVR2 目標解析度語意沿用原節點 `resolution`；`scale` 換算成
  `round(max(width,height)*scale)`，若同時給 `scale` 與 `resolution` 以 `scale` 為準。
- 有 `POST /images/jobs/{id}/cancel`（安全只操作自己的 prompt；見 §4.1.1）；沒有把 image job 掛到 episode／series。
- 真機真機重跑未測 batch>1 與空 negative（ConditioningZeroOut）路徑（單元測試已覆蓋 ConditioningZeroOut 分支）；未部署真機頁面。
