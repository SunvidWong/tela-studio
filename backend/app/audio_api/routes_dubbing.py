"""Dubbing job routes (plan v4.7 module 19: sentence windows, fit, consent)."""

from __future__ import annotations

import hashlib
import logging
import math
from pathlib import Path
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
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
from ..audio.subtitle_retime import (
    SubtitleRetimeError,
    render_cues_srt,
    retime_cues_to_durations,
)
from ..audio.timeline import SubtitleCue, TimelineError, sentence_windows
from ..core import events, idempotency
from ..core.auth import Principal, require
from ..core.config import adapter_flag
from ..core.errors import Error
from ..providers.base import Usage
from .adapters import FakeTTSProvider, TTSRequest
from .audio_probe import extension_for_format
from .common import (
    OptionalKey,
    atomic_write_bytes,
    check_series,
    dumps,
    ensure_ready,
    fetch_voice,
    get_episode,
    load_json,
    now_iso,
    run_write,
    safe_component,
)
from .consent import require_consent
from .errors import (
    AdapterBadOutput,
    AdapterEgressBlocked,
    AdapterError,
    AdapterInputTooLarge,
    AdapterNotConfigured,
)
from .glossary import (
    GlossaryError,
    normalize_glossary_mode,
    parse_glossary_flexible,
    resolve_series_glossary,
    validate_glossary_field,
    validate_glossary_translation,
)
from .serializers import serialize_dubbing_job
from .translation import (
    MAX_TRANSLATION_CHARS,
    MAX_TRANSLATION_LINES,
    TranslationRequest,
    count_translation_batches,
    glossary_settings,
    translation_limits,
    translator_is_local,
)
from .usage import content_hash, record_provider_call, run_provider_call

router = APIRouter(dependencies=[Depends(ensure_ready)])
logger = logging.getLogger("tela.audio.dubbing")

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
    source_language: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=2,
            max_length=20,
            pattern=r"^[A-Za-z][A-Za-z0-9_-]*$",
        ),
    ] | None = None
    translate: bool = False
    voice_map: dict[
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)],
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)],
    ]
    lines: list[DubbingLine] = Field(default_factory=list, max_length=200)
    lip_sync: bool = False
    glossary: Any = None
    glossary_mode: Annotated[str, StringConstraints(strip_whitespace=True, max_length=20)] | None = None
    backcheck: bool = False
    retime_subtitles: bool = True
    subtitle_segments: list[dict[str, Any]] | None = Field(default=None, max_length=500)

    @field_validator("voice_map")
    @classmethod
    def _voice_map(cls, value):
        if not value:
            raise ValueError("voice_map must not be empty")
        if len(value) > 50:
            raise ValueError("voice_map supports at most 50 speakers")
        return value

    @field_validator("glossary")
    @classmethod
    def _glossary(cls, value):
        return validate_glossary_field(value)

    @field_validator("glossary_mode")
    @classmethod
    def _glossary_mode(cls, value):
        if value is None:
            return None
        try:
            return normalize_glossary_mode(value)
        except GlossaryError as exc:
            raise ValueError(str(exc)) from exc


class DubbingJobRequest(DubbingBaseRequest):
    episode_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class DubbingEpisodeRequest(DubbingBaseRequest):
    pass


class CancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int | None = Field(default=None, ge=1)
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None


class DubbingLineRerunRequest(BaseModel):
    """Re-synthesize one dubbing line (optionally re-translate / new voice / seed)."""

    model_config = ConfigDict(extra="forbid")
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)] | None = None
    source_text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)] | None = None
    translate: bool | None = None
    voice_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)] | None = None
    seed: int | None = Field(default=None, ge=0, lt=2**63)
    retime_subtitles: bool = True
    expected_version: int | None = Field(default=None, ge=1)


class TranslateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    texts: list[
        Annotated[
            str,
            StringConstraints(
                strip_whitespace=True,
                min_length=1,
                max_length=MAX_TRANSLATION_CHARS,
            ),
        ]
    ] = Field(min_length=1, max_length=MAX_TRANSLATION_LINES)
    target_language: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=2,
            max_length=20,
            pattern=r"^[A-Za-z][A-Za-z0-9_-]*$",
        ),
    ]
    source_language: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=2,
            max_length=20,
            pattern=r"^[A-Za-z][A-Za-z0-9_-]*$",
        ),
    ] | None = None
    context: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=2000)
    ] | None = None
    series_id: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
    ] | None = None
    glossary: Any = None
    glossary_mode: Annotated[str, StringConstraints(strip_whitespace=True, max_length=20)] | None = None
    backcheck: bool = False

    @field_validator("glossary")
    @classmethod
    def _glossary(cls, value):
        return validate_glossary_field(value)

    @field_validator("glossary_mode")
    @classmethod
    def _glossary_mode(cls, value):
        if value is None:
            return None
        try:
            return normalize_glossary_mode(value)
        except GlossaryError as exc:
            raise ValueError(str(exc)) from exc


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


def _usage_doc(usage: Usage) -> dict[str, int]:
    return {
        "input_tokens": int(usage.input_tokens),
        "output_tokens": int(usage.output_tokens),
        "seconds": int(usage.seconds),
        "calls": int(usage.calls),
    }


def _translation_requires_local(request: Request) -> bool:
    """Global env or persisted ``dialogue.translate`` route local_only policy."""

    settings = getattr(request.app.state, "settings", None)
    try:
        if adapter_flag(settings, "TELA_TRANSLATION_LOCAL_ONLY", False):
            return True
    except Exception:
        pass
    generation = getattr(request.app.state, "generation", None)
    providers = getattr(generation, "providers", None)
    if providers is None:
        return False
    try:
        route = providers.get_route("dialogue.translate")
    except Exception:
        return False
    return bool(route.get("local_only")) if isinstance(route, dict) else False


def _tts_is_placeholder(tts: Any) -> bool:
    if isinstance(tts, FakeTTSProvider):
        return True
    provider_id = str(getattr(tts, "provider_id", "") or "").lower()
    return provider_id.startswith(("fake", "mock", "placeholder"))


def _translate_texts(
    request: Request,
    adapters: Any,
    *,
    episode_id: str | None,
    series_id: str | None,
    texts: list[str],
    source_language: str | None,
    target_language: str,
    context: str | None = None,
    require_local: bool | None = None,
    db: Any = None,
    glossary: Any = None,
    glossary_mode: str | None = None,
    backcheck: bool = False,
):
    translator = getattr(adapters, "translator", None)
    if translator is None:
        raise AdapterNotConfigured(
            detail=(
                "translation adapter not configured (set "
                "TELA_TRANSLATION_ADAPTER_MODE=ollama|openai-compatible or inject "
                "AudioAdapters.translator)"
            ),
        )
    settings = getattr(request.app.state, "settings", None)
    limits = translation_limits(settings)
    total_chars = sum(len(text) for text in texts)
    if total_chars > limits["max_chars"]:
        raise AdapterInputTooLarge(
            detail=(
                f"translation input too large: {total_chars} chars "
                f"> {limits['max_chars']}"
            ),
        )
    estimated_batches = count_translation_batches(
        texts,
        batch_max_lines=limits["batch_max_lines"],
        batch_max_chars=limits["batch_max_chars"],
    )
    if estimated_batches > limits["max_batches"]:
        raise AdapterInputTooLarge(
            detail=(
                f"translation input needs {estimated_batches} batches "
                f"> {limits['max_batches']}"
            ),
        )
    if require_local is None:
        require_local = _translation_requires_local(request)
    if require_local and not translator_is_local(translator):
        raise AdapterEgressBlocked(
            detail="translation provider is remote but local-only policy is active"
        )
    glossary_defaults = glossary_settings(settings)
    try:
        mode = normalize_glossary_mode(
            glossary_mode, default=glossary_defaults["mode"]
        )
        if db is not None:
            entries = resolve_series_glossary(db, series_id, glossary)
        else:
            entries = parse_glossary_flexible(glossary)
    except GlossaryError as exc:
        raise Error("invalid_input", 422, fields=["glossary"], detail=str(exc)) from exc
    use_backcheck = bool(backcheck or glossary_defaults["backcheck"])
    provider = getattr(translator, "provider_id", "translator")
    model = getattr(translator, "model", "translator")
    payload = TranslationRequest(
        tuple(texts),
        target_language=target_language,
        source_language=source_language,
        context=context,
        glossary=entries,
        glossary_mode=mode,
        backcheck=use_backcheck,
    )
    hash_value = content_hash(
        {
            "texts": list(texts),
            "target_language": target_language,
            "source_language": source_language,
            "context": context,
            "glossary": [entry.to_dict() for entry in entries],
            "glossary_mode": mode,
            "backcheck": use_backcheck,
        }
    )
    chars = sum(len(text) for text in texts)
    estimate = Usage(
        input_tokens=max(1, chars // 4),
        output_tokens=max(1, chars // 4),
        calls=1,
    )
    result = run_provider_call(
        adapters,
        task="dialogue.translate",
        episode_id=episode_id,
        series_id=series_id,
        provider=provider,
        model=model,
        estimate_usage=estimate,
        data_types=("text",),
        content_hash_value=hash_value,
        call=lambda: translator.translate(payload),
    )
    translations = getattr(result, "translations", None)
    if translations is None or len(translations) != len(texts):
        raise AdapterBadOutput(detail="translation result line count mismatch")
    meta = dict(getattr(result, "metadata", {}) or {})
    glossary_meta = meta.get("glossary")
    if glossary_meta is None and entries:
        validation = validate_glossary_translation(
            texts, [str(item) for item in translations], entries, mode=mode
        )
        glossary_meta = validation.to_dict()
        if mode == "enforce" and validation.violations:
            raise AdapterBadOutput(
                detail="glossary terms missing after translation"
            )
    backcheck_meta = meta.get("backcheck")
    if backcheck_meta is None:
        backcheck_meta = {
            "enabled": use_backcheck,
            "skipped": True,
            "reason": "translator_does_not_report_backcheck",
            "passed": None,
        }
    doc = {
        "provider": result.provider,
        "model": result.model,
        "model_snapshot": result.model_snapshot,
        "request_id": result.request_id,
        "source_language": source_language,
        "target_language": target_language,
        "usage": _usage_doc(result.usage),
        "cost_microcredits": result.cost_microcredits,
        "line_count": len(texts),
        "placeholder": bool(meta.get("placeholder")),
        "adapter_mode": meta.get("adapter_mode"),
        "batches": meta.get("batches"),
        "glossary_mode": mode,
        "glossary": glossary_meta
        or {
            "mode": mode,
            "term_count": len(entries),
            "entries": [entry.to_dict() for entry in entries],
            "matched_lines": [],
            "term_hits": 0,
            "violation_count": 0,
            "violations": [],
            "consistent": True,
        },
        "backcheck": backcheck_meta,
    }
    return result, doc, hash_value


def _resolve_dubbing_inputs(db, user: Principal, episode_id: str, body: DubbingBaseRequest) -> dict[str, Any]:
    episode = dict(get_episode(db, episode_id, user))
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
    return {
        "episode": episode,
        "series_id": series_id,
        "fps": fps,
        "frame_count": frame_count,
        "hard_limit": hard_limit,
        "beats": beats,
        "source": source,
        "windows": windows,
        "voices": voices,
        "assignments": assignments,
    }


def _ensure_translation_matches_tts(adapters: Any, translation_doc: dict[str, Any]) -> None:
    """Reject placeholder mock translations when TTS is a real adapter."""

    if not bool(translation_doc.get("placeholder")):
        return
    if _tts_is_placeholder(getattr(adapters, "tts", None)):
        return
    raise Error(
        "translation_adapter_not_configured",
        503,
        detail=(
            "mock/placeholder translator cannot be combined with a real TTS "
            "adapter; set TELA_TRANSLATION_ADAPTER_MODE=ollama|openai-compatible "
            "or inject a real translator"
        ),
    )


def _subtitle_segments(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    segments: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        text = item.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        raw_start = item.get("start_sec", item.get("start"))
        raw_end = item.get("end_sec", item.get("end"))
        try:
            start = float(raw_start)
            end = float(raw_end)
        except (TypeError, ValueError):
            continue
        if end <= start:
            continue
        segments.append({"start_sec": start, "end_sec": end, "text": text.strip()})
    return segments


def _translate_dubbing(
    request: Request,
    db,
    user: Principal,
    episode_id: str,
    body: DubbingBaseRequest,
):
    prepared = _resolve_dubbing_inputs(db, user, episode_id, body)
    adapters = request.app.state.audio_adapters
    windows = prepared["windows"]
    result, doc, hash_value = _translate_texts(
        request,
        adapters,
        episode_id=episode_id,
        series_id=prepared["series_id"],
        texts=[window.text for window in windows],
        source_language=body.source_language,
        target_language=body.target_language,
        db=db,
        glossary=body.glossary,
        glossary_mode=body.glossary_mode,
        backcheck=body.backcheck,
    )
    _ensure_translation_matches_tts(adapters, doc)
    translated_by_index = {
        window.index: str(translated)[:2000]
        for window, translated in zip(windows, result.translations, strict=False)
    }
    return result, doc, hash_value, translated_by_index


def _job_action(
    request: Request,
    db,
    user: Principal,
    episode_id: str,
    body: DubbingBaseRequest,
    *,
    translation_ctx=None,
    translation_error: str | None = None,
):
    prepared = _resolve_dubbing_inputs(db, user, episode_id, body)
    episode = prepared["episode"]
    series_id = prepared["series_id"]
    fps = prepared["fps"]
    frame_count = prepared["frame_count"]
    hard_limit = prepared["hard_limit"]
    source = prepared["source"]
    windows = prepared["windows"]
    assignments = prepared["assignments"]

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

    translate = bool(getattr(body, "translate", False))
    translated_by_index: dict[int, str] = {}
    translation_doc: dict[str, Any] | None = None
    if translate:
        if translation_error:
            return _fail_job(db, job_id, episode_id, series_id, translation_error)
        if translation_ctx is None:
            raise Error("translation_failed", 500, detail="translation result missing")
        tr_result, translation_doc, translation_hash, translated_by_index = translation_ctx
        _ensure_translation_matches_tts(adapters, translation_doc)
        record_provider_call(
            db,
            task="dialogue.translate",
            provider=tr_result.provider,
            model=tr_result.model,
            model_snapshot=tr_result.model_snapshot,
            request_id=tr_result.request_id,
            series_id=series_id,
            episode_id=episode_id,
            content_hash_value=translation_hash,
            data_types=("text",),
            usage=tr_result.usage,
            cost_microcredits=tr_result.cost_microcredits,
        )
        events.append(
            db,
            "dubbing.translated",
            job_id,
            {
                "job_id": job_id,
                "episode_id": episode_id,
                "line_count": len(windows),
                "source_language": body.source_language,
                "target_language": body.target_language,
                "provider": tr_result.provider,
                "model": tr_result.model,
                "placeholder": bool(translation_doc.get("placeholder")),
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
        source_text = window.text
        working_text = translated_by_index.get(window.index, source_text)
        estimate = Usage(seconds=max(1, math.ceil(window.duration_sec)), calls=1)
        hash_payload = {
            "job_id": job_id,
            "index": window.index,
            "text": working_text,
            "voice_id": voice_id,
            "language": body.target_language,
        }
        if translate:
            hash_payload["source_text"] = source_text
        h = content_hash(hash_payload)
        adapter_request = TTSRequest(
            text=working_text,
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
                working_text,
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
                **({"translated": True} if translate else {}),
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
        result_item = {
            "index": window.index,
            "beat_index": window.beat_index,
            "line_index": window.line_index,
            "speaker": speaker,
            "voice_id": voice_id,
            "text": working_text,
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
        if translate:
            result_item["source_text"] = source_text
            result_item["translated"] = True
        results.append(result_item)

    subtitles_doc: dict[str, Any] | None = None
    subtitle_srt_info: dict[str, Any] | None = None
    if body.retime_subtitles and results:
        try:
            cue_list = [
                SubtitleCue(
                    index=int(item["index"]),
                    start_sec=float(item["start_sec"]),
                    end_sec=float(item["end_sec"]),
                    text=str(item["text"]),
                    speaker=item.get("speaker"),
                    meta={
                        k: item[k]
                        for k in ("line_index", "beat_index", "source_text", "translated")
                        if k in item
                    },
                )
                for item in results
            ]
            tts_durations = {
                int(item["index"]): float(item["tts_duration_sec"]) for item in results
            }
            segments = _subtitle_segments(body.subtitle_segments)
            retimed = retime_cues_to_durations(
                cue_list,
                tts_durations,
                total_duration_sec=round(frame_count / fps, 6),
                segments=segments,
                min_cue_sec=0.12,
            )
        except (SubtitleRetimeError, TimelineError, ValueError, TypeError) as exc:
            raise Error("invalid_input", 422, fields=["subtitle_segments"], detail=str(exc)) from exc
        by_index = {entry.cue.index: entry for entry in retimed.entries}
        for item in results:
            entry = by_index.get(int(item["index"]))
            if entry is not None:
                item["subtitle"] = {
                    "start_sec": entry.cue.start_sec,
                    "end_sec": entry.cue.end_sec,
                    "text": entry.cue.text,
                    "aligned": entry.aligned,
                }
        srt_bytes = render_cues_srt(retimed.cues).encode("utf8")
        srt_path = audio_dir / f"{safe_component(job_id, 'job_id')}.srt"
        atomic_write_bytes(root, srt_path, srt_bytes)
        srt_sha = hashlib.sha256(srt_bytes).hexdigest()
        subtitle_srt_info = {
            "name": "subtitles",
            "kind": "subtitle",
            "status": "ready",
            "path": str(srt_path),
            "sha256": srt_sha,
            "size_bytes": len(srt_bytes),
            "cue_count": len(retimed.cues),
        }
        subtitles_doc = {
            "schema": "tela.audio.subtitles.retime.v1",
            **retimed.to_dict(),
            "srt_path": str(srt_path),
            "srt_sha256": srt_sha,
            "srt_size_bytes": len(srt_bytes),
            "whisper_used": bool(segments),
        }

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
    if translation_doc is not None:
        metrics["translated"] = True
        metrics["translation_line_count"] = len(results)
        metrics["translation"] = translation_doc
    if subtitles_doc is not None:
        metrics["subtitles"] = subtitles_doc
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
    if translation_doc is not None:
        output_meta["translated"] = True
        output_meta["translation"] = translation_doc
    if subtitles_doc is not None:
        output_meta["subtitles"] = subtitles_doc
        if subtitle_srt_info is not None:
            output_meta["artifacts"] = {"subtitles": subtitle_srt_info}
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
    if translation_doc is not None:
        metadata["translated"] = True
        metadata["translation"] = translation_doc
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
            **(
                {
                    "subtitles_retimed": True,
                    "subtitle_cue_count": len(subtitles_doc.get("cues") or []),
                }
                if subtitles_doc is not None
                else {}
            ),
            **({"translated": True} if translate else {}),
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
    translation_ctx = None
    translation_error: str | None = None
    if bool(getattr(body, "translate", False)):
        # Replays must not pay for a second translation call.
        with request.app.state.db.connect() as read_db:
            replay = idempotency.lookup(read_db, user.id, key, content)
        if replay is not None:
            replay_payload, replay_status = replay
            return JSONResponse(replay_payload, status_code=replay_status)
        # Translation runs outside the write transaction (no long DB lock while
        # an LLM call is in flight); the job write transaction only persists the
        # already-translated result.
        with request.app.state.db.connect() as read_db:
            try:
                translation_ctx = _translate_dubbing(
                    request, read_db, user, episode_id, body
                )
            except Error:
                raise
            except AdapterError as exc:
                if exc.fatal:
                    raise Error(
                        exc.code,
                        exc.status,
                        detail=exc.detail[:300],
                    ) from exc
                translation_error = (
                    f"translation_failed: {exc.code}: {exc.detail}"[:500]
                )
            except Exception as exc:
                logger.exception("dubbing translation failed")
                translation_error = f"translation_failed: {type(exc).__name__}"
    return run_write(
        request,
        user,
        key,
        content,
        lambda db: _job_action(
            request,
            db,
            user,
            episode_id,
            body,
            translation_ctx=translation_ctx,
            translation_error=translation_error,
        ),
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


def _rerun_job_context(
    db,
    user: Principal,
    job_id: str,
    line_index: int,
    body: DubbingLineRerunRequest,
) -> dict[str, Any]:
    row = db.execute("SELECT * FROM dubbing_job WHERE id=?", (job_id,)).fetchone()
    if row is None:
        raise Error("not_found", 404, resource="dubbing_job", id=job_id)
    check_series(user, row["series_id"])
    current_status = row["status"]
    if current_status not in ("succeeded", "needs_human"):
        raise Error(
            "invalid_state",
            409,
            current_status=current_status,
            id=job_id,
            hint="only succeeded/needs_human dubbing jobs can rerun a line",
        )
    current_version = int(row["version"] or 1)
    if body.expected_version is not None and body.expected_version != current_version:
        raise Error("stale_version", 409, current_version=current_version)
    raw_results = load_json(row["results_json"], [])
    results = [dict(item) for item in raw_results] if isinstance(raw_results, list) else []
    position = None
    for index, item in enumerate(results):
        try:
            item_index = int(item.get("index"))
        except (TypeError, ValueError):
            continue
        if item_index == line_index:
            position = index
            break
    if position is None:
        raise Error("line_not_found", 404, job_id=job_id, line_index=line_index)
    current = results[position]
    metrics = load_json(row["metrics_json"], {})
    if not isinstance(metrics, dict):
        metrics = {}
    voice_id = body.voice_id or current.get("voice_id")
    if not voice_id:
        raise Error("unmapped_speaker", 422, line_index=line_index)
    voice = fetch_voice(db, str(voice_id))
    require_consent(voice, "dubbing")
    return {
        "row": row,
        "status": current_status,
        "version": current_version,
        "results": results,
        "position": position,
        "current": current,
        "metrics": metrics,
        "voice_id": str(voice_id),
    }


def _rerun_translation_source(
    metrics: dict[str, Any],
    current: dict[str, Any],
    body: DubbingLineRerunRequest,
) -> tuple[str | None, str | None]:
    existing_translation = (
        metrics.get("translation")
        if isinstance(metrics.get("translation"), dict)
        else {}
    )
    source = (
        body.source_text
        or body.text
        or current.get("source_text")
        or current.get("text")
    )
    return (
        str(source) if source else None,
        existing_translation.get("source_language"),
    )


def _translate_rerun_outside_tx(
    request: Request,
    db,
    user: Principal,
    job_id: str,
    line_index: int,
    body: DubbingLineRerunRequest,
) -> dict[str, Any]:
    ctx = _rerun_job_context(db, user, job_id, line_index, body)
    row = ctx["row"]
    source, source_language = _rerun_translation_source(
        ctx["metrics"], ctx["current"], body
    )
    if not source:
        raise Error("line_text_required", 422, line_index=line_index)
    adapters = request.app.state.audio_adapters
    language = str(row["language"] or "")
    try:
        tr_result, tr_doc, tr_hash = _translate_texts(
            request,
            adapters,
            episode_id=row["episode_id"],
            series_id=row["series_id"],
            texts=[source],
            source_language=source_language,
            target_language=language,
            db=db,
        )
        _ensure_translation_matches_tts(adapters, tr_doc)
    except AdapterError as exc:
        raise Error(
            exc.code,
            exc.status,
            provider=getattr(adapters.translator, "provider_id", "translator"),
            detail=exc.detail[:300],
        ) from exc
    return {
        "job_version": ctx["version"],
        "translation_ctx": (tr_result, tr_doc, tr_hash),
        "translated_source": source,
        "working_text": str(tr_result.translations[0])[:2000],
    }


@router.post("/dubbing/jobs/{job_id}/lines/{line_index}/rerun")
def rerun_dubbing_line(
    request: Request,
    job_id: str,
    line_index: int,
    user: Producer,
    body: DubbingLineRerunRequest | None = None,
    key: OptionalKey = None,
):
    """Re-synthesize (and optionally re-translate) one line of a dubbing job.

    Updates the line audio stem, job results/stems/metrics, the sidecar asset
    and (when present) the retimed cues + SRT in place.  The job is never
    re-run wholesale; only the requested line is re-synthesized.
    """

    if line_index < 0:
        raise Error("invalid_input", 422, fields=["line_index"])
    body = body or DubbingLineRerunRequest()
    payload = body.model_dump(mode="json")
    content = [
        "POST",
        f"/api/v1/dubbing/jobs/{job_id}/lines/{line_index}/rerun",
        payload,
    ]
    translate = bool(body.translate) if body.translate is not None else False
    translation_ctx = None
    translation_error: str | None = None
    translated_source_pre: str | None = None
    working_text_pre: str | None = None
    translation_job_version: int | None = None
    if translate:
        if key:
            with request.app.state.db.connect() as read_db:
                replay = idempotency.lookup(read_db, user.id, key, content)
            if replay is not None:
                replay_payload, replay_status = replay
                return JSONResponse(replay_payload, status_code=replay_status)
        with request.app.state.db.connect() as read_db:
            try:
                prepared = _translate_rerun_outside_tx(
                    request, read_db, user, job_id, line_index, body
                )
            except Error:
                raise
            except AdapterError as exc:
                if exc.fatal:
                    raise Error(
                        exc.code,
                        exc.status,
                        detail=exc.detail[:300],
                    ) from exc
                translation_error = (
                    f"translation_failed: {exc.code}: {exc.detail}"[:500]
                )
            except Exception as exc:
                logger.exception("dubbing line rerun translation failed")
                translation_error = f"translation_failed: {type(exc).__name__}"
            else:
                translation_job_version = prepared["job_version"]
                translation_ctx = prepared["translation_ctx"]
                translated_source_pre = prepared["translated_source"]
                working_text_pre = prepared["working_text"]

    def action(db):
        ctx = _rerun_job_context(db, user, job_id, line_index, body)
        row = ctx["row"]
        current_status = ctx["status"]
        current_version = ctx["version"]
        results = ctx["results"]
        position = ctx["position"]
        current = ctx["current"]
        metrics = ctx["metrics"]
        voice_id = ctx["voice_id"]
        if (
            translation_job_version is not None
            and current_version != translation_job_version
        ):
            raise Error(
                "stale_version",
                409,
                current_version=current_version,
                reason="job changed while translation was in flight",
            )

        adapters = request.app.state.audio_adapters
        language = str(row["language"] or "")
        episode_id = row["episode_id"]
        series_id = row["series_id"]
        fps = float(metrics.get("fps") or 24.0)
        if fps <= 0:
            fps = 24.0
        frame_count = int(metrics.get("frame_count") or 294)
        if frame_count <= 0:
            frame_count = 294
        hard_limit = float(metrics.get("hard_limit_sec") or MAX_CLIP_SEC_DEFAULT)
        if hard_limit <= 0:
            hard_limit = MAX_CLIP_SEC_DEFAULT
        try:
            window_sec = float(current.get("window_sec"))
        except (TypeError, ValueError):
            window_sec = None
        if not window_sec or not math.isfinite(window_sec) or window_sec <= 0:
            try:
                window_sec = float(current["end_sec"]) - float(current["start_sec"])
            except (KeyError, TypeError, ValueError):
                window_sec = max(1.0, frame_count / fps)
        speaker = current.get("speaker")

        translated_source: str | None = None
        translation_meta: dict[str, Any] | None = None
        if translate:
            if translation_error:
                raise Error(
                    "translation_failed",
                    502,
                    detail=translation_error[:300],
                )
            if translation_ctx is None or working_text_pre is None:
                raise Error(
                    "translation_failed", 500, detail="translation result missing"
                )
            tr_result, tr_doc, tr_hash = translation_ctx
            _ensure_translation_matches_tts(adapters, tr_doc)
            record_provider_call(
                db,
                task="dialogue.translate",
                provider=tr_result.provider,
                model=tr_result.model,
                model_snapshot=tr_result.model_snapshot,
                request_id=tr_result.request_id,
                series_id=series_id,
                episode_id=episode_id,
                content_hash_value=tr_hash,
                data_types=("text",),
                usage=tr_result.usage,
                cost_microcredits=tr_result.cost_microcredits,
            )
            translated_source = translated_source_pre
            working_text = working_text_pre
            translation_meta = {
                "provider": tr_result.provider,
                "model": tr_result.model,
                "model_snapshot": tr_result.model_snapshot,
                "request_id": tr_result.request_id,
                "source_language": tr_doc.get("source_language"),
                "target_language": language,
                "placeholder": bool(tr_doc.get("placeholder")),
                "adapter_mode": tr_doc.get("adapter_mode"),
            }
            events.append(
                db,
                "dubbing.translated",
                job_id,
                {
                    "job_id": job_id,
                    "episode_id": episode_id,
                    "line_index": line_index,
                    "rerun": True,
                    "source_language": tr_doc.get("source_language"),
                    "target_language": language,
                    "provider": tr_result.provider,
                    "model": tr_result.model,
                    "placeholder": bool(tr_doc.get("placeholder")),
                },
                series_id,
            )
        elif body.text is not None:
            working_text = body.text
        else:
            working_text = str(current.get("text") or "")
        if not working_text.strip():
            raise Error("line_text_required", 422, line_index=line_index)

        tts = adapters.tts
        tts_provider = getattr(tts, "provider_id", "fake-qwen3-tts")
        tts_model = getattr(tts, "model", "qwen3-tts-fake")
        estimate = Usage(seconds=max(1, math.ceil(window_sec)), calls=1)
        hash_payload: dict[str, Any] = {
            "job_id": job_id,
            "index": line_index,
            "text": working_text,
            "voice_id": voice_id,
            "language": language,
            "rerun": True,
            "seed": body.seed,
        }
        if translate:
            hash_payload["source_text"] = translated_source
        h = content_hash(hash_payload)
        adapter_request = TTSRequest(
            text=working_text,
            voice_id=str(voice_id),
            language=language,
            index=line_index,
            speaker=speaker,
            target_duration_sec=window_sec,
            seed=body.seed,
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
                call=lambda: tts.synthesize(adapter_request),
            )
            duration = float(tts_result.duration_sec)
            if not math.isfinite(duration) or duration <= 0:
                raise ValueError("invalid TTS duration")
            fit = fit_dubbing_line(
                working_text,
                window_sec,
                duration,
                adapters.llm_shorten,
                max_stretch=0.08,
                hard_limit_sec=hard_limit,
            )
        except Error:
            raise
        except Exception as exc:
            if isinstance(exc, AdapterError):
                raise Error(
                    exc.code,
                    exc.status,
                    provider=tts_provider,
                    detail=exc.detail[:300],
                ) from exc
            raise Error(
                "rerun_failed",
                502,
                provider=tts_provider,
                detail=f"{type(exc).__name__}: {exc}"[:300],
            ) from exc

        root = request.app.state.settings.data_root
        audio_dir = (
            root
            / "projects"
            / safe_component(series_id, "series_id")
            / "episodes"
            / safe_component(episode_id, "episode_id")
            / "audio"
        )
        tts_metadata = dict(getattr(tts_result, "metadata", {}) or {})
        line_audio = (
            tts_result.audio
            if isinstance(tts_result.audio, (bytes, bytearray))
            else b""
        )
        line_is_placeholder = bool(tts_metadata.get("placeholder"))
        previous_audio = (
            current.get("audio") if isinstance(current.get("audio"), dict) else {}
        )
        if previous_audio.get("path") and (line_is_placeholder or not line_audio):
            raise Error(
                "rerun_placeholder_rejected",
                409,
                line_index=line_index,
                detail=(
                    "placeholder TTS result cannot replace an existing real "
                    "line audio stem"
                ),
            )
        new_version = current_version + 1
        job_component = safe_component(job_id, "job_id")
        line_info: dict[str, Any] | None = None
        if line_audio and not line_is_placeholder:
            line_extension = extension_for_format(
                str(tts_metadata.get("audio_format") or "bin")
            )
            line_bytes = bytes(line_audio)
            line_sha = hashlib.sha256(line_bytes).hexdigest()
            line_path = (
                audio_dir
                / f"{job_component}_line_{line_index:02d}_{line_sha[:12]}{line_extension}"
            )
            atomic_write_bytes(root, line_path, line_bytes)
            line_info = {
                "path": str(line_path),
                "sha256": line_sha,
                "size_bytes": len(line_bytes),
                "format": tts_metadata.get("audio_format"),
                "adapter_mode": tts_metadata.get("adapter_mode"),
                "source_request_id": tts_result.request_id,
            }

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

        limit = check_clip_hard_limit(fit.final_duration_sec, hard_limit)
        never_exceeds = bool(fit.never_exceeds_clip and limit.ok)
        status_value = fit.status.value
        requires_human = fit.status is FitStatus.NEEDS_HUMAN
        notes = fit.notes
        if not requires_human and not never_exceeds:
            status_value = FitStatus.NEEDS_HUMAN.value
            requires_human = True
            notes = (notes + "; safety: overflow over hard limit, human review").strip(
                "; "
            )
        now = now_iso()
        rerun_entry: dict[str, Any] = {
            "at": now,
            "by": user.agent,
            "seed": body.seed,
            "voice_id": voice_id,
            "previous_voice_id": current.get("voice_id"),
            "previous_text": current.get("text"),
            "text": working_text,
            "translated": translate,
            "provider": tts_result.provider,
            "model": tts_result.model,
            "request_id": tts_result.request_id,
            "status": status_value,
            "tts_duration_sec": fit.tts_duration_sec,
            "final_duration_sec": fit.final_duration_sec,
        }
        if translation_meta is not None:
            rerun_entry["source_text"] = translated_source
            rerun_entry["translation"] = translation_meta
        previous_reruns = (
            current.get("reruns") if isinstance(current.get("reruns"), list) else []
        )
        reruns = [*previous_reruns[-9:], rerun_entry]

        result_item: dict[str, Any] = {
            "index": current.get("index", line_index),
            "beat_index": current.get("beat_index"),
            "line_index": current.get("line_index", line_index),
            "speaker": speaker,
            "voice_id": voice_id,
            "text": working_text,
            "final_text": fit.final_text,
            "start_frame": current.get("start_frame"),
            "end_frame": current.get("end_frame"),
            "start_sec": current.get("start_sec"),
            "end_sec": current.get("end_sec"),
            "window_sec": window_sec,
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
                "seed": body.seed,
                "words": tts_metadata.get("words"),
                "cues": tts_metadata.get("cues"),
            },
            "reruns": reruns,
            "rerun_count": len(reruns),
        }
        if translate:
            result_item["source_text"] = translated_source
            result_item["translated"] = True
        else:
            if "source_text" in current:
                result_item["source_text"] = current.get("source_text")
            if "translated" in current:
                result_item["translated"] = current.get("translated")
        if not body.retime_subtitles and "subtitle" in current:
            result_item["subtitle"] = current.get("subtitle")
        results[position] = result_item

        events.append(
            db,
            "voice.synthesized",
            job_id,
            {
                "job_id": job_id,
                "line_index": line_index,
                "speaker": speaker,
                "voice_id": voice_id,
                "duration_sec": duration,
                "provider": tts_result.provider,
                "model": tts_result.model,
                "episode_id": episode_id,
                "rerun": True,
                **({"seed": body.seed} if body.seed is not None else {}),
            },
            series_id,
        )

        subtitles_doc = (
            metrics.get("subtitles")
            if isinstance(metrics.get("subtitles"), dict)
            else None
        )
        srt_path = audio_dir / f"{job_component}_v{new_version}.srt"
        if subtitles_doc is not None and body.retime_subtitles and results:
            try:
                cue_list = [
                    SubtitleCue(
                        index=int(item["index"]),
                        start_sec=float(item["start_sec"]),
                        end_sec=float(item["end_sec"]),
                        text=str(item["text"]),
                        speaker=item.get("speaker"),
                        meta={
                            k: item[k]
                            for k in (
                                "line_index",
                                "beat_index",
                                "source_text",
                                "translated",
                            )
                            if k in item
                        },
                    )
                    for item in results
                ]
                tts_durations = {
                    int(item["index"]): float(item["tts_duration_sec"])
                    for item in results
                }
                retimed = retime_cues_to_durations(
                    cue_list,
                    tts_durations,
                    total_duration_sec=round(frame_count / fps, 6),
                    segments=None,
                    min_cue_sec=0.12,
                )
            except (
                SubtitleRetimeError,
                TimelineError,
                ValueError,
                TypeError,
            ) as exc:
                raise Error("invalid_input", 422, fields=["line_index"], detail=str(exc)) from exc
            by_index = {entry.cue.index: entry for entry in retimed.entries}
            for item in results:
                entry = by_index.get(int(item["index"]))
                if entry is not None:
                    item["subtitle"] = {
                        "start_sec": entry.cue.start_sec,
                        "end_sec": entry.cue.end_sec,
                        "text": entry.cue.text,
                        "aligned": entry.aligned,
                    }
            srt_bytes = render_cues_srt(retimed.cues).encode("utf8")
            atomic_write_bytes(root, srt_path, srt_bytes)
            srt_sha = hashlib.sha256(srt_bytes).hexdigest()
            subtitles_doc = {
                **subtitles_doc,
                **retimed.to_dict(),
                "srt_path": str(srt_path),
                "srt_sha256": srt_sha,
                "srt_size_bytes": len(srt_bytes),
                "whisper_used": bool(subtitles_doc.get("whisper_used", False)),
            }
            metrics["subtitles"] = subtitles_doc
        elif not body.retime_subtitles and subtitles_doc is not None:
            if "subtitle" in current:
                result_item["subtitle"] = current.get("subtitle")

        stems = load_json(row["stems_json"], [])
        stems = [dict(stem) for stem in stems] if isinstance(stems, list) else []
        for stem in stems:
            if str(stem.get("kind")) != "dialogue":
                continue
            if stem.get("line_index") != result_item["index"]:
                continue
            stem.update(
                {
                    "speaker": speaker,
                    "voice_id": voice_id,
                    "status": "ready" if line_info else "planned",
                    "path": (
                        line_info["path"]
                        if line_info
                        else str(
                            audio_dir
                            / f"{safe_component(job_id, 'job_id')}_line_{line_index:02d}.wav"
                        )
                    ),
                    "duration_sec": fit.final_duration_sec,
                }
            )
            for key in ("sha256", "size_bytes", "format", "adapter_mode"):
                stem.pop(key, None)
            if line_info:
                for key in ("sha256", "size_bytes", "format", "adapter_mode"):
                    stem[key] = line_info[key]
            break

        status_counts: dict[str, int] = {}
        for item in results:
            status_value_i = str(item.get("status"))
            status_counts[status_value_i] = status_counts.get(status_value_i, 0) + 1
        needs_human_count = status_counts.get(FitStatus.NEEDS_HUMAN.value, 0)
        job_status = "needs_human" if needs_human_count else "succeeded"
        metrics.update(
            {
                "line_count": len(results),
                "status_counts": status_counts,
                "needs_human_count": needs_human_count,
                "stretch_count": status_counts.get(FitStatus.OK_STRETCH.value, 0),
                "llm_shortened_count": status_counts.get(
                    FitStatus.OK_LLM_SHORTENED.value, 0
                ),
                "total_tts_duration_sec": round(
                    sum(float(item["tts_duration_sec"]) for item in results), 6
                ),
                "total_final_duration_sec": round(
                    sum(float(item["final_duration_sec"]) for item in results), 6
                ),
                "all_within_clip": all(
                    bool(item.get("never_exceeds_clip")) for item in results
                ),
                "max_overflow_sec": max(
                    [float(item.get("overflow_sec") or 0.0) for item in results]
                    + [0.0]
                ),
            }
        )
        line_reruns = metrics.get("line_reruns")
        line_reruns = list(line_reruns) if isinstance(line_reruns, list) else []
        line_reruns = [
            *line_reruns[-19:],
            {"line_index": line_index, **rerun_entry},
        ]
        metrics["line_reruns"] = line_reruns

        output_row = (
            db.execute(
                "SELECT * FROM audio_asset WHERE id=?", (row["output_id"],)
            ).fetchone()
            if row["output_id"]
            else None
        )
        previous_sidecar_path = (
            Path(output_row["path"])
            if output_row is not None and output_row["path"]
            else audio_dir / f"{job_component}.json"
        )
        sidecar_path = audio_dir / f"{job_component}_v{new_version}.json"
        output_meta: dict[str, Any] = {}
        try:
            loaded = load_json(previous_sidecar_path.read_text(encoding="utf8"), {})
            if isinstance(loaded, dict):
                output_meta = loaded
        except OSError:
            output_meta = {}
        voice_ids = sorted(
            {
                str(item.get("voice_id"))
                for item in results
                if item.get("voice_id")
            }
        )
        provider = results[0]["tts"]["provider"] if results else tts_provider
        model = results[0]["tts"]["model"] if results else tts_model
        snapshot = results[0]["tts"]["model_snapshot"] if results else None
        request_id = results[0]["tts"]["request_id"] if results else None
        placeholder = not any(
            isinstance(item.get("audio"), dict) and item["audio"].get("path")
            for item in results
        )
        adapter_mode = (
            results[0]["tts"]["adapter_mode"]
            if results and results[0]["tts"].get("adapter_mode")
            else None
        )
        output_meta.update(
            {
                "schema": output_meta.get("schema", "tela.audio.dubbing.v1"),
                "job_id": job_id,
                "episode_id": episode_id,
                "series_id": series_id,
                "script_version": row["script_version"],
                "target_language": language,
                "lip_sync": bool(row["lip_sync"]),
                "voice_map": load_json(row["voice_map_json"], {}),
                "status": job_status,
                "lines": results,
                "stems": stems,
                "metrics": metrics,
                "hard_limit_sec": hard_limit,
                "fps": fps,
                "frame_count": frame_count,
                "placeholder": placeholder,
                "adapter_mode": adapter_mode,
                "last_line_rerun": {
                    "line_index": line_index,
                    "at": now,
                    "by": user.agent,
                    "seed": body.seed,
                    "voice_id": voice_id,
                },
            }
        )
        if subtitles_doc is not None:
            output_meta["subtitles"] = subtitles_doc
            artifacts = output_meta.get("artifacts")
            artifacts = dict(artifacts) if isinstance(artifacts, dict) else {}
            if isinstance(artifacts.get("subtitles"), dict):
                artifacts["subtitles"] = {
                    **artifacts["subtitles"],
                    "path": str(srt_path),
                    "sha256": subtitles_doc.get("srt_sha256"),
                    "size_bytes": subtitles_doc.get("srt_size_bytes"),
                    "cue_count": subtitles_doc.get("cue_count"),
                }
                output_meta["artifacts"] = artifacts
        sidecar_bytes = dumps(output_meta).encode("utf8")
        atomic_write_bytes(root, sidecar_path, sidecar_bytes)
        sidecar_sha = hashlib.sha256(sidecar_bytes).hexdigest()
        if output_row is not None:
            asset_meta = load_json(output_row["metadata_json"], {})
            if not isinstance(asset_meta, dict):
                asset_meta = {}
            asset_meta.update(
                {
                    "job_id": job_id,
                    "voice_map": output_meta.get("voice_map", {}),
                    "voice_ids": voice_ids,
                    "stems": stems,
                    "lip_sync": bool(row["lip_sync"]),
                    "script_version": row["script_version"],
                    "metrics": metrics,
                    "line_count": len(results),
                    "placeholder": placeholder,
                    "adapter_mode": adapter_mode,
                }
            )
            if output_meta.get("translated"):
                asset_meta["translated"] = True
            if isinstance(output_meta.get("translation"), dict):
                asset_meta["translation"] = output_meta["translation"]
            if subtitles_doc is not None:
                asset_meta["subtitles"] = subtitles_doc
            single_voice = voice_ids[0] if len(voice_ids) == 1 else None
            db.execute(
                "UPDATE audio_asset SET path=?, voice_id=?, provider=?, model=?, model_snapshot=?, "
                "source_request_id=?, duration_sec=?, sha256=?, metadata_json=?, updated_at=? "
                "WHERE id=?",
                (
                    str(sidecar_path),
                    single_voice,
                    provider,
                    model,
                    snapshot,
                    request_id,
                    metrics.get("total_final_duration_sec"),
                    sidecar_sha,
                    dumps(asset_meta),
                    now,
                    output_row["id"],
                ),
            )
        db.execute(
            "UPDATE dubbing_job SET status=?, results_json=?, stems_json=?, metrics_json=?, "
            "provider=?, model=?, provider_request_id=?, version=?, finished_at=?, updated_at=? "
            "WHERE id=?",
            (
                job_status,
                dumps(results),
                dumps(stems),
                dumps(metrics),
                provider,
                model,
                request_id,
                new_version,
                now,
                now,
                job_id,
            ),
        )
        events.append(
            db,
            "dubbing.line_reran",
            job_id,
            {
                "job_id": job_id,
                "episode_id": episode_id,
                "line_index": line_index,
                "voice_id": voice_id,
                "speaker": speaker,
                "previous_status": current_status,
                "job_status": job_status,
                "line_status": status_value,
                "requires_human": requires_human,
                "seed": body.seed,
                "provider": tts_result.provider,
                "model": tts_result.model,
                "request_id": tts_result.request_id,
                "translated": translate,
                "text": working_text,
                "previous_text": current.get("text"),
                "version": new_version,
                "rerun_count": len(reruns),
                "output_asset_id": row["output_id"],
                "by": user.agent,
                "agent": user.agent,
            },
            series_id,
        )
        updated = db.execute(
            "SELECT * FROM dubbing_job WHERE id=?", (job_id,)
        ).fetchone()
        return (
            {
                "job": serialize_dubbing_job(db, updated),
                "line_index": line_index,
                "result": result_item,
                "rerun": rerun_entry,
                "rerun_count": len(reruns),
                "event": "dubbing.line_reran",
            },
            200,
        )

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


@router.post("/audio/translate")
def translate_dialogue(
    request: Request,
    user: Producer,
    body: TranslateRequest,
):
    """Translate dialogue / subtitle lines (provider or mock translator)."""

    adapters = request.app.state.audio_adapters
    with request.app.state.db.connect() as db:
        if body.series_id:
            row = db.execute(
                "SELECT id FROM series WHERE id=?", (body.series_id,)
            ).fetchone()
            if row is None:
                raise Error("not_found", 404, resource="series", id=body.series_id)
            user.check(body.series_id)
        try:
            result, doc, hash_value = _translate_texts(
                request,
                adapters,
                episode_id=None,
                series_id=body.series_id,
                texts=list(body.texts),
                source_language=body.source_language,
                target_language=body.target_language,
                context=body.context,
                db=db,
                glossary=body.glossary,
                glossary_mode=body.glossary_mode,
                backcheck=body.backcheck,
            )
        except AdapterError as exc:
            raise Error(exc.code, exc.status, detail=exc.detail[:300]) from exc
        except Exception as exc:
            logger.exception("translation request failed")
            raise Error("translation_failed", 502, detail=type(exc).__name__) from exc
    with request.app.state.db.write() as db:
        record_provider_call(
            db,
            task="dialogue.translate",
            provider=result.provider,
            model=result.model,
            model_snapshot=result.model_snapshot,
            request_id=result.request_id,
            series_id=body.series_id,
            episode_id=None,
            content_hash_value=hash_value,
            data_types=("text",),
            usage=result.usage,
            cost_microcredits=result.cost_microcredits,
        )
    return {
        "schema": "tela.audio.translation.v1",
        "series_id": body.series_id,
        "source_language": body.source_language,
        "target_language": body.target_language,
        "count": len(result.translations),
        "translations": [
            {"index": index, "source_text": source, "text": text}
            for index, (source, text) in enumerate(
                zip(body.texts, result.translations, strict=True)
            )
        ],
        "provider": result.provider,
        "model": result.model,
        "model_snapshot": result.model_snapshot,
        "request_id": result.request_id,
        "usage": doc["usage"],
        "cost_microcredits": doc["cost_microcredits"],
        "placeholder": doc["placeholder"],
        "adapter_mode": doc["adapter_mode"],
        "batches": doc.get("batches"),
        "glossary_mode": doc.get("glossary_mode"),
        "glossary": doc.get("glossary"),
        "backcheck": doc.get("backcheck"),
    }
