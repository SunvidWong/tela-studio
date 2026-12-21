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
NON_NATIVE_AUDIO_TRACK_TYPES = {"dialogue", "music", "sfx"}
NATIVE_AUDIO_POLICIES = {"native", "native_music_off"}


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


def audio_expectation(
    tracks: EpisodeTracks, policy: str | None
) -> tuple[bool, str]:
    """Return ``(audio_expected, reason)`` for an episode delivery.

    Only ``dialogue``/``music``/``sfx`` lanes require per-asset license
    verification in strict mode.  Native H3 engine audio has no
    ``audio_asset`` registration path, so native-only cuts (or cuts with no
    lanes under a ``native``/``native_music_off`` policy) are reported as
    ``native_engine_audio`` and allowed in strict mode with
    ``skipped_no_assets`` plus an explanatory note.

    ``no_audio_expected`` is reserved for a future/unknown silent policy; all
    current ``AudioPolicy`` values expect some audio bed.
    """

    lane_types = {ref.type.value for ref in tracks}
    non_native = sorted(lane_types & NON_NATIVE_AUDIO_TRACK_TYPES)
    if non_native:
        return True, f"lanes:{','.join(non_native)}"
    if lane_types:
        # Native-only lane(s): the engine audio bed has no per-asset row.
        return True, "native_engine_audio"
    normalized_policy = str(policy or "").strip().lower()
    if normalized_policy in NATIVE_AUDIO_POLICIES:
        return True, "native_engine_audio"
    if normalized_policy == "external_dub":
        return True, "audio_policy:external_dub"
    return False, "no_audio_expected"


def strict_audio_license_violations(
    result: dict[str, Any],
) -> list[dict[str, Any]]:
    """Strict-mode violations for a license gate result.

    ``evaluate_license_gate`` keeps the legacy auto-mode contract (0 unknown
    rows pass with an explanatory note).  Strict delivery may not skip
    verification for ``dialogue``/``music``/``sfx`` lanes: when such lanes are
    present, 0 cut-referenced assets checked or an unresolved non-native lane
    becomes a blocking violation.  Native-only audio (and no-lane native
    policies) are allowed with ``native_engine_audio`` + a note, because the
    engine audio bed has no ``audio_asset`` registration path.
    """

    if not result.get("passed"):
        return []
    if not result.get("audio_expected"):
        return []
    if result.get("audio_expected_reason") == "native_engine_audio":
        return []
    referenced_checked = int(result.get("referenced_assets_checked") or 0)
    if referenced_checked == 0:
        return [
            {
                "code": "license_skipped_no_assets",
                "message": (
                    "strict delivery requires audio license verification for "
                    "dialogue/music/sfx lanes, but 0 cut-referenced audio assets were "
                    "checked (no audio_asset rows matched the cut lanes); register "
                    "and verify the audio assets or use mode=auto"
                ),
                "referenced_assets_checked": 0,
                "assets_table_rows": int(result.get("assets_table_rows") or 0),
                "audio_expected_reason": result.get("audio_expected_reason"),
                "skipped_no_assets": True,
            }
        ]
    violations: list[dict[str, Any]] = []
    for item in result.get("unresolved") or []:
        if item.get("track_type") not in NON_NATIVE_AUDIO_TRACK_TYPES:
            continue
        violations.append(
            {
                "code": "license_asset_unregistered",
                "asset_id": item.get("asset_id"),
                "track_type": item.get("track_type"),
                "message": (
                    f"audio asset {item.get('asset_id')!r} referenced by the cut has "
                    "no audio_asset row; strict delivery requires verified audio assets"
                ),
            }
        )
    return violations


def evaluate_license_gate(
    db,
    tracks: EpisodeTracks,
    *,
    episode_id: str | None = None,
    policy: str | None = None,
) -> dict[str, Any]:
    total_rows = db.execute("SELECT COUNT(*) FROM audio_asset").fetchone()[0]
    columns = _asset_columns(db)
    assets: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    seen_asset_ids: set[str] = set()
    referenced_asset_ids: set[str] = set()

    if policy is None and episode_id:
        try:
            episode_row = db.execute(
                """SELECT s.audio_policy AS audio_policy
                   FROM episode e JOIN series s ON s.id=e.series_id
                   WHERE e.id=?""",
                (episode_id,),
            ).fetchone()
        except Exception:  # pragma: no cover - schema tolerant
            episode_row = None
        if episode_row is not None:
            policy = episode_row["audio_policy"]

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
        if row is not None:
            referenced_asset_ids.add(ref.asset_id)
        inspect(ref, row)
    # If other modules added an episode link to audio_asset, include those rows too.
    if episode_id and "episode_id" in columns:
        for row in db.execute(
            f"SELECT {select_cols} FROM audio_asset WHERE episode_id=?", (episode_id,)
        ):
            inspect(None, row, track_type=col(row, "type"))

    audio_expected, audio_expected_reason = audio_expectation(tracks, policy)
    if total_rows == 0:
        note = "audio_asset table has 0 rows; 0 assets checked (no license rows to verify)"
    elif not assets:
        if not tracks:
            note = "cut has no separate audio tracks; 0 assets checked"
        else:
            note = "none of the referenced track asset_ids exist in audio_asset; 0 assets checked"
    else:
        referenced = len(referenced_asset_ids)
        if referenced == len(assets):
            note = f"{len(assets)} audio asset(s) checked"
        elif referenced == 0:
            note = (
                f"{len(assets)} audio asset(s) checked, but 0 referenced by cut lanes "
                "(only episode-linked audio_asset rows)"
            )
        else:
            note = (
                f"{len(assets)} audio asset(s) checked "
                f"({referenced} referenced by cut lanes)"
            )
    if len(assets) == 0 and audio_expected_reason == "native_engine_audio":
        note = (
            f"{note}; native engine audio has no per-asset license record, "
            "so strict delivery accepts it without audio_asset rows"
        )
    return {
        "passed": not violations,
        "assets_checked": len(assets),
        "referenced_assets_checked": len(referenced_asset_ids),
        "assets_table_rows": int(total_rows),
        "skipped_no_assets": len(assets) == 0,
        "audio_expected": audio_expected,
        "audio_expected_reason": audio_expected_reason,
        "assets": assets,
        "unresolved": unresolved,
        "violations": violations,
        "note": note,
    }
