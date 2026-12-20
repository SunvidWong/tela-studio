"""Wire embedded metadata (MP4 ``comment`` / PNG ``iTXt``) into delivery flows.

The sidecar JSON stays the structured primary record.  This module adds a
*traveling copy* inside the produced media file after ffmpeg has written it and
before delivery computes the artifact sha256/checksum:

* MP4 output -> :func:`app.delivery.embedded_metadata.write_mp4_metadata`
  (stream copy + faststart, atomic sibling temp + ``os.replace``);
* PNG output -> :func:`app.delivery.embedded_metadata.write_png_itxt` (pure
  Python, preserves ``IDAT`` bytes).

Embedding is enabled by default and controlled by the environment variable
``TELA_EMBED_METADATA`` (``0``/``false``/``no``/``off`` disables it).  Modes
that cannot carry metadata (degraded JSON placeholders, fake test runners,
missing ffmpeg) are skipped and reported with a structured status instead of
failing the media flow.  A real write failure is returned as
``status="failed"`` so callers can surface an explicit warning.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .embedded_metadata import (
    DEFAULT_PNG_KEY,
    EMBEDDED_SCHEMA_ID,
    MAX_COMMENT_BYTES,
    MAX_PNG_TEXT_BYTES,
    MetadataError,
    parse_metadata_comment,
    read_mp4_metadata,
    read_png_itxt,
    serialize_metadata_comment,
    write_mp4_metadata,
    write_png_itxt,
)
from .ffmpeg_runner import FfmpegRunner

EMBED_METADATA_ENV = "TELA_EMBED_METADATA"
FALSE_VALUES = frozenset({"0", "false", "no", "off", "disable", "disabled"})
MP4_SUFFIXES = frozenset({".mp4", ".m4v"})
PNG_SUFFIXES = frozenset({".png"})


def metadata_embedding_enabled() -> bool:
    """Resolve the embedding switch (default ON; explicit falsey env disables)."""

    raw = os.environ.get(EMBED_METADATA_ENV)
    if raw is None:
        return True
    return raw.strip().lower() not in FALSE_VALUES


def _status(
    media_type: str | None,
    *,
    enabled: bool,
    status: str,
    reason: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "enabled": enabled,
        "attempted": status in ("embedded", "failed"),
        "ok": status == "embedded",
        "status": status,
        "reason": reason,
        "media_type": media_type,
        "schema": EMBEDDED_SCHEMA_ID if status == "embedded" else None,
    }
    payload.update(extra)
    return payload


def _resolve_enabled(enabled: bool | None) -> bool:
    return metadata_embedding_enabled() if enabled is None else bool(enabled)


def _real_runner(runner: Any) -> FfmpegRunner | None:
    if isinstance(runner, FfmpegRunner):
        return runner
    return None


def _runner_env(runner: FfmpegRunner | None) -> dict[str, str] | None:
    if runner is None:
        return None
    try:
        return runner.environment()
    except Exception:  # pragma: no cover - defensive
        return None


def embed_mp4_metadata(
    path: str | Path,
    metadata: Mapping[str, Any],
    *,
    runner: Any = None,
    ffmpeg_bin: str | None = None,
    keep_existing: bool = True,
    timeout: float = 120.0,
    max_bytes: int = MAX_COMMENT_BYTES,
    enabled: bool | None = None,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Write *metadata* into the MP4 ``comment`` tag in place (stream copy)."""

    resolved_enabled = _resolve_enabled(enabled)
    target = Path(path)
    if not resolved_enabled:
        return _status("mp4", enabled=False, status="disabled", reason="env_disabled")
    if not target.is_file():
        return _status("mp4", enabled=True, status="skipped", reason="file_missing")
    real = _real_runner(runner)
    if runner is not None and real is None:
        # Injected fake runners produce placeholder bytes, never real MP4 media.
        return _status("mp4", enabled=True, status="skipped", reason="runner_not_real")
    binary = ffmpeg_bin or (real.ffmpeg_path if real is not None else None)
    env = _runner_env(real)
    try:
        result = write_mp4_metadata(
            target,
            target,
            dict(metadata),
            keep_existing=keep_existing,
            timeout=timeout,
            ffmpeg_bin=binary,
            max_bytes=max_bytes,
            env=env,
        )
    except MetadataError as exc:
        if raise_on_error:
            raise
        return _status(
            "mp4",
            enabled=True,
            status="failed",
            reason=exc.code,
            error=exc.to_dict(),
        )
    return _status(
        "mp4",
        enabled=True,
        status="embedded",
        comment_bytes=result.get("comment_bytes"),
        size_bytes=result.get("size_bytes"),
        keep_existing=keep_existing,
        in_place=bool(result.get("in_place")),
    )


def embed_png_metadata(
    path: str | Path,
    metadata: Mapping[str, Any],
    *,
    key: str = DEFAULT_PNG_KEY,
    enabled: bool | None = None,
    max_text_bytes: int = MAX_PNG_TEXT_BYTES,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Insert our JSON envelope as an uncompressed PNG ``iTXt`` chunk."""

    resolved_enabled = _resolve_enabled(enabled)
    target = Path(path)
    if not resolved_enabled:
        return _status("png", enabled=False, status="disabled", reason="env_disabled")
    if not target.is_file():
        return _status("png", enabled=True, status="skipped", reason="file_missing")
    try:
        text = serialize_metadata_comment(dict(metadata), max_bytes=max_text_bytes)
        result = write_png_itxt(
            target,
            target,
            key,
            text,
            replace=True,
            max_text_bytes=max_text_bytes,
        )
    except MetadataError as exc:
        if raise_on_error:
            raise
        return _status(
            "png",
            enabled=True,
            status="failed",
            reason=exc.code,
            error=exc.to_dict(),
        )
    return _status(
        "png",
        enabled=True,
        status="embedded",
        key=key,
        text_bytes=result.get("text_bytes"),
        size_bytes=result.get("size_bytes"),
        replaced=bool(result.get("replaced")),
        in_place=bool(result.get("in_place")),
    )


def embed_artifact_metadata(
    path: str | Path,
    metadata: Mapping[str, Any],
    *,
    runner: Any = None,
    enabled: bool | None = None,
    **options: Any,
) -> dict[str, Any]:
    """Dispatch by file suffix (``.mp4``/``.m4v`` vs ``.png``)."""

    target = Path(path)
    suffix = target.suffix.lower()
    if suffix in MP4_SUFFIXES:
        return embed_mp4_metadata(
            target, metadata, runner=runner, enabled=enabled, **options
        )
    if suffix in PNG_SUFFIXES:
        png_options = {
            key: value
            for key, value in options.items()
            if key in ("key", "max_text_bytes", "raise_on_error")
        }
        return embed_png_metadata(
            target, metadata, enabled=enabled, **png_options
        )
    resolved_enabled = _resolve_enabled(enabled)
    if not resolved_enabled:
        return _status(None, enabled=False, status="disabled", reason="env_disabled")
    return _status(
        None,
        enabled=True,
        status="skipped",
        reason="unsupported_media_type",
        suffix=suffix,
    )


def read_embedded_metadata(
    path: str | Path,
    *,
    runner: Any = None,
    key: str = DEFAULT_PNG_KEY,
    ffprobe_bin: str | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Read embedded metadata back (never raises; structured reasons)."""

    target = Path(path)
    if not target.is_file():
        return {
            "available": False,
            "present": False,
            "recognized": False,
            "raw": None,
            "data": None,
            "schema": None,
            "reason": "source_missing",
            "media_type": None,
        }
    suffix = target.suffix.lower()
    if suffix in MP4_SUFFIXES:
        real = _real_runner(runner)
        binary = ffprobe_bin or (real.ffprobe_path if real is not None else None)
        env = _runner_env(real)
        try:
            result = read_mp4_metadata(
                target, ffprobe_bin=binary, timeout=timeout, env=env
            )
        except MetadataError as exc:
            return {
                "available": exc.code
                not in ("ffprobe_unavailable", "ffprobe_timeout", "source_missing"),
                "present": False,
                "recognized": False,
                "raw": None,
                "data": None,
                "schema": None,
                "reason": exc.code,
                "media_type": "mp4",
                "error": exc.to_dict(),
            }
        payload = result.to_dict()
        payload.update(
            {
                "available": True,
                "media_type": "mp4",
                "source": "embedded" if result.recognized else "sidecar",
            }
        )
        return payload
    if suffix in PNG_SUFFIXES:
        try:
            text = read_png_itxt(target, key)
        except MetadataError as exc:
            return {
                "available": False,
                "present": False,
                "recognized": False,
                "raw": None,
                "data": None,
                "schema": None,
                "reason": exc.code,
                "media_type": "png",
                "key": key,
                "error": exc.to_dict(),
            }
        if text is None:
            return {
                "available": True,
                "present": False,
                "recognized": False,
                "raw": None,
                "data": None,
                "schema": None,
                "reason": "absent",
                "media_type": "png",
                "key": key,
                "source": "sidecar",
            }
        parsed = parse_metadata_comment(text)
        # PNG text is our JSON envelope, not a foreign MP4 comment string.
        if not parsed.recognized and parsed.reason == "not_project_json":
            parsed.reason = "not_project_json"
        payload = parsed.to_dict()
        payload.update(
            {
                "available": True,
                "media_type": "png",
                "key": key,
                "source": "embedded" if parsed.recognized else "sidecar",
            }
        )
        return payload
    return {
        "available": False,
        "present": False,
        "recognized": False,
        "raw": None,
        "data": None,
        "schema": None,
        "reason": "unsupported_media_type",
        "media_type": None,
        "suffix": suffix,
    }


def compact_metadata_text(metadata: Mapping[str, Any]) -> str:
    """Serialise metadata using the shared embedded envelope (for tests/tools)."""

    return serialize_metadata_comment(dict(metadata))


def metadata_payload(**values: Any) -> dict[str, Any]:
    """Drop ``None`` fields and return a JSON-safe metadata mapping."""

    payload: dict[str, Any] = {}
    for key, value in values.items():
        if value is None:
            continue
        if isinstance(value, (str, int, float, bool, list, dict)):
            payload[key] = value
    # Round-trip through JSON to guarantee serialisability early.
    return json.loads(json.dumps(payload, ensure_ascii=False, allow_nan=False))


__all__ = [
    "EMBED_METADATA_ENV",
    "FALSE_VALUES",
    "compact_metadata_text",
    "embed_artifact_metadata",
    "embed_mp4_metadata",
    "embed_png_metadata",
    "metadata_embedding_enabled",
    "metadata_payload",
    "read_embedded_metadata",
]
