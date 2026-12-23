# tela image presets

ComfyUI 图像生成预设（API 格式工作流模板 + 默认参数 + 分辨率档）。后端
`app.image_api.presets` 会依次读取：

1. `TELA_IMAGE_PRESETS_DIR` 指定的目录；
2. repo 的 `config/image-presets/`（本目录）；
3. `<data_root>/config/image-presets/`；
4. 若都找不到，使用内建的同名预设（便于只部署 backend 的环境）。

| 文件 | 工作流 | 默认 checkpoint | 默认分辨率 |
| --- | --- | --- | --- |
| `krea2-white-marble-t2i.json` | Krea2 白玉 AIO 文生图 | `Krea2-turbo-White_Marble-AIO_V1_FP8.safetensors` | 1088×1920（9:16） |

> 默认 LoRA 设为 gpu-host 已安装的 `krea2\breast_size_v2_krea2_loraholic.safetensors`
>（Windows 分隔符）。若主机有原工作流的 `KREA2-胸部滑块.safetensors`，可在 UI 改选或改
> `defaults.lora_name`；前端在 `/object_info` 列表不含所選 LoRA 时会自动改为「不使用 LoRA」。
> seed 统一范围 `0..2**32-1`（SeedVR2VideoUpscaler 的 seed 上限）。

预设字段：

- `defaults`：checkpoint、LoRA 名/权重、正负提示词、宽高/分辨率档、steps、cfg、sampler、
  scheduler、denoise、batch_size、SeedVR2 放大、LayerColor/LayerFilter 后期、sage_attention、
  filename_prefix。
- `resolutions`：前端「尺寸／分辨率档」下拉选项（id / label / width / height）。
- `upscale_resolutions`：SeedVR2 目标分辨率快捷选项。

新增预设时复制本目录的 JSON 并修改 `id` 即可；`GET /api/v1/images/presets` 会列出全部预设。
