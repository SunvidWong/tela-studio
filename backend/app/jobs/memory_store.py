from __future__ import annotations

import threading

from .models import Job, JobState, NotFound, VersionConflict


class InMemoryJobStore:
    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._lock = threading.RLock()

    def insert(self, job: Job) -> Job:
        with self._lock:
            if job.idempotency_key:
                existing = self.find_by_idempotency_key(job.idempotency_key)
                if existing is not None:
                    return existing
            if job.id in self._jobs:
                raise ValueError(f"duplicate job id {job.id}")
            self._jobs[job.id] = job
            return job

    def get(self, job_id: str) -> Job:
        with self._lock:
            try:
                return self._jobs[job_id]
            except KeyError:
                raise NotFound(job_id) from None

    def find_by_idempotency_key(self, key: str) -> Job | None:
        with self._lock:
            return next((j for j in self._jobs.values() if j.idempotency_key == key), None)

    def list(self, state: JobState | None = None) -> list[Job]:
        with self._lock:
            return [j for j in self._jobs.values() if state is None or j.state == state]

    def compare_and_set(self, job: Job, expected_version: int) -> Job:
        with self._lock:
            current = self.get(job.id)
            if current.version != expected_version:
                raise VersionConflict(f"{job.id}: expected v{expected_version}, stored v{current.version}")
            self._jobs[job.id] = job
            return job
