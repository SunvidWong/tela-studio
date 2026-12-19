"""Audio contracts for Tela Studio (H3 development plan v4.7, sections 4/22).

This module is intentionally self-contained: it only uses the Python standard
library so it can be imported and tested without the rest of the backend.

Contracts covered
-----------------
* ``AudioPolicy``: series-level ``audio_policy``
  (``native`` / ``native_music_off`` / ``external_dub``).
* ``TrackType``: ``native`` / ``dialogue`` / ``music`` / ``sfx`` lanes.
* ``TrackRef``: one ``episode_cut.tracks[]`` entry (asset id + version + path).
* ``EpisodeTracks``: the frozen list/mapping of tracks with validation,
  serialization, fingerprinting and stale/409 detection (``is_stale`` /
  ``diff_tracks``).

The stale rule from the plan: changing any audio lane (native / dialogue /
music / sfx, asset id or version) after a cut was approved makes the cut and
its approvals stale; the API layer turns ``is_stale() == True`` into HTTP 409.
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterable, Iterator, Mapping, Sequence


class AudioContractError(ValueError):
    """Raised when an audio contract object is malformed."""


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class AudioPolicy(str, Enum):
    """Series-level audio policy (plan section 4.1 / 22)."""

    NATIVE = "native"
    NATIVE_MUSIC_OFF = "native_music_off"
    EXTERNAL_DUB = "external_dub"

    @classmethod
    def parse(cls, value: "AudioPolicy | str") -> "AudioPolicy":
        if isinstance(value, cls):
            return value
        if not isinstance(value, str):
            raise AudioContractError(
                f"audio_policy must be a string, got {type(value).__name__}"
            )
        normalized = value.strip().lower()
        try:
            return cls(normalized)
        except ValueError as exc:
            allowed = ", ".join(member.value for member in cls)
            raise AudioContractError(
                f"invalid audio_policy {value!r}; allowed: {allowed}"
            ) from exc


class TrackType(str, Enum):
    """Audio lane type inside ``episode_cut.tracks[]``."""

    NATIVE = "native"
    DIALOGUE = "dialogue"
    MUSIC = "music"
    SFX = "sfx"

    @classmethod
    def parse(cls, value: "TrackType | str") -> "TrackType":
        if isinstance(value, cls):
            return value
        if not isinstance(value, str):
            raise AudioContractError(
                f"track type must be a string, got {type(value).__name__}"
            )
        normalized = value.strip().lower()
        try:
            return cls(normalized)
        except ValueError as exc:
            allowed = ", ".join(member.value for member in cls)
            raise AudioContractError(
                f"invalid track type {value!r}; allowed: {allowed}"
            ) from exc


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def _check_text(value: Any, field_name: str, *, max_length: int = 512) -> str:
    if not isinstance(value, str):
        raise AudioContractError(
            f"{field_name} must be a string, got {type(value).__name__}"
        )
    if not value.strip():
        raise AudioContractError(f"{field_name} must not be empty")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise AudioContractError(f"{field_name} must not contain control characters")
    if len(value) > max_length:
        raise AudioContractError(
            f"{field_name} is too long ({len(value)} > {max_length})"
        )
    return value


def _normalize_version(value: Any) -> "int | str":
    """Normalize a track version.

    Positive integers and numeric strings become ``int`` so that JSON
    round-trips and DB rows compare equal (``"2"`` == ``2``).  Non-numeric
    versions (e.g. content hashes) are kept as trimmed strings.
    """

    if isinstance(value, bool):
        raise AudioContractError("version must be a positive integer or non-empty string")
    if isinstance(value, int):
        if value < 1:
            raise AudioContractError("version must be >= 1")
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise AudioContractError("version must not be empty")
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
            raise AudioContractError("version must not contain control characters")
        if len(text) > 128:
            raise AudioContractError("version is too long")
        if text.isdigit():
            number = int(text)
            if number < 1:
                raise AudioContractError("version must be >= 1")
            return number
        return text
    raise AudioContractError(
        f"version must be a positive integer or non-empty string, got {type(value).__name__}"
    )


def _normalize_path(value: Any) -> "str | None":
    if value is None:
        return None
    if not isinstance(value, (str, bytes)) and hasattr(value, "__fspath__"):
        value = value.__fspath__()  # pathlib.Path
    if isinstance(value, bytes):
        raise AudioContractError("path must be a text string")
    if not isinstance(value, str):
        raise AudioContractError(f"path must be a string, got {type(value).__name__}")
    if not value.strip():
        raise AudioContractError("path must not be blank when provided")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise AudioContractError("path must not contain control characters")
    return value


def _normalize_meta(meta: Any) -> dict[str, Any]:
    if meta is None:
        return {}
    if not isinstance(meta, Mapping):
        raise AudioContractError(
            f"meta must be a mapping, got {type(meta).__name__}"
        )
    copied = copy.deepcopy(dict(meta))
    for key in copied:
        if not isinstance(key, str):
            raise AudioContractError("meta keys must be strings")
    # Validate JSON serializability early so persistence never fails later.
    try:
        json.dumps(copied, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise AudioContractError(f"meta must be JSON-serializable: {exc}") from exc
    return copied


# ---------------------------------------------------------------------------
# TrackRef
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TrackRef:
    """One audio lane reference inside an ``episode_cut``."""

    type: TrackType
    asset_id: str
    version: int | str
    path: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "type", TrackType.parse(self.type))
        object.__setattr__(
            self, "asset_id", _check_text(self.asset_id, "asset_id", max_length=256)
        )
        object.__setattr__(self, "version", _normalize_version(self.version))
        object.__setattr__(self, "path", _normalize_path(self.path))
        object.__setattr__(self, "meta", _normalize_meta(self.meta))

    @property
    def track_type(self) -> TrackType:
        """Alias avoiding the builtin ``type`` name in callers."""

        return self.type

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "type": self.type.value,
            "asset_id": self.asset_id,
            "version": self.version,
        }
        if self.path is not None:
            payload["path"] = self.path
        if self.meta:
            payload["meta"] = copy.deepcopy(self.meta)
        return payload

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TrackRef":
        if not isinstance(data, Mapping):
            raise AudioContractError(
                f"TrackRef must be a mapping, got {type(data).__name__}"
            )
        allowed = {"type", "track_type", "asset_id", "version", "path", "meta"}
        unknown = set(data.keys()) - allowed
        if unknown:
            raise AudioContractError(
                f"unknown TrackRef field(s): {', '.join(sorted(unknown))}"
            )
        if "type" in data and "track_type" in data:
            if TrackType.parse(data["type"]) is not TrackType.parse(data["track_type"]):
                raise AudioContractError(
                    "'type' and 'track_type' disagree in TrackRef payload"
                )
        raw_type = data.get("type", data.get("track_type"))
        if raw_type is None:
            raise AudioContractError("TrackRef requires 'type'")
        for required in ("asset_id", "version"):
            if required not in data:
                raise AudioContractError(f"TrackRef requires {required!r}")
        return cls(
            type=TrackType.parse(raw_type),
            asset_id=data["asset_id"],
            version=data["version"],
            path=data.get("path"),
            meta=data.get("meta") or {},
        )


# ---------------------------------------------------------------------------
# Track diff / stale detection
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TrackDiff:
    """One difference between a baseline ``EpisodeTracks`` and current one."""

    kind: str  # "added" | "removed" | "changed"
    type: TrackType
    before: TrackRef | None = None
    after: TrackRef | None = None
    fields_changed: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "type": self.type.value,
            "before": self.before.to_dict() if self.before else None,
            "after": self.after.to_dict() if self.after else None,
            "fields_changed": list(self.fields_changed),
        }


def _track_fields_differ(before: TrackRef, after: TrackRef) -> tuple[str, ...]:
    changed: list[str] = []
    if before.asset_id != after.asset_id:
        changed.append("asset_id")
    if before.version != after.version:
        changed.append("version")
    if before.path != after.path:
        changed.append("path")
    if before.meta != after.meta:
        changed.append("meta")
    return tuple(changed)


# ---------------------------------------------------------------------------
# EpisodeTracks
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EpisodeTracks:
    """Ordered audio tracks attached to an ``episode_cut``.

    A track list must contain at most one lane per ``TrackType`` and every
    lane must have an ``asset_id`` and a ``version``.  An empty track list is
    allowed (for example a cut that only uses native clip audio and has not
    frozen separate lanes yet).
    """

    tracks: tuple[TrackRef, ...] = ()

    def __post_init__(self) -> None:
        if isinstance(self.tracks, EpisodeTracks):
            raw = self.tracks.tracks
        elif isinstance(self.tracks, Mapping):
            mapped: list[TrackRef] = []
            for key, value in self.tracks.items():
                key_type = TrackType.parse(key)
                if isinstance(value, TrackRef):
                    if value.type is not key_type:
                        raise AudioContractError(
                            f"mapping key {key_type.value!r} disagrees with "
                            f"track type {value.type.value!r}"
                        )
                    mapped.append(value)
                elif isinstance(value, Mapping):
                    data = dict(value)
                    entry_type = TrackType.parse(data.get("type", key_type))
                    if entry_type is not key_type:
                        raise AudioContractError(
                            f"mapping key {key_type.value!r} disagrees with "
                            f"entry type {entry_type.value!r}"
                        )
                    data["type"] = key_type
                    mapped.append(TrackRef.from_dict(data))
                else:
                    raise AudioContractError(
                        f"track entry for {key!r} must be TrackRef or mapping"
                    )
            raw = tuple(mapped)
        elif isinstance(self.tracks, Iterable) and not isinstance(
            self.tracks, (str, bytes)
        ):
            items = list(self.tracks)
            converted: list[TrackRef] = []
            for item in items:
                if isinstance(item, TrackRef):
                    converted.append(item)
                elif isinstance(item, Mapping):
                    converted.append(TrackRef.from_dict(item))
                else:
                    raise AudioContractError(
                        "tracks entries must be TrackRef or mapping, got "
                        f"{type(item).__name__}"
                    )
            raw = tuple(converted)
        else:
            raise AudioContractError(
                f"tracks must be a sequence or mapping, got {type(self.tracks).__name__}"
            )
        # Reject duplicate lane types: episode_cut.tracks[] is one lane per type.
        seen: dict[TrackType, TrackRef] = {}
        for ref in raw:
            if ref.type in seen:
                raise AudioContractError(
                    f"duplicate track type {ref.type.value!r}; "
                    "episode_cut.tracks[] allows one lane per type"
                )
            seen[ref.type] = ref
        object.__setattr__(self, "tracks", raw)

    # -- container behaviour -------------------------------------------------

    def __iter__(self) -> Iterator[TrackRef]:
        return iter(self.tracks)

    def __len__(self) -> int:
        return len(self.tracks)

    def __bool__(self) -> bool:
        return bool(self.tracks)

    def __getitem__(self, track_type: "TrackType | str") -> TrackRef:
        found = self.get(track_type)
        if found is None:
            raise KeyError(TrackType.parse(track_type).value)
        return found

    def get(self, track_type: "TrackType | str") -> TrackRef | None:
        wanted = TrackType.parse(track_type)
        for ref in self.tracks:
            if ref.type is wanted:
                return ref
        return None

    def require(self, track_type: "TrackType | str") -> TrackRef:
        wanted = TrackType.parse(track_type)
        found = self.get(wanted)
        if found is None:
            raise AudioContractError(f"track type {wanted.value!r} is required but missing")
        return found

    def has(self, track_type: "TrackType | str") -> bool:
        return self.get(track_type) is not None

    @property
    def types(self) -> tuple[TrackType, ...]:
        return tuple(ref.type for ref in self.tracks)

    def by_type(self) -> dict[TrackType, TrackRef]:
        return {ref.type: ref for ref in self.tracks}

    def to_list(self) -> list[dict[str, Any]]:
        return [ref.to_dict() for ref in self.tracks]

    # -- serialization -------------------------------------------------------

    SCHEMA_VERSION = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.SCHEMA_VERSION,
            "tracks": self.to_list(),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True)

    @classmethod
    def from_list(cls, tracks: Sequence[Any]) -> "EpisodeTracks":
        if isinstance(tracks, (str, bytes)) or not isinstance(tracks, Iterable):
            raise AudioContractError("tracks must be a list")
        return cls(tuple(tracks))

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, Any]) -> "EpisodeTracks":
        """Build from ``{type: TrackRef | dict}``."""

        if not isinstance(mapping, Mapping):
            raise AudioContractError("from_mapping expects a mapping")
        entries = []
        for raw_type, value in mapping.items():
            key_type = TrackType.parse(raw_type)
            if isinstance(value, TrackRef):
                if value.type is not key_type:
                    raise AudioContractError(
                        f"mapping key {key_type.value!r} disagrees with "
                        f"track type {value.type.value!r}"
                    )
                entries.append(value)
            elif isinstance(value, Mapping):
                data = dict(value)
                if "type" in data and TrackType.parse(data["type"]) is not key_type:
                    raise AudioContractError(
                        f"mapping key {raw_type!r} disagrees with entry type {data['type']!r}"
                    )
                data["type"] = key_type
                entries.append(TrackRef.from_dict(data))
            else:
                raise AudioContractError(
                    f"track entry for {raw_type!r} must be TrackRef or mapping"
                )
        return cls(tuple(entries))

    @classmethod
    def from_dict(cls, data: Any) -> "EpisodeTracks":
        if isinstance(data, EpisodeTracks):
            return data
        if isinstance(data, Mapping):
            if "tracks" in data:
                allowed = {"tracks", "schema_version"}
                unknown = set(data.keys()) - allowed
                if unknown:
                    raise AudioContractError(
                        f"unknown EpisodeTracks field(s): {', '.join(sorted(unknown))}"
                    )
                version = data.get("schema_version", cls.SCHEMA_VERSION)
                if version != cls.SCHEMA_VERSION:
                    raise AudioContractError(
                        f"unsupported EpisodeTracks schema_version {version!r}"
                    )
                tracks = data["tracks"]
                if not isinstance(tracks, list):
                    raise AudioContractError("'tracks' must be a list")
                return cls(tuple(tracks))
            # Mapping of type -> track.
            return cls.from_mapping(data)
        if isinstance(data, (list, tuple)):
            return cls(tuple(data))
        raise AudioContractError(
            f"cannot build EpisodeTracks from {type(data).__name__}"
        )

    @classmethod
    def from_json(cls, payload: str) -> "EpisodeTracks":
        try:
            data = json.loads(payload)
        except (TypeError, ValueError) as exc:
            raise AudioContractError(f"invalid EpisodeTracks JSON: {exc}") from exc
        return cls.from_dict(data)

    @classmethod
    def coerce(cls, value: Any) -> "EpisodeTracks | None":
        """Best-effort conversion of persisted/API data to EpisodeTracks."""

        if value is None:
            return None
        if isinstance(value, cls):
            return value
        return cls.from_dict(value)

    # -- change detection ----------------------------------------------------

    def diff_tracks(self, against: "EpisodeTracks | None") -> list[TrackDiff]:
        """Return changes from ``against`` (baseline) to ``self`` (current)."""

        baseline = self.coerce(against)
        base_map: dict[TrackType, TrackRef] = (
            baseline.by_type() if baseline is not None else {}
        )
        current_map = self.by_type()
        diffs: list[TrackDiff] = []
        for track_type in TrackType:
            before = base_map.get(track_type)
            after = current_map.get(track_type)
            if before is None and after is None:
                continue
            if before is None and after is not None:
                diffs.append(TrackDiff("added", track_type, None, after))
            elif before is not None and after is None:
                diffs.append(TrackDiff("removed", track_type, before, None))
            else:
                assert before is not None and after is not None
                changed = _track_fields_differ(before, after)
                if changed:
                    diffs.append(
                        TrackDiff("changed", track_type, before, after, changed)
                    )
        return diffs

    def is_stale(self, against: "EpisodeTracks | None") -> bool:
        """True when the current tracks differ from the approved baseline.

        ``against=None`` means there is no frozen/approved snapshot yet, which
        is treated as stale (an approval cannot be reused).
        """

        baseline = self.coerce(against)
        if baseline is None:
            return True
        return bool(self.diff_tracks(baseline))

    def fingerprint(self) -> str:
        """Stable digest of all lanes (asset id, version, path, meta)."""

        canonical = sorted(
            (ref.to_dict() for ref in self.tracks),
            key=lambda item: item["type"],
        )
        payload = json.dumps(
            canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    # -- convenience builders ------------------------------------------------

    def with_track(self, track: "TrackRef | Mapping[str, Any]") -> "EpisodeTracks":
        ref = track if isinstance(track, TrackRef) else TrackRef.from_dict(track)
        replaced = [existing for existing in self.tracks if existing.type is not ref.type]
        replaced.append(ref)
        return EpisodeTracks(tuple(replaced))

    def without_track(self, track_type: "TrackType | str") -> "EpisodeTracks":
        wanted = TrackType.parse(track_type)
        return EpisodeTracks(
            tuple(ref for ref in self.tracks if ref.type is not wanted)
        )
