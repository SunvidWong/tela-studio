"""High-level media operations built on :mod:`app.delivery.ffmpeg_runner`.

Used by ``assemble`` (real concat / mix / mux + ffprobe verification) and
``deliver`` (subtitle burn-in, audio stem extraction, media verification).
Every function takes an explicit runner so tests can inject a fake one.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..audio.timeline import ensure_output_path, validate_binary, validate_path_arg
from .ffmpeg_runner import ProbeResult, RunResult
from .storage import file_info
from .templates import (
    DeliveryTemplate,
    build_template_command,
    template_video_filter,
)


def probe_media(runner, path: str | Path) -> dict[str, Any]:
    """Probe a media file; never raises (returns ``ok=False`` + reason)."""

    target = Path(path)
    exists = target.is_file()
    if not exists:
        return {
            "ok": False,
            "exists": False,
            "path": str(target),
            "error": "file_missing",
            "has_video": False,
            "has_audio": False,
            "duration_sec": None,
            "frame_count": None,
        }
    if not hasattr(runner, "probe"):
        return {
            "ok": False,
            "exists": True,
            "path": str(target),
            "error": "probe_unavailable",
            "has_video": False,
            "has_audio": False,
            "duration_sec": None,
            "frame_count": None,
        }
    result = runner.probe(str(target))
    if isinstance(result, ProbeResult):
        payload = result.to_dict()
    elif isinstance(result, dict):
        payload = dict(result)
    else:  # pragma: no cover - defensive
        payload = {"ok": False, "error": "probe_invalid_result"}
    payload.setdefault("exists", exists)
    payload.setdefault("path", str(target))
    return payload


def verify_clip(runner, path: str | Path, *, require_video: bool = True, require_audio: bool | None = None) -> dict[str, Any]:
    info = probe_media(runner, path)
    ok = bool(info.get("ok"))
    reasons: list[str] = []
    if not info.get("exists", False):
        reasons.append("file_missing")
    elif not ok:
        reasons.append("not_decodable")
    else:
        if require_video and not info.get("has_video"):
            reasons.append("no_video_stream")
        if require_audio is True and not info.get("has_audio"):
            reasons.append("no_audio_stream")
        duration = info.get("duration_sec")
        if duration is not None and float(duration) <= 0:
            reasons.append("zero_duration")
    info["decodable"] = bool(ok and not reasons)
    info["reasons"] = reasons
    return info


def verify_audio(runner, path: str | Path) -> dict[str, Any]:
    info = probe_media(runner, path)
    reasons: list[str] = []
    if not info.get("exists", False):
        reasons.append("file_missing")
    elif not info.get("ok"):
        reasons.append("not_decodable")
    elif not info.get("has_audio"):
        reasons.append("no_audio_stream")
    info["decodable"] = not reasons
    info["reasons"] = reasons
    return info


def media_summary(runner, path: str | Path, *, probe: bool = True) -> dict[str, Any]:
    """sha256 + size + ffprobe facts for one produced file."""

    info = file_info(path)
    summary: dict[str, Any] = {
        "path": str(path),
        "exists": info["exists"],
        "size_bytes": info["size_bytes"],
        "sha256": info["sha256"],
    }
    if probe and info["exists"]:
        probed = probe_media(runner, path)
        summary.update(
            {
                "decodable": bool(probed.get("ok")),
                "duration_sec": probed.get("duration_sec"),
                "frame_count": probed.get("frame_count"),
                "has_video": probed.get("has_video"),
                "has_audio": probed.get("has_audio"),
                "video": probed.get("video") or {},
                "audio": probed.get("audio") or {},
                "format_name": probed.get("format_name"),
                "probe_error": probed.get("error"),
            }
        )
    return summary


def burn_in_command(
    ffmpeg: str,
    source: str,
    ass_path: str,
    output: str,
    *,
    crf: int = 18,
    preset: str = "medium",
) -> list[str]:
    """argv that burns an ASS subtitle file into a video (``ass`` filter)."""

    from .subtitles import _ffmpeg_filter_path

    return [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-y",
        "-i",
        str(source),
        "-vf",
        f"ass='{_ffmpeg_filter_path(ass_path)}'",
        "-c:v",
        "libx264",
        "-preset",
        preset,
        "-crf",
        str(crf),
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "copy",
        "-movflags",
        "+faststart",
        str(output),
    ]


def extract_audio_command(ffmpeg: str, source: str, output: str) -> list[str]:
    """argv that extracts the mixed audio track of a video as 16-bit WAV."""

    return [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-y",
        "-i",
        str(source),
        "-vn",
        "-c:a",
        "pcm_s16le",
        str(output),
    ]


def burn_subtitles(
    runner,
    source: str | Path,
    ass_path: str | Path,
    output: str | Path,
    *,
    crf: int = 18,
) -> dict[str, Any]:
    """Burn ASS subtitles into ``source`` → ``output`` when libass is available."""

    capability = {}
    if hasattr(runner, "capabilities"):
        try:
            capability = runner.capabilities()
        except Exception:  # pragma: no cover - injected fake
            capability = {}
    supports_ass = capability.get("has_ass")
    if supports_ass is None and hasattr(runner, "supports_filter"):
        supports_ass = runner.supports_filter("ass")
    if not supports_ass:
        return {
            "ok": False,
            "executed": False,
            "reason": "subtitle_burn_in_unsupported",
            "message": (
                "ffmpeg build has no libass/`ass` filter; subtitles are delivered "
                "as SRT/ASS sidecar files and the burned-in variant is a copy of "
                "the unsubtitled cut"
            ),
            "capabilities": {
                key: capability.get(key)
                for key in ("available", "filters_known", "has_ass", "version")
            },
        }
    binary = getattr(runner, "ffmpeg_path", None) or "ffmpeg"
    command = burn_in_command(binary, str(source), str(ass_path), str(output), crf=crf)
    result = runner.run(command)
    payload = result.to_dict() if isinstance(result, RunResult) else dict(result)
    return {
        "ok": bool(payload.get("ok")),
        "executed": True,
        "reason": None if payload.get("ok") else "burn_in_failed",
        "result": payload,
        "command": command,
    }


def extract_audio(runner, source: str | Path, output: str | Path) -> dict[str, Any]:
    binary = getattr(runner, "ffmpeg_path", None) or "ffmpeg"
    command = extract_audio_command(binary, str(source), str(output))
    result = runner.run(command)
    payload = result.to_dict() if isinstance(result, RunResult) else dict(result)
    return {
        "ok": bool(payload.get("ok")),
        "executed": True,
        "result": payload,
        "command": command,
        "reason": None if payload.get("ok") else "audio_extract_failed",
    }


def transform_to_template(
    runner,
    source: str | Path,
    output: str | Path,
    template: DeliveryTemplate,
    *,
    fps: float | None = None,
    source_width: int | float | None = None,
    source_height: int | float | None = None,
    fit: str | None = None,
    allowed_roots: list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Scale/letterbox/crop a video into a delivery template format.

    Audio is stream-copied so the loudness-mastered mix stays bit-exact.
    """

    capability: dict[str, Any] = {}
    if hasattr(runner, "capabilities"):
        try:
            capability = runner.capabilities() or {}
        except Exception:  # pragma: no cover - injected fake
            capability = {}
    if capability.get("has_libx264") is False:
        return {
            "ok": False,
            "executed": False,
            "reason": "template_encoder_unavailable",
            "message": "ffmpeg build has no libx264 encoder for template conversion",
            "capabilities": {
                key: capability.get(key)
                for key in ("available", "encoders_known", "has_libx264", "version")
            },
        }
    binary = getattr(runner, "ffmpeg_path", None) or "ffmpeg"
    command = build_template_command(
        binary,
        str(source),
        str(output),
        template,
        allowed_roots=allowed_roots,
        fps=fps,
        source_width=source_width,
        source_height=source_height,
        fit=fit,
    )
    result = runner.run(command)
    payload = result.to_dict() if isinstance(result, RunResult) else dict(result)
    return {
        "ok": bool(payload.get("ok")),
        "executed": True,
        "reason": None if payload.get("ok") else "template_transform_failed",
        "result": payload,
        "command": command,
        "template": template.id,
    }


def template_burn_command(
    ffmpeg: str,
    source: str,
    ass_path: str,
    output: str,
    template: DeliveryTemplate,
    *,
    fps: float | None = None,
    source_width: int | float | None = None,
    source_height: int | float | None = None,
    fit: str | None = None,
    allowed_roots: list[str] | tuple[str, ...] | None = None,
) -> list[str]:
    """One-pass argv: scale/crop to the template, then burn ASS subtitles."""

    from .subtitles import _ffmpeg_filter_path

    binary = validate_binary(ffmpeg)
    src = validate_path_arg(source, field_name="template_burn source")
    target = ensure_output_path(output, allowed_roots)
    template_filter = template_video_filter(
        template,
        fps=fps if fps is not None else template.fps,
        source_width=source_width,
        source_height=source_height,
        fit=fit,
    )
    full_filter = f"{template_filter},ass='{_ffmpeg_filter_path(ass_path)}'"
    argv: list[str] = [
        binary,
        "-hide_banner",
        "-nostdin",
        "-y",
        "-i",
        src,
        "-vf",
        full_filter,
        "-c:v",
        template.video_codec,
        "-preset",
        template.preset,
    ]
    if template.video_bitrate:
        argv.extend(["-b:v", template.video_bitrate])
        if template.maxrate:
            argv.extend(["-maxrate", template.maxrate])
        if template.bufsize:
            argv.extend(["-bufsize", template.bufsize])
    else:
        argv.extend(["-crf", str(template.crf)])
    argv.extend(
        [
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            template.audio_codec,
            "-movflags",
            "+faststart",
            target,
        ]
    )
    return argv


def template_burn_subtitles(
    runner,
    source: str | Path,
    ass_path: str | Path,
    output: str | Path,
    template: DeliveryTemplate,
    *,
    fps: float | None = None,
    source_width: int | float | None = None,
    source_height: int | float | None = None,
    fit: str | None = None,
    allowed_roots: list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Single-pass template conversion + ASS burn-in (libass required)."""

    capability: dict[str, Any] = {}
    if hasattr(runner, "capabilities"):
        try:
            capability = runner.capabilities() or {}
        except Exception:  # pragma: no cover - injected fake
            capability = {}
    supports_ass = capability.get("has_ass")
    if supports_ass is None and hasattr(runner, "supports_filter"):
        supports_ass = runner.supports_filter("ass")
    if not supports_ass:
        return {
            "ok": False,
            "executed": False,
            "reason": "subtitle_burn_in_unsupported",
            "message": (
                "ffmpeg build has no libass/`ass` filter; subtitles are delivered "
                "as SRT/ASS sidecar files and full_subs is the unsubtitled template video"
            ),
            "capabilities": {
                key: capability.get(key)
                for key in ("available", "filters_known", "has_ass", "version")
            },
        }
    if capability.get("has_libx264") is False:
        return {
            "ok": False,
            "executed": False,
            "reason": "template_encoder_unavailable",
            "message": "ffmpeg build has no libx264 encoder for template burn-in",
            "capabilities": {
                key: capability.get(key)
                for key in ("available", "encoders_known", "has_libx264", "version")
            },
        }
    binary = getattr(runner, "ffmpeg_path", None) or "ffmpeg"
    command = template_burn_command(
        binary,
        str(source),
        str(ass_path),
        str(output),
        template,
        fps=fps,
        source_width=source_width,
        source_height=source_height,
        fit=fit,
        allowed_roots=allowed_roots,
    )
    result = runner.run(command)
    payload = result.to_dict() if isinstance(result, RunResult) else dict(result)
    return {
        "ok": bool(payload.get("ok")),
        "executed": True,
        "reason": None if payload.get("ok") else "template_burn_in_failed",
        "result": payload,
        "command": command,
        "template": template.id,
    }
