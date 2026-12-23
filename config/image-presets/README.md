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

预设字段：

- `defaults`：checkpoint、LoRA 名/权重、正负提示词、宽高/分辨率档、steps、cfg、sampler、
  scheduler、denoise、batch_size、SeedVR2 放大、LayerColor/LayerFilter 后期、sage_attention、
  filename_prefix。
- `resolutions`：前端「尺寸／分辨率档」下拉选项（id / label / width / height）。
- `upscale_resolutions`：SeedVR2 目标分辨率快捷选项。

新增预设时复制本目录的 JSON 并修改 `id` 即可；`GET /api/v1/images/presets` 会列出全部预设。
