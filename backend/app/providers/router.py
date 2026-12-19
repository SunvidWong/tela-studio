from dataclasses import replace
from time import monotonic

from .base import (
    BudgetExceeded,
    DataEgressBlocked,
    ProviderError,
    ProviderNotConfigured,
    ReconciliationRequired,
    SnapshotMismatch,
    Usage,
    normalize,
    read_frames,
)
from .ledger import Price, ProviderCallLedger, hash_payload
from .routing import RouteResolver


class ProviderRouter:
    """Trusted configuration supplies prices and conservative usage estimates."""

    def __init__(self, registry, routes, ledger: ProviderCallLedger, event_sink=None):
        self.resolver = RouteResolver(registry, routes)
        self.ledger = ledger
        self.events = []
        self.emit = event_sink if event_sink is not None else self.events.append

    def call(
        self,
        task,
        messages,
        data_types,
        series_policy,
        *,
        episode,
        estimate=None,
        frames=(),
        response_format=None,
    ):
        messages = normalize(messages)
        kinds = set(data_types)
        if any(m["content"] for m in messages) or response_format:
            kinds.add("text")
        if frames and (len(frames) > 1 or "first_frame" not in kinds):
            kinds.add("frames")
        if not kinds:
            raise DataEgressBlocked(task)
        candidates = self.resolver.resolve(task, series_policy, kinds)
        error = ProviderNotConfigured(task)
        images = None
        for index, target, provider in candidates:
            route = self.resolver.routes[task]
            if not provider.local and (target.price is None or estimate is None):
                error = ProviderNotConfigured(
                    "online calls require price and usage estimate"
                )
                continue
            if images is None:
                images = read_frames(frames)
                digest = hash_payload([messages, response_format], images)
            price = target.price or Price()
            predicted = estimate or Usage()
            try:
                call_id = self.ledger.preauthorize(
                    episode=episode,
                    provider=target.provider,
                    model=target.model,
                    estimated_cost=price.cost(predicted),
                    estimate=predicted,
                    budget=route.budget,
                    data_types_sent=tuple(sorted(kinds)),
                    content_hash=digest,
                )
            except BudgetExceeded as exc:
                error = exc
                continue
            start = monotonic()
            event = {
                "task": task, "provider": target.provider, "model": target.model, "call_id": call_id
            }
            if index:
                try:
                    self.emit(
                        dict(
                            event, type="model.downgraded", reason=type(error).__name__
                        )
                    )
                except Exception:
                    self.ledger.settle(
                        call_id,
                        0,
                        status="cancelled",
                        usage=Usage(calls=0),
                        model_snapshot=None,
                        request_id=None,
                        latency_ms=0,
                    )
                    raise
            try:
                result = provider.chat(
                    messages,
                    target.model,
                    response_format,
                    route.timeout,
                    frames=images,
                )
            except Exception as exc:
                pending = isinstance(
                    exc, (ReconciliationRequired, TimeoutError)
                ) or not isinstance(exc, ProviderError)
                self.ledger.settle(
                    call_id,
                    None if pending else 0,
                    status="pending" if pending else "failed",
                    usage=Usage(calls=0),
                    model_snapshot=None,
                    request_id=None,
                    latency_ms=int((monotonic() - start) * 1000),
                )
                if pending:
                    raise ReconciliationRequired(call_id) from exc
                error = exc
                continue
            expected = target.snapshot or target.model
            mismatch = (
                result.provider_id != target.provider
                or result.model != target.model
                or result.model_snapshot != expected
            )
            cost = (
                result.cost_estimate
                if result.cost_estimate is not None
                else price.cost(result.usage)
            )
            missing_usage = result.raw.get("usage_missing") and (
                price.input_token or price.output_token
            )
            self.ledger.settle(
                call_id,
                None if missing_usage else cost,
                status="pending"
                if missing_usage
                else ("mismatch" if mismatch else "ok"),
                usage=result.usage,
                model_snapshot=result.model_snapshot,
                request_id=result.request_id,
                latency_ms=int((monotonic() - start) * 1000),
            )
            if mismatch:
                self.emit(
                    dict(
                        event,
                        type="model.snapshot_mismatch",
                        expected=expected,
                        actual=result.model_snapshot,
                    )
                )
                raise SnapshotMismatch(target.model)
            if missing_usage:
                raise ReconciliationRequired(call_id)
            return replace(result, cost_estimate=cost)
        raise error
