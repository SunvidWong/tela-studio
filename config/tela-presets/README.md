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

## Default-preset v1.3 checkpoint and 2D Image VAE — downloaded and verified (2026-12-22 evening)

`tools\tela\presets\default.txt` (tela-installed, not in this repo) points at
`Minimax-h3_Singularity_ref2va_Pruned_v1.3_int8.safetensors`. As of 2026-12-22
evening (owner approved the download) both previously missing files are on
gpu-host, size- and SHA-256-verified, and load-tested:

| File | Location on gpu-host | Size | SHA-256 (verified) | License |
| --- | --- | --- | --- | --- |
| `Minimax-h3_Singularity_ref2va_Pruned_v1.3_int8.safetensors` | `models\h3\diffusion_models\` | 20,967,647,456 B | `412a7b126595a958964193f3b42513d7cf2df4196ef04223a0f05e3622949cce` | apache-2.0 tag (`WarmBloodAban/Minimax-h3_Singularity`; also follow base `MiniMaxAI/MiniMax-H3` terms) |
| `minimax_h3_image_vae_fp16.safetensors` | `models\h3\vae\` | 1,168,505,312 B | `d80e9c2e5cfc9844869961ff5a58c9a9e52182df6bfb30b26018dd7f348721af` | other: `minimax-h3-image-community-license-agreement` (`Comfy-Org/MiniMax-H3-Image`) |

Downloaded via `hf-mirror.com` (direct `huggingface.co` is unreachable from
gpu-host). Verification results: `tela doctor --json` now lists 5 checkpoints
(incl. v1.3) and 3 VAEs (incl. the 2D Image VAE), `missing_components=[]`;
header preflight shows v1.3 is a **50-block tela layout** (932 tensors,
`adaln_t_table` present, no `time_embedder`, family `h3-tela`); isolated-port
`--vram-budget 24gb` serve smoke on 18767 reached **ready in 46.6s with
21.0 GB resident (50/50 blocks)**. Note: Strata is resident on GPU0 (~45 GB),
so the default preset's full stack OOMs under the auto budget — pass
`--vram-budget` (24gb worked) or free Strata first. `default.txt` itself stays
unchanged; Ollie production keeps using `m0-fasth3-8step-3dsrx.txt`.

The preflight/serve commands used are documented in
`docs/TELA_DEFAULT_PRESET_V13_IMAGE_VAE_REPORT.md` §6 (full investigation and
download log there too).

See `docs/TELA_FASTH3_PRESET_RECIPE.md` for the preset-field / ComfyUI
SigmaShift + beta + euler + 8-step mapping and the data-URI constraints.
