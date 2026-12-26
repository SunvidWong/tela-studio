"""Background pipeline for video face refine / face swap jobs.

Stages (one job at a time per process, shots strictly serial on ComfyUI):

1. **analyze** — resolve source/reference library assets, ffprobe the video
   (resolution / fps / frame count / audio), add a silent track when the source
   has no audio (VHS_LoadVideoPath/VHS_VideoCombine need one), detect cuts with
   PySceneDetect (or use manual cuts) and build the shot spans.
2. **render** — upload the reference face (and, for ``character_swap``, the
   source video into ComfyUI's input dir), then either build the H3 FaceRefine
   API workflow per shot or the official character-swap workflow, submit to
   ComfyUI, poll history (cancellable), download the rendered video, parse the
   tracker report (face count / found frames / lost frames) and record shot
   durations.
3. **compose** — concat shot videos through an mp4 intermediate and mux the
   original audio track back (copy when mp4-compatible, full length).
4. **qa** — ffprobe geometry/audio checks, optional cv2+YOLO QA helper
   (faces in output, diff inside/outside face box), global PSNR fallback,
   before/after comparison stills stored as library assets.
5. **finalize** — store the output video as a ``library_asset`` (kind=video,
   source=face_swap) with full parameters/QA metadata and mark the job done.

The SQLite write transaction is never held across ComfyUI HTTP calls or
ffmpeg runs; every progress update is a short ``db.write()``.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..image_api.comfyui import load_comfy_config
from ..library import paths as library_paths
from .character_swap import (
    DEFAULT_MAX_FRAMES,
    DEFAULT_MAX_PIXELS,
    ENV_MAX_FRAMES,
    ENV_MAX_PIXELS,
    ENV_POLL_TIMEOUT,
    align_frame_count_17n5,
    build_character_swap_workflow,
    snap_dimension,
)
from .comfyui import (
    UPLOAD_VIDEO_EXTENSIONS,
    ComfyUIError,
    FaceComfyClient,
    extract_output_files,
    extract_report_text,
    pick_video_output,
)
from .cuts import detect_cuts, normalize_cuts, shots_from_cuts
from .media import MediaCommandError, MediaTools
from .runner import CommandRunner, SubprocessRunner
from .workflow import build_face_refine_workflow, parse_face_report

logger = logging.getLogger("tela.face_swap")

TERMINAL_STATUSES = ("completed", "failed", "cancelled")
JOB_STATUSES = ("queued", "analyzing", "rendering", "composing", "qa", "completed", "failed", "cancelled")
OUTSIDE_DIFF_MAX_DEFAULT = 8.0
DEFAULT_POLL_INTERVAL = 2.0
DEFAULT_POLL_TIMEOUT = 3600.0
DEFAULT_HISTORY_RETRIES = 5
RETRYABLE_HISTORY_CODES = ("comfyui_unavailable", "comfyui_timeout", "comfyui_upstream_error")

_JOB_SELECT = (
    "SELECT id,status,mode,source_asset_id,source_filename,reference_asset_id,reference_source,"
    "cuts_json,cuts_method,params_json,request_json,video_json,shots_json,progress_json,"
    "comfy_prompt_id,result_json,qa_json,error_json,cancel_requested,created_by,created_at,"
    "updated_at,started_at,finished_at,duration_ms FROM face_swap_job"
)


class JobCancelled(Exception):
    """Raised internally when a job is cancelled by the user."""


class JobFailure(Exception):
    """Pipeline failure with a stable API error code."""

    def __init__(self, code: str, message: str, *, details: Mapping[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = dict(details or {})


@dataclass
class JobContext:
    app_state: Any
    job_id: str
    row: dict[str, Any]
    params: dict[str, Any]
    request: dict[str, Any]
    data_root: Path
    workdir: Path
    cancel_event: threading.Event
    media: Any
    runner: CommandRunner
    source_asset: dict[str, Any] | None = None
    reference_asset: dict[str, Any] | None = None
    source_path: Path | None = None
    reference_path: Path | None = None
    render_source_path: str | None = None
    probe: dict[str, Any] = field(default_factory=dict)
    cuts: list[int] = field(default_factory=list)
    cuts_method: str = "single_shot"
    shots: list[dict[str, Any]] = field(default_factory=list)
    progress: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    uploaded_reference_name: str | None = None
    uploaded_source_video_name: str | None = None
    reference_source: str | None = None
    final_path: Path | None = None
    output: dict[str, Any] | None = None
    comparisons: list[dict[str, Any]] = field(default_factory=list)
    qa: dict[str, Any] | None = None
    output_probe: dict[str, Any] = field(default_factory=dict)
    character_swap_effective: dict[str, Any] = field(default_factory=dict)
    character_swap_output: Path | None = None
    cleanup_workdir: bool = True
    created_assets: list[dict[str, Any]] = field(default_factory=list)


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def loads(value: Any, default: Any = None) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list, int, float, bool)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


@contextmanager
def comfy_client_for_state(app_state: Any) -> Iterator[FaceComfyClient]:
    """Yield the injected test client or a fresh FaceComfyClient from env."""

    override = getattr(app_state, "face_swap_comfy_client", None)
    if override is not None:
        yield override
        return
    with FaceComfyClient(load_comfy_config()) as client:
        yield client


def _env_float(name: str, default: float, *, minimum: float = 0.01) -> float:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    if value != value or value in (float("inf"), float("-inf")) or value < minimum:
        return default
    return value


def _poll_interval(app_state: Any) -> float:
    override = getattr(app_state, "face_swap_poll_interval", None)
    if override is not None:
        try:
            return max(0.001, float(override))
        except (TypeError, ValueError):
            pass
    return _env_float("TELA_FACE_SWAP_POLL_INTERVAL", DEFAULT_POLL_INTERVAL, minimum=0.01)


def _poll_timeout(app_state: Any, client: Any) -> float:
    override = getattr(app_state, "face_swap_poll_timeout", None)
    if override is not None:
        try:
            return max(0.05, float(override))
        except (TypeError, ValueError):
            pass
    raw = (os.getenv("TELA_FACE_SWAP_POLL_TIMEOUT") or "").strip()
    if raw:
        try:
            value = float(raw)
        except ValueError:
            value = 0.0
        if value > 0:
            return value
    config = getattr(client, "config", None)
    value = getattr(config, "poll_timeout", None)
    if value:
        return float(value)
    return DEFAULT_POLL_TIMEOUT


def _character_swap_poll_timeout(ctx: JobContext, client: Any, aligned_frames: int) -> float:
    """Whole-clip character_swap poll timeout (env override, else frames-scaled)."""

    raw = (os.getenv(ENV_POLL_TIMEOUT) or "").strip()
    if raw:
        try:
            value = float(raw)
        except ValueError:
            value = 0.0
        if value > 0:
            return value
    base = _poll_timeout(ctx.app_state, client)
    scale = max(1.0, float(max(int(aligned_frames), 1)) / 64.0)
    return base * scale


def _fetch_job(db, job_id: str) -> dict[str, Any] | None:
    row = db.execute(f"{_JOB_SELECT} WHERE id=?", (job_id,)).fetchone()
    return dict(row) if row is not None else None


def fetch_job(app_state: Any, job_id: str) -> dict[str, Any] | None:
    with app_state.db.connect() as db:
        return _fetch_job(db, job_id)


def fetch_job_row(db, job_id: str) -> dict[str, Any] | None:
    """Fetch a job dict using an open DB connection (service write transactions)."""

    return _fetch_job(db, job_id)


def _update_job(
    app_state: Any,
    job_id: str,
    updates: Mapping[str, Any],
    *,
    only_active: bool = True,
) -> dict[str, Any] | None:
    payload: list[Any] = []
    assignments: list[str] = []
    stamp = now_iso()
    for key, value in updates.items():
        if isinstance(value, (dict, list)):
            value = dumps(value)
        elif isinstance(value, bool):
            value = int(value)
        assignments.append(f"{key}=?")
        payload.append(value)
    assignments.append("updated_at=?")
    payload.append(stamp)
    with app_state.db.write() as db:
        current = _fetch_job(db, job_id)
        if current is None:
            return None
        if only_active and current["status"] in TERMINAL_STATUSES:
            return current
        db.execute(
            f"UPDATE face_swap_job SET {', '.join(assignments)} WHERE id=?",
            (*payload, job_id),
        )
        return _fetch_job(db, job_id)


def serialize_job(row: Mapping[str, Any]) -> dict[str, Any]:
    data = dict(row)
    shots = loads(data.get("shots_json"), [])
    if not isinstance(shots, list):
        shots = []
    public_shots = []
    for shot in shots:
        if isinstance(shot, dict):
            item = {key: value for key, value in shot.items() if not key.startswith("_")}
            public_shots.append(item)
    result = loads(data.get("result_json"), {})
    if not isinstance(result, dict):
        result = {}
    qa = loads(data.get("qa_json"), None)
    progress = loads(data.get("progress_json"), {})
    if not isinstance(progress, dict):
        progress = {}
    video_info = loads(data.get("video_json"), {})
    if not isinstance(video_info, dict):
        video_info = {}
    params = loads(data.get("params_json"), {})
    request = loads(data.get("request_json"), {})
    cuts = loads(data.get("cuts_json"), [])
    error = loads(data.get("error_json"), None)
    output = result.get("output")
    comparisons = result.get("comparisons")
    return {
        "id": data.get("id"),
        "kind": "face_swap",
        "status": data.get("status"),
        "mode": data.get("mode"),
        "source_asset_id": data.get("source_asset_id"),
        "source_filename": data.get("source_filename"),
        "reference_asset_id": data.get("reference_asset_id"),
        "reference_source": data.get("reference_source"),
        "cuts": cuts if isinstance(cuts, list) else [],
        "cuts_method": data.get("cuts_method"),
        "params": params if isinstance(params, dict) else {},
        "request": request if isinstance(request, dict) else {},
        "video": video_info,
        "shots": public_shots,
        "progress": progress,
        "output": output if isinstance(output, dict) else None,
        "comparisons": comparisons if isinstance(comparisons, list) else [],
        "artifacts": _artifact_list(output, comparisons),
        "qa": qa if isinstance(qa, dict) else None,
        "result": result,
        "comfy_prompt_id": data.get("comfy_prompt_id"),
        "cancel_requested": bool(data.get("cancel_requested")),
        "created_by": data.get("created_by"),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
        "started_at": data.get("started_at"),
        "finished_at": data.get("finished_at"),
        "duration_ms": data.get("duration_ms"),
        "error": error,
    }


def _artifact_list(output: Any, comparisons: Any) -> list[dict[str, Any]]:
    artifacts: list[dict[str, Any]] = []
    if isinstance(output, dict) and output.get("asset_id"):
        artifacts.append(
            {
                "role": "output_video",
                "asset_id": output.get("asset_id"),
                "content_url": output.get("content_url"),
                "filename": output.get("filename"),
                "content_type": output.get("content_type"),
            }
        )
    if isinstance(comparisons, list):
        for entry in comparisons:
            if not isinstance(entry, dict):
                continue
            for role in ("source", "output", "pair"):
                asset_id = entry.get(f"{role}_asset_id")
                if asset_id:
                    artifacts.append(
                        {
                            "role": f"compare_{role}",
                            "frame": entry.get("frame"),
                            "asset_id": asset_id,
                            "content_url": entry.get(f"{role}_content_url"),
                            "filename": entry.get(f"{role}_filename"),
                        }
                    )
    return artifacts


def _set_progress(
    ctx: JobContext,
    *,
    stage: str | None = None,
    status: str | None = None,
    percent: int | None = None,
    message: str | None = None,
    **extra: Any,
) -> None:
    progress = dict(ctx.progress)
    if stage is not None:
        progress["stage"] = stage
    if percent is not None:
        progress["percent"] = max(0, min(100, int(percent)))
    if message is not None:
        progress["message"] = message
    for key, value in extra.items():
        progress[key] = value
    progress["updated_at"] = now_iso()
    ctx.progress = progress
    updates: dict[str, Any] = {"progress_json": progress}
    if status is not None:
        updates["status"] = status
    row = _update_job(ctx.app_state, ctx.job_id, updates)
    if row is not None and row["status"] == "cancelled":
        raise JobCancelled()


def _save_shots(ctx: JobContext, *, allow_cancelled: bool = False) -> None:
    row = _update_job(
        ctx.app_state, ctx.job_id, {"shots_json": ctx.shots}, only_active=not allow_cancelled
    )
    if row is not None and row["status"] == "cancelled" and not allow_cancelled:
        raise JobCancelled()


def _check_cancelled(ctx: JobContext) -> None:
    if ctx.cancel_event.is_set():
        raise JobCancelled()
    row = fetch_job(ctx.app_state, ctx.job_id)
    if row is None or row["status"] == "cancelled" or row.get("cancel_requested"):
        raise JobCancelled()


def _resolve_asset_file(data_root: Path, asset: Mapping[str, Any]) -> Path | None:
    return library_paths.existing_file(data_root, asset.get("path"), field="path")


def _prepare_context(app_state: Any, row: dict[str, Any], cancel_event: threading.Event) -> JobContext:
    settings = app_state.settings
    data_root = Path(settings.data_root).resolve()
    workdir = data_root / "temp" / "face-swap" / str(row["id"])
    workdir.mkdir(parents=True, exist_ok=True)
    media = getattr(app_state, "face_swap_media", None) or MediaTools(
        runner=getattr(app_state, "face_swap_command_runner", None) or SubprocessRunner()
    )
    runner = getattr(app_state, "face_swap_command_runner", None) or getattr(media, "runner", None) or SubprocessRunner()
    params = loads(row.get("params_json"), {})
    request = loads(row.get("request_json"), {})
    ctx = JobContext(
        app_state=app_state,
        job_id=str(row["id"]),
        row=row,
        params=params if isinstance(params, dict) else {},
        request=request if isinstance(request, dict) else {},
        data_root=data_root,
        workdir=workdir,
        cancel_event=cancel_event,
        media=media,
        runner=runner,
        progress=loads(row.get("progress_json"), {}) or {},
        cleanup_workdir=not keep_workdir(app_state),
    )
    return ctx


def _env_flag(name: str) -> bool:
    return (os.getenv(name) or "").strip().lower() in ("1", "true", "yes", "on")


def keep_workdir(app_state: Any) -> bool:
    """Whether temp work directories should be preserved for debugging."""

    return bool(getattr(app_state, "face_swap_keep_workdir", False)) or _env_flag(
        "TELA_FACE_SWAP_KEEP_WORKDIR"
    )


def cleanup_job_workdir(app_state: Any, job_id: str) -> None:
    """Remove ``<data_root>/temp/face-swap/<job_id>`` (best effort)."""

    if keep_workdir(app_state):
        return
    try:
        data_root = Path(app_state.settings.data_root).resolve()
        workdir = (data_root / "temp" / "face-swap" / str(job_id)).resolve()
        if workdir.is_relative_to(data_root):
            shutil.rmtree(workdir, ignore_errors=True)
    except OSError:  # pragma: no cover - defensive
        pass


def _history_retry_limit(app_state: Any) -> int:
    override = getattr(app_state, "face_swap_history_retries", None)
    raw = override if override is not None else os.getenv("TELA_FACE_SWAP_HISTORY_RETRIES")
    try:
        value = int(str(raw).strip()) if raw is not None and str(raw).strip() else DEFAULT_HISTORY_RETRIES
    except (TypeError, ValueError):
        value = DEFAULT_HISTORY_RETRIES
    return max(1, min(20, value))


def _cancel_prompt_quiet(client: Any, prompt_id: str | None) -> None:
    """Best-effort cancel of our own ComfyUI prompt (never raises)."""

    if not prompt_id:
        return
    try:
        cancel_prompt = getattr(client, "cancel_prompt", None)
        if callable(cancel_prompt):
            cancel_prompt(str(prompt_id))
    except ComfyUIError:
        pass
    except Exception:  # pragma: no cover - defensive (never mask the real error)
        logger.debug("cancel_prompt failed for %s", prompt_id, exc_info=True)


def _load_asset_rows(ctx: JobContext) -> None:
    with ctx.app_state.db.connect() as db:
        source = db.execute(
            "SELECT * FROM library_asset WHERE id=? AND deleted_at IS NULL",
            (ctx.row.get("source_asset_id"),),
        ).fetchone()
        ctx.source_asset = dict(source) if source is not None else None
        reference_id = ctx.row.get("reference_asset_id")
        if reference_id:
            reference = db.execute(
                "SELECT * FROM library_asset WHERE id=? AND deleted_at IS NULL",
                (reference_id,),
            ).fetchone()
            ctx.reference_asset = dict(reference) if reference is not None else None
    if ctx.source_asset is None:
        raise JobFailure(
            "source_not_found",
            "source video asset no longer exists",
            details={"asset_id": ctx.row.get("source_asset_id")},
        )
    ctx.source_path = _resolve_asset_file(ctx.data_root, ctx.source_asset)
    if ctx.source_path is None:
        raise JobFailure(
            "source_content_missing",
            "source video file is missing under the data root",
            details={"asset_id": ctx.row.get("source_asset_id")},
        )
    if ctx.row.get("reference_asset_id"):
        if ctx.reference_asset is None:
            raise JobFailure(
                "reference_not_found",
                "reference image asset no longer exists",
                details={"asset_id": ctx.row.get("reference_asset_id")},
            )
        ctx.reference_path = _resolve_asset_file(ctx.data_root, ctx.reference_asset)
        if ctx.reference_path is None:
            raise JobFailure(
                "reference_content_missing",
                "reference image file is missing under the data root",
                details={"asset_id": ctx.row.get("reference_asset_id")},
            )


def _analyze(ctx: JobContext) -> None:
    _check_cancelled(ctx)
    _load_asset_rows(ctx)
    assert ctx.source_path is not None
    _set_progress(ctx, stage="analyzing", status="analyzing", percent=3, message="ffprobe 读取源视频…")
    probe = ctx.media.probe(ctx.source_path)
    frame_count = int(probe.get("frame_count") or 0)
    if frame_count <= 0:
        raise JobFailure(
            "invalid_video",
            "ffprobe could not determine the frame count of the source video",
            details={"probe": probe},
        )
    ctx.probe = probe
    render_source = ctx.media.ensure_audio(ctx.source_path, ctx.workdir, probe)
    ctx.render_source_path = render_source
    ctx.progress["video"] = probe
    _set_progress(ctx, stage="analyzing", percent=5, message="检测镜头切点…")

    manual_cuts = ctx.params.get("cuts")
    if manual_cuts:
        invalid = [int(item) for item in manual_cuts if int(item) >= frame_count or int(item) <= 0]
        if invalid:
            raise JobFailure(
                "invalid_cuts",
                f"手动切点超出范围（视频共 {frame_count} 帧）",
                details={"frame_count": frame_count, "invalid_cuts": invalid},
            )
        cuts = normalize_cuts([int(item) for item in manual_cuts], frame_count=frame_count)
        cuts_method = "manual"
    elif ctx.params.get("auto_shot_split", True):
        detector = getattr(ctx.app_state, "face_swap_cut_detector", None)
        if detector is not None:
            result = detector(str(ctx.source_path), float(ctx.params.get("cut_threshold", 27.0)))
        else:
            result = detect_cuts(
                str(ctx.source_path),
                threshold=float(ctx.params.get("cut_threshold", 27.0)),
                runner=ctx.runner,
            )
        raw_cuts, cuts_method, warning = result
        cuts = normalize_cuts([int(item) for item in raw_cuts or []], frame_count=frame_count)
        if warning:
            ctx.warnings.append(str(warning))
    else:
        cuts = []
        cuts_method = "single_shot"

    shots = shots_from_cuts(cuts, frame_count)
    if not shots:
        raise JobFailure("invalid_video", "no shots could be derived from the source video")
    ctx.cuts = cuts
    ctx.cuts_method = cuts_method
    for shot in shots:
        shot.update(
            {
                "status": "pending",
                "ref_source": None,
                "face_count": None,
                "faces_found_frames": None,
                "lost_frames": None,
                "redrawn": None,
                "duration_ms": None,
                "comfy_prompt_id": None,
                "error": None,
                "report_parsed": None,
            }
        )
    ctx.shots = shots
    video_doc = {
        "source_asset_id": ctx.row.get("source_asset_id"),
        "source_filename": ctx.row.get("source_filename"),
        "render_source_with_silence": render_source != str(ctx.source_path),
        **probe,
    }
    _update_job(
        ctx.app_state,
        ctx.job_id,
        {
            "video_json": video_doc,
            "cuts_json": cuts,
            "cuts_method": cuts_method,
            "shots_json": shots,
            "progress_json": {
                **ctx.progress,
                "stage": "rendering",
                "percent": 10,
                "shot_index": 0,
                "shot_total": len(shots),
                "current_shot": None,
                "message": f"已分 {len(shots)} 镜：{cuts_method}",
                "video": video_doc,
                "warnings": ctx.warnings,
                "updated_at": now_iso(),
            },
        },
    )
    ctx.progress.update(
        {
            "stage": "rendering",
            "percent": 10,
            "shot_index": 0,
            "shot_total": len(shots),
            "current_shot": None,
            "message": f"已分 {len(shots)} 镜：{cuts_method}",
            "video": video_doc,
            "warnings": ctx.warnings,
        }
    )


def _history_error(entry: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
    status = entry.get("status")
    status_info = status if isinstance(status, Mapping) else {}
    status_str = str(status_info.get("status_str") or "").lower()
    messages = status_info.get("messages") if isinstance(status_info.get("messages"), list) else []
    errors: list[dict[str, Any]] = []
    for item in messages:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        event_name, payload = item[0], item[1]
        if event_name in ("execution_error", "execution_interrupted") and isinstance(payload, Mapping):
            message = (
                payload.get("exception_message")
                or payload.get("message")
                or payload.get("exception_type")
            )
            if message:
                traceback_lines = payload.get("traceback")
                tail: list[str] = []
                if isinstance(traceback_lines, list):
                    tail = [str(line)[:400] for line in traceback_lines[-3:]]
                errors.append(
                    {
                        "node_id": payload.get("node_id"),
                        "node_type": payload.get("node_type"),
                        "exception_type": payload.get("exception_type"),
                        "message": str(message)[:500],
                        "traceback_tail": tail,
                    }
                )
    if status_str in ("error", "failed") or errors:
        message = errors[0]["message"] if errors else f"ComfyUI job failed (status={status_str or 'error'})"
        details: dict[str, Any] = {"status": status_str or "error", "errors": errors[:5]}
        if errors:
            details["node_id"] = errors[0].get("node_id")
            details["node_type"] = errors[0].get("node_type")
        return message, details
    return None


def _comfy_error_dict(exc: ComfyUIError, **extra: Any) -> dict[str, Any]:
    message = str(exc.message)
    lower = (message + " " + json.dumps(exc.details, ensure_ascii=False, default=str)).lower()
    code = exc.code
    if (
        "out of memory" in lower
        or "outofmemory" in lower
        or "cuda oom" in lower
        or "alloc failed" in lower
    ):
        code = "comfyui_out_of_memory"
        message = (
            "ComfyUI 显存不足（OOM）："
            + message[:280]
            + "；请改用 512 画布、减少单镜帧数或先释放主机显存"
        )
    details = dict(exc.details or {})
    for key, value in extra.items():
        if value is not None:
            details[key] = value
    return {"code": code, "message": message, "details": details}


def _wait_for_prompt(
    ctx: JobContext,
    client: Any,
    prompt_id: str,
    shot: dict[str, Any],
    *,
    timeout_override: float | None = None,
) -> dict[str, Any]:
    timeout = timeout_override if timeout_override is not None else _poll_timeout(ctx.app_state, client)
    interval = _poll_interval(ctx.app_state)
    retry_limit = _history_retry_limit(ctx.app_state)
    started = time.monotonic()
    history_timeout = 30.0
    config_timeout = getattr(getattr(client, "config", None), "request_timeout", None)
    if config_timeout:
        history_timeout = min(history_timeout, float(config_timeout))
    consecutive_failures = 0
    while True:
        try:
            _check_cancelled(ctx)
        except JobCancelled:
            _cancel_prompt_quiet(client, prompt_id)
            raise
        elapsed = time.monotonic() - started
        if elapsed >= timeout:
            _cancel_prompt_quiet(client, prompt_id)
            raise ComfyUIError(
                f"ComfyUI shot did not finish within {timeout:g}s",
                code="comfyui_timeout",
                status=504,
                details={
                    "job_id": ctx.job_id,
                    "shot": shot.get("index"),
                    "prompt_id": prompt_id,
                    "poll_timeout": timeout,
                    "elapsed_ms": round(elapsed * 1000, 1),
                },
            )
        try:
            history = client.history(prompt_id, timeout=history_timeout)
            consecutive_failures = 0
        except ComfyUIError as exc:
            if exc.code in RETRYABLE_HISTORY_CODES:
                consecutive_failures += 1
                if consecutive_failures < retry_limit and (time.monotonic() - started) < timeout:
                    delay = min(interval * (2 ** min(consecutive_failures - 1, 3)), 30.0)
                    ctx.cancel_event.wait(delay)
                    continue
                _cancel_prompt_quiet(client, prompt_id)
                raise ComfyUIError(
                    f"ComfyUI /history failed {consecutive_failures} time(s): {exc.message}",
                    code=exc.code,
                    status=exc.status,
                    details={
                        **exc.details,
                        "job_id": ctx.job_id,
                        "shot": shot.get("index"),
                        "prompt_id": prompt_id,
                        "history_attempts": consecutive_failures,
                        "history_retry_exhausted": True,
                    },
                ) from exc
            _cancel_prompt_quiet(client, prompt_id)
            raise
        entry = history.get(prompt_id) if isinstance(history, Mapping) else None
        if isinstance(entry, Mapping):
            failure = _history_error(entry)
            if failure is not None:
                message, details = failure
                raise ComfyUIError(
                    message,
                    code="comfyui_workflow_error",
                    status=502,
                    details={**details, "job_id": ctx.job_id, "shot": shot.get("index"), "prompt_id": prompt_id},
                )
            return dict(entry)
        elapsed = time.monotonic() - started
        if elapsed >= timeout:
            _cancel_prompt_quiet(client, prompt_id)
            raise ComfyUIError(
                f"ComfyUI shot did not finish within {timeout:g}s",
                code="comfyui_timeout",
                status=504,
                details={
                    "job_id": ctx.job_id,
                    "shot": shot.get("index"),
                    "prompt_id": prompt_id,
                    "poll_timeout": timeout,
                    "elapsed_ms": round(elapsed * 1000, 1),
                },
            )
        ctx.cancel_event.wait(interval)

def _prepare_reference_for_render(ctx: JobContext, client: Any) -> None:
    if ctx.reference_path is not None:
        _set_progress(ctx, stage="rendering", status="rendering", percent=11, message="上传参考脸图到 ComfyUI…")
        upload = client.upload_image(
            ctx.reference_path.name,
            ctx.reference_path.read_bytes(),
            subfolder=f"tela_faceswap/{ctx.job_id}",
            content_type=str((ctx.reference_asset or {}).get("content_type") or "application/octet-stream"),
        )
        ctx.uploaded_reference_name = upload["load_name"]
        ctx.reference_source = "uploaded"
        _update_job(ctx.app_state, ctx.job_id, {"reference_source": "uploaded"})
    elif ctx.params.get("mode") == "refine":
        ctx.uploaded_reference_name = None
        ctx.reference_source = "self"
        _update_job(ctx.app_state, ctx.job_id, {"reference_source": "self"})
    else:
        raise JobFailure("invalid_input", "swap / character_swap mode requires a reference image")


def _source_upload_filename(path: str | Path) -> str:
    """Stable, whitelisted filename for the source video inside the job's input subfolder."""

    suffix = Path(str(path)).suffix.lower()
    if suffix not in UPLOAD_VIDEO_EXTENSIONS:
        suffix = ".mp4"
    return f"source{suffix}"


def _prepare_source_video_for_render(ctx: JobContext, client: Any) -> str:
    """Upload the character-swap source clip to ComfyUI's input dir.

    ``VHS_LoadVideoFFmpeg`` only resolves paths inside ComfyUI's input
    directory, so the source video is uploaded through the same
    ``/upload/image`` helper used for the reference face image and node 9
    receives the input-relative name instead of an absolute host path.
    """

    if not ctx.render_source_path:
        raise JobFailure(
            "source_content_missing",
            "source video path is missing for character_swap upload",
            details={"job_id": ctx.job_id},
        )
    source_path = Path(str(ctx.render_source_path))
    if not source_path.is_file():
        raise JobFailure(
            "source_content_missing",
            "source video file is missing for character_swap upload",
            details={"job_id": ctx.job_id},
        )
    _set_progress(
        ctx,
        stage="rendering",
        status="rendering",
        percent=13,
        message="上传源视频到 ComfyUI input 目录…",
    )
    upload = client.upload_video(
        _source_upload_filename(source_path),
        source_path.read_bytes(),
        subfolder=f"tela_faceswap/{ctx.job_id}",
        content_type=str((ctx.source_asset or {}).get("content_type") or "video/mp4"),
    )
    name = str(upload["load_name"])
    ctx.uploaded_source_video_name = name
    return name


def _env_positive_int(name: str, default: int) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _enforce_character_swap_limits(ctx: JobContext) -> None:
    """Re-check clip-length/pixel caps in the worker (create_job preflight can fail open)."""

    frames = int(ctx.probe.get("frame_count") or 0)
    if frames <= 0:
        return
    aligned = align_frame_count_17n5(frames)
    max_frames = _env_positive_int(ENV_MAX_FRAMES, DEFAULT_MAX_FRAMES)
    if aligned > max_frames:
        raise JobFailure(
            "clip_too_long_for_character_swap",
            f"character_swap 對齊後 {aligned} 幀超過上限 {max_frames} 幀",
            details={
                "job_id": ctx.job_id,
                "source_frames": frames,
                "aligned_frames": aligned,
                "max_frames": max_frames,
                "env": ENV_MAX_FRAMES,
            },
        )
    raw_width = ctx.params.get("width") if ctx.params.get("width") is not None else ctx.probe.get("width")
    raw_height = ctx.params.get("height") if ctx.params.get("height") is not None else ctx.probe.get("height")
    try:
        width, height = snap_dimension(int(raw_width or 0), int(raw_height or 0))
    except ValueError:
        return
    max_pixels = _env_positive_int(ENV_MAX_PIXELS, DEFAULT_MAX_PIXELS)
    if width * height > max_pixels:
        raise JobFailure(
            "resolution_too_large_for_character_swap",
            f"character_swap 輸出解析度 {width}x{height}（{width * height} pixels）超過上限 {max_pixels} pixels",
            details={
                "job_id": ctx.job_id,
                "width": width,
                "height": height,
                "pixels": width * height,
                "max_pixels": max_pixels,
                "env": ENV_MAX_PIXELS,
            },
        )


def _render_character_swap(ctx: JobContext, client: Any) -> None:
    """Render the whole clip with the official H3 character-swap v1.1 workflow."""

    _enforce_character_swap_limits(ctx)
    source_video_name = _prepare_source_video_for_render(ctx, client)
    _set_progress(
        ctx,
        stage="rendering",
        status="rendering",
        percent=14,
        shot_index=1,
        shot_total=1,
        current_shot="character_swap",
        current_shot_range=f"0-{int(ctx.probe.get('frame_count') or 0)}",
        current_shot_frames=int(ctx.probe.get("frame_count") or 0),
        message="提交 character-swap native workflow…",
    )
    for shot in ctx.shots:
        shot["status"] = "running"
        shot["started_at"] = now_iso()
    _save_shots(ctx)
    t0 = time.monotonic()
    try:
        workflow, effective = build_character_swap_workflow(
            ctx.params,
            source_video_name=source_video_name,
            reference_image_name=ctx.uploaded_reference_name,
            filename_prefix=f"Tela/character_swap/{ctx.job_id}/final",
            fps=float(ctx.probe.get("fps") or 24.0),
            width=int(ctx.probe.get("width") or 0),
            height=int(ctx.probe.get("height") or 0),
            frame_count=int(ctx.probe.get("frame_count") or 0),
            shots=ctx.shots,
        )
    except ValueError as exc:
        raise JobFailure(
            "invalid_input",
            f"character_swap workflow build failed: {exc}",
            details={"job_id": ctx.job_id, "reason": str(exc)},
        ) from exc
    ctx.character_swap_effective = effective
    shared_params = {
        key: effective.get(key)
        for key in (
            "details",
            "action",
            "auto_details",
            "prompt_source",
            "steps",
            "seed",
            "width",
            "height",
            "aligned_frame_count",
            "source_frame_count",
            "guide_padding_frames",
            "turbo_lora",
            "turbo_lora_strength",
            "swap_lora",
            "swap_lora_strength",
            "guide_frame_idx",
            "prompt",
            "source_video_input",
        )
    }
    for shot in ctx.shots:
        shot["ref_source"] = "uploaded"
        shot["params"] = {**shared_params, "timeline_start_frame": shot.get("start_frame"), "timeline_end_frame": shot.get("end_frame")}
        shot["workflow_node_count"] = len(workflow)
    _save_shots(ctx)
    _set_progress(
        ctx,
        percent=16,
        current_shot="character_swap",
        message=(
            f"character_swap 渲染中（{effective['width']}x{effective['height']} / "
            f"{effective['aligned_frame_count']} 帧 17n+5 / {effective['steps']} 步）"
        ),
    )
    prompt_id: str | None = None
    try:
        submit = client.submit(workflow)
        prompt_id = str(submit["prompt_id"])
        for shot in ctx.shots:
            shot["comfy_prompt_id"] = prompt_id
        _update_job(ctx.app_state, ctx.job_id, {"comfy_prompt_id": prompt_id}, only_active=False)
        _save_shots(ctx)
        entry = _wait_for_prompt(
            ctx,
            client,
            prompt_id,
            {"index": 0, "name": "character_swap"},
            timeout_override=_character_swap_poll_timeout(ctx, client, effective["aligned_frame_count"]),
        )
        files = extract_output_files(entry)
        video_file = pick_video_output(files)
        if video_file is None:
            raise ComfyUIError(
                "ComfyUI character_swap prompt completed without a video output",
                code="comfyui_no_output",
                status=502,
                details={
                    "job_id": ctx.job_id,
                    "prompt_id": prompt_id,
                    "files": files[:10],
                },
            )
        data = client.view_image(
            video_file["filename"],
            subfolder=video_file.get("subfolder") or "",
            folder_type=video_file.get("type") or "output",
        )
        output_path = ctx.workdir / "character_swap.mp4"
        output_path.write_bytes(data)
        ctx.character_swap_output = output_path
        elapsed_ms = round((time.monotonic() - t0) * 1000, 1)
        for shot in ctx.shots:
            shot.update(
                {
                    "status": "completed",
                    "duration_ms": elapsed_ms,
                    "comfy_prompt_id": prompt_id,
                    "output_filename": video_file["filename"],
                    "output_size_bytes": len(data),
                    "report": None,
                    "report_parsed": None,
                    "face_count": None,
                    "faces_found_frames": None,
                    "lost_frames": None,
                    "redrawn": True,
                    "error": None,
                    "finished_at": now_iso(),
                }
            )
        _save_shots(ctx)
        _set_progress(
            ctx,
            percent=88,
            shot_index=1,
            shot_total=1,
            current_shot="character_swap",
            message=f"character_swap 渲染完成（{elapsed_ms / 1000:.1f}s）",
        )
    except JobCancelled:
        _cancel_prompt_quiet(client, prompt_id)
        for shot in ctx.shots:
            shot["status"] = "cancelled"
            shot["finished_at"] = now_iso()
        try:
            _save_shots(ctx, allow_cancelled=True)
        except JobCancelled:
            pass
        raise
    except JobFailure:
        _cancel_prompt_quiet(client, prompt_id)
        raise
    except ComfyUIError as exc:
        _cancel_prompt_quiet(client, prompt_id)
        mapped = _comfy_error_dict(exc, job_id=ctx.job_id)
        for shot in ctx.shots:
            shot.update(
                {
                    "status": "failed",
                    "duration_ms": round((time.monotonic() - t0) * 1000, 1),
                    "finished_at": now_iso(),
                    "error": mapped,
                }
            )
        try:
            _save_shots(ctx, allow_cancelled=True)
        except JobCancelled:
            pass
        raise
    except Exception:
        _cancel_prompt_quiet(client, prompt_id)
        raise


def _render_shots(ctx: JobContext) -> None:
    total = len(ctx.shots)
    with comfy_client_for_state(ctx.app_state) as client:
        _prepare_reference_for_render(ctx, client)
        if ctx.params.get("mode") == "character_swap":
            _render_character_swap(ctx, client)
            return
        _set_progress(ctx, stage="rendering", status="rendering", percent=12, message="开始逐镜提交 ComfyUI…")
        for position, shot in enumerate(ctx.shots):
            _check_cancelled(ctx)
            shot_index = int(shot["index"])
            shot["status"] = "running"
            shot["started_at"] = now_iso()
            _save_shots(ctx)
            base_percent = 12 + round(76 * position / max(total, 1))
            _set_progress(
                ctx,
                percent=base_percent,
                shot_index=position + 1,
                shot_total=total,
                current_shot=shot["name"],
                current_shot_index=shot_index,
                current_shot_range=f"{shot['start_frame']}-{shot['end_frame']}",
                current_shot_frames=shot["frame_count"],
                message=f"提交 {shot['name']}（帧 {shot['start_frame']}-{shot['end_frame']}）",
            )
            t0 = time.monotonic()
            workflow, effective = build_face_refine_workflow(
                ctx.params,
                shot,
                source_video_path=str(ctx.render_source_path),
                reference_image_name=ctx.uploaded_reference_name,
                filename_prefix=f"Tela/faceswap/{ctx.job_id}/{shot['name']}",
                fps=float(ctx.probe.get("fps") or 24.0),
            )
            shot["ref_source"] = effective.get("ref_source")
            shot["params"] = {
                key: effective.get(key)
                for key in (
                    "denoise",
                    "steps",
                    "seed",
                    "canvas",
                    "crop_factor",
                    "feather",
                    "mask_dilation",
                    "face_select",
                    "face_select_index",
                    "ref_source",
                )
            }
            shot["workflow_node_count"] = len(workflow)
            try:
                submit = client.submit(workflow)
                prompt_id = str(submit["prompt_id"])
                shot["comfy_prompt_id"] = prompt_id
                _update_job(ctx.app_state, ctx.job_id, {"comfy_prompt_id": prompt_id}, only_active=False)
                _save_shots(ctx)
                _set_progress(
                    ctx,
                    percent=min(88, base_percent + 2),
                    current_shot=shot["name"],
                    message=f"{shot['name']} 渲染中（ComfyUI prompt {prompt_id[:8]}…）",
                )
                entry = _wait_for_prompt(ctx, client, prompt_id, shot)
                files = extract_output_files(entry)
                video_file = pick_video_output(files)
                if video_file is None:
                    raise ComfyUIError(
                        "ComfyUI prompt completed without a video output",
                        code="comfyui_no_output",
                        status=502,
                        details={"job_id": ctx.job_id, "shot": shot_index, "prompt_id": prompt_id, "files": files[:10]},
                    )
                data = client.view_image(
                    video_file["filename"],
                    subfolder=video_file.get("subfolder") or "",
                    folder_type=video_file.get("type") or "output",
                )
                shot_out = ctx.workdir / f"{shot['name']}.mp4"
                shot_out.write_bytes(data)
                report_text = extract_report_text(entry)
                parsed = parse_face_report(report_text)
                elapsed_ms = round((time.monotonic() - t0) * 1000, 1)
                lost_frames = parsed.get("lost_frames")
                if lost_frames is None and parsed.get("found_frames") is not None:
                    lost_frames = max(0, int(shot.get("frame_count", 0)) - int(parsed["found_frames"]))
                shot.update(
                    {
                        "status": "completed",
                        "duration_ms": elapsed_ms,
                        "comfy_prompt_id": prompt_id,
                        "output_filename": video_file["filename"],
                        "output_size_bytes": len(data),
                        "report": report_text[:4000] if report_text else None,
                        "report_parsed": parsed or None,
                        "face_count": parsed.get("faces_max"),
                        "faces_found_frames": parsed.get("found_frames"),
                        "lost_frames": lost_frames,
                        "redrawn": parsed.get("has_faces") if parsed else None,
                        "error": None,
                        "_output_file": str(shot_out),
                        "finished_at": now_iso(),
                    }
                )
                _save_shots(ctx)
                _set_progress(
                    ctx,
                    percent=12 + round(76 * (position + 1) / max(total, 1)),
                    shot_index=position + 1,
                    shot_total=total,
                    current_shot=shot["name"],
                    message=f"{shot['name']} 完成（{elapsed_ms / 1000:.1f}s）",
                )
            except JobCancelled:
                _cancel_prompt_quiet(client, shot.get("comfy_prompt_id"))
                shot["status"] = "cancelled"
                shot["finished_at"] = now_iso()
                try:
                    _save_shots(ctx, allow_cancelled=True)
                except JobCancelled:
                    pass
                raise
            except JobFailure:
                _cancel_prompt_quiet(client, shot.get("comfy_prompt_id"))
                raise
            except ComfyUIError as exc:
                _cancel_prompt_quiet(client, shot.get("comfy_prompt_id"))
                mapped = _comfy_error_dict(
                    exc,
                    job_id=ctx.job_id,
                    shot=shot_index,
                    prompt_id=shot.get("comfy_prompt_id"),
                )
                shot.update(
                    {
                        "status": "failed",
                        "duration_ms": round((time.monotonic() - t0) * 1000, 1),
                        "finished_at": now_iso(),
                        "error": mapped,
                    }
                )
                try:
                    _save_shots(ctx, allow_cancelled=True)
                except JobCancelled:
                    pass
                raise
            except Exception:
                _cancel_prompt_quiet(client, shot.get("comfy_prompt_id"))
                raise


def _compose(ctx: JobContext) -> None:
    _set_progress(ctx, stage="composing", status="composing", percent=90, message="拼接镜头并保留原声…")
    if ctx.params.get("mode") == "character_swap":
        # The native workflow renders the whole clip (all shots) in one prompt; remux
        # to normalise the audio track with the original source audio and trim the
        # 17n+5 latent padding frames back to the source frame count.
        if (
            ctx.character_swap_output is None
            or not ctx.character_swap_output.is_file()
            or ctx.character_swap_output.stat().st_size <= 0
        ):
            raise JobFailure("shot_missing", "character_swap produced no rendered output")
        final_path = ctx.workdir / "final.mp4"
        source_frames = int(ctx.probe.get("frame_count") or 0)
        ctx.media.assemble(
            [ctx.character_swap_output],
            ctx.source_path,
            final_path,
            ctx.workdir,
            has_audio=bool(ctx.probe.get("has_audio")),
            source_audio_codec=ctx.probe.get("audio_codec"),
            max_frames=source_frames if source_frames > 0 else None,
        )
        if not final_path.is_file() or final_path.stat().st_size <= 0:
            raise MediaCommandError("assembled output video is missing or empty")
        ctx.final_path = final_path
        _set_progress(ctx, stage="qa", percent=94, message="质检（几何/原声/身份门禁）…")
        return
    shot_paths = []
    for shot in ctx.shots:
        path_text = shot.get("_output_file")
        if shot.get("status") != "completed" or not path_text:
            raise JobFailure(
                "shot_missing",
                f"shot {shot.get('name')} has no rendered output",
                details={"shot": shot.get("index"), "status": shot.get("status")},
            )
        shot_paths.append(Path(path_text))
    final_path = ctx.workdir / "final.mp4"
    ctx.media.assemble(
        shot_paths,
        ctx.source_path,
        final_path,
        ctx.workdir,
        has_audio=bool(ctx.probe.get("has_audio")),
        source_audio_codec=ctx.probe.get("audio_codec"),
    )
    if not final_path.is_file() or final_path.stat().st_size <= 0:
        raise MediaCommandError("assembled output video is missing or empty")
    ctx.final_path = final_path
    _set_progress(ctx, stage="qa", percent=94, message="质检（几何/原声/对比帧）…")


def _sample_frames(frame_count: int) -> list[int]:
    count = int(frame_count or 0)
    if count <= 0:
        return [0]
    picks = sorted({0, count // 2, count - 1})
    return [max(0, min(count - 1, item)) for item in picks]


def _store_library_asset(
    db,
    data_root: Path,
    *,
    asset_id: str,
    kind: str,
    filename: str,
    content_type: str,
    size_bytes: int,
    sha256: str,
    relative: str,
    source: str,
    tags: list[str],
    metadata: dict[str, Any],
    user_agent: str | None,
    stamp: str,
) -> dict[str, Any]:
    db.execute(
        "INSERT INTO library_asset(id,kind,filename,content_type,size_bytes,sha256,path,source,"
        "license_status,episode_id,series_id,tags_json,metadata_json,notes,status,version,"
        "created_by,updated_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            asset_id,
            kind,
            filename,
            content_type,
            size_bytes,
            sha256,
            relative,
            source,
            "unverified",
            None,
            None,
            dumps(tags),
            dumps(metadata),
            None,
            "active",
            1,
            user_agent,
            user_agent,
            stamp,
            stamp,
        ),
    )
    return {
        "asset_id": asset_id,
        "artifact_id": asset_id,
        "filename": filename,
        "content_type": content_type,
        "size_bytes": size_bytes,
        "sha256": sha256,
        "path": relative,
        "content_url": f"/api/v1/library/assets/{asset_id}/content",
        "thumb_url": f"/api/v1/library/assets/{asset_id}/thumb",
    }


def _write_bytes_under_root(data_root: Path, relative: str, data: bytes) -> Path:
    root = data_root.resolve()
    target = (root / relative).resolve()
    if not target.is_relative_to(root):
        raise JobFailure("invalid_path", f"path escapes data root: {relative}")
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    temp.write_bytes(data)
    os.replace(temp, target)
    return target


def _copy_under_root(data_root: Path, source: Path, relative: str) -> Path:
    root = data_root.resolve()
    target = (root / relative).resolve()
    if not target.is_relative_to(root):
        raise JobFailure("invalid_path", f"path escapes data root: {relative}")
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    shutil.copyfile(source, temp)
    os.replace(temp, target)
    return target


def _store_output_video(ctx: JobContext, out_probe: dict[str, Any]) -> dict[str, Any]:
    assert ctx.final_path is not None
    asset_id = "vid_" + uuid.uuid4().hex
    relative = f"library/videos/face_swap/{asset_id}.mp4"
    target = _copy_under_root(ctx.data_root, ctx.final_path, relative)
    size_bytes = target.stat().st_size
    sha256 = library_paths.sha256_file(target)
    stamp = now_iso()
    mode = str(ctx.params.get("mode") or "refine")
    metadata = {
        "source": "face_swap",
        "synthetic_face": True,
        "mode": mode,
        "job_id": ctx.job_id,
        "source_asset_id": ctx.row.get("source_asset_id"),
        "reference_asset_id": ctx.row.get("reference_asset_id"),
        "reference_source": ctx.row.get("reference_source") or ctx.reference_source,
        "consent_confirmed": bool(ctx.params.get("consent_confirmed")),
        "params": {
            key: ctx.params.get(key)
            for key in (
                "mode",
                "denoise",
                "steps",
                "seed",
                "canvas",
                "crop_factor",
                "feather",
                "mask_dilation",
                "colour_match",
                "blend",
                "face_select",
                "face_select_index",
                "detector",
                "unet",
                "lora",
                "clip_name",
                "prompt_clip_name",
                "video_vae",
                "audio_vae",
                "turbo_lora",
                "turbo_lora_strength",
                "swap_lora",
                "swap_lora_strength",
                "details",
                "action",
                "auto_details",
                "width",
                "height",
                "guide_frame_idx",
            )
        },
        "cuts": ctx.cuts,
        "cuts_method": ctx.cuts_method,
        "shots": [
            {
                key: shot.get(key)
                for key in (
                    "index",
                    "name",
                    "start_frame",
                    "end_frame",
                    "frame_count",
                    "status",
                    "face_count",
                    "redrawn",
                    "duration_ms",
                    "ref_source",
                    "params",
                )
            }
            for shot in ctx.shots
        ],
        "video": out_probe,
        "duration_ms": None,
    }
    if mode == "character_swap" and ctx.character_swap_effective:
        metadata["character_swap"] = {
            key: ctx.character_swap_effective.get(key)
            for key in (
                "details",
                "action",
                "auto_details",
                "prompt_source",
                "steps",
                "seed",
                "sigmas",
                "width",
                "height",
                "source_frame_count",
                "aligned_frame_count",
                "guide_padding_frames",
                "turbo_lora",
                "turbo_lora_strength",
                "swap_lora",
                "swap_lora_strength",
                "guide_frame_idx",
                "timeline",
                "prompt",
                "source_video_input",
            )
        }
    try:
        with ctx.app_state.db.write() as db:
            stored = _store_library_asset(
                db,
                ctx.data_root,
                asset_id=asset_id,
                kind="video",
                filename=f"face_swap_{ctx.job_id}_{mode}.mp4",
                content_type="video/mp4",
                size_bytes=size_bytes,
                sha256=sha256,
                relative=relative,
                source="face_swap",
                tags=["face_swap", mode],
                metadata=metadata,
                user_agent=ctx.row.get("created_by"),
                stamp=stamp,
            )
    except Exception:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    ctx.created_assets.append({"asset_id": asset_id, "path": relative, "kind": "video"})
    stored.update(
        {
            "width": out_probe.get("width"),
            "height": out_probe.get("height"),
            "fps": out_probe.get("fps"),
            "frame_count": out_probe.get("frame_count"),
            "duration_ms": out_probe.get("duration_ms"),
            "has_audio": out_probe.get("has_audio"),
        }
    )
    return stored


def _store_compare_frame(
    ctx: JobContext,
    *,
    role: str,
    frame: int,
    path: Path,
) -> dict[str, Any]:
    asset_id = "cmp_" + uuid.uuid4().hex
    data = path.read_bytes()
    suffix = path.suffix.lower() or ".png"
    relative = f"library/images/face_swap/{asset_id}{suffix}"
    _write_bytes_under_root(ctx.data_root, relative, data)
    sha256 = library_paths.sha256_bytes(data)
    content_type = "image/png" if suffix == ".png" else "image/jpeg"
    stamp = now_iso()
    metadata = {
        "source": "face_swap_compare",
        "role": role,
        "frame": frame,
        "job_id": ctx.job_id,
        "mode": ctx.params.get("mode"),
    }
    try:
        with ctx.app_state.db.write() as db:
            stored = _store_library_asset(
                db,
                ctx.data_root,
                asset_id=asset_id,
                kind="image",
                filename=f"face_swap_{ctx.job_id}_f{frame:04d}_{role}{suffix}",
                content_type=content_type,
                size_bytes=len(data),
                sha256=sha256,
                relative=relative,
                source="face_swap_compare",
                tags=["face_swap", "compare"],
                metadata=metadata,
                user_agent=ctx.row.get("created_by"),
                stamp=stamp,
            )
    except Exception:
        try:
            target = (ctx.data_root.resolve() / relative).resolve()
            if target.is_relative_to(ctx.data_root.resolve()):
                target.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    ctx.created_assets.append({"asset_id": asset_id, "path": relative, "kind": "image"})
    return stored


def _score_identity(
    ctx: JobContext, frames: list[int]
) -> tuple[dict[str, Any] | None, str, str | None]:
    """Best-effort CLIP-vision identity score (never blocks delivery)."""

    model = str(ctx.params.get("identity_model") or "clip_vision")
    mode = str(ctx.params.get("mode") or ctx.row.get("mode") or "refine")
    if mode != "swap" or ctx.reference_path is None:
        return None, model, "identity scoring skipped: refine/self reference has no external reference face image"
    scorer = getattr(ctx.media, "score_identity", None)
    if not callable(scorer):
        return None, model, "identity scoring skipped: media adapter does not implement score_identity"
    try:
        payload, reason = scorer(
            ctx.reference_path,
            ctx.final_path,
            picks=frames,
            identity_model=model,
        )
    except MediaCommandError as exc:
        return None, model, f"identity scoring skipped: {exc}"
    except Exception as exc:  # pragma: no cover - defensive (identity score is non-blocking)
        logger.warning("identity scoring failed for job %s: %s", ctx.job_id, exc)
        return None, model, f"identity scoring skipped: {type(exc).__name__}: {exc}"
    if not isinstance(payload, Mapping):
        return None, model, reason or "identity scoring skipped"
    return dict(payload), model, None


def _score_identity_character_swap(
    ctx: JobContext,
) -> tuple[dict[str, Any] | None, str, str | None]:
    """Fail-closed ArcFace / contrast / source-SSIM gate for character_swap jobs."""

    model = "arcface"
    if ctx.reference_path is None:
        return None, model, "character_swap requires a reference image for identity QA"
    scorer = getattr(ctx.media, "score_identity_arcface", None)
    if not callable(scorer):
        return None, model, "identity QA skipped: media adapter does not implement score_identity_arcface"
    try:
        payload, reason = scorer(ctx.reference_path, ctx.source_path, ctx.final_path)
    except MediaCommandError as exc:
        return None, model, f"identity QA skipped: {exc}"
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("character_swap identity QA failed for job %s: %s", ctx.job_id, exc)
        return None, model, f"identity QA skipped: {type(exc).__name__}: {exc}"
    if not isinstance(payload, Mapping):
        return None, model, reason or "identity QA skipped"
    if payload.get("available") is False:
        return None, model, str(payload.get("reason") or "identity QA unavailable")
    return (
        dict(payload),
        str(payload.get("identity_model") or payload.get("model") or model),
        None,
    )


def _source_face_ssim_mean(payload: Mapping[str, Any]) -> float | None:
    metrics = payload.get("source_face_ssim")
    if isinstance(metrics, Mapping):
        value = metrics.get("mean")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    return None


def _annotate_output_qa(ctx: JobContext, qa: Mapping[str, Any]) -> None:
    """Persist QA verdict/gate markers on the output library asset metadata."""

    output = ctx.output if isinstance(ctx.output, Mapping) else {}
    asset_id = output.get("asset_id")
    if not asset_id:
        return
    checks = qa.get("checks") if isinstance(qa.get("checks"), Mapping) else {}
    try:
        with ctx.app_state.db.write() as db:
            row = db.execute(
                "SELECT metadata_json FROM library_asset WHERE id=?", (asset_id,)
            ).fetchone()
            if row is None:
                return
            metadata = loads(row["metadata_json"], {})
            if not isinstance(metadata, dict):
                metadata = {}
            metadata.update(
                {
                    "qa_verdict": qa.get("verdict"),
                    "qa_status": qa.get("status"),
                    "qa_gate": {
                        key: checks.get(key)
                        for key in ("identity_available", "identity_match", "source_changed")
                        if key in checks
                    },
                    "qa_identity_available": checks.get("identity_available"),
                    "qa_frame_count_expected": checks.get("frame_count_expected"),
                    "qa_frame_alignment_ok": checks.get("frame_alignment_ok"),
                }
            )
            db.execute(
                "UPDATE library_asset SET metadata_json=?, updated_at=? WHERE id=?",
                (dumps(metadata), now_iso(), asset_id),
            )
    except Exception:  # pragma: no cover - metadata annotation is best effort
        logger.exception("failed to annotate QA metadata for output asset %s", asset_id)


def _build_qa(
    ctx: JobContext,
    out_probe: dict[str, Any],
    face_qa: dict[str, Any] | None,
    face_qa_reason: str | None,
    psnr_samples: list[dict[str, Any]],
    *,
    identity_payload: dict[str, Any] | None = None,
    identity_model: str = "clip_vision",
    identity_reason: str | None = None,
) -> dict[str, Any]:
    src = ctx.probe
    out = out_probe
    warnings: list[str] = list(ctx.warnings)
    mode = str(ctx.params.get("mode") or ctx.row.get("mode") or "refine")
    inside_diff = None
    outside_diff = None
    faces_in_output = None
    if isinstance(face_qa, Mapping):
        inside_diff = face_qa.get("abs_diff_inside_facebox")
        outside_diff = face_qa.get("abs_diff_outside_facebox")
        faces_in_output = face_qa.get("faces_in_output")
    outside_limit = _env_float(
        "TELA_FACE_SWAP_QA_OUTSIDE_MAX", OUTSIDE_DIFF_MAX_DEFAULT, minimum=0.0
    )
    src_frame_count = int(src.get("frame_count") or 0)
    out_frame_count = int(out.get("frame_count") or 0)
    frame_delta = out_frame_count - src_frame_count
    expected_frame_count = src_frame_count
    expected_width = src.get("width")
    expected_height = src.get("height")
    aligned_frame_count = None
    if mode == "character_swap":
        aligned_frame_count = int(
            ctx.character_swap_effective.get("aligned_frame_count")
            or (align_frame_count_17n5(src_frame_count) if src_frame_count > 0 else 0)
        )
        # compose trims the 17n+5 latent padding back to the source frame count
        expected_frame_count = src_frame_count
        if ctx.character_swap_effective:
            expected_width = ctx.character_swap_effective.get("width") or expected_width
            expected_height = ctx.character_swap_effective.get("height") or expected_height
    frame_count_match = (
        out_frame_count == expected_frame_count if mode == "character_swap" else frame_delta == 0
    )
    audio_duration_delta_ms = None
    if (
        src.get("has_audio")
        and out.get("has_audio")
        and isinstance(src.get("audio_duration_ms"), (int, float))
        and isinstance(out.get("audio_duration_ms"), (int, float))
    ):
        audio_duration_delta_ms = round(float(out["audio_duration_ms"]) - float(src["audio_duration_ms"]), 1)
    checks: dict[str, Any] = {
        "resolution_match": (out.get("width"), out.get("height")) == (expected_width, expected_height),
        "fps_match": abs(float(out.get("fps") or 0.0) - float(src.get("fps") or 0.0)) <= 0.05,
        "frame_count_match": frame_count_match,
        "frame_count_delta": frame_delta,
        "audio_preserved": bool(out.get("has_audio")) if src.get("has_audio") else not bool(out.get("has_audio")),
        "audio_duration_ok": None if audio_duration_delta_ms is None else audio_duration_delta_ms >= -20.0,
        "audio_duration_delta_ms": audio_duration_delta_ms,
        "inside_changed": None,
        "outside_diff_ok": None,
        "faces_detected_in_output": None,
        "identity_available": None,
        "identity_match": None,
        "source_changed": None,
    }
    if mode == "character_swap":
        checks["frame_count_expected"] = expected_frame_count
        checks["frame_alignment_ok"] = frame_count_match
        checks["aligned_frame_count"] = aligned_frame_count
        checks["guide_padding_frames"] = ctx.character_swap_effective.get("guide_padding_frames")
        checks["resolution_expected"] = [expected_width, expected_height]
    if inside_diff is not None:
        checks["inside_changed"] = float(inside_diff) >= 0.2
    if outside_diff is not None:
        checks["outside_diff_ok"] = float(outside_diff) <= outside_limit
    if isinstance(faces_in_output, list) and faces_in_output:
        checks["faces_detected_in_output"] = all(
            isinstance(item, Mapping) and (item.get("faces") is None or int(item.get("faces") or 0) >= 1)
            for item in faces_in_output
        )
    if not checks["resolution_match"]:
        warnings.append(
            f"输出分辨率与预期不一致：{out.get('width')}x{out.get('height')} vs "
            f"{expected_width}x{expected_height}"
            + (f"（源片 {src.get('width')}x{src.get('height')}）" if mode == "character_swap" else "")
        )
    if not checks["fps_match"]:
        warnings.append(f"输出帧率与源片不一致：{out.get('fps')} vs {src.get('fps')}")
    if not checks["frame_count_match"]:
        if mode == "character_swap":
            warnings.append(
                f"输出帧数与源片不一致（character_swap 应 trim 回源片帧数）：{out_frame_count} vs "
                f"{expected_frame_count}（latent 17n+5 对齐 {aligned_frame_count} 帧）"
            )
        else:
            warnings.append(f"输出帧数与源片不一致（差 {frame_delta} 帧）")
    if not checks["audio_preserved"]:
        warnings.append("输出音轨与源片不一致")
    if checks["audio_duration_ok"] is False:
        warnings.append(
            f"输出音轨比源片短 {-audio_duration_delta_ms:.1f} ms（音频尾部可能被截断）"
        )
    if checks["outside_diff_ok"] is False:
        if mode == "character_swap":
            warnings.append(
                f"脸框外像素变化 {outside_diff} 超过阈值 {outside_limit}（character_swap 全角色替换仅作参考，不参与 verdict）"
            )
        else:
            warnings.append(
                f"脸框外像素变化 {outside_diff} 超过阈值 {outside_limit}（可能被重新编码或遮罩外溢）"
            )
    if checks["inside_changed"] is False:
        warnings.append("脸框内几乎无变化（可能主体丢失或参考脸无效）")
    if checks["faces_detected_in_output"] is False:
        warnings.append("部分抽查帧未检测到输出人脸")
    if face_qa is None:
        warnings.append(face_qa_reason or "face QA helper unavailable; geometry-only QA")
    geometry_ok = (
        checks["resolution_match"]
        and checks["fps_match"]
        and checks["frame_count_match"]
        and checks["audio_preserved"]
        and checks["audio_duration_ok"] is not False
    )
    identity_score = None
    if isinstance(identity_payload, Mapping):
        raw_score = identity_payload.get("identity_score", identity_payload.get("score"))
        if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool):
            identity_score = round(float(raw_score), 4)
        identity_similarity: dict[str, Any] = {
            **dict(identity_payload),
            "available": True,
            "identity_model": identity_payload.get("identity_model") or identity_model,
            "identity_score": identity_score,
        }
    else:
        identity_similarity = {
            "available": False,
            "identity_model": identity_model,
            "identity_score": None,
            "reason": identity_reason or "identity scoring skipped",
        }
    if mode == "character_swap":
        # Full character replacement intentionally changes hair/clothing/body, so the
        # FaceRefine-style "outside the face box unchanged" gate does not apply.
        base_ok = geometry_ok and checks["inside_changed"] is not False
    else:
        base_ok = (
            geometry_ok
            and checks["outside_diff_ok"] is not False
            and checks["inside_changed"] is not False
        )
    if mode == "character_swap":
        identity_available = bool(identity_similarity.get("available"))
        checks["identity_available"] = identity_available
        if identity_available:
            identity_pass = identity_similarity.get("identity_pass")
            if identity_pass is None:
                identity_pass = identity_similarity.get("pass")
            checks["identity_match"] = bool(identity_pass)
            ssim_mean = _source_face_ssim_mean(identity_similarity)
            ssim_max = _env_float("TELA_FACE_SWAP_QA_SOURCE_SIMILARITY_MAX", 0.65, minimum=0.0)
            if ssim_mean is not None:
                checks["source_changed"] = bool(ssim_mean <= ssim_max)
            elif isinstance(identity_similarity.get("source_changed"), bool):
                checks["source_changed"] = bool(identity_similarity.get("source_changed"))
            else:
                checks["source_changed"] = False
            if checks["identity_match"] is False:
                warnings.append(
                    "character_swap 身份相似度未过门禁：ArcFace 分层面板或 contrast 检查失败（见 metrics.identity_similarity）"
                )
            if checks["source_changed"] is False:
                warnings.append(
                    f"输出脸与源脸仍过像（aligned-face SSIM {ssim_mean if ssim_mean is not None else 'n/a'} > {ssim_max}）；swap 可能未生效"
                )
            if base_ok and checks["identity_match"] and checks["source_changed"]:
                verdict = "pass"
            else:
                verdict = "fail"
        else:
            warnings.append(
                "character_swap 身份 QA 不可用（fail-closed，verdict=incomplete，不会 pass）："
                + str(identity_similarity.get("reason") or "identity QA unavailable")
            )
            verdict = "incomplete"
    else:
        verdict = "pass" if base_ok else "warn"
    return {
        "status": "ok" if face_qa is not None else "partial",
        "verdict": verdict,
        "identity_score": identity_score,
        "checks": checks,
        "metrics": {
            "source": {
                "width": src.get("width"),
                "height": src.get("height"),
                "fps": src.get("fps"),
                "frame_count": src.get("frame_count"),
                "duration_ms": src.get("duration_ms"),
                "audio_duration_ms": src.get("audio_duration_ms"),
                "has_audio": src.get("has_audio"),
            },
            "output": {
                "width": out.get("width"),
                "height": out.get("height"),
                "fps": out.get("fps"),
                "frame_count": out.get("frame_count"),
                "duration_ms": out.get("duration_ms"),
                "audio_duration_ms": out.get("audio_duration_ms"),
                "has_audio": out.get("has_audio"),
            },
            "face": face_qa,
            "psnr_samples": psnr_samples,
            "outside_diff_limit": outside_limit,
            "identity_similarity": identity_similarity,
            **(
                {
                    "character_swap": {
                        key: ctx.character_swap_effective.get(key)
                        for key in (
                            "details",
                            "action",
                            "auto_details",
                            "prompt_source",
                            "steps",
                            "seed",
                            "sigmas",
                            "width",
                            "height",
                            "source_frame_count",
                            "aligned_frame_count",
                            "guide_padding_frames",
                            "turbo_lora",
                            "turbo_lora_strength",
                            "swap_lora",
                            "swap_lora_strength",
                            "guide_frame_idx",
                            "timeline",
                        )
                    }
                }
                if mode == "character_swap" and ctx.character_swap_effective
                else {}
            ),
        },
        "face_check": {
            "available": face_qa is not None,
            "reason": None if face_qa is not None else face_qa_reason,
        },
        "warnings": warnings,
    }


def _qa(ctx: JobContext) -> None:
    assert ctx.final_path is not None and ctx.source_path is not None
    out_probe = ctx.media.probe(ctx.final_path)
    ctx.output_probe = out_probe
    ctx.output = _store_output_video(ctx, out_probe)
    _set_progress(ctx, stage="qa", percent=96, message="质检：对比帧与脸框内外差异…")

    frames = _sample_frames(int(ctx.probe.get("frame_count") or 0))
    fps = float(ctx.probe.get("fps") or 24.0)
    psnr_samples: list[dict[str, Any]] = []
    for frame in frames:
        t = frame / fps if fps else 0.0
        psnr = None
        try:
            psnr = ctx.media.measure_psnr(ctx.source_path, ctx.final_path, t)
        except MediaCommandError:
            psnr = None
        psnr_samples.append({"frame": frame, "t": round(t, 3), "psnr": psnr})

    face_qa = None
    face_qa_reason = None
    try:
        face_qa, face_qa_reason = ctx.media.run_face_qa(
            ctx.source_path, ctx.final_path, picks=frames
        )
    except MediaCommandError as exc:
        face_qa_reason = str(exc)
    if str(ctx.params.get("mode") or ctx.row.get("mode") or "refine") == "character_swap":
        identity_payload, identity_model, identity_reason = _score_identity_character_swap(ctx)
    else:
        identity_payload, identity_model, identity_reason = _score_identity(ctx, frames)

    compare_dir = ctx.workdir / "compare"
    compare_dir.mkdir(parents=True, exist_ok=True)
    for frame in frames:
        t = frame / fps if fps else 0.0
        src_png = compare_dir / f"f{frame:04d}_source.png"
        out_png = compare_dir / f"f{frame:04d}_output.png"
        pair_png = compare_dir / f"f{frame:04d}_pair.png"
        try:
            ctx.media.extract_frame_png(ctx.source_path, t, src_png)
            ctx.media.extract_frame_png(ctx.final_path, t, out_png)
            ctx.media.stack_pair(src_png, out_png, pair_png)
        except MediaCommandError as exc:
            ctx.warnings.append(f"compare frame {frame} failed: {exc}")
            continue
        if not src_png.is_file() or not out_png.is_file() or not pair_png.is_file():
            ctx.warnings.append(f"compare frame {frame} missing output files")
            continue
        source_asset = _store_compare_frame(ctx, role="source", frame=frame, path=src_png)
        output_asset = _store_compare_frame(ctx, role="output", frame=frame, path=out_png)
        pair_asset = _store_compare_frame(ctx, role="pair", frame=frame, path=pair_png)
        ctx.comparisons.append(
            {
                "frame": frame,
                "t": round(t, 3),
                "source_asset_id": source_asset["asset_id"],
                "source_content_url": source_asset["content_url"],
                "source_filename": source_asset["filename"],
                "output_asset_id": output_asset["asset_id"],
                "output_content_url": output_asset["content_url"],
                "output_filename": output_asset["filename"],
                "pair_asset_id": pair_asset["asset_id"],
                "pair_content_url": pair_asset["content_url"],
                "pair_filename": pair_asset["filename"],
            }
        )
    ctx.qa = _build_qa(
        ctx,
        out_probe,
        face_qa,
        face_qa_reason,
        psnr_samples,
        identity_payload=identity_payload,
        identity_model=identity_model,
        identity_reason=identity_reason,
    )
    _annotate_output_qa(ctx, ctx.qa)
    _update_job(
        ctx.app_state,
        ctx.job_id,
        {
            "video_json": {**ctx.progress.get("video", {}), "output": out_probe},
            "qa_json": ctx.qa,
            "result_json": {
                "output": ctx.output,
                "comparisons": ctx.comparisons,
                "qa": ctx.qa,
                "output_probe": out_probe,
                "warnings": ctx.qa.get("warnings", []),
            },
        },
    )


def _finalize(ctx: JobContext, started: float) -> bool:
    if ctx.output is None or ctx.qa is None:
        raise JobFailure("face_swap_failed", "job finished without output or QA")
    duration_ms = round((time.perf_counter() - started) * 1000, 1)
    row = _update_job(
        ctx.app_state,
        ctx.job_id,
        {
            "status": "completed",
            "finished_at": now_iso(),
            "duration_ms": duration_ms,
            "progress_json": {
                **ctx.progress,
                "stage": "completed",
                "percent": 100,
                "shot_index": len(ctx.shots),
                "shot_total": len(ctx.shots),
                "current_shot": None,
                "message": "完成",
                "updated_at": now_iso(),
            },
            "video_json": {**ctx.progress.get("video", {}), "output": ctx.output_probe},
            "qa_json": ctx.qa,
            "result_json": {
                "output": ctx.output,
                "comparisons": ctx.comparisons,
                "qa": ctx.qa,
                "output_probe": ctx.output_probe,
                "warnings": ctx.qa.get("warnings", []),
                "duration_ms": duration_ms,
            },
        },
    )
    if row is not None and row["status"] == "completed":
        _cleanup_workdir(ctx)
        return True
    # Cancelled between QA and finalize: do not leave orphan library assets.
    _cleanup_ctx_assets(ctx)
    _cleanup_workdir(ctx)
    return False


def _cleanup_workdir(ctx: JobContext) -> None:
    if not ctx.cleanup_workdir:
        return
    cleanup_job_workdir(ctx.app_state, ctx.job_id)


def _cleanup_ctx_assets(ctx: JobContext | None) -> None:
    """Delete library assets created during a job that ended cancelled/failed."""

    if ctx is None or not ctx.created_assets:
        return
    assets = list(ctx.created_assets)
    try:
        with ctx.app_state.db.write() as db:
            for item in assets:
                db.execute("DELETE FROM library_asset WHERE id=?", (item.get("asset_id"),))
    except Exception:  # pragma: no cover - defensive cleanup
        logger.exception("failed to delete orphan library assets for job %s", ctx.job_id)
    root = ctx.data_root.resolve()
    for item in assets:
        relative = item.get("path")
        if not relative:
            continue
        try:
            target = (root / str(relative)).resolve()
            if target.is_relative_to(root):
                target.unlink(missing_ok=True)
        except OSError:  # pragma: no cover - defensive cleanup
            pass
    ctx.created_assets.clear()


def _finish_cancelled(app_state: Any, job_id: str, started: float) -> None:
    row = fetch_job(app_state, job_id)
    if row is None or row["status"] == "cancelled":
        return
    if row["status"] in TERMINAL_STATUSES:
        return
    duration_ms = round((time.perf_counter() - started) * 1000, 1)
    _update_job(
        app_state,
        job_id,
        {
            "status": "cancelled",
            "cancel_requested": 1,
            "error_json": {"code": "cancelled", "message": "Cancelled by user", "details": {}},
            "finished_at": now_iso(),
            "duration_ms": duration_ms,
        },
        only_active=False,
    )


def _fail_job(app_state: Any, job_id: str, error: dict[str, Any], started: float) -> None:
    row = fetch_job(app_state, job_id)
    if row is None or row["status"] in TERMINAL_STATUSES:
        return
    duration_ms = round((time.perf_counter() - started) * 1000, 1)
    progress = loads(row.get("progress_json"), {}) or {}
    progress.update(
        {
            "stage": "failed",
            "percent": progress.get("percent", 0),
            "message": f"{error.get('code')}: {error.get('message')}",
            "updated_at": now_iso(),
        }
    )
    _update_job(
        app_state,
        job_id,
        {
            "status": "failed",
            "error_json": error,
            "progress_json": progress,
            "finished_at": now_iso(),
            "duration_ms": duration_ms,
        },
    )


def run_job(app_state: Any, job_id: str, cancel_event: threading.Event | None = None) -> None:
    """Run one face swap job to a terminal state (safe to call in a worker thread)."""

    row = fetch_job(app_state, job_id)
    if row is None:
        return
    if row["status"] in TERMINAL_STATUSES:
        if row["status"] == "cancelled":
            cleanup_job_workdir(app_state, job_id)
        return
    event = cancel_event or threading.Event()
    started = time.perf_counter()
    ctx: JobContext | None = None
    try:
        if row.get("cancel_requested") or event.is_set():
            _finish_cancelled(app_state, job_id, started)
            cleanup_job_workdir(app_state, job_id)
            return
        _update_job(app_state, job_id, {"status": "analyzing", "started_at": now_iso()})
        ctx = _prepare_context(app_state, row, event)
        _analyze(ctx)
        _render_shots(ctx)
        _compose(ctx)
        _qa(ctx)
        _finalize(ctx, started)
    except JobCancelled:
        _cleanup_ctx_assets(ctx)
        _finish_cancelled(app_state, job_id, started)
        cleanup_job_workdir(app_state, job_id)
    except JobFailure as exc:
        _cleanup_ctx_assets(ctx)
        _fail_job(
            app_state,
            job_id,
            {"code": exc.code, "message": exc.message, "details": exc.details},
            started,
        )
        cleanup_job_workdir(app_state, job_id)
    except ComfyUIError as exc:
        _cleanup_ctx_assets(ctx)
        _fail_job(app_state, job_id, _comfy_error_dict(exc, job_id=job_id), started)
        cleanup_job_workdir(app_state, job_id)
    except MediaCommandError as exc:
        _cleanup_ctx_assets(ctx)
        _fail_job(
            app_state,
            job_id,
            {"code": "media_error", "message": str(exc), "details": {"job_id": job_id}},
            started,
        )
        cleanup_job_workdir(app_state, job_id)
    except Exception as exc:  # pragma: no cover - defensive boundary
        logger.exception("face swap job %s crashed", job_id)
        _cleanup_ctx_assets(ctx)
        _fail_job(
            app_state,
            job_id,
            {
                "code": "face_swap_failed",
                "message": str(exc)[:500] or type(exc).__name__,
                "details": {"job_id": job_id, "exception_type": type(exc).__name__},
            },
            started,
        )
        cleanup_job_workdir(app_state, job_id)

__all__ = [
    "JOB_STATUSES",
    "TERMINAL_STATUSES",
    "JobCancelled",
    "JobContext",
    "JobFailure",
    "comfy_client_for_state",
    "fetch_job",
    "fetch_job_row",
    "run_job",
    "serialize_job",
]
