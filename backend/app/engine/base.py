"""Engine adapter contract (v4.7 plan §3): probe / health / free / render.

Self-contained: no dependency on other ``app`` packages. All models are
frozen dataclasses (immutable); use ``dataclasses.replace`` to derive copies.
"""
from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field, fields
from enum import Enum
from typing import Any, Protocol, runtime_checkable

DEFAULT_FRAMES = 294
DEFAULT_FPS = 24

ProgressCallback = Callable[[float, str], None]


class AudioMode(str, Enum):
    FORCED = "forced"
    GENERATE = "generate"
    NONE = "none"
    PATH = "path"


class Tri(str, Enum):
    """Tri-state for capabilities that M0 has not verified yet."""

    YES = "yes"
    NO = "no"
    UNKNOWN = "unknown"


class CancelToken:
    """Cooperative cancellation flag shared between scheduler and engine."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self.reason: str | None = None

    def cancel(self, reason: str = "cancelled") -> None:
        if not self._event.is_set():
            self.reason = reason
            self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def wait(self, timeout: float | None = None) -> bool:
        return self._event.wait(timeout)


class EngineError(Exception):
    """Base error. ``retryable`` tells the scheduler whether to back off & retry."""

    code = "engine_error"
    retryable = True

    def __init__(self, message: str, *, code: str | None = None, retryable: bool | None = None):
        super().__init__(message)
        if code is not None:
            self.code = code
        if retryable is not None:
            self.retryable = retryable


class EngineTimeout(EngineError):
    code = "timeout"


class EngineUnavailable(EngineError):
    code = "unavailable"


class EngineRejected(EngineError):
    code = "rejected"
    retryable = False


@dataclass(frozen=True)
class RenderSpec:
    prompt: str
    refs: tuple[str, ...] = ()
    frames: int = DEFAULT_FRAMES
    fps: int = DEFAULT_FPS
    seed: int | None = None
    audio: AudioMode = AudioMode.GENERATE
    audio_path: str | None = None
    lora: tuple[tuple[str, float], ...] = ()  # (name, weight)
    sampling: Mapping[str, Any] = field(default_factory=dict)
    checkpoint: str | None = None
    preset: str | None = None
    model: str | None = None
    output_dir: str | None = None
    output_name: str | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.prompt:
            raise ValueError("prompt must not be empty")
        if self.frames <= 0 or self.fps <= 0:
            raise ValueError("frames and fps must be positive")
        object.__setattr__(self, "audio", AudioMode(self.audio))
        object.__setattr__(self, "refs", tuple(self.refs))
        object.__setattr__(self, "lora", tuple((str(n), float(w)) for n, w in self.lora))
        if self.audio is AudioMode.PATH and not self.audio_path:
            raise ValueError("audio=path requires audio_path")

    @property
    def duration(self) -> float:
        return self.frames / self.fps

    @property
    def group_key(self) -> str | None:
        """Checkpoint/model grouping key used to minimise model swaps."""
        return self.checkpoint or self.model

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["audio"] = self.audio.value
        d["refs"] = list(self.refs)
        d["lora"] = [list(x) for x in self.lora]
        return d

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RenderSpec:
        known = {f.name for f in fields(cls)}
        kwargs = {k: v for k, v in data.items() if k in known}
        unknown = {k: v for k, v in data.items() if k not in known}
        if unknown:
            kwargs["extra"] = {**dict(kwargs.get("extra") or {}), **unknown}
        return cls(**kwargs)


@dataclass(frozen=True)
class RenderResult:
    success: bool
    output_path: str | None = None
    frames: int | None = None
    duration: float | None = None
    audio_present: bool | None = None
    elapsed: float = 0.0
    metadata: Mapping[str, Any] = field(default_factory=dict)
    sidecar_path: str | None = None
    error: str | None = None
    error_code: str | None = None
    retryable: bool = True
    cancelled: bool = False
    job_id: str | None = None
    status: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CapabilityReport:
    engine: str
    version: str | None = None
    abi_version: str | None = None
    features: Mapping[str, Tri] = field(default_factory=dict)
    sync_render: Tri = Tri.UNKNOWN
    async_render: Tri = Tri.UNKNOWN
    progress: Tri = Tri.UNKNOWN
    cancel: Tri = Tri.UNKNOWN
    doctor: Mapping[str, Any] = field(default_factory=dict)
    missing: tuple[str, ...] = ()
    verified: bool = False  # True only after M0 probing confirms the facts
    notes: tuple[str, ...] = ()
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["features"] = {k: Tri(v).value for k, v in self.features.items()}
        d["missing"] = list(self.missing)
        for key in ("sync_render", "async_render", "progress", "cancel"):
            d[key] = Tri(getattr(self, key)).value
        return d


@dataclass(frozen=True)
class HealthReport:
    ok: bool
    status: str = "unknown"
    detail: Mapping[str, Any] = field(default_factory=dict)
    error: str | None = None
    latency: float | None = None


@dataclass(frozen=True)
class FreeResult:
    ok: bool
    freed_mb: int | None = None
    error: str | None = None
    code: str | None = None
    retryable: bool = False


@runtime_checkable
class EngineAdapter(Protocol):
    name: str

    def probe(self) -> CapabilityReport: ...

    def health(self) -> HealthReport: ...

    def free(self) -> FreeResult: ...

    def render(
        self,
        spec: RenderSpec,
        *,
        cancel: CancelToken | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> RenderResult: ...
