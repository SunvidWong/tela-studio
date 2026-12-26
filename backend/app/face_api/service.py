"""Face swap job service: create, query, cancel, history, status, runtime."""

from __future__ import annotations

import json
import logging
import os
import queue
import random
import shutil
import threading
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import Request

from ..core import idempotency
from ..core.auth import Principal
from ..core.errors import Error
from ..image_api.comfyui import load_comfy_config
from ..library import migrations as library_migrations
from ..library import paths as library_paths
from . import migrations
from .character_swap import (
    DEFAULT_MAX_FRAMES,
    DEFAULT_MAX_PIXELS,
    ENV_MAX_FRAMES,
    ENV_MAX_PIXELS,
    align_frame_count_17n5,
    snap_dimension,
)
from .character_swap import (
    DEFAULT_MODELS as CHARACTER_SWAP_MODELS,
)
from .character_swap import (
    DEFAULT_STEPS as CHARACTER_SWAP_STEPS,
)
from .comfyui import ComfyUIError, status_payload
from .media import MediaCommandError, MediaTools
from .pipeline import (
    JOB_STATUSES,
    TERMINAL_STATUSES,
    comfy_client_for_state,
    fetch_job,
    fetch_job_row,
    run_job,
    serialize_job,
)
from .schemas import FaceSwapJobRequest, FaceSwapMaxSeed
from .workflow import (
    DEFAULT_DENOISE,
    DEFAULT_MODELS,
    DEFAULT_PROMPT,
    normalize_optional_name,
)

logger = logging.getLogger("tela.face_swap")


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def ensure_ready(request: Request) -> None:
    """Lazily apply face swap + library schema extensions (idempotent)."""

    state = request.app.state
    if getattr(state, "face_schema_ready", False):
        return
    with state.db.write() as db:
        migrations.apply(db)
        library_migrations.apply(db)
    state.face_schema_ready = True
    state.library_schema_ready = True


def _table_exists(db, name: str) -> bool:
    row = db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def _loads_json(raw: Any, default: Any = None) -> Any:
    if raw is None:
        return default
    if isinstance(raw, (dict, list, int, float, bool)):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


def _cleanup_orphan_assets(db, data_root: Path, job_id: str) -> None:
    """Delete library assets created by an interrupted job (best effort)."""

    if not _table_exists(db, "library_asset"):
        return
    rows = db.execute(
        "SELECT id,path,metadata_json FROM library_asset WHERE source IN ('face_swap','face_swap_compare')"
    ).fetchall()
    root = data_root.resolve()
    for row in rows:
        metadata = _loads_json(row["metadata_json"], {})
        if not isinstance(metadata, dict) or metadata.get("job_id") != job_id:
            continue
        db.execute("DELETE FROM library_asset WHERE id=?", (row["id"],))
        relative = row["path"]
        if not relative:
            continue
        try:
            target = (root / str(relative)).resolve()
            if target.is_relative_to(root):
                target.unlink(missing_ok=True)
        except OSError:  # pragma: no cover - defensive cleanup
            pass


def recover_interrupted_jobs(db, *, data_root: Path | str | None = None) -> int:
    """Mark non-terminal face swap jobs from a previous process as failed.

    Called from the app lifespan right after ``db.init()`` (like the lip-sync
    and Resolve bridge orphan recovery helpers).  Each orphaned job becomes
    ``failed`` with ``error.code="interrupted_by_restart"`` (resubmittable),
    its partial library assets are removed and its temp workdir is cleaned.
    """

    if not _table_exists(db, "face_swap_job"):
        return 0
    rows = [
        dict(row)
        for row in db.execute(
            "SELECT * FROM face_swap_job WHERE status NOT IN ('completed','failed','cancelled')"
        ).fetchall()
    ]
    if not rows:
        return 0
    stamp = now_iso()
    root = Path(data_root).resolve() if data_root is not None else None
    for row in rows:
        progress = _loads_json(row.get("progress_json"), {})
        if not isinstance(progress, dict):
            progress = {}
        progress.update(
            {
                "stage": "failed",
                "message": f"interrupted_by_restart: previous status {row.get('status')}",
                "updated_at": stamp,
            }
        )
        error = {
            "code": "interrupted_by_restart",
            "message": "Face swap job was interrupted by a backend restart; submit a new job to retry",
            "details": {
                "job_id": row.get("id"),
                "previous_status": row.get("status"),
                "recoverable": True,
            },
        }
        db.execute(
            "UPDATE face_swap_job SET status='failed', error_json=?, progress_json=?, "
            "finished_at=?, updated_at=? WHERE id=? AND status NOT IN ('completed','failed','cancelled')",
            (_dumps(error), _dumps(progress), stamp, stamp, row.get("id")),
        )
        if root is not None:
            _cleanup_orphan_assets(db, root, str(row.get("id")))
            if not keep_workdir_for_data_root(root):
                workdir = (root / "temp" / "face-swap" / str(row.get("id"))).resolve()
                if workdir.is_relative_to(root):
                    shutil.rmtree(workdir, ignore_errors=True)
    return len(rows)


def keep_workdir_for_data_root(data_root: Path) -> bool:
    """Keep temp workdirs when TELA_FACE_SWAP_KEEP_WORKDIR is set (startup recovery)."""

    return (os.getenv("TELA_FACE_SWAP_KEEP_WORKDIR") or "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


class FaceSwapRuntime:
    """Single-worker serial GPU queue (one ComfyUI shot at a time)."""

    def __init__(self, app_state: Any):
        self.app_state = app_state
        self._queue: queue.Queue[tuple[str, threading.Event] | None] = queue.Queue()
        self._events: dict[str, threading.Event] = {}
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._loop, name="tela-face-swap", daemon=True)
            self._thread.start()

    def enqueue(self, job_id: str) -> None:
        self.start()
        with self._lock:
            event = self._events.setdefault(job_id, threading.Event())
        self._queue.put((job_id, event))

    def cancel(self, job_id: str) -> None:
        with self._lock:
            event = self._events.get(job_id)
        if event is not None:
            event.set()

    def shutdown(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            self._queue.put(None)

    def _loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            job_id, event = item
            try:
                run_job(self.app_state, job_id, event)
            except Exception:  # pragma: no cover - run_job catches its own errors
                logger.exception("face swap worker crashed on job %s", job_id)
            finally:
                with self._lock:
                    self._events.pop(job_id, None)


def _runtime(app_state: Any) -> Any:
    override = getattr(app_state, "face_swap_runtime", None)
    if override is not None:
        return override
    runtime = getattr(app_state, "face_swap_runtime_default", None)
    if runtime is None:
        runtime = FaceSwapRuntime(app_state)
        app_state.face_swap_runtime_default = runtime
    runtime.start()
    return runtime


def resolve_params(body: FaceSwapJobRequest) -> dict[str, Any]:
    """Resolve request defaults into the stored parameter snapshot."""

    mode = body.mode
    if body.denoise is not None:
        denoise = float(body.denoise)
    elif mode == "character_swap":
        denoise = 1.0
    else:
        denoise = DEFAULT_DENOISE.get(mode, 0.18)
    seed = int(body.seed) if body.seed is not None else random.SystemRandom().randint(0, FaceSwapMaxSeed)
    explicit_prompt = (body.prompt or "").strip()
    if mode == "character_swap":
        prompt = explicit_prompt
        if not explicit_prompt and not body.details and not body.auto_details:
            raise Error(
                "invalid_input",
                422,
                fields=["details"],
                reason="details_required_for_character_swap",
            )
    else:
        prompt = explicit_prompt or DEFAULT_PROMPT
    steps = (
        int(body.steps)
        if body.steps is not None
        else (CHARACTER_SWAP_STEPS if mode == "character_swap" else 8)
    )
    unet = normalize_optional_name(body.unet, DEFAULT_MODELS["unet"])
    if not unet:
        raise Error("invalid_input", 422, fields=["unet"])
    lora = normalize_optional_name(body.lora, DEFAULT_MODELS["lora"])
    turbo_default = CHARACTER_SWAP_MODELS["turbo_lora"] if mode == "character_swap" else None
    turbo_lora = normalize_optional_name(body.turbo_lora, turbo_default)
    swap_default = CHARACTER_SWAP_MODELS["swap_lora"] if mode == "character_swap" else None
    swap_lora = normalize_optional_name(body.swap_lora, swap_default)
    if mode == "character_swap" and not swap_lora:
        raise Error("invalid_input", 422, fields=["swap_lora"], reason="character_swap_lora_required")
    clip_default = (
        CHARACTER_SWAP_MODELS["clip_name"] if mode == "character_swap" else DEFAULT_MODELS["clip_name"]
    )
    clip_name = normalize_optional_name(body.clip_name, clip_default)
    video_vae = normalize_optional_name(body.video_vae, DEFAULT_MODELS["video_vae"])
    audio_vae = normalize_optional_name(body.audio_vae, DEFAULT_MODELS["audio_vae"])
    prompt_clip_name = normalize_optional_name(
        body.prompt_clip_name,
        CHARACTER_SWAP_MODELS["prompt_clip_name"] if mode == "character_swap" else None,
    )
    for field, value in (
        ("clip_name", clip_name),
        ("video_vae", video_vae),
        ("audio_vae", audio_vae),
    ):
        if not value:
            raise Error("invalid_input", 422, fields=[field])
    return {
        "mode": mode,
        "denoise": denoise,
        "steps": steps,
        "seed": seed,
        "canvas": int(body.canvas),
        "canvas_mode": body.canvas_mode,
        "crop_factor": float(body.crop_factor),
        "feather": int(body.feather),
        "mask_dilation": int(body.mask_dilation),
        "colour_match": float(body.colour_match),
        "blend": float(body.blend),
        "confidence": float(body.confidence),
        "smooth_window": int(body.smooth_window),
        "size_smooth_window": int(body.size_smooth_window),
        "face_select": body.face_select,
        "face_select_index": int(body.face_select_index),
        "identity_track": bool(body.identity_track),
        "identity_model": body.identity_model,
        "detector": body.detector,
        "prompt": prompt,
        "prompt_override": bool(explicit_prompt),
        "details": body.details or None,
        "action": body.action or None,
        "auto_details": bool(body.auto_details),
        "unet": unet,
        "lora": lora,
        "turbo_lora": turbo_lora,
        "turbo_lora_strength": float(body.turbo_lora_strength),
        "swap_lora": swap_lora,
        "swap_lora_strength": float(body.swap_lora_strength),
        "clip_name": clip_name,
        "prompt_clip_name": prompt_clip_name,
        "video_vae": video_vae,
        "audio_vae": audio_vae,
        "width": body.width,
        "height": body.height,
        "guide_frame_idx": int(body.guide_frame_idx),
        "auto_shot_split": bool(body.auto_shot_split),
        "cuts": list(body.cuts or []) or None,
        "cut_threshold": float(body.cut_threshold),
        "shot_options": [option.model_dump(mode="json") for option in body.shot_options],
        "consent_confirmed": bool(body.consent_confirmed),
        "reference_image": body.reference_image or None,
    }


def _asset_for_source(data_root: Path, db, asset_id: str, field: str, kind: str) -> dict[str, Any]:
    row = db.execute(
        "SELECT * FROM library_asset WHERE id=? AND deleted_at IS NULL", (asset_id,)
    ).fetchone()
    if row is None:
        code = "source_not_found" if field == "source_video" else "reference_not_found"
        raise Error(code, 404, resource="library_asset", id=asset_id, field=field)
    asset = dict(row)
    if asset.get("kind") != kind:
        raise Error(
            "invalid_input",
            422,
            fields=[field],
            reason="asset_kind_mismatch",
            expected_kind=kind,
            actual_kind=asset.get("kind"),
        )
    path = library_paths.existing_file(data_root, asset.get("path"), field="path")
    if path is None:
        code = "source_content_missing" if field == "source_video" else "reference_content_missing"
        raise Error(code, 404, asset_id=asset_id, field=field)
    return asset


def _env_positive_int(name: str, default: int) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _character_swap_preflight(
    request: Request,
    data_root: Path,
    source_asset: Mapping[str, Any],
    params: Mapping[str, Any],
) -> None:
    """Reject whole-clip character-swap requests that exceed safe GPU limits.

    The official workflow renders the entire clip in one prompt (no context
    windows), so cap the aligned 17n+5 frame count and effective output pixels
    before queueing a job.  Probe failures are left for the pipeline analyze
    stage to report (invalid_video / media_error).
    """

    source_path = library_paths.existing_file(data_root, source_asset.get("path"), field="path")
    if source_path is None:
        return
    state = request.app.state
    media = getattr(state, "face_swap_media", None) or MediaTools(
        runner=getattr(state, "face_swap_command_runner", None)
    )
    try:
        probe = media.probe(source_path)
    except MediaCommandError:
        return
    frames = int(probe.get("frame_count") or 0)
    if frames <= 0:
        return
    aligned = align_frame_count_17n5(frames)
    max_frames = _env_positive_int(ENV_MAX_FRAMES, DEFAULT_MAX_FRAMES)
    if aligned > max_frames:
        raise Error(
            "clip_too_long_for_character_swap",
            422,
            fields=["source_video"],
            reason="clip_too_long_for_character_swap",
            source_frames=frames,
            aligned_frames=aligned,
            max_frames=max_frames,
            env=ENV_MAX_FRAMES,
            hint=(
                f"character_swap 一次渲染整段片：對齊後 {aligned} 幀超過上限 {max_frames} 幀"
                f"（約 {max_frames / 24:.1f}s @24fps）；請先切段，或調高 {ENV_MAX_FRAMES}"
            ),
        )
    raw_width = params.get("width") if params.get("width") is not None else probe.get("width")
    raw_height = params.get("height") if params.get("height") is not None else probe.get("height")
    try:
        width, height = snap_dimension(int(raw_width or 0), int(raw_height or 0))
    except ValueError:
        return
    max_pixels = _env_positive_int(ENV_MAX_PIXELS, DEFAULT_MAX_PIXELS)
    if width * height > max_pixels:
        overridden = params.get("width") is not None or params.get("height") is not None
        raise Error(
            "resolution_too_large_for_character_swap",
            422,
            fields=["width", "height"] if overridden else ["source_video"],
            reason="resolution_too_large_for_character_swap",
            width=width,
            height=height,
            pixels=width * height,
            max_pixels=max_pixels,
            env=ENV_MAX_PIXELS,
            hint=(
                f"character_swap 輸出解析度 {width}x{height}（{width * height} pixels）超過上限 "
                f"{max_pixels} pixels；請調低 width/height 或先縮小源片／調高 {ENV_MAX_PIXELS}"
            ),
        )
    guide_idx = int(params.get("guide_frame_idx") or 0)
    max_guide_idx = max(0, aligned - 5)
    if guide_idx > max_guide_idx:
        raise Error(
            "invalid_input",
            422,
            fields=["guide_frame_idx"],
            reason="guide_frame_idx_out_of_range",
            guide_frame_idx=guide_idx,
            aligned_frames=aligned,
            max_guide_frame_idx=max_guide_idx,
        )


def create_job(
    request: Request,
    user: Principal,
    body: FaceSwapJobRequest,
    key: str | None = None,
) -> tuple[dict[str, Any], int]:
    if body.mode == "replace":
        raise Error(
            "mode_not_implemented",
            501,
            mode="replace",
            available_modes=["refine", "swap", "character_swap"],
            hint="mode=replace 仍为预留接口；换人请用 mode=character_swap（官方 H3 character-swap v1.1）",
        )
    settings = request.app.state.settings
    data_root = Path(settings.data_root).resolve()
    params = resolve_params(body)
    if body.mode in ("swap", "character_swap") and not body.reference_image:
        raise Error(
            "invalid_input",
            422,
            fields=["reference_image"],
            reason=(
                "reference_required_for_character_swap"
                if body.mode == "character_swap"
                else "reference_required_for_swap"
            ),
        )
    with request.app.state.db.connect() as db:
        source_asset = _asset_for_source(data_root, db, body.source_video, "source_video", "video")
        reference_asset = (
            _asset_for_source(data_root, db, body.reference_image, "reference_image", "image")
            if body.reference_image
            else None
        )
    if body.mode == "character_swap":
        _character_swap_preflight(request, data_root, source_asset, params)
    content = ["POST", "/api/v1/face-swap/jobs", body.model_dump(mode="json")]
    job_id = "fswap_" + uuid.uuid4().hex
    stamp = now_iso()
    progress = {
        "stage": "queued",
        "percent": 0,
        "shot_index": 0,
        "shot_total": 0,
        "current_shot": None,
        "message": "排队中",
        "updated_at": stamp,
    }
    reference_source = "uploaded" if reference_asset is not None else ("self" if body.mode == "refine" else None)
    request_payload = body.model_dump(mode="json")
    with request.app.state.db.write() as db:
        replay = idempotency.lookup(db, user.id, key, content)
        if replay is not None:
            return replay
        db.execute(
            "INSERT INTO face_swap_job(id,status,mode,source_asset_id,source_filename,"
            "reference_asset_id,reference_source,cuts_json,cuts_method,params_json,request_json,"
            "video_json,shots_json,progress_json,comfy_prompt_id,result_json,qa_json,error_json,"
            "cancel_requested,created_by,created_at,updated_at,started_at,finished_at,duration_ms) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                job_id,
                "queued",
                body.mode,
                source_asset["id"],
                source_asset.get("filename"),
                reference_asset["id"] if reference_asset else None,
                reference_source,
                _dumps(params.get("cuts") or []),
                None,
                _dumps(params),
                _dumps(request_payload),
                "{}",
                "[]",
                _dumps(progress),
                None,
                "{}",
                None,
                None,
                0,
                user.agent,
                stamp,
                stamp,
                None,
                None,
                None,
            ),
        )
        row = fetch_job_row(db, job_id)
        assert row is not None
        payload = serialize_job(row)
        idempotency.remember(db, user.id, key, content, payload, 202)
    runtime = _runtime(request.app.state)
    runtime.enqueue(job_id)
    return payload, 202


def _dumps(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def get_job(request: Request, job_id: str) -> dict[str, Any]:
    row = fetch_job(request.app.state, job_id)
    if row is None:
        raise Error("not_found", 404, resource="face_swap_job", id=job_id)
    return serialize_job(row)


def _elapsed_ms(row: dict[str, Any]) -> float:
    raw = row.get("started_at") or row.get("created_at")
    if not raw:
        return 0.0
    try:
        started = datetime.fromisoformat(str(raw))
    except ValueError:
        return 0.0
    if started.tzinfo is None:
        started = started.replace(tzinfo=UTC)
    return round((datetime.now(UTC) - started).total_seconds() * 1000, 1)


def cancel_job(request: Request, job_id: str, user: Principal) -> dict[str, Any]:
    row = fetch_job(request.app.state, job_id)
    if row is None:
        raise Error("not_found", 404, resource="face_swap_job", id=job_id)
    if row["status"] == "cancelled":
        return serialize_job(row)
    if row["status"] in TERMINAL_STATUSES:
        raise Error(
            "job_not_cancellable",
            409,
            job_id=job_id,
            job_status=row["status"],
        )
    prompt_id = row.get("comfy_prompt_id")
    cancel_result: dict[str, Any] = {
        "cancelled": False,
        "method": "no_prompt",
        "prompt_id": prompt_id,
    }
    if prompt_id:
        try:
            with comfy_client_for_state(request.app.state) as client:
                cancel_result = client.cancel_prompt(str(prompt_id))
        except ComfyUIError as exc:
            cancel_result = {
                "cancelled": False,
                "method": "error",
                "prompt_id": str(prompt_id),
                "error": exc.to_dict(),
            }
    runtime = getattr(request.app.state, "face_swap_runtime", None) or getattr(
        request.app.state, "face_swap_runtime_default", None
    )
    if runtime is not None:
        try:
            runtime.cancel(job_id)
        except Exception:  # pragma: no cover - defensive
            pass
    stamp = now_iso()
    error = {
        "code": "cancelled",
        "message": "Cancelled by user",
        "details": {**cancel_result, "cancelled_by": user.agent},
    }
    with request.app.state.db.write() as db:
        current = fetch_job_row(db, job_id)
        if current is None:
            raise Error("not_found", 404, resource="face_swap_job", id=job_id)
        if current["status"] == "cancelled":
            return serialize_job(current)
        if current["status"] in TERMINAL_STATUSES:
            raise Error(
                "job_not_cancellable",
                409,
                job_id=job_id,
                job_status=current["status"],
            )
        duration_ms = _elapsed_ms(current)
        db.execute(
            "UPDATE face_swap_job SET status='cancelled', cancel_requested=1, error_json=?, "
            "finished_at=?, updated_at=?, duration_ms=? WHERE id=? AND status NOT IN "
            "('completed','failed','cancelled')",
            (_dumps(error), stamp, stamp, duration_ms, job_id),
        )
        current = fetch_job_row(db, job_id)
        assert current is not None
        return serialize_job(current)


def list_history(
    request: Request,
    *,
    limit: int = 20,
    status: str | None = None,
) -> dict[str, Any]:
    if status is not None and status not in JOB_STATUSES:
        raise Error(
            "invalid_input",
            422,
            fields=["status"],
            allowed=list(JOB_STATUSES),
        )
    query = "SELECT * FROM face_swap_job"
    params: list[Any] = []
    if status is not None:
        query += " WHERE status=?"
        params.append(status)
    query += " ORDER BY created_at DESC, id DESC LIMIT ?"
    params.append(limit)
    with request.app.state.db.connect() as db:
        rows = [dict(row) for row in db.execute(query, params).fetchall()]
    jobs = [serialize_job(row) for row in rows]
    return {"count": len(jobs), "jobs": jobs}


def comfyui_status(request: Request) -> dict[str, Any]:
    with comfy_client_for_state(request.app.state) as client:
        config = getattr(client, "config", None) or load_comfy_config()
        return status_payload(client, config)


__all__ = [
    "JOB_STATUSES",
    "FaceSwapRuntime",
    "cancel_job",
    "comfyui_status",
    "create_job",
    "ensure_ready",
    "get_job",
    "list_history",
    "recover_interrupted_jobs",
    "resolve_params",
]
