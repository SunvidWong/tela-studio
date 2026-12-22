"""Lip-sync jobs: async dispatch, receipt, audio asset and QA report."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from ..core import events
from ..core.auth import Principal, require
from ..core.config import adapter_float, adapter_setting
from ..core.errors import Error
from .common import (
    OptionalKey,
    atomic_write_bytes,
    check_path_series_access,
    check_series,
    dumps,
    ensure_ready,
    get_episode,
    load_json,
    now_iso,
    run_write,
    safe_component,
)
from .errors import AdapterBadOutput, AdapterError
from .lipsync import SUPPORTED_BACKEND_KINDS, lipsync_error_details
from .lipsync_backends import (
    LIPSYNC_OPTION_KEYS,
    CommandLipSyncProvider,
    LipSyncRequest,
    resolve_lipsync_mode,
    validate_lipsync_options,
)
from .lipsync_qa import run_lipsync_qa
from .serializers import serialize_lipsync_job

router = APIRouter(dependencies=[Depends(ensure_ready)])

Reader = Annotated[Principal, Depends(require("read"))]
Producer = Annotated[Principal, Depends(require("produce"))]

_SAFE_EXT = re.compile(r"^\.[A-Za-z0-9]{1,8}$")
_AUDIO_EXTS = {".wav", ".mp3", ".ogg", ".flac", ".m4a", ".aac", ".webm", ".bin"}


class LipSyncCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    episode_id: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] | None = None
    dubbing_job_id: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] | None = None
    job_id: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] | None = None
    video_path: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1024)] | None = None
    audio_path: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1024)] | None = None
    asset_id: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] | None = None
    audio_asset_id: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] | None = None
    backend: Annotated[str, StringConstraints(strip_whitespace=True, max_length=40)] | None = None
    options: dict[str, Any] = Field(default_factory=dict)

    @field_validator("backend")
    @classmethod
    def _backend(cls, value):
        if value is None:
            return None
        normalized = value.strip().lower()
        if normalized not in SUPPORTED_BACKEND_KINDS:
            raise ValueError(
                "backend must be one of " + ", ".join(SUPPORTED_BACKEND_KINDS)
            )
        return normalized

    @field_validator("options")
    @classmethod
    def _options(cls, value):
        unknown = sorted(set(value) - LIPSYNC_OPTION_KEYS)
        if unknown:
            raise ValueError(
                "unsupported lip sync option(s): "
                + ", ".join(unknown)
                + "; path settings are server-side env only"
            )
        try:
            encoded = json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"options must be JSON-serializable: {exc}") from exc
        if len(encoded) > 16384:
            raise ValueError("options is too large")
        try:
            validate_lipsync_options(value)
        except AdapterBadOutput as exc:
            raise ValueError(exc.detail) from exc
        return value


def _data_root(app) -> Path:
    app_obj = getattr(app, "app", app)
    state = getattr(app_obj, "state", app_obj)
    settings = getattr(state, "settings", None)
    if settings is not None and getattr(settings, "data_root", None) is not None:
        return Path(settings.data_root).expanduser().resolve()
    return (Path.home() / ".tela").resolve()


def _resolve_under_root(root: Path, raw: str, *, field: str) -> Path:
    candidate = Path(raw).expanduser()
    target = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
    if target.drive.upper() == "C:" or not target.is_relative_to(root):
        raise Error("invalid_path", 422, fields=[field])
    return target


def _resolve_input_file(
    root: Path, raw: str, *, field: str, user: Principal | None = None
) -> Path:
    target = _resolve_under_root(root, raw, field=field)
    if user is not None:
        check_path_series_access(user, root, target)
    if not target.is_file():
        raise Error("not_found", 404, resource=field, path=str(raw))
    return target


def _relative_to_root(root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        return path.name


def _series_from_projects_path(root: Path, target: Path) -> str | None:
    try:
        relative = target.expanduser().resolve().relative_to(
            (Path(root).expanduser().resolve() / "projects").resolve()
        )
    except (ValueError, OSError):
        return None
    if len(relative.parts) < 2:
        return None
    return relative.parts[0]


def _audio_from_asset(db, root: Path, asset_id: str, user: Principal) -> tuple[Path, dict[str, Any]]:
    row = db.execute("SELECT * FROM audio_asset WHERE id=?", (asset_id,)).fetchone()
    if row is None:
        raise Error("not_found", 404, resource="audio_asset", id=asset_id)
    data = dict(row)
    check_series(user, data.get("series_id"))
    metadata = load_json(data.get("metadata_json"), {})
    candidates: list[str] = []
    raw_path = str(data.get("path") or "")
    if raw_path:
        suffix = Path(raw_path).suffix.lower()
        if suffix in _AUDIO_EXTS:
            candidates.append(raw_path)
        elif suffix == ".json":
            sidecar = None
            try:
                sidecar_path = _resolve_under_root(
                    root, raw_path, field="asset_sidecar_path"
                )
                check_path_series_access(user, root, sidecar_path)
                if sidecar_path.is_file():
                    sidecar = load_json(
                        sidecar_path.read_text(encoding="utf8"), None
                    )
            except Error as exc:
                if exc.code == "forbidden":
                    raise
                sidecar = None
            except OSError:
                sidecar = None
            if isinstance(sidecar, dict):
                for stem in sidecar.get("stems") or []:
                    if isinstance(stem, dict) and stem.get("kind") == "dialogue" and stem.get("status") == "ready":
                        if stem.get("path"):
                            candidates.append(str(stem["path"]))
                if not candidates:
                    for line in sidecar.get("lines") or []:
                        audio = line.get("audio") if isinstance(line, dict) else None
                        if isinstance(audio, dict) and audio.get("path"):
                            candidates.append(str(audio["path"]))
    if not candidates and isinstance(metadata, dict):
        for stem in metadata.get("stems") or []:
            if isinstance(stem, dict) and stem.get("path") and stem.get("kind") == "dialogue":
                candidates.append(str(stem["path"]))
    existing = []
    for candidate in candidates:
        try:
            target = _resolve_under_root(root, candidate, field="asset_audio_path")
        except Error:
            continue
        check_path_series_access(user, root, target)
        if target.is_file() and str(target) not in existing:
            existing.append(str(target))
    if not existing:
        raise Error(
            "audio_path_required",
            422,
            detail="audio asset has no single ready audio file; pass audio_path explicitly",
        )
    if len(existing) > 1:
        raise Error(
            "audio_path_required",
            422,
            detail="audio asset has multiple line files; pass audio_path explicitly",
        )
    return Path(existing[0]), data


def _audio_from_dubbing_job(
    db, root: Path, job_id: str, user: Principal
) -> tuple[Path, dict[str, Any]]:
    row = db.execute("SELECT * FROM dubbing_job WHERE id=?", (job_id,)).fetchone()
    if row is None:
        raise Error("not_found", 404, resource="dubbing_job", id=job_id)
    data = dict(row)
    check_series(user, data.get("series_id"))
    results = load_json(data.get("results_json"), [])
    candidates: list[str] = []
    for item in results if isinstance(results, list) else []:
        if not isinstance(item, dict):
            continue
        audio = item.get("audio")
        if isinstance(audio, dict) and audio.get("path"):
            candidates.append(str(audio["path"]))
    if not candidates:
        raise Error(
            "audio_path_required",
            422,
            detail="dubbing job has no rendered line audio; pass audio_path explicitly",
        )
    if len(candidates) > 1:
        raise Error(
            "audio_path_required",
            422,
            detail=(
                "dubbing job has multiple line audio files; pass audio_path "
                "(single line or combined dialogue stem) explicitly"
            ),
        )
    target = _resolve_input_file(
        root, candidates[0], field="dubbing_audio_path", user=user
    )
    return target, data



def _fail_lipsync_job(app, job_id: str, error: str) -> None:
    now = now_iso()
    with app.state.db.write() as db:
        row = db.execute("SELECT * FROM lipsync_job WHERE id=?", (job_id,)).fetchone()
        if row is None:
            return
        db.execute(
            "UPDATE lipsync_job SET status='failed', error=?, finished_at=?, updated_at=? WHERE id=?",
            (error[:500], now, now, job_id),
        )
        events.append(
            db,
            "lipsync.failed",
            job_id,
            {
                "job_id": job_id,
                "episode_id": row["episode_id"],
                "error": error[:500],
                "provider": row["provider"],
                "model": row["model"],
            },
            row["series_id"],
        )


def execute_lipsync_job(app, job_id: str) -> None:
    """Background worker: run the configured lip-sync adapter and persist receipt."""

    root = _data_root(app)
    now = now_iso()
    with app.state.db.write() as db:
        row = db.execute("SELECT * FROM lipsync_job WHERE id=?", (job_id,)).fetchone()
        if row is None or row["status"] != "queued":
            return
        data = dict(row)
        request_payload = load_json(data.get("request_json"), {})
        db.execute(
            "UPDATE lipsync_job SET status='started', started_at=?, updated_at=? WHERE id=?",
            (now, now, job_id),
        )
        events.append(
            db,
            "lipsync.started",
            job_id,
            {
                "job_id": job_id,
                "episode_id": data.get("episode_id"),
                "video_path": data.get("video_path"),
                "audio_path": data.get("audio_path"),
                "backend": data.get("backend"),
            },
            data.get("series_id"),
        )
        adapter = getattr(app.state.audio_adapters, "lipsync", None)
        provider = getattr(adapter, "provider_id", None)
        model = getattr(adapter, "model", None)
        if provider:
            db.execute(
                "UPDATE lipsync_job SET provider=?, model=? WHERE id=?",
                (provider, model, job_id),
            )
    if adapter is None:
        _fail_lipsync_job(app, job_id, "AdapterNotConfigured: lip sync adapter missing")
        return
    try:
        video_file = _resolve_under_root(
            root, str(data["video_path"]), field="video_path"
        )
        audio_file = _resolve_under_root(
            root, str(data["audio_path"]), field="audio_path"
        )
        request = LipSyncRequest(
            video_path=str(video_file),
            audio_path=str(audio_file),
            episode_id=data.get("episode_id"),
            dubbing_job_id=data.get("dubbing_job_id"),
            backend=data.get("backend") or "wav2lip",
            options=request_payload.get("options") if isinstance(request_payload, dict) else {},
        )
        result = adapter.apply(request)
    except AdapterError as exc:
        _fail_lipsync_job(app, job_id, f"{exc.code}: {exc.detail}"[:500])
        return
    except Exception as exc:
        _fail_lipsync_job(app, job_id, f"{type(exc).__name__}: {exc}"[:500])
        return

    try:
        settings = getattr(app.state, "settings", None)
        series_id = data.get("series_id")
        episode_id = data.get("episode_id")
        if series_id and episode_id:
            output_dir = (
                root
                / "projects"
                / safe_component(series_id, "series_id")
                / "episodes"
                / safe_component(episode_id, "episode_id")
                / "audio"
            )
        elif series_id:
            output_dir = root / "projects" / safe_component(series_id, "series_id") / "audio"
        else:
            output_dir = root / "lipsync"
        suffix = Path(str((result.metadata or {}).get("out_ext") or ".mp4")).suffix.lower()
        if not _SAFE_EXT.match(suffix or ""):
            suffix = ".mp4"
        video_path = output_dir / f"{safe_component(job_id, 'job_id')}_lipsync{suffix}"
        atomic_write_bytes(root, video_path, result.video)
        video_sha = hashlib.sha256(result.video).hexdigest()
        video_metadata = dict(result.metadata or {})
        qa_hook = getattr(app.state, "lipsync_qa_hook", None)
        if callable(qa_hook):
            qa_report = qa_hook(
                str(video_path),
                source_video_path=str(video_file),
                audio_path=str(audio_file),
                result_metadata=video_metadata,
            )
        else:
            qa_report = run_lipsync_qa(
                str(video_path),
                source_video_path=str(video_file),
                audio_path=str(audio_file),
                result_metadata=video_metadata,
                ffprobe=adapter_setting(settings, "TELA_FFPROBE"),
            )
        # License status is a server decision: adapter sidecar values are never
        # trusted (a command/sidecar claiming verified must not bypass the gate).
        reported_license_status = video_metadata.get("license_status")
        license_status = "unverified"
        license_notes = video_metadata.get(
            "license_notes",
            "Wav2Lip open-source weights are research/personal/non-commercial only; "
            "verify license before production delivery",
        )
        sidecar_doc = {
            "schema": "tela.audio.lipsync.v1",
            "job_id": job_id,
            "episode_id": episode_id,
            "series_id": series_id,
            "dubbing_job_id": data.get("dubbing_job_id"),
            "backend": data.get("backend") or "wav2lip",
            "provider": result.provider,
            "model": result.model,
            "model_snapshot": result.model_snapshot,
            "request_id": result.request_id,
            "request": request_payload,
            "input": {
                "video_path": data.get("video_path"),
                "video_sha256": _file_sha256(video_file),
                "audio_path": data.get("audio_path"),
                "audio_sha256": _file_sha256(audio_file),
            },
            "output": {
                "video_path": _relative_to_root(root, video_path),
                "abs_path": str(video_path),
                "sha256": video_sha,
                "size_bytes": len(result.video),
                "duration_sec": result.duration_sec,
            },
            "qa": qa_report,
            "metadata": video_metadata,
            "license_status": license_status,
            "reported_license_status": reported_license_status,
            "license_notes": license_notes,
            "usage": {
                "seconds": result.usage.seconds,
                "calls": result.usage.calls,
            },
            "finished_at": now_iso(),
        }
        sidecar_path = output_dir / f"{safe_component(job_id, 'job_id')}.json"
        sidecar_bytes = dumps(sidecar_doc).encode("utf8")
        atomic_write_bytes(root, sidecar_path, sidecar_bytes)
        sidecar_sha = hashlib.sha256(sidecar_bytes).hexdigest()
        qa_status = str(qa_report.get("status") or "warn")
        job_status = "needs_review" if qa_status == "fail" else "succeeded"
        asset_id = "lipsync_" + uuid4().hex
        asset_metadata = {
            "job_id": job_id,
            "video_path": _relative_to_root(root, video_path),
            "video_sha256": video_sha,
            "video_size_bytes": len(result.video),
            "duration_sec": result.duration_sec,
            "input_video_path": data.get("video_path"),
            "input_audio_path": data.get("audio_path"),
            "backend": data.get("backend") or "wav2lip",
            "qa": {
                "status": qa_status,
                "passed": qa_report.get("passed"),
                "verified": qa_report.get("verified"),
                "needs_human_review": qa_report.get("needs_human_review"),
                "placeholder": qa_report.get("placeholder"),
                "method": qa_report.get("method"),
            },
            "license_notes": sidecar_doc["license_notes"],
            "reported_license_status": reported_license_status,
            "stems": [
                {
                    "name": "lipsync",
                    "kind": "video",
                    "status": "ready",
                    "path": str(video_path),
                    "sha256": video_sha,
                    "size_bytes": len(result.video),
                    "duration_sec": result.duration_sec,
                }
            ],
            "metadata": video_metadata,
        }
        finish = now_iso()
        with app.state.db.write() as db:
            db.execute(
                "INSERT INTO audio_asset(id,type,version,path,voice_id,license_status,status,"
                "series_id,episode_id,shot_id,provider,model,model_snapshot,source_request_id,"
                "prompt,lyrics,language,duration_sec,lufs,true_peak_db,sha256,metadata_json,"
                "created_by,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,'ready',?,?,NULL,?,?,?,?,NULL,NULL,NULL,?,NULL,NULL,?,?,?,?,?)",
                (
                    asset_id,
                    "lipsync",
                    1,
                    str(sidecar_path),
                    None,
                    license_status,
                    series_id,
                    episode_id,
                    result.provider,
                    result.model,
                    result.model_snapshot,
                    result.request_id,
                    result.duration_sec,
                    sidecar_sha,
                    dumps(asset_metadata),
                    data.get("created_by"),
                    finish,
                    finish,
                ),
            )
            result_doc = {
                "video_path": _relative_to_root(root, video_path),
                "abs_video_path": str(video_path),
                "video_sha256": video_sha,
                "size_bytes": len(result.video),
                "duration_sec": result.duration_sec,
                "sidecar_path": str(sidecar_path),
                "sidecar_sha256": sidecar_sha,
                "adapter_mode": video_metadata.get("adapter_mode"),
                "placeholder": bool(video_metadata.get("placeholder")),
                "command": video_metadata.get("command"),
                "run_dir": video_metadata.get("run_dir"),
                "license_status": license_status,
            }
            db.execute(
                "UPDATE lipsync_job SET status=?, provider=?, model=?, model_snapshot=?, "
                "provider_request_id=?, asset_id=?, qa_json=?, result_json=?, error=NULL, "
                "finished_at=?, updated_at=? WHERE id=?",
                (
                    job_status,
                    result.provider,
                    result.model,
                    result.model_snapshot,
                    result.request_id,
                    asset_id,
                    dumps(qa_report),
                    dumps(result_doc),
                    finish,
                    finish,
                    job_id,
                ),
            )
            events.append(
                db,
                "lipsync.done",
                job_id,
                {
                    "job_id": job_id,
                    "episode_id": episode_id,
                    "status": job_status,
                    "output_asset_id": asset_id,
                    "video_path": _relative_to_root(root, video_path),
                    "video_sha256": video_sha,
                    "duration_sec": result.duration_sec,
                    "qa_status": qa_status,
                    "license_status": license_status,
                    "backend": data.get("backend") or "wav2lip",
                    "provider": result.provider,
                    "model": result.model,
                    "placeholder": bool(video_metadata.get("placeholder")),
                },
                series_id,
            )
    except Exception as exc:
        _fail_lipsync_job(app, job_id, f"{type(exc).__name__}: {exc}"[:500])


def _file_sha256(path: Path) -> str | None:
    try:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def _parse_iso_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def recover_orphaned_lipsync_jobs(
    db,
    settings: Any,
    *,
    force: bool = False,
    job_id: str | None = None,
    now: datetime | None = None,
) -> int:
    """Fail lip-sync jobs that cannot finish (restart orphan or timeout).

    ``force=True`` (used at app startup) fails every ``queued``/``started`` row
    because in-process BackgroundTasks are gone after a restart.  ``force=False``
    (used on GET) only fails rows older than
    ``TELA_LIPSYNC_CMD_TIMEOUT + TELA_LIPSYNC_ORPHAN_GRACE_SEC``.
    """

    sql = (
        "SELECT id,status,episode_id,series_id,started_at,created_at,provider,model "
        "FROM lipsync_job WHERE status IN ('queued','started')"
    )
    params: tuple[Any, ...] = ()
    if job_id is not None:
        sql += " AND id=?"
        params = (job_id,)
    try:
        rows = db.execute(sql, params).fetchall()
    except Exception as exc:  # missing table on apps that never used audio API
        if "no such table" in str(exc).lower():
            return 0
        raise
    timeout = adapter_float(
        settings, "TELA_LIPSYNC_CMD_TIMEOUT", 600.0, minimum=5.0, maximum=7200.0
    )
    grace = adapter_float(
        settings, "TELA_LIPSYNC_ORPHAN_GRACE_SEC", 120.0, minimum=0.0, maximum=3600.0
    )
    threshold = timeout + grace
    current = now or datetime.now(UTC)
    recovered = 0
    for row in rows:
        if not force:
            raw_ts = (
                row["started_at"]
                if row["status"] == "started" and row["started_at"]
                else row["created_at"]
            )
            parsed = _parse_iso_timestamp(raw_ts)
            if parsed is not None:
                age = (current - parsed).total_seconds()
                if age < threshold:
                    continue
        now_text = now_iso()
        error = (
            "orphaned: lip sync job interrupted by restart or exceeded "
            f"timeout ({threshold:g}s)"
        )
        db.execute(
            "UPDATE lipsync_job SET status='failed', error=?, finished_at=?, "
            "updated_at=? WHERE id=?",
            (error, now_text, now_text, row["id"]),
        )
        events.append(
            db,
            "lipsync.failed",
            row["id"],
            {
                "job_id": row["id"],
                "episode_id": row["episode_id"],
                "error": error,
                "reason": "orphaned",
                "provider": row["provider"],
                "model": row["model"],
            },
            row["series_id"],
        )
        recovered += 1
    return recovered


def _require_adapter(request: Request):
    adapters = getattr(request.app.state, "audio_adapters", None)
    adapter = getattr(adapters, "lipsync", None) if adapters is not None else None
    if adapter is None:
        raise Error("lipsync_planned", 501, **lipsync_error_details())
    if isinstance(adapter, CommandLipSyncProvider) and adapter.config.command_raw is None:
        raise Error(
            "adapter_not_configured",
            503,
            detail="lip sync command not configured (set TELA_LIPSYNC_CMD)",
        )
    return adapter


@router.post("/audio/lipsync")
def create_lipsync_job(
    request: Request,
    user: Producer,
    background_tasks: BackgroundTasks,
    body: LipSyncCreateRequest | None = None,
    key: OptionalKey = None,
):
    body = body or LipSyncCreateRequest()
    adapter = _require_adapter(request)
    root = _data_root(request)
    dubbing_job_id = body.dubbing_job_id or body.job_id
    audio_asset_id = body.asset_id or body.audio_asset_id
    payload = body.model_dump(mode="json")
    content = ["POST", "/api/v1/audio/lipsync", payload]

    def action(db):
        series_id = None
        episode_id = body.episode_id
        if episode_id:
            episode = get_episode(db, episode_id, user)
            series_id = episode["series_id"]
        resolved_audio: Path | None = None
        if body.audio_path:
            resolved_audio = _resolve_input_file(
                root, body.audio_path, field="audio_path", user=user
            )
        elif audio_asset_id:
            resolved_audio, asset_row = _audio_from_asset(db, root, audio_asset_id, user)
            series_id = series_id or asset_row.get("series_id")
            episode_id = episode_id or asset_row.get("episode_id")
            if episode_id and not body.episode_id:
                get_episode(db, episode_id, user)
        elif dubbing_job_id:
            resolved_audio, dub_row = _audio_from_dubbing_job(db, root, dubbing_job_id, user)
            series_id = series_id or dub_row.get("series_id")
            episode_id = episode_id or dub_row.get("episode_id")
        if body.video_path:
            resolved_video = _resolve_input_file(
                root, body.video_path, field="video_path", user=user
            )
        else:
            raise Error(
                "video_path_required",
                422,
                fields=["video_path"],
                detail="lip sync requires video_path under data_root",
            )
        if resolved_audio is None:
            resolved_audio = resolved_video
        if series_id is None:
            series_id = _series_from_projects_path(
                root, resolved_video
            ) or _series_from_projects_path(root, resolved_audio)
        if series_id:
            check_series(user, series_id)
        job_id = "ls_" + uuid4().hex
        now = now_iso()
        request_payload = {
            **payload,
            "dubbing_job_id": dubbing_job_id,
            "audio_asset_id": audio_asset_id,
            "resolved": {
                "video_path": _relative_to_root(root, resolved_video),
                "audio_path": _relative_to_root(root, resolved_audio),
                "audio_source": "video_track" if not body.audio_path and not audio_asset_id and not dubbing_job_id else "explicit",
            },
        }
        db.execute(
            "INSERT INTO lipsync_job(id,status,episode_id,series_id,dubbing_job_id,"
            "video_path,audio_path,backend,provider,model,model_snapshot,request_json,"
            "created_by,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                job_id,
                "queued",
                episode_id,
                series_id,
                dubbing_job_id,
                _relative_to_root(root, resolved_video),
                _relative_to_root(root, resolved_audio),
                body.backend or "wav2lip",
                getattr(adapter, "provider_id", None),
                getattr(adapter, "model", None),
                getattr(adapter, "model_snapshot", None),
                dumps(request_payload),
                getattr(user, "agent", None),
                now,
                now,
            ),
        )
        events.append(
            db,
            "lipsync.queued",
            job_id,
            {
                "job_id": job_id,
                "episode_id": episode_id,
                "video_path": _relative_to_root(root, resolved_video),
                "audio_path": _relative_to_root(root, resolved_audio),
                "dubbing_job_id": dubbing_job_id,
                "backend": body.backend or "wav2lip",
                "provider": getattr(adapter, "provider_id", None),
                "model": getattr(adapter, "model", None),
                "requested_by": getattr(user, "agent", None),
            },
            series_id,
        )
        row = db.execute("SELECT * FROM lipsync_job WHERE id=?", (job_id,)).fetchone()
        return serialize_lipsync_job(db, row), 202

    response = run_write(request, user, key, content, action)
    try:
        payload_out = json.loads(response.body)
    except (ValueError, TypeError):
        payload_out = {}
    job_status = payload_out.get("status")
    job_id = payload_out.get("id")
    if job_id and job_status == "queued" and background_tasks is not None:
        background_tasks.add_task(execute_lipsync_job, request.app, job_id)
    return response


@router.get("/audio/lipsync/jobs/{job_id}")
def get_lipsync_job(request: Request, job_id: str, user: Reader):
    with request.app.state.db.connect() as db:
        row = db.execute("SELECT * FROM lipsync_job WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise Error("not_found", 404, resource="lipsync_job", id=job_id)
        if row["series_id"]:
            check_series(user, row["series_id"])
    if row["status"] in ("queued", "started"):
        with request.app.state.db.write() as db:
            recover_orphaned_lipsync_jobs(
                db,
                getattr(request.app.state, "settings", None),
                job_id=job_id,
            )
            row = db.execute(
                "SELECT * FROM lipsync_job WHERE id=?", (job_id,)
            ).fetchone()
    with request.app.state.db.connect() as db:
        final_row = db.execute(
            "SELECT * FROM lipsync_job WHERE id=?", (job_id,)
        ).fetchone()
        if final_row is None:
            raise Error("not_found", 404, resource="lipsync_job", id=job_id)
        return serialize_lipsync_job(db, final_row)


@router.get("/audio/lipsync/status")
def lipsync_status_route(request: Request, user: Reader):
    adapters = getattr(request.app.state, "audio_adapters", None)
    adapter = getattr(adapters, "lipsync", None) if adapters is not None else None
    mode = resolve_lipsync_mode(getattr(request.app.state, "settings", None))
    return {
        "mode": mode,
        "configured": adapter is not None,
        "provider": getattr(adapter, "provider_id", None) if adapter is not None else None,
        "model": getattr(adapter, "model", None) if adapter is not None else None,
        "backend_kinds": list(SUPPORTED_BACKEND_KINDS),
        "docs": "docs/LIPSYNC_AND_MULTILINGUAL_DUBBING_REPORT.md",
    }
