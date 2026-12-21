"""Cut selection, freeze/approval and episode-level audio track services."""

from __future__ import annotations

from typing import Any

from ..core.errors import Error
from .repo import (
    append_event,
    append_stage_event,
    col,
    current_episode_tracks,
    cut_to_dict,
    fetch_cut_row,
    list_cut_rows,
    new_id,
    parse_render_ids,
    parse_timeline,
    series_row,
    sync_episode_tracks,
    timeline_to_json,
    tracks_from_input,
    tracks_from_row,
    tracks_to_json,
    validate_render_ids,
)
from .storage import now_iso
from .timeline_build import build_cut_timeline


def _collect_clip_edits(body, render_ids: list[str]) -> dict[str, dict[str, Any]]:
    edits: dict[str, dict[str, Any]] = {}
    for source in (getattr(body, "clips", None), getattr(body, "trim", None)):
        if not source:
            continue
        for edit in source:
            edits[edit.render_id] = edit.to_dict()
    for rid in edits:
        if rid not in render_ids:
            raise Error("unknown_clip", 422, render_id=rid)
    return edits


def _create_timeline_config(body, render_ids: list[str]) -> dict[str, Any]:
    timeline: dict[str, Any] = {}
    edits = _collect_clip_edits(body, render_ids)
    if edits:
        timeline["clips"] = edits
    if getattr(body, "intro", None) is not None:
        timeline["intro"] = body.intro.model_dump()
    if getattr(body, "outro", None) is not None:
        timeline["outro"] = body.outro.model_dump()
    transitions = getattr(body, "transitions", None)
    if transitions:
        timeline["transitions"] = [item.to_timeline_dict() for item in transitions]
    overlays = getattr(body, "overlays", None)
    if overlays:
        timeline["overlays"] = [item.to_timeline_dict() for item in overlays]
    effects = getattr(body, "video_effects", None)
    if effects is not None:
        timeline["video_effects"] = effects.to_timeline_dict()
    return timeline


def _patch_timeline_config(body, render_ids: list[str], existing: dict[str, Any]) -> dict[str, Any]:
    timeline = dict(existing or {})
    raw_edits = timeline.get("clips")
    edits = dict(raw_edits) if isinstance(raw_edits, dict) else {}
    if body.clips is not None or body.trim is not None:
        edits.update(_collect_clip_edits(body, render_ids))
    if render_ids:
        timeline["clips"] = {rid: edits[rid] for rid in render_ids if rid in edits}
    else:
        timeline.pop("clips", None)
    fields = body.model_fields_set
    for kind in ("intro", "outro"):
        if kind in fields:
            value = getattr(body, kind)
            if value is None:
                timeline.pop(kind, None)
            else:
                timeline[kind] = value.model_dump()
    if "transitions" in fields:
        value = body.transitions
        if value is None:
            timeline.pop("transitions", None)
        else:
            timeline["transitions"] = [item.to_timeline_dict() for item in value]
    if "overlays" in fields:
        value = body.overlays
        if value is None:
            timeline.pop("overlays", None)
        else:
            timeline["overlays"] = [item.to_timeline_dict() for item in value]
    if "video_effects" in fields:
        value = body.video_effects
        if value is None:
            timeline.pop("video_effects", None)
        else:
            timeline["video_effects"] = value.to_timeline_dict()
    return timeline


def create_cut(db, settings, ep_row, user, body, request_id: str | None = None) -> dict[str, Any]:
    episode_id = ep_row["id"]
    series_id = ep_row["series_id"]
    render_ids = validate_render_ids(getattr(body, "render_ids", []) or [])
    if body is not None and body.tracks is not None:
        tracks = tracks_from_input(body.tracks)
    else:
        tracks, _, _, _ = current_episode_tracks(db, episode_id)
    timeline = _create_timeline_config(body, render_ids) if body is not None else {}
    max_version = db.execute(
        "SELECT COALESCE(MAX(version),0) FROM episode_cut WHERE episode_id=?",
        (episode_id,),
    ).fetchone()[0]
    cut_id = new_id("cut")
    stamp = now_iso()
    db.execute(
        """INSERT INTO episode_cut(
               id,episode_id,render_ids_json,tracks_json,version,status,approved_by,
               timeline_json,note,created_by,updated_at,author_agent)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            cut_id,
            episode_id,
            _json(render_ids),
            tracks_to_json(tracks),
            int(max_version or 0) + 1,
            "draft",
            None,
            timeline_to_json(timeline),
            getattr(body, "note", None),
            getattr(user, "agent", None),
            stamp,
            getattr(user, "agent", None),
        ),
    )
    row = fetch_cut_row(db, cut_id)
    cut = cut_to_dict(db, row)
    append_event(
        db,
        "cut.created",
        cut_id,
        {
            "episode_id": episode_id,
            "version": cut["version"],
            "render_ids": render_ids,
            "tracks_fingerprint": cut["tracks_fingerprint"],
            "by": getattr(user, "agent", None),
            "request_id": request_id,
        },
        series_id,
    )
    return cut


def patch_cut(db, settings, cut_row, user, body, request_id: str | None = None) -> dict[str, Any]:
    series_id = col(cut_row, "series_id")
    cut_id = cut_row["id"]
    current_version = int(cut_row["version"] or 1)
    if (col(cut_row, "status", "draft") or "draft") == "frozen":
        raise Error(
            "cut_frozen",
            409,
            cut_id=cut_id,
            version=current_version,
            hint="create a new cut version instead of editing a frozen cut",
        )
    if body.expected_version != current_version:
        raise Error(
            "stale_version",
            409,
            expected_version=current_version,
            provided_version=body.expected_version,
        )
    render_ids = (
        validate_render_ids(body.render_ids)
        if body.render_ids is not None
        else parse_render_ids(cut_row["render_ids_json"])
    )
    tracks = (
        tracks_from_input(body.tracks)
        if body.tracks is not None
        else tracks_from_row(cut_row["tracks_json"])
    )
    existing_timeline = parse_timeline(col(cut_row, "timeline_json"))
    timeline = _patch_timeline_config(body, render_ids, existing_timeline)
    note = body.note if body.note is not None else col(cut_row, "note")
    new_version = current_version + 1
    db.execute(
        """UPDATE episode_cut
           SET render_ids_json=?,tracks_json=?,timeline_json=?,note=?,version=?,
               stale=0,stale_reason=NULL,updated_at=?
           WHERE id=?""",
        (
            _json(render_ids),
            tracks_to_json(tracks),
            timeline_to_json(timeline),
            note,
            new_version,
            now_iso(),
            cut_id,
        ),
    )
    row = fetch_cut_row(db, cut_id)
    cut = cut_to_dict(db, row)
    append_event(
        db,
        "cut.updated",
        cut_id,
        {
            "episode_id": cut_row["episode_id"],
            "version": new_version,
            "render_ids": render_ids,
            "tracks_fingerprint": cut["tracks_fingerprint"],
            "by": getattr(user, "agent", None),
            "request_id": request_id,
        },
        series_id,
    )
    return cut


def approve_cut(db, settings, cut_row, user, body, request_id: str | None = None) -> dict[str, Any]:
    series_id = col(cut_row, "series_id")
    episode_id = cut_row["episode_id"]
    cut_id = cut_row["id"]
    current_version = int(cut_row["version"] or 1)
    if (col(cut_row, "status", "draft") or "draft") == "frozen":
        raise Error(
            "cut_frozen", 409, cut_id=cut_id, version=current_version, approved_by=col(cut_row, "approved_by")
        )
    if body.expected_version != current_version:
        raise Error(
            "stale_version",
            409,
            expected_version=current_version,
            provided_version=body.expected_version,
        )
    render_ids = parse_render_ids(cut_row["render_ids_json"])
    if not render_ids:
        raise Error("empty_cut", 422, cut_id=cut_id)
    tracks = tracks_from_row(cut_row["tracks_json"])
    ep_row = {"id": episode_id, "series_id": series_id}
    # Validate trims/fades/bookends before freezing.
    build_cut_timeline(db, settings, ep_row, cut_row)
    new_version = current_version + 1
    stamp = now_iso()
    db.execute(
        """UPDATE episode_cut
           SET status='frozen',approved_by=?,approved_at=?,stale=0,stale_reason=NULL,
               version=?,updated_at=?
           WHERE id=?""",
        (getattr(user, "agent", None), stamp, new_version, stamp, cut_id),
    )
    tracks_version = sync_episode_tracks(db, episode_id, tracks, user)
    row = fetch_cut_row(db, cut_id)
    cut = cut_to_dict(db, row)
    payload = {
        "episode_id": episode_id,
        "cut_id": cut_id,
        "version": new_version,
        "tracks_fingerprint": tracks.fingerprint(),
        "episode_tracks_version": tracks_version,
        "approved_by": getattr(user, "agent", None),
        "note": body.note or col(cut_row, "note"),
        "request_id": request_id,
    }
    append_event(db, "cut.approved", cut_id, payload, series_id)
    append_stage_event(db, episode_id, series_id, "cut_frozen", payload)
    return cut


def get_tracks(db, ep_row, user=None) -> dict[str, Any]:
    episode_id = ep_row["id"]
    series = series_row(db, ep_row["series_id"])
    tracks, version, source, row = current_episode_tracks(db, episode_id)
    return {
        "episode_id": episode_id,
        "series_id": ep_row["series_id"],
        "audio_policy": col(series, "audio_policy", "native") or "native",
        "tracks": tracks.to_list(),
        "tracks_fingerprint": tracks.fingerprint(),
        "version": version,
        "source": source,
        "updated_by": col(row, "updated_by") if row is not None else None,
        "updated_at": col(row, "updated_at") if row is not None else None,
    }


def patch_tracks(db, settings, ep_row, user, body, request_id: str | None = None) -> dict[str, Any]:
    episode_id = ep_row["id"]
    series_id = ep_row["series_id"]
    _tracks, current_version, _, row = current_episode_tracks(db, episode_id)
    if body.expected_version != current_version:
        raise Error(
            "stale_version",
            409,
            expected_version=current_version,
            provided_version=body.expected_version,
        )
    new_tracks = tracks_from_input(body.tracks)
    new_version = current_version + 1
    stamp = now_iso()
    encoded = tracks_to_json(new_tracks)
    if row is not None:
        db.execute(
            "UPDATE episode_tracks SET tracks_json=?,version=?,updated_by=?,updated_at=? WHERE episode_id=?",
            (encoded, new_version, getattr(user, "agent", None), stamp, episode_id),
        )
    else:
        db.execute(
            "INSERT INTO episode_tracks(episode_id,tracks_json,version,updated_by,updated_at) VALUES(?,?,?,?,?)",
            (episode_id, encoded, new_version, getattr(user, "agent", None), stamp),
        )

    updated_drafts: list[dict[str, Any]] = []
    stale_cuts: list[dict[str, Any]] = []
    for cut_row in list_cut_rows(db, episode_id):
        cut_tracks = tracks_from_row(cut_row["tracks_json"])
        if (col(cut_row, "status", "draft") or "draft") == "draft":
            cut_version = int(cut_row["version"] or 1) + 1
            db.execute(
                "UPDATE episode_cut SET tracks_json=?,version=?,updated_at=? WHERE id=?",
                (encoded, cut_version, stamp, cut_row["id"]),
            )
            updated_drafts.append({"cut_id": cut_row["id"], "version": cut_version})
        elif new_tracks.diff_tracks(cut_tracks):
            db.execute(
                "UPDATE episode_cut SET stale=1,stale_reason=?,updated_at=? WHERE id=?",
                ("tracks_changed", stamp, cut_row["id"]),
            )
            stale_cuts.append(
                {
                    "cut_id": cut_row["id"],
                    "version": int(cut_row["version"] or 1),
                    "status": "frozen",
                    "stale": True,
                    "stale_reason": "tracks_changed",
                }
            )
    payload = {
        "episode_id": episode_id,
        "tracks_version": new_version,
        "tracks_fingerprint": new_tracks.fingerprint(),
        "updated_drafts": updated_drafts,
        "stale_cuts": stale_cuts,
        "by": getattr(user, "agent", None),
        "request_id": request_id,
    }
    append_stage_event(db, episode_id, series_id, "tracks_updated", payload)
    document = get_tracks(db, ep_row, user)
    document.update({"stale_cuts": stale_cuts, "updated_drafts": updated_drafts})
    return document


def _json(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False)
