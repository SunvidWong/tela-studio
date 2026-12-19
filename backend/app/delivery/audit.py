"""Per-episode audit report aggregation (read-only)."""

from __future__ import annotations

import json
from typing import Any

from .licensing import evaluate_license_gate
from .repo import (
    artifact_url,
    col,
    cut_summary,
    cut_to_dict,
    latest_cut_row,
    list_artifact_rows,
    list_cut_rows,
    new_id,
    series_row,
    tracks_from_row,
)
from .reviews_bridge import collect_review_summary
from .storage import now_iso


def latest_subtitle_summary(db, episode_id: str) -> dict[str, Any]:
    rows = list_artifact_rows(db, episode_id, kinds=("srt", "ass"))
    if not rows:
        return {"available": False, "version": None, "cues": 0}
    latest_version = max(int(row["version"] or 0) for row in rows)
    selected = {}
    for row in rows:
        if int(row["version"] or 0) != latest_version:
            continue
        kind = row["kind"]
        if kind not in selected:
            selected[kind] = row
    result: dict[str, Any] = {
        "available": True,
        "version": latest_version,
        "cues": 0,
        "retime": None,
        "cut_id": None,
        "cut_version": None,
        "whisper": None,
    }
    for kind in ("srt", "ass"):
        row = selected.get(kind)
        if row is None:
            result[kind] = None
            continue
        result[kind] = {
            "artifact_id": row["id"],
            "url": artifact_url(episode_id, row["id"]),
            "path": col(row, "path"),
            "sha256": col(row, "sha256"),
            "size_bytes": col(row, "size_bytes"),
            "version": int(row["version"] or 1),
        }
    for row in selected.values():
        try:
            metadata = json.loads(row["metadata_json"] or "{}")
        except (TypeError, ValueError):
            metadata = {}
        if metadata:
            result["cues"] = int(metadata.get("count", result["cues"]) or 0)
            result["retime"] = metadata.get("retime", result["retime"])
            result["cut_id"] = metadata.get("cut_id", result["cut_id"])
            result["cut_version"] = metadata.get("cut_version", result["cut_version"])
            result["whisper"] = metadata.get("whisper", result["whisper"])
            break
    return result


def latest_dialogue_summary(db, episode_id: str) -> dict[str, Any]:
    rows = list_artifact_rows(db, episode_id, kinds=("dialogue_check",))
    if not rows:
        return {"available": False, "status": "not_run", "version": None}
    row = rows[0]
    try:
        metadata = json.loads(row["metadata_json"] or "{}")
    except (TypeError, ValueError):
        metadata = {}
    flags = metadata.get("flags") or []
    return {
        "available": True,
        "status": "flagged" if flags else "clean",
        "version": int(row["version"] or 1),
        "artifact_id": row["id"],
        "url": artifact_url(episode_id, row["id"]),
        "path": col(row, "path"),
        "sha256": col(row, "sha256"),
        "passed": metadata.get("passed"),
        "verdict": metadata.get("verdict"),
        "flagged": len(flags),
        "summary": metadata.get("summary") or {},
        "auto_reject": False,
        "flags": flags,
    }


def _deliveries(db, episode_id: str) -> list[dict[str, Any]]:
    rows = db.execute(
        """SELECT id,episode_id,cut_id,cut_version,version,manifest_path,
                  audit_report_path,created_by,created_at
           FROM delivery_receipt WHERE episode_id=? ORDER BY version DESC, rowid DESC""",
        (episode_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def _artifacts_summary(db, episode_id: str) -> list[dict[str, Any]]:
    result = []
    for row in list_artifact_rows(db, episode_id):
        result.append(
            {
                "id": row["id"],
                "kind": row["kind"],
                "version": int(row["version"] or 1),
                "cut_id": col(row, "cut_id"),
                "cut_version": col(row, "cut_version"),
                "path": col(row, "path"),
                "sha256": col(row, "sha256"),
                "size_bytes": col(row, "size_bytes"),
                "url": artifact_url(episode_id, row["id"]),
                "created_at": col(row, "created_at"),
            }
        )
    return result


def _render_parameters(db, render_ids: list[str]) -> list[dict[str, Any]]:
    result = []
    for rid in render_ids:
        row = db.execute(
            "SELECT id,shot_id,prompt_id,version,path,status FROM render WHERE id=?",
            (rid,),
        ).fetchone()
        result.append(
            {
                "render_id": rid,
                "found": row is not None,
                "shot_id": col(row, "shot_id"),
                "prompt_id": col(row, "prompt_id"),
                "version": col(row, "version"),
                "path": col(row, "path"),
                "status": col(row, "status"),
            }
        )
    return result


def build_episode_audit(
    request,
    db,
    ep_row,
    *,
    cut_row=None,
    review_summary: dict[str, Any] | None = None,
    license_result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    episode_id = ep_row["id"]
    series_id = ep_row["series_id"]
    series = series_row(db, series_id)
    cut_rows = list_cut_rows(db, episode_id)
    cuts = [cut_summary(cut_to_dict(db, row)) for row in cut_rows]
    target_row = cut_row
    if target_row is None:
        target_row = latest_cut_row(db, episode_id, frozen_only=True) or latest_cut_row(
            db, episode_id
        )
    target_cut = cut_to_dict(db, target_row) if target_row is not None else None
    reviews = review_summary or collect_review_summary(
        request, db, ep_row, target_row
    )
    if review_summary is not None:
        reviews = dict(review_summary)
        reviews["q3"] = dict(reviews.get("q3") or {})
    license_gate = (
        license_result
        if license_result is not None
        else evaluate_license_gate(
            db,
            tracks_from_row(target_row["tracks_json"]) if target_row is not None else [],
            episode_id=episode_id,
        )
    )
    subtitles = latest_subtitle_summary(db, episode_id)
    dialogue = latest_dialogue_summary(db, episode_id)
    policy = col(series, "audio_policy", "native") or "native"
    params = {
        "width": col(series, "width", 1376),
        "height": col(series, "height", 768),
        "frame_count": col(series, "frame_count", 294),
        "fps": col(series, "fps", 24.0),
        "resolution": f"{col(series, 'width', 1376)}x{col(series, 'height', 768)}",
        "timeline": target_cut["timeline"] if target_cut else {},
    }
    report = {
        "id": new_id("audit"),
        "episode_id": episode_id,
        "series_id": series_id,
        "episode": {
            "id": episode_id,
            "series_id": series_id,
            "status": col(ep_row, "status"),
        },
        "generated_at": now_iso(),
        "audio_policy": policy,
        "parameters": params,
        "cut": cut_summary(target_cut) if target_cut else None,
        "cuts": cuts,
        "renders": _render_parameters(
            db, target_cut["render_ids"] if target_cut else []
        ),
        "reviews": reviews,
        "subtitles": subtitles,
        "dialogue_check": dialogue,
        "license": license_gate,
        "deliveries": _deliveries(db, episode_id),
        "artifacts": _artifacts_summary(db, episode_id),
        "read_only": True,
        "note": (
            "Audit report aggregates cuts/tracks, reviews (Q3), subtitles, "
            "dialogue-check, license gate and delivery receipts."
        ),
    }
    return report
