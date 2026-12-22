# Adapter CLI bridges (`TELA_<CAP>_CMD`, `TELA_*_CMD`)

Four standalone audio/ASR/lip-sync CLIs that follow the Tela command-adapter contract (or the Whisper CLI contract)
(`backend/app/audio_api/command_adapters.py`) so the default-mock audio API can
run real local models on gpu-host:

| Script | Capabilities | Backing model |
| --- | --- | --- |
| `comfyui_audio.py` | `music`, `sfx` (experimental / unverified: `tts`, `voice_design` — blocked by the upstream `tts_audio_suite` worker bug, see below) | ComfyUI 0.48.0 HTTP API: **MiniMax Music 3** (`UNETLoader` + `MiniMaxMusic3TextEncode` + `KSampler` + `VAEDecodeAudio`) and **MOSS-SoundEffect v2.0** (`tts_audio_suite` `MossSoundEffectV2EngineNode` + `UnifiedSoundEffectsNode`) |
| `qwen3_tts_local.py` | `tts`, `voice_design`, `voice_clone` | **Qwen3-TTS 12Hz 1.7B VoiceDesign** (`tts` / `voice_design`) and **Qwen3-TTS-12Hz-1.7B-Base** (`voice_clone`) via the `qwen_tts` implementation bundled in `tts_audio_suite` v5.8.3 (`engines/qwen3_tts/impl`), run with the suite's legacy Transformers 4 runtime |
| `wav2lip_lipsync.py` | `lipsync` (**`TELA_LIPSYNC_CMD`**) | **Wav2Lip** (`wav2lip_gan.pth` + SFD/YuNet/box face crop) under `D:\AI-Models\lipsync\wav2lip` (research/personal/non-commercial license; see below) |
| `whisper_faster.py` | — (**`TELA_WHISPER_CMD`**, not an audio command adapter) | Offline **faster-whisper** (CTranslate2) using local models under `D:\T8\hf\hub` (`Systran/faster-whisper-small.en` default, `medium` optional; MIT); prints segments JSON to stdout / `<out-dir>/<stem>.json` for subtitles re-align + dialogue-check |

Real-run results, exact gpu-host paths and the env templates are documented
in [`docs/AUDIO_REAL_RUN.md`](../../docs/AUDIO_REAL_RUN.md) and
[`docs/ASR_AND_VOICE_REPORT.md`](../../docs/ASR_AND_VOICE_REPORT.md).

## Contract

The Tela command adapter writes `request.json`, sets `TELA_ADAPTER_TIMEOUT`
(the adapter's own timeout in seconds) and these variables:

- `TELA_ADAPTER_CAPABILITY` (`music` / `sfx` / `tts` / `voice_design` / `voice_clone`)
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
$env:TELA_VOICE_CLONE_CMD = '["' + $qwen_runtime + '","<tela-root>\app\scripts\adapters\qwen3_tts_local.py","--out-path","{out_path}","--capability","voice_clone"]'

# Whisper ASR (TELA_WHISPER_CMD is a command STRING template, NOT JSON argv)
$comfy_py = "<comfyui-root>\ComfyUI-Installs\ComfyUI\ComfyUI\.venv\Scripts\python.exe"
$env:TELA_WHISPER_CMD = $comfy_py + ' "<tela-root>\app\scripts\adapters\whisper_faster.py" --model small.en --audio {audio}'
$env:TELA_WHISPER_TIMEOUT = "300"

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
$env:TELA_VOICE_CLONE_PROVIDER = "command-qwen3-tts-clone"
$env:TELA_VOICE_CLONE_MODEL = "qwen3-tts-1.7b-base"
$env:TELA_VOICE_CLONE_MODEL_SNAPSHOT = "Qwen3-TTS-12Hz-1.7B-Base@local"

# Voice clone sentence (pass ref_text per clone request for ICL; omitted -> x-vector-only)
$env:TELA_QWEN_TTS_CLONE_TEXT = "Hello! I'm Ollie. Let's learn some English together today!"
$env:TELA_QWEN_TTS_CLONE_LANGUAGE = "en"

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
$env:TELA_VOICE_CLONE_CMD_TIMEOUT = "900"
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

## Whisper ASR (`whisper_faster.py`, `TELA_WHISPER_CMD`)

`whisper_faster.py` is not an audio command adapter; it is the CLI behind
`TELA_WHISPER_CMD` (`backend/app/delivery/transcript.py`).  `TELA_WHISPER_CMD`
is a **command string** (tokenized with `shlex`; Windows paths with spaces must
be quoted) — JSON argv arrays are **not** supported there:

```powershell
$env:TELA_WHISPER_CMD = '<comfyui-root>\ComfyUI-Installs\ComfyUI\ComfyUI\.venv\Scripts\python.exe "<tela-root>\app\scripts\adapters\whisper_faster.py" --model small.en --audio {audio}'
```

- Model: default `small.en` from `D:\T8\hf\hub\models--Systran--faster-whisper-small.en`
  (CT2 `model.bin`, 483,545,366 B, MIT); `--model medium` or `--model-dir <path>`
  select other local models. Missing `model.bin`/`config.json` exits 2 (never
  downloads). English-only (`.en`) models reject a non-English `--language`
  with exit 2 (use `--model medium` or omit the language) instead of silently
  transcribing as English.
- Output: one JSON document on stdout
  `{"provider":"faster-whisper","language":"en","duration_sec":12.25,"segments":[{"start":0.0,"end":3.0,"text":"Hello!"},...]}`
  and optionally `--out-dir <dir>` writes `<audio-stem>.json`; `-o` /
  `--output_dir` / `--output-dir` are aliases and `--output_format` /
  `--output-format` accepts `json` (default), `srt`, `txt` so the provider's
  auto-appended `--output_dir <dir> --output_format json` (when `argv[0]`
  contains `whisper`) is accepted by argparse.
- Exit codes: `0` ok, `2` request/config (missing audio/model, bad option),
  `3` faster-whisper import/transcription failure, `4` output write failure.
- Runtime: run it with any Python that has `faster-whisper` (on gpu-host the
  ComfyUI `.venv`, Python 3.13.12, `faster-whisper 1.2.1`); default device
  `cpu`, compute `int8` (~5s inference for 12.25s audio).  `medium` is slower
  and produced one unpunctuated segment for the Ollie test clip.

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
| `TELA_QWEN_TTS_BASE_MODEL_DIR` / `TELA_QWEN_TTS_CLONE_MODEL_DIR` | `D:\T8\hf\hub\models--Qwen--Qwen3-TTS-12Hz-1.7B-Base\snapshots\fd4b254389122332181a7c3db7f27e918eec64e3` | Base (voice-clone) model directory; takes precedence over `--model-dir`, and a directory whose `config.json` `tts_model_type` is not `base` is rejected with exit 2 before loading; `TELA_QWEN_TTS_MODEL_DIR` is not used by clone |
| `TELA_QWEN_TTS_CLONE_TEXT` | `Hello! This is a voice clone preview. Let's tell a story together.` | Sentence spoken by `voice_clone` |
| `TELA_QWEN_TTS_CLONE_REF_TEXT` | none | Manual-CLI reference transcript only; **ignored for requests** unless `TELA_QWEN_TTS_CLONE_REF_AUDIO` matches the request `ref_audio_path` (records `clone_warning`). Pass `ref_text` per clone request for ICL; without it `voice_clone` uses x-vector-only mode |
| `TELA_QWEN_TTS_CLONE_REF_AUDIO` | none | Reference audio path guard paired with the manual-CLI `TELA_QWEN_TTS_CLONE_REF_TEXT` |
| `TELA_QWEN_TTS_CLONE_X_VECTOR_ONLY` | auto (`1` if no ref text) | Force clone mode (`1`/`true` = speaker embedding only, `0` = ICL) |
| `TELA_QWEN_TTS_CLONE_LANGUAGE` | none (Auto) | Language label for `voice_clone` |
| `TELA_QWEN_TTS_IMPL_DIR` | `...\tts_audio_suite\engines\qwen3_tts\impl` | Directory containing the bundled `qwen_tts` package |
| `TELA_QWEN_TTS_VOICE_INSTRUCTION` / `TELA_TTS_VOICE_INSTRUCTION` | neutral clear voice | Default instruction for `tts` (used when the voice map has no match) |
| `TELA_QWEN_TTS_VOICE_MAP` / `TELA_TTS_VOICE_MAP` | none | Voice map for `qwen3_tts_local.py` |
| `TELA_QWEN_TTS_DESIGN_TEXT` | `Hello! This is a voice design preview. Let's tell a story together.` | Sentence spoken by `voice_design` |
| `TELA_QWEN_TTS_SEED` | `12345` | Default fixed seed per voice |
| `TELA_QWEN_TTS_DEVICE` / `_DTYPE` / `_MAX_NEW_TOKENS` | `cuda:0` / `bfloat16` / `2048` | Qwen3-TTS generation settings (invalid numbers exit 2) |
| `TELA_WHISPER_CMD` | none | **Command string template** for `WhisperCliProvider` (not JSON argv); supports `{audio}` / `{language}` / `{out}`, stdout or `.whisper_out/<stem>.json` / `.srt` / `.txt`; example above; `.en` models reject non-English `--language` with exit 2 |
| `TELA_WHISPER_TIMEOUT` | `900` | Whisper CLI timeout (seconds) |
| `TELA_WHISPER_MODEL` / `TELA_WHISPER_MODEL_DIR` / `TELA_WHISPER_HF_HUB` | `small.en` / none / `D:\T8\hf\hub` | `whisper_faster.py` model selection: name (`small.en`, `medium`) resolved in the HF cache or an explicit CT2 directory |
| `TELA_WHISPER_DEVICE` / `TELA_WHISPER_COMPUTE_TYPE` / `TELA_WHISPER_BEAM_SIZE` | `cpu` / `int8` (CPU) `float16` (CUDA) / `5` | faster-whisper runtime settings |

## Known limitations

- `qwen3_tts_local.py` loads the model per invocation (~8.5s VoiceDesign,
  ~70s for the 4.5 GB Base clone model); a resident worker/HTTP service is the
  next step for multi-line dubbing / repeated clones. Reference audio is not
  trimmed automatically (3–10 s clean single-speaker clips recommended);
  speaker similarity has no objective embedding check yet.
- `voice_clone` passes the per-request `ref_text` (from
  `POST /voices/{id}/clone` → approval patch → `CommandVoiceCloner` payload /
  `{ref_text}` placeholder); a bare global `TELA_QWEN_TTS_CLONE_REF_TEXT` is
  ignored with `clone_warning` so one voice's transcript is never paired with
  another voice's reference audio. Outputs with peak < −60 dBFS are rejected
  (`OutputError`, exit 4), and sidecar/stdout `ref_audio_path` is recorded
  relative to `data_root` (never an absolute path).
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

## Training adapter CLI bridges (`TELA_TRAINER_CMD`, `TELA_EVALUATOR_CMD`)

Standalone CLIs implementing the Training command-adapter contract
(`backend/app/training/real_adapters.py`, see
[`docs/TRAINING_REAL_RUN.md`](../../docs/TRAINING_REAL_RUN.md)):

| Script | Adapter | Backing tool |
| --- | --- | --- |
| `ai_toolkit_trainer.py` | `CommandTrainerAdapter` (`TELA_TRAINER_CMD`) | `ostris/ai-toolkit` (`run.py` + JSON config) for Qwen-Image-2.1 (`qwen_image_2`) and MiniMax-H3 (`minimax_h3` / `minimax_h3_ref2va`) LoRA training |
| `training_eval.py` | `CommandEvaluatorAdapter` (`TELA_EVALUATOR_CMD`) | stdlib-only **structural** evaluator (`score_grade=structural`): safetensors header/tensor/rank-pair checks, artifact sha256 verification (mismatch/bad header/empty → exit 3), holdout prompt-set + trigger-word checks; emits `structural_*` scores, not the four quality keys (not a VLM/aesthetic judge) |
| `training_eval_quality.py` | `CommandEvaluatorAdapter` (`TELA_EVALUATOR_CMD`) | stdlib-only **quality** evaluator (`score_grade=quality`, `quality_*` metrics): blinded **bidirectional** paired A/B comparison of base vs candidate LoRA images through local HTTP VLM (Ollama `qwen3-vl:8b` `/api/chat`), 0–5 rubric (aesthetics / character_consistency / integrity / text_watermark / coherence), mean score + paired win rate/winners + order consistency + image/manifest sha256 provenance; enforces paired comparison, unique content and minimum sample count |
| `training_ab_blind_review.py` | — (standalone review tool) | Builds a **secret-salted** randomized A/B blind-review HTML page (mapping only in organiser `review.json`, votes in localStorage + mapping-free `votes.json` export) from a manifest or two image directories, and aggregates votes into win rates (`--aggregate votes.json --review review.json`) for human final sign-off |

Both accept `--request <request.json>` (or `TELA_TRAINER_REQUEST_JSON` /
`TELA_EVALUATOR_REQUEST_JSON` / stdin) and never go through a shell.

### `ai_toolkit_trainer.py`

- Reads the request JSON written by `CommandTrainerAdapter`
  (`job_id/dataset_id/config/manifest_path/run_dir/output_dir/checkpoint_dir/data_root`)
  and the frozen manifest snapshot (`manifest.json`).
- Copies/hardlinks train-split items into `<run_dir>/dataset/NNNN.<ext>` with
  `NNNN.txt` captions (trigger word prefixed when missing) and rejects missing,
  unsupported or out-of-`data_root` media paths (exit 2).
- Builds `<run_dir>/ai_toolkit_config.json` (ai-toolkit accepts JSON configs)
  with rank/alpha/steps/lr/batch/seed from the job config, `disable_sampling`
  unless sampling is opted in, and runs
  `<TELA_AI_TOOLKIT_PYTHON> run.py <config.json>` with `cwd=<ai-toolkit root>`.
- Streams JSONL `progress`/`checkpoint` events on stdout (only the training
  progress bar whose prefix equals the config name; auxiliary text-embedding
  tqdm bars are ignored), mirrors the full ai-toolkit log to stderr and
  `<run_dir>/ai_toolkit.log`; a reader thread + `process.wait(timeout)` enforces
  the timeout even when the child is silent (terminate then kill, also in
  `finally`).
- Copies the final LoRA to `<output_dir>/lora.safetensors`, verifies it is
  non-empty, writes `result.json` (artifact path/sha256/metrics) and emits a
  final `result` JSON line. Exit codes: 0 success, 2 request/config, 3
  ai-toolkit/model failure.

| Variable | Default | Notes |
| --- | --- | --- |
| `TELA_AI_TOOLKIT_ROOT` | `D:\ai-toolkit` | Existing ai-toolkit checkout |
| `TELA_AI_TOOLKIT_PYTHON` | `<root>\.venv\Scripts\python.exe` (or `.venv/bin/python`) | ai-toolkit interpreter |
| `TELA_AI_TOOLKIT_ARCH` | `qwen_image_2` | `qwen_image_2`, `qwen_image`, `minimax_h3`, `minimax_h3_ref2va` |
| `TELA_AI_TOOLKIT_BASE` | `Comfy-Org/Qwen-Image-2.1` | Model `name_or_path` (can be overridden per job via `base_model`) |
| `TELA_AI_TOOLKIT_MODELS_PATH` | `<root>/models` | ai-toolkit `MODELS_PATH` (ComfyUI layout: `diffusion_models/`, `text_encoders/`, `vae/`) |
| `TELA_AI_TOOLKIT_HF_HOME` | `D:\hf` on Windows when present, else `<cache_base>/hf` | HF cache for configs/tokenizer/processor; never left unset (no fallback to `C:\Users\…\.cache`) |
| `TELA_AI_TOOLKIT_CACHE_DIR` | `<data_root>/cache` (or `<root>\.tela-cache` on Windows when `data_root` is non-ASCII) | Base for `TORCHINDUCTOR_CACHE_DIR` / `TRITON_CACHE_DIR` / `CUDA_CACHE_PATH` / `TORCH_HOME` / fallback `HF_HOME` |
| `TELA_AI_TOOLKIT_HF_ENDPOINT` | unset | e.g. `https://huggingface.co` (the machine-wide mirror can reject gated repos) |
| `TELA_AI_TOOLKIT_OFFLINE` | off (`0`) | `=1` sets `HF_HUB_OFFLINE=1`; Qwen-Image-2.1 currently needs online lookups for one processor config, so the default stays online (documented) |
| `TELA_AI_TOOLKIT_TRIGGER` | `config.trigger_word` → `skill_name` | Trigger word prefixed to captions and set as dataset `trigger_word` |
| `TELA_AI_TOOLKIT_SAVE_EVERY` | `config.save_every` → total steps | Checkpoint cadence |
| `TELA_AI_TOOLKIT_SAMPLING` | off | `=1` enables `sample` previews (slower) |
| `TELA_AI_TOOLKIT_RESOLUTION` | `512,768,1024` | Dataset resolution buckets |
| `TELA_AI_TOOLKIT_DIT_PATH` / `_TEXT_ENCODER_PATH` / `_VIDEO_VAE_PATH` / `_AUDIO_VAE_PATH` / `_PARTITION` | none | Explicit weight overrides written to `model.model_kwargs` (MiniMax-H3 uses `dit_<partition>_path`, `text_encoder_path`, `video_vae_path`, `audio_vae_path`) |
| `TELA_AI_TOOLKIT_QTYPE` / `_QTYPE_TE` | `convrot8` / `nvfp4` (H3) | Quantization kept for pre-quantized H3 weights so a 33B DiT + 32B text encoder are not dequantized to full precision (OOM on 85 GB GPUs) |
| `TELA_AI_TOOLKIT_TIMEOUT` | `0` | Optional child timeout in seconds |
| `--dry-run` (CLI flag) | off | Prepare dataset + config only, emit a `plan` JSON line; useful before a long run |

### `training_eval.py`

- Resolves the LoRA artifact inside `data_root`, verifies its sha256 against
  the job `model_sha256`/`artifact_sha256`, and parses the safetensors header
  with the standard library only (`tensor_count`, `param_count`, dtypes,
  down/up LoRA pair rank consistency, payload size sanity).
- **Integrity failures are fatal**: empty artifact, declared sha256 mismatch,
  invalid safetensors header or inconsistent tensor payload raise
  `EvalError(exit_code=3)` so the API records `evaluator_failed` instead of a
  passing verdict.
- Checks the holdout prompt set (10–20 non-empty unique prompts) and
  trigger-word coverage when `trigger_word` is present.
- Writes `metrics.json` to `{out_path}` (and prints the summary on stdout)
  with `score_grade="structural"`, `quality_judgement=false`,
  `structural_only=true`, `metrics` under `structural_artifact_integrity` /
  `structural_lora_pair_consistency` / `structural_trigger_coverage` /
  `structural_prompt_set_validation`, `proxy_quality_scores` (reference only)
  and a `details` block describing every check and formula.

> This evaluator is a **structural/smoke** evaluator: it proves the command
> evaluator path runs on the real artifact and prompt set, but it is not a
> visual quality judge. `CommandEvaluatorAdapter` returns
> `evaluation_grade="structural"`, `structural_only=true`; `run_eval` records
> `verdict=structural_only`, `thresholds_met=false`, and `promote` rejects with
> 409 `evaluation_structural_only`. Set
> `TELA_EVALUATOR_ALLOW_STRUCTURAL_PROMOTE=1` in the backend process to
> explicitly opt in to using `proxy_quality_scores` as smoke-only promote
> scores (still recorded with `evaluation_grade="structural"` and
> `structural_promote_override=true`). `ab_blind_review_required=true`,
> `ab_blind_review_completed=false`, `self_evaluated=false`.

### `training_eval_quality.py`

- Request contract: `sample_pairs` (`[{id?, prompt?, base_image, candidate_image}]`,
  paths relative to `data_root` or absolute inside it) or `samples_manifest`
  (`TELA_EVALUATOR_SAMPLES_MANIFEST`; relative path under `data_root` pointing
  to a JSON list / object with `sample_pairs`/`samples`). `eval_set[index]` is
  used as the prompt when a pair has no `prompt`.
- **P0-1 sample provenance / anti-self-selection**:
  - base vs candidate byte-identical images and duplicate image content across
    pairs are rejected (exit 3); `quality_unique_image_count == 2 * pairs`.
  - every sample records `base_image_sha256` / `candidate_image_sha256` and the
    output carries `quality_provenance` (sample provenance + manifest sha256 +
    per-pair image sha256 list). The eval record persists these metrics
    (`quality_sample_provenance`, `quality_samples_manifest_sha256`,
    `quality_image_sha256s`).
  - `sample_pairs` are recorded as `caller_supplied` (`quality_provenance_bound=0.0`).
    Only a canonical job-bound manifest at
    `data_root/training/jobs/<job_id>/quality_samples/manifest.json` with
    `source` `server_sampled`/`job_artifacts`, matching `job_id` and
    `artifact_sha256 == job model_sha256`, sample image paths inside that
    directory and matching declared `base_sha256`/`candidate_sha256` is marked
    `job_artifacts` (`quality_provenance_bound=1.0`). Manifests claiming
    `server_sampled` outside that directory are treated as `caller_supplied`
    (`manifest_claim_ignored=true`). The backend re-validates the manifest and
    the per-image sha256 list against the evaluator output.
  - Default gate requires `quality_provenance_bound >= 1.0`; caller-supplied
    pairs cannot satisfy promote unless the operator explicitly sets
    `TELA_QUALITY_ALLOW_CALLER_PAIRS=1` (threshold then 0.0; provenance is still
    recorded and shown in the eval metrics).
- **P1-2 bidirectional A/B order (default on)**: each pair is judged twice with
  the two images swapped (Image A/B reversed). Per-order scores are averaged
  per side; if the two orders disagree on the winner the pair is recorded as
  `tie` and flagged `order_consistent=false`; `quality_order_consistency =
  consistent_pairs / pairs`, `quality_inconsistent_pairs` is emitted and the
  default gate requires `quality_order_consistency >= 0.50`
  (`TELA_QUALITY_MIN_ORDER_CONSISTENCY`). Disable with `--single-order` /
  `TELA_QUALITY_BIDIRECTIONAL=0` (halves calls; single-order is not
  position-bias symmetric). `details.samples[].orders` records each order.
- For each pair the two images are shown to the VLM in a **blinded order**
  derived deterministically from `sha256(seed:sample_id)` (Image A is the
  candidate for ~half the samples); the VLM never learns which side is the
  LoRA candidate. It must return strict JSON scores 0–5 for both images on
  `aesthetics`, `character_consistency` (Ollie-likeness), `integrity`
  (deformation / extra limbs / multi-character), `text_watermark` and
  `coherence`, plus `winner` (`A`/`B`/`tie`). System prompt ignores any text
  instructions inside the images (image prompt injection) and asks for short
  reasoning.
- Aggregation: per-dimension candidate means `/5` → `0..1`;
  `quality_mean_score` = candidate mean over all rubric scores `/5`;
  `quality_min_dimension_score` = min of the five dimension means;
  `quality_score_delta = quality_mean_score - quality_base_mean_score`;
  `quality_win_rate = (candidate_wins + 0.5 * ties) / pairs`;
  `quality_strict_win_rate = candidate_wins / pairs`; plus
  `quality_paired_comparison=1.0`, `quality_bidirectional`, counts,
  `quality_unique_image_count`, `quality_inconsistent_pairs`. `details`
  records every sample's mapped scores, per-order records, blind swap flag,
  winners/reasons, image sha256s, manifest sha256, VLM usage and rubric.
- **Fail closed** (exit 3, API `evaluator_failed`): empty/tiny sample set,
  identical/duplicate image content, missing/empty/unescaped/non-PNG-JPEG
  images, server manifest/job/artifact/sha mismatch, VLM HTTP/transport error,
  timeout, invalid JSON/model output, missing rubric dimension or out-of-range
  score. Request/config errors (missing fields, bad env, non-loopback HTTP URL
  without opt-in, duplicate ids) use exit 2.
- Env: `TELA_QUALITY_VLM_URL` (fallback `TELA_OLLAMA_URL` / `OLLAMA_HOST`,
  default `http://127.0.0.1:11434`), `TELA_QUALITY_VLM_MODEL`
  (default `qwen3-vl:8b`), `TELA_QUALITY_VLM_TIMEOUT` (default 300s),
  `TELA_QUALITY_VLM_KEEP_ALIVE` (`5m`), `TELA_QUALITY_VLM_TEMPERATURE` (`0`),
  `TELA_QUALITY_VLM_NUM_PREDICT` (default 4096), `TELA_QUALITY_VLM_RETRIES`
  (default 1; retries only empty/invalid JSON responses), `TELA_QUALITY_BIDIRECTIONAL`
  (default on), `TELA_QUALITY_ALLOW_SINGLE_ORDER` (default off; gate requires
  `quality_bidirectional >= 1.0` unless `=1`), `TELA_QUALITY_VLM_ALLOW_REMOTE`
  (default off; non-loopback HTTP requires `=1`, https is allowed),
  `TELA_QUALITY_MIN_SAMPLES` (default 4, 1–64). CLI flags `--vlm-url`,
  `--model`, `--timeout`, `--min-samples`, `--num-predict`, `--retries`,
  `--single-order` override the env.
- The backend `CommandEvaluatorAdapter` / `skills.run_eval` quality gate
  requires explicit `quality_grade` inputs to carry all required `quality_*`
  metrics + `paired_comparison=true` (quality grade with only legacy keys is
  rejected: `evaluator_invalid_output`), verifies image/content uniqueness,
  win/loss/tie sum and `quality_win_rate`, `quality_strict_win_rate`,
  `quality_score_delta` consistency, min/max ranges and provenance/sha match.
  Thresholds: `TELA_QUALITY_MIN_SCORE` 0.70, `TELA_QUALITY_MIN_WIN_RATE` 0.60,
  `TELA_QUALITY_MIN_DIMENSION_SCORE` 0.60, `TELA_QUALITY_MIN_SCORE_DELTA` 0.0,
  `TELA_QUALITY_MIN_ORDER_CONSISTENCY` 0.50, `quality_sample_count >=
  TELA_QUALITY_MIN_SAMPLES`, `quality_paired_comparison >= 1.0` (fixed),
  `quality_provenance_bound >= 1.0` (fixed unless `TELA_QUALITY_ALLOW_CALLER_PAIRS=1`),
  `quality_bidirectional >= 1.0` (fixed unless `TELA_QUALITY_ALLOW_SINGLE_ORDER=1`).
  Near-duplicate images (re-encoded / 1-pixel changes) are rejected by a 16×16
  aHash perceptual signature (ffmpeg decode when available, pure-Python PNG
  fallback; Hamming <= 1 and mean-luma diff <= 4) in both script and backend.
  Non-command evaluators: an output without an explicit grade defaults to
  `evaluation_grade=legacy` (only `quality_*` metrics may claim quality);
  `FakeEvaluator` emits `evaluation_grade=fake` and can only pass/promote when
  the trainer is `FakeTrainer` (`fake_promote_allowed=true`), otherwise
  `verdict=fake_only` and promote 409 `evaluation_fake_only`; an explicit
  `quality` grade without `quality_*` metrics is rejected for any evaluator.
  `TELA_EVALUATOR_ADAPTER=command` without `TELA_EVALUATOR_CMD` no longer
  falls back to FakeEvaluator: eval fails with `evaluator_not_configured`.
  Canonical `training/jobs/<job_id>/quality_samples/` must only be written by
  the server sampler (documented trust boundary; post-run sha re-check has a
  low-risk TOCTOU if the filesystem is writable).
  `adapters.thresholds` `quality_*` overrides are bounded: paired/provenance
  cannot be overridden; sample_count uses `max(env, override)`; other
  thresholds must stay in `[0,1]` (delta in `[-1,1]`, out-of-range →
  500 `quality_config_invalid`). Legacy command-evaluator output without a
  quality grade is recorded as `evaluation_grade=legacy`, `verdict=legacy_only`,
  not promotable unless `TELA_EVALUATOR_ALLOW_LEGACY_PROMOTE=1`; structural
  output still returns 409 `evaluation_structural_only`.
- Timeout budgeting: with default bidirectional review each pair makes 2 VLM
  calls (plus up to `TELA_QUALITY_VLM_RETRIES` retries); `qwen3-vl:8b` takes
  roughly 8–30s per 2-image call (cold load ~50s). Set
  `TELA_EVALUATOR_TIMEOUT >= pairs × orders × (expected_call_s × (1 + retries)) + overhead`
  (e.g. 4 pairs bidirectional → 900–1200s; 64 pairs would exceed typical
  timeouts, so batch smaller or raise timeout).

### `training_ab_blind_review.py`

- Inputs: `--manifest pairs.json` (pairs with `id`/`prompt`/`base_image`/
  `candidate_image`; relative paths resolve against the manifest directory) or
  `--base-dir` + `--candidate-dir` (images matched by filename stem, sorted;
  mismatched sets or duplicate stems fail). By default `embed=True`:
  `<out-dir>/blind_review.html` is a single file with base64 data URIs (no
  image file names that could leak the side). `--no-embed` copies opaque
  `images/item_NNN_a|b.*` files but rejects pairs whose base/candidate
  extensions differ. Organiser-only `review.json` (secret salt + side mapping
  + base/candidate paths) is written to `<out-dir>.organizer/review.json` by
  default — never inside the reviewer HTML directory; `--review-out` may point
  elsewhere but a path inside out-dir is rejected. CLI output carries a
  `warning` to keep review.json private.
- **P1-1 mapping secrecy**: a random secret `salt` is generated per build
  (`--salt` optional for deterministic runs); A/B order is
  `sha256(salt:pair_id)`. The salt and `a_is_candidate` mapping exist **only**
  in `review.json`; `blind_review.html`/JS contain neither, and the page
  summary shows raw A/B counts only (no candidate/base win rate). The exported
  `votes.json` is `{"title", "votes": [{"id", "vote"}]}` with no mapping.
- `--aggregate votes.json --review review.json [--summary-out summary.json]`
  (both required) reads the mapping only from the organiser's `review.json`;
  votes must cover exactly the review ids; a conflicting `a_is_candidate` in
  votes.json is rejected; recomputes candidate/base win rate, tie rate,
  both_bad, skips, `preference_score = (candidate_wins + 0.5 * ties) / scored`
  and conclusion.

## Wav2Lip lip-sync (`wav2lip_lipsync.py`, `TELA_LIPSYNC_CMD`)

> **License warning:** upstream Wav2Lip code/weights are **personal/research/non-commercial only**. Tela forces every lipsync asset to `license_status=unverified` (delivery gate blocks it); the raw output mp4 is not part of the delivery gate pipeline — do not distribute it externally without a license decision.


`wav2lip_lipsync.py` is the lip-sync command adapter behind
`TELA_LIPSYNC_ADAPTER_MODE=command` (`backend/app/audio_api/lipsync_backends.py`)
and `POST /api/v1/audio/lipsync` (202 async job; default mode stays
`unavailable` → structured 501).  It invokes the upstream Wav2Lip generator
(`wav2lip_gan.pth`) plus a face detector and muxes the generated frames with
the (padded/trimmed) audio into an H.264/AAC mp4.

gpu-host install (P: only, ~526 MB; no C: writes):

- code + weights under `D:\AI-Models\lipsync\wav2lip\` (`camenduru/Wav2Lip`
  HF mirror; `checkpoints/wav2lip_gan.pth` 435,801,865 B sha256
  `ca9ab7b7b812c0e80a6e70a5977c545a1e8a365a6c49d5e533023c034d7ac3d8`,
  `face_detection/detection/sfd/s3fd.pth` 89,843,225 B sha256
  `619a31681264d3f7f7fc7a16a42cbbe8b23f31a256f75a366e5a1bcd59b33543`)
- runtime: existing ComfyUI `.venv` Python 3.13 (`torch 2.12.1+cu130`,
  `cv2 5.0.0`, `librosa 1.0.0`, `numpy 2.3.2`); no pip changes to that venv
- **license**: upstream Wav2Lip code/weights are personal/research/non-commercial
  only; Tela records every lipsync asset with `license_status=unverified`
  (delivery gate blocks) and `license_notes` in the sidecar.
- face detection: `--detector auto|sfd|yunet|box`; SFD/YuNet fail on stylized
  cartoon faces (Ollie chick: 285/294 frames missed), so pass an explicit
  `--box top bottom left right` (via request `options.box`) for cartoons.  The
  script preserves the source video duration/frame count by padding/trimming
  the audio to the video length and writes a sidecar with structural
  `lip_sync_metrics` (`face_detected_ratio`, `mouth_changed_frames`,
  `mouth_region_mean_abs_diff`, ...) used by `lipsync_qa.py`
  (`method=structural`, **not** SyncNet LSE-C/LSE-D).
- **security/PR #98 review**: request `options` only accept `box`/`pads`/
  `detector`/`device`/`resize_factor` (unknown keys including `repo_dir`/
  `checkpoint`/`yunet_model` are rejected with 422).  `repo_dir`/
  `checkpoint`/`yunet_model` are server-side env only (`TELA_WAV2LIP_DIR`,
  `TELA_WAV2LIP_CHECKPOINT`, `TELA_YUNET_MODEL`); the script rejects UNC /
  option-like paths, verifies the checkpoint sha256 allowlist
  (`ca9ab7b7…`) and only calls `torch.load(..., weights_only=True)` (no
  `weights_only=False` fallback).  Series-scoped keys may only use raw paths
  under `projects/<allowed series>/...`; lipsync `license_status` is forced to
  `unverified` server-side (adapter sidecar claims are ignored).

```powershell
. <tela-root>\scripts\windows\env.ps1 -Quiet
$comfy_py = "<comfyui-root>\ComfyUI-Installs\ComfyUI\ComfyUI\.venv\Scripts\python.exe"
$env:TELA_LIPSYNC_ADAPTER_MODE = "command"
$env:TELA_LIPSYNC_CMD = '["' + $comfy_py + '","<tela-root>\app\scripts\adapters\wav2lip_lipsync.py","--video","{video_path}","--audio","{audio_path}","--out-path","{out_path}","--repo-dir","{repo_dir}","--checkpoint","{checkpoint}","--device","{device}","--detector","{detector}","--box","{box}","--pads","{pads}","--resize-factor","{resize_factor}","--yunet-model","{yunet_model}"]'
$env:TELA_WAV2LIP_DIR = "D:\AI-Models\lipsync\wav2lip"
$env:TELA_YUNET_MODEL = "<comfyui-root>\ComfyUI-Installs\ComfyUI\ComfyUI\custom_nodes\comfyui-vrgamedevgirl\assets\face_detection_yunet_2023mar.onnx"
$env:TELA_LIPSYNC_CMD_TIMEOUT = "900"

# Request options (only box/pads/detector/device/resize_factor; box derived for Ollie):
# POST /api/v1/audio/lipsync
# {"episode_id":"ep1","video_path":"renders/ollie.mp4","audio_path":"renders/ollie.mp4",
#  "backend":"wav2lip","options":{"box":[120,410,440,900],"detector":"box","device":"cuda"}}
# repo_dir / checkpoint / yunet_model are NOT valid request options (422); set env only:
# $env:TELA_WAV2LIP_CHECKPOINT = 'D:\AI-Models\lipsync\wav2lip\checkpoints\wav2lip_gan.pth'
```

Exit codes: `0` ok, `2` request/config error, `3` model/inference/output error.
Sidecar fields include `duration_sec`, `frames`, `fps`, `width`, `height`,
`detector`, `device`, `face_detected_ratio`, `frames_changed`,
`mouth_changed_frames`, `face_region_mean_abs_diff`,
`mouth_region_mean_abs_diff`, `checkpoint_sha256`, `lip_sync_metrics`,
`license_status`, `license_notes` (route sidecar also records `reported_license_status`, but the asset is always server-forced to `unverified`).
