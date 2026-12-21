"""DaVinci Resolve export pack: FCPXML / EDL with readback validation.

The response carries a truthful ``resolve_bridge`` block from
:mod:`app.delivery.resolve_bridge` (availability ``available`` /
``available_needs_resolve`` plus the latest ``resolve_bridge_receipt`` artifact
when ``POST /episodes/{ep}/resolve-bridge`` has pushed the export to Resolve).
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ..core.errors import Error
from .repo import (
    artifact_row_to_dict,
    artifact_url,
    col,
    cut_stale_state,
    insert_artifact,
    list_artifact_rows,
    new_id,
    next_artifact_version,
    series_row,
)
from .resolve_bridge import resolve_bridge_block
from .storage import (
    atomic_write_text,
    file_info,
    now_iso,
    output_root,
    safe_segment,
    sha256_text,
)
from .timeline_build import build_cut_timeline, resolve_cut_tracks

_FCPXML_TIME_RE = re.compile(r"^(0s|\d+/\d+s)$")
_EDL_EVENT_RE = re.compile(
    r"^(\d{3})\s+(\S+)\s+([VA]\S*)\s+C\s+"
    r"(\d{2}:\d{2}:\d{2}:\d{2})\s+(\d{2}:\d{2}:\d{2}:\d{2})\s+"
    r"(\d{2}:\d{2}:\d{2}:\d{2})\s+(\d{2}:\d{2}:\d{2}:\d{2})\s*$"
)
_EDL_TC_RE = re.compile(r"^\d{2}:\d{2}:\d{2}:\d{2}$")


def _fps_fraction(fps: float) -> Fraction:
    return Fraction(float(fps)).limit_denominator(100000)


def _frames_time(frames: int, fps: float) -> str:
    frames = int(frames)
    if frames == 0:
        return "0s"
    frac = _fps_fraction(fps)
    return f"{frames * frac.denominator}/{frac.numerator}s"


def _frame_duration(fps: float) -> str:
    frac = _fps_fraction(fps)
    return f"{frac.denominator}/{frac.numerator}s"


def _file_uri(path: str) -> str:
    text = str(path)
    if re.match(r"^[A-Za-z]:[\\/]", text):
        normalized = text.replace("\\", "/")
        return "file:///" + quote(normalized, safe="/:")
    if text.startswith("/"):
        return "file://" + quote(text, safe="/:")
    return quote(text, safe="/:")


def _edl_tc(frames: int, fps: float) -> str:
    rate = max(1, round(fps))
    frames = max(0, int(frames))
    total_seconds, ff = divmod(frames, rate)
    hours, rem = divmod(total_seconds, 3600)
    minutes, seconds = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}:{ff:02d}"


def build_export_context(db, settings, ep_row, cut_row) -> dict[str, Any]:
    series = series_row(db, ep_row["series_id"])
    timeline, clip_infos, _ = build_cut_timeline(db, settings, ep_row, cut_row)
    tracks, resolved_tracks = resolve_cut_tracks(db, settings, ep_row, cut_row)
    fps = float(timeline.fps)
    entries: list[dict[str, Any]] = []
    effects_not_exported: list[str] = []
    if any(abs(clip.speed - 1.0) > 1e-9 for clip in timeline.clips):
        effects_not_exported.append("speed")
    if any(transition.type != "cut" for transition in timeline.transitions):
        effects_not_exported.append("transitions")
    if timeline.overlays:
        effects_not_exported.append("overlays")
    if timeline.video_effects is not None and not timeline.video_effects.is_noop:
        effects_not_exported.append("video_effects")
    # FCPXML/EDL export intentionally stays on an approximate hard-cut 1x
    # layout: sequential offsets and source effective frames.  Speed changes,
    # xfade transitions, overlays and finishing effects are NOT represented in
    # the NLE export; consumers get an explicit ``effects_not_exported`` list.
    cursor = 0
    if timeline.intro is not None:
        intro_frames = round(timeline.intro.duration_sec * fps)
        entries.append(
            {
                "kind": "bookend",
                "bookend_kind": "intro",
                "name": "intro",
                "render_id": "intro",
                "path": timeline.intro.path,
                "start_frames": 0,
                "source_duration_frames": intro_frames,
                "effective_frames": intro_frames,
                "offset_frames": cursor,
                "has_audio": timeline.intro.has_audio,
            }
        )
        cursor += intro_frames
    for clip in timeline.clips:
        entry = {
            "kind": "clip",
            "name": clip.render_id,
            "render_id": clip.render_id,
            "path": clip.path,
            "start_frames": clip.source_start_frame,
            "source_duration_frames": clip.total_frames,
            "effective_frames": clip.effective_frames,
            "offset_frames": cursor,
            "has_audio": clip.has_audio,
        }
        if clip.speed != 1.0:
            entry["configured_speed"] = clip.speed
            entry["exported_speed"] = 1.0
        entries.append(entry)
        cursor += clip.effective_frames
    if timeline.outro is not None:
        outro_frames = round(timeline.outro.duration_sec * fps)
        entries.append(
            {
                "kind": "bookend",
                "bookend_kind": "outro",
                "name": "outro",
                "render_id": "outro",
                "path": timeline.outro.path,
                "start_frames": 0,
                "source_duration_frames": outro_frames,
                "effective_frames": outro_frames,
                "offset_frames": cursor,
                "has_audio": timeline.outro.has_audio,
            }
        )
        cursor += outro_frames
    total_frames = cursor
    width = int(col(series, "width", 1376) or 1376)
    height = int(col(series, "height", 768) or 768)
    return {
        "timeline": timeline,
        "clip_infos": clip_infos,
        "tracks": tracks,
        "resolved_tracks": resolved_tracks,
        "entries": entries,
        "fps": fps,
        "total_frames": total_frames,
        "total_duration_sec": total_frames / fps if fps else 0.0,
        "effects_not_exported": effects_not_exported,
        "export_layout": (
            "approximate_hard_cut_1x" if effects_not_exported else "source_hard_cut"
        ),
        "width": width,
        "height": height,
        "series": series,
    }


def render_fcpxml(ctx: dict[str, Any], ep_row, cut_row) -> str:
    fps = ctx["fps"]
    total_frames = ctx["total_frames"]
    root = ET.Element("fcpxml", {"version": "1.11"})
    resources = ET.SubElement(root, "resources")
    ET.SubElement(
        resources,
        "format",
        {
            "id": "r1",
            "name": "FFVideoFormatRateUndefined",
            "frameDuration": _frame_duration(fps),
            "width": str(ctx["width"]),
            "height": str(ctx["height"]),
        },
    )
    next_ref = 2
    entry_refs: list[str] = []
    for entry in ctx["entries"]:
        ref = f"r{next_ref}"
        next_ref += 1
        entry_refs.append(ref)
        asset = ET.SubElement(
            resources,
            "asset",
            {
                "id": ref,
                "name": entry["name"],
                "start": "0s",
                "duration": _frames_time(entry["source_duration_frames"], fps),
                "hasVideo": "1",
                "hasAudio": "1" if entry["has_audio"] else "0",
                "format": "r1",
            },
        )
        ET.SubElement(
            asset,
            "media-rep",
            {"kind": "original-media", "src": _file_uri(entry["path"])},
        )
    audio_refs: list[tuple[str, str]] = []
    for track in ctx["resolved_tracks"]:
        ref = f"r{next_ref}"
        next_ref += 1
        name = f"{track['track_type']}:{track['asset_id']}:v{track['version']}"
        audio_refs.append((ref, name))
        asset = ET.SubElement(
            resources,
            "asset",
            {
                "id": ref,
                "name": name,
                "start": "0s",
                "duration": _frames_time(total_frames, fps),
                "hasVideo": "0",
                "hasAudio": "1",
            },
        )
        ET.SubElement(
            asset,
            "media-rep",
            {"kind": "original-media", "src": _file_uri(track["path"])},
        )
    library = ET.SubElement(root, "library")
    event = ET.SubElement(library, "event", {"name": safe_segment(ep_row["id"])})
    project = ET.SubElement(
        event,
        "project",
        {"name": f"{safe_segment(ep_row['id'])}_cut_{safe_segment(cut_row['id'])}_v{cut_row['version']}"},
    )
    sequence = ET.SubElement(
        project,
        "sequence",
        {
            "format": "r1",
            "duration": _frames_time(total_frames, fps),
            "tcStart": "0s",
            "tcFormat": "NDF",
            "audioLayout": "stereo",
            "audioRate": "48k",
        },
    )
    spine = ET.SubElement(sequence, "spine")
    first_clip = None
    for entry, ref in zip(ctx["entries"], entry_refs, strict=False):
        element = ET.SubElement(
            spine,
            "asset-clip",
            {
                "ref": ref,
                "offset": _frames_time(entry["offset_frames"], fps),
                "name": entry["name"],
                "start": _frames_time(entry["start_frames"], fps),
                "duration": _frames_time(entry["effective_frames"], fps),
                "tcFormat": "NDF",
            },
        )
        if first_clip is None:
            first_clip = element
    parent = first_clip if first_clip is not None else spine
    for ref, name in audio_refs:
        ET.SubElement(
            parent,
            "asset-clip",
            {
                "ref": ref,
                "lane": "-1",
                "offset": "0s",
                "start": "0s",
                "duration": _frames_time(total_frames, fps),
                "name": name,
                "tcFormat": "NDF",
            },
        )
    ET.indent(root, space="  ")
    body = ET.tostring(root, encoding="unicode")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + body + "\n"


def validate_fcpxml(text: str, ctx: dict[str, Any]) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def add(name: str, passed: bool, detail: Any = None):
        checks.append({"name": name, "passed": bool(passed), "detail": detail})

    try:
        root = ET.fromstring(text)
        parsed = True
    except ET.ParseError as exc:
        root = None
        parsed = False
        add("xml_parse", False, str(exc))
    if parsed:
        add("xml_parse", True)
        add("root_fcpxml", root.tag == "fcpxml", root.tag)
        add("version_attribute", bool(root.get("version")), root.get("version"))
        resources = root.find("resources")
        fmt = resources.find("format") if resources is not None else None
        add(
            "resources_format",
            fmt is not None
            and bool(fmt.get("frameDuration"))
            and bool(fmt.get("width"))
            and bool(fmt.get("height")),
            fmt.attrib if fmt is not None else None,
        )
        assets = {
            asset.get("id")
            for asset in (resources.findall("asset") if resources is not None else [])
        }
        sequence = root.find("./library/event/project/sequence")
        add("sequence_present", sequence is not None)
        if sequence is not None:
            expected_duration = _frames_time(ctx["total_frames"], ctx["fps"])
            actual_duration = sequence.get("duration")
            add(
                "sequence_duration_matches",
                actual_duration == expected_duration,
                {"expected": expected_duration, "actual": actual_duration},
            )
            add(
                "sequence_duration_format",
                bool(actual_duration and _FCPXML_TIME_RE.match(actual_duration)),
                actual_duration,
            )
            spine = sequence.find("spine")
            main_clips = spine.findall("asset-clip") if spine is not None else []
            audio_lanes = [
                nested
                for clip in main_clips
                for nested in clip.findall("asset-clip")
                if nested.get("lane") == "-1"
            ]
            expected_names = [entry["name"] for entry in ctx["entries"]]
            actual_names = [clip.get("name") for clip in main_clips]
            add(
                "clip_count_matches",
                len(main_clips) == len(ctx["entries"]),
                {"expected": len(ctx["entries"]), "actual": len(main_clips)},
            )
            add(
                "clip_names_match",
                actual_names == expected_names,
                {"expected": expected_names, "actual": actual_names},
            )
            add(
                "audio_lane_count_matches",
                len(audio_lanes) == len(ctx["resolved_tracks"]),
                {
                    "expected": len(ctx["resolved_tracks"]),
                    "actual": len(audio_lanes),
                },
            )
            refs_ok = all(
                clip.get("ref") in assets for clip in [*main_clips, *audio_lanes]
            )
            add("clip_refs_resolve", refs_ok)
            times = []
            for clip in main_clips:
                times.extend(
                    [clip.get("offset"), clip.get("start"), clip.get("duration")]
                )
            time_ok = all(t and _FCPXML_TIME_RE.match(t) for t in times)
            add("time_values_parse", time_ok)
            media_reps = (
                resources.findall("./asset/media-rep")
                if resources is not None
                else []
            )
            add(
                "media_links_present",
                len(media_reps) >= len(ctx["entries"])
                and all((rep.get("src") or "").startswith("file://") for rep in media_reps),
                len(media_reps),
            )
    passed = all(check["passed"] for check in checks)
    return {"passed": passed, "checks": checks, "format": "fcpxml"}


def render_edl(ctx: dict[str, Any], ep_row, cut_row) -> str:
    fps = ctx["fps"]
    header = [
        f"TITLE: {safe_segment(ep_row['id'])}_CUT_{safe_segment(cut_row['id'])}_V{cut_row['version']}",
        "FCM: NON-DROP FRAME",
        f"* TELA EPISODE: {ep_row['id']}",
        f"* TELA CUT ID: {cut_row['id']}",
        f"* TELA CUT VERSION: {cut_row['version']}",
        f"* TELA FPS: {fps}",
        f"* TELA TOTAL FRAMES: {ctx['total_frames']}",
        "",
    ]
    lines = list(header)
    for index, entry in enumerate(ctx["entries"], start=1):
        src_in = _edl_tc(entry["start_frames"], fps)
        src_out = _edl_tc(
            entry["start_frames"] + entry["effective_frames"], fps
        )
        rec_in = _edl_tc(entry["offset_frames"], fps)
        rec_out = _edl_tc(entry["offset_frames"] + entry["effective_frames"], fps)
        lines.append(
            f"{index:03d}  AX       V     C        {src_in} {src_out} {rec_in} {rec_out}"
        )
        lines.append(f"* FROM CLIP NAME: {entry['name']}")
        lines.append(f"* SOURCE FILE: {entry['path']}")
    for track in ctx["resolved_tracks"]:
        lines.append(
            f"* AUDIO TRACK: {track['track_type']} asset={track['asset_id']} "
            f"v{track['version']} path={track['path']}"
        )
    return "\n".join(lines) + "\n"


def validate_edl(text: str, ctx: dict[str, Any]) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def add(name: str, passed: bool, detail: Any = None):
        checks.append({"name": name, "passed": bool(passed), "detail": detail})

    lines = [line.rstrip("\n") for line in text.splitlines()]
    add("title_present", any(line.startswith("TITLE:") for line in lines))
    add(
        "fcm_non_drop_frame",
        any(line.strip() == "FCM: NON-DROP FRAME" for line in lines),
    )
    events = []
    names = []
    last_event_by_index: dict[str, int] = {}
    for line in lines:
        match = _EDL_EVENT_RE.match(line.strip())
        if match:
            events.append(match.groups())
            last_event_by_index[match.group(1)] = len(events) - 1
        elif line.startswith("* FROM CLIP NAME:"):
            names.append(line.split(":", 1)[1].strip())
    add(
        "event_count_matches",
        len(events) == len(ctx["entries"]),
        {"expected": len(ctx["entries"]), "actual": len(events)},
    )
    expected_names = [entry["name"] for entry in ctx["entries"]]
    add(
        "clip_names_match",
        names == expected_names,
        {"expected": expected_names, "actual": names},
    )
    fps = ctx["fps"]
    time_ok = True
    continuity = True
    previous_out = "00:00:00:00"
    for event in events:
        src_in, src_out, rec_in, rec_out = event[3], event[4], event[5], event[6]
        if not all(_EDL_TC_RE.match(tc) for tc in (src_in, src_out, rec_in, rec_out)):
            time_ok = False
        if rec_in != previous_out:
            continuity = False
        previous_out = rec_out
    add("timecodes_parse", time_ok)
    add("record_timecodes_continuous", continuity)
    expected_end = _edl_tc(ctx["total_frames"], fps)
    add(
        "total_duration_matches",
        previous_out == expected_end,
        {"expected": expected_end, "actual": previous_out},
    )
    audio_comment_count = sum(1 for line in lines if line.startswith("* AUDIO TRACK:"))
    add(
        "audio_track_comments_match",
        audio_comment_count == len(ctx["resolved_tracks"]),
        {
            "expected": len(ctx["resolved_tracks"]),
            "actual": audio_comment_count,
        },
    )
    passed = all(check["passed"] for check in checks)
    return {"passed": passed, "checks": checks, "format": "edl"}


def media_and_checksums(ctx: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    media: list[dict[str, Any]] = []
    checksums: dict[str, str] = {}
    for entry in ctx["entries"]:
        info = file_info(entry["path"])
        media.append(
            {
                "kind": "bookend" if entry["kind"] == "bookend" else "clip",
                "name": entry["name"],
                "render_id": entry["render_id"],
                "path": entry["path"],
                "exists": info["exists"],
                "sha256": info["sha256"],
                "size_bytes": info["size_bytes"],
                "duration_frames": entry["source_duration_frames"],
                "effective_frames": entry["effective_frames"],
                "relink_required": not info["exists"],
            }
        )
        if info["exists"]:
            checksums[entry["path"]] = info["sha256"]
    for track in ctx["resolved_tracks"]:
        info = file_info(track["path"])
        media.append(
            {
                "kind": "track",
                "track_type": track["track_type"],
                "name": f"{track['track_type']}:{track['asset_id']}:v{track['version']}",
                "asset_id": track["asset_id"],
                "version": track["version"],
                "path": track["path"],
                "exists": info["exists"],
                "sha256": info["sha256"],
                "size_bytes": info["size_bytes"],
                "relink_required": not info["exists"],
                "path_source": track["path_source"],
            }
        )
        if info["exists"]:
            checksums[track["path"]] = info["sha256"]
    return media, checksums


def verify_media_integrity(
    ctx: dict[str, Any], manifest: dict[str, Any] | None
) -> dict[str, Any]:
    """Re-hash every media file of the cut against the checksum manifest."""

    files = (manifest or {}).get("files") or {}
    checked: list[dict[str, Any]] = []
    drifted: list[dict[str, Any]] = []
    for entry in ctx["entries"]:
        path = entry["path"]
        expected = files.get(path)
        info = file_info(path)
        row = {
            "kind": "clip" if entry.get("render_id") else "bookend",
            "name": entry["name"],
            "path": path,
            "exists": info["exists"],
            "expected_sha256": expected,
            "actual_sha256": info["sha256"],
            "matches": bool(expected) and info["exists"] and info["sha256"] == expected,
        }
        checked.append(row)
        if expected and not row["matches"]:
            drifted.append(row)
    for track in ctx["resolved_tracks"]:
        path = track["path"]
        expected = files.get(path)
        info = file_info(path)
        row = {
            "kind": "track",
            "name": f"{track['track_type']}:{track['asset_id']}:v{track['version']}",
            "path": path,
            "exists": info["exists"],
            "expected_sha256": expected,
            "actual_sha256": info["sha256"],
            "matches": bool(expected) and info["exists"] and info["sha256"] == expected,
        }
        checked.append(row)
        if expected and not row["matches"]:
            drifted.append(row)
    missing_expected = [row for row in checked if not row["expected_sha256"] and row["exists"]]
    return {
        "ok": not drifted and not missing_expected,
        "checked": len(checked),
        "drifted": drifted,
        "unlisted": missing_expected,
        "files": checked,
    }


def _find_cached_export(db, episode_id: str, fmt: str, cut_id: str, cut_version: int):
    for row in list_artifact_rows(db, episode_id, kinds=(fmt,)):
        item = artifact_row_to_dict(row)
        metadata = item.get("metadata") or {}
        if metadata.get("cut_id") != cut_id:
            continue
        if int(metadata.get("cut_version") or 0) != int(cut_version):
            continue
        if item.get("path") and Path(item["path"]).is_file():
            return item
    return None


def _artifact_by_id(db, episode_id: str, artifact_id: str | None):
    if not artifact_id:
        return None
    row = db.execute(
        "SELECT * FROM delivery_artifact WHERE id=? AND episode_id=?",
        (artifact_id, episode_id),
    ).fetchone()
    return artifact_row_to_dict(row) if row is not None else None


def resolve_export(
    db,
    settings,
    ep_row,
    cut_row,
    fmt: str,
    *,
    force: bool = False,
    user=None,
) -> dict[str, Any]:
    if fmt not in ("fcpxml", "edl"):
        raise Error("invalid_format", 422, format=fmt, allowed=["fcpxml", "edl"])
    status = col(cut_row, "status", "draft") or "draft"
    if status != "frozen":
        raise Error(
            "cut_not_frozen",
            409,
            cut_id=cut_row["id"],
            cut_status=status,
            required_status="frozen",
        )
    stale, stale_reason = cut_stale_state(db, cut_row)
    if stale:
        raise Error(
            "stale_tracks",
            409,
            cut_id=cut_row["id"],
            stale_reason=stale_reason,
            cut_version=int(cut_row["version"] or 1),
        )
    episode_id = ep_row["id"]
    series_id = ep_row["series_id"]
    cut_id = cut_row["id"]
    cut_version = int(cut_row["version"] or 1)
    ctx = build_export_context(db, settings, ep_row, cut_row)
    validator = validate_fcpxml if fmt == "fcpxml" else validate_edl
    cached = None if force else _find_cached_export(db, episode_id, fmt, cut_id, cut_version)
    if cached is not None:
        export_path = Path(cached["path"])
        text = export_path.read_text(encoding="utf8")
        validation = validator(text, ctx)
        if not validation["passed"]:
            raise Error(
                "export_validation_failed",
                500,
                format=fmt,
                checks=validation["checks"],
            )
        metadata = cached.get("metadata") or {}
        relink_artifact = _artifact_by_id(
            db, episode_id, metadata.get("relink_artifact_id")
        )
        checksums_artifact = _artifact_by_id(
            db, episode_id, metadata.get("checksums_artifact_id")
        )
        relink_manifest = None
        checksum_manifest = None
        if relink_artifact and relink_artifact.get("path") and Path(relink_artifact["path"]).is_file():
            relink_manifest = json.loads(Path(relink_artifact["path"]).read_text(encoding="utf8"))
        if checksums_artifact and checksums_artifact.get("path") and Path(checksums_artifact["path"]).is_file():
            checksum_manifest = json.loads(Path(checksums_artifact["path"]).read_text(encoding="utf8"))
        return {
            "episode_id": episode_id,
            "series_id": series_id,
            "cut_id": cut_id,
            "cut_version": cut_version,
            "format": fmt,
            "version": int(cached["version"] or 1),
            "cached": True,
            "path": str(export_path),
            "url": artifact_url(episode_id, cached["id"]),
            "sha256": cached.get("sha256"),
            "size_bytes": cached.get("size_bytes"),
            "content": text,
            "validation": validation,
            "export_layout": ctx["export_layout"],
            "effects_not_exported": list(ctx["effects_not_exported"]),
            "warning": (
                "effects not represented in this FCPXML/EDL export: "
                + ", ".join(ctx["effects_not_exported"])
                + "; layout is approximate hard-cut 1x (see effects_not_exported)"
                if ctx["effects_not_exported"]
                else None
            ),
            "relink": {
                "artifact_id": relink_artifact["id"] if relink_artifact else None,
                "url": artifact_url(episode_id, relink_artifact["id"]) if relink_artifact else None,
                "path": relink_artifact["path"] if relink_artifact else None,
                "sha256": relink_artifact["sha256"] if relink_artifact else None,
                "media": (relink_manifest or {}).get("media", []),
                "missing": (relink_manifest or {}).get("missing", 0),
            },
            "checksum_manifest": {
                "artifact_id": checksums_artifact["id"] if checksums_artifact else None,
                "url": artifact_url(episode_id, checksums_artifact["id"]) if checksums_artifact else None,
                "path": checksums_artifact["path"] if checksums_artifact else None,
                "sha256": checksums_artifact["sha256"] if checksums_artifact else None,
                "algorithm": "sha256",
                "files": (checksum_manifest or {}).get("files", {}),
            },
            "timeline": {
                "fps": ctx["fps"],
                "total_frames": ctx["total_frames"],
                "total_duration_sec": ctx["total_duration_sec"],
                "export_layout": ctx["export_layout"],
                "effects_not_exported": list(ctx["effects_not_exported"]),
                "clips": [
                    {
                        "name": entry["name"],
                        "path": entry["path"],
                        "offset_frames": entry["offset_frames"],
                        "effective_frames": entry["effective_frames"],
                    }
                    for entry in ctx["entries"]
                ],
                "tracks": [
                    {
                        "track_type": track["track_type"],
                        "asset_id": track["asset_id"],
                        "version": track["version"],
                        "path": track["path"],
                    }
                    for track in ctx["resolved_tracks"]
                ],
            },
            "media_integrity": verify_media_integrity(ctx, checksum_manifest),
            "resolve_bridge": resolve_bridge_block(
                settings,
                db,
                episode_id,
                cut_id=cut_id,
                cut_version=cut_version,
                fmt=fmt,
                export_sha256=cached.get("sha256") or sha256_text(text),
            ),
            "generated_at": metadata.get("generated_at"),
        }

    export_version = next_artifact_version(db, episode_id, (fmt,))
    export_dir = (
        output_root(settings.data_root, series_id, episode_id) / "resolve"
    ).resolve()
    export_dir.mkdir(parents=True, exist_ok=True)
    ext = "fcpxml" if fmt == "fcpxml" else "edl"
    base_name = f"{safe_segment(episode_id)}_cut_{safe_segment(cut_id)}_v{cut_version}_{fmt}_export{export_version}"
    export_path = (export_dir / f"{base_name}.{ext}").resolve()
    relink_path = (export_dir / f"{base_name}.relink.json").resolve()
    checksums_path = (export_dir / f"{base_name}.checksums.json").resolve()

    text = (
        render_fcpxml(ctx, ep_row, cut_row)
        if fmt == "fcpxml"
        else render_edl(ctx, ep_row, cut_row)
    )
    atomic_write_text(export_path, text)
    readback_text = export_path.read_text(encoding="utf8")
    validation = validator(readback_text, ctx)
    if not validation["passed"]:
        raise Error(
            "export_validation_failed",
            500,
            format=fmt,
            checks=validation["checks"],
        )
    export_sha = sha256_text(readback_text)
    bridge = resolve_bridge_block(
        settings,
        db,
        episode_id,
        cut_id=cut_id,
        cut_version=cut_version,
        fmt=fmt,
        export_sha256=export_sha,
    )
    media, checksum_files = media_and_checksums(ctx)
    checksum_files[str(export_path)] = export_sha
    missing = sum(1 for item in media if item["relink_required"])
    stamp = now_iso()
    relink_manifest = {
        "episode_id": episode_id,
        "series_id": series_id,
        "cut_id": cut_id,
        "cut_version": cut_version,
        "format": fmt,
        "export_version": export_version,
        "generated_at": stamp,
        "media": media,
        "missing": missing,
        "count": len(media),
        "export_layout": ctx["export_layout"],
        "effects_not_exported": list(ctx["effects_not_exported"]),
        "note": "relink list for DaVinci Resolve; missing media must be relinked manually",
    }
    relink_text = json.dumps(relink_manifest, ensure_ascii=False, indent=2, sort_keys=True)
    atomic_write_text(relink_path, relink_text)
    relink_sha = sha256_text(relink_text)
    checksum_files[str(relink_path)] = relink_sha
    checksum_manifest = {
        "algorithm": "sha256",
        "generated_at": stamp,
        "files": checksum_files,
        "missing_media": missing,
    }
    checksum_text = json.dumps(
        checksum_manifest, ensure_ascii=False, indent=2, sort_keys=True
    )
    atomic_write_text(checksums_path, checksum_text)
    checksum_sha = sha256_text(checksum_text)

    export_artifact_id = new_id("art")
    relink_artifact_id = new_id("art")
    checksums_artifact_id = new_id("art")
    export_info = file_info(export_path)
    relink_info = file_info(relink_path)
    checksums_info = file_info(checksums_path)
    export_artifact = insert_artifact(
        db,
        episode_id=episode_id,
        series_id=series_id,
        kind=fmt,
        version=export_version,
        cut_id=cut_id,
        cut_version=cut_version,
        path=str(export_path),
        sha256=export_sha,
        size_bytes=export_info["size_bytes"],
        metadata={
            "format": fmt,
            "cut_id": cut_id,
            "cut_version": cut_version,
            "export_version": export_version,
            "relink_artifact_id": relink_artifact_id,
            "relink_path": str(relink_path),
            "checksums_artifact_id": checksums_artifact_id,
            "checksums_path": str(checksums_path),
            "total_frames": ctx["total_frames"],
            "fps": ctx["fps"],
            "media_count": len(media),
            "missing_media": missing,
            "export_layout": ctx["export_layout"],
            "effects_not_exported": list(ctx["effects_not_exported"]),
            "validation_passed": True,
            "resolve_bridge": bridge["status"],
            "generated_at": stamp,
        },
        created_by=getattr(user, "agent", None),
        artifact_id=export_artifact_id,
    )
    relink_artifact = insert_artifact(
        db,
        episode_id=episode_id,
        series_id=series_id,
        kind="resolve_relink",
        version=export_version,
        cut_id=cut_id,
        cut_version=cut_version,
        path=str(relink_path),
        sha256=relink_sha,
        size_bytes=relink_info["size_bytes"],
        metadata={
            "format": fmt,
            "cut_id": cut_id,
            "cut_version": cut_version,
            "export_version": export_version,
            "export_artifact_id": export_artifact_id,
            "export_path": str(export_path),
            "missing": missing,
        },
        created_by=getattr(user, "agent", None),
        artifact_id=relink_artifact_id,
    )
    checksums_artifact = insert_artifact(
        db,
        episode_id=episode_id,
        series_id=series_id,
        kind="resolve_checksums",
        version=export_version,
        cut_id=cut_id,
        cut_version=cut_version,
        path=str(checksums_path),
        sha256=checksum_sha,
        size_bytes=checksums_info["size_bytes"],
        metadata={
            "format": fmt,
            "cut_id": cut_id,
            "cut_version": cut_version,
            "export_version": export_version,
            "export_artifact_id": export_artifact_id,
            "export_path": str(export_path),
            "relink_artifact_id": relink_artifact_id,
            "files": checksum_files,
        },
        created_by=getattr(user, "agent", None),
        artifact_id=checksums_artifact_id,
    )
    return {
        "episode_id": episode_id,
        "series_id": series_id,
        "cut_id": cut_id,
        "cut_version": cut_version,
        "format": fmt,
        "version": export_version,
        "cached": False,
        "path": str(export_path),
        "url": artifact_url(episode_id, export_artifact["id"]),
        "sha256": export_sha,
        "size_bytes": export_info["size_bytes"],
        "content": readback_text,
        "validation": validation,
        "export_layout": ctx["export_layout"],
        "effects_not_exported": list(ctx["effects_not_exported"]),
        "warning": (
            "effects not represented in this FCPXML/EDL export: "
            + ", ".join(ctx["effects_not_exported"])
            + "; layout is approximate hard-cut 1x (see effects_not_exported)"
            if ctx["effects_not_exported"]
            else None
        ),
        "relink": {
            "artifact_id": relink_artifact["id"],
            "url": artifact_url(episode_id, relink_artifact["id"]),
            "path": str(relink_path),
            "sha256": relink_sha,
            "media": media,
            "missing": missing,
        },
        "checksum_manifest": {
            "artifact_id": checksums_artifact["id"],
            "url": artifact_url(episode_id, checksums_artifact["id"]),
            "path": str(checksums_path),
            "sha256": checksum_sha,
            "algorithm": "sha256",
            "files": checksum_files,
        },
        "timeline": {
            "fps": ctx["fps"],
            "total_frames": ctx["total_frames"],
            "total_duration_sec": ctx["total_duration_sec"],
            "export_layout": ctx["export_layout"],
            "effects_not_exported": list(ctx["effects_not_exported"]),
            "clips": [
                {
                    "name": entry["name"],
                    "path": entry["path"],
                    "offset_frames": entry["offset_frames"],
                    "effective_frames": entry["effective_frames"],
                }
                for entry in ctx["entries"]
            ],
            "tracks": [
                {
                    "track_type": track["track_type"],
                    "asset_id": track["asset_id"],
                    "version": track["version"],
                    "path": track["path"],
                }
                for track in ctx["resolved_tracks"]
            ],
        },
        "media_integrity": verify_media_integrity(ctx, checksum_manifest),
        "resolve_bridge": bridge,
        "generated_at": stamp,
    }
