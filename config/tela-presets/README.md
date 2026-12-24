# tela presets (repo copy)

Canonical copies of the tela preset files used by Tela Studio. The actual
model checkpoints and VAEs are not included in this repository; point
`--models` (or `TELA_MODELS`) at your local model directory.

| File | Checkpoint | LoRA | Notes with tela 0.5.20 |
| --- | --- | --- | --- |
| `m0-fl2va-pruned-int8.txt` | `minimax_h3_fl2va_pruned_int8_convrot.safetensors` | `none` | Works (932 tensors, tela layout) |
| `m0-ref2va-pruned-int8.txt` | `minimax_h3_ref2va_pruned_int8_convrot.safetensors` | `pika_h3_flex_ref2va_v1_bf16.safetensors:1` | Works for Ref2VA (932 tensors, `adaln_t_table`, tela layout) |

`m0-singularity-ref2va-v2.txt` points at
`Minimax-h3_Singularity_ref2va_v2_int8.safetensors`, a different H3 family
(1035 tensors with `model.diffusion_model.time_embedder` / full-width adaLN,
no `adaln_t_table`). `tela serve` 0.5.20 exits 1 on it
(`no tensor model.diffusion_model.adaln_t_table`). Run the preflight before
starting serve:

```sh
python -m app.engine.tela_preflight --preset config/tela-presets/m0-ref2va-pruned-int8.txt --models <models/h3>
# or gate `tela serve` directly:
python -m app.engine.tela_preflight --serve --preset <preset.txt> --listen 127.0.0.1:8765
```

`fastvideo_fasth3_trim_8step_int8_convrot.safetensors` (FastH3 8-step trim)
is a **42-block trim** checkpoint (`blocks.0..41`); tela 0.5.20 loads H3 as
**50 blocks** (`blocks.0..49`) and fails with `no tensor blocks.42`,
sometimes hanging in loading. It is not supported by tela 0.5.20 (no
trim/block-count flag); the preflight detects it from the safetensors header
and fails fast with `trim_checkpoint_unsupported` before serve is spawned.
Serve preflight is fail-open for unreadable/corrupt/`.gguf` headers, missing
files, invalid presets and unknown model families (the engine reports those);
set `TELA_SERVE_PREFLIGHT=0` to disable the gate as an escape hatch. Use a
50-block checkpoint such as
`minimax_h3_fl2va_pruned_int8_convrot.safetensors` or
`minimax_h3_ref2va_pruned_int8_convrot.safetensors` instead. Example preset:

```ini
checkpoint=minimax_h3_fl2va_pruned_int8_convrot.safetensors
lora=3dsrx_3d_animation_style_h3.safetensors:1
spark=on
```

## Default preset v1.3 checkpoint and 2D Image VAE

tela's installed `presets/default.txt` may point at
`Minimax-h3_Singularity_ref2va_Pruned_v1.3_int8.safetensors` and a 2D Image
VAE (`minimax_h3_image_vae_fp16.safetensors`). These are optional model files
not shipped with this repository; install them from their upstream model
repositories and follow their respective licenses. Verify with:

```sh
tela doctor --json
python -m app.engine.tela_preflight --preset <your-preset.txt> --models <models/h3>
```

The preflight/serve behavior is also described in
[`docs/TELA_FASTH3_PRESET_RECIPE.md`](../../docs/TELA_FASTH3_PRESET_RECIPE.md)
and [`docs/TELA_SERVE_AND_ERRORS.md`](../../docs/TELA_SERVE_AND_ERRORS.md).
