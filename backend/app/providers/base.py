from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol


class ProviderError(Exception):
    pass


class ProviderNotConfigured(ProviderError):
    pass


class BudgetExceeded(ProviderError):
    pass


class DataEgressBlocked(ProviderError):
    pass


class ModelNotAllowed(ProviderError):
    pass


class SnapshotMismatch(ProviderError):
    pass


class ReconciliationRequired(ProviderError):
    """Unknown billable outcome. Do not retry until reconciled."""


class ProviderTimeout(ReconciliationRequired):
    """Upstream timed out; outcome is unknown until reconciled."""


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: int = 0
    calls: int = 1

    def __post_init__(self):
        if any(type(x) is not int or x < 0 for x in vars(self).values()):
            raise ValueError("invalid usage")


@dataclass(frozen=True)
class Capabilities:
    chat: bool = True
    structured: bool = True
    vision: bool = False
    video: bool = False
    audio: bool = False


@dataclass(frozen=True)
class ModelResponse:
    text: str
    provider_id: str
    model: str
    model_snapshot: str
    request_id: str
    usage: Usage = Usage()
    raw: dict = field(default_factory=dict, repr=False)
    cost_estimate: int | None = None


Messages = Sequence[dict[str, str]]
Frames = Sequence[str | Path | bytes]


def read_frames(frames: Frames) -> tuple[bytes, ...]:
    return tuple(x if isinstance(x, bytes) else Path(x).read_bytes() for x in frames)


class ModelProvider(Protocol):
    provider_id: str
    local: bool

    def list_models(self) -> list[str]: ...
    def health(self) -> bool: ...
    def test_connection(self) -> bool: ...
    def capabilities(self, model: str) -> Capabilities: ...
    def chat(
        self,
        messages: Messages,
        model: str,
        response_format: dict | None = None,
        timeout: float | None = None,
        *,
        frames: Frames = (),
    ) -> ModelResponse: ...


class AllowedModels:
    """Capabilities are configuration, never an implicit network probe."""

    def __init__(self, provider_id, models, vision_models=()):
        self.provider_id = provider_id
        self.models = frozenset(models)
        self.vision_models = frozenset(vision_models)

    def capabilities(self, model):
        if model not in self.models:
            raise ModelNotAllowed(model)
        return Capabilities(vision=model in self.vision_models)

    def health(self):
        try:
            return bool(self.list_models())
        except ProviderError:
            return False

    def test_connection(self):
        return self.health()


def normalize(messages):
    if not messages or any(
        set(m) != {"role", "content"} or not all(isinstance(v, str) for v in m.values())
        for m in messages
    ):
        raise ProviderError("expected role/content strings; pass images via frames")
    return [dict(m) for m in messages]
