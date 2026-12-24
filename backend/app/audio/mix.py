"""Mix planning for Tela Studio (plan v4.7 module 9 / 18 / 22).

Each lane (native / dialogue / music / sfx) is loudnormed to the lane target
first, stems are preserved as WAV files, the music lane is ducked by the
dialogue lane via ``sidechaincompress``, and the final mix is loudnormed to
-16 LUFS with true peak <= -1 dBTP.

This module builds plans/argv only; it never runs ffmpeg.  The actual filter
graph and argv construction lives in :mod:`backend.app.audio.timeline` so the
timeline concat and mix builders stay compatible.
"""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .contracts import AudioPolicy, EpisodeTracks, TrackRef, TrackType
from .timeline import (
    AudioLaneInput,
    DuckingSettings,
    LoudnormSettings,
    TimelineError,
    build_lane_loudnorm_command,
    build_mix_command,
    ensure_output_path,
    join_path,
    validate_path_arg,
)


class MixError(ValueError):
    """Invalid mix plan input."""


def _check_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MixError(f"{name} must be a number, got {type(value).__name__}")
    number = float(value)
    if not math.isfinite(number):
        raise MixError(f"{name} must be finite")
    return number


@dataclass(frozen=True)
class MixLane:
    """One audio lane fed into the mix plan."""

    track_type: TrackType
    path: str
    asset_id: str | None = None
    version: int | str | None = None
    gain_db: float = 0.0
    start_sec: float = 0.0

    def __post_init__(self) -> None:
        try:
            track_type = TrackType.parse(self.track_type)
        except ValueError as exc:
            raise MixError(str(exc)) from exc
        object.__setattr__(self, "track_type", track_type)
        try:
            path = validate_path_arg(self.path, field_name="lane path")
        except TimelineError as exc:
            raise MixError(str(exc)) from exc
        object.__setattr__(self, "path", path)
        if self.asset_id is not None:
            if not isinstance(self.asset_id, str) or not self.asset_id.strip():
                raise MixError("asset_id must be a non-empty string or None")
            if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in self.asset_id):
                raise MixError("asset_id must not contain control characters")
        if self.version is not None:
            if isinstance(self.version, bool) or not isinstance(self.version, (int, str)):
                raise MixError("version must be int, str or None")
            if isinstance(self.version, int) and self.version < 1:
                raise MixError("version must be >= 1")
            if isinstance(self.version, str) and not self.version.strip():
                raise MixError("version must not be blank")
        gain = _check_number(self.gain_db, "gain_db")
        if not (-60.0 <= gain <= 24.0):
            raise MixError("gain_db must be within [-60, 24] dB")
        start = _check_number(self.start_sec, "start_sec")
        if start < 0:
            raise MixError("start_sec must be >= 0")

    @classmethod
    def from_track(
        cls,
        ref: TrackRef,
        *,
        path: str | None = None,
        gain_db: float = 0.0,
        start_sec: float = 0.0,
    ) -> MixLane:
        resolved = path if path is not None else ref.path
        if resolved is None:
            raise MixError(
                f"track {ref.type.value!r} ({ref.asset_id}) has no path; "
                "resolve the asset path before mixing"
            )
        return cls(
            track_type=ref.type,
            path=resolved,
            asset_id=ref.asset_id,
            version=ref.version,
            gain_db=gain_db,
            start_sec=start_sec,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "track_type": self.track_type.value,
            "path": self.path,
            "asset_id": self.asset_id,
            "version": self.version,
            "gain_db": self.gain_db,
            "start_sec": self.start_sec,
        }


def _coerce_lane(item: Any) -> MixLane:
    if isinstance(item, MixLane):
        return item
    if isinstance(item, TrackRef):
        return MixLane.from_track(item)
    if isinstance(item, Mapping):
        data = dict(item)
        if "track_type" not in data and "type" in data:
            data["track_type"] = data.pop("type")
        allowed = {"track_type", "path", "asset_id", "version", "gain_db", "start_sec"}
        unknown = set(data.keys()) - allowed
        if unknown:
            raise MixError(f"unknown MixLane field(s): {', '.join(sorted(unknown))}")
        if "track_type" not in data or "path" not in data:
            raise MixError("MixLane mapping requires 'track_type' and 'path'")
        try:
            return MixLane(**data)
        except TypeError as exc:
            raise MixError(f"invalid MixLane: {exc}") from exc
    raise MixError(
        f"lane must be MixLane, TrackRef or mapping, got {type(item).__name__}"
    )


@dataclass(frozen=True)
class MixPlan:
    """Complete, serializable mix plan with stems + final mix commands."""

    lanes: tuple[MixLane, ...]
    output_path: str
    stems_dir: str | None
    lane_loudnorm: LoudnormSettings
    master_loudnorm: LoudnormSettings
    ducking: DuckingSettings
    audio_policy: AudioPolicy | None = None
    sample_rate: int = 48000
    audio_codec: str = "aac"
    audio_bitrate: str = "192k"
    max_duration_sec: float | None = None
    preserve_stems: bool = False
    allowed_roots: tuple[str, ...] | None = None
    warnings: tuple[str, ...] = ()

    def lane_for(self, track_type: TrackType | str) -> MixLane | None:
        wanted = TrackType.parse(track_type)
        for lane in self.lanes:
            if lane.track_type is wanted:
                return lane
        return None

    def stem_path(self, track_type: TrackType | str) -> str | None:
        if not self.preserve_stems or self.stems_dir is None:
            return None
        wanted = TrackType.parse(track_type)
        if self.lane_for(wanted) is None:
            return None
        return join_path(self.stems_dir, f"{wanted.value}_stem.wav")

    def stem_paths(self) -> dict[TrackType, str]:
        result: dict[TrackType, str] = {}
        if not self.preserve_stems or self.stems_dir is None:
            return result
        for lane in self.lanes:
            path = self.stem_path(lane.track_type)
            if path is not None:
                result[lane.track_type] = path
        return result

    def stem_commands(self, *, ffmpeg: str = "ffmpeg") -> list[list[str]]:
        if not self.preserve_stems or self.stems_dir is None:
            return []
        commands: list[list[str]] = []
        for lane in self.lanes:
            stem = self.stem_path(lane.track_type)
            assert stem is not None
            commands.append(
                build_lane_loudnorm_command(
                    lane.path,
                    stem,
                    allowed_roots=self.allowed_roots,
                    ffmpeg=ffmpeg,
                    lane_loudnorm=self.lane_loudnorm,
                    sample_rate=self.sample_rate,
                    gain_db=lane.gain_db,
                    start_sec=lane.start_sec,
                    audio_codec="pcm_s16le",
                    max_duration_sec=self.max_duration_sec,
                )
            )
        return commands

    def mix_command(self, *, ffmpeg: str = "ffmpeg") -> list[str]:
        inputs = [
            AudioLaneInput(
                track_type=lane.track_type,
                path=lane.path,
                gain_db=lane.gain_db,
                start_sec=lane.start_sec,
            )
            for lane in self.lanes
        ]
        return build_mix_command(
            inputs,
            self.output_path,
            allowed_roots=self.allowed_roots,
            ffmpeg=ffmpeg,
            lane_loudnorm=self.lane_loudnorm,
            master_loudnorm=self.master_loudnorm,
            ducking=self.ducking,
            sample_rate=self.sample_rate,
            audio_codec=self.audio_codec,
            audio_bitrate=self.audio_bitrate,
            final_loudnorm=True,
            max_duration_sec=self.max_duration_sec,
        )

    def all_commands(self, *, ffmpeg: str = "ffmpeg") -> list[list[str]]:
        return [*self.stem_commands(ffmpeg=ffmpeg), self.mix_command(ffmpeg=ffmpeg)]

    def to_dict(self) -> dict[str, Any]:
        return {
            "lanes": [lane.to_dict() for lane in self.lanes],
            "output_path": self.output_path,
            "stems_dir": self.stems_dir,
            "lane_loudnorm": dataclasses.asdict(self.lane_loudnorm),
            "master_loudnorm": dataclasses.asdict(self.master_loudnorm),
            "ducking": dataclasses.asdict(self.ducking),
            "audio_policy": self.audio_policy.value if self.audio_policy else None,
            "sample_rate": self.sample_rate,
            "audio_codec": self.audio_codec,
            "audio_bitrate": self.audio_bitrate,
            "max_duration_sec": self.max_duration_sec,
            "preserve_stems": self.preserve_stems,
            "warnings": list(self.warnings),
        }


def build_mix_plan(
    tracks: EpisodeTracks | Sequence[Any],
    output_path: str,
    *,
    stems_dir: str | None = None,
    audio_policy: AudioPolicy | str | None = None,
    allowed_roots: Sequence[str] | None = None,
    lane_loudnorm: LoudnormSettings | None = None,
    master_loudnorm: LoudnormSettings | None = None,
    ducking: DuckingSettings | bool | None = None,
    sample_rate: int = 48000,
    audio_codec: str = "aac",
    audio_bitrate: str = "192k",
    max_duration_sec: float | None = None,
    preserve_stems: bool | None = None,
) -> MixPlan:
    """Validate lanes/settings and build a reusable :class:`MixPlan`.

    ``tracks`` accepts an :class:`EpisodeTracks`, a sequence of
    :class:`TrackRef`, :class:`MixLane` or mappings.  Output and stems paths
    are validated against ``allowed_roots`` (default ``TELA_WORKBENCH_ROOT`` or ``D:\\TelaStudio``).
    """

    if isinstance(tracks, EpisodeTracks):
        raw_items: list[Any] = list(tracks.tracks)
    elif isinstance(tracks, (str, bytes)) or not isinstance(tracks, Iterable):
        raise MixError("tracks must be EpisodeTracks or a sequence of lanes")
    else:
        raw_items = list(tracks)
    if not raw_items:
        raise MixError("mix plan requires at least one lane")
    lanes = tuple(_coerce_lane(item) for item in raw_items)
    seen: set[TrackType] = set()
    for lane in lanes:
        if lane.track_type in seen:
            raise MixError(
                f"duplicate lane type {lane.track_type.value!r} in mix plan"
            )
        seen.add(lane.track_type)

    roots = tuple(allowed_roots) if allowed_roots is not None else None
    try:
        validated_output = ensure_output_path(output_path, roots)
    except TimelineError as exc:
        raise MixError(str(exc)) from exc

    validated_stems_dir: str | None = None
    if stems_dir is not None:
        try:
            validated_stems_dir = ensure_output_path(stems_dir, roots)
        except TimelineError as exc:
            raise MixError(str(exc)) from exc

    if preserve_stems is None:
        keep_stems = validated_stems_dir is not None
    else:
        if not isinstance(preserve_stems, bool):
            raise MixError("preserve_stems must be a bool or None")
        keep_stems = preserve_stems
    if keep_stems and validated_stems_dir is None:
        raise MixError("preserve_stems=True requires stems_dir")

    try:
        lane_target = lane_loudnorm or LoudnormSettings.lane_default()
        master_target = master_loudnorm or LoudnormSettings.master_default()
    except TimelineError as exc:
        raise MixError(str(exc)) from exc
    if not isinstance(lane_target, LoudnormSettings):
        raise MixError("lane_loudnorm must be LoudnormSettings")
    if not isinstance(master_target, LoudnormSettings):
        raise MixError("master_loudnorm must be LoudnormSettings")

    rate = int(_check_number(sample_rate, "sample_rate"))
    if rate < 8000:
        raise MixError("sample_rate must be >= 8000")
    if sample_rate != rate:
        raise MixError("sample_rate must be an integer")
    if not isinstance(audio_codec, str) or not audio_codec.strip():
        raise MixError("audio_codec must be a non-empty string")
    if not isinstance(audio_bitrate, str) or not audio_bitrate.strip():
        raise MixError("audio_bitrate must be a non-empty string")
    limit: float | None = None
    if max_duration_sec is not None:
        limit = _check_number(max_duration_sec, "max_duration_sec")
        if limit <= 0:
            raise MixError("max_duration_sec must be > 0")

    policy: AudioPolicy | None = None
    if audio_policy is not None:
        try:
            policy = AudioPolicy.parse(audio_policy)
        except ValueError as exc:
            raise MixError(str(exc)) from exc

    if ducking is None:
        duck = DuckingSettings(enabled=True)
    elif isinstance(ducking, bool):
        duck = DuckingSettings(enabled=ducking)
    elif isinstance(ducking, DuckingSettings):
        duck = ducking
    else:
        raise MixError("ducking must be DuckingSettings, bool or None")

    warnings: list[str] = []
    has_dialogue = any(lane.track_type is TrackType.DIALOGUE for lane in lanes)
    has_music = any(lane.track_type is TrackType.MUSIC for lane in lanes)
    if policy is AudioPolicy.NATIVE and has_music:
        warnings.append(
            "double music risk: audio_policy=native already contains H3 music; "
            "use native_music_off before adding a music lane"
        )
    if policy is AudioPolicy.EXTERNAL_DUB and has_dialogue:
        warnings.append(
            "external_dub policy with a separate dialogue lane: confirm the "
            "dialogue lane replaces rather than doubles the native audio"
        )
    if duck.enabled and not (has_dialogue and has_music):
        missing = []
        if not has_dialogue:
            missing.append("dialogue")
        if not has_music:
            missing.append("music")
        warnings.append(
            "ducking disabled: sidechain requires dialogue + music lanes "
            f"(missing: {', '.join(missing)})"
        )
        duck = dataclasses.replace(duck, enabled=False)

    return MixPlan(
        lanes=lanes,
        output_path=validated_output,
        stems_dir=validated_stems_dir,
        lane_loudnorm=lane_target,
        master_loudnorm=master_target,
        ducking=duck,
        audio_policy=policy,
        sample_rate=rate,
        audio_codec=audio_codec,
        audio_bitrate=audio_bitrate,
        max_duration_sec=limit,
        preserve_stems=keep_stems,
        allowed_roots=roots,
        warnings=tuple(warnings),
    )
