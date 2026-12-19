"""Dubbing job routes (plan v4.7 module 19: sentence windows, fit, consent)."""

from __future__ import annotations

import hashlib
import math
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from ..audio.dubbing import (
    MAX_CLIP_SEC_DEFAULT,
    DubbingError,
    FitStatus,
    check_clip_hard_limit,
    fit_dubbing_line,
)
from ..audio.timeline import TimelineError, sentence_windows
from ..core import events
from ..core.auth import Principal, require
from ..core.errors import Error
from ..providers.base import Usage
from .adapters import TTSRequest
from .audio_probe import extension_for_format
from .common import (
    OptionalKey,
    atomic_write_bytes,
    check_series,
    dumps,
    ensure_ready,
    get_episode,
    load_json,
    now_iso,
    run_write,
    safe_component,
)
from .consent import require_consent
from .errors import AdapterError
from .serializers import serialize_dubbing_job
from .usage import content_hash, record_provider_call, run_provider_call

router = APIRouter(dependencies=[Depends(ensure_ready)])

Reader = Annotated[Principal, Depends(require("read"))]
Producer = Annotated[Principal, Depends(require("produce"))]

class DubbingLine(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    speaker: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)] | None = None
    start_frame: float | None = Field(default=None, ge=0)
    end_frame: float | None = Field(default=None, gt=0)
    start_sec: float | None = Field(default=None, ge=0)
    end_sec: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _window(self):
        has_frames = self.start_frame is not None and self.end_frame is not None
        has_secs = self.start_sec is not None and self.end_sec is not None
        if not has_frames and not has_secs:
            raise ValueError("line requires start_frame/end_frame or start_sec/end_sec")
        if has_frames:
            if self.end_frame <= self.start_frame:
                raise ValueError("end_frame must be greater than start_frame")
        elif self.end_sec <= self.start_sec:
            raise ValueError("end_sec must be greater than start_sec")
        return self


class DubbingBaseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    script_version: int = Field(ge=1)
    target_language: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=2,
            max_length=20,
            pattern=r"^[A-Za-z][A-Za-z0-9_-]*$",
        ),
    ]
    voice_map: dict[
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)],
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)],
    ]
    lines: list[DubbingLine] = Field(default_factory=list, max_length=200)
    lip_sync: bool = False

    @field_validator("voice_map")
    @classmethod
    def _voice_map(cls, value):
        if not value:
            raise ValueError("voice_map must not be empty")
        if len(value) > 50:
            raise ValueError("voice_map supports at most 50 speakers")
        return value


class DubbingJobRequest(DubbingBaseRequest):
    episode_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class DubbingEpisodeRequest(DubbingBaseRequest):
    pass


class CancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int | None = Field(default=None, ge=1)
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None


def _storyboard_beats(db, episode_id: str) -> list[Any]:
    rows = db.execute(
        "SELECT id, storyboard_json FROM shot WHERE episode_id=? ORDER BY id",
        (episode_id,),
    ).fetchall()
    for row in rows:
        data = load_json(row["storyboard_json"], None)
        if not data:
            continue
        beats = data.get("beats") if isinstance(data, dict) else data
        if isinstance(beats, list) and beats:
            return beats
    return []


def _fail_job(db, job_id: str, episode_id: str, series_id: str | None, error: str, line_index: int | None = None):
    finish = now_iso()
    db.execute(
        "UPDATE dubbing_job SET status='failed', error=?, finished_at=?, updated_at=? WHERE id=?",
        (error, finish, finish, job_id),
    )
    events.append(
        db,
        "dubbing.failed",
        job_id,
        {
            "job_id": job_id,
            "episode_id": episode_id,
            "line_index": line_index,
            "error": error,
        },
        series_id,
    )
    row = db.execute("SELECT * FROM dubbing_job WHERE id=?", (job_id,)).fetchone()
    return serialize_dubbing_job(db, row), 201


def _job_action(request: Request, db, user: Principal, episode_id: str, body: DubbingBaseRequest):
    episode = get_episode(db, episode_id, user)
    series_id = episode["series_id"]
    fps = float(episode["fps"] or 24)
    frame_count = int(episode["frame_count"] or 294)
    if fps <= 0:
        fps = 24.0
    if frame_count <= 0:
        frame_count = 294
    hard_limit = min(MAX_CLIP_SEC_DEFAULT, frame_count / fps)

    if body.lines:
        beats: list[Any] = []
        for line in body.lines:
            if line.start_frame is not None and line.end_frame is not None:
                start, end = float(line.start_frame), float(line.end_frame)
            else:
                start = float(line.start_sec) * fps
                end = float(line.end_sec) * fps
            beats.append(
                {
                    "start_frame": start,
                    "end_frame": end,
                    "text": line.text,
                    "speaker": line.speaker,
                }
            )
        source = "request"
    else:
        beats = _storyboard_beats(db, episode_id)
        source = "storyboard"
    if not beats:
        raise Error("no_lines", 422, episode_id=episode_id)
    try:
        windows = sentence_windows(beats, fps, max_frames=frame_count)
    except (TimelineError, DubbingError, ValueError, TypeError) as exc:
        raise Error("invalid_lines", 422, detail=str(exc)[:300]) from exc
    if not windows:
        raise Error("no_lines", 422, episode_id=episode_id)

    voices: dict[str, dict[str, Any]] = {}
    for speaker, voice_id in body.voice_map.items():
        if voice_id in voices:
            continue
        row = db.execute("SELECT * FROM voice_profile WHERE id=?", (voice_id,)).fetchone()
        if row is None:
            raise Error("unknown_voice", 422, voice_id=voice_id, speaker=speaker)
        voice = dict(row)
        require_consent(voice, "dubbing")
        voices[voice_id] = voice

    assignments: list[tuple[Any, str, str]] = []
    for window in windows:
        if not window.text or not str(window.text).strip():
            raise Error("line_text_required", 422, line_index=window.index)
        speaker = window.speaker
        if speaker is None:
            if "default" in body.voice_map:
                speaker = "default"
            elif len(body.voice_map) == 1:
                speaker = next(iter(body.voice_map))
            else:
                raise Error("unmapped_speaker", 422, line_index=window.index)
        if speaker not in body.voice_map:
            raise Error(
                "unmapped_speaker", 422, line_index=window.index, speaker=speaker
            )
        assignments.append((window, speaker, body.voice_map[speaker]))

    adapters = request.app.state.audio_adapters
    tts = adapters.tts
    tts_provider = getattr(tts, "provider_id", "fake-qwen3-tts")
    tts_model = getattr(tts, "model", "qwen3-tts-fake")
    job_id = "dub_" + uuid4().hex
    now = now_iso()
    lines_payload = [window.to_dict() for window in windows]
    db.execute(
        "INSERT INTO dubbing_job(id,episode_id,series_id,script_version,language,"
        "voice_map_json,status,output_id,lip_sync,lines_json,version,created_by,"
        "created_at,updated_at) VALUES(?,?,?,?,?,?,'queued',NULL,?,?,1,?,?,?)",
        (
            job_id,
            episode_id,
            series_id,
            body.script_version,
            body.target_language,
            dumps(body.voice_map),
            int(bool(body.lip_sync)),
            dumps(lines_payload),
            user.agent,
            now,
            now,
        ),
    )
    events.append(
        db,
        "dubbing.queued",
        job_id,
        {
            "job_id": job_id,
            "episode_id": episode_id,
            "script_version": body.script_version,
            "target_language": body.target_language,
            "line_count": len(windows),
            "lip_sync": bool(body.lip_sync),
            "sources": source,
            "requested_by": user.agent,
        },
        series_id,
    )
    db.execute(
        "UPDATE dubbing_job SET status='started', started_at=?, updated_at=? WHERE id=?",
        (now, now, job_id),
    )
    events.append(
        db,
        "dubbing.started",
        job_id,
        {
            "job_id": job_id,
            "episode_id": episode_id,
            "provider": tts_provider,
            "model": tts_model,
        },
        series_id,
    )

    root = request.app.state.settings.data_root
    audio_dir = (
        root
        / "projects"
        / safe_component(series_id, "series_id")
        / "episodes"
        / safe_component(episode_id, "episode_id")
        / "audio"
    )
    line_files: dict[int, dict[str, Any]] = {}
    results: list[dict[str, Any]] = []
    for window, speaker, voice_id in assignments:
        estimate = Usage(seconds=max(1, math.ceil(window.duration_sec)), calls=1)
        h = content_hash(
            {
                "job_id": job_id,
                "index": window.index,
                "text": window.text,
                "voice_id": voice_id,
                "language": body.target_language,
            }
        )
        adapter_request = TTSRequest(
            text=window.text,
            voice_id=voice_id,
            language=body.target_language,
            index=window.index,
            speaker=speaker,
            target_duration_sec=window.duration_sec,
        )
        try:
            tts_result = run_provider_call(
                adapters,
                task="tts.synthesize",
                episode_id=episode_id,
                series_id=series_id,
                provider=tts_provider,
                model=tts_model,
                estimate_usage=estimate,
                data_types=("audio",),
                content_hash_value=h,
                call=lambda req=adapter_request: tts.synthesize(req),
            )
            duration = float(tts_result.duration_sec)
            if not math.isfinite(duration) or duration <= 0:
                raise ValueError("invalid TTS duration")
            fit = fit_dubbing_line(
                window.text,
                window.duration_sec,
                duration,
                adapters.llm_shorten,
                max_stretch=0.08,
                hard_limit_sec=hard_limit,
            )
        except Exception as exc:
            if isinstance(exc, AdapterError) and exc.fatal:
                raise Error(
                    exc.code,
                    exc.status,
                    provider=tts_provider,
                    detail=exc.detail[:300],
                ) from exc
            error = f"{type(exc).__name__}: {exc}"[:500]
            return _fail_job(db, job_id, episode_id, series_id, error, window.index)

        tts_metadata = dict(getattr(tts_result, "metadata", {}) or {})
        line_audio = tts_result.audio if isinstance(tts_result.audio, (bytes, bytearray)) else b""
        line_is_placeholder = bool(tts_metadata.get("placeholder"))
        line_info: dict[str, Any] | None = None
        if line_audio and not line_is_placeholder:
            line_extension = extension_for_format(
                str(tts_metadata.get("audio_format") or "bin")
            )
            line_path = audio_dir / f"{job_id}_line_{window.index:02d}{line_extension}"
            atomic_write_bytes(root, line_path, bytes(line_audio))
            line_info = {
                "path": str(line_path),
                "sha256": hashlib.sha256(bytes(line_audio)).hexdigest(),
                "size_bytes": len(line_audio),
                "format": tts_metadata.get("audio_format"),
                "adapter_mode": tts_metadata.get("adapter_mode"),
                "source_request_id": tts_result.request_id,
            }
            line_files[window.index] = line_info
        record_provider_call(
            db,
            task="tts.synthesize",
            provider=tts_result.provider,
            model=tts_result.model,
            model_snapshot=tts_result.model_snapshot,
            request_id=tts_result.request_id,
            series_id=series_id,
            episode_id=episode_id,
            content_hash_value=h,
            data_types=("audio",),
            usage=tts_result.usage,
            cost_microcredits=tts_result.cost_microcredits,
        )
        events.append(
            db,
            "voice.synthesized",
            job_id,
            {
                "job_id": job_id,
                "line_index": window.index,
                "speaker": speaker,
                "voice_id": voice_id,
                "duration_sec": duration,
                "provider": tts_result.provider,
                "model": tts_result.model,
                "episode_id": episode_id,
            },
            series_id,
        )
        limit = check_clip_hard_limit(fit.final_duration_sec, hard_limit)
        never_exceeds = bool(fit.never_exceeds_clip and limit.ok)
        status_value = fit.status.value
        requires_human = fit.status is FitStatus.NEEDS_HUMAN
        notes = fit.notes
        if not requires_human and not never_exceeds:
            # Safety net: never emit a fitted line that overflows the shot.
            status_value = FitStatus.NEEDS_HUMAN.value
            requires_human = True
            notes = (notes + "; safety: overflow over hard limit, human review").strip("; ")
        results.append(
            {
                "index": window.index,
                "beat_index": window.beat_index,
                "line_index": window.line_index,
                "speaker": speaker,
                "voice_id": voice_id,
                "text": window.text,
                "final_text": fit.final_text,
                "start_frame": window.start_frame,
                "end_frame": window.end_frame,
                "start_sec": window.start_sec,
                "end_sec": window.end_sec,
                "window_sec": window.duration_sec,
                "tts_duration_sec": fit.tts_duration_sec,
                "final_duration_sec": fit.final_duration_sec,
                "status": status_value,
                "requires_human": requires_human,
                "used_stretch": fit.used_stretch,
                "used_stretch_ratio": fit.used_stretch_ratio,
                "stretch_speed_factor": fit.stretch_speed_factor,
                "used_llm": fit.used_llm,
                "requires_resynthesis": fit.requires_resynthesis,
                "never_exceeds_clip": never_exceeds,
                "hard_limit_sec": hard_limit,
                "overflow_sec": fit.overflow_sec,
                "llm_target_duration_sec": fit.llm_target_duration_sec,
                "notes": notes,
                "audio": line_info,
                "tts": {
                    "provider": tts_result.provider,
                    "model": tts_result.model,
                    "model_snapshot": tts_result.model_snapshot,
                    "request_id": tts_result.request_id,
                    "adapter_mode": tts_metadata.get("adapter_mode"),
                    "words": tts_metadata.get("words"),
                    "cues": tts_metadata.get("cues"),
                },
            }
        )

    status_counts: dict[str, int] = {}
    for item in results:
        status_counts[item["status"]] = status_counts.get(item["status"], 0) + 1
    needs_human_count = status_counts.get(FitStatus.NEEDS_HUMAN.value, 0)
    job_status = "needs_human" if needs_human_count else "succeeded"
    total_final = round(sum(item["final_duration_sec"] for item in results), 6)
    metrics = {
        "line_count": len(results),
        "status_counts": status_counts,
        "needs_human_count": needs_human_count,
        "stretch_count": status_counts.get(FitStatus.OK_STRETCH.value, 0),
        "llm_shortened_count": status_counts.get(FitStatus.OK_LLM_SHORTENED.value, 0),
        "total_tts_duration_sec": round(
            sum(item["tts_duration_sec"] for item in results), 6
        ),
        "total_final_duration_sec": total_final,
        "all_within_clip": all(item["never_exceeds_clip"] for item in results),
        "max_overflow_sec": max([item["overflow_sec"] for item in results] + [0.0]),
        "hard_limit_sec": hard_limit,
        "fps": fps,
        "frame_count": frame_count,
    }
    sidecar_path = audio_dir / f"{safe_component(job_id, 'job_id')}.json"
    stems: list[dict[str, Any]] = []
    for item in results:
        line_info = line_files.get(item["index"])
        stem = {
            "name": f"line_{item['index']:02d}",
            "kind": "dialogue",
            "line_index": item["index"],
            "speaker": item["speaker"],
            "voice_id": item["voice_id"],
            "status": "ready" if line_info else "planned",
            "path": (
                line_info["path"]
                if line_info
                else str(audio_dir / f"{job_id}_line_{item['index']:02d}.wav")
            ),
            "duration_sec": item["final_duration_sec"],
        }
        if line_info:
            stem["sha256"] = line_info["sha256"]
            stem["size_bytes"] = line_info["size_bytes"]
            stem["format"] = line_info["format"]
            stem["adapter_mode"] = line_info["adapter_mode"]
        stems.append(stem)
    stems.append(
        {
            "name": "dialogue",
            "kind": "dialogue",
            "status": "planned",
            "path": str(audio_dir / f"{job_id}_dialogue.wav"),
            "line_count": len(results),
        }
    )
    output_meta = {
        "schema": "tela.audio.dubbing.v1",
        "job_id": job_id,
        "episode_id": episode_id,
        "series_id": series_id,
        "script_version": body.script_version,
        "target_language": body.target_language,
        "lip_sync": bool(body.lip_sync),
        "voice_map": body.voice_map,
        "status": job_status,
        "lines": results,
        "stems": stems,
        "metrics": metrics,
        "hard_limit_sec": hard_limit,
        "fps": fps,
        "frame_count": frame_count,
        "audio_policy": episode["audio_policy"],
        "placeholder": not line_files,
        "adapter_mode": (
            results[0]["tts"]["adapter_mode"] if results and results[0]["tts"]["adapter_mode"] else None
        ),
        "note": (
            "fake TTS metadata sidecar; no real audio rendered"
            if not line_files
            else "real TTS audio written to line stems; sidecar metadata only for the dubbing mix"
        ),
    }
    sidecar_bytes = dumps(output_meta).encode("utf8")
    atomic_write_bytes(root, sidecar_path, sidecar_bytes)
    sha256 = hashlib.sha256(sidecar_bytes).hexdigest()
    asset_id = "dubbing_" + uuid4().hex
    voice_ids = sorted({voice_id for _, _, voice_id in assignments})
    single_voice = voice_ids[0] if len(voice_ids) == 1 else None
    provider = results[0]["tts"]["provider"] if results else tts_provider
    model = results[0]["tts"]["model"] if results else tts_model
    snapshot = results[0]["tts"]["model_snapshot"] if results else None
    request_id = results[0]["tts"]["request_id"] if results else None
    metadata = {
        "job_id": job_id,
        "voice_map": body.voice_map,
        "voice_ids": voice_ids,
        "stems": stems,
        "lip_sync": bool(body.lip_sync),
        "script_version": body.script_version,
        "metrics": metrics,
        "line_count": len(results),
        "placeholder": not line_files,
        "adapter_mode": (
            results[0]["tts"]["adapter_mode"] if results and results[0]["tts"]["adapter_mode"] else None
        ),
    }
    db.execute(
        "INSERT INTO audio_asset(id,type,version,path,voice_id,license_status,status,"
        "series_id,episode_id,shot_id,provider,model,model_snapshot,source_request_id,"
        "prompt,lyrics,language,duration_sec,lufs,true_peak_db,sha256,metadata_json,"
        "created_by,created_at,updated_at) "
        "VALUES(?,?,?,?,?,'unverified','ready',?,?,NULL,?,?,?,?,NULL,NULL,?,?,NULL,NULL,?,?,?,?,?)",
        (
            asset_id,
            "dubbing",
            1,
            str(sidecar_path),
            single_voice,
            series_id,
            episode_id,
            provider,
            model,
            snapshot,
            request_id,
            body.target_language,
            total_final,
            sha256,
            dumps(metadata),
            user.agent,
            now,
            now,
        ),
    )
    finish = now_iso()
    db.execute(
        "UPDATE dubbing_job SET status=?, results_json=?, stems_json=?, metrics_json=?, "
        "output_id=?, provider=?, model=?, provider_request_id=?, finished_at=?, "
        "updated_at=? WHERE id=?",
        (
            job_status,
            dumps(results),
            dumps(stems),
            dumps(metrics),
            asset_id,
            provider,
            model,
            request_id,
            finish,
            finish,
            job_id,
        ),
    )
    events.append(
        db,
        "dubbing.done",
        job_id,
        {
            "job_id": job_id,
            "episode_id": episode_id,
            "status": job_status,
            "output_asset_id": asset_id,
            "line_count": len(results),
            "needs_human_count": needs_human_count,
            "lip_sync": bool(body.lip_sync),
            "license_status": "unverified",
        },
        series_id,
    )
    row = db.execute("SELECT * FROM dubbing_job WHERE id=?", (job_id,)).fetchone()
    return serialize_dubbing_job(db, row), 201


def _create_job(
    request: Request,
    user: Principal,
    key: str | None,
    episode_id: str,
    body: DubbingBaseRequest,
    path: str,
):
    payload = body.model_dump(mode="json") | {"episode_id": episode_id}
    content = ["POST", path, payload]
    return run_write(
        request,
        user,
        key,
        content,
        lambda db: _job_action(request, db, user, episode_id, body),
    )


@router.post("/dubbing/jobs")
def create_dubbing_job(
    request: Request,
    user: Producer,
    body: DubbingJobRequest,
    key: OptionalKey = None,
):
    return _create_job(request, user, key, body.episode_id, body, "/api/v1/dubbing/jobs")


@router.get("/dubbing/jobs/{job_id}")
def get_dubbing_job(request: Request, job_id: str, user: Reader):
    with request.app.state.db.connect() as db:
        row = db.execute("SELECT * FROM dubbing_job WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise Error("not_found", 404, resource="dubbing_job", id=job_id)
        check_series(user, row["series_id"])
        return serialize_dubbing_job(db, row)


@router.post("/dubbing/jobs/{job_id}/cancel")
def cancel_dubbing_job(
    request: Request,
    job_id: str,
    user: Producer,
    body: CancelRequest | None = None,
    key: OptionalKey = None,
):
    payload = body.model_dump(mode="json") if body else {}
    content = ["POST", f"/api/v1/dubbing/jobs/{job_id}/cancel", payload]

    def action(db):
        row = db.execute("SELECT * FROM dubbing_job WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise Error("not_found", 404, resource="dubbing_job", id=job_id)
        check_series(user, row["series_id"])
        status = row["status"]
        if status == "cancelled":
            return serialize_dubbing_job(db, row), 200
        current_version = int(row["version"] or 1)
        if body and body.expected_version is not None and body.expected_version != current_version:
            raise Error("stale_version", 409, current_version=current_version)
        if status not in ("queued", "started", "pending"):
            raise Error("invalid_state", 409, current_status=status, id=job_id)
        now = now_iso()
        db.execute(
            "UPDATE dubbing_job SET status='cancelled', version=?, finished_at=?, updated_at=? WHERE id=?",
            (current_version + 1, now, now, job_id),
        )
        events.append(
            db,
            "dubbing.cancelled",
            job_id,
            {
                "job_id": job_id,
                "episode_id": row["episode_id"],
                "previous_status": status,
                "cancelled_by": user.agent,
                "reason": body.reason if body else None,
            },
            row["series_id"],
        )
        updated = db.execute("SELECT * FROM dubbing_job WHERE id=?", (job_id,)).fetchone()
        return serialize_dubbing_job(db, updated), 200

    return run_write(request, user, key, content, action)


@router.post("/episodes/{episode_id}/dub")
def dub_episode(
    request: Request,
    episode_id: str,
    user: Producer,
    body: DubbingEpisodeRequest,
    key: OptionalKey = None,
):
    return _create_job(
        request, user, key, episode_id, body, f"/api/v1/episodes/{episode_id}/dub"
    )


@router.post("/audio/lipsync")
def lipsync_stub(
    request: Request,
    user: Producer,
    body: dict[str, Any] | None = None,
):
    raise Error(
        "lipsync_planned",
        501,
        planned=True,
        milestone="P1",
        route="POST /api/v1/audio/lipsync",
        detail="lip sync (TBDub) is planned for P1 and is not implemented",
    )
