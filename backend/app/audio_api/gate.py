"""Delivery gate for audio assets (plan v4.7 sections 18/19/22).

Music/SFX assets default to ``license_status='unverified'`` and may not enter
``delivered`` until verified; assets whose voice consent was revoked (or whose
dubbing job was marked stale) are blocked as well.  ``can_deliver`` is a pure
helper; ``verify_assets_for_delivery`` adds DB lookups and episode cut checks.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from ..audio.contracts import AudioContractError, EpisodeTracks
from .consent import evaluate_consent

BLOCKED_STATUSES = frozenset({"stale", "revoked", "failed", "cancelled", "quarantined"})
VOICE_ASSET_TYPES = frozenset({"voice", "dubbing", "dub", "lipsync"})


@dataclass(frozen=True)
class DeliveryDecision:
    asset_id: str | None
    allowed: bool
    reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "asset_id": self.asset_id,
            "allowed": self.allowed,
            "reasons": list(self.reasons),
        }


def _asset_mapping(asset: Any) -> dict[str, Any]:
    if isinstance(asset, Mapping):
        data = dict(asset)
    else:
        data = dict(asset)
    metadata = data.get("metadata")
    if metadata is None and data.get("metadata_json"):
        try:
            metadata = json.loads(data["metadata_json"])
        except (TypeError, ValueError):
            metadata = {}
    data["metadata"] = metadata if isinstance(metadata, dict) else {}
    return data


def referenced_voice_ids(asset: Any) -> list[str]:
    data = _asset_mapping(asset)
    ids: list[str] = []

    def add(value: Any) -> None:
        if isinstance(value, str) and value and value not in ids:
            ids.append(value)

    add(data.get("voice_id"))
    metadata = data.get("metadata") or {}
    add(metadata.get("voice_id"))
    voice_ids = metadata.get("voice_ids")
    if isinstance(voice_ids, (list, tuple, set)):
        for value in voice_ids:
            add(value)
    voice_map = metadata.get("voice_map")
    if isinstance(voice_map, Mapping):
        for value in voice_map.values():
            add(value)
    return ids


VoiceLookup = Mapping[str, Any] | Callable[[str], Any] | None


def can_deliver(asset: Any, voices: VoiceLookup = None) -> DeliveryDecision:
    """Decide whether one audio asset may be delivered.

    ``voices`` may be a ``{voice_id: voice_row}`` mapping or a callable; when
    it is ``None`` the voice consent checks are skipped (pure asset check).
    """

    data = _asset_mapping(asset)
    asset_id = data.get("id")
    reasons: list[str] = []

    license_status = str(data.get("license_status") or "unverified").strip().lower()
    if license_status != "verified":
        reasons.append(f"license_{license_status or 'unverified'}")

    status = str(data.get("status") or "").strip().lower()
    if data.get("stale_at") or status == "stale":
        reasons.append("asset_stale")
    elif status in BLOCKED_STATUSES:
        reasons.append(f"asset_{status}")

    if voices is not None:
        for voice_id in referenced_voice_ids(data):
            voice = voices.get(voice_id) if isinstance(voices, Mapping) else voices(voice_id)
            if not voice:
                reasons.append("voice_missing")
                continue
            voice_data = dict(voice) if not isinstance(voice, Mapping) else voice
            reasons.extend(evaluate_consent(voice_data, "dubbing"))

    unique = tuple(dict.fromkeys(reasons))
    return DeliveryDecision(asset_id=asset_id, allowed=not unique, reasons=unique)


def verify_assets_for_delivery(
    db,
    *,
    episode_id: str | None = None,
    asset_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Evaluate all assets of an episode / id list plus latest cut tracks."""

    assets: dict[str, dict[str, Any]] = {}
    missing: list[str] = []
    extra_reasons: dict[str, list[str]] = {}

    def load(asset_id: str) -> dict[str, Any] | None:
        if asset_id in assets:
            return assets[asset_id]
        row = db.execute("SELECT * FROM audio_asset WHERE id=?", (asset_id,)).fetchone()
        if row is None:
            return None
        data = dict(row)
        assets[asset_id] = data
        return data

    for asset_id in asset_ids or []:
        if load(asset_id) is None and asset_id not in missing:
            missing.append(asset_id)

    if episode_id is not None:
        for row in db.execute(
            "SELECT * FROM audio_asset WHERE episode_id=?", (episode_id,)
        ):
            data = dict(row)
            assets[data["id"]] = data
        cut = db.execute(
            "SELECT * FROM episode_cut WHERE episode_id=? "
            "ORDER BY version DESC, created_at DESC, rowid DESC LIMIT 1",
            (episode_id,),
        ).fetchone()
        if cut is not None:
            try:
                tracks = EpisodeTracks.from_json(cut["tracks_json"] or "[]")
            except (AudioContractError, TypeError, ValueError):
                extra_reasons.setdefault("__cut__", []).append("invalid_tracks")
                tracks = None
            if tracks is not None:
                for ref in tracks:
                    asset = load(ref.asset_id)
                    if asset is None:
                        if ref.asset_id not in missing:
                            missing.append(ref.asset_id)
                    else:
                        version = asset.get("version") or 1
                        if ref.version != version:
                            extra_reasons.setdefault(ref.asset_id, []).append(
                                "track_version_mismatch"
                            )

    voices = {
        row["id"]: dict(row) for row in db.execute("SELECT * FROM voice_profile")
    }
    allowed: list[str] = []
    blocked: list[dict[str, Any]] = []
    for asset_id in sorted(assets):
        decision = can_deliver(assets[asset_id], voices=voices)
        reasons = list(decision.reasons) + extra_reasons.get(asset_id, [])
        reasons = list(dict.fromkeys(reasons))
        if reasons:
            blocked.append({"asset_id": asset_id, "reasons": reasons})
        else:
            allowed.append(asset_id)
    for asset_id in missing:
        blocked.append({"asset_id": asset_id, "reasons": ["asset_missing"]})
    for key, reasons in extra_reasons.items():
        if key.startswith("__"):
            blocked.append({"asset_id": None, "reasons": list(dict.fromkeys(reasons))})
    return {
        "ok": not blocked,
        "episode_id": episode_id,
        "checked": len(assets) + len(missing),
        "allowed": allowed,
        "blocked": blocked,
    }
