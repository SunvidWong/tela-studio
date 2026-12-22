"""Injectable audio provider protocols and deterministic fake adapters.

No real TTS / music / network call ever leaves this module.  The API layer
depends on the small protocols below so real ACE-Step / Qwen3-TTS / VoxCPM2
adapters (or a providers.ProviderRouter bridge) can be plugged in later by
replacing ``app.state.audio_adapters``.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from ..providers.base import ProviderError, Usage
from ..providers.ledger import Budget, Price, ProviderCallLedger

if TYPE_CHECKING:  # pragma: no cover
    from .lipsync_backends import LipSyncProvider
    from .translation import TranslationProvider


@dataclass(frozen=True)
class MusicRequest:
    kind: str  # "music" | "sfx"
    prompt: str
    style: str | None = None
    lyrics: str | None = None
    bpm: int | None = None
    duration_sec: float = 12.25
    instrumental: bool = True
    language: str | None = None
    provider_hint: str | None = None
    model_hint: str | None = None
    route: str | None = None
    episode_id: str | None = None


@dataclass(frozen=True)
class MusicResult:
    provider: str
    model: str
    model_snapshot: str
    request_id: str
    duration_sec: float
    audio: bytes
    usage: Usage
    cost_microcredits: int = 0
    lufs: float | None = None
    true_peak_db: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class MusicProvider(Protocol):
    provider_id: str
    local: bool

    def generate(self, request: MusicRequest) -> MusicResult: ...


class FakeMusicProvider:
    """Deterministic fake music / SFX generator producing placeholder bytes."""

    def __init__(
        self,
        provider_id: str = "fake-ace-step",
        model: str = "ace-step-1.5-fake",
        *,
        local: bool = True,
        error: BaseException | None = None,
        duration_override: float | None = None,
        lufs: float | None = -16.0,
        true_peak_db: float | None = -1.0,
        price: Price | None = None,
        cost_microcredits: int = 0,
        model_snapshot: str | None = None,
    ):
        self.provider_id = provider_id
        self.model = model
        self.local = local
        self.error = error
        self.duration_override = duration_override
        self.lufs = lufs
        self.true_peak_db = true_peak_db
        self.price = price
        self.cost_microcredits = cost_microcredits
        self.model_snapshot = model_snapshot
        self.calls = 0

    def generate(self, request: MusicRequest) -> MusicResult:
        self.calls += 1
        if self.error is not None:
            raise self.error
        duration = float(
            self.duration_override
            if self.duration_override is not None
            else request.duration_sec
        )
        if not math.isfinite(duration) or duration <= 0:
            raise ProviderError("invalid duration")
        payload = {
            "fake": True,
            "kind": request.kind,
            "provider": self.provider_id,
            "model": self.model,
            "prompt": request.prompt,
            "style": request.style,
            "lyrics": request.lyrics,
            "bpm": request.bpm,
            "duration_sec": duration,
            "instrumental": request.instrumental,
            "language": request.language,
            "call": self.calls,
        }
        audio = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf8")
        usage = Usage(seconds=max(1, math.ceil(duration)), calls=1)
        cost = (
            self.price.cost(usage)
            if self.price is not None
            else int(self.cost_microcredits)
        )
        return MusicResult(
            provider=self.provider_id,
            model=self.model,
            model_snapshot=self.model_snapshot or self.model,
            request_id=f"{self.provider_id}-{self.calls:04d}",
            duration_sec=duration,
            audio=audio,
            usage=usage,
            cost_microcredits=cost,
            lufs=self.lufs,
            true_peak_db=self.true_peak_db,
            metadata={
                "local": self.local,
                "seed": 0,
                "placeholder": True,
                "real": False,
                "adapter_mode": "mock",
            },
        )


@dataclass(frozen=True)
class TTSRequest:
    text: str
    voice_id: str
    language: str
    index: int = 0
    speaker: str | None = None
    target_duration_sec: float | None = None
    provider_hint: str | None = None
    model_hint: str | None = None
    seed: int | None = None


@dataclass(frozen=True)
class TTSResult:
    provider: str
    model: str
    model_snapshot: str
    request_id: str
    duration_sec: float
    audio: bytes
    usage: Usage
    cost_microcredits: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)


class TTSProvider(Protocol):
    provider_id: str
    local: bool

    def synthesize(self, request: TTSRequest) -> TTSResult: ...


def _estimate_tts_duration(text: str) -> float:
    words = max(1, len(text.split()))
    return max(0.4, 0.35 * words + 0.15)


class FakeTTSProvider:
    """Deterministic fake TTS with configurable per-line durations.

    ``durations`` can be a list/tuple (by line index), a mapping (by text),
    a callable ``TTSRequest -> float`` or a single number.  Missing entries
    fall back to ``default_duration`` or a text-length estimate.
    """

    def __init__(
        self,
        provider_id: str = "fake-qwen3-tts",
        model: str = "qwen3-tts-fake",
        *,
        local: bool = True,
        durations: Any = None,
        default_duration: float | None = None,
        error: BaseException | None = None,
        price: Price | None = None,
        cost_microcredits: int = 0,
        model_snapshot: str | None = None,
    ):
        self.provider_id = provider_id
        self.model = model
        self.local = local
        self.durations = durations
        self.default_duration = default_duration
        self.error = error
        self.price = price
        self.cost_microcredits = cost_microcredits
        self.model_snapshot = model_snapshot
        self.calls = 0

    def _duration(self, request: TTSRequest) -> float:
        configured = self.durations
        value: Any = None
        if configured is None:
            value = None
        elif callable(configured):
            value = configured(request)
        elif isinstance(configured, Mapping):
            value = configured.get(request.text, configured.get(str(request.index)))
        elif isinstance(configured, Sequence) and not isinstance(configured, (str, bytes)):
            if 0 <= request.index < len(configured):
                value = configured[request.index]
        elif isinstance(configured, (int, float)) and not isinstance(configured, bool):
            value = configured
        if value is None:
            value = (
                self.default_duration
                if self.default_duration is not None
                else _estimate_tts_duration(request.text)
            )
        duration = float(value)
        if not math.isfinite(duration) or duration <= 0:
            raise ProviderError("invalid TTS duration")
        return duration

    def synthesize(self, request: TTSRequest) -> TTSResult:
        self.calls += 1
        if self.error is not None:
            raise self.error
        duration = self._duration(request)
        payload = {
            "fake": True,
            "provider": self.provider_id,
            "model": self.model,
            "text": request.text,
            "voice_id": request.voice_id,
            "language": request.language,
            "speaker": request.speaker,
            "duration_sec": duration,
            "call": self.calls,
        }
        if request.seed is not None:
            payload["seed"] = request.seed
        audio = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf8")
        usage = Usage(seconds=max(1, math.ceil(duration)), calls=1)
        cost = (
            self.price.cost(usage)
            if self.price is not None
            else int(self.cost_microcredits)
        )
        return TTSResult(
            provider=self.provider_id,
            model=self.model,
            model_snapshot=self.model_snapshot or self.model,
            request_id=f"{self.provider_id}-{self.calls:04d}",
            duration_sec=duration,
            audio=audio,
            usage=usage,
            cost_microcredits=cost,
            metadata={
                "local": self.local,
                "placeholder": True,
                "real": False,
                "adapter_mode": "mock",
                **({"seed": request.seed} if request.seed is not None else {}),
            },
        )


@dataclass(frozen=True)
class VoiceDesignRequest:
    name: str
    description: str
    language: str = "en"
    role: str | None = None
    style: str | None = None
    provider_hint: str | None = None


@dataclass(frozen=True)
class VoiceDesignResult:
    provider: str
    model: str
    model_snapshot: str
    request_id: str
    metadata: dict[str, Any]
    usage: Usage
    cost_microcredits: int = 0
    audio: bytes | None = None


class VoiceDesigner(Protocol):
    provider_id: str
    local: bool

    def design(self, request: VoiceDesignRequest) -> VoiceDesignResult: ...


class FakeVoiceDesigner:
    def __init__(
        self,
        provider_id: str = "fake-voice-design",
        model: str = "qwen3-tts-voice-design-fake",
        *,
        local: bool = True,
        error: BaseException | None = None,
        cost_microcredits: int = 0,
        model_snapshot: str | None = None,
    ):
        self.provider_id = provider_id
        self.model = model
        self.local = local
        self.error = error
        self.cost_microcredits = cost_microcredits
        self.model_snapshot = model_snapshot
        self.calls = 0

    def design(self, request: VoiceDesignRequest) -> VoiceDesignResult:
        self.calls += 1
        if self.error is not None:
            raise self.error
        words = [w.strip(".,!?;:").lower() for w in request.description.split()]
        tags = list(dict.fromkeys([w for w in words if len(w) > 3][:6]))
        metadata = {
            "fake": True,
            "style": request.style or "natural",
            "description": request.description,
            "language": request.language,
            "role": request.role,
            "speed": "normal",
            "pitch": "medium",
            "emotion": "neutral",
            "tags": tags,
            "provider": self.provider_id,
            "model": self.model,
        }
        return VoiceDesignResult(
            provider=self.provider_id,
            model=self.model,
            model_snapshot=self.model_snapshot or self.model,
            request_id=f"{self.provider_id}-{self.calls:04d}",
            metadata=metadata,
            usage=Usage(calls=1),
            cost_microcredits=self.cost_microcredits,
        )


@dataclass(frozen=True)
class VoiceCloneRequest:
    voice_id: str
    ref_audio_path: str | None = None
    description: str | None = None
    style: str | None = None
    ref_text: str | None = None
    provider_hint: str | None = None


@dataclass(frozen=True)
class VoiceCloneResult:
    provider: str
    model: str
    model_snapshot: str
    request_id: str
    metadata: dict[str, Any]
    usage: Usage
    cost_microcredits: int = 0
    audio: bytes | None = None


class VoiceCloner(Protocol):
    provider_id: str
    local: bool

    def clone(self, request: VoiceCloneRequest) -> VoiceCloneResult: ...


class FakeVoiceCloner:
    def __init__(
        self,
        provider_id: str = "fake-voice-clone",
        model: str = "qwen3-tts-clone-fake",
        *,
        local: bool = True,
        error: BaseException | None = None,
        cost_microcredits: int = 0,
        model_snapshot: str | None = None,
    ):
        self.provider_id = provider_id
        self.model = model
        self.local = local
        self.error = error
        self.cost_microcredits = cost_microcredits
        self.model_snapshot = model_snapshot
        self.calls = 0

    def clone(self, request: VoiceCloneRequest) -> VoiceCloneResult:
        self.calls += 1
        if self.error is not None:
            raise self.error
        metadata = {
            "fake": True,
            "cloned": True,
            "voice_id": request.voice_id,
            "reference": request.ref_audio_path,
            "description": request.description,
            "style": request.style,
            "provider": self.provider_id,
            "model": self.model,
        }
        return VoiceCloneResult(
            provider=self.provider_id,
            model=self.model,
            model_snapshot=self.model_snapshot or self.model,
            request_id=f"{self.provider_id}-{self.calls:04d}",
            metadata=metadata,
            usage=Usage(calls=1),
            cost_microcredits=self.cost_microcredits,
        )


class FakeLLMShortener:
    """Deterministic fake LLM shorten hook for ``fit_dubbing_line``.

    ``durations`` describes the original TTS duration (float, mapping by text
    or callable).  ``mode="none"`` returns ``None`` so the fit falls back to
    ``needs_human`` (useful to test the human path).  ``result`` overrides the
    return value verbatim.
    """

    def __init__(
        self,
        durations: Any = None,
        *,
        mode: str = "shorten",
        result: Any = None,
        error: BaseException | None = None,
    ):
        self.durations = durations
        self.mode = mode
        self.result = result
        self.error = error
        self.calls = 0

    def _original_duration(self, text: str) -> float | None:
        configured = self.durations
        if configured is None:
            return None
        if callable(configured):
            return float(configured(text))
        if isinstance(configured, Mapping):
            value = configured.get(text)
            return None if value is None else float(value)
        if isinstance(configured, (int, float)) and not isinstance(configured, bool):
            return float(configured)
        return None

    def __call__(self, text: str, target_duration_sec: float) -> Any:
        self.calls += 1
        if self.error is not None:
            raise self.error
        if self.result is not None:
            return self.result
        if self.mode == "none":
            return None
        original = self._original_duration(text)
        if not original or original <= 0:
            return None
        ratio = max(0.0, min(1.0, float(target_duration_sec) / original))
        max_chars = max(1, int(len(text) * ratio))
        kept: list[str] = []
        used = 0
        for word in text.split():
            extra = len(word) + (1 if kept else 0)
            if used + extra > max_chars:
                break
            kept.append(word)
            used += extra
        if not kept:
            return None
        shortened = " ".join(kept)
        if len(shortened) >= len(text):
            return None
        estimate = max(0.05, min(float(target_duration_sec), original * len(shortened) / len(text)))
        return (shortened, estimate)


@dataclass
class AudioAdapters:
    """Bundle of injectable adapters stored on ``app.state.audio_adapters``."""

    music: MusicProvider = field(default_factory=FakeMusicProvider)
    sfx: MusicProvider | None = None
    tts: TTSProvider = field(default_factory=FakeTTSProvider)
    llm_shorten: Callable[[str, float], Any] | None = None
    voice_designer: VoiceDesigner = field(default_factory=FakeVoiceDesigner)
    voice_cloner: VoiceCloner = field(default_factory=FakeVoiceCloner)
    translator: TranslationProvider | None = None
    lipsync: LipSyncProvider | None = None
    ledger: ProviderCallLedger | None = None
    budget: Budget = field(default_factory=Budget)
