from collections.abc import Mapping
from dataclasses import dataclass, field

from .base import (
    DataEgressBlocked,
    ModelNotAllowed,
    ModelProvider,
    ProviderNotConfigured,
)
from .ledger import Budget, Price

DATA_TYPES = frozenset(
    {"text", "first_frame", "frames", "clip", "audio", "agent_ticket"}
)


@dataclass(frozen=True)
class Target:
    provider: str
    model: str
    snapshot: str | None = None
    price: Price | None = None


@dataclass(frozen=True)
class TaskRoute:
    targets: tuple[Target, ...]
    local_only: bool = False
    budget: Budget = field(default_factory=Budget)
    timeout: float | None = None


@dataclass(frozen=True)
class SeriesPolicy:
    """Allowlists govern external destinations only. Default deny."""

    allowed_providers: frozenset[str] = frozenset()
    allowed_data_types: frozenset[str] = frozenset()
    local_only: bool = False


class RouteResolver:
    def __init__(
        self, registry: Mapping[str, ModelProvider], routes: Mapping[str, TaskRoute]
    ):
        self.registry = dict(registry)
        self.routes = dict(routes)

    def resolve(self, task, series_policy, data_types):
        route = self.routes.get(task)
        if not route or not route.targets:
            raise ProviderNotConfigured(task)
        kinds = frozenset(data_types)
        if not kinds or not kinds <= DATA_TYPES:
            raise DataEgressBlocked("invalid data types")
        error = ProviderNotConfigured(task)
        found = False
        for index, target in enumerate(route.targets):
            provider = self.registry.get(target.provider)
            if not provider or provider.provider_id != target.provider:
                continue
            if not provider.local and (
                route.local_only
                or series_policy.local_only
                or target.provider not in series_policy.allowed_providers
                or not kinds <= series_policy.allowed_data_types
            ):
                error = DataEgressBlocked(task)
                continue
            try:
                provider.capabilities(target.model)
            except ModelNotAllowed as exc:
                error = exc
                continue
            found = True
            yield index, target, provider
        if not found:
            raise error
