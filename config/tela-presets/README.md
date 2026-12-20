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
