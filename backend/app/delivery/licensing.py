"""Delivery license gate for audio assets (license_status / voice consent)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from ..audio.contracts import EpisodeTracks
from .repo import col

# Values that are explicitly not cleared for delivery.
BLOCKED_LICENSE = {
    "unverified",
    "",
    "none",
    "unknown",
    "pending",
    "revoked",
    "rejected",
    "stale",
}
REVOKED_VOICE_STATUS = {"revoked", "expired", "stale"}


def _asset_columns(db) -> set[str]:
    return {row["name"] for row in db.execute("PRAGMA table_info(audio_asset)")}


def _parse_when(value: Any) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
            try:
                parsed = datetime.strptime(text[:10], fmt)
                break
            except ValueError:
                continue
        else:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _voice_violation(db, asset: dict[str, Any]) -> dict[str, Any] | None:
    voice_id = asset.get("voice_id")
    if not voice_id:
        return None
    columns = {row["name"] for row in db.execute("PRAGMA table_info(voice_profile)")}
    if not columns:
        return None
    row = db.execute("SELECT * FROM voice_profile WHERE id=?", (voice_id,)).fetchone()
    if not row:
        return None
    status = str(col(row, "status", "") or "").strip().lower()
    revoked_at = col(row, "revoked_at")
    if revoked_at or status in REVOKED_VOICE_STATUS:
        return {
            "code": "voice_consent_revoked",
            "asset_id": asset["asset_id"],
            "voice_id": voice_id,
            "status": status or None,
            "revoked_at": revoked_at,
            "message": "voice consent was revoked; related audio assets are blocked from delivery",
        }
    expires = _parse_when(col(row, "expires_at"))
    if expires is not None and expires < datetime.now(UTC):
        return {
            "code": "voice_consent_expired",
            "asset_id": asset["asset_id"],
            "voice_id": voice_id,
            "expires_at": col(row, "expires_at"),
            "message": "voice consent expired; renew consent before delivery",
        }
    return None


def evaluate_license_gate(
    db, tracks: EpisodeTracks, *, episode_id: str | None = None
) -> dict[str, Any]:
    total_rows = db.execute("SELECT COUNT(*) FROM audio_asset").fetchone()[0]
    columns = _asset_columns(db)
    assets: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    seen_asset_ids: set[str] = set()

    def inspect(ref, row, track_type=None):
        asset_id = row["id"] if row is not None else ref.asset_id
        if asset_id in seen_asset_ids and row is not None:
            return
        if row is None:
            unresolved.append(
                {
                    "track_type": ref.type.value if ref is not None else track_type,
                    "asset_id": asset_id,
                    "track_version": ref.version if ref is not None else None,
                    "reason": "audio_asset_row_not_found",
                }
            )
            return
        seen_asset_ids.add(asset_id)
        license_status = col(row, "license_status")
        normalized = str(license_status or "").strip().lower()
        voices_row = db.execute(
            "SELECT voice_id FROM audio_asset WHERE id=?", (asset_id,)
        ).fetchone()
        voice_id = voices_row["voice_id"] if voices_row is not None else None
        entry = {
            "asset_id": asset_id,
            "track_type": ref.type.value if ref is not None else track_type,
            "track_version": ref.version if ref is not None else None,
            "asset_version": col(row, "version"),
            "type": col(row, "type"),
            "license_status": license_status,
            "status": col(row, "status"),
            "path": col(row, "path"),
            "voice_id": voice_id,
        }
        assets.append(entry)
        if normalized in BLOCKED_LICENSE:
            code = "license_unverified" if normalized in ("", "unverified", "none") else "license_not_cleared"
            violations.append(
                {
                    "code": code,
                    "asset_id": asset_id,
                    "track_type": entry["track_type"],
                    "license_status": license_status,
                    "message": f"audio asset {asset_id!r} license_status={license_status!r} is not cleared for delivery",
                }
            )
        voice_issue = _voice_violation(db, entry)
        if voice_issue:
            violations.append(voice_issue)

    select_cols = "id,type,version,path,license_status,status,voice_id"
    for ref in tracks:
        row = db.execute(
            f"SELECT {select_cols} FROM audio_asset WHERE id=?", (ref.asset_id,)
        ).fetchone()
        inspect(ref, row)
    # If other modules added an episode link to audio_asset, include those rows too.
    if episode_id and "episode_id" in columns:
        for row in db.execute(
            f"SELECT {select_cols} FROM audio_asset WHERE episode_id=?", (episode_id,)
        ):
            inspect(None, row, track_type=col(row, "type"))

    if total_rows == 0:
        note = "audio_asset table has 0 rows; 0 assets checked (no license rows to verify)"
    elif not tracks:
        note = "cut has no separate audio tracks; 0 assets checked"
    elif not assets:
        note = "none of the referenced track asset_ids exist in audio_asset; 0 assets checked"
    else:
        note = f"{len(assets)} audio asset(s) checked"
    return {
        "passed": not violations,
        "assets_checked": len(assets),
        "assets_table_rows": int(total_rows),
        "assets": assets,
        "unresolved": unresolved,
        "violations": violations,
        "note": note,
    }
