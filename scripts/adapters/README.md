# Audio adapter CLI bridges (`TELA_<CAP>_CMD`)

Two small standalone CLIs that follow the Tela command-adapter contract
(`backend/app/audio_api/command_adapters.py`) so the default-mock audio API can
run real local models on gpu-host:

| Script | Capabilities | Backing model |
| --- | --- | --- |
| `comfyui_audio.py` | `music`, `sfx` (and `tts` / `voice_design` when the ComfyUI node works) | ComfyUI 0.48.0 HTTP API: **MiniMax Music 3** (`UNETLoader` + `MiniMaxMusic3TextEncode` + `KSampler` + `VAEDecodeAudio`) and **MOSS-SoundEffect v2.0** (`tts_audio_suite` `MossSoundEffectV2EngineNode` + `UnifiedSoundEffectsNode`) |
| `qwen3_tts_local.py` | `tts`, `voice_design` | **Qwen3-TTS 12Hz 1.7B VoiceDesign** via the `qwen_tts` implementation bundled in `tts_audio_suite\engines\qwen3_tts\impl`, run with the suite's legacy Transformers 4 runtime |

Real-run results, exact gpu-host paths and the env templates are documented
in [`docs/AUDIO_REAL_RUN.md`](../../docs/AUDIO_REAL_RUN.md).

## Contract

The Tela command adapter writes `request.json` and sets:

- `TELA_ADAPTER_CAPABILITY` (`music` / `sfx` / `tts` / `voice_design`)
- `TELA_ADAPTER_REQUEST_JSON`, `TELA_ADAPTER_OUT_PATH`, `TELA_ADAPTER_OUT_DIR`

Both scripts accept `--out-path` / `--request-json` / `--capability` (falling
back to those env vars), write `out<ext>` (default `.wav`) plus
`out<ext>.json` sidecar (`duration_sec`, `request_id`, `model_snapshot`,
`usage`, `metadata`), print one JSON summary line and exit non-zero on failure.
Only the standard library is used; ffmpeg is called to transcode FLAC/MP3 to
WAV when needed.

## Command templates (JSON argv, never through a shell)

```powershell
$qwen_runtime = "<comfyui-root>\ComfyUI-Installs\ComfyUI\ComfyUI\custom_nodes\tts_audio_suite\runtimes\shared_legacy_t4\Scripts\python.exe"
$py = "<tela-root>\app\.venv\Scripts\python.exe"

$env:TELA_MUSIC_CMD = '["' + $py + '","<tela-root>\app\scripts\adapters\comfyui_audio.py","--out-path","{out_path}","--capability","music","--server","http://127.0.0.1:18788"]'
$env:TELA_SFX_CMD   = '["' + $py + '","<tela-root>\app\scripts\adapters\comfyui_audio.py","--out-path","{out_path}","--capability","sfx","--server","http://127.0.0.1:18788"]'
$env:TELA_TTS_CMD   = '["' + $qwen_runtime + '","<tela-root>\app\scripts\adapters\qwen3_tts_local.py","--out-path","{out_path}","--capability","tts"]'
$env:TELA_VOICE_DESIGN_CMD = '["' + $qwen_runtime + '","<tela-root>\app\scripts\adapters\qwen3_tts_local.py","--out-path","{out_path}","--capability","voice_design"]'

$env:TELA_AUDIO_ADAPTER_MODE = "command"
$env:TELA_AUDIO_CMD_TIMEOUT = "1800"
$env:TELA_MUSIC_CMD_TIMEOUT = "1800"
$env:TELA_SFX_CMD_TIMEOUT = "1800"
$env:TELA_TTS_CMD_TIMEOUT = "600"
$env:TELA_VOICE_DESIGN_CMD_TIMEOUT = "600"
```

`TELA_MUSIC_CMD_TIMEOUT` etc. are per-capability overrides of
`TELA_AUDIO_CMD_TIMEOUT`. Local models need generous timeouts: first MOSS run
includes a ~10 minute `torch.compile`, first music run loads ~13.6 GB of
weights, and each Qwen3-TTS line reloads ~4 GB.

## Environment (both scripts)

| Variable | Default | Notes |
| --- | --- | --- |
| `TELA_COMFYUI_URL` | `http://127.0.0.1:8188` | ComfyUI base URL (`/prompt`, `/history`, `/view`) |
| `TELA_COMFYUI_TIMEOUT` | `1500` | Wait budget for one prompt (seconds) |
| `TELA_FFMPEG` | auto (`PATH`, `<tela-root>\tools\ffmpeg\bin\ffmpeg.exe`) | FLAC/MP3/Opus → WAV transcode |
| `TELA_COMFYUI_SEED` | random (music/SFX) / `12345` (TTS) | TTS keeps one seed so every line uses the same designed voice |
| `TELA_COMFYUI_MUSIC_UNET` / `_CLIP` / `_VAE` | `H3\minimax_music3_dit_fp16.safetensors` / `minimax_music3_text_encoder_pruned_int8_convrot.safetensors` / `minimax_music3_dav.safetensors` | MiniMax Music 3 files |
| `TELA_COMFYUI_MUSIC_STEPS` / `_CFG` | `30` / `1.7` | KSampler steps and cfg scale |
| `TELA_COMFYUI_SFX_MODEL` / `_STEPS` / `_CFG` / `_SIGMA_SHIFT` | `MOSS-SoundEffect-v2.0` / `100` / `4.0` / `5.0` | MOSS-SoundEffect v2 (`steps=50` is a good smoke value) |
| `TELA_COMFYUI_TTS_MODEL_VARIANT` | `local:Qwen3-TTS-12Hz-1.7B-VoiceDesign` | Qwen3-TTS checkpoint id |
| `TELA_COMFYUI_TTS_RUNTIME_MODE` | `shared` | `shared` / `main` / `dedicated` (ComfyUI node only) |
| `TELA_QWEN_TTS_MODEL_DIR` | `<comfyui-root>\ComfyUI-Shared\models\TTS\qwen3_tts\Qwen3-TTS-12Hz-1.7B-VoiceDesign` | Qwen3-TTS model directory |
| `TELA_QWEN_TTS_IMPL_DIR` | `...\tts_audio_suite\engines\qwen3_tts\impl` | Directory containing the bundled `qwen_tts` package |
| `TELA_QWEN_TTS_VOICE_INSTRUCTION` | neutral clear voice | Voice description for `tts` (e.g. Ollie's child voice) |
| `TELA_QWEN_TTS_DESIGN_TEXT` | `Hello! This is a voice design preview. Let's tell a story together.` | Sentence spoken by `voice_design` |
| `TELA_QWEN_TTS_SEED` | `12345` | Fixed seed per voice (same voice across lines) |
| `TELA_QWEN_TTS_DEVICE` / `_DTYPE` / `_MAX_NEW_TOKENS` | `cuda:0` / `bfloat16` / `2048` | Qwen3-TTS generation settings |

## Known limitations

- `qwen3_tts_local.py` loads the model per invocation (~8.5s); a resident
  worker/HTTP service is the next step for multi-line dubbing.
- ComfyUI must be running on the configured URL; start it on an isolated port
  (e.g. `18788`) and stop it afterwards. Never bind 8765/17860/11434/8000.
- On gpu-host the ComfyUI `tts_audio_suite` Qwen3-TTS isolated runtime worker
  crashes (`No module named 'utils.runtimes'; 'utils' is not a package`,
  shadowed by sibling custom nodes' `utils.py` on `PYTHONPATH`), which is why
  TTS goes through `qwen3_tts_local.py`. `comfyui_audio.py --capability tts`
  remains available once that upstream bug is fixed.
- ComfyUI `SaveAudioAdvanced` only writes `flac`/`mp3`/`opus`; the bridge
  transcodes to WAV with ffmpeg and fails clearly if ffmpeg is missing.
- First MOSS-SoundEffect v2 run triggers `torch.compile` (~11 minutes on
  gpu-host); later runs reuse the cache (~40s for 4s audio at 50 steps).
