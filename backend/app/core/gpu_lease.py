"""Single GPU, single scheduler. Exclusive callers retry while draining."""

import time
from threading import RLock

from . import lease
from .errors import Error
from .models import GpuLeaseGrant, GpuLeaseRequest


class GpuLeaseManager:
    def __init__(self, capacity=85651, light_limit=12288, ttl=60):
        self.capacity, self.limit, self.ttl = capacity, light_limit, ttl
        self.active = {}
        self.lock = RLock()
        self.draining = None

    def reap(self):
        with self.lock:
            now = time.time()
            self.active = {k: v for k, v in self.active.items() if v.expires_at > now}
            if self.draining and self.draining[1] <= now:
                self.draining = None

    def acquire(self, req: GpuLeaseRequest):
        with self.lock:
            self.reap()
            if req.vram_mb > self.capacity:
                raise Error("gpu_busy")
            if req.job_type in ("train", "training") and req.mode != "exclusive":
                raise Error("exclusive_required", 422)
            running = [g.request for g in self.active.values()]
            if self.draining and self.draining[0] != req:
                raise Error("gpu_busy")
            if req.mode == "exclusive":
                if running:
                    self.draining = (req.model_copy(), time.time() + self.ttl)
                    raise Error(
                        "gpu_busy",
                        draining=True,
                        preemptible=[r.target for r in running if r.preemptible],
                    )
                self.draining = None
            elif any(r.mode == "exclusive" for r in running):
                raise Error("gpu_busy")
            tasks = running + [req]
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
            grant = GpuLeaseGrant(request=req, **lease.issue(self.ttl).model_dump())
            self.active[grant.lease_token] = grant.model_copy(deep=True)
            return grant

    def heartbeat(self, token):
        with self.lock:
            self.reap()
            if token not in self.active:
                raise Error("lease_expired")
            grant = self.active[token]
            grant.expires_at = lease.heartbeat(grant, token, self.ttl).expires_at
            return grant.model_copy(deep=True)

    def release(self, token):
        with self.lock:
            self.active.pop(token, None)
