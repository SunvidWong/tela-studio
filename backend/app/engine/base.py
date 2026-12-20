"""Engine adapter contract (v4.7 plan §3): probe / health / free / render.

Self-contained: no dependency on other ``app`` packages. All models are
frozen dataclasses (immutable); use ``dataclasses.replace`` to derive copies.
"""
from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field, fields, replace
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

    @property
    def is_static_image(self) -> bool:
        """``frames=1`` is the documented still-image mode, not a video count."""

        return self.frames == 1

    def validate_video_frames(self) -> dict[str, Any]:
        """Report tela ``17k+5`` compliance without changing existing specs.

        Static image renders (``frames=1``) are reported as
        ``static_image=True`` and are not treated as an error.  Other
        non-``17k+5`` counts are flagged with a ``snapped_frames`` suggestion.
        """

        from . import tela_frames

        frames = self.frames
        static = self.is_static_image
        valid = tela_frames.is_valid_frames(frames)
        problems: list[str] = []
        snapped: int | None = None
        if not valid and not static:
            problems.append("frames_not_17k_plus_5")
            if frames > tela_frames.MAX_FRAMES:
                problems.append("frames_exceed_max")
            try:
                snapped = tela_frames.snap_frames(frames)
            except ValueError:
                snapped = None
        return {
            "frames": frames,
            "fps": self.fps,
            "static_image": static,
            "valid_video_frames": valid,
            "snapped_frames": snapped,
            "problems": problems,
            "ok": bool(valid or static),
        }

    def effective_frames(self) -> int:
        """Frames the engine is expected to render (snapped up for video)."""

        if self.is_static_image:
            return 1
        info = self.validate_video_frames()
        snapped = info.get("snapped_frames")
        return int(snapped) if snapped is not None else self.frames

    def needs_windowed(self, vram_gb: float) -> bool:
        """True when the spec's effective frames exceed the single-run limit."""

        from . import tela_frames

        return tela_frames.needs_windowed(self.effective_frames(), float(vram_gb))

    def window_plan(
        self,
        *,
        vram_gb: float | None = None,
        window_frames: int | None = None,
        overlap_frames: int = 39,
    ) -> list[dict[str, Any]]:
        """Return the tela window plan as serialisable dicts (pure planning)."""

        from . import tela_frames

        if self.is_static_image:
            return [
                {
                    "index": 0,
                    "start_frame": 0,
                    "end_frame": 1,
                    "effective_start": 0,
                    "effective_end": 1,
                    "length": 1,
                    "effective_length": 1,
                    "overlap_prev": 0,
                    "overlap_next": 0,
                }
            ]
        plans = tela_frames.plan_windows(
            self.effective_frames(),
            vram_gb=vram_gb,
            window_frames=window_frames,
            overlap_frames=overlap_frames,
        )
        return [plan.to_dict() for plan in plans]

    def option_payload(self) -> dict[str, Any]:
        """Flatten ``sampling``/``extra`` into the option-rule payload shape."""

        payload: dict[str, Any] = {}
        payload.update(dict(self.sampling))
        payload.update(dict(self.extra))
        payload.setdefault("prompt", self.prompt)
        payload.setdefault("frames", self.frames)
        payload.setdefault("fps", self.fps)
        if self.seed is not None:
            payload.setdefault("seed", self.seed)
        if self.audio is AudioMode.PATH and self.audio_path:
            payload.setdefault("audio", self.audio_path)
        return payload

    def validate_options(self, context: Any | None = None) -> dict[str, Any]:
        """Run the P1-3 option-rule table against this spec (non-mutating)."""

        from .tela_rules import RuleContext, validate_option_conflicts

        payload = self.option_payload()
        ctx = context
        if ctx is None:
            cfg_raw = payload.get("cfg")
            steps_raw = payload.get("steps")
            try:
                cfg = float(cfg_raw) if cfg_raw is not None else None
            except (TypeError, ValueError):
                cfg = None
            try:
                steps = int(steps_raw) if steps_raw is not None else None
            except (TypeError, ValueError):
                steps = None
            ctx = RuleContext(
                mode="video",
                windowed=bool(payload.get("windowed") or payload.get("window_frames")),
                cfg=cfg,
                sampler=payload.get("sampler"),
                steps=steps,
                window_cfg={
                    key: payload[key]
                    for key in ("window_frames", "window_overlap")
                    if key in payload
                },
            )
        return validate_option_conflicts(payload, ctx).to_dict()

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

    def merge_capability_hints(self, hints: Mapping[str, Any]) -> CapabilityReport:
        """Merge binary-probe hints (P1-4) without downgrading known facts.

        Existing features always win over hints unless the existing value is
        still ``unknown`` and the hint is known (``yes`` / ``no``).  ``unknown``
        hints never overwrite a known value.  A compact probe summary is kept
        under ``doctor["binary_probe"]``.
        """

        raw_features = hints.get("features") or {}
        merged = dict(self.features)
        if isinstance(raw_features, Mapping):
            for name, raw in raw_features.items():
                try:
                    if isinstance(raw, bool):
                        hint = Tri.YES if raw else Tri.NO
                    else:
                        hint = Tri(str(raw).strip().lower())
                except ValueError:
                    hint = Tri.UNKNOWN
                existing = merged.get(str(name))
                if existing is None:
                    merged[str(name)] = hint
                elif Tri(existing) is Tri.UNKNOWN and hint is not Tri.UNKNOWN:
                    merged[str(name)] = hint
        notes = list(self.notes)
        for note in hints.get("notes") or ():
            text = str(note)
            if text and text not in notes:
                notes.append(text)
        doctor = dict(self.doctor)
        doctor["binary_probe"] = {
            key: hints.get(key)
            for key in (
                "source",
                "scheme_version",
                "binary_path",
                "binary_mtime_ns",
                "binary_size",
                "cuda_version",
                "cached",
                "probed_at",
                "error",
                "error_code",
            )
            if key in hints
        }
        raw_evidence = hints.get("evidence")
        if isinstance(raw_evidence, Mapping):
            evidence_summary: dict[str, list[str]] = {}
            for name, hits in raw_evidence.items():
                if isinstance(hits, (list, tuple)):
                    cleaned = [str(hit)[:200] for hit in hits[:8]]
                elif hits in (None, ""):
                    cleaned = []
                else:
                    cleaned = [str(hits)[:200]]
                evidence_summary[str(name)] = cleaned
            doctor["binary_probe"]["evidence"] = evidence_summary
        return replace(
            self,
            features=merged,
            notes=tuple(notes),
            doctor=doctor,
        )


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
