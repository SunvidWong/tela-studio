"""Subtitle generation (SRT / ASS / burn-in metadata) with retiming + Whisper hook."""

from __future__ import annotations

import difflib
import re
from collections.abc import Mapping, Sequence
from typing import Any

from ..audio.timeline import SubtitleCue
from ..core.errors import Error
from .models import SubtitlesRequest
from .repo import (
    append_stage_event,
    artifact_url,
    col,
    insert_artifact,
    latest_artifact,
    next_artifact_version,
    series_row,
)
from .sources import _reindex, build_script_cues, normalize_text
from .storage import (
    atomic_write_text,
    episode_dir,
    output_root,
    safe_segment,
    sha256_text,
)

# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------


def format_srt_time(seconds: float) -> str:
    total_ms = max(0, round(float(seconds) * 1000))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def format_ass_time(seconds: float) -> str:
    total_cs = max(0, int(float(seconds) * 100 + 0.5))
    hours, rem = divmod(total_cs, 360_000)
    minutes, rem = divmod(rem, 6_000)
    secs, cs = divmod(rem, 100)
    return f"{hours}:{minutes:02d}:{secs:02d}.{cs:02d}"


def render_srt(cues: Sequence[SubtitleCue]) -> str:
    blocks: list[str] = []
    for position, cue in enumerate(cues, start=1):
        start = format_srt_time(cue.start_sec)
        end = format_srt_time(cue.end_sec)
        if end == start:
            end = format_srt_time(cue.start_sec + 0.001)
        text = str(cue.text).replace("\r\n", "\n").replace("\r", "\n").strip()
        blocks.append(f"{position}\n{start} --> {end}\n{text}\n")
    return "\n".join(blocks)


def _ass_color(hex_color: str) -> str:
    value = (hex_color or "#FFFF00").strip().lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    if len(value) != 6 or any(ch not in "0123456789abcdefABCDEF" for ch in value):
        raise Error("invalid_color", 422, color=hex_color)
    red, green, blue = value[0:2], value[2:4], value[4:6]
    return f"&H00{blue}{green}{red}".upper()


def _ass_text(text: Any) -> str:
    cleaned = str(text).replace("\r\n", "\n").replace("\r", "\n").strip()
    cleaned = "".join(ch for ch in cleaned if ch == "\n" or ord(ch) >= 0x20)
    cleaned = cleaned.replace("\\", "\\\\")
    cleaned = cleaned.replace("{", "\\{").replace("}", "\\}")
    cleaned = cleaned.replace("\n", "\\N")
    return cleaned


def render_ass(cues: Sequence[SubtitleCue], config: Mapping[str, Any]) -> str:
    width = int(config["play_res_x"])
    height = int(config["play_res_y"])
    font = str(config.get("font_family") or "Arial").replace(",", " ")
    size = int(config.get("font_size") or 42)
    margins = config["safe_area"]
    margin_l = int(margins.get("margin_x", 60))
    margin_r = margin_l
    margin_v = int(margins.get("margin_y", 40))
    highlight = _ass_color(config.get("highlight_color") or "#FFFF00")
    style_format = (
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, "
        "ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding"
    )
    lines = [
        "[Script Info]",
        f"Title: Tela Studio Subtitles ({config.get('episode_id', '')})",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "YCbCr Matrix: TV.709",
        "",
        "[V4+ Styles]",
        style_format,
        (
            f"Style: Default,{font},{size},&H00FFFFFF,&H000000FF,&H00000000,&H80000000,"
            f"0,0,0,0,100,100,0,0,1,3,1,2,{margin_l},{margin_r},{margin_v},1"
        ),
        (
            f"Style: Target,{font},{size},{highlight},&H000000FF,&H00000000,&H80000000,"
            f"1,0,0,0,100,100,0,0,1,3,1,2,{margin_l},{margin_r},{margin_v},1"
        ),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for cue in cues:
        style = "Target" if cue.meta.get("target") else "Default"
        speaker = str(cue.speaker or "").replace(",", " ")
        start = format_ass_time(cue.start_sec)
        end = format_ass_time(cue.end_sec)
        if end == start:
            end = format_ass_time(cue.start_sec + 0.01)
        lines.append(
            f"Dialogue: 0,{start},{end},{style},{speaker},0,0,0,,{_ass_text(cue.text)}"
        )
    return "\n".join(lines) + "\n"


_SRT_TIME_RE = re.compile(r"^(\d{2}):(\d{2}):(\d{2}),(\d{3})$")
_ASS_TIME_RE = re.compile(r"^(\d+):(\d{2}):(\d{2})\.(\d{2})$")


def parse_srt(text: str) -> list[dict[str, Any]]:
    cues: list[dict[str, Any]] = []
    blocks = [block for block in re.split(r"\n\s*\n", text.strip()) if block.strip()]
    for block in blocks:
        lines = block.splitlines()
        if len(lines) < 3:
            raise ValueError("invalid SRT block")
        index = int(lines[0].strip())
        times = lines[1].split("-->")
        if len(times) != 2:
            raise ValueError("invalid SRT time line")
        start = times[0].strip()
        end = times[1].strip()
        if not _SRT_TIME_RE.match(start) or not _SRT_TIME_RE.match(end):
            raise ValueError("invalid SRT timestamp")
        cues.append(
            {
                "index": index,
                "start": start,
                "end": end,
                "start_sec": _srt_seconds(start),
                "end_sec": _srt_seconds(end),
                "text": "\n".join(lines[2:]),
            }
        )
    return cues


def _srt_seconds(value: str) -> float:
    match = _SRT_TIME_RE.match(value)
    assert match is not None
    h, m, s, ms = (int(part) for part in match.groups())
    return h * 3600 + m * 60 + s + ms / 1000


def parse_ass_events(text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    in_events = False
    for line in text.splitlines():
        if line.strip().startswith("[Events]"):
            in_events = True
            continue
        if in_events and line.strip().startswith("["):
            in_events = False
        if not in_events or not line.startswith("Dialogue:"):
            continue
        parts = line[len("Dialogue:") :].strip().split(",", 9)
        if len(parts) != 10:
            raise ValueError("invalid ASS dialogue line")
        layer, start, end, style, name, _ml, _mr, _mv, _effect, content = parts
        if not _ASS_TIME_RE.match(start.strip()) or not _ASS_TIME_RE.match(end.strip()):
            raise ValueError("invalid ASS timestamp")
        events.append(
            {
                "layer": layer,
                "start": start.strip(),
                "end": end.strip(),
                "style": style,
                "name": name,
                "text": content,
                "start_sec": _ass_seconds(start.strip()),
                "end_sec": _ass_seconds(end.strip()),
            }
        )
    return events


def _ass_seconds(value: str) -> float:
    match = _ASS_TIME_RE.match(value)
    assert match is not None
    h, m, s, cs = (int(part) for part in match.groups())
    return h * 3600 + m * 60 + s + cs / 100


# ---------------------------------------------------------------------------
# Transcript hook (Whisper injectable)
# ---------------------------------------------------------------------------


def _normalize_transcript_segments(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if hasattr(raw, "segments"):
        raw = raw.segments
    if isinstance(raw, Mapping):
        raw = raw.get("segments", raw.get("results", raw.get("transcript", [])))
    if isinstance(raw, (str, bytes)):
        return []
    segments: list[dict[str, Any]] = []
    for item in raw or []:
        if isinstance(item, Mapping):
            data = dict(item)
        elif hasattr(item, "__dict__"):
            data = dict(vars(item))
        else:
            continue
        text = data.get("text")
        if text is None or not str(text).strip():
            continue
        start = data.get("start_sec", data.get("start", data.get("start_time")))
        end = data.get("end_sec", data.get("end", data.get("end_time")))
        if start is None or end is None:
            continue
        try:
            start_f, end_f = float(start), float(end)
        except (TypeError, ValueError):
            continue
        if start_f < 0:
            start_f = 0.0
        if end_f <= start_f:
            end_f = start_f + 0.01
        segments.append(
            {
                "start_sec": start_f,
                "end_sec": end_f,
                "text": str(text).strip(),
                "speaker": data.get("speaker"),
            }
        )
    segments.sort(key=lambda s: (s["start_sec"], s["end_sec"]))
    return segments


def _default_audio_path(settings, ep_row, cut_row, db) -> str:
    latest = latest_artifact(
        db, ep_row["id"], kinds=("assembled_video", "assemble_plan")
    )
    if latest and latest.get("path"):
        return latest["path"]
    return str(
        episode_dir(settings.data_root, ep_row["series_id"], ep_row["id"])
        / "out"
        / "audio"
        / "final_mix.wav"
    )


def resolve_transcript(request, db, settings, ep_row, cut_row, body, *, audio_path=None) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
    path = (
        audio_path
        or getattr(body, "audio_path", None)
        or _default_audio_path(settings, ep_row, cut_row, db)
    )
    raw = getattr(body, "transcript", None)
    source = "request.transcript" if raw is not None else "none"
    if raw is None and request is not None:
        for attr in ("whisper", "transcriber", "subtitle_transcriber", "dialogue_transcriber"):
            hook = getattr(request.app.state, attr, None)
            if hook is None:
                continue
            try:
                if hasattr(hook, "transcribe"):
                    try:
                        raw = hook.transcribe(path, language=getattr(body, "language", None))
                    except TypeError:
                        raw = hook.transcribe(path)
                elif callable(hook):
                    try:
                        raw = hook(path, language=getattr(body, "language", None))
                    except TypeError:
                        raw = hook(path)
                else:
                    raw = hook
            except Exception as exc:  # injected fake may raise; surface as 422/503
                raise Error("transcriber_failed", 503, detail=str(exc)) from exc
            source = f"app.state.{attr}" if raw is not None else "none"
            if raw is not None:
                break
    segments = _normalize_transcript_segments(raw)
    info = {
        "used": bool(segments),
        "source": source if segments else "none",
        "segments": len(segments),
        "matched": 0,
        "audio_path": path,
    }
    return segments, info, path


def align_cues_to_transcript(
    cues: Sequence[SubtitleCue],
    segments: Sequence[Mapping[str, Any]],
    *,
    threshold: float = 0.5,
    lookahead: int = 6,
    total_duration: float | None = None,
) -> tuple[list[SubtitleCue], int]:
    """Use ASR timings when the recognized text matches a script line.

    The cue text is always kept from the script; only ``start_sec`` /
    ``end_sec`` (and diagnostic metadata) change.
    """

    if not segments:
        return list(cues), 0
    pointer = 0
    matched = 0
    output: list[SubtitleCue] = []
    for cue in cues:
        cue_norm = normalize_text(cue.text)
        best_index = None
        best_score = 0.0
        upper = min(len(segments), pointer + max(1, lookahead))
        for index in range(pointer, upper):
            seg_norm = normalize_text(segments[index]["text"])
            if not seg_norm or not cue_norm:
                continue
            if seg_norm == cue_norm:
                score = 1.0
            else:
                score = difflib.SequenceMatcher(None, cue_norm, seg_norm).ratio()
            if score > best_score:
                best_score = score
                best_index = index
        if best_index is not None and best_score >= threshold:
            segment = segments[best_index]
            start = max(0.0, float(segment["start_sec"]))
            end = float(segment["end_sec"])
            if total_duration and total_duration > 0:
                start = min(start, max(0.0, total_duration - 0.01))
                end = min(end, total_duration)
            if end <= start:
                end = start + max(0.01, cue.end_sec - cue.start_sec)
            meta = dict(cue.meta)
            meta["aligned"] = "whisper"
            meta["whisper_similarity"] = round(best_score, 3)
            output.append(
                SubtitleCue(
                    index=cue.index,
                    start_sec=start,
                    end_sec=end,
                    text=cue.text,
                    segment_id=cue.segment_id,
                    speaker=cue.speaker,
                    meta=meta,
                )
            )
            pointer = best_index + 1
            matched += 1
        else:
            meta = dict(cue.meta)
            meta["aligned"] = "script"
            output.append(
                SubtitleCue(
                    index=cue.index,
                    start_sec=cue.start_sec,
                    end_sec=cue.end_sec,
                    text=cue.text,
                    segment_id=cue.segment_id,
                    speaker=cue.speaker,
                    meta=meta,
                )
            )
    return output, matched


# ---------------------------------------------------------------------------
# Burn-in config
# ---------------------------------------------------------------------------


def _ffmpeg_filter_path(path: str) -> str:
    text = str(path).replace("\\", "/")
    text = text.replace(":", "\\:").replace("'", "\\'")
    return text


def build_burn_config(body, series, episode_id: str) -> dict[str, Any]:
    orientation = body.orientation
    width = int(col(series, "width", 1376) or 1376)
    height = int(col(series, "height", 768) or 768)
    burn = body.burn_in
    enabled = True
    overrides: dict[str, Any] = {}
    if isinstance(burn, bool):
        enabled = burn
    elif isinstance(burn, Mapping):
        data = dict(burn)
        enabled = bool(data.pop("enabled", True))
        overrides = data
    orientation = overrides.get("orientation", orientation)
    if orientation == "portrait":
        play_res_x, play_res_y = height, width
        default_area = {"width": height, "height": width, "margin_x": 50, "margin_y": 80}
    else:
        play_res_x, play_res_y = width, height
        default_area = {"width": width, "height": height, "margin_x": 60, "margin_y": 40}
    safe_area = dict(default_area)
    if orientation == "portrait" and not (
        isinstance(body.safe_area, Mapping) or isinstance(overrides.get("safe_area"), Mapping)
    ):
        safe_area = dict(default_area)
    if isinstance(overrides.get("safe_area"), Mapping):
        safe_area.update(overrides["safe_area"])
    if isinstance(body.safe_area, Mapping):
        safe_area.update(body.safe_area)
    play_res_x = int(overrides.get("play_res_x", safe_area.get("width", play_res_x)))
    play_res_y = int(overrides.get("play_res_y", safe_area.get("height", play_res_y)))
    font_family = overrides.get("font_family", body.font_family)
    font_size = int(overrides.get("font_size", body.font_size or (42 if orientation == "landscape" else 48)))
    highlight = overrides.get("highlight_color", body.highlight_color)
    return {
        "episode_id": episode_id,
        "enabled": enabled,
        "orientation": orientation,
        "play_res_x": play_res_x,
        "play_res_y": play_res_y,
        "safe_area": safe_area,
        "font_family": font_family,
        "font_size": font_size,
        "highlight_color": highlight,
        "styles": ["Default", "Target"],
        "fonts": [font_family],
    }


def build_burn_metadata(
    config: Mapping[str, Any],
    *,
    srt_path: str | None,
    ass_path: str | None,
    episode_id: str,
    source_video: str | None = None,
    output_video: str | None = None,
    data_root=None,
    series_id: str | None = None,
) -> dict[str, Any]:
    enabled = bool(config.get("enabled", True))
    filter_expr = (
        f"ass='{_ffmpeg_filter_path(ass_path)}'" if (enabled and ass_path) else None
    )
    if source_video is None and data_root is not None and series_id is not None:
        source_video = str(output_root(data_root, series_id, episode_id) / "assembled.mp4")
    if output_video is None and data_root is not None and series_id is not None:
        output_video = str(
            output_root(data_root, series_id, episode_id)
            / f"{safe_segment(episode_id)}_full_subs.mp4"
        )
    command = None
    if filter_expr:
        command = [
            "ffmpeg",
            "-hide_banner",
            "-nostdin",
            "-y",
            "-i",
            source_video or "",
            "-vf",
            filter_expr,
            "-c:v",
            "libx264",
            "-crf",
            "18",
            "-preset",
            "medium",
            "-c:a",
            "copy",
            output_video or "",
        ]
    return {
        "enabled": enabled,
        "orientation": config.get("orientation"),
        "safe_area": dict(config.get("safe_area") or {}),
        "play_res_x": config.get("play_res_x"),
        "play_res_y": config.get("play_res_y"),
        "font_family": config.get("font_family"),
        "font_size": config.get("font_size"),
        "highlight_color": config.get("highlight_color"),
        "styles": list(config.get("styles") or []),
        "fonts": list(config.get("fonts") or []),
        "srt_path": srt_path,
        "ass_path": ass_path,
        "video_filter": filter_expr,
        "ffmpeg_burn_command": command,
        "source_video": source_video,
        "output_video": output_video,
        "note": "Burn-in settings metadata only; rendering happens in the assemble/ffmpeg stage.",
    }


# ---------------------------------------------------------------------------
# Generation service
# ---------------------------------------------------------------------------


def generate_subtitles(
    db,
    settings,
    ep_row,
    cut_row,
    user,
    body: SubtitlesRequest | None = None,
    *,
    request=None,
    record_event: bool = True,
) -> dict[str, Any]:
    body = body or SubtitlesRequest()
    episode_id = ep_row["id"]
    series = series_row(db, ep_row["series_id"])
    data = build_script_cues(
        db,
        settings,
        ep_row,
        cut_row,
        beats=body.beats,
        lines=body.lines,
        script=body.script,
        fps=body.fps,
        retime=body.retime,
        snap_to_frame=body.snap_to_frame,
        target_sentences=body.target_sentences,
    )
    cues = list(data["cues"])
    total_duration = data["total_duration_sec"]
    segments, whisper_info, _ = resolve_transcript(
        request, db, settings, ep_row, cut_row, body
    )
    matched = 0
    if segments and cues:
        cues, matched = align_cues_to_transcript(
            cues,
            segments,
            threshold=body.match_threshold,
            total_duration=total_duration,
        )
        whisper_info["matched"] = matched
        cues = _reindex(cues)
    warnings: list[str] = []
    if not cues:
        warnings.append("no_script_lines_found")
    if segments and matched < len(cues):
        warnings.append("some_lines_kept_script_timing")
    config = build_burn_config(body, series, episode_id)
    version = next_artifact_version(db, episode_id, ("srt", "ass"))
    base_dir = output_root(settings.data_root, ep_row["series_id"], episode_id) / "subtitles"
    cut_part = safe_segment(cut_row["id"]) if cut_row is not None else "nocut"
    cut_version = int(cut_row["version"] or 1) if cut_row is not None else None
    base_name = f"{safe_segment(episode_id)}_cut_{cut_part}_v{version}"
    srt_path = (base_dir / f"{base_name}.srt").resolve()
    ass_path = (base_dir / f"{base_name}.ass").resolve()
    srt_text = render_srt(cues)
    ass_text = render_ass(cues, config)
    atomic_write_text(srt_path, srt_text)
    atomic_write_text(ass_path, ass_text)
    srt_sha = sha256_text(srt_text)
    ass_sha = sha256_text(ass_text)
    cue_payloads = [cue.to_dict() for cue in cues]
    metadata = {
        "cues": cue_payloads,
        "count": len(cues),
        "retime": body.retime,
        "snap_to_frame": body.snap_to_frame,
        "language": body.language,
        "fps": data["fps"],
        "total_duration_sec": total_duration,
        "cut_id": cut_row["id"] if cut_row is not None else None,
        "cut_version": cut_version,
        "whisper": whisper_info,
        "beats_origin": data["beats_origin"],
        "target_indices": [cue.index for cue in cues if cue.meta.get("target")],
    }
    srt_artifact = insert_artifact(
        db,
        episode_id=episode_id,
        series_id=ep_row["series_id"],
        kind="srt",
        version=version,
        cut_id=metadata["cut_id"],
        cut_version=cut_version,
        path=str(srt_path),
        sha256=srt_sha,
        size_bytes=len(srt_text.encode("utf8")),
        metadata=metadata,
        created_by=getattr(user, "agent", None),
    )
    ass_metadata = dict(metadata)
    ass_metadata["burn_in"] = {
        key: value
        for key, value in build_burn_metadata(
            config,
            srt_path=str(srt_path),
            ass_path=str(ass_path),
            episode_id=episode_id,
            data_root=settings.data_root,
            series_id=ep_row["series_id"],
        ).items()
    }
    ass_artifact = insert_artifact(
        db,
        episode_id=episode_id,
        series_id=ep_row["series_id"],
        kind="ass",
        version=version,
        cut_id=metadata["cut_id"],
        cut_version=cut_version,
        path=str(ass_path),
        sha256=ass_sha,
        size_bytes=len(ass_text.encode("utf8")),
        metadata=ass_metadata,
        created_by=getattr(user, "agent", None),
    )
    burn_meta = build_burn_metadata(
        config,
        srt_path=str(srt_path),
        ass_path=str(ass_path),
        episode_id=episode_id,
        data_root=settings.data_root,
        series_id=ep_row["series_id"],
    )
    if record_event:
        append_stage_event(
            db,
            episode_id,
            ep_row["series_id"],
            "subtitled",
            {
                "cut_id": metadata["cut_id"],
                "cut_version": cut_version,
                "subtitles_version": version,
                "cues": len(cues),
                "retime": body.retime,
                "whisper_used": whisper_info["used"],
                "by": getattr(user, "agent", None),
            },
        )
    return {
        "episode_id": episode_id,
        "series_id": ep_row["series_id"],
        "cut_id": metadata["cut_id"],
        "cut_version": cut_version,
        "version": version,
        "cues": cue_payloads,
        "count": len(cues),
        "target_indices": metadata["target_indices"],
        "retime": body.retime,
        "snap_to_frame": body.snap_to_frame,
        "fps": data["fps"],
        "total_duration_sec": total_duration,
        "timeline": data["timeline"].to_dict() if data["timeline"] is not None else None,
        "srt": {
            "artifact_id": srt_artifact["id"],
            "url": artifact_url(episode_id, srt_artifact["id"]),
            "path": str(srt_path),
            "sha256": srt_sha,
            "size_bytes": len(srt_text.encode("utf8")),
            "version": version,
        },
        "ass": {
            "artifact_id": ass_artifact["id"],
            "url": artifact_url(episode_id, ass_artifact["id"]),
            "path": str(ass_path),
            "sha256": ass_sha,
            "size_bytes": len(ass_text.encode("utf8")),
            "version": version,
        },
        "burn_in": burn_meta,
        "whisper": whisper_info,
        "language": body.language,
        "beats_origin": data["beats_origin"],
        "warnings": warnings,
    }
