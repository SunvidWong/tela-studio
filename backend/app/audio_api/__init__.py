"""Tela Studio audio / voice / dubbing API (W2).

Mount it on an app created with ``app.main.create_app``::

    from app.audio_api import include_audio_router
    include_audio_router(app)

The router carries its own idempotent schema extensions
(``audio_api.migrations.apply``) and default deterministic fake adapters
(``app.state.audio_adapters``); overriding ``app.state.audio_adapters`` with
``AudioAdapters(...)`` swaps in configured fakes or real providers.
"""

from __future__ import annotations

from .adapters import (
    AudioAdapters,
    FakeLLMShortener,
    FakeMusicProvider,
    FakeTTSProvider,
    FakeVoiceCloner,
    FakeVoiceDesigner,
    MusicProvider,
    MusicRequest,
    MusicResult,
    TTSProvider,
    TTSRequest,
    TTSResult,
)
from .command_adapters import (
    CommandAdapterConfig,
    CommandMusicProvider,
    CommandTTSProvider,
    CommandVoiceCloner,
    CommandVoiceDesigner,
    default_command_runner,
    load_command_config,
)
from .consent import (
    evaluate_consent,
    parse_consent_scope,
    parse_expiry,
    require_consent,
)
from .errors import (
    AdapterBadOutput,
    AdapterCancelled,
    AdapterEgressBlocked,
    AdapterError,
    AdapterInputTooLarge,
    AdapterNotConfigured,
    AdapterOutputTooLarge,
    AdapterTimeout,
)
from .factory import build_audio_adapters, resolve_audio_modes
from .gate import (
    DeliveryDecision,
    can_deliver,
    referenced_voice_ids,
    verify_assets_for_delivery,
)
from .http_adapters import (
    HttpAdapterConfig,
    HttpMusicProvider,
    HttpTTSProvider,
    HttpVoiceCloner,
    HttpVoiceDesigner,
    load_http_config,
)
from .lipsync_backends import (
    CommandLipSyncProvider,
    FakeLipSyncProvider,
    LipSyncProvider,
    LipSyncRequest,
    LipSyncResult,
    build_lipsync_adapter,
    resolve_lipsync_mode,
)
from .migrations import apply as apply_audio_migrations
from .router import router
from .translation import (
    FakeTranslator,
    ProviderTranslator,
    TranslationProvider,
    TranslationRequest,
    TranslationResult,
    UnconfiguredTranslator,
    build_translation_adapter,
    resolve_translation_mode,
)


def include_audio_router(app):
    """Mount the audio API router and install default fake adapters.

    Idempotent: calling it again on an app that already has the audio router
    (for example the test fixtures that call ``include_audio_router`` on an
    app returned by ``create_app``) keeps the existing adapters and does not
    register duplicate routes.
    """

    state = app.state
    if getattr(state, "audio_adapters", None) is None:
        state.audio_adapters = build_audio_adapters(getattr(state, "settings", None))
    if not getattr(state, "audio_router_mounted", False):
        app.include_router(router)
        state.audio_router_mounted = True
    return app


__all__ = [
    "AdapterBadOutput",
    "AdapterCancelled",
    "AdapterEgressBlocked",
    "AdapterError",
    "AdapterInputTooLarge",
    "AdapterNotConfigured",
    "AdapterOutputTooLarge",
    "AdapterTimeout",
    "AudioAdapters",
    "CommandAdapterConfig",
    "CommandLipSyncProvider",
    "CommandMusicProvider",
    "CommandTTSProvider",
    "CommandVoiceCloner",
    "CommandVoiceDesigner",
    "DeliveryDecision",
    "FakeLLMShortener",
    "FakeLipSyncProvider",
    "FakeMusicProvider",
    "FakeTTSProvider",
    "FakeTranslator",
    "FakeVoiceCloner",
    "FakeVoiceDesigner",
    "HttpAdapterConfig",
    "HttpMusicProvider",
    "HttpTTSProvider",
    "HttpVoiceCloner",
    "HttpVoiceDesigner",
    "LipSyncProvider",
    "LipSyncRequest",
    "LipSyncResult",
    "MusicProvider",
    "MusicRequest",
    "MusicResult",
    "ProviderTranslator",
    "TTSProvider",
    "TTSRequest",
    "TTSResult",
    "TranslationProvider",
    "TranslationRequest",
    "TranslationResult",
    "UnconfiguredTranslator",
    "apply_audio_migrations",
    "build_audio_adapters",
    "build_lipsync_adapter",
    "build_translation_adapter",
    "can_deliver",
    "default_command_runner",
    "evaluate_consent",
    "include_audio_router",
    "load_command_config",
    "load_http_config",
    "parse_consent_scope",
    "parse_expiry",
    "referenced_voice_ids",
    "require_consent",
    "resolve_audio_modes",
    "resolve_lipsync_mode",
    "resolve_translation_mode",
    "router",
    "verify_assets_for_delivery",
]
