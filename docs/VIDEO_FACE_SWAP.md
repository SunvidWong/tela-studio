# 影片換臉 / 換人（本地 ComfyUI H3 FaceRefine）

Tela Studio 的「影片換臉 / 換人」頁把主機已安裝的 **ComfyUI-H3-FaceRefine** 接進 Tela：
自動分鏡（PySceneDetect）→ 逐鏡 H3 FaceRefine（人臉追蹤裁切 → H3 img2img 重繪 → 羽化回貼）
→ 保留原聲拼接 → QA（幾何／原聲／臉框內外差異／對比幀）。目前實作兩種模式：

- **修臉 `refine`**：保留本人身份修清臉部；`reference_image` 可留空（用同一鏡追蹤到的本人臉 crop 當參考）。
- **換臉 `swap`**：基於 ComfyUI-H3-FaceRefine 的裁臉 img2img 重繪（小臉修復取向，無身份 embedding 注入）；
  必須提供參考臉圖。真換人請用下面的 `character_swap`。
- **官方角色替換 `character_swap`**：跑官方 MiniMax H3 character-swap v1.1 native workflow
  （`MiniMaxH3AddGuide` guide-latent＋`MiniMaxH3ReferenceToVideo` 參考圖＋turbo LoRA 1.0＋
  `character_swap` LoRA 1.0＋官方 `body_swap` prompt 模板），整段片一次渲染、17n+5 幀對齊、
  guide 尾幀補齊、輸出 trim 回源片幀數、QA 加 ArcFace 身份／contrast／輸出 vs 源臉 SSIM 門禁（fail-closed；
  另有幀數／像素上限，超限 422）。必須提供 `reference_image`
  與目標外觀描述 `details`（或 `auto_details=true`／自訂 `prompt`）。詳見 §13。
- **換人 `replace`**：介面與 `POST /face-swap/jobs` 已預留，**本版回 501 `mode_not_implemented`**；計畫接
  Director `rv2v` 或 SwapStudio（設計參考內部原型報告 §4，不隨 repo 發布）。

> 設計與原型依據：內部原型報告與 `proto/`（不隨 repo 發布）
> （`auto_shot_faceswap.py` CPU 骨架、`facerefine_workflow_api.json`、`run_facerefine_api.py`、`compare_and_qa.py`）。
> proto 實測（Windows 主機，105 幀 2 鏡）：H3 FaceRefine 512² 8 步 denoise 0.40 單條 ~163s、成片 1376×768 帶原聲、
> 臉框內平均差 11.0／13.7、框外 1.7（僅重編碼差）。本模組把那條已驗證工作流改成 Tela 的逐鏡串行流水線。

## 1. 模組與檔案

| 檔案 | 作用 |
| --- | --- |
| `backend/app/face_api/__init__.py` | `include_face_router(app)` 與公開匯出 |
| `backend/app/face_api/router.py` | `/api/v1/face-swap/*` 路由（`read`／`produce`／`admin` scope） |
| `backend/app/face_api/schemas.py` | `FaceSwapJobRequest`（`extra="forbid"`、參數範圍／cuts 正規化／canvas 32 倍數） |
| `backend/app/face_api/service.py` | 建 job、查 job、取消、歷史、狀態、參數預設、`FaceSwapRuntime`（單工 daemon 佇列） |
| `backend/app/face_api/pipeline.py` | 背景流水線：analyze → render（逐鏡）→ compose → qa → finalize；錯誤映射、取消、DB 短事務 |
| `backend/app/face_api/workflow.py` | 每鏡 API-format 工作流 builder、`H3FaceTrackCrop` report 解析、模型預設 |
| `backend/app/face_api/character_swap.py` | 官方 H3 character-swap v1.1 API workflow builder、`body_swap` prompt 模板（`{details}`／`{action}`）、17n+5 幀對齊、LoRA／模型預設 |
| `backend/app/face_api/comfyui.py` | 沿用 `image_api.comfyui` 的 client/config/錯誤；加 `/upload/image`、VHS 輸出解析、report 解析、狀態 payload |
| `backend/app/face_api/cuts.py` | 切點→鏡頭區間；PySceneDetect（in-process 或 `TELA_FACE_SWAP_PYTHON` 子行程），失敗退化為單鏡 |
| `backend/app/face_api/media.py` | ffprobe/ffmpeg：探測、補靜音軌、mp4 中轉拼接＋原聲 remux（保留全長音軌）、抽對比幀、PSNR、可選臉部 QA helper、可選 clip_vision 身份打分 |
| `backend/app/face_api/runner.py` | 可注入的 subprocess runner（測試用 fake，不跑真 ffmpeg） |
| `backend/app/face_api/worker/qa_video.py` | 用 cv2+numpy+ultralytics 的臉部 QA 腳本（輸出 JSON：輸出臉數／框內外差值／全域差值） |
| `backend/app/face_api/worker/identity_score.py` | 可選 clip_vision 身份打分腳本（輸出成片臉框／參考臉的 embedding cosine；缺環境／權重時印 clear skip JSON） |
| `backend/app/face_api/worker/qa_identity.py` | `character_swap` QA 身份門禁 helper（ArcFace w600k_r50＋YuNet，分臉大小層級、contrast、輸出 vs 源臉 SSIM；權重不隨 repo，環境變數指定路徑；缺失 clear skip JSON → pipeline fail-closed） |
| `backend/app/face_api/migrations.py` | `face_swap_job` 表與索引（idempotent，含 ALTER 補欄） |
| `backend/app/main.py` | 掛載 `include_face_router(app)` |
| `frontend/src/pages/FaceSwapPage.tsx`、`frontend/src/pages/live/LiveFaceSwapPage.tsx` | 前端頁（導覽「生成與審核」→「影片換臉 / 換人」，`#/face-swap`，第 17 頁） |
| `frontend/src/lib/backendTypes.ts`、`frontend/src/lib/api.ts` | `FaceSwap*` 型別；`HttpTelaApi`／`MockTelaApi` 方法 |
| `frontend/e2e/mock-api.ts`、`frontend/e2e/fixture-routes.json`、`frontend/e2e/face-swap.spec.ts` | E2E fixtures（+5 routes）與 5 條 Playwright 測試 |
| `backend/tests/test_face_swap_units.py`、`backend/tests/test_face_swap_api.py` | 12＋21 條後端測試（mock ComfyUI／fake media／fake runtime；含真 ffmpeg 24fps／音軌回歸測試） |

## 2. 流水線（`pipeline.py`）

```
POST /face-swap/jobs → 短事務插入 face_swap_job(status=queued) → 單工背景佇列 enqueue
  analyzing : 取 source video／reference image 檔案（library_asset → data_root 內）
              ffprobe（寬高／fps／幀數／有無音軌）；無音軌先補靜音 AAC（VHS 需要）
              手動 cuts 或 PySceneDetect 自動切點 → shots[]（失敗退化 1 鏡並記 warning）
  rendering : 參考臉圖經 ComfyUI POST /upload/image 上傳到 input/tela_faceswap/<job>/
              逐鏡（嚴格串行，一次只有一個 ComfyUI prompt）：
                建 API workflow（skip_first_frames／frame_load_cap 切出該鏡）
                POST /prompt → 輪詢 GET /history/{prompt_id}（可取消）→ GET /view 下載該鏡 mp4
                解析 PreviewAny 的 H3FaceTrackCrop report（臉數／追蹤到幀數／丟幀）
  composing : 逐鏡 mp4 經 concat demuxer 拼成 mp4 中轉（保留 1/12288 時間基）
              → 與原片 remux 保留原聲全長（原音軌 aac/mp3 直接 copy，其餘轉 AAC 192k；
              不傳 -shortest、不截短尾部；無音軌來源輸出無音軌）
  qa        : ffprobe 幾何／原聲比對（含音軌時長差）；抽 3 幀（0／中／末）做原片、成片、並排 PNG 存成 library_asset；
              可選臉部 QA helper（框內變化／框外偏差／輸出臉數）；可選 clip_vision 身份打分（不阻塞）；
              ffmpeg psnr 全域後備；
              寫 qa_json（status=ok|partial、verdict=pass|warn；character_swap 另有 fail|incomplete、checks、metrics、warnings）
     finalize  : 成片存 <data_root>/library/videos/face_swap/<vid>.mp4 + library_asset(kind=video,
              source=face_swap, synthetic_face=true, metadata 含 params/cuts/shots/QA（qa_verdict/qa_status/qa_gate）/consent_confirmed)
              → status=completed；成功後清理 <data_root>/temp/face-swap/<job_id>
  cleanup   : 取消／失敗／finalize 前被取消時會刪除本次已寫入的 library_asset（成片＋對比幀）與檔案，
              並清理 temp workdir（TELA_FACE_SWAP_KEEP_WORKDIR=1 可保留排查）
  startup   : app lifespan 啟動時 recover_interrupted_jobs：上次 process 留下的非終態 job 一律標
              failed / error.code=interrupted_by_restart（可重提），刪除其部分 library_asset 與 temp workdir
```

### 2.1 每鏡 ComfyUI 工作流（`workflow.py`）

與 proto 已驗證的 `facerefine_workflow_api.json` 相同主鏈，加上每鏡裁切與 report 節點：

```
1  VHS_LoadVideoPath(video=<源片絕對路徑>, skip_first_frames=鏡頭起始幀, frame_load_cap=鏡長)
2  H3FaceTrackCrop(detector, confidence, crop_factor, canvas_w/h=canvas, canvas_mode,
                    smooth_window=21, size_smooth_window=51, select, select_index,
                    identity_track, identity_model, cut_detection="none")
3  LoadImage(參考臉圖) 或 ImageFromBatch(node2.crops, batch_index=鏡中點, length=1)   # 修臉無參考=本人臉 crop
4  MiniMaxH3ReferenceToVideo(ref_image_0=node3, width/height/length ← node2 輸出, prompt)
5/7 VAELoader（video/audio VAE） 6 CLIPLoader(qwen3vl…, type=minimax) 8 UNETLoader(ref2va pruned int8)
9  LoraLoaderModelOnly(turbo 8-step，可關)
10 H3InjectVideoLatent(node2.crops → img2img) → 11 BasicGuider + 12 BasicScheduler(steps, denoise)
   + 13 KSamplerSelect(euler) + 14 RandomNoise(seed + 鏡 index) → 15 SamplerCustomAdvanced
16 VAEDecode → 17 H3FaceStitch(face_only, mask_dilation=24, feather=24, colour_match=1.0,
                                 blend=1.0, undetected_frames=fade_out)
18 VHS_VideoCombine(h264-mp4, audio ← node1, frame_rate=源 fps, filename_prefix=Tela/faceswap/<job>/<shot>)
20 PreviewAny(node2.report)   # 從 /history outputs["20"].text 解析臉數／追蹤／丟幀
```

- 每鏡 seed = `seed + shot_index`（避免同 seed 不同鏡互相關聯；記在 shot.params）。
- 輸出 `shots[]` 每鏡記錄：`name`、`start_frame`／`end_frame`／`frame_count`、`status`、`face_count`（report 的
  `faces: max N`）、`faces_found_frames`／`lost_frames`、`redrawn`（found>0）、`duration_ms`、
  `comfy_prompt_id`、`ref_source`（`self`／`uploaded`）、`params`、`report`。
- `lost_frames` 不再恆 `null`：report 有 `lost: N` 句用該值，無丟幀句時用 `frames - face`（全追到＝`0`）。
- 缺少 `PreviewAny` 時 workflow 仍可跑（狀態頁會把 `preview_any` 計入必要節點；真的缺就無法回報臉數）。

## 3. API（前綴 `/api/v1`）

| Method | Path | Scope | 說明 |
| --- | --- | --- | --- |
| GET | `/face-swap/status` | read\|admin | ComfyUI 可用性＋節點／模型檢查＋模式可用性＋本地前置；ComfyUI 不可達仍回 200 `available=false`＋`error{code,message,details}`；非 loopback `base_url` 會加 `comfyui_remote_source_path` warning |
| POST | `/face-swap/jobs` | produce\|admin（可帶 `Idempotency-Key`） | 驗證 → 建 `face_swap_job(queued)`（202）→ 背景單工佇列處理；同 key 同 body 回同一 job（不重複入隊），同 key 不同 body 409 `idempotency_conflict`；`replace` 回 **501 `mode_not_implemented`**；源視頻 404/422；換臉缺參考圖 422；`identity_track=true` 回 422（`identity_model` 只接受 `clip_vision`，其他值 422） |
| GET | `/face-swap/jobs/{job_id}` | read\|admin | job 狀態、`progress{stage,percent,shot_index,shot_total,current_shot,current_shot_range,message}`、`shots[]`、`output`、`comparisons[]`、`qa`、`error` |
| POST | `/face-swap/jobs/{job_id}/cancel` | produce\|admin | 取消未終態 job：只取消**自己的** ComfyUI prompt（pending→`POST /queue {"delete":[id]}`；只有自己的 prompt 是 `queue_running[0]` 才 `POST /interrupt`）；DB 立即標 `cancelled`、`cancel_requested=1`，worker 在下一個檢查點（輪詢間隔／鏡頭邊界）停止；若取消落在 submit 回傳與記錄 prompt_id 之間，worker 在 `except JobCancelled` 仍會取消該 prompt；取消/失敗後清 workdir 與未完成的 library_asset；已完成／失敗回 409 `job_not_cancellable`；重複取消回 200 |
| GET | `/face-swap/history?limit=20&status=` | read\|admin | 最近 job（新到舊；limit 1–100；status 需在 `JOB_STATUSES` 內，否則 422） |

### 3.1 `POST /face-swap/jobs` 參數（`FaceSwapJobRequest`，`extra=forbid`）

| 欄位 | 型別／範圍 | 預設 | 說明 |
| --- | --- | --- | --- |
| `source_video`（別名 `source_artifact_id`／`video`） | string | 必填 | 源視頻的 `library_asset.id`（先用 `POST /library/uploads` 上傳，或既有視頻資產；必須 `kind=video`） |
| `mode` | `refine`／`swap`／`character_swap`／`replace` | `refine` | `character_swap`＝官方 H3 character-swap v1.1（見 §13）；`replace` 仍 → 501 |
| `reference_image`（別名 `reference_artifact_id`） | string\|null | null | 換臉必填（`kind=image`）；修臉可空＝本人臉 crop |
| `auto_shot_split` | bool | true | 自動分鏡（手動 `cuts` 有值時以手動為準） |
| `cuts` | int[] ≤500 | null | 手動切點幀號（>0；排序去重；超出幀數 → job failed `invalid_cuts`） |
| `cut_threshold` | 1–100 | 27.0 | PySceneDetect ContentDetector 閾值 |
| `denoise` | 0.05–0.95 | refine 0.18／swap 0.32 | **swap 預設已由 0.40 下調至 0.32**（建議 0.30–0.36，大臉／近景過高會有網格偽影）；舊請求不傳 `denoise` 走新預設，仍可用 `denoise`／`shot_options[].denoise` 明確覆寫（0.40 仍接受，只是不再預設）；修臉維持 0.15–0.20 |
| `steps` | 1–50 | refine／swap 8；character_swap **6** | refine／swap 對應 turbo 8-step LoRA；character_swap 6 步＋turbo LoRA 開啟用官方 Pika Turbo sigmas（其他步數或 `turbo_lora` 關閉走 BasicScheduler simple） |
| `seed` | 0–2³²−1 | 42 | 每鏡實際 seed = `seed + shot_index` |
| `canvas` | 128–1344 且 32 倍數 | 512 | 512 省顯存（實測 163s／105 幀），768 顯存 ×2.25 |
| `canvas_mode` | `manual`／`auto_no_downscale`／`auto_capped_768` | `manual` | 對應 H3FaceTrackCrop |
| `crop_factor` | 1.2–8.0 | 2.5 | 裁切邊長＝臉高倍數（2.0–3.0 實用） |
| `feather`／`mask_dilation` | 0–256 | 24／24 | 回貼羽化／遮罩擴張（源像素） |
| `colour_match`／`blend` | 0–2／0–1 | 1.0／1.0 | 回貼色彩匹配／混合 |
| `confidence` | 0.05–0.95 | 0.35 | 人臉偵測分數下限 |
| `smooth_window`／`size_smooth_window` | 1–201 | 21／51 | 追蹤平滑視窗 |
| `face_select` | `largest_face`…`detector_score`（8 種） | `largest_face` | 多臉選擇規則；`face_select_index` 0–15 取第 N 張 |
| `identity_track`／`identity_model` | `false`／`clip_vision`（只接受此值） | false／`clip_vision` | workflow 追蹤仍未接 `identity_reference`／`CLIPVisionLoader`：`identity_track=true` 或 `identity_model` 非 `clip_vision`（如 `insightface` 非商用）→ **422**；`identity_model=clip_vision` 現用於 QA 身份打分（見 §7，缺環境／權重時 clear skip） |
| `detector` | string | `face_yolov8m.pt` | H3FaceTrackCrop 的 detector |
| `prompt` | string ≤8000 | null | 留空用內建 H3 FaceRefine 提示詞 |
| `details`（別名 `target_description`） | string ≤2000 | null | **character_swap 目標外觀描述**（頭到腳、以性別／主體類型開頭的逗號列）；填入官方 `body_swap` 模板 `{details}`；`character_swap` 未提供 `details`／`prompt`／`auto_details=true` → 422 `invalid_input` fields `details` |
| `action` | string ≤4000 | null | character_swap `{action}` 動作／時間線描述；留空時按 `cuts`／`shots` 自動生成（2 鏡會寫 `Shot 1 (frames 0-64); Shot 2 (frames 64-105)`） |
| `auto_details` | bool | false | character_swap：用官方 `TextGenerateV2`（`prompt_clip_name`）由參考圖自動寫 `{details}`；需 `TextGenerateV2`＋prompt CLIP |
| `width`／`height` | 64–4096、32 倍數 | null（用源片尺寸 snap 到 32） | character_swap 輸出解析度；預設保留源片尺寸（例如 1376×768）；effective `width*height` 受 `TELA_FACE_SWAP_CS_MAX_PIXELS`（預設 1920×1088）限制，超限 422 `resolution_too_large_for_character_swap` |
| `guide_frame_idx` | 0–9999 | 0 | `MiniMaxH3AddGuide` guide-latent 起始幀；`character_swap` 需 `guide_frame_idx + 5 ≤ 對齊幀數`，否則 422 `invalid_input` reason `guide_frame_idx_out_of_range` |
| `prompt_clip_name` | string | `qwen3.5_9b_w4a8_gptq.safetensors` | character_swap `auto_details` 的 TextGenerateV2 CLIP |
| `turbo_lora`／`turbo_lora_strength` | string／0–2 | `pika_h3_flex_ref2va_v1_bf16.safetensors`／1.0 | character_swap 速度 LoRA（`""`／`off`／`none` 可關）；順序在 swap LoRA 之前 |
| `swap_lora`／`swap_lora_strength` | string／0–2 | `H3\minimax_h3_character_swap_v1.1_ref2va_fro.safetensors`／1.0 | character_swap 核心 LoRA（官方 v1.1 卡 strength 1.0）；`character_swap` 模式不可關（`off` 回 422） |
| `unet`／`lora`／`clip_name`／`video_vae`／`audio_vae` | string | proto 已驗證模型（character_swap 的 `clip_name` 預設 `qwen3vl_32b_minimax_h3_int8_convrot.safetensors`） | `lora` 傳 `""`／`off`／`none` 可關 FaceRefine turbo LoRA |
| `shot_options[]` | `{shot, denoise?, face_select?, face_select_index?}` ≤200 | [] | 逐鏡覆寫 |
| `consent_confirmed` | bool | false | 素材授權確認（寫入 job／library_asset metadata；UI 必須勾選才可提交） |

### 3.2 Job 回應（節錄）

```json
{
  "id": "fswap_…",
  "kind": "face_swap",
  "status": "rendering",
  "mode": "swap",
  "source_asset_id": "asset_…",
  "reference_source": "uploaded",
  "cuts": [64],
  "cuts_method": "pyscenedetect",
  "params": { "mode": "swap", "denoise": 0.32, "steps": 8, "seed": 42, "canvas": 512, "…": "…" },
  "video": { "width": 1376, "height": 768, "fps": 24, "frame_count": 105, "has_audio": true },
  "progress": { "stage": "rendering", "percent": 46, "shot_index": 1, "shot_total": 2,
                "current_shot": "shot_01", "current_shot_range": "0-64", "message": "…" },
  "shots": [
    { "index": 0, "name": "shot_01", "start_frame": 0, "end_frame": 64, "frame_count": 64,
      "status": "completed", "face_count": 1, "faces_found_frames": 64, "lost_frames": 0,
      "redrawn": true, "duration_ms": 163000, "ref_source": "uploaded",
      "params": { "denoise": 0.32, "steps": 8, "seed": 42, "canvas": 512, "face_select": "largest_face",
                  "face_select_index": 0, "ref_source": "uploaded" },
      "comfy_prompt_id": "…", "report": "subject: …\nfaces: max 1 in one frame\n…" }
  ],
  "output": {
    "asset_id": "vid_…", "content_url": "/api/v1/library/assets/vid_…/content",
    "filename": "face_swap_fswap_…_swap.mp4", "content_type": "video/mp4",
    "size_bytes": 1330000, "sha256": "…", "width": 1376, "height": 768, "fps": 24,
    "frame_count": 105, "has_audio": true
  },
  "comparisons": [
    { "frame": 0, "t": 0.0,
      "source_asset_id": "cmp_…", "source_content_url": "/api/v1/library/assets/cmp_…/content",
      "output_asset_id": "cmp_…", "output_content_url": "/api/v1/library/assets/cmp_…/content",
      "pair_asset_id": "cmp_…", "pair_content_url": "/api/v1/library/assets/cmp_…/content" }
  ],
  "qa": {
    "status": "ok", "verdict": "pass", "identity_score": 0.78,
    "checks": { "resolution_match": true, "fps_match": true, "frame_count_match": true,
                "frame_count_delta": 0, "audio_preserved": true, "audio_duration_ok": true,
                "audio_duration_delta_ms": 0.0, "inside_changed": true,
                "outside_diff_ok": true, "faces_detected_in_output": true },
    "metrics": { "face": { "abs_diff_inside_facebox": 12.5, "abs_diff_outside_facebox": 1.2 },
                 "psnr_samples": [{ "frame": 0, "t": 0.0, "psnr": 41.2 }],
                 "identity_similarity": { "available": true, "identity_model": "clip_vision",
                                          "identity_score": 0.78, "method": "clip_vision_cosine",
                                          "samples": 3, "frames": [ { "frame": 0, "score": 0.78 } ] } },
    "face_check": { "available": true, "reason": null },
    "warnings": []
  },
  "error": null
}
```

- `status`：`queued` → `analyzing` → `rendering` → `composing` → `qa` → `completed`（或 `failed`／`cancelled`）。
- 成片與對比幀都落 `library_asset`（成片 `kind=video, source=face_swap, synthetic_face=true`；
  對比幀 `kind=image, source=face_swap_compare`），可直接用 `/library/assets/{asset_id}/content` 取得
  （前端用 `fetchLibraryAssetBlob` + Bearer → blob URL，token 不進 URL）。

### 3.3 `GET /face-swap/status` 形狀

- `available`／`ok`／`base_url`／`server`／`system`／`error`／`warnings`
- `resources.nodes`：FaceRefine 19 個必要節點（`VHS_LoadVideoPath`、`VHS_VideoCombine`、`H3FaceTrackCrop`、`H3FaceStitch`、
  `H3InjectVideoLatent`、`MiniMaxH3ReferenceToVideo`、`LoadImage`、`ImageFromBatch`、`VAELoader`、`CLIPLoader`、
  `UNETLoader`、`LoraLoaderModelOnly`、`BasicGuider`、`BasicScheduler`、`KSamplerSelect`、`RandomNoise`、
  `SamplerCustomAdvanced`、`VAEDecode`、`PreviewAny`），另加 character-swap 節點（`VHS_LoadVideoFFmpeg`、
  `MiniMaxH3AddGuide`、`MiniMaxH3SigmaShift`、`ModelAttentionBackend`、`CFGGuider`、`ManualSigmas`、
  `LTXVSeparateAVLatent`、`VAEDecodeAudio`、`EmptyMiniMaxH3LatentAV`、`ImageFromBatch`、`RepeatImageBatch`、
  `ImageBatch`（guide 尾幀 padding））；`character_swap` 用既有 `VHS_LoadVideoFFmpeg`（源片先經 `/upload/image`
  傳入 ComfyUI input 目錄，節點只收 input 相對路徑，不要求額外安裝 `VHS_LoadVideoFFmpegPath`），所以節點需求不變。
  `optional_nodes` 另列 `H3PerFrameDenoise`、
  `MiniMaxH3Director`、`SwapStudioAnalyzePeople`、`SwapStudioCompositePerson`、`TextGenerateV2`、`StringConcatenate`。
- `resources.models`：`unets`／`loras`／`clips`／`vaes`／`detectors` 清單；`defaults`／`missing_defaults`
  （FaceRefine 6 項預設模型）；`character_swap_defaults`／`missing_character_swap_defaults`（`unet`／`turbo_lora`／
  `swap_lora`／`clip`／`prompt_clip`／`video_vae`／`audio_vae`，其中 `prompt_clip` 只供 `auto_details`）。
- `modes.refine`／`swap`／`character_swap`：節點／模型齊全才 `available=true`，否則 `reasons` 列缺什麼；`modes.replace` 固定
  `available=false, reserved=true, reason=…501…`。
- `prerequisites`：`ffmpeg`／`ffprobe`／`helper_python`（`TELA_FACE_SWAP_PYTHON`）／`face_qa_script`／`identity_score_script`／
  `qa_identity_script`／`identity_models`（ArcFace／YuNet 路徑 env 是否已設定）。
- `defaults`：`denoise{refine,swap}`、`steps`、`canvas`、`crop_factor`、`feather`、`mask_dilation`、`models`、
  `character_swap`（denoise 1.0／steps 6／seed 42／sampler euler／sigmas_6／LoRA strength 1.0／models）。

### 3.4 錯誤碼

| HTTP／job error.code | 情境 |
| --- | --- |
| 422 `invalid_input` | Pydantic 驗證失敗（canvas／width／height 非 32 倍數、cuts≤0、denoise 越界、`identity_track=true`、`identity_model=insightface` 等）、`source_video` 非 video、`reference_image` 非 image、換臉缺參考圖、`character_swap` 缺 `details`／`prompt`／`auto_details`、`character_swap` 關閉 `swap_lora`、`guide_frame_idx_out_of_range` |
| 422 `clip_too_long_for_character_swap` | `character_swap` 源片對齊後 17n+5 幀數 > `TELA_FACE_SWAP_CS_MAX_FRAMES`（預設 124，約 5.17s@24fps）；details 記 `source_frames`／`aligned_frames`／`max_frames`／`env` |
| 422 `resolution_too_large_for_character_swap` | `character_swap` 有效輸出 `width*height` > `TELA_FACE_SWAP_CS_MAX_PIXELS`（預設 1920×1088 = 2,088,960）；details 記 `width`／`height`／`pixels`／`max_pixels`／`env` |
| 404 `source_not_found`／`source_content_missing`／`reference_not_found`／`reference_content_missing` | asset 不存在／檔案不在 `data_root` |
| 501 `mode_not_implemented` | `mode=replace`（預留；details.available_modes 列 `refine`／`swap`／`character_swap`） |
| 409 `job_not_cancellable` | 取消已完成／已失敗 job |
| job `invalid_cuts` | 手動切點 ≥ 源片幀數 |
| job `invalid_video` | ffprobe 讀不到幀數／無鏡頭 |
| job `comfyui_unavailable` | ComfyUI 連不上（503 類；job failed） |
| job `comfyui_workflow_error` | `/prompt` 驗證失敗（details 含 `node_errors`）或 `execution_error`（精簡 errors／traceback_tail） |
| job `comfyui_out_of_memory` | ComfyUI 執行訊息含 out of memory（提示改 512 畫布／釋放顯存） |
| job `comfyui_timeout` | 單鏡輪詢超過逾時（預設 1800s，可設 `TELA_FACE_SWAP_POLL_TIMEOUT`／`TELA_COMFYUI_POLL_TIMEOUT`）；會盡力取消自己的 prompt |
| job `comfyui_no_output` | prompt 完成但 outputs 沒有影片檔（VHS_VideoCombine 的 `gifs`） |
| job `media_error` | ffmpeg／ffprobe 失敗（探測、補音軌、拼接、抽幀） |
| job `cancelled` | `POST .../cancel`（details 記 method／prompt_id／cancelled_by） |
| job `interrupted_by_restart` | 後端重啟時該 job 尚未終態；啟動 recovery 標 failed（details 記 previous_status／recoverable），部分資產與 workdir 已清，可直接重提 |
| job `face_swap_failed` | 未預期例外（防禦性 boundary，記 exception_type） |

## 4. ComfyUI 節點與模型（Windows 主機）

### 4.1 已安裝節點包（`<comfyui-root>\custom_nodes\`）

- **ComfyUI-H3-FaceRefine 1.1.2（MIT）**：`H3FaceTrackCrop`、`H3FaceStitch`、`H3InjectVideoLatent`、
  `H3PerFrameDenoise`（本版未接）、`H3FaceMaskSAM`（未接）、`H3FaceTransformInfo`。含 PySceneDetect 自動切點／逐鏡鎖臉。
- **ComfyUI-VideoHelperSuite**：`VHS_LoadVideoPath`、`VHS_VideoCombine`。
- ComfyUI 內建／核心：`LoadImage`、`ImageFromBatch`、`VAELoader`、`CLIPLoader`、`UNETLoader`、`LoraLoaderModelOnly`、
  `BasicGuider`、`BasicScheduler`、`KSamplerSelect`、`RandomNoise`、`SamplerCustomAdvanced`、`VAEDecode`、`PreviewAny`、
  H3 核心節點（`MiniMaxH3ReferenceToVideo`）。
- 參考（本版未用）：`ComfyUI_MiniMaxH3_Director`（Apache-2.0，v2v／rv2v 換人）、`ComfyUI-SwapStudio`（**無 LICENSE**，
  人物分析＋遮罩回貼）、`ComfyUI-FeiHou-Easy-H3`（GPL-3.0）、`ComfyUI-H3-Latent-Guide-SGUN`（**無 LICENSE**）。

### 4.2 模型位置（已在位，無需下載）

| 用途 | 檔案 | 位置（預設值） |
| --- | --- | --- |
| H3 ref2va UNET | `H3\minimax_h3_ref2va_pruned_int8_convrot.safetensors` | `<comfyui-shared>\models\diffusion_models\` |
| H3 turbo 8-step LoRA | `H3\minimax_h3_ref2v_turbo_8step_v1.1_768p_comfyui_bf16.safetensors` | `…\Shared\models\loras\` |
| character_swap v1.1 LoRA（`mode=character_swap`） | `H3\minimax_h3_character_swap_v1.1_ref2va_fro.safetensors` | `…\Shared\models\loras\H3\`（官方 strength 1.0） |
| Pika Turbo LoRA（`mode=character_swap`） | `pika_h3_flex_ref2va_v1_bf16.safetensors` | `…\Shared\models\loras\`（官方 strength 1.0，6 步 sigmas） |
| H3 文編（Qwen3-VL 32B） | `qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors` | `…\Shared\models\text_encoders\` |
| H3 文編 int8（character_swap 預設） | `qwen3vl_32b_minimax_h3_int8_convrot.safetensors` | `…\Shared\models\text_encoders\` |
| Prompt enhancer CLIP（`auto_details` 用） | `qwen3.5_9b_w4a8_gptq.safetensors` | `…\Shared\models\text_encoders\` |
| H3 video VAE | `minimax_h3_video_vae_fp16.safetensors` | `…\Shared\models\vae\` |
| H3 audio VAE | `minimax_h3_audio_vae_fp32.safetensors` | `…\Shared\models\vae\` |
| 人臉偵測 | `face_yolov8m.pt` | `…\ComfyUI\models\ultralytics\bbox\` |
| （可選）Fallback 人體偵測 | `person_yolov8m-seg.pt` | `…\models\ultralytics\segm\`（**目前缺**，本版 `fallback_detector=none` 不需要） |
| （可選）clip_vision 認人 | `dino_v3_vit_h.safetensors` | `…\ComfyUI\models\clip_vision\`（workflow 追蹤未用；QA 身份打分可用，需設 `TELA_FACE_SWAP_CLIP_VISION_PATH` 與 `TELA_FACE_SWAP_COMFYUI_ROOT`） |
| （`character_swap` QA，需自備） | `w600k_r50.onnx`（ArcFace）＋`face_detection_yunet_2023mar.onnx`（YuNet） | 不隨 repo 發布；用 `TELA_FACE_SWAP_IDENTITY_ARCFACE_PATH`／`TELA_FACE_SWAP_IDENTITY_YUNET_PATH` 或 `TELA_FACE_SWAP_QA_MODEL_DIR` 指定；缺失 → QA fail-closed（verdict 不會 pass） |

- 缺口（不阻塞主鏈，**未下載**）：`person_yolov8m-seg.pt`（~50 MB）、InsightFace `buffalo_l`（非商用＋主機只有 CPU EP，
  **建議不下載**）、`MiniMaxH3NativeAudioLock` 節點（口型鎖，可選）。詳細清單見 REPORT.md §2.2。

### 4.3 啟動 ComfyUI（Windows 主機）與目前狀態

- 安裝：`<comfyui-root>\`，Python：`…\ComfyUI\.venv\Scripts\python.exe`（3.13，
  已含 `scenedetect 0.7.1`、`ultralytics 8.4.184`、`cv2 5.0.0`）。
- 確認 8188 沒有別的進程（**不要起第二個實例**）：
  ```powershell
  Get-NetTCPConnection -LocalPort 8188 -State Listen -ErrorAction SilentlyContinue
  nvidia-smi --query-gpu=name,memory.used,memory.total,utilization.gpu --format=csv,noheader
  ```
- 背景 SSH **前景**啟動（stdout 是 pipe 正常；不要用 `Start-Process -RedirectStandardOutput`，這版 ComfyUI 的
  `LogInterceptor` 會 flush 失敗；也不要 `Win32_Process Create` 脫離後無法追 log，除非你清楚在跑什麼）：
  ```powershell
  . '<tela-root>\scripts\windows\env.ps1' -Quiet
  Set-Location '<comfyui-root>'
  & '.\.venv\Scripts\python.exe' main.py --listen 127.0.0.1 --port 8188
  ```
- 首次啟動約 3–4 分鐘；`GET http://127.0.0.1:8188/system_stats` 有回應且 `/object_info` 可讀才算 ready。
- 停止：在該 console Ctrl+C／關閉 SSH session；或只殺自己的 `main.py` 進程樹（不要殺 `tela.exe`／Strata／其他 worker）。
- **2026-12-23 本次檢查**：`8188` **未監聽**、無 ComfyUI 進程；GPU0（RTX 6000D）**48,691 / 85,651 MiB、util 100%**
  （Magi 重渲／並發 benchmark 在用，另有數個 python 進程），GPU1 GTX 1660 Ti 3,637/6,144 MiB。
  因此**本次沒有啟動 ComfyUI、沒有真機跑換臉**（見 §10）。節點／模型／Python 套件已以 SSH 唯讀確認在位。

### 4.4 建議的 Windows 主機 env（Tela 後端）

```powershell
. '<tela-root>\scripts\windows\env.ps1' -Quiet
$env:TELA_FACE_SWAP_PYTHON = '<comfyui-root>\.venv\Scripts\python.exe'
$env:TELA_FACE_SWAP_DETECTOR_PATH = '<comfyui-root>\models\ultralytics\bbox\face_yolov8m.pt'
$env:TELA_COMFYUI_BASE_URL = 'http://127.0.0.1:8188'
# 可選：TELA_FACE_SWAP_POLL_TIMEOUT=1800、TELA_FACE_SWAP_POLL_INTERVAL=2、TELA_FACE_SWAP_CLIENT_ID?（沿用 TELA_COMFYUI_CLIENT_ID）
```

> refine／swap 後端需與 ComfyUI **同機共享檔案系統**：`VHS_LoadVideoPath` 直接吃源視頻的絕對路徑（`<data_root>/library/uploads/...`）。
> `character_swap` 則把參考臉圖及源視頻都經 `/upload/image` 傳進 ComfyUI input 目錄（`tela_faceswap/<job>/ref.png`／
> `source.mp4`），節點只收 input 相對路徑，支援跨機部署（`TELA_COMFYUI_ALLOW_REMOTE=1`）；仍需 Tela 與 ComfyUI
> 可互通 HTTP，且 ComfyUI `--max-upload-size`（預設 100 MB）要容得下來源影片。
> Tela 的 `TELA_COMFYUI_*`（base URL／timeout／poll timeout／loopback 限制）沿用 `image_api` 的設定。

### 4.5 環境變數

| 變數 | 預設 | 說明 |
| --- | --- | --- |
| `TELA_COMFYUI_BASE_URL`（別名 `TELA_COMFYUI_URL`） | `http://127.0.0.1:8188` | 同 `image_api`；非 loopback 需 `TELA_COMFYUI_ALLOW_REMOTE=1` |
| `TELA_COMFYUI_TIMEOUT`／`STATUS_TIMEOUT`／`DOWNLOAD_TIMEOUT`／`POLL_TIMEOUT` | 20／30／120／1800s | 單次 HTTP／探索／下載／單鏡輪詢逾時 |
| `TELA_FACE_SWAP_POLL_TIMEOUT` | 未設（用 `TELA_COMFYUI_POLL_TIMEOUT`） | 覆寫單鏡輪詢逾時（秒） |
| `TELA_FACE_SWAP_POLL_INTERVAL` | `2` | `/history` 輪詢間隔（秒，0.01–） |
| `TELA_FACE_SWAP_HISTORY_RETRIES` | `5` | 單鏡 `/history` 連續瞬時失敗（`comfyui_unavailable`／`comfyui_timeout`／`comfyui_upstream_error`）容忍次數；指數退避（interval×2^n，上限 30s），耗盡則 job failed 並 best-effort 取消該 prompt |
| `TELA_FACE_SWAP_PYTHON` | 未設 | 跑 PySceneDetect 分鏡與臉部 QA helper 的 Python（Windows 主機 指 ComfyUI `.venv`）；未設 → 分鏡退化單鏡、QA 只做幾何／PSNR |
| `TELA_FACE_SWAP_SCENEDETECT_PYTHON`／`TELA_FACE_SWAP_QA_PYTHON` | 未設 | 可分別覆寫分鏡／QA 用的 Python |
| `TELA_FACE_SWAP_DETECTOR_PATH` | 未設（QA script 需 `--detector` 或此 env） | QA helper 的 YOLO 人臉模型檔（`face_yolov8m.pt`） |
| `TELA_FACE_SWAP_CUT_TIMEOUT` | `120` | PySceneDetect 子行程逾時（秒） |
| `TELA_FACE_SWAP_QA_TIMEOUT` | `600` | QA helper 逾時（秒） |
| `TELA_FACE_SWAP_QA_OUTSIDE_MAX` | `8.0` | QA「框外保持」閾值（平均絕對差，0–255） |
| `TELA_FACE_SWAP_CLIP_VISION_PATH` | 未設（可由 `TELA_FACE_SWAP_COMFYUI_ROOT` 推得 `models\clip_vision\dino_v3_vit_h.safetensors`） | 可選 clip_vision 身份打分用的模型權重檔（缺檔 → QA `identity_similarity` clear skip） |
| `TELA_FACE_SWAP_COMFYUI_ROOT` | 未設（會嘗試由 helper Python 路徑推得） | ComfyUI 根目錄（含 `comfy/clip_vision.py`）；供身份打分腳本 import `comfy.clip_vision` |
| `TELA_FACE_SWAP_IDENTITY_DEVICE` | `cpu` | 身份打分裝置（`cpu` 避免與換臉主流程搶 GPU；可設 `cuda`） |
| `TELA_FACE_SWAP_IDENTITY_TIMEOUT` | 未設（用 `TELA_FACE_SWAP_QA_TIMEOUT`，預設 600s） | 身份打分 helper 逾時（秒） |
| `TELA_FACE_SWAP_IDENTITY_ARCFACE_PATH` | 未設 | `character_swap` QA 的 ArcFace 權重檔（`w600k_r50.onnx`，公開 buffalo_l；repo 不內含） |
| `TELA_FACE_SWAP_IDENTITY_YUNET_PATH` | 未設 | `character_swap` QA 的 YuNet 人臉偵測／5 點 landmark 權重（`face_detection_yunet_2023mar.onnx`） |
| `TELA_FACE_SWAP_QA_MODEL_DIR` | 未設 | 以上兩個權重的目錄（檔名固定 `w600k_r50.onnx`／`face_detection_yunet_2023mar.onnx`）；與上兩項可互相替代 |
| `TELA_FACE_SWAP_QA_SOURCE_SIMILARITY_MAX` | `0.65` | `character_swap` QA：輸出 vs 源臉 aligned-face SSIM 平均上限（超過 → `checks.source_changed=false`，verdict fail） |
| `TELA_FACE_SWAP_CS_MAX_FRAMES` | `124` | `character_swap` 對齊後 17n+5 幀數上限（124 = 17×7+5，約 5.17s@24fps，等於官方預設 latent/context 長度）；超過 create_job 回 422 `clip_too_long_for_character_swap`。長片要先切段或自行調高（同時確認 GPU 顯存） |
| `TELA_FACE_SWAP_CS_MAX_PIXELS` | `2088960`（1920×1088） | `character_swap` 有效輸出像素上限（由源片尺寸 snap 到 32，或有提供 `width`／`height` 時用該值）；超過 422 `resolution_too_large_for_character_swap` |
| `TELA_FACE_SWAP_CS_POLL_TIMEOUT` | 未設（`_poll_timeout × max(1, aligned_frames/64)`） | `character_swap` 整片單 prompt 的輪詢逾時（秒）；未設時按對齊幀數相對 FaceRefine 單鏡（64 幀）比例放大（受 `TELA_FACE_SWAP_POLL_TIMEOUT`／`TELA_COMFYUI_POLL_TIMEOUT` 基數影響） |
| `TELA_FACE_SWAP_KEEP_WORKDIR` | 未設 | `1` 時完成後保留 `<data_root>/temp/face-swap/<job_id>` |
| `TELA_FFMPEG`／`TELA_FFPROBE` | PATH 的 `ffmpeg`／`ffprobe` | 二進位路徑覆寫 |

## 5. GPU 使用：顯式串行＋可取消

- **程序內單工佇列**：`FaceSwapRuntime` 只有 **1 個 daemon 執行緒**；多個 job 排隊，一次只處理一個 job、一次只提交一個 ComfyUI prompt。
  每個鏡頭都等 `/history` 完成才提交下一鏡（避免多鏡並發撐爆顯存；proto 實測 105 幀 512² 就讓 H3 棧吃 ~55–60 GB，
  加上 Strata 24 GB 時 83.8/89.5 GB）。
- **串行不是 GPU 租約**：本版**沒有**自動申請 Tela GPU lease，也不控制其他 worker（Magi 重渲／Strata／daily-english）；
  跑前請確認 `nvidia-smi` 有足夠顯存（建議先停／讓出其他重任務），用完**停掉 ComfyUI**。
- **取消**：`POST /face-swap/jobs/{id}/cancel` 立即把 job 標 `cancelled` 並設 `cancel_requested=1`、呼叫
  `client.cancel_prompt(prompt_id)`（pending → `POST /queue {"delete":[prompt_id]}`；只有自己的 prompt 是
  `queue_running[0]` 才 `POST /interrupt`，不會誤停別人）；worker 在每次輪詢（`TELA_FACE_SWAP_POLL_INTERVAL`）與每個
  stage／shot 邊界檢查 `cancel_requested`／event，發現即停止並呼叫 `cancel_prompt`，不再提交下一鏡。
  已在下載／ffmpeg 拼接中的短暫步驟會完成該步後才停（合作式取消）；`analyzing` 的 ffprobe／PySceneDetect 子行程最長到
  `TELA_FACE_SWAP_CUT_TIMEOUT`（預設 120s）才返回。
- **進程重啟**：worker 是 process 內 daemon 執行緒；app lifespan 啟動時 `recover_interrupted_jobs` 會把上次
  process 留下的非終態 job（`queued/analyzing/rendering/composing/qa`）標為 `failed` +
  `error.code=interrupted_by_restart`（可重提），並刪除其部分 library_asset 與 `<data_root>/temp/face-swap/<job_id>`
  workdir；`GET /face-swap/jobs/{id}` 不會像 `image_api` 那樣在輪詢時推進 ComfyUI（背景 worker 已推進）。
  目前設計為單 uvicorn process（多 worker 部署會有多條 GPU 佇列，不建議）。
- **輪詢容錯**：`_wait_for_prompt` 對 `/history` 的瞬時 `comfyui_unavailable`／`comfyui_timeout`／`comfyui_upstream_error`
  最多連續容忍 `TELA_FACE_SWAP_HISTORY_RETRIES`（預設 5）次（指數退避、仍受單鏡總逾時約束），成功一次即清零；
  連續失敗耗盡、總逾時、或非瞬時錯誤 → `_fail_job` 前會 best-effort `cancel_prompt` 自己的 prompt，避免 ComfyUI 空跑。
- **提交後瞬間取消**：`client.submit()` 成功後即使 job 已被取消（`comfy_prompt_id` 尚未由 cancel 端點看到），
  worker 仍會以 `only_active=False` 記錄 prompt_id，於 `except JobCancelled`／`except ComfyUIError` 中呼叫
  `cancel_prompt`（pending→queue delete；running 且為隊首→interrupt），不會讓該鏡在 GPU 上跑完。
- **失敗／取消清理**：取消或失敗時刪除本次已寫入的 `library_asset`（成片／對比幀）與檔案，並刪除 temp workdir
  （`TELA_FACE_SWAP_KEEP_WORKDIR=1` 可保留排查）；成功完成才保留成片/對比幀資產。
- **子行程中途取消限制**：ffmpeg／QA／PySceneDetect 用 `subprocess.run(timeout=…)`，取消需等當前命令返回
  （最長 `TELA_FACE_SWAP_QA_TIMEOUT` 600s／`TELA_FACE_SWAP_CUT_TIMEOUT` 120s）；worker 在下一檢查點停止。

## 6. 前端頁（「影片換臉 / 換人」）

- 導覽「生成與審核」→「影片換臉 / 換人」（`#/face-swap`，`PageHeader index=17`；live 標題「影片換臉 / 換人（Live）」）。
- **狀態面板**：ComfyUI 可用／版本／延遲；修臉／換臉／換人（即將上線 501）徽章；4 個 stat tile（ComfyUI、19 個
  H3 FaceRefine 節點、6 個預設模型、ffmpeg／Python）；缺節點／缺模型／警告；細節 JSON 可展開。
- **表單**：
  - 源視頻 select（`GET /library/assets?kind=video`）＋本地上傳（FileReader → `POST /library/uploads` → 自動選取；前端先檢查 ≤25 MB，過大直接提示，不讀完才 413）。
  - 模式 select：`refine`／`swap`／`replace`（disabled，即將上線）。
  - 參考臉圖 select（現有 image 資產）＋上傳；換臉未選時顯示提示且禁止提交；修臉可留空（本人臉 crop）。
  - `自動分鏡` checkbox；關閉後可填手動切點（逗號／空白分隔），下方即時顯示「切點 幀 N」列表／「整段視為 1 鏡」，
    非法 token 顯示警告並禁止提交。
  - 參數：denoise（切換模式自動帶 0.18／0.32）、steps、seed（0–2^32−1）、canvas（512／768）、crop_factor、
    feather、mask_dilation、face_select（8 種）、face_select_index；進階可展開自訂 prompt。
  - 素材授權確認 checkbox（必須勾選才可提交；寫入 `consent_confirmed`）。
- **進度**：提交後每 1.2s 輪詢 `GET /face-swap/jobs/{id}`；顯示 `StateBadge`、id、模式、來源、參考來源、切點列表、
  `Progress`（stage／第 i/N 鏡／current_shot／百分比）；「取消任務」按鈕；逐鏡表格（鏡頭、幀區間、狀態、臉數／是否重繪／
  丟幀、denoise／seed／select／參考來源、耗時／ComfyUI prompt）；失敗顯示 `error.code：message`；輪詢錯誤可手動重試。
- **結果**（completed）：
  - 成片面板（`data-testid="face-swap-output"`）：`<video controls>`（blob URL；瀏覽器不能解碼時顯示提示）、
    「下載成片」`<a download>`、寬高／fps／幀數／原聲／大小／sha256。
  - 對比滑桿（`data-testid="face-compare-panel"`）：3 個抽查幀按鈕（0／中／末），原片圖為底、成片圖以
    `clip-path: inset(0 (100-pos)% 0 0)` 疊上，range slider `原片／成片對比滑桿`（`data-testid="face-compare-slider"`）。
  - QA 面板（`data-testid="face-swap-qa"`）：verdict／status／臉部 QA 徽章、checks 列、框內／框外差異、有分數時顯示 clip_vision 身份相似度、warnings、完整 QA JSON。
- **歷史**：`GET /face-swap/history?limit=20` 表格（時間／id、狀態、模式／來源、鏡頭／耗時、成片／QA），「載入結果」。
- mock 模式（`VITE_API_MODE=mock`）由 `MockTelaApi` 產生示範 status／job／資產（不發 HTTP）；E2E 用
  `frontend/e2e/mock-api.ts` fixtures（不連真後端）。

## 7. QA 與驗收

- **幾何／原聲**（永遠做）：輸出 vs 源的寬高、fps（±0.05）、幀數（差 0；相應不等即 warn）、
  有無音軌（源有音軌 → 輸出要有；源無音軌 → 輸出不可多出音軌）、**音軌時長**（有音軌且 probe 有長度時量
  `audio_duration_ok`：輸出音軌 ≥ 源音軌 − 0.02s；短過 20ms 記 warning 且 verdict 不 pass）。
- **臉部 QA helper**（可選，`TELA_FACE_SWAP_PYTHON` + `TELA_FACE_SWAP_DETECTOR_PATH`）：
  `worker/qa_video.py` 抽 `picks` 幀（0／中／末），輸出 `faces_in_output`、`abs_diff_inside_facebox`、
  `abs_diff_outside_facebox`、`mean_abs_diff_per_frame_avg`；`outside > TELA_FACE_SWAP_QA_OUTSIDE_MAX`（預設 8）→ warn；
  框內 <0.2 → warn（可能主體丟失或參考臉無效）；抽查幀未檢到臉 → warn。沒設 Python 時 `qa.status=partial`（只做幾何＋PSNR），
  並在 `warnings` 說明。
- **全域 PSNR**（後備）：ffmpeg `psnr` filter，逐抽查幀記錄 `psnr_samples`。
- **對比幀**：每抽查幀存 `source`／`output`／`pair`（hstack）三張 PNG 成 library_asset（source=face_swap_compare）。
- **身份相似度**（可選 `identity_model=clip_vision`，不阻塞交付）：swap 模式有參考臉圖時，背景 QA 用 helper Python 跑
  `worker/identity_score.py`：抽樣成片幀（0／中／末）用 YOLO 取最大臉框（沒設 detector 則用整幀）＋參考臉圖，經 ComfyUI
  `clip_vision`（`dino_v3_vit_h.safetensors`）取 embedding，算 cosine 相似度，平均後寫入
  `qa.identity_score` 與 `qa.metrics.identity_similarity`（`available=true, identity_model="clip_vision",
  method="clip_vision_cosine", identity_score, samples, frames[]`）。**分數只是 embedding cosine，不是校準後的身份機率**；
  不會改變 `verdict`。缺 `TELA_FACE_SWAP_PYTHON`／torch／ComfyUI `clip_vision` 模組／模型權重／detector／抽樣幀無臉時
  一律 `available=false`＋`reason` clear skip（例如 `clip_vision model weights not found`）；refine（自參考）沒有外部參考臉圖，
  直接 skip。Windows 主機 建議設 §4.5 的 `TELA_FACE_SWAP_CLIP_VISION_PATH`／`TELA_FACE_SWAP_COMFYUI_ROOT`（helper Python =
  ComfyUI `.venv`，模型見 §4.2）；預設 `TELA_FACE_SWAP_IDENTITY_DEVICE=cpu` 避免搶換臉 GPU。真機 E2E 報告所用的 cdb8c45
  尚未含此打分（`available=false`）；本 PR 之後重跑才會有 `identity_score`。
- 真機驗收建議：抽幀確認「臉框內變、框外幾乎不變、有原聲、分辨率／幀率／幀數一致」；檢查 `qa.verdict`；
  用肉眼對比 `comparisons`。
- **`character_swap` 身份門禁（fail-closed，必要）**：`metrics.identity_similarity` 由 `worker/qa_identity.py` 產生
  （ArcFace w600k_r50 cosine vs 參考臉，分臉大小層級：大臉短邊 ≥120px mean/median ≥0.45、≥0.35 幀比例 ≥0.70；
  小臉 mean/median ≥0.28、≥0.20 幀比例 ≥0.60；contrast `cos(out,ref)−cos(out,source)` mean ≥0.15／median ≥0.10；
  偵測率 ≥0.95；輸出 vs 源臉 aligned-face SSIM 平均 ≤ `TELA_FACE_SWAP_QA_SOURCE_SIMILARITY_MAX` 預設 0.65）。
  `checks.identity_available`／`identity_match`／`source_changed`：identity 不達標或源臉太似 → `verdict="fail"`；
  模型權重／helper 缺失 → `identity_available=false`、`verdict="incomplete"`（**永不 pass**）；
  成片 `library_asset.metadata` 同步寫 `qa_verdict`／`qa_status`／`qa_gate{identity_available,identity_match,source_changed}`／
  `qa_identity_available`，下游可用 `qa_verdict!=="pass"` 篩走未過 gate 的片。`identity_score` 為 overall
  cos mean，只作參考，唔係單一門檻。helper 只作 CPU 評分，不佔 GPU；權重不進 repo。

## 8. 限制與已知缺口

1. `mode=replace`（換人）未實作（501）；Director `rv2v`／SwapStudio 只在報告裡設計，未接 Tela。
2. 一次 job 只追一個主體（一個鏡頭一次 FaceRefine）；多人逐一替換需串行多次（前次輸出當 `base_images`，本版未做 chain／pick UI）。
3. `H3PerFrameDenoise`、`H3FaceMaskSAM`、`MiniMaxH3NativeAudioLock`（口型鎖）未接；denoise 太高（>0.45）可能換頭／漂移。
4. 沒有逐鏡重跑／換 seed／重選臉 API（`shot_options` 可在提交時設定）；沒有 `needs_review` 狀態，QA warn 只在 `qa.verdict`。
5. `identity_track` 本版**只接受 false**（`identity_track=true` 或 `identity_model≠clip_vision` 回 422）：workflow 未接 `CLIPVisionLoader`／`identity_clip_vision`；`identity_model=clip_vision` 只用於 QA 身份打分（§7）；不使用非商用 insightface；身份認人／跨遮擋追蹤留待後續真正接線。
6. 遠端 ComfyUI（非 loopback）：refine／swap 只上傳參考臉圖，源視頻走 `VHS_LoadVideoPath` 絕對路徑 → 仍需 Tela 與 ComfyUI 同機／共享檔案系統，`GET /face-swap/status` 會對此加 `comfyui_remote_source_path` warning；`character_swap` 的參考臉圖及源視頻都會經 `/upload/image` 上傳，不受此限制。
7. 進程內單工佇列；**重啟孤兒 job 已由啟動 recovery 處理**（標 `failed`／`interrupted_by_restart` 並清 workdir／部分資產，可重提）；**Tela GPU lease 仍未整合**（未做，不假裝；生產啟用前需接 `gpu lease acquire/release` 或由調度端保證 GPU 空閒）；未自動停 ComfyUI；ComfyUI `output/Tela/faceswap/` 與 `input/tela_faceswap/` 累積檔（含 character_swap 上傳的 `source.mp4`）不會自動清除。
8. 源片無音軌時 pipeline 會複製一份補靜音軌的 `source_with_silence.mp4` 給 VHS；成片仍保持原片無音軌。來源音軌非 aac/mp3 時會轉 AAC 192k。
9. 成功／失敗／取消都會清 temp 工作目錄並刪除未完成的 library_asset；`TELA_FACE_SWAP_KEEP_WORKDIR=1` 才保留 workdir 供排查；啟動 recovery 也會清 orphan workdir／部分資產。
10. `VHS_LoadVideoPath` 以 `skip_first_frames`／`frame_load_cap` 載入整片再切幀；超長片每鏡仍需解碼前段，長片建議先在外部切段或等後續最佳化。
11. QA 臉部 helper 需要主機 Python 環境（cv2／numpy／ultralytics）；未配置時 QA 為 partial（只量幾何／PSNR）。
12. 多人臉的 `face_select_index` 只是提交時參數；無法先預覽每鏡候選臉再 pick（需用 ComfyUI 的 Pick faces UI 手動選）。
13. subprocess（ffmpeg／QA helper／PySceneDetect）用 `subprocess.run(timeout)`，取消／失敗要等當前命令返回，不能中途 kill。
14. 與 `image_api` 一致：未有 job 歸屬／ownership，任何 `produce` token 可取消任何 job、history 回全部 job，未使用 `series_scope`（單/多用戶隔離留待全域設計）。
15. `frame_rate` 傳 `round(fps,3)`：29.97／30000/1001 等分數幀率有極小捨入；VFR 以 `avg_frame_rate`＋`nb_frames` 估算，真機需看 QA `frame_count_delta`。
16. 前端上傳經 FileReader→base64 JSON（上限 25 MB，前端已預檢提示），大視頻需先切段／壓縮；刷新頁面後不自動接續當前 job 輪詢（可由歷史「載入結果」）；`LiveFaceSwapPage.tsx` 仍為單一大檔（未拆分），後續可拆 status/form/result 子元件。

## 9. 許可與合規提醒

- **素材授權**：只允許自有或已授權素材；前端必須勾選「素材授權確認」，`consent_confirmed` 寫入 job／成片 metadata；
  成片 `library_asset.metadata.synthetic_face=true`。不得用於未授權真人換臉／誤導性內容。
- **節點包許可**（REPORT.md §4.7）：
  - MIT：ComfyUI-H3-FaceRefine、H3LookSheets、ComfyUI-MiniMaxH3Mod、comfyui-minimaxh3-easy、comfyui_extractstoryboards、H3-Character-Sheet-Designer（原始碼部分）。
  - Apache-2.0：ComfyUI_MiniMaxH3_Director（保留 NOTICE）。
  - GPL-3.0：ComfyUI-H3-Motion-Context、ComfyUI-FeiHou-Easy-H3、ComfyUI-KJNodes（內部部署 OK；隨產品對外分發需評估義務）。
  - **無 LICENSE（預設保留所有權利，只能內部用）**：ComfyUI-SwapStudio、ComfyUI-H3-Latent-Guide-SGUN。
- **模型許可**：MiniMax H3 權重按 MiniMax 許可使用；`face_yolov8m.pt`（Bingsu/adetailer，adetailer AGPL-3.0、模型卡另註）、
  SAM3（Meta）、Qwen Image 2.1／Krea2／SeedVR2／FeiHou LoRA 等各自核對；**InsightFace `buffalo_l` 非商用**——
  本版不使用（`identity_track=false`，`identity_model=clip_vision`），也未下載。
- 本 PR 未新增／下載任何模型權重，未寫入任何 secret；repo 只含文字與程式碼。

## 10. 測試與真機狀態

### 10.1 本機自動化（macOS，Python 3.15.2 venv、Node 24）

```sh
cd backend
python -m ruff check app/face_api app/main.py tests/test_face_swap_units.py tests/test_face_swap_api.py
python -m pytest -q tests/test_face_swap_units.py tests/test_face_swap_api.py
cd ../frontend
npm run typecheck && npm run build && npm run smoke
npx playwright test e2e/face-swap.spec.ts
```

- 後端 **33 tests passed**：
  - `test_face_swap_units.py`（12）：shots/cuts 數學、PySceneDetect 子行程與 fallback、ffprobe／PSNR 解析（含音軌時長）、
    `parse_face_report`（含無丟幀句 `lost_frames=0` 與部分追蹤 `frames-face` 兜底）、workflow builder（refine self=ImageFromBatch/swap=LoadImage、shot_options、seed+i、LoRA 關閉、缺參考錯誤）、
    **swap denoise 新預設 0.32／refine 0.18／顯式覆寫**、resources/model 檢查與 history 輸出解析、MediaTools（補靜音軌、**mp4 中轉 concat＋remux 不用 -shortest**、AAC 轉碼、無音軌、PSNR、QA helper 子行程）、
    **可選 clip_vision 身份打分 MediaTools（mock runner＋clear skip／缺 env）與 helper 腳本 cosine／skip 單測**、**真 ffmpeg 回歸測試（2 鏡 24fps＋2.1s 音軌：驗 r_frame_rate/avg_frame_rate=24/1、48 幀、音軌不被截短）**。
  - `test_face_swap_api.py`（21）：status（正常／缺節點／缺模型／不可達／401／remote warning／預設 denoise 0.32）、
    建 job 驗證與 scope／501 replace／422 換臉缺參考／`identity_track=true`／`identity_model=insightface` 422／`Idempotency-Key` 重播與衝突／取消與冪等／409、完整 swap 流水線（mock ComfyUI HTTP：
    upload、2 鏡 prompt 切片、history 輪詢、view 下載、report 解析、2 鏡拼接呼叫、3 組對比幀、成片 library_asset 與 bytes、
    QA pass、**shots[].lost_frames=0 兜底**、**identity_similarity skip 清楚原因**、workdir 清理）、**swap 不傳 denoise 走 0.32／顯式 0.40 保留**、
    **identity_score 有值時寫入 qa.identity_score 與 metrics.identity_similarity 且不影響 verdict**、refine self＋手動切點／非法切點、錯誤映射（workflow submit 400、OOM、unavailable、timeout、
    no_output）、取消執行中 prompt（`/interrupt` 只打自己的 prompt、shot 標 cancelled、workdir 清理）、**submit 後瞬間取消仍取消 prompt**、
    **`/history` 瞬時失敗 2 次後成功**、**持續失敗 4 次耗盡 → failed＋取消 prompt**、**QA 失敗／QA 中取消／QA 後 finalize 前取消 → 孤兒
    library_asset 與 workdir 清理**、**啟動 recovery 把 orphan job 標 `interrupted_by_restart`＋刪部分資產/workdir**、QA partial／warn（無臉部 helper＋
    fps／幀數不符）、無音軌來源、背景 `FaceSwapRuntime` 實際非同步完成、workflow/report roundtrip。
- 前端：`npm run typecheck` 0 errors、`npm run build` OK、`npm run smoke` OK（含 `FaceSwapPage`／`LiveFaceSwapPage` SSR 與
  `MockTelaApi` face swap 檢查）；Playwright `e2e/face-swap.spec.ts` **5 passed**（狀態／表單預設與 cuts 切換、上傳＋換臉＋
  手動切點＋進度＋取消按鈕＋完成＋對比滑桿＋逐鏡表＋QA＋歷史、修臉單鏡自參考、取消任務、切點驗證／換臉參考必填／501／503 錯誤）；
  `fixture-routes.json` 新增 5 條 `/face-swap/*`，`test_frontend_e2e_fixture_contract.py` 加入 required families。
- 全量回歸：以 repo 內 ruff／pytest 全量／Playwright 全量為準。

### 10.2 Windows 主機 真機 E2E（2026-12-24，main cdb8c45）：**已跑通（API 路線）**

2026-12-24 在 Windows 主機（RTX 6000D 85,651 MiB、ComfyUI 0.48.0、部署 main **cdb8c45**）走 **API 路線** 真跑換臉 / 修臉：
`GET /api/v1/face-swap/status` 見 `available=true`、19/19 節點、6/6 預設模型、`modes.refine/swap.available=true`、
`modes.replace.available=false`（501）、warnings []；源片 1376×768 / 24fps / 105 幀 / 2 鏡（`cuts=[64]`，PySceneDetect），
swap（參考臉）與 refine（自參考）各 1 條 job 都 `completed`、`qa.verdict=pass`、8/8 checks 全 true。

| 項 | swap（參考臉圖，denoise 0.40） | refine（自參考，denoise 0.18） |
| --- | --- | --- |
| 自動分鏡 | `cuts=[64]`（2 鏡：0–64 / 64–105） | 同左 |
| 逐鏡耗時 | shot_01 64 幀 **51.5s** / shot_02 41 幀 **24.2s** | 48.8s / 24.2s |
| job 總耗時（提交→completed） | **91.5s** | **88.1s** |
| GPU 峰值 used（基線 0 MiB，Strata 未載） | **41,348 MiB（41.3 GB）** | 41,348 MiB |
| 輸出 | 1376×768 / 105 幀 / aac 32k 立體聲 / 1,473,877 B | 1376×768 / 105 幀 / aac / 1,478,113 B |
| Tela QA | verdict **pass**、status ok、warnings []、8/8 checks true | verdict **pass**、全 true |
| QA 臉部（Tela helper，幀 0/52/104） | 框內差 **19.693** / 框外 **2.567**（閾值 8） | 框內 18.929 / 框外 2.333 |
| 獨立複核（proto `compare_and_qa.py`，幀 0/32/64/90/104） | 框內 **16.953** / 框外 **2.096**；PSNR 37.5/36.4/27.5 | 框內 12.933 / 框外 1.764；PSNR 39.4/38.5/28.8 |
| 逐鏡 report | shot_01 `frames=64 face=64 (100%) interpolated=0 dropout_runs=0`；shot_02 `frames=41 face=41 (100%)` | 同左 |

**API 路線命令（driver 實際打的路徑／參數）**：

```sh
# 前置 env（§4.4；後端起在 127.0.0.1:17860，admin token 由 127.0.0.1 使用）：
#   TELA_COMFYUI_BASE_URL=http://127.0.0.1:8188
#   TELA_FACE_SWAP_PYTHON=<ComfyUI venv python>
#   TELA_FACE_SWAP_DETECTOR_PATH=<.../face_yolov8m.pt>
#   TELA_FACE_SWAP_KEEP_WORKDIR=1  TELA_FACE_SWAP_POLL_INTERVAL=2
GET  /api/v1/face-swap/status
POST /api/v1/library/uploads          # 源片（video asset）與參考臉圖（image asset）
POST /api/v1/face-swap/jobs           # 202，回 fswap_… job id
  {"source_video":"asset_…","mode":"swap","reference_image":"asset_…",
   "auto_shot_split":true,"cut_threshold":27,"denoise":0.40,"steps":8,"seed":42,
   "canvas":512,"crop_factor":2.5,"feather":24,"mask_dilation":24,"consent_confirmed":true}
GET  /api/v1/face-swap/jobs/{id}      # 每 ~3s 輪詢到 completed；同時採 nvidia-smi
```

- refine 同命令不帶 `reference_image`、`denoise:0.18`；本 PR 後可省略 `denoise` 走新預設（swap 0.32 / refine 0.18）。
- 逐鏡模型走 §4.2 預設（ref2va UNET、turbo 8-step LoRA、Qwen3-VL CLIP、video/audio VAE）；每鏡 seed = `seed + index`。
- 真機 driver 以 SSH 在 Windows 主機 起 ComfyUI（8188）＋ Tela 後端（17860），結束 taskkill 自己起的進程；驗證 8188/17860 釋放、
  GPU 回 0 MiB；未改部署、未重啟主機、未下載模型、未動其他服務。

**真機已驗證／排除的舊風險**：`VHS_LoadVideoPath(skip_first_frames=64, frame_load_cap=41)` 切 shot_02 準確、拼接 105 幀
（delta 0）；`PreviewAny` report 正常出現在 `/history` outputs（19 節點、`report_parsed` 有值）；refine 不帶參考圖時不上傳，
`ImageFromBatch(crops, mid)` 自參考 OK；`/library/uploads` 同內容重傳回 200 + 同 asset id（冪等去重）；
`/api/v1/face-swap/status` 無 token 401；`mode=replace` 仍 501。

**本次 E2E 發現與本 PR 收尾修正**：

1. **swap denoise 預設**：E2E swap 用 denoise **0.40**，末幀（shot_02 臉高 208–240 px、大臉近景、未接 `H3PerFrameDenoise`）VLM 報
   `NATURAL=no` + 網格／拼貼感偽影、該幀 PSNR 最低 27.5 → 預設已降為 **0.32**（建議 0.30–0.36，大臉／近景可再低）；
   修臉維持 0.18；0.40 仍可明確傳入或用 `shot_options[].denoise` 逐鏡覆寫。
2. **`shots[].lost_frames` 恆 null**：FaceRefine 無丟幀時 report 不寫 `lost:` 句 → `parse_face_report` 與 pipeline 改用
   `frames - face` 兜底（全追到＝0），不再空白；E2E 兩 job 都是 0 丟幀。
3. **mkv 中轉拼接品質**：舊鏈路 `concat → assembled.mkv`（Matroska 1 ms 時間基把 24fps 時間戳量化成 0/42/83/125 ms）＋
   remux `-shortest` → 成片 `avg_frame_rate=17500/729≈24.0055`（`r_frame_rate` 仍 24/1）、音軌尾部被截成 4.352s（源 4.450s）。
   本 PR 改用 **mp4 中轉**（保留 1/12288 時間基）並移除 `-shortest` → 本機真 ffmpeg 回歸測試見 `r_frame_rate=avg_frame_rate=24/1`、
   48/48 幀、音軌全長；QA 新增 `checks.audio_duration_ok`（輸出音軌長度 ≥ 源音軌 − 0.02s，短過即 warning）。
4. **clip_vision 身份打分**：E2E 跑的 cdb8c45 尚未實作（`identity_similarity.available=false`）；本 PR 已接可選
   `identity_model=clip_vision`：swap 有參考臉圖時對成片抽樣幀與參考臉圖算 clip_vision embedding cosine，寫入
   `qa.identity_score` 與 `qa.metrics.identity_similarity`（不阻塞 verdict）；主機缺 `TELA_FACE_SWAP_CLIP_VISION_PATH`／
   `TELA_FACE_SWAP_COMFYUI_ROOT`／helper Python／權重時 clear skip（`available=false`＋`reason`）。E2E 報告的成片未重跑，
   下次真機 job 才會有分數。
5. **8B VLM 不能當身份判定**：本地 Ollama `qwen3-vl:8b` 對 swap 幀 0/52 判 `NEW_IDENTITY=yes / POSE_SAME=yes / ARTIFACTS=none`，
   但對同一組臉 crop 換問法給矛盾答案（`SAME_IDENTITY=yes` 與 `SAME_PERSON_AS_REF=no` 並存）→ 只可作弱信號（看偽影／自然度），
   身份是否到位請看 `comparisons` 對比幀或 clip_vision `identity_score`（仍非校準概率，必要時人看）。
6. **GPU 節奏與顯存**：本次峰值 **41.3 GB**（逐鏡拆小 64/41 幀＋Strata 沒載模型，基線 0 MiB）；若 Strata 載了模型（~24–43 GB）估峰值
   65–84 GB，跑前仍須確認 GPU 空（§5「串行不是 GPU 租約」）。本次結束時自起的 8188/17860 已停、GPU 回 0。
7. **Windows 注意**：PowerShell 5.1 跑含非 ASCII 路徑的 `.ps1` 要 **UTF-8 with BOM**（否則 ParserError）；ComfyUI 不要用
   `Start-Process -RedirectStandardOutput`（§11）；driver 用 Popen 直接寫 log 檔。

## 11. 故障排查

| 症狀 | 排查 |
| --- | --- |
| `GET /face-swap/status` 回 `available=false` `comfyui_unavailable` | ComfyUI 沒起／8188 被佔／不是 127.0.0.1；先 `Get-NetTCPConnection -LocalPort 8188`，背景 SSH 前景起 `main.py --listen 127.0.0.1 --port 8188`；首次啟動要 3–4 分鐘 |
| `modes.refine/swap.available=false` `missing nodes` | 檢查 `custom_nodes/ComfyUI-H3-FaceRefine`、`ComfyUI-VideoHelperSuite` 是否載入；重啟 ComfyUI；`/object_info` 查節點名 |
| `missing models: unet/lora/clip/...` | `extra_model_paths.yaml` 是否指到 `<comfyui-shared>\models\`；UNET 子目錄 `H3\…` 要與 `/object_info` 枚舉一致（Windows 反斜線）；預設模型見 §4.2 |
| job failed `comfyui_out_of_memory` | 改 `canvas:512`、減少單鏡幀數（先切段／減 `cuts` 間隔）、關掉其他 GPU 任務（Strata／Magi／其他 worker）；不要同時並發多個換臉 job |
| job failed `comfyui_timeout` | 單鏡超過 `TELA_COMFYUI_POLL_TIMEOUT`（1800s）；可調 `TELA_FACE_SWAP_POLL_TIMEOUT` 或縮短單鏡；看 ComfyUI console 是否卡在模型載入 |
| job failed `comfyui_workflow_error` | details `errors`／`node_errors` 看哪個節點：常見是模型名不在 `/object_info`、`VHS_LoadVideoPath` 路徑不存在、源片無音軌（本 pipeline 會補靜音軌，但若外部 workflow 直跑要注意） |
| job failed `comfyui_upstream_error`（`details.path=/upload/image`）或 `VHS_LoadVideoFFmpeg` 報 invalid video file | 參考臉圖／源視頻上傳被 ComfyUI 拒絕：檢查 `input` 目錄可寫、磁碟空間、檔案是否大過 ComfyUI `--max-upload-size`（預設 100 MB，可先切段或調高）；`VHS_LoadVideoFFmpeg` 只認 ComfyUI input 目錄內相對路徑，若 details 見絕對路徑即為舊版 workflow bug（現由 `/upload/image` 上傳到 `tela_faceswap/<job>/source.mp4`） |
| 自動分鏡只有 1 鏡／warning `PySceneDetect unavailable` | 設 `TELA_FACE_SWAP_PYTHON` 指 ComfyUI `.venv` Python（有 `scenedetect`），或手動關 `auto_shot_split` 填 `cuts`；不要用 ffmpeg `scdet`（H3 片上有噪聲誤檢） |
| QA 一直 `partial`／`face_check.available=false` | 未設 `TELA_FACE_SWAP_PYTHON`／`TELA_FACE_SWAP_DETECTOR_PATH`；設好後重跑；`warnings` 會寫原因 |
| QA `warn`（框外差值超閾值） | 通常是重編碼差或遮罩外溢；調低 `mask_dilation`／`feather`，或檢查是否源片有字幕／濾鏡被重繪；對比幀肉眼確認 |
| 前端對比滑桿／視頻不顯示 | 影片在瀏覽器不能解碼時會顯示提示但仍可下載（E2E mock 的 video content 是文字）；確認 `output.content_url` 的 blob 可取得（Bearer token） |
| 任務卡在 `queued/rendering` | 後端重啟過（process 內 worker 不回收未終態 job）→ 重新提交；或查看後端 log `tela.face_swap` |
| ComfyUI 啟動後 KSampler 報 `[Errno 22] Invalid argument` | 不要用 `Start-Process -RedirectStandardOutput` 啟動（LogInterceptor／tqdm flush bug），改背景 SSH 前景或 interactive console |

## 12. 相關文件

- 評估與原型：內部原型報告與 `proto/`（不隨 repo 發布）
- 本地生圖共用 ComfyUI client： [`COMFYUI_IMAGE_GENERATION.md`](COMFYUI_IMAGE_GENERATION.md)
- REST 端點索引： [`API_AND_MCP.md`](API_AND_MCP.md) §4.7.2
- 實作狀態： [`IMPLEMENTATION_STATUS.md`](IMPLEMENTATION_STATUS.md)

## 13. 官方 character-swap v1.1 pipeline（`mode=character_swap`）

換人／換臉正式路線：跑官方 MiniMax H3 **character-swap v1.1 native workflow**（guide-latent）而不是
FaceRefine 裁臉 img2img；整段片一次 ComfyUI prompt 渲染（保留時間線／cuts 為 shots 元數據與 prompt 動作段落），
17n+5 幀對齊（guide 尾幀補齊、輸出 trim 回源片幀數）、保留原聲，QA 強制 ArcFace 身份門禁；
create_job 先做幀數／像素上限檢查（超限 422），避免長片或高解析度一次塞入單一 latent 造成 OOM。

### 13.1 Workflow（`backend/app/face_api/character_swap.py`）

```
1  CLIPLoader(clip_name=qwen3vl_32b_minimax_h3_int8_convrot, type=minimax)
2  UNETLoader(H3\minimax_h3_ref2va_pruned_int8_convrot)
3/4 VAELoader(video_vae) / VAELoader(audio_vae)
5  MiniMaxH3SigmaShift(shift_video=12, shift_audio=3)
6  ModelAttentionBackend("comfy kitchen attention")
7  LoraLoaderModelOnly(pika_h3_flex_ref2va_v1_bf16, strength=1.0)              # turbo LoRA（可關）
8  LoraLoaderModelOnly(H3\minimax_h3_character_swap_v1.1_ref2va_fro, 1.0)     # 官方 v1.1 核心 LoRA
9  VHS_LoadVideoFFmpeg(tela_faceswap/<job>/source.mp4, force_rate=源 fps, frame_load_cap=0)
   # 源片先經 POST /upload/image 寫入 ComfyUI input 目錄；節點只收 input 相對路徑
10 LoadImage(reference_image_name)                                            # 上傳到 input/tela_faceswap/<job>/
11 EmptyMiniMaxH3LatentAV(width, height, length=17n+5)                       # 例：105 幀 → 107
23 ImageFromBatch(node9, batch_index=source_frames-1, length=1)               # 最後一幀（僅 padding>0 時）
24 RepeatImageBatch(node23, amount=aligned-source)                            # 重複最後一幀
25 ImageBatch(node9, node24)                                                  # guide 補到 17n+5（例 105→107）
12 MiniMaxH3ReferenceToVideo(prompt=body_swap 模板, ref_images.ref_image_0=node10)
13 MiniMaxH3AddGuide(positive=node12, latent=node11, image=node25（無 padding 時 node9）, audio=node9.audio,
                     frame_idx=guide_frame_idx=0)                             # guide-latent
14 CFGGuider(model=node8, positive=node13, negative=node13, cfg=1.0)
15 RandomNoise(seed)   16 KSamplerSelect(euler)
17 ManualSigmas("1.0, 0.972973, 0.923077, 0.8, 0.571429, 0.333333, 0.0")     # 6 步＋turbo LoRA；其他走 BasicScheduler(simple)
18 SamplerCustomAdvanced(noise, guider, sampler, sigmas, latent_image=node11)
19 LTXVSeparateAVLatent → 20 VAEDecode(video) + 21 VAEDecodeAudio(audio)
22 VHS_VideoCombine(h264-mp4, pix_fmt=yuv420p, crf, audio=node21, frame_rate=源 fps)
```

- **解析度**：預設保留源片尺寸（snap 到 32 倍數；例 1376×768），可用 `width`／`height` 覆寫（必須 32 倍數）；
  create_job 檢查 effective `width*height ≤ TELA_FACE_SWAP_CS_MAX_PIXELS`（預設 1920×1088 = 2,088,960），超限 422
  `resolution_too_large_for_character_swap`。
- **幀數**：create_job 先 probe 源片，`align_frame_count_17n5(source_frames)` 取最小 `17n+5` ≥ 源幀數
  （105 → 107、64 → 73）；對齊後幀數 > `TELA_FACE_SWAP_CS_MAX_FRAMES`（預設 124）→ 422
  `clip_too_long_for_character_swap`（本 workflow 無 `ContextWindows`，長片要先切段）。builder 會將 guide batch
  用最後一幀重複 padding 到對齊長度（`ImageFromBatch`→`RepeatImageBatch`→`ImageBatch`），令 `AddGuide` 用齊所有
  源幀（否則 105 幀會被 crop 成 90 幀，最後 ~15 幀冇 guide）；compose 先用 ffmpeg `-an -c:v copy -frames:v <source_frames>`
  做純視頻 stream-copy trim（兩步：trim 完再同源片原聲 mux，唔會截短音軌），將 17n+5 對齊多出的 2 幀 trim 回源片幀數。
  QA `checks.frame_count_expected`＝源片幀數、
  `checks.aligned_frame_count`／`guide_padding_frames` 記錄對齊資訊，`frame_alignment_ok` 比對 trim 後輸出。
- **timeout**：`TELA_FACE_SWAP_CS_POLL_TIMEOUT` 可覆寫整片輪詢逾時；未設時用基數 `× max(1, aligned_frames/64)` 放大。
- **源片／參考圖上傳**：`_prepare_reference_for_render` 與 `_prepare_source_video_for_render` 重用同一個
  `FaceComfyClient.upload_input_file`（`POST /upload/image`，subfolder `tela_faceswap/<job>`），上傳的檔名經白名單
  sanitize（只保留 `[A-Za-z0-9._-]`，拒 `..`／路徑分隔符／絕對路徑；影片副檔名限 mp4／webm／mkv／mov／m4v／avi）；
  builder 亦用 `normalize_source_video_input` 再驗 node 9 的 `video` 必須是 input 相對路徑，遇到絕對路徑／drive letter／
  `..` 直接 ValueError（轉 job `invalid_input`，唔會送 ComfyUI 400）。`effective.source_video_input` 記錄相對路徑，
  方便排查。
- **`auto_details`（可選）**：設定 `auto_details=true` 且不提供 `details` 時，builder 加官方
  `TextGenerateV2`（`prompt_clip_name`＝`qwen3.5_9b_w4a8_gptq.safetensors`，官方 V7 anatomy system prompt）＋
  `StringConcatenate` 自動由參考圖寫 `{details}`；需額外 prompt CLIP 模型與 `TextGenerateV2` 節點。
- **`body_swap` prompt 模板**（官方 v1.1，節錄；`{details}`／`{action}` 由 builder 代入）：
  ```
  body_swap: subject_definitions: <Subject 1> is the {details} shown in <Picture 1>, whose exact identity, ...
  summary: [video generation + reference] Replace the main guide subject with <Subject 1>, ...
  detailed_description: [Shot 1] Retargeted scene: {action}. <Subject 1> reproduces the guide action sequence, ...
  ```
  `{details}` 是目標人物由頭到腳外觀描述（例如
  `young east asian man, about 18 to 22 years old, short tousled black hair, fair skin, beige jacket over white t-shirt`）。
  `{action}` 省略時按 `cuts`／`shots` 生成時間線句：2 鏡會寫 `Shot 1 (frames 0-64); Shot 2 (frames 64-105)`。
- **timeline 2 shots**：`auto_shot_split`／`cuts` 分出的 shots 寫入 `shots[]`（起止幀、timeline params）與 prompt
  的 `{action}`；ComfyUI 仍以單一 prompt／單一 workflow 跑完整段片（與官方 guide 逐幀對齊），唔會逐鏡拆細。
- **模型/LoRA 名**（預設值，全部可在 request 覆寫）：`CHARACTER_SWAP_MODELS`
  （unet／turbo_lora／swap_lora／clip_name／prompt_clip_name／video_vae／audio_vae）。
- **取消／超時／錯誤**：沿用現有單工佇列與 `_wait_for_prompt`（可取消、`cancel_prompt` 只取消自己的 prompt、
  `/history` 瞬時失敗退避重試，逾時按對齊幀數放大或 `TELA_FACE_SWAP_CS_POLL_TIMEOUT` 覆寫）；builder ValueError
  會轉為 job `invalid_input`（唔會變 internal_error）；`cancel` 會取消該 ComfyUI prompt、標 shots cancelled 並清
  workdir／未完成資產。`guide_frame_idx` 超出可用範圍（`+5 > aligned_frames`）在 create_job 回 422。

### 13.2 API 用法示例

```sh
POST /api/v1/face-swap/jobs
{
  "source_video": "asset_...",
  "mode": "character_swap",
  "reference_image": "asset_...",
  "details": "young east asian man, short tousled black hair, fair skin, beige jacket over white t-shirt",
  "action": "The video has two static shots; <Subject 1> looks down, then smiles at the camera.",
  "cuts": [64],
  "auto_shot_split": false,
  "seed": 42,
  "steps": 6,
  "consent_confirmed": true
}
```

- 省略 `cuts`／`auto_shot_split=true` 時由 PySceneDetect 自動分鏡；單鏡影片亦可（`{action}` 用預設動作句）。
- 回應形狀與其他 mode 相同（`fswap_…` job、`progress`、`shots[]`、`output`、`comparisons[]`、`qa`、`error`）；
  `params` 另含 `details`／`action`／`auto_details`／`width`／`height`／`turbo_lora*`／`swap_lora*`／`guide_frame_idx`。
- 成片 `library_asset.metadata.character_swap` 記錄 `details`／`action`／`prompt_source`／`steps`／`seed`／`sigmas`／
  `aligned_frame_count`／`guide_padding_frames`／`timeline` 等；`metadata` 另寫 `qa_verdict`／`qa_status`／
  `qa_gate`／`qa_identity_available`；`tags` 含 `character_swap`。
- 錯誤新增：`character_swap` 缺 `details`（422 fields `details`）、缺參考圖（422 `reference_required_for_character_swap`）、
  關閉 `swap_lora`（422 fields `swap_lora`）、對齊後幀數超限（422 `clip_too_long_for_character_swap`）、
  有效解析度超像素上限（422 `resolution_too_large_for_character_swap`）、`guide_frame_idx` 越界
  （422 `invalid_input` reason `guide_frame_idx_out_of_range`）。

### 13.3 QA（fail-closed）

`_qa` 對 `character_swap` 呼叫 `MediaTools.score_identity_arcface` → `worker/qa_identity.py`：
逐幀 YuNet 偵測＋ArcFace 112×112 對齊 embedding：

- 身份分層（大臉短邊 ≥120px：mean/median ≥0.45、每幀 ≥0.35 比例 ≥0.70；小臉：mean/median ≥0.28、每幀 ≥0.20 比例 ≥0.60），
  每層都要 PASS；overall mean/median 只記錄在 `identity_score`。
- contrast `cos(out,ref) − cos(out,source)`（mean ≥0.15、median ≥0.10；若源片與參考圖同人 cos ≥0.35 則不適用）。
- 源片偵測不到臉／冇提供源片時，報告會有明確 `checks.contrast_vs_source`（`pass=false`＋`reason=source_faces_unavailable`／
  `source_not_provided`），唔會靜靜消失。
- 偵測率 ≥0.95，且至少 1 個可用臉 embedding。
- 輸出 vs 源臉 aligned-face SSIM 平均 ≤ `TELA_FACE_SWAP_QA_SOURCE_SIMILARITY_MAX`（預設 0.65）。
- pipeline `checks`：`identity_available`／`identity_match`／`source_changed`／`frame_count_expected`（源片幀數）／
  `frame_alignment_ok`／`aligned_frame_count`／`guide_padding_frames`／`resolution_expected`（比對 `character_swap` 有效輸出尺寸，容許源片 snap 到 32 及
  `width`／`height` 覆寫；FaceRefine 式的「臉框外不變」只記 `outside_diff_ok` 作參考、不參與 verdict，因為全角色替換
  會正常改動衣著／身體／背景）；verdict：全過 → `pass`；identity／SSIM 不過 → `fail`；
  身份 helper 或模型權重缺失 → `incomplete`（記錄 `reason`，**唔會 pass**；成片 library metadata `qa_verdict=incomplete`）。
- `metrics.identity_similarity` 直接存 helper 報告（含 `cos_ref_vs_output`／`cos_source_vs_output`／
  `cos_source_vs_ref`／`source_face_ssim`／`strata`／`checks`／`per_frame`／`gate_scope`）；`metrics.character_swap`
  記錄有效參數。`gate_scope` 標明 helper 係 gate v2 的子集（identity 分層＋contrast＋source SSIM；flicker／時序
  dropout／VLM advisory 未搬入，見 §13.4 待跟進）。

模型權重（公開下載、不隨 repo 發布、只作內部 QA 用途）：

| 文件 | 用途 | 預設 env |
| --- | --- | --- |
| `w600k_r50.onnx`（InsightFace buffalo_l ArcFace, 512-d） | 身份 embedding cosine | `TELA_FACE_SWAP_IDENTITY_ARCFACE_PATH` |
| `face_detection_yunet_2023mar.onnx`（OpenCV Zoo YuNet） | 人臉偵測＋5 點 landmark | `TELA_FACE_SWAP_IDENTITY_YUNET_PATH` |

或把兩個檔放入同一目錄並設 `TELA_FACE_SWAP_QA_MODEL_DIR`；helper 會核對公開權重 SHA-256，不符 / 缺失 → clear skip。

### 13.4 測試與限制

```sh
cd backend
python -m ruff check app/face_api tests/test_face_swap_character_swap.py
python -m pytest -q tests/test_face_swap_character_swap.py \
  tests/test_face_swap_units.py tests/test_face_swap_api.py
```

- `tests/test_face_swap_character_swap.py`（24）：17n+5 對齊、解析度 snap／上限 422、幀數上限 422（create_job preflight＋
  worker 再檢查）、guide padding 節點與
  尾幀補齊、`body_swap` 模板／2 鏡 timeline、
  `resolve_params` defaults／驗證、workflow builder（22+ 節點、node 9 用 input 相對路徑、LoRA strength 1.0、guide-latent `frame_idx=0`、
  `body_swap` prompt 含 `{details}`、`ManualSigmas` 6 步（turbo on）／`BasicScheduler` 自訂步數或 turbo off、
  `auto_details` TextGenerateV2 鏈、
  自訂 LoRA／解析度／seed）、`parse_face_resources`＋`_mode_availability`（缺 swap_lora／AddGuide 令
  `modes.character_swap.available=false`，refine/swap 不受影響）、`score_identity_arcface` runner、
  `qa_identity.py` 分層統計／SSIM 判 PASS/FAIL／contrast 缺失明確 reason／缺失 clear skip、status API、job 驗證、
  完整 mock ComfyUI pipeline（單一 prompt、guide padding、shots timeline、音軌 remux＋trim `max_frames`、
  output metadata＋QA marker、QA pass）、
  identity fail／source SSIM fail／identity unavailable `incomplete` + metadata marker／trim 後幀數不符 fail、
  submit error／no output／unreachable／cancel 路徑、源片／參考圖上傳與檔名 sanitize、錯誤路徑（絕對路徑／`..`／drive letter／
  非法字元）builder 拒絕、upload 400 失敗路徑、**真 ffmpeg 回歸（107→105 幀 trim 後音軌保持 ~4.45s 唔會短過源片 20ms）**；
  其餘 mock HTTP／fake media，不佔 GPU（真 ffmpeg 測試在 CI 有 ffmpeg 時執行，冇就 skip）。
- 限制：官方 workflow 屬 experimental，長片／遮擋／快動作可能 drift；多臉只評最大臉；
  `qa_identity.py` 為 CPU 全幀評分（105 幀約十數秒），helper Python 需 `cv2`＋`numpy`＋`onnxruntime`；
  QA 為 gate v2 子集（無 flicker／時序 dropout／VLM advisory；需要時外部跑獨立 gate）；`details` 質素直接影響相似度，
  建議用 VLM 或人寫頭到腳外觀；`character_swap` 成片會換髮型／衣著／身形（官方定位 body_swap），背景亦可能重繪。
- 待跟進（follow-up）：① reference 前處理同官方唔同（官方 ref→BiRefNetRMBG 灰底＋0.5MP resize；本版同 G6 直接餵原圖＋
  `ref_image_size=match`），可加可選去背／放大旗標方便 shot1 小臉調優；② `auto_details` 未在 create_job 預檢
  `TextGenerateV2`／`StringConcatenate` 節點與 prompt CLIP 模型（缺時要等 ComfyUI submit 400，建議 submit 前檢查）；
  ③ gate v2 的 flicker／連續掉臉時序檢查未搬入 `qa_identity.py`；④ 長片可考慮接官方 `MiniMaxH3ContextWindows(124)`
  分段處理（現以幀數／像素上限先擋）。
- 許可：`minimax_h3_character_swap_v1.1_ref2va_fro.safetensors`（BFS Character Swap License，商用前請核對條款）；
  InsightFace `buffalo_l`（ArcFace）非商用，只作內部 QA 閘門，權重不隨 repo 發布；其餘模型許可見 §9。
