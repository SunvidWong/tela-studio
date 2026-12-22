"""GPU lease manager. Exclusive callers retry while draining.

One manager tracks leases for all GPUs; admission is evaluated per
``gpu_index`` (``None`` == GPU 0) with one capacity budget per device.
"""

import time
from collections.abc import Collection
from threading import RLock

from . import lease
from .errors import Error
from .gpu_devices import allowed_gpu_indices, gpu_key
from .models import GpuLeaseGrant, GpuLeaseRequest


class GpuLeaseManager:
    def __init__(self, capacity=85651, light_limit=12288, ttl=60):
        self.capacity, self.limit, self.ttl = capacity, light_limit, ttl
        self.active = {}
        # Per-lease TTLs.  ``self.ttl`` stays the default for internal callers
        # and must never be mutated by an individual acquire request.
        self._lease_ttls: dict[str, float] = {}
        self.lock = RLock()
        self.draining = None

    def reap(self):
        with self.lock:
            now = time.time()
            self.active = {k: v for k, v in self.active.items() if v.expires_at > now}
            self._lease_ttls = {
                token: ttl
                for token, ttl in self._lease_ttls.items()
                if token in self.active
            }
            if self.draining and self.draining[1] <= now:
                self.draining = None

    def acquire(
        self,
        req: GpuLeaseRequest,
        ttl: float | None = None,
        *,
        allowed_gpus: Collection[int] | None = None,
    ):
        with self.lock:
            self.reap()
            if req.vram_mb > self.capacity:
                raise Error("gpu_busy")
            if req.job_type in ("train", "training") and req.mode != "exclusive":
                raise Error("exclusive_required", 422)
            lease_ttl = self.ttl if ttl is None else float(ttl)
            if lease_ttl != lease_ttl or lease_ttl <= 0:
                raise Error("invalid_ttl", 422)
            drain_ttl = float(self.ttl)
            if drain_ttl != drain_ttl or drain_ttl <= 0:
                drain_ttl = 60.0
            gpu = gpu_key(req.gpu_index)
            allowed = (
                tuple(allowed_gpus)
                if allowed_gpus is not None
                else allowed_gpu_indices()
            )
            if gpu not in allowed:
                raise Error(
                    "gpu_index_unavailable",
                    422,
                    gpu_index=req.gpu_index,
                    allowed=list(allowed),
                )
            running = [
                g.request
                for g in self.active.values()
                if gpu_key(g.request.gpu_index) == gpu
            ]
            if (
                self.draining
                and gpu_key(self.draining[0].gpu_index) == gpu
                and self.draining[0] != req
            ):
                raise Error("gpu_busy")
            if req.mode == "exclusive":
                if running:
                    # Draining is a scheduler retry window controlled by the
                    # manager default, never lengthened by a request TTL.
                    self.draining = (req.model_copy(), time.time() + drain_ttl)
                    raise Error(
                        "gpu_busy",
                        draining=True,
                        preemptible=[r.target for r in running if r.preemptible],
                    )
                if self.draining and gpu_key(self.draining[0].gpu_index) == gpu:
                    self.draining = None
            elif any(r.mode == "exclusive" for r in running):
                raise Error("gpu_busy")
            tasks = [*running, req]
            renders = [r for r in tasks if r.job_type == "render"]
            if len(renders) > 1 or (
                renders
                and any(
                    r.vram_mb >= self.limit for r in tasks if r.job_type != "render"
                )
            ):
                raise Error("gpu_busy")
            if sum(r.vram_mb for r in tasks) > self.capacity:
                raise Error("gpu_busy")
            grant = GpuLeaseGrant(request=req, **lease.issue(lease_ttl).model_dump())
            self.active[grant.lease_token] = grant.model_copy(deep=True)
            self._lease_ttls[grant.lease_token] = lease_ttl
            return grant

    def heartbeat(self, token, ttl: float | None = None):
        with self.lock:
            self.reap()
            if token not in self.active:
                raise Error("lease_expired")
            grant = self.active[token]
            effective_ttl = (
                self._lease_ttls.get(token, self.ttl) if ttl is None else float(ttl)
            )
            if effective_ttl != effective_ttl or effective_ttl <= 0:
                raise Error("invalid_ttl", 422)
            grant.expires_at = lease.heartbeat(
                grant, token, effective_ttl
            ).expires_at
            return grant.model_copy(deep=True)

    def release(self, token):
        with self.lock:
            self.active.pop(token, None)
            self._lease_ttls.pop(token, None)
