"""Generation business logic: render / retake submissions, jobs, renders, engines.

All writes that touch job state go through ``CoreJobStore`` inside the core
SQLite database so the job queue document, the core ``job`` row, the render
record and the core event log stay in one transaction. Never hold a
``Database.write()`` transaction open while calling ``Scheduler``.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.core import events
from app.core.auth import Principal
from app.core.errors import Error
from app.core.gpu_devices import (
    MAX_GPU_INDEX,
    allowed_gpu_indices,
    explicit_gpu_indices,
    gpu_key,
)
from app.engine.base import AudioMode, CancelToken, RenderResult, RenderSpec
from app.engine.refs import (
    RefError,
    materialize_refs,
    materialize_sampling,
    resolve_refs,
    resolve_sampling,
)
from app.engine.tela_messages import error_detail
from app.engine.tela_serve import TelaServeProfile, serve_profile_from_env
from app.jobs.gpu import RENDER_TAG, LeaseRequest
from app.jobs.models import (
    TERMINAL,
    InvalidTransition,
    Job,
    JobState,
    NotFound,
    VersionConflict,
)
from app.jobs.scheduler import RunOutcome

from .schemas import (
    FreeRenderRequest,
    GpuSpec,
    JobPatchRequest,
    LoraSpec,
    RetakeRequest,
    ShotRenderRequest,
)
from .store import now_iso, render_dict
from .util import redact

if TYPE_CHECKING:  # pragma: no cover
    from .runtime import GenerationRuntime

logger = logging.getLogger(__name__)

DEFAULT_FRAMES = {"video": 294, "first_frame": 1}
DEFAULT_FPS = 24
DEFAULT_VRAM_MB = {"video": 14336, "first_frame": 8192}


def _digest(content: Any) -> str:
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


class SidecarError(RuntimeError):
    """The generation sidecar could not be durably written/verified."""


class SidecarArtifact(str):
    """Path string for a written sidecar, carrying its sha256/size metadata."""

    def __new__(cls, path: str, sha256: str, size: int) -> SidecarArtifact:
        obj = super().__new__(cls, path)
        obj.path = path
        obj.sha256 = sha256
        obj.size = size
        return obj


@dataclass
class PreparedSidecar:
    """A durably written sidecar awaiting the job completion transaction."""

    path: str
    sha256: str
    size: int
    previous: bytes | None
    existed: bool
    service: GenerationService
    audio_mastering: Mapping[str, Any] | None = None
    extra_updates: Mapping[str, Any] = field(default_factory=dict)

    @property
    def result_updates(self) -> dict[str, Any]:
        updates = {
            "render_sidecar_path": self.path,
            "render_sidecar_sha256": self.sha256,
        }
        updates.update(dict(self.extra_updates))
        if self.audio_mastering is not None:
            updates["audio_mastering"] = dict(self.audio_mastering)
        return updates

    def rollback(self) -> None:
        """Restore the pre-write sidecar when the DB completion fails."""
        target = Path(self.path)
        if self.existed and self.previous is not None:
            self.service._atomic_write_bytes(target, self.previous)
            return
        try:
            target.unlink()
        except FileNotFoundError:
            pass


class GenerationService:
    def __init__(self, runtime: GenerationRuntime) -> None:
        self.rt = runtime
        self.db = runtime.db
        self.store = runtime.store
        self.queue = runtime.queue

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def _ready(self) -> None:
        self.rt.init()

    def _engine_entry(self, engine_id: str):
        entry = self.rt.engines.entry(engine_id)
        if not entry.enabled:
            raise Error("engine_disabled", 409, engine=engine_id)
        return entry

    def _shot(self, shot_id: str) -> dict[str, Any]:
        with self.db.connect() as db:
            row = db.execute(
                """SELECT s.id AS id, s.status AS status, e.id AS episode_id,
                e.series_id AS series_id, sr.audio_policy AS audio_policy
                FROM shot s JOIN episode e ON e.id = s.episode_id
                JOIN series sr ON sr.id = e.series_id WHERE s.id=?""",
                (shot_id,),
            ).fetchone()
        if row is None:
            raise Error("not_found", 404, shot=shot_id)
        return dict(row)

    def _latest_prompt(self, shot_id: str) -> str | None:
        with self.db.connect() as db:
            row = db.execute(
                """SELECT prompt FROM prompt_task WHERE shot_id=? AND prompt IS NOT NULL
                AND prompt<>'' ORDER BY rowid DESC LIMIT 1""",
                (shot_id,),
            ).fetchone()
        return row["prompt"] if row else None

    def _render_row(self, db, render_id: str | None) -> dict[str, Any] | None:
        if not render_id:
            return None
        row = db.execute(
            "SELECT * FROM gen_render WHERE id=? AND deleted_at IS NULL",
            (render_id,),
        ).fetchone()
        return render_dict(row)

    @staticmethod
    def _mirror_render_status(db, render_ids: list[str], status: str) -> None:
        for rid in render_ids:
            db.execute("UPDATE render SET status=? WHERE id=?", (status, rid))

    def _gpu_fields(
        self, render_type: str, gpu: GpuSpec | None
    ) -> tuple[int, str, bool]:
        default_vram = DEFAULT_VRAM_MB.get(render_type, 14336)
        if gpu is None:
            return default_vram, "shared", False
        return gpu.vram_mb or default_vram, gpu.mode, bool(gpu.preemptible)

    def _tela_serve_gpu_index(self) -> int:
        manager = getattr(self.rt, "tela_serve", None)
        profile = getattr(manager, "active_profile", None) if manager is not None else None
        if profile is None:
            try:
                profile = serve_profile_from_env()
            except Exception:  # pragma: no cover - defensive
                profile = None
        index = getattr(profile, "gpu_index", None) if profile is not None else None
        return gpu_key(index)

    def _gpu_selection(
        self, gpu: GpuSpec | None, *, engine_type: str | None = None
    ) -> dict[str, Any]:
        """Resolve and validate the physical GPU index (request > env > serve/default).

        ``TELA_GPU_INDICES`` (default ``0``) is the allowlist of real devices.
        For the single ``tela serve`` instance, a render must also target the
        exact GPU that serve is bound to; anything else is rejected with 422
        ``gpu_index_unavailable`` instead of creating a parallel admission
        bucket that could bypass the GPU gate.
        """

        base_allowed = set(allowed_gpu_indices())
        explicit_allowed = explicit_gpu_indices() is not None
        requested: int | None = None
        source = "default"
        if gpu is not None and gpu.gpu_index is not None:
            requested = int(gpu.gpu_index)
            source = "request"
        else:
            raw = (os.getenv("TELA_TELA_GPU_INDEX") or "").strip()
            if raw:
                try:
                    candidate = int(raw)
                except ValueError:
                    candidate = None
                if candidate is not None:
                    if not 0 <= candidate <= MAX_GPU_INDEX:
                        raise Error(
                            "gpu_index_unavailable",
                            422,
                            gpu_index=candidate,
                            allowed=sorted(base_allowed),
                            source="env:TELA_TELA_GPU_INDEX",
                            fields=["gpu"],
                        )
                    requested = candidate
                    source = "env:TELA_TELA_GPU_INDEX"
        serve_index: int | None = None
        effective_allowed = set(base_allowed)
        if engine_type == "tela":
            serve_index = self._tela_serve_gpu_index()
            if explicit_allowed:
                if serve_index not in base_allowed:
                    raise Error(
                        "gpu_index_unavailable",
                        422,
                        gpu_index=requested,
                        allowed=sorted(base_allowed),
                        serve_gpu_index=serve_index,
                        source=source,
                        reason=(
                            "active tela serve GPU is not in TELA_GPU_INDICES; "
                            "add it or restart serve on an allowed GPU"
                        ),
                        fields=["gpu"],
                    )
            else:
                effective_allowed.add(serve_index)
        if requested is not None and requested not in effective_allowed:
            raise Error(
                "gpu_index_unavailable",
                422,
                gpu_index=requested,
                allowed=sorted(effective_allowed),
                source=source,
                reason="gpu_index is not in TELA_GPU_INDICES (real/available devices)",
                fields=["gpu"],
            )
        if engine_type == "tela":
            assert serve_index is not None
            if requested is not None and requested != serve_index:
                raise Error(
                    "gpu_index_unavailable",
                    422,
                    gpu_index=requested,
                    allowed=sorted(effective_allowed),
                    serve_gpu_index=serve_index,
                    source=source,
                    reason=(
                        "requested gpu_index does not match the active tela serve "
                        "GPU; multi-GPU rendering needs multiple serve instances"
                    ),
                    fields=["gpu"],
                )
            if requested is None:
                if serve_index != 0:
                    return {"gpu_index": serve_index, "source": "serve"}
                return {"gpu_index": None, "source": "default"}
            return {"gpu_index": requested, "source": source}
        return {"gpu_index": requested, "source": source if requested is not None else "default"}

    def _audio_for(
        self,
        body,
        shot: Mapping[str, Any] | None,
        render_type: str,
        base: Mapping[str, Any] | None = None,
    ) -> tuple[str, str | None]:
        if render_type == "first_frame":
            return AudioMode.NONE.value, None
        explicit = getattr(body, "audio", None)
        audio_path = getattr(body, "audio_path", None)
        if explicit is None:
            if base is not None and base.get("audio_mode"):
                inherited = base["audio_mode"]
                if inherited == AudioMode.PATH.value:
                    return inherited, base.get("audio_path")
                return inherited, None
            policy = shot["audio_policy"] if shot else "native"
            if policy == "external_dub":
                if audio_path:
                    return AudioMode.PATH.value, audio_path
                raise Error("audio_path_required", 422, audio_policy=policy)
            return AudioMode.GENERATE.value, None
        if explicit == "none":
            return AudioMode.NONE.value, None
        if explicit == "generate":
            return AudioMode.GENERATE.value, None
        if not audio_path:
            raise Error("audio_path_required", 422)
        return AudioMode.PATH.value, audio_path

    # ------------------------------------------------------------------
    # scheduling / execution
    # ------------------------------------------------------------------
    def run_once(self) -> RunOutcome | None:
        self._ready()
        outcome = self.rt.scheduler.run_once()
        if outcome is not None:
            self.finalize(outcome)
            self._record_engine_diagnostics(outcome)
            self._after_completed(outcome)
        return outcome

    def _record_engine_diagnostics(self, outcome: RunOutcome) -> None:
        """Persist P1-1/P1-3 engine corrections/retry downgrades as core events.

        Only emitted when diagnostics exist, so normal jobs keep their exact
        ``job.queued -> job.started -> job.done`` event sequence.
        """
        if outcome is None:
            return
        job = outcome.job
        meta = dict(outcome.result.metadata or {}) if outcome.result is not None else {}
        meta_validation = meta.get("option_validation")
        payload_validation = job.payload.get("option_validation")
        corrections: list[Any] = []
        for source in (payload_validation, meta_validation):
            if isinstance(source, Mapping) and source.get("corrections"):
                for entry in source.get("corrections") or ():
                    if entry not in corrections:
                        corrections.append(entry)
        retry = outcome.retry_downgrade or meta.get("retry_downgrade")
        records: list[tuple[str, dict[str, Any]]] = []
        if corrections:
            records.append(
                (
                    "engine.option_correction",
                    {
                        "job_id": job.id,
                        "render_id": job.payload.get("render_id"),
                        "corrections": list(corrections),
                    },
                )
            )
        if retry:
            records.append(
                (
                    "engine.option_retry_downgrade",
                    {
                        "job_id": job.id,
                        "render_id": job.payload.get("render_id"),
                        "retry_downgrade": dict(retry)
                        if isinstance(retry, Mapping)
                        else retry,
                    },
                )
            )
        if not records:
            return
        try:
            with self.db.write() as db:
                for event_type, payload in records:
                    events.append(
                        db,
                        event_type,
                        job.id,
                        payload,
                        job.payload.get("series_id"),
                    )
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning(
                "failed to record engine diagnostics for job %s: %s", job.id, exc
            )

    def _after_completed(self, outcome: RunOutcome) -> None:
        """Post-success review automation (Q1/Q1a/Q2/Q0 alignment).

        Runs strictly after the job is durably succeeded and the sidecar
        barrier completed. Any failure is swallowed and recorded by the
        automation layer so it can never turn a succeeded render into a
        failed job or disturb event ordering of the job itself.
        """
        if outcome is None or outcome.state != "succeeded":
            return
        job = outcome.job
        if job is None or job.kind != "render":
            return
        render_id = (job.payload or {}).get("render_id")
        if not render_id:
            return
        try:
            from app.reviews import automation

            automation.on_render_succeeded(self.rt, str(render_id), job=job)
        except Exception as exc:
            logger.warning(
                "review automation hook failed for %s: %s", render_id, exc
            )

    def drain(self, max_jobs: int = 100) -> list[RunOutcome]:
        self._ready()
        outcomes: list[RunOutcome] = []
        while len(outcomes) < max_jobs and (outcome := self.run_once()) is not None:
            outcomes.append(outcome)
        return outcomes

    def finalize(self, outcome: RunOutcome) -> None:
        """Compatibility repair for succeeded outcomes.

        Normal job execution writes the sidecar in :meth:`prepare_sidecar`,
        which the scheduler invokes *before* committing the succeeded state
        and ``job.done`` event. This method now only fills in a missing or
        corrupt sidecar for legacy/custom outcomes and is a no-op when the
        sidecar is already complete.
        """
        job = outcome.job
        render_id = job.payload.get("render_id")
        if not render_id or outcome.state != "succeeded" or outcome.result is None:
            return
        with self.db.connect() as db:
            render = self._render_row(db, render_id)
        if render is None:
            return
        path = render.get("sidecar_path")
        if not path:
            return
        if self._sidecar_ready(path, render_id, job.id):
            return
        doc = self._sidecar_doc(render, job, outcome.result)
        self._write_sidecar(path, doc)

    def _cancel_pending(self, job: Job, cancel: CancelToken | None = None) -> bool:
        """True when this run's token, the scheduler, or the stored job is cancelled."""
        if cancel is not None and cancel.cancelled:
            return True
        scheduler = getattr(self.rt, "scheduler", None)
        if scheduler is not None and hasattr(scheduler, "cancel_requested"):
            try:
                if scheduler.cancel_requested(str(job.id)):
                    return True
            except Exception:
                pass
        try:
            return bool(self.store.get(job.id).cancel_requested)
        except Exception:
            return False

    def prepare_sidecar(
        self, job: Job, result: RenderResult, *, cancel: CancelToken | None = None
    ) -> PreparedSidecar | None:
        """Durably write the generation sidecar while the job is still running.

        Called by the scheduler as its pre-completion barrier: a failure here
        propagates so the job is marked failed (never succeeded, no
        ``job.done`` event). The returned object provides result metadata for
        the completion transaction and a rollback if that transaction fails.
        """
        render_id = job.payload.get("render_id")
        if not render_id:
            return None
        with self.db.connect() as db:
            render = self._render_row(db, render_id)
        if render is None:
            raise SidecarError(f"render record missing for {job.id}: {render_id}")
        path = render.get("sidecar_path")
        if not path:
            raise SidecarError(f"render {render_id} has no sidecar_path")
        target = Path(path)
        previous: bytes | None = None
        existed = False
        try:
            if target.is_file():
                existed = True
                previous = target.read_bytes()
        except OSError:
            existed = False
            previous = None
        mastering = self._master_render_audio(render, job, result, cancel_token=cancel)
        if self._cancel_pending(job, cancel):
            # A timeout / lease loss / cancel aborted the completion barrier
            # while mastering ran. The file was not replaced: do not write a
            # succeeded sidecar and do not leave an "applied" mastering result.
            return None
        doc = self._sidecar_doc(render, job, result, audio_mastering=mastering)
        attribution = {
            "preset": doc.get("preset"),
            "checkpoint": doc.get("checkpoint"),
            "lora": doc.get("lora"),
            "source": doc.get("attribution_source"),
        }
        artifact = self._write_sidecar(path, doc)
        if artifact is None:
            raise SidecarError(f"sidecar writer returned no artifact for {path}")
        if isinstance(artifact, SidecarArtifact):
            digest, size = artifact.sha256, artifact.size
        else:
            artifact_path = Path(artifact)
            try:
                data = artifact_path.read_bytes()
            except OSError as exc:
                raise SidecarError(f"sidecar missing after write: {path}") from exc
            if not data:
                raise SidecarError(f"sidecar empty after write: {path}")
            digest, size = hashlib.sha256(data).hexdigest(), len(data)
        prepared = PreparedSidecar(
            path=str(path),
            sha256=digest,
            size=size,
            previous=previous,
            existed=existed,
            service=self,
            audio_mastering=mastering,
            extra_updates={
                "attribution": attribution,
                **{
                    key: job.payload[key]
                    for key in (
                        "frame_plan",
                        "windowing",
                        "option_validation",
                        "follow_up",
                        "gpu_selection",
                    )
                    if job.payload.get(key) is not None
                },
            },
        )
        if self._cancel_pending(job, cancel):
            # Cancellation landed while the sidecar was written: roll it back
            # immediately so an aborted job never leaves a succeeded sidecar.
            try:
                prepared.rollback()
            except Exception as exc:
                logger.warning(
                    "failed to rollback generation sidecar for job %s (%s): %s",
                    job.id,
                    path,
                    exc,
                )
            return None
        return prepared

    def _master_render_audio(
        self,
        render: Mapping[str, Any],
        job: Job,
        result: RenderResult,
        *,
        cancel_token: CancelToken | None = None,
    ) -> dict[str, Any] | None:
        """Master exported video audio to the project loudness target.

        Runs inside the completion barrier (after a successful engine render,
        before the sidecar write and the succeeded transition) so the final
        output file, sidecar and job result all describe the same mastered
        media.  Failures are recorded and never turn a successful render into
        a failed job.
        """
        if not result.success:
            return None
        render_type = str(render.get("type") or "").lower()
        if render_type and render_type != "video":
            return None
        if str(render.get("audio_mode") or "").lower() == AudioMode.NONE.value:
            return {"status": "skipped", "reason": "audio_disabled"}
        output = result.output_path
        if not output:
            return {"status": "skipped", "reason": "missing_output_path"}
        target = Path(str(output))
        if target.suffix.lower() not in (".mp4", ".mov") or not target.is_file():
            return {"status": "skipped", "reason": "output_not_media_file"}
        try:
            from app.audio.mastering import AudioMasteringSettings, master_media_loudness

            settings = AudioMasteringSettings.from_env(data_root=self.rt.settings.data_root)
            def cancel_check() -> bool:
                # Prefer the scheduler's live CancelToken for this run: it
                # stays valid even after the scheduler gives up waiting.
                return self._cancel_pending(job, cancel_token)

            outcome = master_media_loudness(
                target,
                settings=settings,
                allowed_roots=[str(self.rt.settings.data_root)],
                cancel_requested=cancel_check,
            )
            payload = outcome.to_dict()
            warning_reasons = {
                "ffmpeg_unavailable",
                "measure_failed",
                "unmeasurable",
                "verification_failed",
                "verification_measure_failed",
                "mastering_timeout",
                "loudness_target_not_met",
                "gain_limit_exceeded",
            }
            if outcome.status == "error" or outcome.reason in warning_reasons:
                logger.warning(
                    "audio loudness mastering %s for render %s (%s): %s",
                    outcome.status,
                    render.get("id"),
                    outcome.reason,
                    outcome.error,
                )
            return payload
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning(
                "audio loudness mastering crashed for render %s: %s",
                render.get("id"),
                exc,
            )
            return {
                "status": "error",
                "reason": "mastering_exception",
                "error": f"{type(exc).__name__}: {exc}",
                "target_lufs": -16.0,
                "true_peak_db": -1.0,
            }

    @staticmethod
    def _sidecar_ready(path: str | os.PathLike, render_id: str, job_id: str) -> bool:
        target = Path(path)
        if not target.is_file():
            return False
        try:
            doc = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return (
            isinstance(doc, dict)
            and doc.get("schema") == "tela.render.sidecar/1"
            and doc.get("render_id") == render_id
            and doc.get("job_id") == job_id
            and doc.get("status") == "succeeded"
        )

    @staticmethod
    def _result_attribution(result: RenderResult) -> dict[str, Any]:
        """Extract preset/checkpoint/LoRA provenance from engine metadata."""
        meta = result.metadata if isinstance(result.metadata, Mapping) else {}
        sources: list[Mapping[str, Any]] = [meta]
        for key in ("video", "job", "image", "result", "raw"):
            value = meta.get(key)
            if isinstance(value, Mapping):
                sources.append(value)
        preset: str | None = None
        checkpoint: str | None = None
        lora: Any = None
        for source in sources:
            if preset is None:
                candidate = source.get("preset") or source.get("preset_name")
                if isinstance(candidate, str) and candidate.strip():
                    preset = candidate.strip()
            if checkpoint is None:
                for key in ("checkpoint", "checkpoint_file"):
                    candidate = source.get(key)
                    if isinstance(candidate, str) and candidate.strip():
                        checkpoint = candidate.strip()
                        break
                if checkpoint is None:
                    candidate = source.get("model")
                    if (
                        isinstance(candidate, str)
                        and candidate.strip().lower().endswith(".safetensors")
                    ):
                        checkpoint = candidate.strip()
            if lora is None:
                for key in ("lora", "loras"):
                    candidate = source.get(key)
                    if isinstance(candidate, list):
                        lora = candidate
                        break
        return {"preset": preset, "checkpoint": checkpoint, "lora": lora}

    def _serve_preset_attribution(
        self,
        *,
        engine_id: str | None = None,
        observed_checkpoint: str | None = None,
    ) -> dict[str, Any]:
        """Attribute the active/deployment ``tela serve`` profile.

        A real tela 0.5.20 ``/v1/videos`` job only reports ``model``; it does
        not echo preset or LoRA names.  When the backend owns the serve
        process (``TelaServeManager.active_profile``) its actual launch
        profile wins: ``--preset`` files are parsed for ``checkpoint=`` /
        ``lora=`` and explicit profile ``loras`` are merged in; a
        checkpoint-only profile still attributes its checkpoint and LoRA
        list.  Without an active manager profile, ``TELA_SERVE_PRESET`` (or
        ``TELA_PRESET`` / config ``tela_serve_preset``) is parsed as before.
        Nothing is guessed when no profile/preset is configured.
        """
        entry = self.rt.engines.entries.get(engine_id or "")
        is_tela = engine_id == "tela" or (entry is not None and entry.type == "tela")
        if not is_tela:
            return {}
        manager = getattr(self.rt, "tela_serve", None)
        active = getattr(manager, "active_profile", None) if manager is not None else None
        profile_loras: list[dict[str, Any]] | None = None
        if active is not None:
            profile_loras = self._normalize_lora(
                [
                    {"name": name, "weight": weight}
                    for name, weight, _mode in active.loras
                ]
            )
        configured = getattr(self.rt, "tela_serve_preset", None)
        if configured:
            try:
                from app.engine.tela_preflight import (
                    parse_lora_preset_entries,
                    parse_preset_file,
                )

                values = parse_preset_file(configured)
            except Exception as exc:
                logger.warning("tela serve preset attribution unavailable: %s", exc)
                return {}
            raw_lora = values.get("lora") if "lora" in values else None
            preset_checkpoint = values.get("checkpoint") or None
            if (
                observed_checkpoint
                and preset_checkpoint
                and observed_checkpoint != preset_checkpoint
            ):
                logger.warning(
                    "tela serve preset %s checkpoint %s does not match engine-observed "
                    "checkpoint %s; preset/LoRA attribution skipped",
                    Path(str(configured)).name,
                    preset_checkpoint,
                    observed_checkpoint,
                )
                return {}
            preset_lora = parse_lora_preset_entries(raw_lora)
            lora_source = "serve_preset"
            lora: list[dict[str, Any]] | None = preset_lora
            if profile_loras:
                merged: list[dict[str, Any]] = list(preset_lora or [])
                by_name = {item["name"]: index for index, item in enumerate(merged)}
                for item in profile_loras:
                    index = by_name.get(item["name"])
                    if index is None:
                        by_name[item["name"]] = len(merged)
                        merged.append(item)
                    else:
                        merged[index] = item
                lora = merged
                lora_source = "serve_profile"
            elif active is not None and preset_lora is None:
                # A preset without a lora key is still unknown unless the
                # active profile explicitly supplied loras.
                lora = None
            return {
                "preset": Path(str(configured)).name,
                "checkpoint": preset_checkpoint,
                "lora": lora,
                "sources": {
                    "preset": "serve_preset",
                    "checkpoint": "serve_preset",
                    "lora": lora_source,
                },
            }
        if active is not None and active.checkpoint:
            return {
                "preset": None,
                "checkpoint": active.checkpoint,
                "lora": profile_loras if profile_loras is not None else [],
                "sources": {
                    "preset": "serve_profile",
                    "checkpoint": "serve_profile",
                    "lora": "serve_profile",
                },
            }
        return {}

    @staticmethod
    def _normalize_lora(value: Any) -> list[dict[str, Any]]:
        """Normalise engine-reported LoRA entries to ``{name, weight}``."""
        entries: list[dict[str, Any]] = []
        if not isinstance(value, list):
            return entries
        for item in value:
            if isinstance(item, Mapping):
                name = item.get("name")
                if not isinstance(name, str) or not name.strip():
                    continue
                weight_raw = item.get("weight", 1.0)
                try:
                    weight = float(weight_raw)
                except (TypeError, ValueError):
                    weight = 1.0
                entries.append({"name": name.strip(), "weight": weight})
            elif isinstance(item, str) and item.strip():
                name, _, rest = item.strip().partition(":")
                weight = 1.0
                if rest:
                    try:
                        weight = float(rest.split(":", 1)[0])
                    except ValueError:
                        weight = 1.0
                entries.append({"name": name, "weight": weight})
        return entries

    def _sidecar_doc(
        self,
        render: Mapping[str, Any],
        job: Job,
        result: RenderResult,
        *,
        audio_mastering: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        meta = dict(result.metadata or {})
        entry = self.rt.engines.entries.get(render.get("engine") or "")
        attribution = self._result_attribution(result)
        request_checkpoint = render.get("checkpoint")
        request_preset = render.get("preset")
        request_lora = render.get("lora") or []
        request_lora_known = bool(render.get("lora_specified")) or bool(request_lora)
        observed_checkpoint = render.get("observed_checkpoint") or attribution.get("checkpoint")
        observed_preset = render.get("observed_preset") or attribution.get("preset")
        observed_lora_raw = (
            render.get("observed_lora")
            if render.get("observed_lora") is not None
            else attribution.get("lora")
        )
        observed_lora = (
            self._normalize_lora(observed_lora_raw)
            if observed_lora_raw is not None
            else None
        )
        deployment = self._serve_preset_attribution(
            engine_id=render.get("engine"),
            observed_checkpoint=observed_checkpoint,
        )
        deployment_sources = deployment.get("sources") or {}
        serve_source = "serve_preset"

        inferred_checkpoint: str | None = None
        inferred_checkpoint_source = "unknown"
        if observed_checkpoint:
            inferred_checkpoint = observed_checkpoint
            inferred_checkpoint_source = "engine"
        elif deployment.get("checkpoint"):
            inferred_checkpoint = deployment["checkpoint"]
            inferred_checkpoint_source = deployment_sources.get(
                "checkpoint", serve_source
            )
        inferred_preset: str | None = None
        inferred_preset_source = "unknown"
        if observed_preset:
            inferred_preset = observed_preset
            inferred_preset_source = "engine"
        elif "preset" in deployment_sources:
            # An active checkpoint-only serve profile has no preset: that is
            # authoritative (None), not a gap to fill from the request.
            inferred_preset = deployment["preset"]
            inferred_preset_source = deployment_sources.get("preset", serve_source)
        inferred_lora: list[dict[str, Any]] | None = None
        inferred_lora_source = "unknown"
        if observed_lora is not None:
            inferred_lora = observed_lora
            inferred_lora_source = "engine"
        elif deployment.get("lora") is not None:
            inferred_lora = self._normalize_lora(deployment["lora"])
            inferred_lora_source = deployment_sources.get("lora", serve_source)
        # Effective/actual attribution: engine-observed or active serve
        # profile wins over the request; request values only fill gaps and
        # remain available separately as requested_*.
        if inferred_checkpoint:
            checkpoint, checkpoint_source = (
                inferred_checkpoint,
                inferred_checkpoint_source,
            )
        elif request_checkpoint:
            checkpoint, checkpoint_source = request_checkpoint, "request"
        else:
            checkpoint, checkpoint_source = None, "unknown"
        if inferred_preset_source != "unknown":
            preset, preset_source = inferred_preset, inferred_preset_source
        elif request_preset:
            preset, preset_source = request_preset, "request"
        else:
            preset, preset_source = None, "unknown"
        if inferred_lora is not None:
            lora, lora_source = inferred_lora, inferred_lora_source
        elif request_lora_known:
            lora, lora_source = request_lora, "request"
        else:
            lora, lora_source = None, "unknown"
        doc = {
            "schema": "tela.render.sidecar/1",
            "render_id": render["id"],
            "version": render["version"],
            "type": render["type"],
            "shot_id": render["shot_id"],
            "series_id": render["series_id"],
            "job_id": job.id,
            "status": "succeeded",
            "stale": bool(render["stale"]),
            "engine": {
                "id": render["engine"],
                "type": entry.type if entry else "unknown",
                "version": render.get("engine_version") or meta.get("version"),
            },
            "preset": preset,
            "checkpoint": checkpoint,
            "lora": lora,
            "requested_preset": request_preset,
            "requested_checkpoint": request_checkpoint,
            "requested_lora": request_lora if request_lora_known else None,
            "observed_preset": inferred_preset,
            "observed_checkpoint": inferred_checkpoint,
            "observed_lora": inferred_lora,
            "attribution_source": {
                "preset": preset_source,
                "checkpoint": checkpoint_source,
                "lora": lora_source,
            },
            "sampling": render.get("sampling") or {},
            "refs": render.get("refs") or [],
            "seed": render.get("seed"),
            "gpu_index": job.payload.get("gpu_index"),
            "gpu_selection": job.payload.get("gpu_selection"),
            "frames": result.frames or render.get("frames"),
            "fps": render.get("fps"),
            "duration": result.duration,
            "audio_mode": render.get("audio_mode"),
            "audio_present": result.audio_present,
            "provider": render.get("provider"),
            "model": render.get("model"),
            "elapsed": result.elapsed,
            "output": result.output_path,
            "engine_sidecar": result.sidecar_path,
            "spec_hash": meta.get("spec_hash"),
            "prompt": render.get("prompt"),
            "attempts": job.attempts,
            "created_at": render.get("created_at"),
            "completed_at": now_iso(),
        }
        if audio_mastering is not None:
            doc["audio_mastering"] = dict(audio_mastering)
        for key in (
            "frame_plan",
            "windowing",
            "option_validation",
            "follow_up",
            "path_aliasing",
        ):
            value = job.payload.get(key)
            if value is not None:
                doc[key] = value
        if isinstance(meta.get("retry_downgrade"), Mapping):
            doc["retry_downgrade"] = dict(meta["retry_downgrade"])
        if isinstance(meta.get("codepage_diagnostics"), Mapping):
            doc["codepage_diagnostics"] = dict(meta["codepage_diagnostics"])
            diagnosis = meta.get("diagnosis")
            if isinstance(diagnosis, Mapping):
                doc["diagnosis"] = dict(diagnosis)
        option_validation = job.payload.get("option_validation")
        if isinstance(option_validation, Mapping):
            corrections = option_validation.get("corrections")
            if corrections:
                doc["option_corrections"] = list(corrections)
        return doc

    @staticmethod
    def _write_sidecar(
        path: str | os.PathLike | None, doc: Mapping[str, Any]
    ) -> SidecarArtifact | None:
        if not path:
            return None
        target = Path(path)
        data = json.dumps(
            doc, ensure_ascii=False, sort_keys=True, indent=2
        ).encode("utf-8")
        GenerationService._atomic_write_bytes(target, data)
        expected = hashlib.sha256(data).hexdigest()
        try:
            written = target.read_bytes()
        except OSError as exc:
            raise SidecarError(f"sidecar unreadable after write: {target}") from exc
        actual = hashlib.sha256(written).hexdigest()
        if len(written) != len(data) or actual != expected:
            raise SidecarError(f"sidecar checksum mismatch after write: {target}")
        return SidecarArtifact(str(target), actual, len(written))

    @staticmethod
    def _atomic_write_bytes(target: Path, data: bytes) -> None:
        """Write, fsync and atomically rename; the old file survives failures."""
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f"{target.name}.{os.getpid()}.{uuid.uuid4().hex}.part")
        try:
            with open(tmp, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, target)
            GenerationService._fsync_dir(target.parent)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise

    @staticmethod
    def _fsync_dir(directory: Path) -> None:
        """Best-effort directory fsync (unsupported on Windows)."""
        if os.name == "nt":
            return
        try:
            fd = os.open(directory, os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(fd)
        except OSError:
            pass
        finally:
            os.close(fd)

    # ------------------------------------------------------------------
    # submissions
    # ------------------------------------------------------------------
    def _submit(
        self,
        request,
        user: Principal,
        key: str | None,
        content: Any,
        build: Callable[[Any], tuple[dict[str, Any], int]],
    ) -> tuple[dict[str, Any], int]:
        if key is not None and not key.strip():
            raise Error("invalid_key", 422)
        self._ready()
        digest = _digest(content) if key is not None else None
        if key is not None:
            with self.db.connect() as db:
                row = db.execute(
                    "SELECT * FROM idempotency WHERE scope=? AND key=?",
                    (user.id, key),
                ).fetchone()
            if row is not None:
                if row["content_hash"] != digest:
                    raise Error("idempotency_conflict")
                return json.loads(row["response_json"]), row["status"]
        with self.db.write() as db:
            if key is not None:
                row = db.execute(
                    "SELECT * FROM idempotency WHERE scope=? AND key=?",
                    (user.id, key),
                ).fetchone()
                if row is not None:
                    if row["content_hash"] != digest:
                        raise Error("idempotency_conflict")
                    return json.loads(row["response_json"]), row["status"]
            body, status = build(db)
            if key is not None:
                db.execute(
                    """INSERT INTO idempotency(scope,key,content_hash,response_json,status)
                    VALUES(?,?,?,?,?)""",
                    (user.id, key, digest, json.dumps(body), status),
                )
        return body, status

    def submit_shot_render(
        self,
        request,
        user: Principal,
        shot_id: str,
        body: ShotRenderRequest,
        key: str | None,
    ) -> tuple[dict[str, Any], int]:
        self._ready()
        shot = self._shot(shot_id)
        user.check(shot["series_id"])
        prompt = body.prompt or self._latest_prompt(shot_id)
        if not prompt:
            raise Error("prompt_required", 422, shot=shot_id)
        audio_mode, audio_path = self._audio_for(body, shot, body.type)
        content = [request.method, request.url.path, body.model_dump(mode="json")]
        job_key = f"{request.url.path}:{user.id}:{key}" if key else None

        def build(db):
            return self._create_render(
                db,
                render_type=body.type,
                shot_id=shot_id,
                series_id=shot["series_id"],
                target=shot_id,
                prompt=prompt,
                seed=body.seed,
                frames=body.frames,
                fps=body.fps,
                engine=body.engine,
                checkpoint=body.checkpoint,
                preset=body.preset,
                lora=body.lora,
                lora_specified=bool(body.lora) or "lora" in body.model_fields_set,
                sampling=body.sampling,
                refs=body.refs,
                audio_mode=audio_mode,
                audio_path=audio_path,
                provider=body.provider,
                model=body.model,
                priority=body.priority,
                is_redo=False,
                gpu=body.gpu,
                job_key=job_key,
                windowed=body.windowed,
                window_frames=body.window_frames,
                window_overlap_frames=body.window_overlap_frames,
                vram_gb=body.vram_gb,
            )

        return self._submit(request, user, key, content, build)

    def submit_free_render(
        self,
        request,
        user: Principal,
        body: FreeRenderRequest,
        key: str | None,
    ) -> tuple[dict[str, Any], int]:
        self._ready()
        audio_mode, audio_path = self._audio_for(body, None, body.type)
        content = [request.method, request.url.path, body.model_dump(mode="json")]
        job_key = f"{request.url.path}:{user.id}:{key}" if key else None

        def build(db):
            return self._create_render(
                db,
                render_type=body.type,
                shot_id=None,
                series_id=None,
                target="free",
                prompt=body.prompt,
                seed=body.seed,
                frames=body.frames,
                fps=body.fps,
                engine=body.engine,
                checkpoint=body.checkpoint,
                preset=body.preset,
                lora=body.lora,
                lora_specified=bool(body.lora) or "lora" in body.model_fields_set,
                sampling=body.sampling,
                refs=body.refs,
                audio_mode=audio_mode,
                audio_path=audio_path,
                provider=body.provider,
                model=body.model,
                priority=body.priority,
                is_redo=False,
                gpu=body.gpu,
                job_key=job_key,
                windowed=body.windowed,
                window_frames=body.window_frames,
                window_overlap_frames=body.window_overlap_frames,
                vram_gb=body.vram_gb,
            )

        return self._submit(request, user, key, content, build)

    def submit_retake(
        self,
        request,
        user: Principal,
        shot_id: str,
        body: RetakeRequest,
        key: str | None,
    ) -> tuple[dict[str, Any], int]:
        self._ready()
        shot = self._shot(shot_id)
        user.check(shot["series_id"])
        content = [request.method, request.url.path, body.model_dump(mode="json")]
        job_key = f"{request.url.path}:{user.id}:{key}" if key else None

        def build(db):
            base = self._retake_base(db, shot_id, body)
            render_type = body.type or base["type"]
            if render_type not in DEFAULT_FRAMES:
                render_type = "video"
            prompt = body.prompt or base.get("prompt")
            if not prompt:
                raise Error("prompt_required", 422, shot=shot_id)
            seed = body.seed
            if seed is None and base.get("seed") is not None:
                seed = int(base["seed"]) + 1
                # Never reuse a seed already issued for this shot.
                used = {
                    r["seed"]
                    for r in db.execute(
                        "SELECT seed FROM gen_render WHERE shot_id=? AND deleted_at IS NULL",
                        (shot_id,),
                    ).fetchall()
                    if r["seed"] is not None
                }
                while seed in used:
                    seed += 1
            engine = body.engine or base.get("engine") or "mock"
            checkpoint = (
                body.checkpoint if body.checkpoint is not None else base.get("checkpoint")
            )
            preset = body.preset if body.preset is not None else base.get("preset")
            lora_explicit = bool(body.lora) or "lora" in body.model_fields_set
            if lora_explicit:
                lora = body.lora
                lora_specified = True
            else:
                lora = [LoraSpec(**item) for item in base.get("lora") or []]
                lora_specified = bool(base.get("lora_specified")) or bool(lora)
            sampling = body.sampling or base.get("sampling") or {}
            refs = body.refs or base.get("refs") or []
            audio_mode, audio_path = self._audio_for(body, shot, render_type, base)
            return self._create_render(
                db,
                render_type=render_type,
                shot_id=shot_id,
                series_id=shot["series_id"],
                target=shot_id,
                prompt=prompt,
                seed=seed,
                frames=body.frames,
                fps=body.fps,
                engine=engine,
                checkpoint=checkpoint,
                preset=preset,
                lora=lora,
                lora_specified=lora_specified,
                sampling=sampling,
                refs=refs,
                audio_mode=audio_mode,
                audio_path=audio_path,
                provider=body.provider if body.provider is not None else base.get("provider"),
                model=body.model if body.model is not None else base.get("model"),
                priority=body.priority,
                is_redo=True,
                gpu=body.gpu,
                job_key=job_key,
                retake_of=base["id"],
                windowed=body.windowed,
                window_frames=body.window_frames,
                window_overlap_frames=body.window_overlap_frames,
                vram_gb=body.vram_gb,
            )

        return self._submit(request, user, key, content, build)

    def _retake_base(self, db, shot_id: str, body: RetakeRequest) -> dict[str, Any]:
        if body.base_render_id:
            row = db.execute(
                "SELECT * FROM gen_render WHERE id=? AND deleted_at IS NULL",
                (body.base_render_id,),
            ).fetchone()
            if row is None:
                raise Error("not_found", 404, render=body.base_render_id)
            base = render_dict(row)
            if base["shot_id"] != shot_id:
                raise Error(
                    "render_shot_mismatch",
                    409,
                    render=base["id"],
                    shot_id=shot_id,
                )
            return base
        query = "SELECT * FROM gen_render WHERE shot_id=? AND deleted_at IS NULL"
        params: list[Any] = [shot_id]
        if body.type is not None:
            query += " AND type=?"
            params.append(body.type)
        query += " ORDER BY rowid DESC LIMIT 1"
        row = db.execute(query, params).fetchone()
        if row is None:
            raise Error("retake_no_base", 409, shot=shot_id)
        return render_dict(row)

    def _prepare_tela_video_spec(
        self,
        spec: RenderSpec,
        *,
        windowed: bool,
        window_frames: int | None,
        window_overlap_frames: int,
        vram_gb: float | None,
    ) -> tuple[RenderSpec, dict[str, Any]]:
        """Apply P1-1/P1-3/P1-2 validation to a tela video RenderSpec."""
        from app.engine.tela import prepare_video_submission, spec_from_video_payload
        from app.engine.tela_frames import DEFAULT_WINDOW_FRAMES, single_max_frames

        extra = dict(spec.extra or {})
        if vram_gb is not None:
            extra["vram_gb"] = float(vram_gb)
        if window_frames is not None:
            extra["window_frames"] = int(window_frames)
            extra["window_overlap"] = int(window_overlap_frames)
        elif windowed:
            resolved = (
                single_max_frames(float(vram_gb))
                if vram_gb is not None
                else DEFAULT_WINDOW_FRAMES
            )
            extra["window_frames"] = int(resolved)
            extra["window_overlap"] = int(window_overlap_frames)
        provisional = replace(spec, extra=extra)
        ref_root = Path(self.rt.output_dir) / "refs"
        try:
            # Validate with rehydrated data URIs: persisted tokens are not
            # paths and must never reach the engine or trip path validation
            # (issue #9).
            resolved_sampling = resolve_sampling(provisional.sampling, root=ref_root)
            resolved_refs = resolve_refs(provisional.refs, root=ref_root)
        except RefError as exc:
            raise Error(
                "invalid_input",
                422,
                fields=["sampling"],
                reason=str(exc),
            ) from None
        validation_spec = replace(
            provisional, sampling=resolved_sampling, refs=resolved_refs
        )
        prepared = prepare_video_submission(
            validation_spec,
            env=os.environ,
            data_root=self.rt.settings.data_root,
        )
        if not prepared.ok:
            first = prepared.errors[0]
            raise Error(
                str(first.get("code") or "invalid_request"),
                422,
                message=str(first.get("message") or "invalid tela video options"),
                errors=list(prepared.errors),
                warnings=list(prepared.warnings),
            )
        final_spec = spec_from_video_payload(validation_spec, prepared.payload)
        try:
            # Persist short refstore:// tokens again for the job payload; the
            # scheduler/worker rehydrate them right before the engine call.
            token_sampling, _stored_sampling = materialize_sampling(
                final_spec.sampling, root=ref_root
            )
            token_refs, _stored_refs = materialize_refs(
                list(final_spec.refs), root=ref_root
            )
        except RefError as exc:
            raise Error(
                "invalid_input",
                422,
                fields=["sampling"],
                reason=str(exc),
            ) from None
        final_spec = replace(
            final_spec, sampling=token_sampling, refs=token_refs
        )
        diagnostics: dict[str, Any] = {}
        if prepared.frame_plan is not None:
            diagnostics["frame_plan"] = prepared.frame_plan
        window_plan = prepared.window_plan or {}
        if (
            windowed
            or window_frames is not None
            or window_plan.get("windowed")
            or window_plan.get("needs_windowed")
            or window_plan.get("auto_windowed")
        ):
            diagnostics["windowing"] = window_plan
        if prepared.option_validation is not None:
            diagnostics["option_validation"] = prepared.option_validation
        if prepared.follow_up is not None:
            diagnostics["follow_up"] = prepared.follow_up
        if prepared.path_aliasing is not None:
            diagnostics["path_aliasing"] = prepared.path_aliasing
        return final_spec, diagnostics

    def _window_plan_for_other_engines(
        self,
        spec: RenderSpec,
        *,
        render_type: str,
        windowed: bool,
        window_frames: int | None,
        window_overlap_frames: int,
        vram_gb: float | None,
    ) -> tuple[RenderSpec, dict[str, Any]]:
        """Validate opt-in windowing params without altering mock frame counts."""
        from app.engine.tela import build_video_frame_plan
        from app.engine.tela_frames import DEFAULT_WINDOW_FRAMES, single_max_frames

        resolved = window_frames
        if resolved is None and windowed:
            resolved = (
                single_max_frames(float(vram_gb))
                if vram_gb is not None
                else DEFAULT_WINDOW_FRAMES
            )
        plan = build_video_frame_plan(
            frames=spec.frames,
            fps=spec.fps,
            static=render_type != "video",
            vram_gb=vram_gb,
            window_frames=resolved,
            window_overlap=window_overlap_frames,
            snap_frames=False,
        )
        if plan["errors"]:
            first = plan["errors"][0]
            raise Error(
                str(first.get("code") or "invalid_window_plan"),
                422,
                message=str(first.get("message") or "invalid window plan"),
                errors=list(plan["errors"]),
            )
        extra = dict(spec.extra or {})
        if resolved is not None:
            extra["window_frames"] = int(resolved)
            extra["window_overlap"] = int(window_overlap_frames)
        final_spec = replace(spec, extra=extra) if extra != dict(spec.extra or {}) else spec
        return final_spec, {"windowing": plan.get("window_plan")}

    def _create_render(
        self,
        db,
        *,
        render_type: str,
        shot_id: str | None,
        series_id: str | None,
        target: str,
        prompt: str,
        seed: int | None,
        frames: int | None,
        fps: float | None,
        engine: str,
        checkpoint: str | None,
        preset: str | None,
        lora: list[LoraSpec],
        lora_specified: bool,
        sampling: Mapping[str, Any],
        refs: list[Any],
        audio_mode: str,
        audio_path: str | None,
        provider: str | None,
        model: str | None,
        priority: int,
        is_redo: bool,
        gpu: GpuSpec | None,
        job_key: str | None,
        retake_of: str | None = None,
        windowed: bool = False,
        window_frames: int | None = None,
        window_overlap_frames: int = 39,
        vram_gb: float | None = None,
    ) -> tuple[dict[str, Any], int]:
        if job_key:
            row = db.execute(
                "SELECT data_json FROM gen_job WHERE idempotency_key=?", (job_key,)
            ).fetchone()
            if row is not None:
                job = Job.from_dict(json.loads(row["data_json"]))
                return self._response_from_job(db, job), 202
        entry = self._engine_entry(engine)
        frames = frames or DEFAULT_FRAMES.get(render_type, 294)
        fps = float(fps or DEFAULT_FPS)
        if shot_id is None:
            version = 1
        else:
            version = db.execute(
                "SELECT COALESCE(MAX(version),0)+1 FROM gen_render WHERE shot_id=? AND type=?",
                (shot_id, render_type),
            ).fetchone()[0]
        render_id = "r_" + uuid.uuid4().hex[:12]
        job_id = "job_" + uuid.uuid4().hex[:12]
        try:
            ref_tokens, stored_refs = materialize_refs(
                refs, root=self.rt.output_dir / "refs"
            )
        except RefError as exc:
            raise Error(
                "invalid_input",
                422,
                fields=["refs"],
                reason=str(exc),
            ) from None
        try:
            sampling_tokens, stored_sampling = materialize_sampling(
                sampling, root=self.rt.output_dir / "refs"
            )
        except RefError as exc:
            raise Error(
                "invalid_input",
                422,
                fields=["sampling"],
                reason=str(exc),
            ) from None
        if seed is None:
            seed = int(hashlib.sha256(render_id.encode()).hexdigest()[:8], 16)
        vram_mb, gpu_mode, preemptible = self._gpu_fields(render_type, gpu)
        gpu_selection = self._gpu_selection(gpu, engine_type=entry.type)
        lease_request = LeaseRequest(
            owner=job_id,
            vram_mb=vram_mb,
            mode=gpu_mode,
            preemptible=preemptible,
            tag=RENDER_TAG,
            gpu_index=gpu_selection["gpu_index"],
        )
        admitted, admission_reason = self.rt.gpu.can_admit(lease_request)
        if gpu is not None and gpu.require_immediate and not admitted:
            raise Error(
                "gpu_busy",
                409,
                reason=admission_reason,
                vram_mb=vram_mb,
                mode=gpu_mode,
            )
        spec = RenderSpec(
            prompt=prompt,
            refs=ref_tokens,
            frames=frames,
            fps=fps,
            seed=seed,
            audio=AudioMode(audio_mode),
            audio_path=audio_path if audio_mode == AudioMode.PATH.value else None,
            lora=tuple((item.name, item.weight) for item in lora),
            sampling=sampling_tokens,
            checkpoint=checkpoint,
            preset=preset,
            output_dir=str(self.rt.output_dir),
            output_name=render_id,
            extra={"render_id": render_id, "render_type": render_type},
        )
        diagnostics: dict[str, Any] = {}
        window_requested = bool(
            windowed or window_frames is not None or vram_gb is not None
        )
        try:
            if entry.type == "tela" and render_type == "video":
                spec, diagnostics = self._prepare_tela_video_spec(
                    spec,
                    windowed=windowed,
                    window_frames=window_frames,
                    window_overlap_frames=window_overlap_frames,
                    vram_gb=vram_gb,
                )
                frames = spec.frames
            elif window_requested:
                spec, diagnostics = self._window_plan_for_other_engines(
                    spec,
                    render_type=render_type,
                    windowed=windowed,
                    window_frames=window_frames,
                    window_overlap_frames=window_overlap_frames,
                    vram_gb=vram_gb,
                )
        except Error:
            raise
        except Exception as exc:  # pragma: no cover - defensive
            raise Error(
                "invalid_input",
                422,
                fields=["window_frames"],
                reason=f"{type(exc).__name__}: {exc}",
            ) from exc
        now = now_iso()
        sidecar_path = str(Path(self.rt.output_dir) / f"{render_id}.sidecar.json")
        superseded: list[str] = []
        if shot_id is not None:
            old_ids = [
                r["id"]
                for r in db.execute(
                    "SELECT id FROM gen_render WHERE shot_id=? AND type=? AND stale=0 "
                    "AND deleted_at IS NULL",
                    (shot_id, render_type),
                ).fetchall()
            ]
            if old_ids:
                db.execute(
                    """UPDATE gen_render SET stale=1, stale_reason=?, superseded_by=?,
                    updated_at=? WHERE shot_id=? AND type=? AND stale=0""",
                    ("superseded", render_id, now, shot_id, render_type),
                )
                self._mirror_render_status(db, old_ids, "stale")
                superseded.extend(old_ids)
            if render_type == "first_frame":
                video_ids = [
                    r["id"]
                    for r in db.execute(
                        "SELECT id FROM gen_render WHERE shot_id=? AND type='video' "
                        "AND stale=0 AND deleted_at IS NULL",
                        (shot_id,),
                    ).fetchall()
                ]
                if video_ids:
                    db.execute(
                        """UPDATE gen_render SET stale=1, stale_reason='first_frame_replaced',
                        superseded_by=?, updated_at=? WHERE shot_id=? AND type='video' AND stale=0""",
                        (render_id, now, shot_id),
                    )
                    self._mirror_render_status(db, video_ids, "stale")
                    superseded.extend(video_ids)
        lora_doc = [item.model_dump(mode="json") for item in lora]
        db.execute(
            """INSERT INTO gen_render(id,shot_id,series_id,type,version,job_id,prompt,seed,
            frames,fps,engine,engine_version,checkpoint,preset,lora_json,lora_specified,sampling_json,refs_json,
            provider,model,audio_mode,audio_path,status,stale,sidecar_path,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                render_id,
                shot_id,
                series_id,
                render_type,
                version,
                job_id,
                prompt,
                seed,
                frames,
                fps,
                entry.id,
                None,
                checkpoint,
                preset,
                json.dumps(lora_doc),
                int(bool(lora_specified)),
                json.dumps(stored_sampling),
                json.dumps(stored_refs),
                provider,
                model,
                audio_mode,
                audio_path,
                "queued",
                0,
                sidecar_path,
                now,
                now,
            ),
        )
        db.execute(
            "INSERT INTO render(id,shot_id,prompt_id,version,path,status) VALUES(?,?,?,?,?,?)",
            (render_id, shot_id, None, version, None, "queued"),
        )
        payload = {
            "render_id": render_id,
            "shot_id": shot_id,
            "series_id": series_id,
            "target": target,
            "engine": entry.id,
            "type": render_type,
            "version": version,
            "provider": provider,
            "model": model,
            "retake_of": retake_of,
            "spec": spec.to_dict(),
            "gpu_index": gpu_selection["gpu_index"],
            "gpu_selection": gpu_selection,
        }
        for key, value in diagnostics.items():
            if value is not None:
                payload[key] = value
        created_at = time.time()
        job = Job(
            id=job_id,
            kind="render",
            payload=payload,
            priority=priority,
            created_at=created_at,
            available_at=created_at,
            max_attempts=self.queue.policy.max_attempts,
            idempotency_key=job_key,
            group_key=spec.group_key,
            is_redo=is_redo,
            vram_mb=vram_mb,
            gpu_mode=gpu_mode,
            preemptible=preemptible,
        )
        stored, cursor = self.store.insert_into(db, job)
        response = self._response_from_job(
            db,
            stored,
            cursor=cursor,
            admitted=admitted,
            admission_reason=admission_reason,
            superseded=superseded,
        )
        return response, 202

    def _response_from_job(
        self,
        db,
        job: Job,
        *,
        cursor: int | None = None,
        admitted: bool | None = None,
        admission_reason: str | None = None,
        superseded: list[str] | None = None,
    ) -> dict[str, Any]:
        render_id = job.payload.get("render_id")
        render = self._render_row(db, render_id)
        if admitted is None:
            admitted, admission_reason = self.rt.gpu.can_admit(
                LeaseRequest(
                    owner=job.id,
                    vram_mb=job.vram_mb,
                    mode=job.gpu_mode,
                    preemptible=job.preemptible,
                    tag=RENDER_TAG,
                    gpu_index=job.payload.get("gpu_index"),
                )
            )
        since = max((cursor or 1) - 1, 0)
        gpu_doc: dict[str, Any] = {
            "vram_mb": job.vram_mb,
            "mode": job.gpu_mode,
            "preemptible": job.preemptible,
        }
        if job.payload.get("gpu_index") is not None:
            gpu_doc["gpu_index"] = job.payload.get("gpu_index")
            gpu_doc["selection"] = job.payload.get("gpu_selection")
        gpu_doc["admitted"] = admitted
        gpu_doc["reason"] = admission_reason
        doc = {
            "id": job.id,
            "job_id": job.id,
            "status": job.state.value,
            "type": job.kind,
            "render_id": render_id,
            "render_type": render["type"] if render else job.payload.get("type"),
            "render_version": render["version"] if render else job.payload.get("version"),
            "shot_id": job.payload.get("shot_id"),
            "series_id": job.payload.get("series_id"),
            "seed": render["seed"] if render else None,
            "priority": job.priority,
            "is_redo": job.is_redo,
            "version": job.version,
            "gpu": gpu_doc,
            "events": f"/api/v1/events?since={since}",
        }
        if superseded is not None:
            doc["superseded"] = superseded
        return doc

    # ------------------------------------------------------------------
    # engines
    # ------------------------------------------------------------------
    def list_engines(self) -> list[dict[str, Any]]:
        self._ready()
        return self.rt.engines.list_engines()

    def probe_engine(self, engine_id: str) -> dict[str, Any]:
        self._ready()
        result = self.rt.engines.probe(engine_id)
        health = result.get("health") or {}
        capability = result.get("capability") or {}
        if not health.get("ok") or capability.get("error"):
            with self.db.write() as db:
                events.append(
                    db,
                    "engine.down",
                    engine_id,
                    {
                        "status": health.get("status"),
                        "error": health.get("error") or capability.get("error"),
                    },
                    None,
                )
        return result

    def free_engine(self, engine_id: str) -> dict[str, Any]:
        self._ready()
        return self.rt.engines.free(engine_id)

    def tela_serve_status(self) -> dict[str, Any]:
        self._ready()
        return self.rt.tela_serve.status()

    def tela_serve_logs(self, tail: int = 100) -> dict[str, Any]:
        self._ready()
        return self.rt.tela_serve.logs(tail)

    def tela_serve_start(self, profile: TelaServeProfile | None = None) -> dict[str, Any]:
        self._ready()
        manager = self.rt.tela_serve
        target = manager.default_profile if profile is None else profile
        # Same profile while the process is alive and ready -> reused; a
        # changed profile or a dead process -> restarted.
        # Runs in the background so a hanging start never blocks uvicorn
        # shutdown / lifespan; callers poll GET /engines/tela/serve.
        return manager.request_start(target)

    async def tela_serve_stop(self, reason: str = "api") -> dict[str, Any]:
        self._ready()
        return await self.rt.tela_serve.stop(reason)

    def _studio_job_engine_id(self, job_id: str) -> str | None:
        """Resolve the engine video job id recorded for a Studio job, if any."""
        with self.db.connect() as db:
            row = db.execute(
                "SELECT data_json FROM gen_job WHERE id=?", (job_id,)
            ).fetchone()
        if row is None:
            return None
        try:
            data = json.loads(row["data_json"])
        except (TypeError, ValueError):
            return None
        if not isinstance(data, Mapping):
            return None
        result = data.get("result")
        candidates: list[Any] = []
        if isinstance(result, Mapping):
            candidates.append(result.get("job_id"))
            metadata = result.get("metadata")
            if isinstance(metadata, Mapping):
                candidates.append(metadata.get("job_id"))
        payload = data.get("payload")
        if isinstance(payload, Mapping):
            candidates.append(payload.get("engine_job_id"))
        for candidate in candidates:
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
        return None

    async def tela_cancel_render(
        self, user: Principal, job_id: str, *, force_restart: bool = False
    ) -> dict[str, Any]:
        """Cancel via ``DELETE /v1/videos/{id}``; optional restart as last resort.

        ``job_id`` may be a Studio job id (series ownership is enforced) or a
        raw engine job id (admin only). ``force_restart`` always requires
        admin because it interrupts every job on the shared engine.
        """
        self._ready()
        raw_job_id = str(job_id or "").strip()
        if not raw_job_id:
            raise Error("invalid_request", 422, field="job_id")
        if force_restart and not user.has_scope("admin"):
            raise Error("forbidden", 403, reason="force_restart_requires_admin")
        with self.db.connect() as db:
            row = db.execute(
                "SELECT series_id FROM job WHERE id=?", (raw_job_id,)
            ).fetchone()
        engine_job_id = raw_job_id
        if row is not None:
            user.check(row["series_id"])
            resolved = self._studio_job_engine_id(raw_job_id)
            if not resolved:
                raise Error(
                    "engine_job_unknown",
                    409,
                    job=raw_job_id,
                    hint="该 Studio job 尚无已记录的引擎 job id；请改用 POST /jobs/{job_id}/cancel。",
                )
            engine_job_id = resolved
        elif not user.has_scope("admin"):
            raise Error("forbidden", 403, reason="raw_engine_job_requires_admin")
        manager = self.rt.tela_serve
        base_url = manager.base_url or self.rt.engines.tela_url
        adapter = self.rt.engines.tela_adapter(base_url=base_url)
        try:
            result = await manager.cancel_render(
                engine_job_id, adapter, force_restart=force_restart
            )
        finally:
            close = getattr(adapter, "close", None)
            if callable(close):
                close()
        result["engine_job_id"] = engine_job_id
        if engine_job_id != raw_job_id:
            result["studio_job_id"] = raw_job_id
        return result

    # ------------------------------------------------------------------
    # jobs
    # ------------------------------------------------------------------
    @staticmethod
    def _with_file_flags(render: dict[str, Any]) -> dict[str, Any]:
        sidecar = render.get("sidecar_path")
        output = render.get("output_path")
        render["sidecar_exists"] = bool(sidecar and Path(sidecar).is_file())
        render["output_exists"] = bool(output and Path(output).is_file())
        return render

    def _enrich_job(self, db, row: Mapping[str, Any]) -> dict[str, Any]:
        out = dict(row)
        job_row = db.execute(
            "SELECT * FROM gen_job WHERE id=?", (row["id"],)
        ).fetchone()
        if job_row is not None:
            job = Job.from_dict(json.loads(job_row["data_json"]))
            last_error_detail = (
                error_detail(redact(job.last_error, limit=2000)) if job.last_error else None
            )
            gpu_doc: dict[str, Any] = {
                "vram_mb": job.vram_mb,
                "mode": job.gpu_mode,
                "preemptible": job.preemptible,
            }
            if job.payload.get("gpu_index") is not None:
                gpu_doc["gpu_index"] = job.payload.get("gpu_index")
                gpu_doc["selection"] = job.payload.get("gpu_selection")
            out.update(
                {
                    "kind": job.kind,
                    "version": job.version,
                    "attempts": job.attempts,
                    "max_attempts": job.max_attempts,
                    "is_redo": job.is_redo,
                    "consecutive_failures": job.consecutive_failures,
                    "cancel_requested": job.cancel_requested,
                    "last_error": redact(job.last_error),
                    "last_error_detail": last_error_detail,
                    "gpu": gpu_doc,
                    "engine": job.payload.get("engine"),
                    "render_id": job.payload.get("render_id"),
                    "shot_id": job.payload.get("shot_id"),
                    "render_type": job.payload.get("type"),
                    "result": job.result,
                }
            )
            render_id = job.payload.get("render_id")
            if render_id:
                render = self._render_row(db, render_id)
                if render is not None:
                    render = self._with_file_flags(render)
                out["render"] = render
                out["render_status"] = render["status"] if render else None
                out["render_version"] = render["version"] if render else None
                out["render_stale"] = render["stale"] if render else None
        return out

    def list_jobs(
        self, user: Principal, status: str | None = None
    ) -> list[dict[str, Any]]:
        self._ready()
        with self.db.connect() as db:
            query = (
                "SELECT id,type,target,priority,status,retry_count,error,created_at,"
                "started_at,finished_at,series_id FROM job WHERE "
                "(? IS NULL OR series_id IN (SELECT value FROM json_each(?)))"
            )
            params: list[Any] = [user.series, user.series]
            if status is not None:
                query += " AND status=?"
                params.append(status)
            query += " ORDER BY created_at, id"
            rows = db.execute(query, params).fetchall()
            return [self._enrich_job(db, dict(row)) for row in rows]

    def get_job(self, user: Principal, job_id: str) -> dict[str, Any]:
        self._ready()
        with self.db.connect() as db:
            row = db.execute("SELECT * FROM job WHERE id=?", (job_id,)).fetchone()
            if row is None:
                raise Error("not_found", 404, job=job_id)
            user.check(row["series_id"])
            detail = self._enrich_job(db, dict(row))
            event_rows = db.execute(
                "SELECT cursor,type,payload_json,created_at FROM event WHERE target=? ORDER BY cursor",
                (job_id,),
            ).fetchall()
            detail["events"] = [
                {
                    "cursor": ev["cursor"],
                    "type": ev["type"],
                    "payload": json.loads(ev["payload_json"]),
                    "created_at": ev["created_at"],
                }
                for ev in event_rows
            ]
        return detail

    def _job_series(self, job_id: str) -> str | None:
        with self.db.connect() as db:
            row = db.execute("SELECT series_id FROM job WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise Error("not_found", 404, job=job_id)
        return row["series_id"]

    def _current_version(self, job_id: str) -> int | None:
        with self.db.connect() as db:
            row = db.execute(
                "SELECT data_json FROM gen_job WHERE id=?", (job_id,)
            ).fetchone()
        if row is None:
            return None
        return int(json.loads(row["data_json"])["version"])

    def cancel_job(
        self, user: Principal, job_id: str, expected_version: int | None = None
    ) -> dict[str, Any]:
        self._ready()
        user.check(self._job_series(job_id))
        try:
            job = self.store.get(job_id)
        except NotFound:
            raise Error("not_found", 404, job=job_id) from None
        if job.state in TERMINAL:
            raise Error("job_not_cancellable", 409, state=job.state.value)
        if expected_version is not None and job.version != expected_version:
            raise Error("stale_version", 409, current_version=job.version)
        try:
            updated = self.queue.cancel(job_id, expected_version=expected_version)
        except NotFound:
            raise Error("not_found", 404, job=job_id) from None
        except VersionConflict:
            raise Error(
                "stale_version", 409, current_version=self._current_version(job_id)
            ) from None
        except InvalidTransition:
            raise Error("job_not_cancellable", 409) from None
        scheduler = self.rt.scheduler
        with scheduler._lock:
            token = scheduler._tokens.get(job_id)
        if token is not None:
            token.cancel("user")
        # A running job stops cooperatively (scheduler poll + engine cancel
        # token). Wait up to cancel_grace so the response reports the settled
        # state deterministically: normally ``cancelled``; if the engine has
        # not acknowledged yet the job is still ``running`` with
        # ``cancel_requested=True``. Queued/parked jobs were already
        # transitioned to ``cancelled`` by queue.cancel().
        current = updated
        if updated.state is JobState.RUNNING:
            grace = max(0.0, float(scheduler.config.cancel_grace))
            deadline = time.monotonic() + grace
            while True:
                try:
                    current = self.store.get(job_id)
                except NotFound:
                    raise Error("not_found", 404, job=job_id) from None
                if current.state in TERMINAL:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(0.01, remaining))
        result = self.get_job(user, job_id)
        result["cancel_requested"] = bool(current.cancel_requested)
        return result

    def patch_job(
        self, user: Principal, job_id: str, body: JobPatchRequest
    ) -> dict[str, Any]:
        self._ready()
        user.check(self._job_series(job_id))
        try:
            job = self.store.get(job_id)
        except NotFound:
            raise Error("not_found", 404, job=job_id) from None
        if job.state in TERMINAL:
            raise Error("job_not_editable", 409, state=job.state.value)
        if body.expected_version is not None and job.version != body.expected_version:
            raise Error("stale_version", 409, current_version=job.version)
        changes: dict[str, Any] = {}
        if body.priority is not None:
            changes["priority"] = body.priority
        try:
            self.store.compare_and_set(job.evolve(**changes), job.version)
        except VersionConflict:
            raise Error(
                "stale_version", 409, current_version=self._current_version(job_id)
            ) from None
        except InvalidTransition:
            raise Error("job_not_editable", 409) from None
        return self.get_job(user, job_id)

    # ------------------------------------------------------------------
    # renders
    # ------------------------------------------------------------------
    def get_render(self, user: Principal, render_id: str) -> dict[str, Any]:
        self._ready()
        with self.db.connect() as db:
            render = self._render_row(db, render_id)
        if render is None:
            raise Error("not_found", 404, render=render_id)
        user.check(render["series_id"])
        return self._with_file_flags(render)

    def delete_render(
        self,
        user: Principal,
        render_id: str,
        *,
        force: bool = False,
        cascade: bool = False,
        force_unblock: bool = False,
        unblock_reason: str | None = None,
    ) -> dict[str, Any]:
        self._ready()
        from .deletion import delete_render_request

        return delete_render_request(
            self.db,
            self.rt.settings,
            user,
            render_id,
            force=force,
            cascade=cascade,
            force_unblock=force_unblock,
            unblock_reason=unblock_reason,
        )

    def list_shot_renders(self, user: Principal, shot_id: str) -> list[dict[str, Any]]:
        self._ready()
        shot = self._shot(shot_id)
        user.check(shot["series_id"])
        with self.db.connect() as db:
            rows = db.execute(
                "SELECT * FROM gen_render WHERE shot_id=? AND deleted_at IS NULL "
                "ORDER BY rowid",
                (shot_id,),
            ).fetchall()
            return [render_dict(row) for row in rows]
