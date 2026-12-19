"""Provider usage / cost recording for audio calls.

Every fake music / SFX / TTS / voice call writes a row into the core
``provider_call`` table (the generalized usage ledger from plan v4.7) and,
when ``AudioAdapters.ledger`` is configured, runs through the
``providers.ledger.ProviderCallLedger`` preauthorize/settle protocol.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from time import monotonic
from typing import Any
from uuid import uuid4

from ..providers.base import Usage
from ..providers.ledger import Budget, ProviderCallLedger


def content_hash(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode(
        "utf8"
    )
    return hashlib.sha256(encoded).hexdigest()


def run_provider_call(
    adapters: Any,
    *,
    task: str,
    episode_id: str | None,
    series_id: str | None,
    provider: str,
    model: str,
    estimate_usage: Usage,
    data_types: tuple[str, ...],
    content_hash_value: str,
    call: Callable[[], Any],
) -> Any:
    ledger: ProviderCallLedger | None = getattr(adapters, "ledger", None)
    budget: Budget = getattr(adapters, "budget", None) or Budget()
    call_id: str | None = None
    start = monotonic()
    if ledger is not None:
        call_id = ledger.preauthorize(
            episode=episode_id or "library",
            provider=provider,
            model=model,
            estimated_cost=0,
            budget=budget,
            estimate=estimate_usage,
            data_types_sent=tuple(data_types),
            content_hash=content_hash_value,
        )
    try:
        result = call()
    except BaseException:
        if ledger is not None and call_id is not None:
            ledger.settle(
                call_id,
                0,
                status="failed",
                usage=Usage(calls=0),
                model_snapshot=None,
                request_id=None,
                latency_ms=int((monotonic() - start) * 1000),
            )
        raise
    if ledger is not None and call_id is not None:
        ledger.settle(
            call_id,
            int(getattr(result, "cost_microcredits", 0) or 0),
            status="ok",
            usage=result.usage,
            model_snapshot=result.model_snapshot,
            request_id=result.request_id,
            latency_ms=int((monotonic() - start) * 1000),
        )
    return result


def record_provider_call(
    db,
    *,
    task: str,
    provider: str,
    model: str,
    model_snapshot: str | None,
    request_id: str | None,
    series_id: str | None,
    episode_id: str | None,
    content_hash_value: str,
    data_types: tuple[str, ...],
    usage: Usage,
    cost_microcredits: int,
    status: str = "ok",
) -> str:
    call_id = "pc_" + uuid4().hex
    usage_json = json.dumps(
        {
            "seconds": usage.seconds,
            "calls": usage.calls,
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cost_microcredits": int(cost_microcredits or 0),
        },
        sort_keys=True,
    )
    db.execute(
        "INSERT INTO provider_call(id,provider,model,request_id,series_id,task,"
        "content_hash,data_types_json,cost,status,model_snapshot,usage_json,episode_id) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            call_id,
            provider,
            model,
            request_id,
            series_id,
            task,
            content_hash_value,
            json.dumps(list(data_types)),
            float(cost_microcredits or 0) / 1_000_000,
            status,
            model_snapshot,
            usage_json,
            episode_id,
        ),
    )
    return call_id
