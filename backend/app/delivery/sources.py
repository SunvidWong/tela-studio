"""Script/storyboard beat loading and subtitle cue preparation.

English dialogue from the script/storyboard is always the single source of
truth for subtitle text; timings may be adjusted by Whisper/retiming, text is
never replaced by ASR output.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

from ..audio.timeline import (
    SubtitleCue,
    TimelineError,
    retime_subtitles,
    sentence_windows,
)
from ..core.errors import Error
from .repo import parse_render_ids, series_row
from .timeline_build import build_cut_timeline

_TEXT_TOKEN_RE = re.compile(r"[^a-z0-9]+")


def normalize_text(text: Any) -> str:
    if text is None:
        return ""
    cleaned = _TEXT_TOKEN_RE.sub(" ", str(text).lower().replace("'", "").replace("’", ""))
    return " ".join(cleaned.split())


def tokens(text: Any) -> list[str]:
    normalized = normalize_text(text)
    return normalized.split() if normalized else []


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _normalize_beat(raw: Mapping[str, Any], fps: float) -> dict[str, Any]:
    beat = copy.deepcopy(dict(raw))
    if "start_frame" not in beat or "end_frame" not in beat:
        start_sec = _as_float(beat.get("start_sec"))
        end_sec = _as_float(beat.get("end_sec"))
        if "start_frame" not in beat and start_sec is not None:
            beat["start_frame"] = start_sec * fps
        if "end_frame" not in beat and end_sec is not None:
            beat["end_frame"] = end_sec * fps
    return beat


def beats_from_lines(lines: Sequence[Mapping[str, Any]], fps: float) -> list[dict[str, Any]]:
    beats: list[dict[str, Any]] = []
    for line in lines:
        if not isinstance(line, Mapping):
            raise Error("invalid_script", 422, detail="lines entries must be objects")
        data = copy.deepcopy(dict(line))
        if "text" not in data and "dialogue" not in data and "lines" not in data:
            raise Error("invalid_script", 422, detail="line requires text")
        beats.append(_normalize_beat(data, fps))
    return beats


def _expand_shots(shots: Sequence[Any], fps: float, default_frames: int) -> list[dict[str, Any]]:
    beats: list[dict[str, Any]] = []
    offset = 0.0
    for _index, shot in enumerate(shots):
        if not isinstance(shot, Mapping):
            raise Error("invalid_script", 422, detail="shots entries must be objects")
        shot_frames = _as_float(shot.get("frame_count") or shot.get("frames")) or float(default_frames)
        raw_beats = shot.get("beats")
        raw_lines = shot.get("lines")
        if raw_beats is None and raw_lines is None:
            continue
        local = (
            [_normalize_beat(item, fps) for item in raw_beats]
            if raw_beats is not None
            else beats_from_lines(raw_lines or [], fps)
        )
        local_offset = _as_float(shot.get("offset_frames"))
        if local_offset is None:
            local_offset = offset
        shot_id = shot.get("shot_id") or shot.get("id")
        for beat in local:
            beat = dict(beat)
            if beat.get("start_frame") is not None:
                beat["start_frame"] = float(beat["start_frame"]) + local_offset
            if beat.get("end_frame") is not None:
                beat["end_frame"] = float(beat["end_frame"]) + local_offset
            beat["_shot_id"] = shot_id
            beat["_offset_frames"] = local_offset
            beat["_segment_frames"] = shot_frames
            beats.append(beat)
        offset = local_offset + shot_frames
    return beats


def beats_from_script(script: Any, fps: float, default_frames: int = 294) -> list[dict[str, Any]]:
    if script is None:
        return []
    if isinstance(script, Mapping):
        if "shots" in script and isinstance(script["shots"], Sequence):
            return _expand_shots(script["shots"], fps, default_frames)
        if "beats" in script and isinstance(script["beats"], Sequence):
            return [_normalize_beat(item, fps) for item in script["beats"] if isinstance(item, Mapping)]
        if "lines" in script and isinstance(script["lines"], Sequence):
            return beats_from_lines(script["lines"], fps)
        if "storyboard" in script and isinstance(script["storyboard"], Mapping):
            return beats_from_script(script["storyboard"], fps, default_frames)
        raise Error(
            "invalid_script",
            422,
            detail="script object requires beats, lines, shots or storyboard",
        )
    if isinstance(script, Sequence) and not isinstance(script, (str, bytes)):
        items = list(script)
        if items and all(isinstance(item, Mapping) for item in items):
            if any("beats" in item or "lines" in item for item in items) and not any(
                "start_frame" in item or "start_sec" in item for item in items
            ):
                return _expand_shots(items, fps, default_frames)
            return [_normalize_beat(item, fps) for item in items]
    raise Error("invalid_script", 422, detail="unsupported script payload")


def load_beats_from_db(db, ep_row, series, fps: float) -> list[dict[str, Any]]:
    frame_count = int(series["frame_count"] or 294)
    shots = db.execute(
        "SELECT rowid,* FROM shot WHERE episode_id=? ORDER BY rowid", (ep_row["id"],)
    ).fetchall()
    beats: list[dict[str, Any]] = []
    offset = 0.0
    for _index, shot in enumerate(shots):
        raw = shot["storyboard_json"]
        if not raw:
            offset += frame_count
            continue
        try:
            data = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError) as exc:
            raise Error("invalid_script", 422, shot_id=shot["id"], detail=str(exc)) from exc
        local = beats_from_script(data, fps, frame_count)
        if not local:
            offset += frame_count
            continue
        shot_frames = float(frame_count)
        # If storyboard frames are already larger than one shot, keep its own span.
        max_end = max(
            float(b.get("end_frame") or 0)
            for b in local
            if b.get("end_frame") is not None
        ) if any(b.get("end_frame") is not None for b in local) else shot_frames
        shot_frames = max(shot_frames, max_end)
        base_offset = offset
        for beat in local:
            beat = dict(beat)
            internal_offset = float(beat.get("_offset_frames") or 0.0)
            for key in ("start_frame", "end_frame"):
                if beat.get(key) is not None:
                    beat[key] = float(beat[key]) + base_offset
            beat.setdefault("_shot_id", shot["id"])
            beat["_shot_id"] = shot["id"]
            beat["_offset_frames"] = internal_offset + base_offset
            beat.setdefault("_segment_frames", shot_frames)
            beats.append(beat)
        offset = base_offset + shot_frames
    return beats


def resolve_beats(
    db,
    ep_row,
    series,
    fps: float,
    *,
    beats: Sequence[Mapping[str, Any]] | None = None,
    lines: Sequence[Mapping[str, Any]] | None = None,
    script: Any = None,
) -> tuple[list[dict[str, Any]], str]:
    default_frames = int(series["frame_count"] or 294)
    if beats:
        return [
            _normalize_beat(item, fps)
            for item in beats
            if isinstance(item, Mapping)
        ], "request.beats"
    if lines:
        return beats_from_lines(lines, fps), "request.lines"
    if script is not None:
        return beats_from_script(script, fps, default_frames), "request.script"
    loaded = load_beats_from_db(db, ep_row, series, fps)
    return loaded, "storyboard" if loaded else "none"


def _reindex(cues: Sequence[SubtitleCue]) -> list[SubtitleCue]:
    result: list[SubtitleCue] = []
    for position, cue in enumerate(sorted(cues, key=lambda c: (c.start_sec, c.end_sec, c.index))):
        meta = dict(cue.meta)
        meta.setdefault("script_index", cue.index)
        result.append(
            SubtitleCue(
                index=position,
                start_sec=cue.start_sec,
                end_sec=cue.end_sec,
                text=cue.text,
                segment_id=cue.segment_id,
                speaker=cue.speaker,
                meta=meta,
            )
        )
    return result


def build_script_cues(
    db,
    settings,
    ep_row,
    cut_row,
    *,
    beats: Sequence[Mapping[str, Any]] | None = None,
    lines: Sequence[Mapping[str, Any]] | None = None,
    script: Any = None,
    fps: float | None = None,
    retime: bool = True,
    snap_to_frame: bool = False,
    target_sentences: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Compute subtitle cues from script/storyboard, retimed to the cut."""

    series = series_row(db, ep_row["series_id"])
    frame_rate = float(fps or series["fps"] or 24.0)
    if frame_rate <= 0:
        raise Error("invalid_script", 422, detail="fps must be > 0")
    frame_count = int(series["frame_count"] or 294)
    raw_beats, origin = resolve_beats(
        db, ep_row, series, frame_rate, beats=beats, lines=lines, script=script
    )
    target_norms = {
        normalize_text(item) for item in (target_sentences or []) if normalize_text(item)
    }
    timeline = None
    timeline_meta: dict[str, Any] = {}
    clip_infos: list[dict[str, Any]] = []
    total_duration = None
    render_ids = parse_render_ids(cut_row["render_ids_json"]) if cut_row is not None else []
    render_shots: dict[str, str | None] = {}
    if cut_row is not None and render_ids:
        for rid in render_ids:
            render = db.execute(
                "SELECT id,shot_id FROM render WHERE id=?", (rid,)
            ).fetchone()
            render_shots[rid] = render["shot_id"] if render is not None else None
    if not raw_beats:
        return {
            "cues": [],
            "windows": [],
            "timeline": None,
            "timeline_meta": {},
            "clip_infos": [],
            "fps": frame_rate,
            "total_duration_sec": 0.0,
            "render_ids": render_ids,
            "beats_origin": origin,
            "beats_count": 0,
        }
    try:
        windows = sentence_windows(raw_beats, fps=frame_rate)
    except TimelineError as exc:
        raise Error("invalid_script", 422, detail=str(exc)) from exc

    cues: list[SubtitleCue] = []
    for window in windows:
        if window.text is None or not str(window.text).strip():
            continue
        beat = raw_beats[window.beat_index] if window.beat_index < len(raw_beats) else {}
        local_start = float(window.start_frame)
        local_end = float(window.end_frame)
        segment_id: str | None = None
        explicit = beat.get("render_id") or beat.get("segment_id")
        shot_id = beat.get("_shot_id") or beat.get("shot_id")
        if explicit:
            segment_id = str(explicit)
        elif shot_id is not None:
            candidates = [rid for rid in render_ids if render_shots.get(rid) == str(shot_id)]
            if candidates:
                segment_id = candidates[0]
            offset = float(beat.get("_offset_frames") or 0.0)
            local_start -= offset
            local_end -= offset
        elif len(render_ids) == 1:
            segment_id = render_ids[0]
        elif len(render_ids) > 1:
            segment_frames = float(beat.get("_segment_frames") or frame_count or 294)
            if segment_frames <= 0:
                segment_frames = float(frame_count or 294)
            seg_index = int(window.start_frame // segment_frames)
            seg_index = max(0, min(seg_index, len(render_ids) - 1))
            segment_id = render_ids[seg_index]
            offset = seg_index * segment_frames
            local_start -= offset
            local_end -= offset
        if local_start < 0:
            local_start = 0.0
        if local_end <= local_start:
            local_end = local_start + 1.0
        start_sec = local_start / frame_rate
        end_sec = local_end / frame_rate
        if end_sec <= start_sec:
            end_sec = start_sec + 1.0 / frame_rate
        meta: dict[str, Any] = {}
        text = str(window.text).strip()
        is_target = bool(
            beat.get("target")
            or beat.get("is_target")
            or str(beat.get("role", "")).lower() == "target"
            or (target_norms and normalize_text(text) in target_norms)
        )
        if is_target:
            meta["target"] = True
        if beat.get("expected_count") is not None:
            meta["expected_count"] = beat.get("expected_count")
        for key in (
            "text_zh",
            "zh",
            "gloss",
            "translation",
            "translation_zh",
            "meaning",
            "meaning_zh",
            "chinese",
        ):
            gloss = beat.get(key)
            if isinstance(gloss, str) and gloss.strip():
                meta["gloss"] = gloss.strip()
                break
        try:
            cues.append(
                SubtitleCue(
                    index=len(cues),
                    start_sec=start_sec,
                    end_sec=end_sec,
                    text=text,
                    segment_id=segment_id,
                    speaker=window.speaker,
                    meta=meta,
                )
            )
        except TimelineError as exc:
            raise Error("invalid_script", 422, detail=str(exc)) from exc

    if cut_row is not None and render_ids:
        timeline, clip_infos, timeline_meta = build_cut_timeline(
            db, settings, ep_row, cut_row
        )
        total_duration = timeline.total_duration_sec
        if retime:
            try:
                cues = retime_subtitles(cues, timeline, snap_to_frame=snap_to_frame)
            except TimelineError as exc:
                raise Error("invalid_timeline", 422, detail=str(exc)) from exc
    cues = _reindex(cues)
    return {
        "cues": cues,
        "windows": [w.to_dict() for w in windows],
        "timeline": timeline,
        "timeline_meta": timeline_meta,
        "clip_infos": clip_infos,
        "fps": frame_rate,
        "total_duration_sec": total_duration,
        "render_ids": render_ids,
        "beats_origin": origin,
        "beats_count": len(raw_beats),
    }
