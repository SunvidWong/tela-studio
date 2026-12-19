"""Engine registry with cached probe/health snapshots for API queries."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from .base import CapabilityReport, EngineAdapter, HealthReport


@dataclass(frozen=True)
class EngineSnapshot:
    engine_id: str
    health: HealthReport
    capability: CapabilityReport | None
    checked_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.engine_id,
            "ok": self.health.ok,
            "status": self.health.status,
            "error": self.health.error,
            "capability": self.capability.to_dict() if self.capability else None,
            "checked_at": self.checked_at,
        }


class EngineRegistry:
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._engines: dict[str, EngineAdapter] = {}
        self._snapshots: dict[str, EngineSnapshot] = {}
        self._lock = threading.Lock()
        self._clock = clock

    def register(self, engine_id: str, adapter: EngineAdapter) -> None:
        with self._lock:
            if engine_id in self._engines:
                raise ValueError(f"engine already registered: {engine_id}")
            self._engines[engine_id] = adapter

    def get(self, engine_id: str) -> EngineAdapter:
        with self._lock:
            try:
                return self._engines[engine_id]
            except KeyError:
                raise KeyError(f"unknown engine: {engine_id}") from None

    def ids(self) -> list[str]:
        with self._lock:
            return sorted(self._engines)

    def as_mapping(self) -> Mapping[str, EngineAdapter]:
        with self._lock:
            return dict(self._engines)

    def refresh(self, engine_id: str, *, probe: bool = True) -> EngineSnapshot:
        adapter = self.get(engine_id)
        try:
            health = adapter.health()
        except Exception as exc:  # noqa: BLE001
            health = HealthReport(ok=False, status="error", error=str(exc))
        capability = None
        if probe and health.ok:
            try:
                capability = adapter.probe()
            except Exception as exc:  # noqa: BLE001
                capability = CapabilityReport(engine=engine_id, error=str(exc))
        elif not probe:
            previous = self._snapshots.get(engine_id)
            capability = previous.capability if previous else None
        snap = EngineSnapshot(engine_id, health, capability, self._clock())
        with self._lock:
            self._snapshots[engine_id] = snap
        return snap

    def snapshot(self, *, refresh: bool = False) -> dict[str, EngineSnapshot]:
        for engine_id in self.ids():
            if refresh or engine_id not in self._snapshots:
                self.refresh(engine_id)
        with self._lock:
            return dict(self._snapshots)

    def snapshot_dicts(self, *, refresh: bool = False) -> list[dict[str, Any]]:
        return [s.to_dict() for _, s in sorted(self.snapshot(refresh=refresh).items())]
