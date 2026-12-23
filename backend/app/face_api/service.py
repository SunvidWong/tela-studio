"""Face swap job service: create, query, cancel, history, status, runtime."""

from __future__ import annotations

import logging
import queue
import random
import threading
import uuid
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
from .comfyui import ComfyUIError, status_payload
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

MAX_ACTIVE_JOBS_DEFAULT = 3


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
    denoise = float(body.denoise) if body.denoise is not None else DEFAULT_DENOISE.get(mode, 0.18)
    seed = int(body.seed) if body.seed is not None else random.SystemRandom().randint(0, FaceSwapMaxSeed)
    prompt = (body.prompt or "").strip() or DEFAULT_PROMPT
    unet = normalize_optional_name(body.unet, DEFAULT_MODELS["unet"])
    if not unet:
        raise Error("invalid_input", 422, fields=["unet"])
    lora = normalize_optional_name(body.lora, DEFAULT_MODELS["lora"])
    clip_name = normalize_optional_name(body.clip_name, DEFAULT_MODELS["clip_name"])
    video_vae = normalize_optional_name(body.video_vae, DEFAULT_MODELS["video_vae"])
    audio_vae = normalize_optional_name(body.audio_vae, DEFAULT_MODELS["audio_vae"])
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
        "steps": int(body.steps),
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
        "unet": unet,
        "lora": lora,
        "clip_name": clip_name,
        "video_vae": video_vae,
        "audio_vae": audio_vae,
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
            available_modes=["refine", "swap"],
            hint="换人（person_replace）预留接口：计划接 Director rv2v / SwapStudio，本版请用 refine 或 swap",
        )
    settings = request.app.state.settings
    data_root = Path(settings.data_root).resolve()
    params = resolve_params(body)
    if body.mode == "swap" and not body.reference_image:
        raise Error(
            "invalid_input",
            422,
            fields=["reference_image"],
            reason="reference_required_for_swap",
        )
    with request.app.state.db.connect() as db:
        source_asset = _asset_for_source(data_root, db, body.source_video, "source_video", "video")
        reference_asset = (
            _asset_for_source(data_root, db, body.reference_image, "reference_image", "image")
            if body.reference_image
            else None
        )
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
    "resolve_params",
]
