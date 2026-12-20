"""Priority queue with aging, redo priority, model grouping, leases and retries."""
from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .models import (
    Job,
    JobState,
    JobStore,
    LeaseError,
    VersionConflict,
)

GroupScorer = Callable[[Job, "str | None"], float]
JobFilter = Callable[[Job], bool]


@dataclass(frozen=True)
class QueuePolicy:
    aging_interval: float = 60.0  # seconds waiting per +aging_step
    aging_step: float = 1.0
    aging_cap: float = 20.0
    redo_bonus: float = 100.0  # re-takes jump ahead of ordinary work
    group_bonus: float = 5.0  # same checkpoint/model as the last job
    lease_ttl: float = 60.0
    backoff_base: float = 5.0
    backoff_cap: float = 300.0
    max_attempts: int = 3

    def backoff(self, failures: int) -> float:
        return min(self.backoff_base * (2 ** max(failures - 1, 0)), self.backoff_cap)


def default_group_scorer(policy: QueuePolicy) -> GroupScorer:
    def score(job: Job, last_group: str | None) -> float:
        return policy.group_bonus if last_group and job.group_key == last_group else 0.0

    return score


class JobQueue:
    def __init__(
        self,
        store: JobStore,
        policy: QueuePolicy | None = None,
        *,
        clock: Callable[[], float] = time.time,
        group_scorer: GroupScorer | None = None,
    ) -> None:
        self.store = store
        self.policy = policy or QueuePolicy()
        self.clock = clock
        self._group_scorer = group_scorer or default_group_scorer(self.policy)

    # -- ranking ---------------------------------------------------------
    def effective_priority(self, job: Job, now: float, last_group: str | None = None) -> float:
        aging = 0.0
        if self.policy.aging_interval > 0:
            waited = max(now - max(job.created_at, 0.0), 0.0)
            aging = min(waited / self.policy.aging_interval * self.policy.aging_step, self.policy.aging_cap)
        redo = self.policy.redo_bonus if job.is_redo else 0.0
        return job.priority + aging + redo + self._group_scorer(job, last_group)

    def ranked(self, last_group: str | None = None) -> list[Job]:
        now = self.clock()
        ready = [j for j in self.store.list(JobState.QUEUED) if j.available_at <= now]
        return sorted(ready, key=lambda j: (-self.effective_priority(j, now, last_group), j.created_at, j.id))

    # -- submit ----------------------------------------------------------
    def submit(
        self,
        payload: Mapping[str, Any],
        *,
        kind: str = "render",
        priority: int = 0,
        idempotency_key: str | None = None,
        group_key: str | None = None,
        is_redo: bool = False,
        vram_mb: int = 0,
        gpu_mode: str = "shared",
        preemptible: bool = False,
        job_id: str | None = None,
    ) -> tuple[Job, bool]:
        """Returns ``(job, created)``; a repeated idempotency_key returns the original job."""
        now = self.clock()
        job = Job(
            id=job_id or uuid.uuid4().hex,
            kind=kind,
            payload=dict(payload),
            priority=priority,
            created_at=now,
            available_at=now,
            max_attempts=self.policy.max_attempts,
            idempotency_key=idempotency_key,
            group_key=group_key,
            is_redo=is_redo,
            vram_mb=vram_mb,
            gpu_mode=gpu_mode,
            preemptible=preemptible,
        )
        stored = self.store.insert(job)
        return stored, stored.id == job.id

    # -- claim / lease ---------------------------------------------------
    def claim_next(
        self,
        worker_id: str,
        *,
        last_group: str | None = None,
        accept: JobFilter | None = None,
    ) -> Job | None:
        now = self.clock()
        for cand in self.ranked(last_group):
            if accept is not None and not accept(cand):
                continue
            claimed = cand.evolve(
                state=JobState.RUNNING,
                worker_id=worker_id,
                lease_token=uuid.uuid4().hex,
                lease_expires_at=now + self.policy.lease_ttl,
                heartbeat_at=now,
                attempts=cand.attempts + 1,
                started_at=now,
                last_error=None,
            )
            try:
                return self.store.compare_and_set(claimed, cand.version)
            except VersionConflict:
                continue  # someone else took it; try next candidate
        return None

    def _running(self, job_id: str, lease_token: str, expected_version: int | None) -> Job:
        job = self.store.get(job_id)
        if expected_version is not None and job.version != expected_version:
            raise VersionConflict(f"{job_id}: expected v{expected_version}, stored v{job.version}")
        if job.state is not JobState.RUNNING or job.lease_token != lease_token:
            raise LeaseError(f"{job_id}: not running under this lease")
        return job

    def heartbeat(self, job_id: str, lease_token: str, *, expected_version: int | None = None) -> Job:
        # A concurrent flag update (e.g. cancel_requested / priority patch)
        # bumps the document version without invalidating the lease; retry the
        # compare-and-set on the fresh document when no explicit
        # expected_version pins the caller's snapshot.
        for attempt in range(3):
            job = self._running(job_id, lease_token, expected_version)
            now = self.clock()
            if job.lease_expires_at is not None and job.lease_expires_at < now:
                raise LeaseError(f"{job_id}: lease expired")
            beat = job.evolve(heartbeat_at=now, lease_expires_at=now + self.policy.lease_ttl)
            try:
                return self.store.compare_and_set(beat, job.version)
            except VersionConflict:
                if expected_version is not None or attempt >= 2:
                    raise
        raise VersionConflict(f"{job_id}: heartbeat conflict")

    # -- completion ------------------------------------------------------
    def _settle_cancelled(self, job: Job) -> Job:
        cancelled = job.evolve(
            state=JobState.CANCELLED,
            finished_at=self.clock(),
            lease_token=None,
            lease_expires_at=None,
            last_error="cancelled",
        )
        return self.store.compare_and_set(cancelled, job.version)

    def complete(
        self, job_id: str, lease_token: str, result: Mapping[str, Any] | None = None, *, expected_version: int | None = None
    ) -> Job:
        # A cancel_requested flag update (or another metadata update) may bump
        # the document version between reading the running job and the CAS.
        # Retry on the fresh document when no explicit expected_version pins
        # the caller's snapshot; if a cancel request is pending, settle the
        # job as cancelled instead of overwriting it with succeeded.
        for attempt in range(3):
            job = self._running(job_id, lease_token, expected_version)
            if job.cancel_requested:
                try:
                    return self._settle_cancelled(job)
                except VersionConflict:
                    if expected_version is not None or attempt >= 2:
                        raise
                    continue
            done = job.evolve(
                state=JobState.SUCCEEDED,
                result=dict(result or {}),
                consecutive_failures=0,
                finished_at=self.clock(),
                lease_token=None,
                lease_expires_at=None,
                cancel_requested=False,
            )
            try:
                return self.store.compare_and_set(done, job.version)
            except VersionConflict:
                if expected_version is not None or attempt >= 2:
                    raise
                continue
        raise VersionConflict(f"{job_id}: complete conflict")

    def fail(
        self,
        job_id: str,
        lease_token: str,
        error: str,
        *,
        retryable: bool = True,
        expected_version: int | None = None,
    ) -> Job:
        # Same race as complete(): a concurrent cancel flag update or metadata
        # patch bumps the version between read and CAS.  Retry on the fresh
        # document and settle a pending cancel as cancelled.
        for attempt in range(3):
            job = self._running(job_id, lease_token, expected_version)
            if job.cancel_requested:
                try:
                    return self._settle_cancelled(job)
                except VersionConflict:
                    if expected_version is not None or attempt >= 2:
                        raise
                    continue
            try:
                return self.record_failure(job, error, retryable)
            except VersionConflict:
                if expected_version is not None or attempt >= 2:
                    raise
                continue
        raise VersionConflict(f"{job_id}: fail conflict")

    def record_failure(self, job: Job, error: str, retryable: bool) -> Job:
        now = self.clock()
        failures = job.consecutive_failures + 1
        base = {"last_error": error, "consecutive_failures": failures, "lease_token": None, "lease_expires_at": None, "worker_id": None}
        if not retryable:
            nxt = job.evolve(state=JobState.FAILED, finished_at=now, **base)
        elif failures >= job.max_attempts:
            nxt = job.evolve(state=JobState.PARKED, finished_at=now, **base)
        else:
            nxt = job.evolve(state=JobState.QUEUED, available_at=now + self.policy.backoff(failures), **base)
        return self.store.compare_and_set(nxt, job.version)

    def defer(self, job_id: str, lease_token: str, delay: float) -> Job:
        """Hand a claimed job back unstarted (e.g. GPU gate denied); attempt not counted."""
        job = self._running(job_id, lease_token, None)
        nxt = job.evolve(
            state=JobState.QUEUED,
            attempts=max(job.attempts - 1, 0),
            available_at=self.clock() + delay,
            lease_token=None,
            lease_expires_at=None,
            worker_id=None,
        )
        return self.store.compare_and_set(nxt, job.version)

    def mark_cancelled(self, job_id: str, lease_token: str) -> Job:
        # Retry on a concurrent cancel_requested flag update (e.g. the user
        # clicks cancel again while the scheduler settles the job).
        for attempt in range(3):
            job = self._running(job_id, lease_token, None)
            try:
                return self._settle_cancelled(job)
            except VersionConflict:
                if attempt >= 2:
                    raise
                continue
        raise VersionConflict(f"{job_id}: cancel conflict")

    def cancel(self, job_id: str, *, expected_version: int | None = None) -> Job:
        """Queued/parked -> cancelled now; running -> flag set (scheduler stops the engine)."""
        for attempt in range(3):
            job = self.store.get(job_id)
            if expected_version is not None and job.version != expected_version:
                raise VersionConflict(f"{job_id}: expected v{expected_version}, stored v{job.version}")
            if job.state is JobState.RUNNING:
                nxt = job.evolve(cancel_requested=True)
            else:
                nxt = job.evolve(state=JobState.CANCELLED, finished_at=self.clock())
            try:
                return self.store.compare_and_set(nxt, job.version)
            except VersionConflict:
                if expected_version is not None or attempt >= 2:
                    raise
        raise VersionConflict(f"{job_id}: cancel conflict")

    def unpark(self, job_id: str) -> Job:
        job = self.store.get(job_id)
        nxt = job.evolve(state=JobState.QUEUED, consecutive_failures=0, available_at=self.clock(), finished_at=None)
        return self.store.compare_and_set(nxt, job.version)

    def requeue_expired(self) -> list[Job]:
        """Running jobs whose lease lapsed count as a failed attempt (retry / park)."""
        now = self.clock()
        out = []
        for job in self.store.list(JobState.RUNNING):
            if job.lease_expires_at is not None and job.lease_expires_at < now:
                try:
                    out.append(self.record_failure(job, "lease expired", True))
                except VersionConflict:
                    continue
        return out
