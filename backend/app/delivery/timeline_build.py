"""Build audio.timeline objects and resolve media paths from a cut."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..audio.contracts import TrackRef
from ..audio.timeline import (
    BookendTemplate,
    Clip,
    Overlay,
    Timeline,
    TimelineError,
    Transition,
    VideoEffects,
    is_path_within_roots,
)
from ..core.errors import Error
from .repo import (
    col,
    parse_render_ids,
    parse_timeline,
    series_row,
    tracks_from_row,
)
from .storage import episode_dir, safe_segment


def _clip_edits(timeline_data: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    raw = timeline_data.get("clips") if timeline_data else None
    if isinstance(raw, Mapping):
        return {str(key): dict(value) for key, value in raw.items() if isinstance(value, Mapping)}
    if isinstance(raw, list):
        result: dict[str, dict[str, Any]] = {}
        for item in raw:
            if isinstance(item, Mapping) and item.get("render_id"):
                data = dict(item)
                rid = str(data.pop("render_id"))
                result[rid] = data
        return result
    return {}


def _parse_transitions(timeline_data: Mapping[str, Any]) -> tuple[Transition, ...]:
    raw = timeline_data.get("transitions") if timeline_data else None
    if not raw:
        return ()
    if not isinstance(raw, list):
        raise Error("invalid_timeline", 422, detail="transitions must be a list")
    try:
        parsed: list[Transition] = []
        for item in raw:
            if not isinstance(item, Mapping):
                raise TimelineError("transition entries must be objects")
            parsed.append(Transition.from_dict(item))
        return tuple(parsed)
    except TimelineError as exc:
        raise Error("invalid_timeline", 422, detail=str(exc)) from exc


def _parse_overlays(timeline_data: Mapping[str, Any]) -> tuple[Overlay, ...]:
    raw = timeline_data.get("overlays") if timeline_data else None
    if not raw:
        return ()
    if not isinstance(raw, list):
        raise Error("invalid_timeline", 422, detail="overlays must be a list")
    try:
        parsed: list[Overlay] = []
        for item in raw:
            if not isinstance(item, Mapping):
                raise TimelineError("overlay entries must be objects")
            parsed.append(Overlay.from_dict(item))
        return tuple(parsed)
    except TimelineError as exc:
        raise Error("invalid_timeline", 422, detail=str(exc)) from exc


def _parse_video_effects(timeline_data: Mapping[str, Any]) -> VideoEffects | None:
    raw = timeline_data.get("video_effects") if timeline_data else None
    if not raw:
        return None
    if not isinstance(raw, Mapping):
        raise Error("invalid_timeline", 422, detail="video_effects must be an object")
    try:
        effects = VideoEffects.from_dict(raw)
    except TimelineError as exc:
        raise Error("invalid_timeline", 422, detail=str(exc)) from exc
    return None if effects.is_noop else effects


def _validate_effects_paths(
    effects: VideoEffects | None, data_root_path: Path, *, render_id: str | None = None
) -> None:
    if effects is None or effects.lut is None:
        return
    lut = effects.lut
    try:
        resolved_lut = Path(lut.path).expanduser().resolve()
    except OSError as exc:
        raise Error("invalid_path", 422, path=lut.path, reason=str(exc)) from exc
    if not is_path_within_roots(str(resolved_lut), [str(data_root_path)]):
        details: dict[str, Any] = {
            "path": lut.path,
            "reason": "lut path must resolve inside data_root",
        }
        if render_id is not None:
            details["render_id"] = render_id
            details["scope"] = "clip"
        raise Error("invalid_path", 422, **details)


def _validate_overlay_entry(
    overlay: Overlay,
    data_root_path: Path,
    width: int,
    height: int,
    *,
    render_id: str | None = None,
) -> None:
    try:
        resolved_overlay = Path(overlay.path).expanduser().resolve()
    except OSError as exc:
        raise Error("invalid_path", 422, path=overlay.path, reason=str(exc)) from exc
    if not is_path_within_roots(str(resolved_overlay), [str(data_root_path)]):
        details: dict[str, Any] = {
            "path": overlay.path,
            "reason": "overlay path must resolve inside data_root",
        }
        if render_id is not None:
            details["render_id"] = render_id
            details["scope"] = "clip"
        raise Error("invalid_path", 422, **details)
    if overlay.x_px is not None and overlay.x_px >= width:
        raise Error(
            "invalid_timeline",
            422,
            detail=f"overlay x_px={overlay.x_px} is outside frame width {width}",
            **({"render_id": render_id} if render_id else {}),
        )
    if overlay.y_px is not None and overlay.y_px >= height:
        raise Error(
            "invalid_timeline",
            422,
            detail=f"overlay y_px={overlay.y_px} is outside frame height {height}",
            **({"render_id": render_id} if render_id else {}),
        )


def _parse_clip_effects(
    edit: Mapping[str, Any],
    render_id: str,
    data_root_path: Path,
    width: int,
    height: int,
) -> tuple[VideoEffects | None, tuple[Overlay, ...]]:
    raw_effects = edit.get("video_effects")
    effects: VideoEffects | None = None
    if raw_effects:
        if not isinstance(raw_effects, Mapping):
            raise Error(
                "invalid_timeline",
                422,
                render_id=render_id,
                detail="clip video_effects must be an object",
            )
        try:
            parsed = VideoEffects.from_dict(raw_effects)
        except TimelineError as exc:
            raise Error(
                "invalid_timeline", 422, render_id=render_id, detail=str(exc)
            ) from exc
        if parsed.stabilize is not None:
            raise Error(
                "clip_stabilize_unsupported",
                422,
                render_id=render_id,
                field="clips.video_effects.stabilize",
                detail=(
                    "per-clip video_effects.stabilize is not supported; "
                    "apply stabilize globally via timeline video_effects.stabilize"
                ),
            )
        effects = None if parsed.is_noop else parsed
        _validate_effects_paths(effects, data_root_path, render_id=render_id)
    raw_overlays = edit.get("overlays")
    overlays: list[Overlay] = []
    if raw_overlays:
        if not isinstance(raw_overlays, list):
            raise Error(
                "invalid_timeline",
                422,
                render_id=render_id,
                detail="clip overlays must be a list",
            )
        for item in raw_overlays:
            if not isinstance(item, Mapping):
                raise Error(
                    "invalid_timeline",
                    422,
                    render_id=render_id,
                    detail="clip overlay entries must be objects",
                )
            try:
                overlay = Overlay.from_dict(item)
            except TimelineError as exc:
                raise Error(
                    "invalid_timeline", 422, render_id=render_id, detail=str(exc)
                ) from exc
            _validate_overlay_entry(
                overlay, data_root_path, width, height, render_id=render_id
            )
            overlays.append(overlay)
    return effects, tuple(overlays)


def build_cut_timeline(
    db,
    settings,
    episode_row,
    cut_row,
    *,
    include_bookends: bool = True,
) -> tuple[Timeline, list[dict[str, Any]], dict[str, Any]]:
    """Construct an ``audio.timeline.Timeline`` for a cut.

    Missing render rows/paths fall back to a deterministic placeholder path
    under ``data_root`` so plan generation still works without real media.
    """

    episode_id = episode_row["id"]
    series_id = episode_row["series_id"]
    series = series_row(db, series_id)
    fps = float(col(series, "fps", 24.0) or 24.0)
    if fps <= 0:
        fps = 24.0
    frame_count = int(col(series, "frame_count", 294) or 294)
    if frame_count < 1:
        frame_count = 294
    data_root_path = Path(settings.data_root).resolve()
    width = int(col(series, "width", 1376) or 1376)
    height = int(col(series, "height", 768) or 768)
    root_dir = episode_dir(settings.data_root, series_id, episode_id)
    render_ids = parse_render_ids(cut_row["render_ids_json"])
    timeline_data = parse_timeline(col(cut_row, "timeline_json"))
    edits = _clip_edits(timeline_data)

    clips: list[Clip] = []
    clip_infos: list[dict[str, Any]] = []
    for rid in render_ids:
        edit = edits.get(rid, {})
        render = db.execute(
            "SELECT id,shot_id,version,path,status FROM render WHERE id=?", (rid,)
        ).fetchone()
        render_path = col(render, "path")
        if render_path:
            path = str(render_path)
            placeholder = False
        else:
            path = str((root_dir / "clips" / f"{safe_segment(rid)}.mp4").resolve())
            placeholder = True
        total_frames = int(edit.get("total_frames") or frame_count)
        has_audio = edit.get("has_audio")
        if has_audio is None:
            has_audio = True
        clip_effects, clip_overlays = _parse_clip_effects(
            edit, rid, data_root_path, width, height
        )
        try:
            clip = Clip(
                render_id=rid,
                path=path,
                total_frames=total_frames,
                fps=fps,
                trim_head_frames=int(edit.get("trim_head_frames", 0) or 0),
                trim_tail_frames=int(edit.get("trim_tail_frames", 0) or 0),
                fade_in_frames=int(edit.get("fade_in_frames", 0) or 0),
                fade_out_frames=int(edit.get("fade_out_frames", 0) or 0),
                has_audio=bool(has_audio),
                volume_db=float(edit.get("volume_db", 0.0) or 0.0),
                speed=float(edit.get("speed", 1.0) or 1.0),
                preserve_pitch=bool(edit.get("preserve_pitch", True)),
                video_effects=clip_effects,
                overlays=clip_overlays,
            )
        except TimelineError as exc:
            raise Error(
                "invalid_timeline", 422, render_id=rid, detail=str(exc)
            ) from exc
        clips.append(clip)
        info = clip.to_dict()
        info.update(
            {
                "shot_id": col(render, "shot_id"),
                "render_version": col(render, "version"),
                "render_status": col(render, "status"),
                "placeholder": placeholder,
                "source_path_exists": Path(path).is_file(),
                "duration_sec": clip.duration_sec,
                "source_start_sec": clip.source_start_sec,
                "source_end_sec": clip.source_end_sec,
                "effective_frames": clip.effective_frames,
            }
        )
        clip_infos.append(info)

    if not clips:
        raise Error("empty_cut", 422, cut_id=cut_row["id"])

    intro = outro = None
    if include_bookends:
        for kind in ("intro", "outro"):
            data = timeline_data.get(kind)
            if not data:
                continue
            try:
                template = BookendTemplate.from_dict(data)
            except TimelineError as exc:
                raise Error("invalid_timeline", 422, detail=str(exc)) from exc
            if kind == "intro":
                intro = template
            else:
                outro = template
            book_info = template.to_dict()
            book_info.update(
                {
                    "placeholder": not Path(template.path).is_file(),
                    "source_path_exists": Path(template.path).is_file(),
                    "duration_sec": template.duration_sec,
                }
            )
            clip_infos.insert(0 if kind == "intro" else len(clip_infos), book_info)

    transitions = _parse_transitions(timeline_data)
    overlays = _parse_overlays(timeline_data)
    video_effects = _parse_video_effects(timeline_data)
    if video_effects is not None and video_effects.lut is not None:
        _validate_effects_paths(video_effects, data_root_path)
    for overlay in overlays:
        _validate_overlay_entry(overlay, data_root_path, width, height)
    try:
        timeline = Timeline(
            clips=tuple(clips),
            fps=fps,
            intro=intro,
            outro=outro,
            transitions=transitions,
            overlays=overlays,
            video_effects=video_effects,
        )
    except TimelineError as exc:
        raise Error("invalid_timeline", 422, detail=str(exc)) from exc
    try:
        timeline.effective_overlays()
    except TimelineError as exc:
        raise Error("invalid_timeline", 422, detail=str(exc)) from exc
    return timeline, clip_infos, timeline_data


def asset_to_dict(row) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "id": row["id"],
        "type": col(row, "type"),
        "version": col(row, "version"),
        "path": col(row, "path"),
        "license_status": col(row, "license_status"),
        "status": col(row, "status"),
        "voice_id": col(row, "voice_id"),
    }


def resolve_track_path(db, settings, episode_row, ref: TrackRef) -> dict[str, Any]:
    episode_id = episode_row["id"]
    series_id = episode_row["series_id"]
    asset = db.execute(
        "SELECT id,type,version,path,license_status,status,voice_id FROM audio_asset WHERE id=?",
        (ref.asset_id,),
    ).fetchone()
    if ref.path:
        path = ref.path
        source = "track"
    elif asset is not None and col(asset, "path"):
        path = str(asset["path"])
        source = "audio_asset"
    else:
        audio_dir = episode_dir(settings.data_root, series_id, episode_id) / "audio" / "sources"
        path = str(
            (
                audio_dir
                / f"{safe_segment(ref.type.value)}_{safe_segment(ref.asset_id)}_v{safe_segment(ref.version)}.wav"
            ).resolve()
        )
        source = "placeholder"
    return {
        "track": ref.to_dict(),
        "track_type": ref.type.value,
        "asset_id": ref.asset_id,
        "version": ref.version,
        "path": path,
        "path_source": source,
        "placeholder": source == "placeholder",
        "path_exists": Path(path).is_file(),
        "asset": asset_to_dict(asset),
    }


def resolve_cut_tracks(db, settings, episode_row, cut_row) -> tuple[Any, list[dict[str, Any]]]:
    tracks = tracks_from_row(cut_row["tracks_json"])
    resolved = [resolve_track_path(db, settings, episode_row, ref) for ref in tracks]
    return tracks, resolved
