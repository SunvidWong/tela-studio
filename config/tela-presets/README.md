# tela presets (repo copy)

Canonical copies of the `<tela-root>\config\tela-presets\` presets:

| File | Checkpoint | LoRA | Status with tela 0.5.20 |
| --- | --- | --- | --- |
| `m0-fl2va-pruned-int8.txt` | `minimax_h3_fl2va_pruned_int8_convrot.safetensors` | `none` | Works (932 tensors, tela layout) |
| `m0-ref2va-pruned-int8.txt` | `minimax_h3_ref2va_pruned_int8_convrot.safetensors` | `pika_h3_flex_ref2va_v1_bf16.safetensors:1` | Works for Ref2VA (932 tensors, `adaln_t_table`, tela layout) |

`m0-singularity-ref2va-v2.txt` (host only) points at
`Minimax-h3_Singularity_ref2va_v2_int8.safetensors`, which is a different H3
family (1035 tensors with `model.diffusion_model.time_embedder` / full-width
adaLN, no `adaln_t_table`). `tela serve` 0.5.20 exits 1 on it
(`no tensor model.diffusion_model.adaln_t_table`). Run the preflight before
starting serve:

```sh
python -m app.engine.tela_preflight --preset config/tela-presets/m0-ref2va-pruned-int8.txt --models <models/h3>
# or gate `tela serve` directly:
python -m app.engine.tela_preflight --serve --preset <preset.txt> --listen 127.0.0.1:8765
```

`fastvideo_fasth3_trim_8step_int8_convrot.safetensors` (FastH3 8-step trim,
18.9 GB) is a **42-block trim** checkpoint (`blocks.0..41`); tela 0.5.20
loads H3 as **50 blocks** (`blocks.0..49`) and fails with
`no tensor blocks.42`, sometimes hanging in loading. It is not supported by
tela 0.5.20 (no trim/block-count flag); the preflight now detects it from the
safetensors header and fails fast with `trim_checkpoint_unsupported` before
serve is spawned. The real file on gpu-host was header-checked on 2026-12-21
(header 97,720 bytes, 930 tensors, 42 main blocks `0..41`, `adaln_t_table`
present) and maps to `trim_checkpoint_unsupported` with `block_count=42`,
`missing_block=42`. Serve preflight is fail-open for unreadable/corrupt/`.gguf`
headers, missing files, invalid presets and unknown model families (the
engine reports those); set `TELA_SERVE_PREFLIGHT=0` to disable the gate as an
escape hatch. Use a 50-block checkpoint such as
`minimax_h3_fl2va_pruned_int8_convrot.safetensors` or
`minimax_h3_ref2va_pruned_int8_convrot.safetensors` instead. For the
production 3dsrx LoRA, a tela-compatible preset can be:

```ini
checkpoint=minimax_h3_fl2va_pruned_int8_convrot.safetensors
lora=3dsrx_3d_animation_style_h3.safetensors:1
spark=on
```

## Missing default-preset v1.3 checkpoint and 2D Image VAE (2026-12-22)

`tools\tela\presets\default.txt` (tela-installed, not in this repo) still
points at `Minimax-h3_Singularity_ref2va_Pruned_v1.3_int8.safetensors`, which is
not present on gpu-host (nor is any 2D Image VAE). We keep `default.txt`
unchanged; Ollie production uses the separate P: preset
`m0-fasth3-8step-3dsrx.txt`. Use `m0-ref2va-pruned-int8.txt` or
`m0-fl2va-pruned-int8.txt` instead.

| Missing file | Size | Hugging Face source | SHA-256 (LFS) | License |
| --- | --- | --- | --- | --- |
| `Minimax-h3_Singularity_ref2va_Pruned_v1.3_int8.safetensors` -> `models\h3\diffusion_models\` | 20,967,647,456 B | `WarmBloodAban/Minimax-h3_Singularity` (base `MiniMaxAI/MiniMax-H3`; FenomAI mirror) | `412a7b126595a958964193f3b42513d7cf2df4196ef04223a0f05e3622949cce` | apache-2.0 tag (also follow base model terms) |
| `minimax_h3_image_vae_fp16.safetensors` -> `models\h3\vae\` | 1,168,505,312 B | `Comfy-Org/MiniMax-H3-Image` (`vae/...`) | `d80e9c2e5cfc9844869961ff5a58c9a9e52182df6bfb30b26018dd7f348721af` | other: `minimax-h3-image-community-license-agreement` |

After downloading, verify the size/SHA-256, run
`python -m app.engine.tela_preflight --preset '<tela-root>\tools\tela\presets\default.txt' --models '<tela-root>\models\h3'`
and then an isolated-port `tela serve` smoke test (not 8765/17860). The v1.3
file has not been tested with tela 0.5.20 (50-block layout) yet. Full
investigation: `docs/TELA_DEFAULT_PRESET_V13_IMAGE_VAE_REPORT.md`.

See `docs/TELA_FASTH3_PRESET_RECIPE.md` for the preset-field / ComfyUI
SigmaShift + beta + euler + 8-step mapping and the data-URI constraints.
