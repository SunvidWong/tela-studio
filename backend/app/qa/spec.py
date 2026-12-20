"""Load expected specs (JSON/YAML) and adapt Tela Studio manifests.

Supported inputs
----------------
* Generic minimal :class:`~app.qa.models.ExpectedSpec` (JSON or YAML).
* Tela Studio Resolve export response / timeline payload
  (``timeline.clips[].offset_frames / effective_frames``) -> shots + cuts.
* Tela Studio delivery manifest (``delivery_id`` / ``video`` / ``deliverables``)
  -> expected duration/frame count/audio flag, sidecar subtitles and the
  delivered video path when the CLI ``video`` argument is omitted.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from . import config
from .models import (
    ExpectedSpec,
    QAError,
)

_WINDOWS_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")


@dataclass
class LoadedSpec:
    spec: ExpectedSpec
    source_path: str | None = None
    source_format: str = "default"
    suggested_video_path: str | None = None
    notes: list[str] = field(default_factory=list)


def _resolve_path(value: Any, base_dir: Path) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if _WINDOWS_PATH_RE.match(text) or text.startswith(("/", "\\")):
        return text
    return str((base_dir / text).resolve())


def _parse_document(path: Path) -> Any:
    try:
        # ``utf-8-sig`` transparently strips a UTF-8 BOM (PowerShell 5.1 and
        # some Windows editors write one by default) while still rejecting
        # non-UTF-8 input such as UTF-16.
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise QAError(f"cannot read expected spec {path}: {exc}") from exc
    suffix = path.suffix.lower()
    if suffix == ".json":
        try:
            return json.loads(text)
        except ValueError as exc:
            raise QAError(f"invalid JSON in expected spec {path}: {exc}") from exc
    if suffix in (".yaml", ".yml"):
        try:
            return yaml.safe_load(text)
        except (yaml.YAMLError, ValueError) as exc:
            raise QAError(f"invalid YAML in expected spec {path}: {exc}") from exc
    try:
        return json.loads(text)
    except ValueError:
        try:
            return yaml.safe_load(text)
        except (yaml.YAMLError, ValueError) as exc:
            raise QAError(f"expected spec {path} is neither valid JSON nor YAML: {exc}") from exc


def _validation_error(exc: ValidationError) -> QAError:
    details = "; ".join(
        f"{'.'.join(str(part) for part in error.get('loc', ())) or '<root>'}: {error.get('msg', '')}"
        for error in exc.errors()[:8]
    )
    return QAError(f"expected spec failed validation: {details}")


_MANIFEST_PREFIX = "invalid delivery manifest"
_TIMELINE_PREFIX = "invalid Tela export timeline"


def _bounded_number(value: Any, field_name: str, *, prefix: str) -> float | None:
    """Convert a finite JSON number without OverflowError on huge ints."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise QAError(f"{prefix}: {field_name} must be a finite number")
    if isinstance(value, int):
        try:
            number = float(value)
        except OverflowError:
            raise QAError(f"{prefix}: {field_name} is out of range") from None
    else:
        number = float(value)
    if not math.isfinite(number):
        raise QAError(f"{prefix}: {field_name} must be a finite number")
    return number


def _bounded_frame_value(value: Any, field_name: str, *, prefix: str) -> int | None:
    """Validate an integer frame count/offset against MAX_SANE_FRAME_COUNT."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise QAError(f"{prefix}: {field_name} must be a finite number")
    if isinstance(value, float):
        if not math.isfinite(value):
            raise QAError(f"{prefix}: {field_name} must be a finite number")
        if abs(value) > config.MAX_SANE_FRAME_COUNT:
            raise QAError(
                f"{prefix}: {field_name} exceeds the maximum sane frame count "
                f"of {config.MAX_SANE_FRAME_COUNT} frames"
            )
        return int(value)
    if abs(value) > config.MAX_SANE_FRAME_COUNT:
        raise QAError(
            f"{prefix}: {field_name} exceeds the maximum sane frame count "
            f"of {config.MAX_SANE_FRAME_COUNT} frames"
        )
    return int(value)


def _bounded_frame_count(value: Any, field_name: str, *, prefix: str = _MANIFEST_PREFIX) -> int | None:
    parsed = _bounded_frame_value(value, field_name, prefix=prefix)
    if parsed is None or parsed <= 0:
        return None
    return parsed


def _coerced_frame_value(value: Any, field_name: str, *, prefix: str) -> int | None:
    """Timeline clip fields: keep old numeric-string/skip tolerance, bound ints."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _bounded_frame_value(value, field_name, prefix=prefix)
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return _bounded_frame_value(number, field_name, prefix=prefix)


def _looks_like_delivery_manifest(data: dict[str, Any]) -> bool:
    return "delivery_id" in data or ("video" in data and "deliverables" in data and "cut" in data)


def _extract_timeline(data: dict[str, Any]) -> dict[str, Any] | None:
    nested = data.get("timeline")
    if isinstance(nested, dict):
        clips = nested.get("clips")
        if isinstance(clips, list) and clips and any(isinstance(item, dict) for item in clips):
            if any("offset_frames" in item or "effective_frames" in item for item in clips if isinstance(item, dict)):
                return nested
            if "total_frames" in nested and "fps" in nested:
                return nested
    clips = data.get("clips")
    if isinstance(clips, list) and clips and ("fps" in data or "total_frames" in data):
        if any(isinstance(item, dict) and ("offset_frames" in item or "effective_frames" in item) for item in clips):
            return data
    return None


def _package_relative_path(relative: str, base_dir: Path) -> tuple[str | None, str | None]:
    text = relative.strip()
    if (
        not text
        or _WINDOWS_PATH_RE.match(text)
        or Path(text).is_absolute()
        or text.startswith(("/", "\\"))
    ):
        return None, f"rejected absolute or unsafe relative path: {relative!r}"
    base_resolved = base_dir.resolve()
    candidate = (base_resolved / text).resolve()
    try:
        candidate.relative_to(base_resolved)
    except ValueError:
        return None, f"rejected relative path escaping delivery package: {relative!r}"
    return str(candidate), None


def _deliverable_path(
    deliverables: dict[str, Any],
    key: str,
    base_dir: Path,
    notes: list[str] | None = None,
) -> str | None:
    item = deliverables.get(key)
    relative: str | None = None
    legacy: str | None = None
    if isinstance(item, dict):
        rel = item.get("relative")
        if isinstance(rel, str) and rel.strip():
            relative = rel.strip()
        path = item.get("path")
        if isinstance(path, str) and path.strip():
            legacy = path.strip()
    elif isinstance(item, str) and item.strip():
        legacy = item.strip()
    if relative:
        resolved, note = _package_relative_path(relative, base_dir)
        if note and notes is not None:
            notes.append(note)
        if resolved:
            return resolved
    return _resolve_path(legacy, base_dir) if legacy else None


def _from_delivery_manifest(data: dict[str, Any], base_dir: Path) -> LoadedSpec:
    video_info = data.get("video") if isinstance(data.get("video"), dict) else {}
    deliverables = data.get("deliverables") if isinstance(data.get("deliverables"), dict) else {}
    notes: list[str] = []
    payload: dict[str, Any] = {
        "schema_version": 1,
        "name": str(data.get("delivery_id") or data.get("episode_id") or "tela_delivery_manifest"),
    }
    duration_values = [
        _bounded_number(video_info.get(field_name), field_name, prefix=_MANIFEST_PREFIX)
        for field_name in ("expected_duration_sec", "duration_sec")
    ]
    duration = next(
        (value for value in duration_values if value is not None and value > 0),
        None,
    )
    if duration is not None:
        payload["duration_sec"] = duration
    video_payload: dict[str, Any] = {}
    frame_count_values = [
        _bounded_frame_count(video_info.get(field_name), field_name, prefix=_MANIFEST_PREFIX)
        for field_name in ("expected_frames", "frame_count")
    ]
    frame_count = next(
        (value for value in frame_count_values if value is not None and value > 0),
        None,
    )
    if frame_count is not None:
        video_payload["frame_count"] = int(frame_count)
    if isinstance(video_info.get("has_audio"), bool):
        video_payload["has_audio"] = bool(video_info["has_audio"])
    suggested_video = (
        _deliverable_path(deliverables, "full_subs", base_dir, notes)
        or _deliverable_path(deliverables, "full_nosubs", base_dir, notes)
        or _resolve_path(video_info.get("source_path"), base_dir)
    )
    if isinstance(suggested_video, str):
        suffix = Path(suggested_video).suffix.lower().lstrip(".")
        if suffix:
            video_payload["container"] = suffix
    srt_path = _deliverable_path(deliverables, "srt", base_dir, notes)
    if srt_path:
        payload["subtitles_file"] = srt_path
        if not Path(srt_path).is_file():
            notes.append(f"declared sidecar SRT missing: {srt_path}")
    elif "srt" in deliverables:
        message = "delivery manifest declares deliverables.srt but no usable path could be resolved"
        payload["subtitles_file_error"] = message
        notes.append(message)
    if srt_path and Path(srt_path).is_file():
        from .subtitles import parse_subtitle_file  # local import avoids module cycles

        try:
            cues = parse_subtitle_file(srt_path)
            notes.append(
                f"sidecar SRT {srt_path} parsed ({len(cues)} cue(s)) as expected subtitles only; "
                "it is not reused as the observed "
                "subtitle source (provide --subtitles or observed_subtitles_file to compare against a delivered sidecar)"
            )
        except (OSError, ValueError) as exc:
            notes.append(f"could not parse sidecar subtitles {srt_path}: {exc}")
    payload["subtitles_mode"] = "burned_in" if video_info.get("burned_in") else "auto"
    if video_payload:
        payload["video"] = video_payload
    notes.append(
        "Tela delivery manifest adapted: shot offsets are not stored in the manifest, so pass a "
        "Resolve export/timeline spec for cut-position reconciliation."
    )
    try:
        spec = ExpectedSpec.model_validate(payload)
    except ValidationError as exc:
        raise _validation_error(exc) from exc
    loaded = LoadedSpec(
        spec=spec,
        source_path=None,
        source_format="tela_delivery_manifest",
        suggested_video_path=str(suggested_video) if suggested_video else None,
        notes=notes,
    )
    return loaded


def _from_export(data: dict[str, Any], timeline: dict[str, Any]) -> LoadedSpec:
    notes: list[str] = []
    clips = [item for item in timeline.get("clips") or [] if isinstance(item, dict)]
    total_frames_raw = timeline.get("total_frames")
    total_frames: int | None = None
    if isinstance(total_frames_raw, (int, float)) and not isinstance(total_frames_raw, bool):
        total_frames = _bounded_frame_count(
            total_frames_raw, "total_frames", prefix=_TIMELINE_PREFIX
        )
    total_duration_raw = timeline.get("total_duration_sec")
    total_duration: float | None = None
    if isinstance(total_duration_raw, (int, float)) and not isinstance(total_duration_raw, bool):
        total_duration = _bounded_number(
            total_duration_raw, "total_duration_sec", prefix=_TIMELINE_PREFIX
        )
    fps_raw = timeline.get("fps")
    fps_value = 0.0
    if isinstance(fps_raw, (int, float)) and not isinstance(fps_raw, bool):
        parsed_fps = _bounded_number(fps_raw, "fps", prefix=_TIMELINE_PREFIX)
        fps_value = float(parsed_fps) if parsed_fps is not None else 0.0
    elif isinstance(fps_raw, str) and fps_raw.strip():
        try:
            parsed_text = float(fps_raw.strip())
        except ValueError:
            parsed_text = 0.0
        except OverflowError:
            raise QAError(f"{_TIMELINE_PREFIX}: fps is out of range") from None
        if parsed_text > 0:
            parsed_fps = _bounded_number(parsed_text, "fps", prefix=_TIMELINE_PREFIX)
            fps_value = float(parsed_fps) if parsed_fps is not None else 0.0
    if (
        fps_value <= 0
        and total_frames is not None
        and total_frames > 0
        and total_duration is not None
        and total_duration > 0
    ):
        fps_value = float(total_frames) / float(total_duration)
    if fps_value <= 0:
        raise QAError("Tela export timeline is missing a usable fps value")
    shots: list[dict[str, Any]] = []
    for index, clip in enumerate(clips):
        offset_frames = _coerced_frame_value(
            clip.get("offset_frames", 0), "offset_frames", prefix=_TIMELINE_PREFIX
        )
        effective_frames = _coerced_frame_value(
            clip.get("effective_frames", 0), "effective_frames", prefix=_TIMELINE_PREFIX
        )
        if offset_frames is None:
            offset_frames = 0
        if effective_frames is None or effective_frames <= 0:
            continue
        start = max(0.0, offset_frames / fps_value)
        end = max(start, (offset_frames + effective_frames) / fps_value)
        if end <= start:
            continue
        shots.append(
            {
                "id": str(clip.get("name") or clip.get("id") or f"clip_{index + 1}"),
                "start_sec": start,
                "end_sec": end,
                "transition": "cut",
            }
        )
    if not shots:
        raise QAError("Tela export timeline contains no usable clips")
    video_payload: dict[str, Any] = {"fps": fps_value}
    if total_frames is not None and total_frames > 0:
        video_payload["frame_count"] = total_frames
    payload: dict[str, Any] = {
        "schema_version": 1,
        "name": str(data.get("name") or timeline.get("name") or "tela_export"),
        "shots": shots,
        "video": video_payload,
    }
    if total_duration is not None and total_duration > 0:
        payload["duration_sec"] = float(total_duration)
    elif total_frames is not None and total_frames > 0:
        payload["duration_sec"] = float(total_frames) / fps_value
    tracks = timeline.get("tracks")
    if isinstance(tracks, list) and tracks:
        notes.append(f"Tela export timeline has {len(tracks)} audio track(s); timing offsets are not exported.")
    try:
        spec = ExpectedSpec.model_validate(payload)
    except ValidationError as exc:
        raise _validation_error(exc) from exc
    return LoadedSpec(spec=spec, source_format="tela_export", notes=notes)

def _from_generic(data: dict[str, Any], base_dir: Path) -> LoadedSpec:
    if "spec" in data and isinstance(data.get("spec"), dict) and "schema_version" not in data:
        data = data["spec"]
    payload = dict(data)
    for field_name in ("subtitles_file", "observed_subtitles_file"):
        if isinstance(payload.get(field_name), str):
            resolved = _resolve_path(payload[field_name], base_dir)
            if resolved:
                payload[field_name] = resolved
    try:
        spec = ExpectedSpec.model_validate(payload)
    except ValidationError as exc:
        raise _validation_error(exc) from exc
    notes: list[str] = []
    if spec.subtitles_file and not Path(spec.subtitles_file).is_file():
        notes.append(f"subtitles_file does not exist: {spec.subtitles_file}")
    if spec.observed_subtitles_file and not Path(spec.observed_subtitles_file).is_file():
        notes.append(f"observed_subtitles_file does not exist: {spec.observed_subtitles_file}")
    return LoadedSpec(spec=spec, source_format="generic", notes=notes)


def load_spec(path: str | Path) -> LoadedSpec:
    spec_path = Path(path).expanduser()
    if not spec_path.is_file():
        raise QAError(f"expected spec file not found: {spec_path}")
    data = _parse_document(spec_path)
    if not isinstance(data, dict):
        raise QAError("expected spec root must be a JSON/YAML object")
    base_dir = spec_path.resolve().parent
    timeline = _extract_timeline(data)
    if _looks_like_delivery_manifest(data) and timeline is None:
        loaded = _from_delivery_manifest(data, base_dir)
    elif timeline is not None:
        loaded = _from_export(data, timeline)
    else:
        loaded = _from_generic(data, base_dir)
    loaded.source_path = str(spec_path.resolve())
    return loaded


def default_spec() -> LoadedSpec:
    return LoadedSpec(spec=ExpectedSpec(), source_format="default")
