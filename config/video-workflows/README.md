# ComfyUI 視頻工作流模板（SingularityV3）

本目錄放置 `backend/app/comfyui_video` 使用的 ComfyUI API 格式視頻工作流模板；與 `config/image-presets/`（生圖）、`config/tela-presets/`（tela serve）並列。

| 檔案 | 說明 |
| --- | --- |
| `singularityv3.json` | SingularityV3（MiniMax H3 TimelineDirector）9 節點工作流、預設參數、模型清單、解析度檔與參數說明 |

## `singularityv3.json` 重點

- **9 個節點**：`1 UNETLoader`、`2 CLIPLoader`、`3 VAELoader`（video）、`8 VAELoader`（audio）、`9 BasicScheduler`、`11 MiniMaxH3TimelinePlanner`、`13 KSamplerSelect`、`29 SaveVideo`、`30 MiniMaxH3FiniteSegmentVideoSampler`（custom node：`Songssx/ComfyUI-MiniMaxH3-TimelineDirector`）。
- **預設模型**：`unet_name=Sulphur3_10ErosMax_SingularityV2_TriPRISM_TurboFusion_realism_int8_convrot.safetensors`、`clip_name=qwen3vl_32b_minimax_h3_int8_convrot.safetensors`、`video_vae=minimax_h3_video_vae_fp16.safetensors`、`audio_vae=minimax_h3_audio_vae_fp32.safetensors`、SelfLift `second_pass_model=minimax_h3_latent_upscaler_3d_bf16.safetensors`（`second_pass_high_steps=2`）。其他 SingularityV3 模型可用請求 `unet_name` 覆寫（模板 `models` 預設空）。
- **TimelinePlanner 2 段**：`defaults.segments=[{start_frame:0,end_frame:192},{start_frame:187,end_frame:396}]`（重疊 5 幀；24fps → 396 幀 / 16.5s；`generation_seconds=(396-187)/24≈8.7083`、`selection.start=187/24`）。
- **解析度檔**：`landscape_16_9`（1920×1088）、`portrait_9_16`（1088×1920）、`square_1_1`（1088×1088）、`landscape_16_9_720`（1280×720）；亦可用 `width`/`height` 自訂（對齊 16）。
- **參考圖**：節點 `11` 的 `timeline_data.images[0].file` 用 ComfyUI `input/` 相對路徑（預設子目錄 `minimax_h3_timeline_director`）；API 上傳參考圖時自動放入該子目錄。

## 參數化

`backend/app/comfyui_video/template.py` 的 `build_workflow(template, params, input_image=...)` 會複製 `workflow` 骨架並覆寫節點參數：

- `prompt`（同一提示詞套用所有段）或 `segment_prompts[]`（每段獨立，數量須等於段數）。
- `seed`（0..2^32-1）、`input_image`（library_asset id）或 `input_image_name`（已在 ComfyUI input 的檔案）。
- `resolution` 或 `width`+`height`、`segment_count`（1..8；2 段維持預設 `[0–192]/[187–396]`；其他段數按 396 幀平均切分＋`overlap_frames` 重疊）、`fps`。
- 模型名、`steps`／`denoise`／`scheduler`／`sampler`、`second_pass`／`second_pass_model`／`second_pass_high_steps`、`video_audio_enabled`／`continue_audio_latent`／`ref_image_size`、`filename_prefix`。

## 覆寫模板

- 搜尋順序：repo `config/video-workflows/` → `<data_root>/config/video-workflows/` → `TELA_VIDEO_WORKFLOW_DIR`；`list_templates()` 與 `load_template()` 一致以最後目錄覆寫前面同名 `id`（env 目錄最高優先，其次 `<data_root>`，最後 repo）。
- 新增模板：複製 `singularityv3.json`，改 `id`（`^[a-z0-9][a-z0-9._-]{0,63}$`）、`name`、`defaults`、`resolutions`、`workflow`、`notes`，請求時帶 `template`。

> 模板與文件只使用環境變數／相對路徑；不要把主機內部絕對路徑或帳密寫進 repo。完整 API／GPU lease／ComfyUI 起停策略見 [`docs/COMFYUI_VIDEO_GENERATION.md`](../../docs/COMFYUI_VIDEO_GENERATION.md)。
