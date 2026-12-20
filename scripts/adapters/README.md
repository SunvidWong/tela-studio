# Audio adapter CLI bridges (`TELA_<CAP>_CMD`)

Two standalone CLIs that follow the Tela command-adapter contract
(`backend/app/audio_api/command_adapters.py`) so the default-mock audio API can
run real local models on gpu-host:

| Script | Capabilities | Backing model |
| --- | --- | --- |
| `comfyui_audio.py` | `music`, `sfx` (experimental / unverified: `tts`, `voice_design` — blocked by the upstream `tts_audio_suite` worker bug, see below) | ComfyUI 0.48.0 HTTP API: **MiniMax Music 3** (`UNETLoader` + `MiniMaxMusic3TextEncode` + `KSampler` + `VAEDecodeAudio`) and **MOSS-SoundEffect v2.0** (`tts_audio_suite` `MossSoundEffectV2EngineNode` + `UnifiedSoundEffectsNode`) |
| `qwen3_tts_local.py` | `tts`, `voice_design` | **Qwen3-TTS 12Hz 1.7B VoiceDesign** via the `qwen_tts` implementation bundled in `tts_audio_suite` v5.8.3 (`engines/qwen3_tts/impl`), run with the suite's legacy Transformers 4 runtime |

Real-run results, exact gpu-host paths and the env templates are documented
in [`docs/AUDIO_REAL_RUN.md`](../../docs/AUDIO_REAL_RUN.md).

## Contract

The Tela command adapter writes `request.json`, sets `TELA_ADAPTER_TIMEOUT`
(the adapter's own timeout in seconds) and these variables:

- `TELA_ADAPTER_CAPABILITY` (`music` / `sfx` / `tts` / `voice_design`)
- `TELA_ADAPTER_REQUEST_JSON`, `TELA_ADAPTER_OUT_PATH`, `TELA_ADAPTER_OUT_DIR`

Both scripts accept `--out-path` / `--request-json` / `--capability` (falling
back to those env vars), write `out<ext>` (default `.wav`) plus
`out<ext>.json` sidecar (`duration_sec`, `request_id`, `model_snapshot`,
`usage`, `metadata`), print one JSON summary line and exit non-zero on failure:

| Exit code | Meaning |
| --- | --- |
| `0` | success |
| `2` | request / configuration error (missing request, bad voice map, non-loopback server, bad env number) |
| `3` | ComfyUI / model generation error (unreachable, HTTP error, prompt failed, wait timeout) |
| `4` | audio output error (download/transcode failure, ffmpeg timeout, unreadable WAV) |

Only the standard library is used; ffmpeg (default timeout 300s,
`TELA_FFMPEG_TIMEOUT`) transcodes FLAC/MP3 to WAV when needed.

## Command templates (JSON argv, never through a shell)

```powershell
. <tela-root>\scripts\windows\env.ps1 -Quiet   # TMP/HF_HOME/CUDA_CACHE_PATH/... on P:

$qwen_runtime = "<comfyui-root>\ComfyUI-Installs\ComfyUI\ComfyUI\custom_nodes\tts_audio_suite\runtimes\shared_legacy_t4\Scripts\python.exe"
$py = "<tela-root>\app\.venv\Scripts\python.exe"

$env:TELA_MUSIC_CMD = '["' + $py + '","<tela-root>\app\scripts\adapters\comfyui_audio.py","--out-path","{out_path}","--capability","music","--server","http://127.0.0.1:18788"]'
$env:TELA_SFX_CMD   = '["' + $py + '","<tela-root>\app\scripts\adapters\comfyui_audio.py","--out-path","{out_path}","--capability","sfx","--server","http://127.0.0.1:18788"]'
$env:TELA_TTS_CMD   = '["' + $qwen_runtime + '","<tela-root>\app\scripts\adapters\qwen3_tts_local.py","--out-path","{out_path}","--capability","tts"]'
$env:TELA_VOICE_DESIGN_CMD = '["' + $qwen_runtime + '","<tela-root>\app\scripts\adapters\qwen3_tts_local.py","--out-path","{out_path}","--capability","voice_design"]'

$env:TELA_AUDIO_ADAPTER_MODE = "command"
# Provenance labels (otherwise assets record the W5 defaults command-ace-step / ace-step-1.5)
$env:TELA_MUSIC_PROVIDER = "command-comfyui-minimax"
$env:TELA_MUSIC_MODEL = "minimax-music-3"
$env:TELA_SFX_PROVIDER = "command-comfyui-moss-sfx"
$env:TELA_SFX_MODEL = "moss-soundeffect-v2"
$env:TELA_TTS_PROVIDER = "command-qwen3-tts-local"
$env:TELA_TTS_MODEL = "qwen3-tts-1.7b-voicedesign"
$env:TELA_VOICE_DESIGN_PROVIDER = "command-qwen3-tts-local"
$env:TELA_VOICE_DESIGN_MODEL = "qwen3-tts-1.7b-voicedesign"

# Per-character voices (JSON file or inline JSON; see "Voice map" below)
$env:TELA_QWEN_TTS_VOICE_MAP = "<tela-root>\config\voice-map.json"

# Timeouts: TELA_<CAP>_CMD_TIMEOUT must exceed the bridge wait budget + download/transcode.
# The bridge clamps its wait to TELA_ADAPTER_TIMEOUT - 30s, so leaving CMD_TIMEOUT
# at >= bridge timeout + 30s guarantees the bridge can cancel the ComfyUI prompt itself.
$env:TELA_AUDIO_CMD_TIMEOUT = "1800"
$env:TELA_MUSIC_CMD_TIMEOUT = "1800"
$env:TELA_SFX_CMD_TIMEOUT = "1800"
$env:TELA_TTS_CMD_TIMEOUT = "600"
$env:TELA_VOICE_DESIGN_CMD_TIMEOUT = "600"
$env:TELA_COMFYUI_TIMEOUT = "1500"
$env:TELA_COMFYUI_SFX_STEPS = "50"      # official default 100; 50 is a good smoke value
```

## Voice map (P1-1: `voice_id` / `speaker` really select a voice)

`CommandTTSProvider` only forwards `text`, `voice_id`, `language`, `index`,
`speaker`, `target_duration_sec`, `speed`, `audio_format` (no voice-card
description).  To make `voice_map={"ollie": voice_id, ...}` select different
voices per character, configure a voice map:

```json
{
  "voice_ollie": {
    "instruction": "A bright, clear young boy's voice, about eight years old, friendly and playful, close and front-centered to the microphone, crisp English articulation, natural cheerful pace.",
    "seed": 12345,
    "language": "en"
  },
  "narrator": {
    "instruction": "A warm, calm adult narrator voice, deep and resonant, clear neutral English.",
    "seed": 54321
  }
}
```

- `TELA_QWEN_TTS_VOICE_MAP` (or `TELA_TTS_VOICE_MAP`) / `--voice-map` for
  `qwen3_tts_local.py`; `TELA_COMFYUI_TTS_VOICE_MAP` (or `TELA_TTS_VOICE_MAP`)
  for `comfyui_audio.py`. Value can be a JSON file path or inline JSON.
- Resolution order for `tts`: `voice_id` key → `speaker` key → global default
  (`--voice-instruction` / `TELA_QWEN_TTS_VOICE_INSTRUCTION` /
  `TELA_TTS_VOICE_INSTRUCTION` / built-in clear neutral voice). Entry keys are
  `instruction`, `seed` (positive int), optional `language`.
- Whenever `voice_id` or `speaker` is present but the map is missing/does not
  match, a warning is printed to stderr and recorded in the sidecar
  (`metadata.voice_warning`) together with `voice_resolved_by`
  (`voice_id` / `speaker` / `default`). `/voices:design` cards are **not**
  read automatically (the command adapter does not pass voice-card
  descriptions); keep the voice map in sync with the designed voice cards.
- Cross-sentence timbre consistency is not objectively verified: a fixed
  seed/instruction reproduces the same line deterministically, but VoiceDesign
  samples each sentence independently. Treat multi-sentence voice identity as a
  subjective check until a speaker-embedding similarity check is added.

## ComfyUI safety and cleanup

- **Loopback only**: `TELA_COMFYUI_URL` / `--server` must be `127.0.0.1`,
  `localhost` or `::1`; any other host is rejected before any request is sent.
  Set `TELA_COMFYUI_ALLOW_REMOTE=1` (or `TELA_AUDIO_ALLOW_ONLINE=1`) to opt in
  to remote ComfyUI endpoints.
- **Cancel on timeout / interrupt**: the bridge bounds its wait by
  `min(TELA_COMFYUI_TIMEOUT, TELA_ADAPTER_TIMEOUT - 30s)` so it times out before
  Tela kills the process tree. On timeout, error, SIGTERM/SIGINT/SIGBREAK or
  KeyboardInterrupt after submit it calls ComfyUI
  `POST /api/jobs/{prompt_id}/cancel` (fallback: `POST /queue {"delete": [...]}`
  + targeted `POST /interrupt {"prompt_id": ...}`), and writes the outcome to
  `<run_dir>/comfyui_prompt.json` (`status`: `running` / `succeeded` /
  `cancelled` / `failed`). A hard `TerminateJobObject` kill from Tela cannot be
  intercepted; the 30s margin exists to avoid that.
- **Output accumulation**: ComfyUI keeps every generated `audio/tela-*.flac`
  under its output directory (there is no delete API for output files). Point
  ComfyUI's `--output-directory` at a temp directory (e.g.
  `<tela-root>\temp\comfy-output`) and prune it periodically.
- **C: hygiene**: start ComfyUI with `TMP/TEMP` and
  `TORCHINDUCTOR_CACHE_DIR` on P: (see docs/AUDIO_REAL_RUN.md §2.1) so
  TorchInductor/torch caches do not land under `C:\Users\...\AppData\Local\Temp`.

## Environment (both scripts)

| Variable | Default | Notes |
| --- | --- | --- |
| `TELA_COMFYUI_URL` | `http://127.0.0.1:8188` | Loopback only unless `TELA_COMFYUI_ALLOW_REMOTE=1` |
| `TELA_COMFYUI_ALLOW_REMOTE` | off | Opt in to non-loopback ComfyUI host (`TELA_AUDIO_ALLOW_ONLINE` alias) |
| `TELA_COMFYUI_TIMEOUT` | `1500` | Wait budget for one prompt (seconds); clamped by `TELA_ADAPTER_TIMEOUT - 30s` |
| `TELA_FFMPEG` | auto (`PATH`, `<tela-root>\tools\ffmpeg\bin\ffmpeg.exe`) | FLAC/MP3/Opus → WAV transcode |
| `TELA_FFMPEG_TIMEOUT` | `300` | ffmpeg transcode timeout in seconds |
| `TELA_COMFYUI_SEED` | random (music/SFX) / `12345` (TTS) | Fixed seed for reproducibility; voice map entries override per voice |
| `TELA_COMFYUI_MUSIC_UNET` / `_CLIP` / `_VAE` | `H3\minimax_music3_dit_fp16.safetensors` / `minimax_music3_text_encoder_pruned_int8_convrot.safetensors` / `minimax_music3_dav.safetensors` | MiniMax Music 3 files |
| `TELA_COMFYUI_MUSIC_STEPS` / `_CFG` | `30` / `1.7` | KSampler steps and cfg scale |
| `TELA_COMFYUI_SFX_MODEL` / `_STEPS` / `_CFG` / `_SIGMA_SHIFT` | `MOSS-SoundEffect-v2.0` / `100` / `4.0` / `5.0` | MOSS-SoundEffect v2 (`steps=50` is a good smoke value) |
| `TELA_COMFYUI_TTS_MODEL_VARIANT` | `local:Qwen3-TTS-12Hz-1.7B-VoiceDesign` | Qwen3-TTS checkpoint id (experimental path only) |
| `TELA_COMFYUI_TTS_RUNTIME_MODE` | `shared` | `shared` / `main` / `dedicated` (ComfyUI node only) |
| `TELA_COMFYUI_TTS_VOICE_MAP` / `TELA_TTS_VOICE_MAP` | none | Voice map for `comfyui_audio.py --capability tts` |
| `TELA_QWEN_TTS_MODEL_DIR` | `<comfyui-root>\ComfyUI-Shared\models\TTS\qwen3_tts\Qwen3-TTS-12Hz-1.7B-VoiceDesign` | Qwen3-TTS model directory |
| `TELA_QWEN_TTS_IMPL_DIR` | `...\tts_audio_suite\engines\qwen3_tts\impl` | Directory containing the bundled `qwen_tts` package |
| `TELA_QWEN_TTS_VOICE_INSTRUCTION` / `TELA_TTS_VOICE_INSTRUCTION` | neutral clear voice | Default instruction for `tts` (used when the voice map has no match) |
| `TELA_QWEN_TTS_VOICE_MAP` / `TELA_TTS_VOICE_MAP` | none | Voice map for `qwen3_tts_local.py` |
| `TELA_QWEN_TTS_DESIGN_TEXT` | `Hello! This is a voice design preview. Let's tell a story together.` | Sentence spoken by `voice_design` |
| `TELA_QWEN_TTS_SEED` | `12345` | Default fixed seed per voice |
| `TELA_QWEN_TTS_DEVICE` / `_DTYPE` / `_MAX_NEW_TOKENS` | `cuda:0` / `bfloat16` / `2048` | Qwen3-TTS generation settings (invalid numbers exit 2) |

## Known limitations

- `qwen3_tts_local.py` loads the model per invocation (~8.5s); a resident
  worker/HTTP service is the next step for multi-line dubbing.
- ComfyUI must be running on the configured loopback URL; start it on an
  isolated port (e.g. `18788`) and stop it afterwards. Never bind
  8765/17860/11434/8000.
- On gpu-host the ComfyUI `tts_audio_suite` v5.8.3 Qwen3-TTS isolated runtime
  worker crashes (`No module named 'utils.runtimes'; 'utils' is not a package`,
  shadowed by sibling custom nodes' `utils.py` on `PYTHONPATH`), which is why
  TTS goes through `qwen3_tts_local.py`. `comfyui_audio.py --capability tts` /
  `voice_design` is therefore **experimental / unverified** and remains
  available once that upstream bug is fixed (verify by starting ComfyUI and
  submitting a `UnifiedVoiceDesignerNode` prompt with
  `local:Qwen3-TTS-12Hz-1.7B-VoiceDesign`; see docs/AUDIO_REAL_RUN.md §4.1).
- ComfyUI `SaveAudioAdvanced` only writes `flac`/`mp3`/`opus`; the bridge
  transcodes to WAV with ffmpeg and fails clearly if ffmpeg is missing.
- First MOSS-SoundEffect v2 run triggers `torch.compile` (~11 minutes on
  gpu-host when the compile cache is cold); later runs reuse the cache
  (~40s for 4s audio at 50 steps).
- `/voices:design` output is not fed back into `TTSRequest`; use the voice map
  to keep voice cards and TTS instructions in sync.
