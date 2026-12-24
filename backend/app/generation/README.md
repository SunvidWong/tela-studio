# W2 Generation module (`app.generation`)

Generation / Engine / Provider API wiring for Tela Studio (plan v4.7 §4, §6
modules 1/6/7/13, §7, §10, §11).

Nothing in `app.core`, `app.engine`, `app.jobs` or `app.providers` is modified.
`app.main` only mounts `generation_router` (before the core router) and creates
a `GenerationRuntime` on `app.state.generation` whose schema/worker lifecycle
is hooked into the existing lifespan.

## Endpoints (prefix `/api/v1`)

| Method | Path | Scope | Notes |
| --- | --- | --- | --- |
| GET | `/engines` | read | `id/type/health/capability/probe_status/provisional`; default `mock` (enabled) + `tela` (disabled ⇒ provisional: HTTP-surface features known from the M0 probe (`http_health`/`http_free`/`v1_videos`/`v1_images`/`metrics`), model-dependent capabilities `unknown`, health never faked) |
| POST | `/engines/{id}/probe` | produce or admin | Calls `adapter.probe()` → `CapabilityReport`; emits `engine.down` when health/probe fails; disabled engine ⇒ 409 `engine_disabled` |
| POST | `/engines/{id}/free` | produce or admin | Calls `adapter.free()` |
| POST | `/shots/{id}/render` | produce | 202 job + render record (first frame / video); `Idempotency-Key` supported |
| POST | `/shots/{id}/retake` | produce | 202 new version + new seed (redo priority); old render/sidecar kept and marked `stale` |
| POST | `/renders` | produce | 202 single free render (no shot/series) |
| GET | `/renders/{id}` | read | Render record incl. `stale`, `superseded_by`, sidecar/output flags |
| GET | `/shots/{id}/renders` | read | Render versions of a shot |
| GET | `/jobs?status=` | read | Reads the core `job` table, enriched from `gen_job`/`gen_render` |
| GET | `/jobs/{id}` | read | Job + render + event log entries for that job |
| POST | `/jobs/{id}/cancel` | produce | Queued/parked → cancelled; running → `cancel_requested` + waits up to `cancel_grace` for cooperative stop, returning `cancelled` when settled (or `running` + `cancel_requested=true` if not yet stopped); 409 `job_not_cancellable` / `stale_version` |
| PATCH | `/jobs/{id}` | produce | Priority with optional `expected_version` optimistic lock |
| GET | `/providers` | read | Registry summary (no secret material) |
| GET | `/providers/{id}/models` | read | Model allowlist; provider failures return `ok:false` with redacted error |
| POST | `/providers/{id}/test` | models or admin | Injected/FakeProvider `test_connection()`; never raises 500, redacts secrets |
| GET | `/model-routes` | read | All versioned routes |
| GET | `/model-routes/{task}` | read | Single route |
| POST | `/model-routes/{task}` | admin | Create (v1) or update with `expected_version` → 409 `stale_version` |
| PATCH | `/model-routes` | admin | Update existing route (`task` in body, `expected_version` required) |
| GET | `/usage` | read | Aggregated from provider ledger; filters `provider/task/episode/status` |

`require_any(...)` in `router.py` accepts a token holding any listed scope while
keeping core `require()` semantics (admin tokens remain loopback-only).

## Wiring / bridge decisions

* **Job queue ↔ core `job` table + events** — `store.CoreJobStore` implements
  the `app.jobs.models.JobStore` protocol directly on the core `Database`
  (`gen_job` holds the queue document). A single SQLite transaction updates
  `gen_job`, mirrors the core `job` row, syncs `gen_render` + core `render`
  status and appends `job.queued` / `job.started` / `job.done` / `job.failed`
  to the core `event` table (SSE/cursor compatible). Because the job list route
  is mounted before the core router, `GET /jobs` replaces the core handler with
  an extended version that preserves the core response shape and series-scope
  filtering.
* **Render records & sidecars** — every version is a row in `gen_render` (also
  mirrored into core `render` for review contracts) plus a generation sidecar
  `<data_root>/renders/<render_id>.sidecar.json` written atomically after the
  engine finishes (engine id/type/version, effective preset/checkpoint/LoRA,
  requested vs observed attribution, sampling, seed, provider/model if given,
  elapsed, output, engine sidecar, spec hash, prompt). Request values
  (`gen_render.preset`, `checkpoint`, `lora_json`, `lora_specified`) are stored
  separately from observed/derived values (`observed_preset`,
  `observed_checkpoint`, `observed_lora_json`); retakes inherit only request
  values and never send an observed checkpoint back to the engine. Real tela
  0.5.20 `/v1/videos` jobs only report `model` (checkpoint filename) — preset
  and LoRA come from (in order): engine metadata → the active
  `TelaServeManager` profile (preset file `checkpoint=`/`lora=` plus explicit
  profile `loras`, merged with profile winning on duplicate names; a
  checkpoint-only profile attributes its checkpoint and LoRA list and
  `preset: null`) → `TELA_SERVE_PRESET` (`TELA_PRESET`) preset file → the
  request. Effective `preset`/`checkpoint`/`lora` and per-field
  `attribution_source` (`engine`/`serve_preset`/`serve_profile`/`request`/
  `unknown`) are written to the sidecar and job result `attribution`;
  `requested_*` always keep the raw request (an explicit request `lora: []`
  no longer hides the serve preset/profile LoRA). `observed_*` only contains
  engine/serve-derived actual values (never request values); `preset: null` /
  `lora: null` mean **unknown** while an explicit `lora: []` or preset
  `lora=none` means **known none**. Applies only to engine type `tela`; a
  preset whose checkpoint disagrees with the engine-reported checkpoint is
  skipped with a warning.
  The engine's own sidecar `<render_id>.json` and output stay untouched.
  Retakes / new versions never overwrite old files; old records are flagged
  `stale` (`superseded`, or `first_frame_replaced` for videos when a new first
  frame is submitted) with `superseded_by`.
* **Reference refs are stored as digests** — large `data:` URIs in `refs` are
  decoded into content-addressed blobs under `<data_root>/renders/refs/`
  (`<sha256>.bin` + `<sha256>.json`).  `gen_render.refs_json`, the sidecar and
  the job payload keep only a compact descriptor
  (`{type, sha256, bytes, content_type, filename, chars}`) or a
  `refstore://<sha256>?ct=...&name=...` token carrying per-ref MIME/filename;
  `app.engine.refs.resolve_refs()` rebuilds the data URI right before the
  engine call (short non-data refs stay strings).  Blobs in `renders/refs/`
  have no automatic cleanup yet and must not be deleted while queued jobs or
  future retakes may need them; pre-existing ~1.9 MB records are not
  backfilled (retakes convert them to digests on next submission).
  HTTP `tela serve` refs must be data URIs; local Windows paths are rejected by
  the engine (`local file paths are not allowed over HTTP for refs`) — see
  `docs/API_AND_MCP.md` §4.3.
* **Sampling data URIs are stored as digests too** — I2VA's
  `sampling.first_frame` (and any other data-URI string inside `sampling`,
  including `last_frame`/`image` keys flattened by `build_video_payload`) is
  decoded into the same content-addressed blob store and stored as a digest
  descriptor in `gen_render.sampling_json`/the sidecar (the job payload keeps a
  short `refstore://` token and `resolve_sampling()` restores the data URI
  right before the engine call). Retakes inherit/resolve the digest via the
  blob and may override it with a new data URI. `first_frame` over HTTP must
  be a data URI (tela rejects local paths with
  `local file paths are not allowed over HTTP for 'first_frame'`); invalid
  sampling data URIs return 422 `invalid_input` (`fields=["sampling"]`).
  Pre-existing records with raw sampling data URIs are not backfilled.
* **Seed lineage** — explicit seeds are honoured; retakes derive `base.seed + 1`
  and skip any seed already used for the shot; omitted seeds are derived
  deterministically from the render id.
* **GPU lease** — `gpu_bridge.CoreGpuLeaseClient` adapts core `GpuLeaseManager`
  to the scheduler's `GpuLeaseClient` protocol and mirrors each lease into the
  core `gpu_lease` table (`active` → `released`/`expired`). Submissions declare
  `{vram_mb, mode, preemptible}` (defaults 14336 MB video / 8192 MB first frame,
  shared, non-preemptible) and report `gpu.admitted/reason` as the queue state;
  `require_immediate: true` turns a denial into 409 `gpu_busy`. Denied jobs are
  deferred by the scheduler until admitted.
* **Providers / routes / usage** — providers come from an injectable registry
  (`FakeProvider` by default). At startup `app.main` lifespan calls
  `await asyncio.to_thread(generation.providers.auto_register)`
  (`app/providers/autoregister.py`) so blocking probes never run on the event
  loop: when configured via env (`OLLAMA_HOST`/`TELA_OLLAMA_URL`/`TELA_OLLAMA_MODELS`,
  `TELA_ONLINE_PROVIDERS` JSON or `TELA_OPENAI_COMPATIBLE_*`, or local Strata
  `TELA_STRATA_*`) it probes `/api/tags` / `/v1/models` (online specs probed
  concurrently) and registers `OllamaProvider` / `StrataProvider` /
  `OpenAICompatibleProvider`; Strata resolves its key per request from
  env/secrets/state.json/instance files (`docs/LOCAL_LLM_STRATA.md`) and marks
  loopback/LAN hosts `local`; bind-any Ollama hosts
  (`0.0.0.0`/`::`) map to `127.0.0.1` and stay `local`. Failures never break
  startup and are exposed as
  `GET /providers` → `registration` (`entries[]` with `ok`/`error`/`models`/
  `registered`). No provider env means a pure no-op. `OllamaProvider` passes
  `think`, `options` (`temperature`/`num_ctx`/`num_predict`/...), `timeout`,
  `retries` and `retry_backoff` (POST retries only on connect errors/502/503 to
  avoid duplicate billing); see `providers/ollama.py` and
  `docs/LIPSYNC_AND_MULTILINGUAL_DUBBING_REPORT.md`. Routes live in `gen_model_route`
  with `version`/`expected_version`; `ProviderRuntime.routes_map()` converts them
  to `providers.routing.TaskRoute` for `ProviderRouter`. Usage uses the
  providers `SqliteLedger` (`provider_call_ledger`) as the authoritative ledger
  and `sync_usage()` mirrors records idempotently into the core `provider_call`
  table (`call_id` ⇄ `id`, microcredits → `cost` currency units; task/series
  annotation in `gen_usage_meta`).
* **Audio policy** — video renders map the series policy to the engine audio
  mode (`native`/`native_music_off` → `generate`, `external_dub` requires
  `audio_path` → `path`); first frames always use `none`.
* **Render audio loudness mastering** — before a successful video render's
  sidecar is written and the job transitions to `succeeded`,
  `GenerationService.prepare_sidecar()` calls
  `app.audio.mastering.master_media_loudness()` to bring the exported MP4 audio
  to the project target (**-16 LUFS ±1 LU integrated, true peak ≤ -1 dBTP**)
  with a two-pass EBU R128 `loudnorm` (video stream copied, sample rate /
  channels / custom metadata preserved, duration & frame count verified,
  atomic replace, actual pass-2 normalization type recorded). Skip/compliance
  decisions use `ebur128=peak=true` (same dialect as QA L1); the result is
  recorded in the render sidecar and job result under `audio_mastering`
  (status/reason/before/after/loudnorm_input/normalization_type/required_gain_db/
  attempts/attempt_history).  A linear pass that is inside ±1 LU but more than
  `TELA_AUDIO_TARGET_LOCK_LU` (0.5 LU) from the target triggers a closed-loop
  corrective pass with the target shifted by the measured delta; the last of
  `max_attempts=3` falls back to dynamic (`linear=false`, no `measured_*`).
  Results also carry `normalization_requested`, `final_lufs`,
  `final_true_peak_db`, `target_delta_lu`, `target_locked`, `accepted_attempt`
  and (when a retry regressed) `candidate_fallback`.  The closest compliant
  intermediate pass is kept as a candidate and adopted if later closed-loop
  attempts fail, overshoot, time out or error; the dynamic fallback restarts
  from the project target instead of carrying accumulated linear target shifts.
  `audio=none`, near-silence (≤ -60 LUFS), required gain above
  `max_gain_db` (default 30 dB, e.g. quiet noise floors), clips shorter than
  0.5 s, video without audio and already-compliant files are skipped without
  touching the file; tool/target failures are recorded as `status=error` with
  a warning log, leave the original file untouched and never fail the render
  job. During the completion barrier the scheduler keeps heartbeating the job
  and GPU leases and honours cancellation.
  **Anti-silence fallback (off by default)** — `TELA_AUDIO_UPWARD_COMPRESSION=1`
  inserts one `compand` upward-compression stage in front of loudnorm in *both*
  the pass-1 analysis and the pass-2 apply chain, lifting an
  inter-sentence / tail bed that sits 2-5 dB under the QA `silencedetect` gate
  (-40 dBFS) while leaving the loud parts alone; measured values therefore
  still describe what loudnorm receives, so the existing true-peak ceiling
  keeps computing the per-clip gain.  With it on, `already_compliant` no longer
  short-circuits (that verdict is about loudness, not the noise floor) while
  `near_silence` / `gain_limit_exceeded` / `too_short` still skip untouched,
  and the result/sidecar gains an `upward_compression` block.  With it off the
  filter chain is byte-identical to before.  See
  `docs/AUDIO_LOUDNESS_MASTERING.md` §3.4.

## Worker / environment variables

The scheduler runner is **off by default** (no infinite loop in tests).

| Variable | Default | Effect |
| --- | --- | --- |
| `TELA_GENERATION_WORKER` | off | `1/true/yes/on` starts the background worker in the FastAPI lifespan (stopped on shutdown) |
| `TELA_GENERATION_WORKER_INTERVAL` | `0.1` | Idle poll interval in seconds |
| `TELA_ENGINE_URL` | `http://127.0.0.1:8765` | Base URL for the (lazy) `tela` adapter (tela 0.5.20 `serve` default port) |
| `TELA_TELA_ENABLED` | off | Enable the `tela` HTTP adapter; it stays `provisional` until a real probe verifies it |
| `TELA_API_KEY` | unset | Optional tela API key (always redacted from responses and logs) |
| `TELA_API_KEY_HEADER` | `bearer` | How the tela API key is sent: `bearer`/`authorization`/`auth` → `Authorization: Bearer`, `x-api-key` → `X-API-Key` |
| `TELA_DOCTOR_EXECUTABLE` / `TELA_ENGINE_DOCTOR` | `<TELA_WORKBENCH_ROOT>\tools\tela\bin\tela.exe` (default on Windows; override with `TELA_DOCTOR_EXECUTABLE`) | `tela doctor` binary used by probe; values under `C:` are ignored |
| `TELA_SERVE_PRESET` / `TELA_PRESET` | unset | Optional path/name of the preset currently served by `tela serve`; parsed for render attribution (`preset`, `checkpoint`, `lora`) when no active serve manager profile exists. Switching presets still requires restarting serve. |
| `TELA_FRONTEND_DIST` | repo `frontend/dist` (or `<data_root>/app/frontend/dist`) | Built frontend directory served on the same origin (`GET`/`HEAD` `/`, `/index.html`, `/assets/*`, `/icons/*`, `/sw.js`, `/manifest.webmanifest`; explicit MIME table independent of Windows registry); missing dist returns 503 `frontend_not_built` with a hint (absolute path logged server-side only). |
| `TELA_ALLOW_LEGACY_RENDER` | off | Opt in to the deprecated tela `POST /render` fallback (`/v1/videos` and `/v1/images/*` are used by default) |
| `TELA_CONFIG` | unset | Optional YAML read by the settings loader; tela keys (`tela_url`/`tela_engine_url`/`tela_enabled`/… and the `tela:` section) are used when the matching env vars are unset |
| `TELA_AUDIO_MASTERING` | on | Enable post-render audio loudness mastering (`off` disables it) |
| `TELA_AUDIO_TARGET_LUFS` / `TELA_AUDIO_TRUE_PEAK_DB` | `-16` / `-1` | Integrated loudness target / true peak ceiling for exported render audio |
| `TELA_AUDIO_LRA` / `TELA_AUDIO_TOLERANCE_LU` | `11` / `1` | loudnorm LRA parameter and accepted loudness tolerance (LU) |
| `TELA_AUDIO_TRUE_PEAK_MARGIN_DB` | `0.5` | Encoder headroom subtracted from the true-peak target (internal loudnorm TP) |
| `TELA_AUDIO_TARGET_LOCK_LU` / `TELA_AUDIO_DYNAMIC_FALLBACK` | `0.5` / on | Target-lock distance that triggers a closed-loop correction pass; allow the last attempt to fall back to dynamic |
| `TELA_AUDIO_SILENCE_SKIP_LUFS` / `TELA_AUDIO_MIN_DURATION_SEC` | `-60` / `0.5` | Skip near-silent / too-short clips so noise floors are not boosted |
| `TELA_AUDIO_MAX_GAIN_DB` | `30` | Skip with `gain_limit_exceeded` when the required gain exceeds this ceiling |
| `TELA_AUDIO_MASTER_TIMEOUT_SEC` / `TELA_AUDIO_MASTER_TOTAL_TIMEOUT_SEC` | `120` / `300` | Per-ffmpeg/ffprobe and total mastering timeout (seconds) |
| `TELA_AUDIO_UPWARD_COMPRESSION` | **off** | Add one `compand` upward-compression stage in front of loudnorm (anti-silence fallback). Off by default; see `docs/AUDIO_LOUDNESS_MASTERING.md` §3.4 |
| `TELA_AUDIO_UPWARD_COMPRESSION_POINTS` | `-90/-74\|-55/-40\|-40/-32\|-20/-18\|0/0` | compand transfer curve (`<in>/<out>` dB pairs). Strictly validated; an unusable value falls back to the default instead of entering the filter graph |
| `TELA_AUDIO_UPWARD_COMPRESSION_ATTACK_SEC` / `_DECAY_SEC` / `_SOFT_KNEE_DB` | `0.01` / `0.2` / `6` | compand `attacks` / `decays` / `soft-knee` |

Precedence for the `tela` adapter: explicit constructor argument → environment
variable → `TELA_CONFIG` YAML / Settings → the defaults above
(`http://127.0.0.1:8765`, no API key, `bearer` header, legacy `/render` off).

Tests drive jobs manually: `client.app.state.generation.run_once()` /
`.drain()`; engines, GPU leases and providers can be injected through
`runtime.register_engine(...)`, `runtime.gpu`, `runtime.providers.register(...)`.
