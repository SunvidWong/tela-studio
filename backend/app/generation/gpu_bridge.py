"""Bridge between core ``GpuLeaseManager`` and the scheduler's ``GpuLeaseClient``.

Core exposes an in-memory ``GpuLeaseManager`` (raises ``Error("gpu_busy")`` and
records draining for exclusive requests); ``app.jobs.scheduler`` expects a
``jobs.gpu.GpuLeaseClient`` whose ``acquire`` returns ``None`` when denied.
``CoreGpuLeaseClient`` adapts one to the other and mirrors every lease into the
core ``gpu_lease`` table so audit/UI queries see the same state.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from uuid import uuid4

from app.core.db import Database
from app.core.errors import Error
from app.core.gpu_devices import (
    allowed_gpu_indices,
    explicit_gpu_indices,
)
from app.core.gpu_lease import GpuLeaseManager
from app.core.models import GpuLeaseRequest
from app.jobs.gpu import (
    GpuLease,
    LeaseRequest,
    check_admission,
    gpu_key,
)

from .util import redact


class CoreGpuLeaseClient:
    """``jobs.gpu.GpuLeaseClient`` backed by core ``GpuLeaseManager``."""

    def __init__(
        self,
        manager: GpuLeaseManager | None = None,
        database: Database | None = None,
        *,
        clock: Callable[[], float] = time.time,
        serve_gpu_provider: Callable[[], int | None] | None = None,
    ) -> None:
        self.manager = manager or GpuLeaseManager()
        self.db = database
        self._clock = clock
        # Optional runtime hook: the GPU index the single tela serve instance
        # is bound to (active profile).  Only used when TELA_GPU_INDICES was
        # not set explicitly.
        self.serve_gpu_provider = serve_gpu_provider
        self.denials: list[dict] = []
        self.last_denial: dict | None = None

    def allowed_gpu_indices(self) -> tuple[int, ...]:
        allowed = set(allowed_gpu_indices())
        if explicit_gpu_indices() is None and self.serve_gpu_provider is not None:
            try:
                serve_index = self.serve_gpu_provider()
            except Exception:  # pragma: no cover - defensive callback
                serve_index = None
            if serve_index is not None:
                allowed.add(gpu_key(serve_index))
        return tuple(sorted(allowed))

    # -- translation -----------------------------------------------------
    @staticmethod
    def _to_core(request: LeaseRequest) -> GpuLeaseRequest:
        return GpuLeaseRequest(
            job_type=request.tag or "render",
            target=request.owner,
            vram_mb=request.vram_mb,
            mode=request.mode,
            preemptible=request.preemptible,
            gpu_index=request.gpu_index,
        )

    @staticmethod
    def _from_core(request: GpuLeaseRequest, owner: str) -> LeaseRequest:
        return LeaseRequest(
            owner=owner,
            vram_mb=request.vram_mb,
            mode=request.mode,
            preemptible=request.preemptible,
            tag=request.job_type,
            gpu_index=request.gpu_index,
        )

    def _deny(self, request: LeaseRequest, code: str, detail: dict | None = None) -> None:
        denial = {
            "owner": request.owner,
            "tag": request.tag,
            "vram_mb": request.vram_mb,
            "mode": request.mode,
            "preemptible": request.preemptible,
            "gpu_index": request.gpu_index,
            "reason": code,
            "detail": detail or {},
            "at": self._clock(),
        }
        self.denials.append(denial)
        self.last_denial = denial

    # -- admission preview (submission time) -----------------------------
    def can_admit(self, request: LeaseRequest) -> tuple[bool, str]:
        core_request = self._to_core(request)
        if (
            self.manager.draining
            and gpu_key(self.manager.draining[0].gpu_index)
            == gpu_key(core_request.gpu_index)
            and self.manager.draining[0] != core_request
        ):
            return False, "gpu draining for an exclusive lease"
        active = [
            self._from_core(grant.request, grant.request.target)
            for grant in self.manager.active.values()
        ]
        return check_admission(
            active,
            request,
            total_mb=self.manager.capacity,
            light_limit_mb=self.manager.limit,
            allowed_gpus=self.allowed_gpu_indices(),
        )

    # -- GpuLeaseClient protocol -----------------------------------------
    def acquire(self, request: LeaseRequest, *, ttl: float = 60.0) -> GpuLease | None:
        core_request = self._to_core(request)
        try:
            grant = self.manager.acquire(
                core_request,
                ttl=ttl,
                allowed_gpus=self.allowed_gpu_indices(),
            )
        except Error as exc:
            details = dict(exc.details or {})
            self._deny(request, exc.code, details)
            return None
        self._persist_active(grant)
        return GpuLease(
            lease_id=grant.lease_token, request=request, expires_at=grant.expires_at
        )

    def heartbeat(self, lease_id: str, *, ttl: float = 60.0) -> bool:
        try:
            grant = self.manager.heartbeat(lease_id)
        except Error as exc:
            if self.db is not None:
                with self.db.write() as db:
                    db.execute(
                        "UPDATE gpu_lease SET state='expired' WHERE lease_token=?",
                        (lease_id,),
                    )
            self._deny(
                LeaseRequest(owner=lease_id, vram_mb=0),
                exc.code or "lease_expired",
            )
            return False
        if self.db is not None:
            with self.db.write() as db:
                db.execute(
                    "UPDATE gpu_lease SET state='active',lease_expires_at=?,heartbeat_at=? WHERE lease_token=?",
                    (grant.expires_at, self._clock(), lease_id),
                )
        return True

    def release(self, lease_id: str) -> None:
        self.manager.release(lease_id)
        if self.db is not None:
            with self.db.write() as db:
                db.execute(
                    "UPDATE gpu_lease SET state='released',heartbeat_at=? WHERE lease_token=?",
                    (self._clock(), lease_id),
                )

    # -- core gpu_lease table mirror -------------------------------------
    def _persist_active(self, grant) -> None:
        if self.db is None:
            return
        request: GpuLeaseRequest = grant.request
        now = self._clock()
        with self.db.write() as db:
            columns = {
                row[1] for row in db.execute("PRAGMA table_info(gpu_lease)").fetchall()
            }
            values = (
                # Public handle distinct from the secret lease_token.
                "gl_" + uuid4().hex[:16],
                request.job_type,
                request.target,
                request.vram_mb,
                request.mode,
                int(request.preemptible),
                "active",
                grant.lease_token,
                grant.expires_at,
                now,
            )
            if "gpu_index" in columns:
                db.execute(
                    """INSERT INTO gpu_lease(id,job_type,target,vram_mb,mode,preemptible,state,
                    lease_token,lease_expires_at,heartbeat_at,gpu_index) VALUES(?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET state='active',
                    lease_expires_at=excluded.lease_expires_at,heartbeat_at=excluded.heartbeat_at,
                    gpu_index=excluded.gpu_index""",
                    (*values, request.gpu_index),
                )
            else:
                db.execute(
                    """INSERT INTO gpu_lease(id,job_type,target,vram_mb,mode,preemptible,state,
                    lease_token,lease_expires_at,heartbeat_at) VALUES(?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET state='active',
                    lease_expires_at=excluded.lease_expires_at,heartbeat_at=excluded.heartbeat_at""",
                    values,
                )

    def last_denial_summary(self) -> dict | None:
        denial = self.last_denial
        if denial is None:
            return None
        return {**denial, "reason": redact(denial["reason"])}
