"""Listen-back QA endpoint for synthesized dubbing / TTS audio."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from ..audio.qa import FfmpegAudioProbe
from ..core.auth import Principal, require
from ..core.errors import Error
from .audio_probe import find_ffprobe
from .common import check_path_series_access, ensure_ready
from .listen_qa import (
    LISTEN_QA_SCHEMA,
    ListenQaError,
    ListenQaUnavailable,
    run_listen_qa,
)

router = APIRouter(dependencies=[Depends(ensure_ready)])

Producer = Annotated[Principal, Depends(require("produce"))]


class ListenQaRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    audio_path: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1024)]
    lines: list[Any] = Field(min_length=1, max_length=500)
    language: Annotated[str, StringConstraints(strip_whitespace=True, max_length=20)] | None = None
    transcript: Any = None
    thresholds: dict[str, Any] | None = None
    expected_total_duration_sec: float | None = Field(default=None, gt=0)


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


def _resolve_probe(request: Request) -> Any:
    state = request.app.state
    for attr in ("audio_probe", "listen_qa_probe"):
        hook = getattr(state, attr, None)
        if hook is not None:
            return hook
    ffprobe = find_ffprobe()
    if ffprobe is None:
        return FfmpegAudioProbe()
    import shutil

    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    return FfmpegAudioProbe(ffmpeg=ffmpeg, ffprobe=ffprobe)


def _resolve_transcriber(request: Request):
    from ..delivery.ffmpeg_runner import FfmpegRunner
    from ..delivery.transcript import resolve_transcript_provider

    settings = getattr(request.app.state, "settings", None)
    sandbox = None
    try:
        if settings is not None:
            sandbox = FfmpegRunner(settings.data_root).sandbox
    except Exception:  # pragma: no cover - defensive
        sandbox = None
    return resolve_transcript_provider(request, sandbox=sandbox)


@router.post("/audio/listen-qa")
def listen_qa_endpoint(
    request: Request,
    user: Producer,
    body: ListenQaRequest,
):
    settings = getattr(request.app.state, "settings", None)
    data_root = Path(settings.data_root) if settings is not None else Path.home() / ".tela"
    audio_path = _resolve_audio_path(data_root, body.audio_path, user)
    transcriber = None
    if body.transcript is None:
        transcriber = _resolve_transcriber(request)
        if transcriber is None:
            raise Error(
                "transcriber_unavailable",
                422,
                detail=(
                    "inject app.state.whisper / app.state.transcriber, configure "
                    "TELA_WHISPER_CMD, or pass transcript"
                ),
            )
    try:
        report = run_listen_qa(
            str(audio_path),
            body.lines,
            transcriber=transcriber,
            transcript=body.transcript,
            probe=_resolve_probe(request),
            language=body.language,
            thresholds=body.thresholds,
            expected_total_duration_sec=body.expected_total_duration_sec,
        )
    except ListenQaUnavailable as exc:
        raise Error("transcriber_unavailable", 422, detail=str(exc)[:300]) from exc
    except ListenQaError as exc:
        raise Error("invalid_input", 422, detail=str(exc)[:300]) from exc
    except Exception as exc:
        raise Error("listen_qa_failed", 502, detail=type(exc).__name__) from exc
    return {"schema": LISTEN_QA_SCHEMA, **report}
