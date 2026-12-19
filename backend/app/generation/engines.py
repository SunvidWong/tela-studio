"""Engine manager for the ``/api/v1/engines`` surface.

Default registration:

* ``mock``  — ``MockEngine`` (always enabled, deterministic, writes small files
  under ``<data_root>/renders``), suitable for tests and offline development.
* ``tela``  — ``TelaAdapter`` (HTTP ``tela serve``). Disabled by default and
  reported as ``provisional`` with all capabilities ``unknown`` until M0
  verifies the real 0.5.20 surface on the GPU host. While disabled its
  ``health()`` / ``probe()`` are never called, so listing engines never touches
  the network and never pretends the engine is healthy.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from app.core.errors import Error
from app.engine.base import (
    CapabilityReport,
    EngineAdapter,
    FreeResult,
    HealthReport,
    Tri,
)
from app.engine.mock import MockEngine
from app.engine.tela import TelaAdapter

from .util import redact, safe_error

TELA_PROVISIONAL_NOTE = (
    "provisional: tela 0.5.20 request/response surface is unverified until M0 "
    "runs the capability probe on the RTX 6000D host"
)
TELA_FEATURES: Mapping[str, Tri] = {
    "http_render": Tri.UNKNOWN,
    "http_free": Tri.UNKNOWN,
    "audio_path": Tri.UNKNOWN,
    "sidecar": Tri.UNKNOWN,
}


@dataclass
class EngineEntry:
    id: str
    type: str
    enabled: bool = True
    provisional: bool = False
    note: str = ""
    _adapter: EngineAdapter | None = None
    factory: Callable[[], EngineAdapter] | None = None

    @property
    def adapter(self) -> EngineAdapter:
        # Adapters (e.g. TelaAdapter's HTTP client) are constructed lazily so a
        # disabled engine never opens a network client or touches the network.
        if self._adapter is None:
            if self.factory is None:
                raise RuntimeError(f"engine {self.id} has no adapter")
            self._adapter = self.factory()
        return self._adapter


class EngineManager:
    def __init__(
        self,
        output_dir: str | None = None,
        *,
        tela_url: str = "http://127.0.0.1:8080",
        tela_enabled: bool = False,
        clock: Callable[[], float] = time.time,
        register_defaults: bool = True,
    ) -> None:
        self.output_dir = output_dir
        self.clock = clock
        self.entries: dict[str, EngineEntry] = {}
        # Scheduler reads this live dict: registering/enabling an engine makes it
        # immediately runnable without touching scheduler internals.
        self.adapters: dict[str, EngineAdapter] = {}
        self._health: dict[str, HealthReport] = {}
        self._health_at: dict[str, float] = {}
        self._capabilities: dict[str, CapabilityReport] = {}
        if register_defaults:
            self.register(
                "mock",
                MockEngine(output_root=output_dir),
                type="mock",
                enabled=True,
                note="deterministic mock engine (no GPU, no network)",
            )
            self.register(
                "tela",
                type="tela",
                enabled=tela_enabled,
                provisional=not tela_enabled,
                note=TELA_PROVISIONAL_NOTE,
                factory=lambda: TelaAdapter(base_url=tela_url),
            )

    # -- registry --------------------------------------------------------
    def register(
        self,
        engine_id: str,
        adapter: EngineAdapter | None = None,
        *,
        factory: Callable[[], EngineAdapter] | None = None,
        type: str = "custom",
        enabled: bool = True,
        provisional: bool = False,
        note: str = "",
    ) -> EngineEntry:
        if engine_id in self.entries:
            raise ValueError(f"engine already registered: {engine_id}")
        if adapter is None and factory is None:
            raise ValueError("adapter or factory is required")
        entry = EngineEntry(
            id=engine_id,
            type=type,
            enabled=enabled,
            provisional=provisional,
            note=note,
            _adapter=adapter,
            factory=factory,
        )
        self.entries[engine_id] = entry
        if enabled:
            self.adapters[engine_id] = entry.adapter
        return entry

    def enable(self, engine_id: str, enabled: bool = True) -> EngineEntry:
        entry = self.entry(engine_id)
        entry.enabled = enabled
        if enabled:
            self.adapters[engine_id] = entry.adapter
        else:
            self.adapters.pop(engine_id, None)
        return entry

    def entry(self, engine_id: str) -> EngineEntry:
        try:
            return self.entries[engine_id]
        except KeyError:
            raise Error("not_found", 404, engine=engine_id) from None

    def adapter(self, engine_id: str) -> EngineAdapter:
        return self.entry(engine_id).adapter

    # -- probes ----------------------------------------------------------
    def _check_health(self, entry: EngineEntry, *, force: bool) -> HealthReport:
        if not force and entry.id in self._health:
            return self._health[entry.id]
        try:
            health = entry.adapter.health()
        except Exception as exc:  # noqa: BLE001 - engine boundary must degrade gracefully
            health = HealthReport(ok=False, status="error", error=safe_error(exc))
        self._health[entry.id] = health
        self._health_at[entry.id] = self.clock()
        return health

    @staticmethod
    def _health_dict(health: HealthReport) -> dict[str, Any]:
        return {
            "ok": bool(health.ok),
            "status": health.status,
            "error": redact(health.error) if health.error else None,
            "detail": dict(health.detail or {}),
            "latency": health.latency,
        }

    @staticmethod
    def _probe_status(
        entry: EngineEntry, capability: CapabilityReport | None, health: HealthReport
    ) -> str:
        if capability is None:
            return "not_probed"
        if capability.error:
            return "error"
        if capability.verified and health.ok:
            return "verified"
        if not health.ok:
            return "error"
        return "provisional"

    def _provisional_capability(self, entry: EngineEntry) -> CapabilityReport:
        features = TELA_FEATURES if entry.type == "tela" else {}
        return CapabilityReport(
            engine=entry.id,
            features=dict(features),
            sync_render=Tri.UNKNOWN,
            async_render=Tri.UNKNOWN,
            progress=Tri.UNKNOWN,
            cancel=Tri.UNKNOWN,
            verified=False,
            notes=(entry.note or "disabled; provisional",),
        )

    def describe(self, engine_id: str, *, refresh: bool = True) -> dict[str, Any]:
        entry = self.entry(engine_id)
        if not entry.enabled:
            capability = self._provisional_capability(entry)
            return {
                "id": entry.id,
                "type": entry.type,
                "enabled": False,
                "provisional": True,
                "note": redact(entry.note, 500),
                "health": {
                    "ok": False,
                    "status": "disabled",
                    "error": "engine disabled (provisional until M0 verification)",
                    "detail": {},
                    "latency": None,
                },
                "capability": capability.to_dict(),
                "probe_status": "provisional",
                "checked_at": self._health_at.get(entry.id),
            }
        health = self._check_health(entry, force=refresh)
        capability = self._capabilities.get(entry.id)
        verified = bool(capability and capability.verified and not capability.error)
        provisional = bool(entry.provisional) or (entry.type == "tela" and not verified) or (
            capability is not None and not verified
        )
        return {
            "id": entry.id,
            "type": entry.type,
            "enabled": True,
            "provisional": provisional,
            "note": redact(entry.note, 500),
            "health": self._health_dict(health),
            "capability": capability.to_dict() if capability else None,
            "probe_status": self._probe_status(entry, capability, health),
            "checked_at": self._health_at.get(entry.id),
        }

    def list_engines(self, *, refresh: bool = True) -> list[dict[str, Any]]:
        return [
            self.describe(engine_id, refresh=refresh)
            for engine_id in sorted(self.entries)
        ]

    def probe(self, engine_id: str) -> dict[str, Any]:
        entry = self.entry(engine_id)
        if not entry.enabled:
            raise Error("engine_disabled", 409, engine=engine_id)
        health = self._check_health(entry, force=True)
        try:
            capability = entry.adapter.probe()
        except Exception as exc:  # noqa: BLE001
            capability = CapabilityReport(engine=engine_id, error=safe_error(exc))
        self._capabilities[engine_id] = capability
        self._health_at[engine_id] = self.clock()
        described = self.describe(engine_id, refresh=False)
        described["note"] = redact(entry.note, 500)
        return described

    def free(self, engine_id: str) -> dict[str, Any]:
        entry = self.entry(engine_id)
        if not entry.enabled:
            raise Error("engine_disabled", 409, engine=engine_id)
        try:
            result: FreeResult = entry.adapter.free()
            outcome = {
                "engine": engine_id,
                "ok": bool(result.ok),
                "freed_mb": result.freed_mb,
                "error": redact(result.error) if result.error else None,
            }
        except Exception as exc:  # noqa: BLE001 - never leak a 500 to the caller
            outcome = {
                "engine": engine_id,
                "ok": False,
                "freed_mb": None,
                "error": safe_error(exc),
            }
        outcome["freed_at"] = self.clock()
        return outcome
