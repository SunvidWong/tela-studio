"""Retime subtitle cues to TTS audio durations (with optional Whisper timing)."""

from __future__ import annotations

from pathlib import Path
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

from ..audio.subtitle_retime import (
    SubtitleRetimeError,
    retime_cues_to_durations,
)
from ..audio.timeline import SubtitleCue, TimelineError
from ..core.auth import Principal, require
from ..core.errors import Error
from .audio_probe import ffprobe_duration
from .common import check_path_series_access, ensure_ready

router = APIRouter(dependencies=[Depends(ensure_ready)])

Producer = Annotated[Principal, Depends(require("produce"))]

RETIME_SCHEMA = "tela.audio.subtitles.retime.v1"


class CueInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    index: int | None = Field(default=None, ge=0)
    start_sec: float = Field(ge=0)
    end_sec: float = Field(gt=0)
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    speaker: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] | None = None
    segment_id: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] | None = None


class DurationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    index: int | None = Field(default=None, ge=0)
    line_index: int | None = Field(default=None, ge=0)
    duration_sec: float | None = Field(default=None, gt=0)
    audio_path: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1024)] | None = None


class SegmentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start_sec: float | None = Field(default=None, ge=0)
    end_sec: float | None = Field(default=None, gt=0)
    start: float | None = Field(default=None, ge=0)
    end: float | None = Field(default=None, gt=0)
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]

    @model_validator(mode="after")
    def _window(self):
        start = self.start_sec if self.start_sec is not None else self.start
        end = self.end_sec if self.end_sec is not None else self.end
        if start is None or end is None:
            raise ValueError("segment requires start/start_sec and end/end_sec")
        if end <= start:
            raise ValueError("segment end must be greater than start")
        return self


class RetimeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cues: list[CueInput] = Field(min_length=1, max_length=500)
    durations: Any = None
    total_duration_sec: float | None = Field(default=None, gt=0)
    min_cue_sec: float = Field(default=0.12, ge=0.02, le=5.0)
    duration_padding_sec: float = Field(default=0.0, ge=0.0, le=2.0)
    transcript: list[SegmentInput] | None = None
    audio_path: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1024)] | None = None
    whisper: bool = False
    language: Annotated[str, StringConstraints(strip_whitespace=True, max_length=20)] | None = None
    match_threshold: float = Field(default=0.4, ge=0.0, le=1.0)
    whisper_lookahead: int = Field(default=6, ge=1, le=50)

    @field_validator("cues")
    @classmethod
    def _cues(cls, value):
        for position, cue in enumerate(value):
            if cue.end_sec <= cue.start_sec:
                raise ValueError(f"cue {position} end_sec must be > start_sec")
        return value


def _resolve_audio_path(data_root: Path, raw: str, user: Principal) -> Path:
    candidate = Path(raw).expanduser()
    root = data_root.expanduser().resolve()
    target = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
    if not target.is_relative_to(root):
        raise Error("invalid_path", 422, fields=["audio_path"])
    check_path_series_access(user, root, target)
    if not target.is_file():
        raise Error("not_found", 404, resource="audio", path=str(raw))
    return target


def _duration_from_item(
    item: Any,
    *,
    index: int,
    data_root: Path,
    user: Principal,
) -> float | None:
    if isinstance(item, (int, float)) and not isinstance(item, bool):
        return float(item) if item > 0 else None
    if isinstance(item, dict):
        value = item.get("duration_sec", item.get("duration"))
        if value is None and item.get("audio_path"):
            path = _resolve_audio_path(data_root, str(item["audio_path"]), user)
            value = ffprobe_duration(path) or None
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return float(value)
    if isinstance(item, DurationInput):
        if item.duration_sec is not None:
            return float(item.duration_sec)
        if item.audio_path:
            path = _resolve_audio_path(data_root, item.audio_path, user)
            value = ffprobe_duration(path)
            if value is not None and value > 0:
                return float(value)
    return None


def _resolve_durations(
    raw: Any,
    cues: list[CueInput],
    data_root: Path,
    user: Principal,
) -> dict[int, float] | list[float | None] | None:
    if raw is None:
        return None
    if isinstance(raw, dict):
        result: dict[int, float] = {}
        for key, value in raw.items():
            value_f = _duration_from_item(
                value, index=-1, data_root=data_root, user=user
            )
            if value_f is None:
                continue
            try:
                result[int(key)] = value_f
            except (TypeError, ValueError):
                continue
        return result
    if isinstance(raw, list):
        if not raw:
            return []
        if all(isinstance(item, dict) for item in raw):
            by_index: dict[int, float] = {}
            for position, item in enumerate(raw):
                raw_index = item.get("index", item.get("line_index", position))
                try:
                    index = int(raw_index)
                except (TypeError, ValueError):
                    index = position
                value = _duration_from_item(
                    item, index=index, data_root=data_root, user=user
                )
                if value is not None:
                    by_index[index] = value
            return by_index
        if len(raw) != len(cues):
            raise Error(
                "invalid_input",
                422,
                fields=["durations"],
                detail=f"expected {len(cues)} durations, got {len(raw)}",
            )
        by_index = {}
        for position, item in enumerate(raw):
            cue_index = cues[position].index if cues[position].index is not None else position
            if isinstance(item, dict):
                raw_index = item.get("index", item.get("line_index", cue_index))
                try:
                    cue_index = int(raw_index)
                except (TypeError, ValueError):
                    pass
            value = _duration_from_item(
                item, index=cue_index, data_root=data_root, user=user
            )
            if value is not None:
                by_index[cue_index] = value
        return by_index
    raise Error("invalid_input", 422, fields=["durations"])


def _transcript_from_request(
    request: Request, body: RetimeRequest, user: Principal
) -> list[dict[str, Any]]:
    if body.transcript:
        return [
            {
                "start_sec": float(item.start_sec if item.start_sec is not None else item.start),
                "end_sec": float(item.end_sec if item.end_sec is not None else item.end),
                "text": item.text,
            }
            for item in body.transcript
        ]
    if not body.whisper:
        return []
    if not body.audio_path:
        raise Error("invalid_input", 422, fields=["audio_path"], detail="whisper=true requires audio_path")
    from ..delivery.ffmpeg_runner import FfmpegRunner
    from ..delivery.transcript import normalize_segments, resolve_transcript_provider

    settings = getattr(request.app.state, "settings", None)
    data_root = Path(settings.data_root) if settings is not None else Path.home() / ".tela"
    audio_path = _resolve_audio_path(data_root, body.audio_path, user)
    sandbox = None
    try:
        if settings is not None:
            sandbox = FfmpegRunner(settings.data_root).sandbox
    except Exception:  # pragma: no cover - defensive
        sandbox = None
    provider = resolve_transcript_provider(request, sandbox=sandbox)
    if provider is None:
        raise Error(
            "transcriber_unavailable",
            422,
            detail="inject app.state.whisper / app.state.transcriber or configure TELA_WHISPER_CMD",
        )
    try:
        raw = provider.transcribe(str(audio_path), language=body.language)
    except Exception as exc:
        raise Error("transcriber_failed", 503, detail=type(exc).__name__) from exc
    segments = normalize_segments(raw)
    if not segments:
        raise Error("transcriber_empty", 422, detail="whisper returned no segments")
    return segments


@router.post("/audio/subtitles:retime")
def retime_subtitles_endpoint(
    request: Request,
    user: Producer,
    body: RetimeRequest,
):
    settings = getattr(request.app.state, "settings", None)
    data_root = Path(settings.data_root) if settings is not None else Path.home() / ".tela"
    try:
        cues = [
            SubtitleCue(
                index=cue.index if cue.index is not None else position,
                start_sec=cue.start_sec,
                end_sec=cue.end_sec,
                text=cue.text,
                segment_id=cue.segment_id,
                speaker=cue.speaker,
            )
            for position, cue in enumerate(body.cues)
        ]
    except TimelineError as exc:
        raise Error("invalid_input", 422, fields=["cues"], detail=str(exc)) from exc
    durations = _resolve_durations(body.durations, body.cues, data_root, user)
    segments = _transcript_from_request(request, body, user)
    try:
        result = retime_cues_to_durations(
            cues,
            durations,
            total_duration_sec=body.total_duration_sec,
            min_cue_sec=body.min_cue_sec,
            duration_padding_sec=body.duration_padding_sec,
            segments=segments,
            match_threshold=body.match_threshold,
            whisper_lookahead=body.whisper_lookahead,
        )
    except SubtitleRetimeError as exc:
        raise Error("invalid_input", 422, fields=["cues"], detail=str(exc)) from exc
    return {
        "schema": RETIME_SCHEMA,
        "request_id": "retime_" + uuid4().hex,
        **result.to_dict(),
        "whisper": {
            "used": bool(segments),
            "segments": len(segments),
            "matched": result.whisper_matched,
            "source": "request.transcript" if body.transcript else ("whisper" if body.whisper else "none"),
        },
    }
