"""Required audio lanes per series ``audio_policy``."""

from __future__ import annotations

from collections.abc import Iterable

POLICY_REQUIRED_TRACKS: dict[str, tuple[str, ...]] = {
    "native": (),
    "native_music_off": ("music",),
    "external_dub": ("dialogue",),
}


def required_tracks_for(policy: str, override: Iterable[str] | None = None) -> list[str]:
    if override is not None:
        result: list[str] = []
        for item in override:
            name = str(item)
            if name not in result:
                result.append(name)
        return result
    return list(POLICY_REQUIRED_TRACKS.get(str(policy), ()))
