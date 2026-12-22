"""Build ``AudioAdapters`` from env/config mode switches.

Defaults stay deterministic fakes (``mock``); ``http`` and ``command`` modes
are explicit opt-ins and can be mixed per capability::

    TELA_AUDIO_ADAPTER_MODE=mock
    TELA_MUSIC_ADAPTER_MODE=http
    TELA_TTS_ADAPTER_MODE=command
"""

from __future__ import annotations

from typing import Any

import httpx

from ..core.config import Settings, adapter_mode
from .adapters import (
    AudioAdapters,
    FakeMusicProvider,
    FakeTTSProvider,
    FakeVoiceCloner,
    FakeVoiceDesigner,
)
from .command_adapters import (
    CommandMusicProvider,
    CommandTTSProvider,
    CommandVoiceCloner,
    CommandVoiceDesigner,
    load_command_config,
)
from .http_adapters import (
    HttpMusicProvider,
    HttpTTSProvider,
    HttpVoiceCloner,
    HttpVoiceDesigner,
    load_http_config,
)
from .lipsync_backends import build_lipsync_adapter
from .translation import build_translation_adapter

AUDIO_ADAPTER_MODES = ("mock", "http", "command")
CAPABILITIES = ("music", "sfx", "tts", "voice_design", "voice_clone")
_CAP_ENV = {
    "music": "TELA_MUSIC_ADAPTER_MODE",
    "sfx": "TELA_SFX_ADAPTER_MODE",
    "tts": "TELA_TTS_ADAPTER_MODE",
    "voice_design": "TELA_VOICE_DESIGN_ADAPTER_MODE",
    "voice_clone": "TELA_VOICE_CLONE_ADAPTER_MODE",
}


def resolve_audio_modes(settings: Settings | None = None) -> dict[str, str]:
    global_mode = adapter_mode(
        settings, "audio_adapter_mode", "TELA_AUDIO_ADAPTER_MODE", "mock"
    )
    if global_mode not in AUDIO_ADAPTER_MODES:
        raise ValueError(
            f"invalid TELA_AUDIO_ADAPTER_MODE={global_mode!r}; "
            f"expected one of {', '.join(AUDIO_ADAPTER_MODES)}"
        )
    modes: dict[str, str] = {}
    for capability in CAPABILITIES:
        field = f"{capability}_adapter_mode"
        mode = adapter_mode(settings, field, _CAP_ENV[capability], global_mode)
        if mode not in AUDIO_ADAPTER_MODES:
            raise ValueError(
                f"invalid {_CAP_ENV[capability]}={mode!r}; "
                f"expected one of {', '.join(AUDIO_ADAPTER_MODES)}"
            )
        modes[capability] = mode
    return modes


def _build_music(
    settings: Settings | None,
    capability: str,
    mode: str,
    *,
    transport: httpx.BaseTransport | None,
    client: httpx.Client | None,
    runner: Any,
    cancel: Any,
):
    if mode == "mock":
        return FakeMusicProvider()
    if mode == "http":
        config = load_http_config(settings, capability)
        return HttpMusicProvider(config, transport=transport, client=client)
    config = load_command_config(settings, capability)
    return CommandMusicProvider(config, runner=runner, cancel=cancel)


def build_audio_adapters(
    settings: Settings | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
    client: httpx.Client | None = None,
    runner: Any = None,
    cancel: Any = None,
) -> AudioAdapters:
    modes = resolve_audio_modes(settings)
    music = _build_music(
        settings,
        "music",
        modes["music"],
        transport=transport,
        client=client,
        runner=runner,
        cancel=cancel,
    )
    # Preserve the historical single fake provider when everything is mock;
    # otherwise SFX gets its own capability-specific provider.
    if modes["music"] == "mock" and modes["sfx"] == "mock":
        sfx = None
    else:
        sfx = _build_music(
            settings,
            "sfx",
            modes["sfx"],
            transport=transport,
            client=client,
            runner=runner,
            cancel=cancel,
        )
    if modes["tts"] == "mock":
        tts = FakeTTSProvider()
    elif modes["tts"] == "http":
        tts = HttpTTSProvider(
            load_http_config(settings, "tts"), transport=transport, client=client
        )
    else:
        tts = CommandTTSProvider(
            load_command_config(settings, "tts"), runner=runner, cancel=cancel
        )
    if modes["voice_design"] == "mock":
        designer = FakeVoiceDesigner()
    elif modes["voice_design"] == "http":
        designer = HttpVoiceDesigner(
            load_http_config(settings, "voice_design"),
            transport=transport,
            client=client,
        )
    else:
        designer = CommandVoiceDesigner(
            load_command_config(settings, "voice_design"),
            runner=runner,
            cancel=cancel,
        )
    if modes["voice_clone"] == "mock":
        cloner = FakeVoiceCloner()
    elif modes["voice_clone"] == "http":
        cloner = HttpVoiceCloner(
            load_http_config(settings, "voice_clone"),
            transport=transport,
            client=client,
        )
    else:
        cloner = CommandVoiceCloner(
            load_command_config(settings, "voice_clone"),
            runner=runner,
            cancel=cancel,
        )
    return AudioAdapters(
        music=music,
        sfx=sfx,
        tts=tts,
        voice_designer=designer,
        voice_cloner=cloner,
        translator=build_translation_adapter(settings, transport=transport),
        lipsync=build_lipsync_adapter(settings),
    )


__all__ = [
    "AUDIO_ADAPTER_MODES",
    "CAPABILITIES",
    "build_audio_adapters",
    "resolve_audio_modes",
]
