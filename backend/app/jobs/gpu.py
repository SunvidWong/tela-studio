"""GPU lease client protocol, admission rules and an in-memory fake."""
from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from app.core.gpu_devices import allowed_gpu_indices, gpu_key

DEFAULT_TOTAL_VRAM_MB = 85651  # RTX 6000D
LIGHT_LIMIT_MB = 12 * 1024  # while rendering only <12GB tasks may run alongside
RENDER_TAG = "render"


@dataclass(frozen=True)
class LeaseRequest:
    owner: str
    vram_mb: int
    mode: str = "shared"  # shared | exclusive
    preemptible: bool = False
    tag: str = ""  # e.g. "render", "vlm", "tts"
    gpu_index: int | None = None  # None = default GPU 0


@dataclass(frozen=True)
class GpuLease:
    lease_id: str
    request: LeaseRequest
    expires_at: float


class GpuLeaseClient(Protocol):
    def acquire(self, request: LeaseRequest, *, ttl: float = 60.0) -> GpuLease | None: ...

    def heartbeat(self, lease_id: str, *, ttl: float = 60.0) -> bool: ...

    def release(self, lease_id: str) -> None: ...


def check_admission(
    active: Sequence[LeaseRequest],
    req: LeaseRequest,
    *,
    total_mb: int = DEFAULT_TOTAL_VRAM_MB,
    light_limit_mb: int = LIGHT_LIMIT_MB,
    render_tag: str = RENDER_TAG,
    allowed_gpus: Sequence[int] | None = None,
) -> tuple[bool, str]:
    """Pure gate: returns (allowed, reason)."""
    if req.vram_mb < 0 or req.mode not in ("shared", "exclusive"):
        return False, "invalid request"
    gpu = gpu_key(req.gpu_index)
    allowed = set(allowed_gpus) if allowed_gpus is not None else set(allowed_gpu_indices())
    if gpu not in allowed:
        return False, "gpu_index_unavailable"
    same_gpu = [a for a in active if gpu_key(a.gpu_index) == gpu]
    if any(a.mode == "exclusive" for a in same_gpu):
        return False, "exclusive lease held"
    if req.mode == "exclusive":
        return (False, "exclusive requires an idle GPU") if same_gpu else (True, "ok")
    if sum(a.vram_mb for a in same_gpu) + req.vram_mb > total_mb:
        return False, "vram budget exceeded"
    if any(a.tag == render_tag for a in same_gpu) and req.vram_mb >= light_limit_mb:
        return False, f"render active: only <{light_limit_mb}MB tasks may run concurrently"
    if req.tag == render_tag and any(a.tag == render_tag for a in same_gpu):
        return False, "one render at a time"
    return True, "ok"


class FakeGpuLeaseClient:
    def __init__(
        self,
        total_mb: int = DEFAULT_TOTAL_VRAM_MB,
        light_limit_mb: int = LIGHT_LIMIT_MB,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.total_mb = total_mb
        self.light_limit_mb = light_limit_mb
        self._clock = clock
        self._leases: dict[str, GpuLease] = {}
        self._lock = threading.Lock()
        self.denials: list[str] = []

    def reap(self) -> list[str]:
        """Drop leases that missed their heartbeat; returns reclaimed ids."""
        now = self._clock()
        with self._lock:
            dead = [i for i, lease in self._leases.items() if lease.expires_at < now]
            for i in dead:
                del self._leases[i]
        return dead

    def active(self) -> list[GpuLease]:
        self.reap()
        with self._lock:
            return list(self._leases.values())

    def acquire(self, request: LeaseRequest, *, ttl: float = 60.0) -> GpuLease | None:
        self.reap()
        with self._lock:
            ok, reason = check_admission(
                [lease.request for lease in self._leases.values()],
                request,
                total_mb=self.total_mb,
                light_limit_mb=self.light_limit_mb,
            )
            if not ok:
                self.denials.append(reason)
                return None
            lease = GpuLease(uuid.uuid4().hex, request, self._clock() + ttl)
            self._leases[lease.lease_id] = lease
            return lease

    def heartbeat(self, lease_id: str, *, ttl: float = 60.0) -> bool:
        with self._lock:
            lease = self._leases.get(lease_id)
            if lease is None or lease.expires_at < self._clock():
                self._leases.pop(lease_id, None)
                return False
            self._leases[lease_id] = GpuLease(lease_id, lease.request, self._clock() + ttl)
            return True

    def release(self, lease_id: str) -> None:
        with self._lock:
            self._leases.pop(lease_id, None)
