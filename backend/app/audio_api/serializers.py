"""Response serializers that never leak secrets or internal-only fields."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .common import load_json
from .consent import consent_summary, evaluate_consent, parse_consent_scope
from .gate import can_deliver, referenced_voice_ids


def serialize_voice(row: Any) -> dict[str, Any]:
    data = dict(row)
    design = load_json(data.get("voice_design_json"), {})
    metadata = load_json(data.get("metadata_json"), {})
    tags = load_json(data.get("tags_json"), [])
    return {
        "id": data.get("id"),
        "name": data.get("name"),
        "role": data.get("role"),
        "language": data.get("language") or "en",
        "description": data.get("description"),
        "style": data.get("style"),
        "tags": tags if isinstance(tags, list) else [],
        "ref_audio_path": data.get("ref_audio_path"),
        "provider": data.get("provider"),
        "model": data.get("model"),
        "model_snapshot": data.get("model_snapshot"),
        "status": data.get("status"),
        "clone_status": data.get("clone_status"),
        "consent": {
            "hash": data.get("consent_hash"),
            "scope": parse_consent_scope(data.get("consent_scope")),
            "signed_at": data.get("consent_signed_at"),
            "expires_at": data.get("expires_at"),
            "revoked_at": data.get("revoked_at"),
        },
        "consent_valid": consent_summary(data),
        "voice_design": design if isinstance(design, dict) else {},
        "metadata": metadata if isinstance(metadata, dict) else {},
        "version": int(data.get("version") or 1),
        "created_by": data.get("created_by"),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
    }


def serialize_voice_consent(row: Any) -> dict[str, Any]:
    """Consent record metadata only; signing document contents are never stored."""

    data = dict(row)
    scope = parse_consent_scope(data.get("consent_scope"))
    attachment = load_json(data.get("attachment_json"), None)
    return {
        "id": data.get("id"),
        "voice_id": data.get("voice_id"),
        "consent_hash": data.get("consent_hash"),
        "consent_scope": scope,
        "purpose": data.get("purpose"),
        "signed_at": data.get("signed_at"),
        "expires_at": data.get("expires_at"),
        "document_path": data.get("document_path"),
        "attachment": attachment if isinstance(attachment, dict) else None,
        "granted_by": data.get("granted_by"),
        "created_by": data.get("created_by"),
        "created_at": data.get("created_at"),
        "revoked_at": data.get("revoked_at"),
    }


def serialize_approval(row: Any) -> dict[str, Any]:
    data = dict(row)
    return {
        "id": data.get("id"),
        "type": data.get("type"),
        "target": data.get("target"),
        "requested_by": data.get("requested_by"),
        "status": data.get("status"),
        "decided_by": data.get("decided_by"),
        "reason": data.get("reason"),
        "payload": load_json(data.get("payload_json"), {}),
        "created_at": data.get("created_at"),
        "decided_at": data.get("decided_at"),
        "updated_at": data.get("updated_at"),
    }


def voices_map(db) -> dict[str, dict[str, Any]]:
    return {
        row["id"]: dict(row) for row in db.execute("SELECT * FROM voice_profile")
    }


def serialize_asset(
    db,
    row: Any,
    *,
    voices: Mapping[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    data = dict(row)
    metadata = load_json(data.get("metadata_json"), {})
    view = dict(data)
    view["metadata"] = metadata if isinstance(metadata, dict) else {}
    lookup = voices_map(db) if voices is None else voices
    decision = can_deliver(view, voices=lookup)
    return {
        "id": data.get("id"),
        "type": data.get("type"),
        "version": data.get("version"),
        "path": data.get("path"),
        "sha256": data.get("sha256"),
        "license_status": data.get("license_status") or "unverified",
        "status": data.get("status"),
        "voice_id": data.get("voice_id"),
        "voice_ids": referenced_voice_ids(view),
        "series_id": data.get("series_id"),
        "episode_id": data.get("episode_id"),
        "shot_id": data.get("shot_id"),
        "provider": data.get("provider"),
        "model": data.get("model"),
        "model_snapshot": data.get("model_snapshot"),
        "source_request_id": data.get("source_request_id"),
        "prompt": data.get("prompt"),
        "lyrics": data.get("lyrics"),
        "language": data.get("language"),
        "duration_sec": data.get("duration_sec"),
        "lufs": data.get("lufs"),
        "true_peak_db": data.get("true_peak_db"),
        "metadata": view["metadata"],
        "created_by": data.get("created_by"),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
        "stale_at": data.get("stale_at"),
        "deliverable": decision.allowed,
        "delivery_reasons": list(decision.reasons),
    }


def serialize_generation(db, row: Any) -> dict[str, Any]:
    data = dict(row)
    asset_row = None
    if data.get("asset_id"):
        asset_row = db.execute(
            "SELECT * FROM audio_asset WHERE id=?", (data["asset_id"],)
        ).fetchone()
    asset = serialize_asset(db, asset_row) if asset_row is not None else None
    return {
        "id": data.get("id"),
        "kind": data.get("kind"),
        "status": data.get("status"),
        "episode_id": data.get("episode_id"),
        "series_id": data.get("series_id"),
        "provider": data.get("provider"),
        "model": data.get("model"),
        "model_snapshot": data.get("model_snapshot"),
        "request_id": data.get("request_id"),
        "route": data.get("route"),
        "asset_id": data.get("asset_id"),
        "asset": asset,
        "license_status": asset["license_status"] if asset else None,
        "deliverable": asset["deliverable"] if asset else False,
        "delivery_reasons": asset["delivery_reasons"] if asset else [],
        "request": load_json(data.get("request_json"), {}),
        "result": load_json(data.get("result_json"), None),
        "error": data.get("error"),
        "created_by": data.get("created_by"),
        "created_at": data.get("created_at"),
        "started_at": data.get("started_at"),
        "finished_at": data.get("finished_at"),
        "updated_at": data.get("updated_at"),
    }


def serialize_dubbing_job(db, row: Any) -> dict[str, Any]:
    data = dict(row)
    voice_map = load_json(data.get("voice_map_json"), {})
    lines = load_json(data.get("lines_json"), [])
    results = load_json(data.get("results_json"), [])
    stems = load_json(data.get("stems_json"), [])
    metrics = load_json(data.get("metrics_json"), {})
    output = None
    if data.get("output_id"):
        asset_row = db.execute(
            "SELECT * FROM audio_asset WHERE id=?", (data["output_id"],)
        ).fetchone()
        if asset_row is not None:
            output = serialize_asset(db, asset_row)
    voice_ids = sorted(
        {
            str(value)
            for value in (voice_map.values() if isinstance(voice_map, dict) else [])
            if value
        }
    )
    translation = metrics.get("translation") if isinstance(metrics, dict) else None
    subtitles = metrics.get("subtitles") if isinstance(metrics, dict) else None
    consent = {}
    for voice_id in voice_ids:
        voice_row = db.execute(
            "SELECT * FROM voice_profile WHERE id=?", (voice_id,)
        ).fetchone()
        if voice_row is None:
            consent[voice_id] = {"valid": False, "reasons": ["voice_missing"]}
        else:
            reasons = evaluate_consent(dict(voice_row), "dubbing")
            consent[voice_id] = {"valid": not reasons, "reasons": reasons}
    return {
        "id": data.get("id"),
        "episode_id": data.get("episode_id"),
        "series_id": data.get("series_id"),
        "script_version": data.get("script_version"),
        "target_language": data.get("language"),
        "language": data.get("language"),
        "voice_map": voice_map if isinstance(voice_map, dict) else {},
        "status": data.get("status"),
        "lip_sync": bool(data.get("lip_sync")),
        "translated": bool(translation),
        "translation": translation if isinstance(translation, dict) else None,
        "subtitles": subtitles if isinstance(subtitles, dict) else None,
        "version": int(data.get("version") or 1),
        "lines": lines if isinstance(lines, list) else [],
        "results": results if isinstance(results, list) else [],
        "stems": stems if isinstance(stems, list) else [],
        "metrics": metrics if isinstance(metrics, dict) else {},
        "provider": data.get("provider"),
        "model": data.get("model"),
        "provider_request_id": data.get("provider_request_id"),
        "output_asset_id": data.get("output_id"),
        "output": output,
        "error": data.get("error"),
        "stale": data.get("status") == "stale" or bool(data.get("stale_at")),
        "stale_at": data.get("stale_at"),
        "stale_reason": data.get("stale_reason"),
        "voice_consent": consent,
        "created_by": data.get("created_by"),
        "created_at": data.get("created_at"),
        "started_at": data.get("started_at"),
        "finished_at": data.get("finished_at"),
        "updated_at": data.get("updated_at"),
    }


def serialize_lipsync_job(db, row: Any) -> dict[str, Any]:
    data = dict(row)
    asset = None
    if data.get("asset_id"):
        asset_row = db.execute(
            "SELECT * FROM audio_asset WHERE id=?", (data["asset_id"],)
        ).fetchone()
        if asset_row is not None:
            asset = serialize_asset(db, asset_row)
    return {
        "id": data.get("id"),
        "status": data.get("status"),
        "episode_id": data.get("episode_id"),
        "series_id": data.get("series_id"),
        "dubbing_job_id": data.get("dubbing_job_id"),
        "video_path": data.get("video_path"),
        "audio_path": data.get("audio_path"),
        "backend": data.get("backend"),
        "provider": data.get("provider"),
        "model": data.get("model"),
        "model_snapshot": data.get("model_snapshot"),
        "provider_request_id": data.get("provider_request_id"),
        "output_asset_id": data.get("asset_id"),
        "asset": asset,
        "qa": load_json(data.get("qa_json"), None),
        "result": load_json(data.get("result_json"), None),
        "request": load_json(data.get("request_json"), {}),
        "error": data.get("error"),
        "created_by": data.get("created_by"),
        "created_at": data.get("created_at"),
        "started_at": data.get("started_at"),
        "finished_at": data.get("finished_at"),
        "updated_at": data.get("updated_at"),
    }
