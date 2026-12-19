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
from .consent import (
    evaluate_consent,
    parse_consent_scope,
    parse_expiry,
    require_consent,
)
from .gate import (
    DeliveryDecision,
    can_deliver,
    referenced_voice_ids,
    verify_assets_for_delivery,
)
from .migrations import apply as apply_audio_migrations
from .router import router


def include_audio_router(app):
    """Mount the audio API router and install default fake adapters.

    Idempotent: calling it again on an app that already has the audio router
    (for example the test fixtures that call ``include_audio_router`` on an
    app returned by ``create_app``) keeps the existing adapters and does not
    register duplicate routes.
    """

    state = app.state
    if getattr(state, "audio_adapters", None) is None:
        state.audio_adapters = AudioAdapters()
    if not getattr(state, "audio_router_mounted", False):
        app.include_router(router)
        state.audio_router_mounted = True
    return app


__all__ = [
    "AudioAdapters",
    "DeliveryDecision",
    "FakeLLMShortener",
    "FakeMusicProvider",
    "FakeTTSProvider",
    "FakeVoiceCloner",
    "FakeVoiceDesigner",
    "MusicProvider",
    "MusicRequest",
    "MusicResult",
    "TTSProvider",
    "TTSRequest",
    "TTSResult",
    "apply_audio_migrations",
    "can_deliver",
    "evaluate_consent",
    "include_audio_router",
    "parse_consent_scope",
    "parse_expiry",
    "referenced_voice_ids",
    "require_consent",
    "router",
    "verify_assets_for_delivery",
]
