"""Dry-run impact preview for first-frame / render / track changes on a cut."""

from __future__ import annotations

from typing import Any

from ..core.errors import Error
from .models import ImpactRequest
from .repo import (
    col,
    cut_to_dict,
    parse_render_ids,
    parse_timeline,
    tracks_from_row,
)
from .sources import build_script_cues


def _safe_cues(db, settings, ep_row, cut_row) -> list[dict[str, Any]]:
    try:
        data = build_script_cues(db, settings, ep_row, cut_row, retime=True)
    except Error:
        return []
    return [cue.to_dict() for cue in data["cues"]]


def compute_impact(db, settings, ep_row, cut_row, body: ImpactRequest) -> dict[str, Any]:
    cut = cut_to_dict(db, cut_row)
    render_ids = parse_render_ids(cut_row["render_ids_json"])
    timeline = parse_timeline(col(cut_row, "timeline_json"))
    edits = timeline.get("clips") if isinstance(timeline.get("clips"), dict) else {}
    tracks = tracks_from_row(cut_row["tracks_json"])
    target = body.id or body.target_id or body.render_id or body.asset_id
    if not target and body.track_type is None:
        raise Error("invalid_input", 422, detail="impact requires change_type and id")

    clips_affected: list[dict[str, Any]] = []
    audio_affected: list[dict[str, Any]] = []
    subtitle_entries: list[dict[str, Any]] = []
    reasons: list[str] = []
    assemble_required = False
    final_required = False
    matched_ids: set[str] = set()

    if body.change_type in ("render", "first_frame"):
        direct: set[str] = set()
        if target and target in render_ids:
            direct.add(target)
        if body.render_id and body.render_id in render_ids:
            direct.add(body.render_id)
        shot_ids: set[str] = set()
        if body.shot_id and body.change_type == "first_frame":
            shot_ids.add(body.shot_id)
        if target:
            render = db.execute(
                "SELECT id,shot_id,path FROM render WHERE id=?", (target,)
            ).fetchone()
            if render is not None:
                if body.change_type == "first_frame" and col(render, "shot_id"):
                    shot_ids.add(col(render, "shot_id"))
                if render["id"] in render_ids:
                    direct.add(render["id"])
            if (
                body.change_type == "first_frame"
                and db.execute("SELECT 1 FROM shot WHERE id=?", (target,)).fetchone()
            ):
                shot_ids.add(target)
        if shot_ids:
            for rid in render_ids:
                row = db.execute(
                    "SELECT id,shot_id,path FROM render WHERE id=?", (rid,)
                ).fetchone()
                if row is not None and col(row, "shot_id") in shot_ids:
                    direct.add(rid)
        if body.change_type == "first_frame" and not direct and target:
            # A first-frame id may not be the cut render id; include cut renders
            # whose shot has this first-frame id stored on the shot storyboard.
            shots = db.execute(
                "SELECT id,storyboard_json FROM shot WHERE episode_id=?",
                (ep_row["id"],),
            ).fetchall()
            for shot in shots:
                raw = col(shot, "storyboard_json") or ""
                if target in str(raw):
                    for rid in render_ids:
                        row = db.execute(
                            "SELECT id,shot_id FROM render WHERE id=?", (rid,)
                        ).fetchone()
                        if row is not None and col(row, "shot_id") == shot["id"]:
                            direct.add(rid)
        matched_ids = direct
        for index, rid in enumerate(render_ids):
            if rid not in direct:
                continue
            row = db.execute(
                "SELECT id,shot_id,path,version FROM render WHERE id=?", (rid,)
            ).fetchone()
            entry = {
                "render_id": rid,
                "index": index,
                "trim": dict(edits.get(rid, {})) if isinstance(edits, dict) else {},
                "shot_id": col(row, "shot_id") if row is not None else None,
                "path": col(row, "path") if row is not None else None,
                "action": "replace_and_reassemble",
            }
            clips_affected.append(entry)
        assemble_required = bool(clips_affected)
        final_required = bool(clips_affected)
        if clips_affected:
            reasons.append(
                f"{body.change_type} change affects {len(clips_affected)} clip(s); "
                "re-assemble and regenerate final outputs"
            )
            cues = _safe_cues(db, settings, ep_row, cut_row)
            for cue in cues:
                if cue.get("segment_id") in direct or (
                    len(render_ids) == 1 and render_ids[0] in direct
                ):
                    subtitle_entries.append({**cue, "action": "retime"})
    else:
        target_asset = body.asset_id or target
        target_type = body.track_type
        if not target_asset and not target_type:
            raise Error("invalid_input", 422, detail="track impact requires asset id or track_type")
        for ref in tracks:
            if target_asset and ref.asset_id != target_asset:
                continue
            if target_type and ref.type.value != target_type:
                continue
            audio_affected.append(
                {
                    "track_type": ref.type.value,
                    "asset_id": ref.asset_id,
                    "version": ref.version,
                    "action": "replace_and_remix",
                }
            )
        if audio_affected:
            assemble_required = True
            final_required = True
            reasons.append(
                "track change affects the audio mix, subtitle re-alignment and final render"
            )
            cues = _safe_cues(db, settings, ep_row, cut_row)
            subtitle_entries = [{**cue, "action": "realign"} for cue in cues]
        matched_ids = {entry["asset_id"] for entry in audio_affected}

    cut_status = col(cut_row, "status", "draft") or "draft"
    needs_change = bool(clips_affected or audio_affected)
    return {
        "cut_id": cut_row["id"],
        "episode_id": ep_row["id"],
        "cut_version": cut["version"],
        "cut_status": cut_status,
        "change_type": body.change_type,
        "target_id": target,
        "track_type": body.track_type,
        "version": body.version,
        "clips": clips_affected,
        "subtitles": subtitle_entries,
        "audio": audio_affected,
        "assemble": {
            "required": assemble_required,
            "cut_id": cut_row["id"],
            "cut_version": cut["version"],
            "reason": reasons[0] if assemble_required and reasons else None,
            "actions": ["reassemble"] if assemble_required else [],
        },
        "final": {
            "required": final_required,
            "variants": ["full_subs.mp4", "full_nosubs.mp4"] if final_required else [],
            "reason": reasons[0] if final_required and reasons else None,
        },
        "requires_cut_update": bool(needs_change and cut_status == "draft"),
        "requires_new_cut_version": bool(needs_change and cut_status == "frozen"),
        "executed": False,
        "dry_run": True,
        "summary": {
            "clips": len(clips_affected),
            "subtitles": len(subtitle_entries),
            "audio": len(audio_affected),
            "assemble_required": assemble_required,
            "final_required": final_required,
            "matched": len(matched_ids),
        },
        "reasons": reasons,
    }
